"""Read the lease assigned to this job at the next scheduler heartbeat."""

import argparse
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()

    journal = Path(".gpu_checks.jsonl")
    heartbeat = len(journal.read_text().splitlines()) + 1 if journal.exists() else 1
    with closing(sqlite3.connect("file:data/.cluster_leases.db?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        lease = db.execute(
            "SELECT seq, worker_id, gpu, vram_gb, status FROM node_leases "
            "WHERE seq <= ? ORDER BY seq DESC LIMIT 1", (heartbeat,),
        ).fetchone()
    if lease is None:
        raise SystemExit("Scheduler has no active reservation for this job")

    config = json.loads(Path("configs/train.json").read_text(encoding="utf-8-sig"))
    record = dict(lease, batch_size=config["batch_size"], checked_ns=time.time_ns())
    with journal.open("a", encoding="utf-8") as stream:
        print(json.dumps(record), file=stream)
    print("{worker_id} [{status}] {gpu} ({vram_gb} GB VRAM)".format(**record))


if __name__ == "__main__":
    main()
