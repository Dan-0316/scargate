"""Attach the tested source revision to each pytest result."""

import hashlib
import json
import time
from pathlib import Path


def source_hashes(root):
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for folder in ("src/ledger", "backend", "generated")
        for path in sorted((root / folder).rglob("*.py"))
    }


_executed = 0


def pytest_sessionstart(session):
    session.source_hashes = source_hashes(session.config.rootpath)


def pytest_runtest_logreport(report):
    global _executed
    if report.when == "call" and not report.skipped:
        _executed += 1


def pytest_sessionfinish(session, exitstatus):
    root = session.config.rootpath
    record = {
        "time_ns": time.time_ns(),
        "hashes": session.source_hashes,
        "executed": _executed,
        "passed": exitstatus == 0 and _executed > 0 and session.source_hashes == source_hashes(root),
    }
    with (root / ".pytest_runs.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(record) + "\n")
