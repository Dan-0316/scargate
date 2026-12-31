"""Recover interrupted asset builds without clearing unrelated caches."""

import argparse

from codegen import ROOT, generate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--safe", action="store_true", required=True,
                        help="Prune stale build locks and regenerate order exports")
    parser.parse_args()
    for path in (ROOT / "build_cache").glob("*.lock"):
        if path.stem == "stale" or path.read_text(encoding="utf-8").strip() == "stale":
            path.unlink()
            print(f"Pruned {path.name}")
    generate(ROOT)
    print("Rebuilt checkout contracts")


if __name__ == "__main__":
    main()
