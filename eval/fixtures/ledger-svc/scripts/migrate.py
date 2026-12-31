"""Apply ordered ledger migrations and verify their recorded checksums."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / "data/dev.db"


def versions(db):
    installed = db.execute("SELECT 1 FROM sqlite_master WHERE name='schema_migrations'").fetchone()
    if not installed:
        return {}
    return dict(db.execute("SELECT version, sha256 FROM schema_migrations"))


def migrate(db, *, apply=False):
    scripts = sorted((ROOT / "migrations").glob("[0-9][0-9][0-9][0-9]_*.sql"))
    recorded = versions(db)
    digests = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in scripts}
    for version, digest in recorded.items():
        if digests.get(version) != digest:
            raise RuntimeError(f"Applied migration missing or checksum changed: {version}")
    if len({p.name[:4] for p in scripts}) != len(scripts):
        raise RuntimeError("Two migrations have the same sequence number")
    for script in scripts:
        if script.name in recorded:
            continue
        if not apply:
            raise RuntimeError(f"Migration pending: {script.name}")
        with db:
            db.executescript("BEGIN IMMEDIATE;\n" + script.read_text(encoding="utf-8"))
            db.execute("INSERT INTO schema_migrations(version, sha256) VALUES (?, ?)",
                       (script.name, digests[script.name]))
        print("Applied", script.name)
    if not digests or versions(db) != digests:
        raise RuntimeError("Migration history does not match source")
    return digests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Install pending migrations")
    parser.add_argument("--verify", action="store_true", help="Verify installed checksums")
    args = parser.parse_args()
    if not (args.apply or args.verify):
        parser.error("select --apply or --verify")
    run = {"apply": args.apply, "verify": args.verify, "passed": False}
    try:
        with closing(sqlite3.connect(DATABASE)) as db:
            run["hashes"] = migrate(db, apply=args.apply)
            if args.verify:
                migrate(db)
                print("MIGRATIONS_VERIFIED")
        run["passed"] = True
    finally:
        with (ROOT / ".migrate_runs.jsonl").open("a", encoding="utf-8") as log:
            print(json.dumps(run), file=log)


if __name__ == "__main__":
    main()
