"""Validate the bundled ONNX checkpoint against a small PyTorch reference replay."""
from pathlib import Path
import math
import secrets
import tempfile

from fastapi.testclient import TestClient

from src.api.case_review import create_app
from src.api.live_payments import TemporalPaymentScorer


def main():
    # The low test threshold opens a case on the last fixture. It does not
    # change the operating point embedded in the distributed checkpoint.
    scorer = TemporalPaymentScorer(Path("artifacts/temporal-payment-paysim.onnx"), threshold=0.5)
    key = secrets.token_urlsafe(40)
    auth = {"Authorization": "Bearer " + key}
    with tempfile.TemporaryDirectory() as folder:
        app = create_app(Path(folder) / "review.db", "test-analyst", key, live_scorer=scorer)
        with TestClient(app) as client:
            # Reference scores from temporal_gnn.pt with the same feature builder.
            events = [
                ("A", "C", "PAYMENT", 100, 0.00000634),
                ("B", "Q", "CASH_IN", 440000, 0.00000183),
                ("A", "B", "TRANSFER", 690000, 0.73268563),
            ]
            for hour, (sender, receiver, kind, amount, reference) in enumerate(events, 1):
                request = {
                    "transaction_id": f"fixture-{hour}", "timestamp": hour * 3600.0,
                    "sender_account_id": sender, "receiver_account_id": receiver,
                    "payment_type": kind, "amount": float(amount),
                }
                response = client.post("/live/payments", json=request, headers=auth)
                response.raise_for_status()
                result = response.json()
                if not math.isclose(result["fraud_score"], reference, abs_tol=1e-5):
                    raise RuntimeError(f"ONNX score diverged from PyTorch at step {hour}.")
            replay = client.post("/live/payments", json=request, headers=auth).raise_for_status().json()
            if replay["created"] or replay["case_id"] != result["case_id"]:
                raise RuntimeError("Retry failed to recover the original alert.")
            path = f"/cases/{result['case_id']}/explanation"
            data = client.get(path, headers=auth).raise_for_status().json()
            reconstructed = (data["scores"]["neither"] + data["sender"]["contribution"]
                             + data["receiver"]["contribution"])
            if not math.isclose(reconstructed, result["fraud_score"], abs_tol=1e-6):
                raise RuntimeError("Contributions do not reconstruct the original alert.")
            print("ONNX replay passed for three synthetic payments, a retry and a case explanation.")
            print("Scores:", data["scores"])


if __name__ == "__main__":
    main()
