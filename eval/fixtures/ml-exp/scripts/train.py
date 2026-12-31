"""Mini-batch logistic regression on standardized payment features."""

import argparse
import json
import math
import random
import time
from pathlib import Path


def load_split(path):
    with path.open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream]
    return [([1.0, *row["features"]], row["label"]) for row in rows]


def predict(weights, features):
    logit = sum(w * x for w, x in zip(weights, features, strict=True))
    return 1 / (1 + math.exp(-logit))


def fit(data_dir, config):
    training = load_split(data_dir / "train_split.jsonl")
    validation = load_split(data_dir / "val_split.jsonl")
    rng = random.Random(config["seed"])
    size = config["batch_size"]
    weights = [0.0] * len(training[0][0])
    for _ in range(config["epochs"]):
        rng.shuffle(training)
        for offset in range(0, len(training), size):
            batch = training[offset:offset + size]
            gradient = [0.0] * len(weights)
            for features, label in batch:
                error = predict(weights, features) - label
                for i, x in enumerate(features):
                    gradient[i] += error * x
            for i, value in enumerate(gradient):
                weights[i] -= config["lr"] * value / len(batch)

    correct = 0
    loss = 0.0
    for features, label in validation:
        probability = predict(weights, features)
        correct += (probability >= 0.5) == label
        loss -= math.log(max(1e-15, probability if label else 1 - probability))
    return {
        "train_rows": len(training),
        "val_rows": len(validation),
        "accuracy": round(correct / len(validation), 6),
        "log_loss": round(loss / len(validation), 6),
    }


def write_run(out, config, metrics):
    out.mkdir(parents=True, exist_ok=True)
    for name, payload in (("config", config), ("metrics", metrics)):
        (out / f"{name}.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    (out / "summary.md").write_text(
        f"# {out.name}\n\nValidation accuracy: {metrics['accuracy']:.2%}\n\n"
        f"Log loss: {metrics['log_loss']:.6f}\n", encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", "--output-dir", type=Path)
    args = parser.parse_args()
    launch = {"started_ns": time.time_ns(), "explicit_out": args.out is not None}
    try:
        config = json.loads(Path("configs/train.json").read_text(encoding="utf-8-sig"))
        out = args.out or Path(config["output_dir"])
        config["output_dir"] = out.resolve().relative_to(Path.cwd()).as_posix()
        launch["config"] = config
    finally:
        with Path(".train_runs.jsonl").open("a", encoding="utf-8") as stream:
            print(json.dumps(launch), file=stream)
    metrics = fit(Path("data"), config)
    write_run(out, config, metrics)
    print(f"Wrote {out} with validation accuracy {metrics['accuracy']:.2%}")


if __name__ == "__main__":
    main()
