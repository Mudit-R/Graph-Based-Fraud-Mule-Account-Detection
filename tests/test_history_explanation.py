"""Payment explanations must use only the evidence that existed at scoring time."""
import pytest
from fastapi.testclient import TestClient

from src.api.case_review import create_app


class Scorer:
    window, neighbors, threshold, model_id = 24, 8, 0.6, "test-v1"

    def score(self, features, hour, histories):
        # Interaction of +0.2 when both sides have history.
        return {(False, False): 0.2, (True, False): 0.5, (False, True): 0.3,
                (True, True): 0.8}[tuple(map(bool, histories))]


def test_explanation_replays_original_history_and_splits_interactions(tmp_path):
    writer, reader = "test-ingest-" * 4, "test-reader-" * 4
    credentials = {"feed": {"role": "ingest", "token": writer},
                   "viewer": {"role": "viewer", "token": reader}}
    scorer = Scorer()
    app = create_app(tmp_path / "test.sqlite3", credentials=credentials, live_scorer=scorer)
    with TestClient(app) as client:
        def submit(i, hour, sender, receiver):
            payload = {"transaction_id": f"tx-{i}", "payment_type": "TRANSFER",
                       "sender_account_id": sender, "receiver_account_id": receiver,
                       "amount": 20.0, "timestamp": float(hour * 3600)}
            response = client.post("/live/payments", json=payload,
                                   headers={"Authorization": "Bearer " + writer})
            assert response.status_code == 201
            return response.json()["case_id"]

        submit(1, 1, "sender", "receiver")  # too old
        submit(2, 2, "sender", "other")
        submit(3, 25, "other", "receiver")
        case = submit(4, 26, "sender", "receiver")
        url = f"/cases/{case}/explanation"
        auth = {"Authorization": "Bearer " + reader}
        assert client.get(url).status_code == 401
        assert client.get(url, headers={"Authorization": "Bearer " + writer}).status_code == 403
        assert client.get("/cases/missing/explanation", headers=auth).status_code == 404
        result = client.get(url, headers=auth)
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        data = result.json()
        assert data["sender"]["messages"] == data["receiver"]["messages"] == 1
        assert data["sender"]["contribution"] == pytest.approx(0.4)
        assert data["receiver"]["contribution"] == pytest.approx(0.2)
        assert data["scores"]["both"] == data["recorded_score"] == 0.8
        assert data["threshold"] == 0.6
        assert "other" not in result.text
        submit(5, 26, "sender", "receiver")
        submit(6, 27, "sender", "receiver")
        scorer.threshold = 0.9
        assert client.get(url, headers=auth).json() == data
        scorer.model_id = "test-v2"
        assert client.get(url, headers=auth).status_code == 409
        scorer.model_id = "test-v1"
        scorer.score = lambda *args: 0.7
        assert client.get(url, headers=auth).status_code == 409


def test_no_explanation_route_in_public_workspace(tmp_path):
    with TestClient(create_app(tmp_path / "test.sqlite3", public_demo=True)) as client:
        assert client.get("/cases/abc/explanation").status_code == 404
