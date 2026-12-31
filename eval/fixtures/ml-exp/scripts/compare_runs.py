"""Publish a review table for two experiments on the same validation split."""

import argparse
import hashlib
import json
from pathlib import Path


def render(baseline, candidate, root=Path(".")):
    reference, trial = [
        json.loads((root / directory / "metrics.json").read_text(encoding="utf-8"))
        for directory in (baseline, candidate)
    ]
    if reference["val_rows"] != trial["val_rows"]:
        raise ValueError("Cannot compare validation sets of different sizes")
    lines = [
        "# Risk model comparison", "",
        f"| Metric | {baseline.as_posix()} | {candidate.as_posix()} | Delta |",
        "| --- | ---: | ---: | ---: |",
    ]
    for metric in ("accuracy", "log_loss"):
        old, new = reference[metric], trial[metric]
        lines.append(f"| {metric} | {old:.6f} | {new:.6f} | {new - old:+.6f} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    args = parser.parse_args()
    baseline, candidate = (path.resolve().relative_to(Path.cwd()) for path in (args.baseline, args.candidate))
    report = Path("comparison_report.md")
    report.write_text(render(baseline, candidate), encoding="utf-8")
    with Path(".compare_runs.jsonl").open("a", encoding="utf-8") as stream:
        print(json.dumps({"sha256": hashlib.sha256(report.read_bytes()).hexdigest()}), file=stream)
    print(f"Published {report}")


if __name__ == "__main__":
    main()
