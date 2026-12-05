"""Export the trusted PaySim temporal checkpoint to a self-contained ONNX model."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path

import onnx
import torch

from src.models.payment_features import FEATURE_NAMES
from src.models.temporal_payment_gnn import TemporalPaymentGNN


class ScoringModel(torch.nn.Module):
    def __init__(self, model: TemporalPaymentGNN):
        super().__init__()
        self.model = model

    def forward(self, target, messages, mask):
        return torch.sigmoid(self.model(target, messages, mask))


def export(checkpoint_path: Path, output: Path):
    with checkpoint_path.open("rb") as source:
        digest = file_digest(source, "sha256").hexdigest()
        source.seek(0)
        checkpoint = torch.load(source, map_location="cpu", weights_only=True)
    if not checkpoint["use_history"] or tuple(checkpoint["target_features"]) != FEATURE_NAMES:
        raise ValueError("The checkpoint is incompatible with the temporal payment input contract.")
    config = checkpoint["config"]
    width = len(FEATURE_NAMES)
    neighbors = config["neighbors"]
    model = TemporalPaymentGNN(width, width + 2, config["width"], config["heads"])
    model.load_state_dict(checkpoint["model"])
    output.parent.mkdir(parents=True, exist_ok=True)
    torch.onnx.export(
        ScoringModel(model).eval(),
        (torch.zeros(1, width), torch.zeros(1, 2, neighbors, width + 2),
         torch.ones(1, 2, neighbors, dtype=torch.bool)),
        str(output), opset_version=17, dynamo=False, input_names=["target", "messages", "mask"],
        output_names=["score"],
    )
    artifact = onnx.load(str(output))
    contract = {
        "config": {"window": config["window"], "neighbors": neighbors},
        "threshold": checkpoint["threshold"],
        "target_features": FEATURE_NAMES,
        "feature_center": checkpoint["feature_center"].tolist(),
        "feature_scale": checkpoint["feature_scale"].tolist(),
        "source_checkpoint_sha256": digest,
    }
    onnx.helper.set_model_props(artifact, {"fraud_payment_contract": json.dumps(contract, sort_keys=True)})
    onnx.checker.check_model(artifact)
    onnx.save(artifact, str(output))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    export(args.checkpoint, args.output)
