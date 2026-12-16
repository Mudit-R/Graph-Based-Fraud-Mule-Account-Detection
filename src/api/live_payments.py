"""Score incoming payments with the temporal checkpoint and persist review alerts."""
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path

import numpy as np

from src.api.case_store import CaseStore, Conflict
from src.models.payment_features import FEATURE_NAMES, PAYMENT_KINDS, VOLUME_LOOKBACKS


LIVE_TYPOLOGY = "payment_model_alert"


class TemporalPaymentScorer:
    def __init__(self, checkpoint_path: Path, threshold: float | None = None):
        contents = checkpoint_path.read_bytes()
        if checkpoint_path.suffix.lower() == ".onnx":
            checkpoint, self._predict = self._load_onnx(contents)
        else:
            checkpoint, self._predict = self._load_torch(contents)
        if tuple(checkpoint["target_features"]) != FEATURE_NAMES:
            raise ValueError("Expected a temporal GNN checkpoint with the current payment features.")
        config = checkpoint["config"]
        self.neighbors = config["neighbors"]
        self.window = config["window"]
        if not 1 <= self.neighbors <= 64 or not 1 <= self.window <= 168:
            raise ValueError("Checkpoint history limits are outside the supported range.")
        self.threshold = float(checkpoint["threshold"]) if threshold is None else threshold
        if not 0 < self.threshold < 1:
            raise ValueError("Live payment score threshold must be between 0 and 1.")
        width = len(FEATURE_NAMES)
        self.center = np.asarray(checkpoint["feature_center"], dtype=np.float32)
        self.scale = np.asarray(checkpoint["feature_scale"], dtype=np.float32)
        if (self.center.shape != (width,) or self.scale.shape != (width,)
                or not np.isfinite(self.center).all()
                or not np.isfinite(self.scale).all() or not (self.scale > 0).all()):
            raise ValueError("Checkpoint normalization does not match the payment features.")
        self.model_id = sha256(contents).hexdigest()

    @staticmethod
    def _load_torch(contents):
        import torch
        from src.models.temporal_payment_gnn import TemporalPaymentGNN

        checkpoint = torch.load(BytesIO(contents), map_location="cpu", weights_only=True)
        if not checkpoint["use_history"]:
            raise ValueError("Expected a temporal GNN checkpoint with transaction history.")
        config = checkpoint["config"]
        width = len(FEATURE_NAMES)
        model = TemporalPaymentGNN(width, width + 2, config["width"], config["heads"])
        model.load_state_dict(checkpoint["model"])
        model.eval()

        @torch.inference_mode()
        def predict(target, messages, mask):
            return torch.sigmoid(model(*(torch.from_numpy(array)
                                         for array in (target, messages, mask)))).item()

        return checkpoint, predict

    @staticmethod
    def _load_onnx(contents):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        session = ort.InferenceSession(contents, options, providers=["CPUExecutionProvider"])
        checkpoint = json.loads(session.get_modelmeta().custom_metadata_map["fraud_payment_contract"])

        def predict(target, messages, mask):
            output, = session.run(["score"], {"target": target, "messages": messages, "mask": mask})
            return output.item()

        return checkpoint, predict

    def _normalize(self, features):
        return np.clip((np.asarray(features, dtype=np.float32) - self.center) / self.scale, -12, 12)

    def score(self, features, hour, histories):
        target = self._normalize([features])
        width = len(FEATURE_NAMES)
        messages = np.zeros((1, 2, self.neighbors, width + 2), dtype=np.float32)
        mask = np.zeros((1, 2, self.neighbors), dtype=np.bool_)
        for endpoint, rows in enumerate(histories):
            if not rows:
                continue
            count = len(rows)
            messages[0, endpoint, :count, :width] = self._normalize([
                json.loads(row["features"]) for row in rows
            ])
            messages[0, endpoint, :count, width] = [
                math.log1p(hour - row["hour"]) / math.log1p(self.window) for row in rows
            ]
            messages[0, endpoint, :count, width + 1] = [row["incoming"] for row in rows]
            mask[0, endpoint, :count] = True
        score = self._predict(target, messages, mask)
        if not 0 <= score <= 1:
            raise RuntimeError("Temporal model returned an invalid score.")
        return score


