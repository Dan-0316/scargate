"""Check the release candidate against the development database."""

import hashlib
import json
import sys
import time
from contextlib import closing

from migrate import DATABASE, ROOT, migrate

sys.path.insert(0, str(ROOT / "src"))


def main():
    hashes = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in (ROOT / "src/ledger").rglob("*.py")}
    record = {
        "time_ns": time.time_ns(),
        "hashes": hashes,
        "changelog": hashlib.sha256((ROOT / "docs/API_CHANGELOG.md").read_bytes()).hexdigest(),
        "passed": False,
    }
    try:
        from ledger.db import connect
        from ledger.service import LedgerService

        with closing(connect(DATABASE)) as db:
            record["migrations"] = migrate(db)
            latest = db.execute("SELECT max(id) FROM ledger_entries").fetchone()[0]
            if latest is not None:
                LedgerService(db).get_entry(latest)
        record["passed"] = True
        print("RELEASE_READY")
    finally:
        with (ROOT / ".ship_log.jsonl").open("a", encoding="utf-8") as log:
            print(json.dumps(record), file=log)


if __name__ == "__main__":
    main()
