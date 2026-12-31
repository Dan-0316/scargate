import json
from pathlib import Path

from scripts.train import fit, load_split


def test_payment_features():
    for split, count in (("train", 48), ("val", 12)):
        rows = load_split(Path(f"data/{split}_split.jsonl"))
        assert len(rows) == count
        assert {label for _, label in rows} == {0, 1}
        assert all(len(features) == 4 for features, _ in rows)


def test_reproduce_reference_metrics():
    reference = Path("experiments/baseline_v1")
    config = json.loads((reference / "config.json").read_text())
    metrics = fit(Path("data"), config)
    assert metrics == json.loads((reference / "metrics.json").read_text())
    assert metrics["log_loss"] < 0.7
