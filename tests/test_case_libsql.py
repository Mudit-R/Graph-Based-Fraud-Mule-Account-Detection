"""Check the private libSQL adapter separately from the PyTorch training suite."""
import pytest
from fastapi.testclient import TestClient

from src.api.case_review import create_app, create_app_from_env
from src.api.case_libsql import NamedConnection, libsql_connection_factory


def test_public_demo_rejects_private_store(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="private case database"):
        create_app(tmp_path / "case.db", public_demo=True, case_connection_factory=lambda: None)
    monkeypatch.setenv("FRAUD_CASE_PUBLIC_DEMO", "true")
    monkeypatch.setenv("FRAUD_CASE_LIBSQL_URL", "libsql://example.com")
    with pytest.raises(ValueError, match="private case database"):
        create_app_from_env()


@pytest.mark.parametrize("url,token", [
    ("http://example.com", "secret"), ("libsql://db.example", ""),
    ("libsql://me:token@db.example", "token"), ("https://db.example?token=s", "token")
])
def test_reject_bad_connection_parameters(url, token):
    with pytest.raises(ValueError, match="secure libSQL"):
        libsql_connection_factory(url, token)


TOKEN = "local-test-only-live-payment-token-not-for-deployment"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def payment(index, hour, sender="A", receiver="B"):
    return {
        "transaction_id": f"tx-{index}", "payment_type": "TRANSFER",
        "sender_account_id": sender, "receiver_account_id": receiver,
        "amount": float(index * 100), "timestamp": float(hour * 3600), "device_id": "shared-device",
    }


def test_libsql_keeps_live_cases_and_rolls_back(tmp_path):
    libsql = pytest.importorskip("libsql")
    database = tmp_path / "durable.sqlite3"

    def connect():
        return NamedConnection(libsql.connect(str(database)))

    class Scorer:
        model_id, threshold, neighbors, window = "test-checkpoint", 0.5, 8, 24

        def score(self, features, hour, histories):
            return 0.8

    def app():
        return create_app(tmp_path / "unused.sqlite3", "analyst", TOKEN, live_scorer=Scorer(),
                          case_connection_factory=connect)

    with TestClient(app()) as client:
        first = client.post("/live/payments", json=payment(1, 1), headers=AUTH)
        assert first.status_code == 201, first.text
        case_id = first.json()["case_id"]

    second_app = app()
    with TestClient(second_app) as client:
        case = client.get(f"/cases/{case_id}", headers=AUTH)
        assert case.json()["transactions"][0]["event_id"] == "tx-1"
        store = second_app.state.case_store
        assert store.latest_projection_seq() == 1
        with pytest.raises(RuntimeError, match="rollback"):
            with store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM live_payments WHERE transaction_id = ?", ("tx-1",))
                raise RuntimeError("rollback")
        replay = client.post("/live/payments", json=payment(1, 1), headers=AUTH)
        assert replay.status_code == 200
        assert replay.json()["case_id"] == case_id
