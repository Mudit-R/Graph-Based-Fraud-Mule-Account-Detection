"""Serve an offline account ranking and link its IDs to existing case evidence."""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator


AccountIdentifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_.:-]{1,96}$")]
MAX_SNAPSHOT_BYTES = 1_000_000
DEMO_SNAPSHOT = Path(__file__).parents[2] / "examples" / "account-risk-demo.json"


class RankedAccount(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account_id: AccountIdentifier
    score: float = Field(strict=True, ge=0, le=1, allow_inf_nan=False)


class AccountRiskSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    model_id: AccountIdentifier
    as_of: AwareDatetime
    accounts: tuple[RankedAccount, ...] = Field(min_length=1, max_length=5000)

    @model_validator(mode="after")
    def validate_unique_accounts(self):
        if len({entry.account_id for entry in self.accounts}) != len(self.accounts):
            raise ValueError("A snapshot may contain each account ID only once.")
        return self

    @classmethod
    def load(cls, path: Path):
        with path.open("rb") as snapshot:
            raw = snapshot.read(MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            raise ValueError("The account score snapshot exceeds 1 MB.")
        return cls.model_validate_json(raw)


def case_matches(store, account_id, live_scoring):
    sources = """
        SELECT ev.case_id, ev.event_id FROM graph_edges g
        JOIN case_evidence ev ON ev.batch_id = g.batch_id AND ev.event_id = g.event_id
        WHERE g.entity_id = ? AND g.kind IN ('customer_id', 'bank_account_id')
    """
    parameters = (account_id,)
    if live_scoring:
        sources += """
            UNION ALL
            SELECT case_id, transaction_id FROM live_payments
            WHERE case_id IS NOT NULL AND (sender_account_id = ? OR receiver_account_id = ?)
        """
        parameters += (account_id, account_id)

    with store.connect() as db:
        return [dict(row) for row in db.execute(f"""
            WITH matches AS ({sources}), matched_cases AS (
                SELECT case_id, MIN(event_id) AS event_id FROM matches GROUP BY case_id
            )
            SELECT c.id, c.batch_id, c.state, c.typology, m.event_id
            FROM matched_cases m
            JOIN review_cases c ON c.id = m.case_id
            JOIN case_projection p ON p.case_id = c.id
            ORDER BY p.seq DESC LIMIT 26
        """, parameters)]


def create_router(snapshot, store, can_read, *, synthetic, live_scoring):
    with store.connect() as db:
        db.execute("""CREATE INDEX IF NOT EXISTS graph_edges_account_lookup
                      ON graph_edges (kind, entity_id, batch_id, event_id)""")
        db.execute("""CREATE INDEX IF NOT EXISTS case_evidence_payment_lookup
                      ON case_evidence (batch_id, event_id, case_id)""")

    ranked = {entry.account_id: (rank, entry) for rank, entry in enumerate(
        sorted(snapshot.accounts, key=lambda entry: (-entry.score, entry.account_id)), start=1)}
    metadata = {"model_id": snapshot.model_id, "as_of": snapshot.as_of, "synthetic": synthetic}
    router = APIRouter(prefix="/accounts/risk", dependencies=[can_read])

    @router.get("")
    def list_accounts(response: Response, q: str = Query(default="", max_length=96),
                      offset: int = Query(default=0, ge=0, le=5000),
                      limit: int = Query(default=25, ge=1, le=100)):
        response.headers["Cache-Control"] = "no-store"
        needle = q.strip().casefold()
        matches = [(rank, entry) for rank, entry in ranked.values() if needle in entry.account_id.casefold()]
        return {**metadata, "total": len(matches), "accounts": [
            {"rank": rank, **entry.model_dump()} for rank, entry in matches[offset:offset + limit]
        ]}

    @router.get("/{account_id}")
    def account_detail(account_id: AccountIdentifier, response: Response):
        response.headers["Cache-Control"] = "no-store"
        if account_id not in ranked:
            raise HTTPException(404, "Account is not in the score snapshot.")
        rank, entry = ranked[account_id]
        cases = case_matches(store, account_id, live_scoring)
        return {**metadata, "rank": rank, **entry.model_dump(), "cases": cases[:25],
                "more_cases": len(cases) > 25}

    return router