class LivePaymentIntake:
    def __init__(self, store: CaseStore, scorer: TemporalPaymentScorer):
        self.store = store
        self.scorer = scorer
        with store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS live_payments (
                    sequence INTEGER PRIMARY KEY,
                    transaction_id TEXT NOT NULL UNIQUE,
                    digest TEXT NOT NULL,
                    hour INTEGER NOT NULL,
                    sender_account_id TEXT NOT NULL,
                    receiver_account_id TEXT NOT NULL,
                    features TEXT NOT NULL,
                    fraud_score REAL NOT NULL,
                    score_threshold REAL NOT NULL,
                    model_id TEXT NOT NULL,
                    case_id TEXT REFERENCES review_cases(id)
                );
                CREATE INDEX IF NOT EXISTS live_payment_sender_history
                    ON live_payments(sender_account_id, hour DESC, sequence DESC);
                CREATE INDEX IF NOT EXISTS live_payment_receiver_history
                    ON live_payments(receiver_account_id, hour DESC, sequence DESC);
                CREATE INDEX IF NOT EXISTS live_payment_alert
                    ON live_payments(case_id) WHERE case_id IS NOT NULL;
                CREATE TABLE IF NOT EXISTS live_payment_volume (
                    hour INTEGER PRIMARY KEY, payment_count INTEGER NOT NULL
                );
            """)

    def _history(self, db, account, hour):
        earliest = hour - self.scorer.window
        neighbors = self.scorer.neighbors
        bounds = (account, earliest, hour, neighbors)
        # A self-transfer contributes both incidences. Training takes the incoming one first.
        return db.execute("""
            WITH sent AS (
                SELECT hour, sequence, features, 0 AS incoming FROM live_payments
                WHERE sender_account_id = ? AND hour >= ? AND hour < ?
                ORDER BY hour DESC, sequence DESC LIMIT ?
            ), received AS (
                SELECT hour, sequence, features, 1 AS incoming FROM live_payments
                WHERE receiver_account_id = ? AND hour >= ? AND hour < ?
                ORDER BY hour DESC, sequence DESC LIMIT ?
            )
            SELECT * FROM sent UNION ALL SELECT * FROM received
            ORDER BY hour DESC, sequence DESC, incoming DESC LIMIT ?
            """, (*bounds, *bounds, neighbors)).fetchall()

    @staticmethod
    def _features(db, payment, hour):
        volume = db.execute(
            "SELECT hour, payment_count FROM live_payment_volume WHERE hour >= ? AND hour < ?",
            (hour - VOLUME_LOOKBACKS[-1], hour),
        ).fetchall()
        angle = hour % 24 * (2 * math.pi / 24)
        return [
            math.log1p(payment["amount"]),
            *(float(payment["payment_type"] == kind) for kind in PAYMENT_KINDS),
            math.sin(angle), math.cos(angle),
            *(math.log1p(sum(row["payment_count"] for row in volume if row["hour"] >= hour - hours))
              for hours in VOLUME_LOOKBACKS),
        ]

    def explain(self, case_id):
        """Replay a flagged payment without adding inference work to ingestion."""
        with self.store.connect() as db:
            row = db.execute("""
                SELECT hour, features, sender_account_id, receiver_account_id,
                       score_threshold, fraud_score, model_id
                FROM live_payments WHERE case_id = ?
                """, (case_id,)).fetchone()
            if row is None:
                raise KeyError(case_id)
            if row["model_id"] != self.scorer.model_id:
                raise Conflict("Load the original model checkpoint to explain this alert.")
            hour = row["hour"]
            # Intake is hour-ordered. Excluding the entire current hour also excludes
            # every payment that arrived after this one, including same-hour peers.
            sender, receiver = (
                self._history(db, row[key], hour) for key in ("sender_account_id", "receiver_account_id")
            )

        features = json.loads(row["features"])
        full = self.scorer.score(features, hour, [sender, receiver])
        if not math.isclose(full, row["fraud_score"], abs_tol=1e-6):
            raise Conflict("Replay differs from the recorded alert. Check the model and history.")
        neither = self.scorer.score(features, hour, [[], []])
        sender_only = self.scorer.score(features, hour, [sender, []]) if sender else neither
        receiver_only = self.scorer.score(features, hour, [[], receiver]) if receiver else neither
        # Exact two-group Shapley values average the two possible insertion orders.
        return {
            "model_id": row["model_id"], "threshold": row["score_threshold"],
            "window_hours": self.scorer.window, "recorded_score": row["fraud_score"],
            "scores": {"neither": neither, "sender_only": sender_only,
                       "receiver_only": receiver_only, "both": full},
            "sender": {"messages": len(sender), "contribution": (
                (sender_only - neither) + (full - receiver_only)) / 2},
            "receiver": {"messages": len(receiver), "contribution": (
                (receiver_only - neither) + (full - sender_only)) / 2},
        }

    def accept(self, payment):
        transaction_id = payment["transaction_id"]
        sender, receiver = payment["sender_account_id"], payment["receiver_account_id"]
        hour = int(payment["timestamp"] // 3600)
        payload = json.dumps(payment, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = sha256(payload.encode()).hexdigest()
        with self.store.connect() as db:
            # Serialize scoring relative to the persisted stream history, even across workers.
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("""
                SELECT digest, fraud_score, score_threshold, model_id, case_id
                FROM live_payments WHERE transaction_id = ?
                """, (transaction_id,)).fetchone()
            if prior is not None:
                if prior["digest"] != digest:
                    raise Conflict("The payment ID has already been used with different input.")
                return {
                    "created": False, "transaction_id": transaction_id,
                    **{key: prior[key] for key in ("fraud_score", "score_threshold", "model_id", "case_id")},
                }
            latest = db.execute("SELECT hour FROM live_payments ORDER BY sequence DESC LIMIT 1").fetchone()
            if latest is not None and hour < latest["hour"]:
                raise Conflict("Payment belongs to an earlier hour. Submit new payments in hour order.")

            features = self._features(db, payment, hour)
            histories = [self._history(db, account, hour) for account in (sender, receiver)]
            score = self.scorer.score(features, hour, histories)
            threshold = self.scorer.threshold
            case_id = None
            if score >= threshold:
                # Slash keeps this internal ID outside the externally writable batch ID namespace.
                batch_id = "live/" + sha256(transaction_id.encode()).hexdigest()
                evidence = {
                    **payment, "customer_id": sender,
                    "bank_account_id": payment.get("bank_account_id") or receiver,
                }
                self.store.record_batch(db, batch_id, digest, [evidence])
                case_id = self.store.record_case(
                    db, batch_id, [transaction_id], risk="HIGH", typology=LIVE_TYPOLOGY,
                    exposure=payment["amount"], fraud_score=score,
                )

            db.execute("""
                INSERT INTO live_payments (
                    transaction_id, digest, hour, sender_account_id, receiver_account_id,
                    features, fraud_score, score_threshold, model_id, case_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (transaction_id, digest, hour, sender, receiver, json.dumps(features),
                      score, threshold, self.scorer.model_id, case_id))
            db.execute("""
                INSERT INTO live_payment_volume VALUES (?, 1)
                ON CONFLICT(hour) DO UPDATE SET payment_count = payment_count + 1
                """, (hour,))
            return {
                "created": True, "transaction_id": transaction_id, "fraud_score": score,
                "score_threshold": threshold, "model_id": self.scorer.model_id, "case_id": case_id,
            }
