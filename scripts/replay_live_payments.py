"""Send a bounded chronological sample of PaySim payments to the private scoring API."""
import argparse
import csv
from itertools import islice
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:8001")
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--start-step", type=int, default=1)
    args = parser.parse_args()
    if args.limit < 1 or args.start_step < 0:
        parser.error("Use a positive limit and a nonnegative start step.")
    url = urlsplit(args.url)
    if (url.username or url.password or url.path not in ("", "/") or url.fragment or url.query
            or not url.hostname or (url.scheme != "https"
            and (url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost", "::1")))):
        parser.error("Use the HTTPS origin of your private service or a loopback HTTP origin.")
    token = os.environ.get("FRAUD_LIVE_INGEST_TOKEN") or os.environ.get("FRAUD_CASE_TOKEN")
    if not token:
        parser.error("Set FRAUD_LIVE_INGEST_TOKEN to the case-review ingest credential.")

    scored = cases = existing = 0
    with (args.csv.open(newline="", encoding="utf-8") as source,
          httpx.Client(base_url=args.url, headers={"Authorization": f"Bearer {token}"}, timeout=15) as client):
        rows = ((index, row) for index, row in enumerate(csv.DictReader(source), 1)
                if int(row["step"]) >= args.start_step)
        for index, row in islice(rows, args.limit):
            response = client.post("/live/payments", json={
                "transaction_id": f"paysim:{int(row['step'])}:{index}", "payment_type": row["type"],
                "sender_account_id": row["nameOrig"], "receiver_account_id": row["nameDest"],
                "amount": float(row["amount"]), "timestamp": int(row["step"]) * 3600,
            })
            response.raise_for_status()
            result = response.json()
            scored += 1
            existing += not result["created"]
            if result["created"] and result["case_id"]:
                cases += 1
    print(f"Received {scored} scores ({existing} existing) and created {cases} review cases.")


if __name__ == "__main__":
    main()
