"""Train GATv2 and XGBoost offline and export scores for the synthetic cases."""

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from xgboost import XGBClassifier

from src.graph.builder import TransactionGraphBuilder
from src.graph.features import StructuralFeatureComputer, build_full_feature_matrix, compute_temporal_features
from src.models.gat import GAT


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "cross-case-review-batches.json"
OUTPUT = ROOT / "examples" / "account-risk-demo.json"


def payment(sender, receiver, amount, step, *, kind="TRANSFER", fraud=False):
    return {
        "nameOrig": sender, "nameDest": receiver, "amount": float(amount),
        "step": step, "type": kind, "isFraud": int(fraud),
        "oldbalanceOrg": float(amount) * 2, "newbalanceOrig": float(amount),
    }


def sample_activity(rng, account, ring):
    # Generate separate account neighborhoods for training and stacking.
    # Fraud labels are attached to examples and do not enter the feature matrix.
    rows = []
    for i in range(int(rng.integers(2, 7) if ring else rng.integers(1, 5))):
        amount = float(rng.uniform(2_500, 8_500) if ring else rng.uniform(500, 6_500))
        step = int(rng.integers(158, 167) if ring else rng.integers(140, 169))
        rows.append(payment(f"{account}-payer-{i}", account, amount, step))
    destination = f"{account}-recipient"
    for i in range(int(rng.integers(2, 5))):
        amount = float(rng.uniform(3_000, 17_000) if ring else rng.uniform(100, 8_000))
        rows.append(payment(account, destination if ring else f"{destination}-{i}", amount,
                            int(rng.integers(161, 169)), kind="CASH_OUT" if ring else "TRANSFER",
                            fraud=ring))
    return rows


def graph(rows):
    frame = pd.DataFrame(rows)
    bundle = TransactionGraphBuilder(min_tx_per_account=1).build(frame)
    structure = StructuralFeatureComputer(use_gpu=False).compute(bundle.nx_graph)
    time = compute_temporal_features(frame, bundle.account_to_idx)
    bundle.pyg_data.x = build_full_feature_matrix(structure, time, bundle.pyg_data.x)
    return bundle


def scored_features(model, data):
    model.eval()
    with torch.inference_mode():
        scores = torch.sigmoid(model(data.x, data.edge_index)).numpy()
    return np.column_stack((data.x.numpy(), scores))


def main():
    rng = np.random.default_rng(42)
    torch.manual_seed(42)
    torch.set_num_threads(2)
    sets = []
    for split in ("gat-fit", "xgb-fit"):
        rows = [row for i in range(80) for row in sample_activity(rng, f"{split}-{i}", i % 5 == 0)]
        sets.append(graph(rows).pyg_data)
    train, stack = sets
    model = GAT(in_channels=train.x.shape[1], hidden_channels=16, heads=4, dropout=0.15)
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.008)
    loss_fn = torch.nn.BCEWithLogitsLoss(pos_weight=(train.y == 0).sum() / train.y.sum())
    for _ in range(45):
        optimizer.zero_grad()
        loss_fn(model(train.x, train.edge_index), train.y.float()).backward()
        optimizer.step()

    trees = XGBClassifier(n_estimators=90, max_depth=3, learning_rate=0.08, n_jobs=2,
                          random_state=42, scale_pos_weight=float((stack.y == 0).sum() / stack.y.sum()))
    trees.fit(scored_features(model, stack), stack.y.numpy())

    batches = json.loads(FIXTURE.read_text(encoding="utf-8"))["batches"]
    rows, demo_accounts, dates = [], [], []
    for batch in batches:
        for event in batch["transactions"]:
            account = event["customer_id"]
            demo_accounts.append(account)
            dates.append(event["timestamp"])
            rows.extend(sample_activity(rng, account, "-control-" not in account))
            beneficiary = event.get("bank_account_id", event["merchant_id"])
            rows.append(payment(account, beneficiary, event["amount"], 168))
    demo = graph(rows)
    probabilities = trees.predict_proba(scored_features(model, demo.pyg_data))[:, 1]
    accounts = []
    for account in demo_accounts:
        idx = demo.account_to_idx[account]
        accounts.append({"account_id": account, "score": round(float(probabilities[idx]), 8)})
    accounts.sort(key=lambda record: (-record["score"], record["account_id"]))
    snapshot = {
        "model_id": "demo-gatv2-xgboost-v1",
        "as_of": datetime.fromtimestamp(max(dates), tz=timezone.utc).isoformat(),
        "accounts": accounts,
    }
    OUTPUT.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
