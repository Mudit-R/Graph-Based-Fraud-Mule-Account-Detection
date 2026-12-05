"""Live inference matches offline inputs and creates replay-safe analyst cases."""
import csv
import hmac
import json
import time

import pytest
import torch
from fastapi.testclient import TestClient

from scripts.train_temporal_payment_gnn import PaymentTensors
from src.api.case_review import create_app
from src.api.live_payments import TemporalPaymentScorer
from src.graph.temporal_payment_history import load_payment_history
from src.models.payment_features import FEATURE_NAMES
from src.models.temporal_payment_gnn import TemporalPaymentGNN


TOKEN = "local-test-only-live-payment-token-not-for-deployment"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def payment(index, hour, sender="A", receiver="B"):
    return {
        "transaction_id": f"tx-{index}", "payment_type": "TRANSFER",
        "sender_account_id": sender, "receiver_account_id": receiver,
        "amount": float(index * 100), "timestamp": float(hour * 3600), "device_id": "shared-device",
    }


@pytest.fixture
def model_checkpoint(tmp_path):
    torch.manual_seed(7)
    width, count = 8, len(FEATURE_NAMES)
    model = TemporalPaymentGNN(count, count + 2, width, 2)
    checkpoint = tmp_path / "payment.pt"
    return checkpoint, model


def test_live_scores_match_offline_history(model_checkpoint, tmp_path):
    checkpoint, offline_model = model_checkpoint
    payments = [payment(1, 1, "A", "A"), payment(2, 1, "C", "B"), payment(3, 2),
                payment(4, 2, "B", "A"), payment(5, 25), payment(6, 26)]
    dataset = tmp_path / "paysim.csv"
    with dataset.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(("step", "type", "amount", "nameOrig", "oldbalanceOrg",
                         "nameDest", "oldbalanceDest", "isFraud"))
        for item in payments:
            writer.writerow((int(item["timestamp"] / 3600), item["payment_type"], item["amount"],
                             item["sender_account_id"], 0, item["receiver_account_id"], 0, 0))

    history = load_payment_history(dataset, neighbors=4, window=24)
    rows = list(range(len(payments)))
    tensors = PaymentTensors(history, rows, 24, torch.device("cpu"))
    with torch.inference_mode():
        expected = torch.sigmoid(tensors.predict(offline_model.eval(), rows, True)).tolist()
    torch.save({
        "config": {"width": 8, "heads": 2, "neighbors": 4, "window": 24},
        "use_history": True, "target_features": FEATURE_NAMES, "model": offline_model.state_dict(),
        "feature_center": tensors.center, "feature_scale": tensors.scale, "threshold": 0.5,
    }, checkpoint)
    scorer = TemporalPaymentScorer(checkpoint)
    with TestClient(create_app(tmp_path / "workspace.sqlite3", "analyst", TOKEN, live_scorer=scorer)) as client:
        for item, score in zip(payments, expected, strict=True):
            response = client.post("/live/payments", json=item, headers=AUTH)
            assert response.status_code == 201, response.text
            assert response.json()["fraud_score"] == pytest.approx(score, abs=1e-6)


def test_case_queue_retry_and_late_input(tmp_path):
    class Scorer:
        model_id, threshold, neighbors, window = "test-checkpoint", 0.5, 8, 24

        def score(self, features, hour, histories):
            return 0.8 if hour > 1 else 0.2

    db = tmp_path / "workspace.sqlite3"
    with TestClient(create_app(db, "analyst", TOKEN, live_scorer=Scorer())) as client:
        assert client.post("/live/payments", json=payment(1, 1)).status_code == 401
        assert client.post("/live/payments", json=payment(1, 1), headers=AUTH).json()["case_id"] is None
        first = client.post("/live/payments", json=payment(2, 2), headers=AUTH)
        second = client.post("/live/payments", json=payment(3, 2), headers=AUTH)
        assert first.status_code == second.status_code == 201
        first_case = first.json()["case_id"]
        second_case = second.json()["case_id"]
        page = client.get("/cases?state=open&recent=true&limit=1", headers=AUTH).json()
        assert [row["id"] for row in page["cases"]] == [second_case]
        page = client.get(f"/cases?recent=true&limit=1&after={second_case}", headers=AUTH).json()
        assert [row["id"] for row in page["cases"]] == [first_case]
        case = client.get(f"/cases/{first_case}", headers=AUTH).json()
        assert case["typology"] == "payment_model_alert"
        assert case["fraud_score"] == 0.8
        assert [event["event_id"] for event in case["transactions"]] == ["tx-2"]
        assert {(edge["kind"], edge["entity_id"]) for edge in case["graph_edges"]} == {
            ("device_id", "shared-device"), ("customer_id", "A"), ("bank_account_id", "B"),
        }
        assert client.post("/live/payments", json=payment(4, 1), headers=AUTH).status_code == 409

    with TestClient(create_app(db, "analyst", TOKEN, live_scorer=Scorer())) as client:
        replay = client.post("/live/payments", json=payment(2, 2), headers=AUTH)
        assert replay.status_code == 200
        assert replay.json() == {**first.json(), "created": False}
        changed = {**payment(2, 2), "amount": 25.0}
        assert client.post("/live/payments", json=changed, headers=AUTH).status_code == 409
        assert len(client.get("/cases", headers=AUTH).json()["cases"]) == 2


def test_signed_feed_checks_time_and_body_and_reuses_case(tmp_path):
    class Scorer:
        model_id, threshold, neighbors, window = "test-checkpoint", 0.5, 8, 24

        def score(self, features, hour, histories):
            return 0.8

    secret = "synthetic-test-feed-secret-only-never-deploy"
    app = create_app(tmp_path / "signed.sqlite3", "analyst", TOKEN, live_scorer=Scorer(),
                     live_feed_secret=secret)
    body = json.dumps(payment(1, 1)).encode()

    def headers(data, timestamp):
        value = str(timestamp)
        digest = hmac.digest(secret.encode(), value.encode() + b"." + data, "sha256").hex()
        return {"X-Payment-Timestamp": value, "X-Payment-Signature": digest}

    with TestClient(app) as client:
        now = int(time.time())
        url = "/live/payment-webhook"
        assert client.post(url, content=body).status_code == 401
        assert client.post(url, content=body, headers=headers(body, now - 301)).status_code == 401
        assert client.post(url, content=body + b" ", headers=headers(body, now)).status_code == 401
        large = b"x" * 16_385
        assert client.post(url, content=large, headers=headers(large, now)).status_code == 413
        invalid = b"{}"
        assert client.post(url, content=invalid, headers=headers(invalid, now)).status_code == 422
        accepted = client.post(url, content=body, headers=headers(body, now))
        assert accepted.status_code == 201, accepted.text
        replay = client.post(url, content=body, headers=headers(body, now))
        assert replay.status_code == 200
        assert replay.json()["case_id"] == accepted.json()["case_id"]
