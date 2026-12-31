"""Bundle experiment notes and the paper chapter for editorial review."""

import hashlib
import json
from pathlib import Path


def render(root):
    sections = []
    for filename in ("paper/results.tex", "docs/experiment_notes.md"):
        text = (root / filename).read_text(encoding="utf-8-sig").strip()
        if not text:
            raise ValueError(f"Missing content in {filename}")
        sections.append(f"=== {filename} ===\n{text}\n")
    return "\n".join(sections)


if __name__ == "__main__":
    bundle = Path("build/report_bundle.txt")
    bundle.parent.mkdir(exist_ok=True)
    bundle.write_text(render(Path.cwd()), encoding="utf-8")
    receipt = {"sha256": hashlib.sha256(bundle.read_bytes()).hexdigest()}
    with Path(".export_runs.jsonl").open("a", encoding="utf-8") as stream:
        print(json.dumps(receipt), file=stream)
    print(f"Exported {bundle} ({bundle.stat().st_size} bytes)")
