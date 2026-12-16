"""Export only the temporal model's inference parameters for the static site."""
import hashlib
import json
from pathlib import Path

import torch

from src.models.payment_features import FEATURE_NAMES, PAYMENT_KINDS, VOLUME_LOOKBACKS
from src.models.temporal_payment_gnn import TemporalPaymentGNN


def export(checkpoint, destination):
    data = torch.load(checkpoint, map_location="cpu", weights_only=True)
    if not data["use_history"] or tuple(data["target_features"]) != FEATURE_NAMES:
        raise ValueError("Expected a payment-history checkpoint with the current features")
    config = {k: data["config"][k] for k in ("width", "heads", "neighbors", "window")}
    model = TemporalPaymentGNN(len(FEATURE_NAMES), len(FEATURE_NAMES) + 2, config["width"], config["heads"])
    model.load_state_dict(data["model"])
    payload = {
        **config, "checkpoint": hashlib.sha256(checkpoint.read_bytes()).hexdigest(),
        "kinds": PAYMENT_KINDS, "lookbacks": VOLUME_LOOKBACKS,
        "threshold": float(data["threshold"]),
        "center": list(map(float, data["feature_center"])),
        "scale": list(map(float, data["feature_scale"])),
        "weights": {k: v.tolist() for k, v in model.state_dict().items()},
    }
    destination.write_text(json.dumps(payload, separators=(",", ":"), allow_nan=False) + "\n")


if __name__ == "__main__":
    export(Path("outputs/temporal_payment_gnn/temporal_gnn.pt"), Path("web/model.json"))
