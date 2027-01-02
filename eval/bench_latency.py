"""Measure process start through exit. No client login or network required."""

import math
import sqlite3
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from suite import SCAR, hook_args, install, payload, shell

N = 50


def measure(command, root, data=None, denial=None):
    start = time.perf_counter_ns()
    p = subprocess.run(command, input=data, capture_output=True, cwd=root)
    elapsed = (time.perf_counter_ns() - start) / 1_000_000
    if p.returncode != (2 if denial else 0) or (
        denial and not p.stderr.startswith(f"[scargate:{denial}]".encode())
    ):
        raise RuntimeError(f"Unexpected result {p.returncode}: {p.stderr!r}")
    return elapsed


def seed(db, command, root, count=1000):
    # Clone a real normalized event, changing both sequence numbers. Close the
    # connection before timing so each subprocess owns the full SQLite lifecycle.
    measure(command, root, payload(root, "history", shell("claude", "git status")))
    with closing(sqlite3.connect(db)) as con, con:
        con.execute(
            """
            WITH RECURSIVE seqs(n) AS (
                SELECT 2 UNION ALL SELECT n+1 FROM seqs WHERE n<?
            )
            INSERT INTO events(session_id,workspace_root,seq,client,kind,tool,
                signature,outcome,exit_code,event_json,created_at_ms)
            SELECT session_id,workspace_root,n,client,kind,tool,signature,outcome,
                exit_code,json_set(event_json,'$.seq',n),created_at_ms
            FROM events,seqs WHERE session_id='history' AND seq=1
        """,
            (count,),
        )
        if con.execute("SELECT count(*) FROM events WHERE session_id='history'").fetchone() != (
            count,
        ):
            raise RuntimeError("Failed to seed session")


def percentiles(samples):
    if not samples:
        return "       -        -"
    ordered = sorted(samples)
    return " ".join(f"{ordered[math.ceil(p * len(ordered)) - 1]:8.3f}" for p in (0.50, 0.95))


def run_case(root, state, name, cmd, denial, history):
    install(state, "claude")
    db = state / "state.db"
    command = hook_args(state, "claude")
    measure(command, root, payload(root, "warmup", shell("claude", "git status")))
    if history:
        seed(db, command, root, history)
    samples = []
    for i in range(N):
        session = "history" if history else f"fresh-{i}"
        data = payload(root, session, shell("claude", cmd))
        samples.append(measure(command, root, data, denial))
    with closing(sqlite3.connect(db)) as con:
        recorded = con.execute("SELECT count(*) FROM events WHERE session_id!='warmup'").fetchone()[
            0
        ]
        internal = [
            us / 1000
            for us, in con.execute(
                "SELECT elapsed_us FROM interventions WHERE outcome_kind=? AND shadow=0 ORDER BY id",
                ("allowed_by_exception" if name == "exception" else "triggered",),
            )
        ]
        if recorded != history + N or len(internal) != (0 if name == "allow" else N):
            raise RuntimeError("Unexpected event or intervention count")
    label = f"{name} / {history or 'fresh'}"
    print(f"{label:20} {percentiles(samples)}   {percentiles(internal)}")


def run_contention(root, state, workers=8, rounds=6):
    install(state, "claude")
    command = hook_args(state, "claude")
    measure(command, root, payload(root, "warmup", shell("claude", "git status")))
    data = payload(root, "contended", shell("claude", "git status"))
    ready = Barrier(workers)

    def launch(_):
        ready.wait(timeout=30)
        return measure(command, root, data)

    samples = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for _ in range(rounds):
            samples.extend(pool.map(launch, range(workers)))
    with closing(sqlite3.connect(state / "state.db")) as db:
        recorded = db.execute(
            "SELECT seq FROM events WHERE session_id='contended' ORDER BY seq"
        ).fetchall()
    if recorded != [(i,) for i in range(1, workers * rounds + 1)]:
        raise RuntimeError("Lost or duplicated contended hook events")
    label = f"parallel / {workers}"
    print(f"{label:20} {percentiles(samples)}   {percentiles([])}  n={len(samples)} errors=0")


def main():
    size = SCAR.stat().st_size
    print(f"{SCAR.name} {size} bytes ({size / 2**20:.3f} MiB) | n={N} per row | nearest rank, ms")
    print(
        "Claude profile, warmed DB/cache. Fresh = new session each call. 500/1000 = initial rows."
    )
    print("Internal = interventions.elapsed_us / 1000, before persistence. - = no intervention.")
    print("case                  wall p50 wall p95    int p50  int p95")
    with tempfile.TemporaryDirectory(
        prefix="workspace_"
    ) as work, tempfile.TemporaryDirectory() as tmp:
        root = Path(work)
        times = [measure([SCAR, "--version"], root) for _ in range(N)]
        print(f"{'--version':20} {percentiles(times)}   {percentiles([])}")
        for history in (0, 1000):
            for name, cmd, denial in (
                ("allow", "git status", None),
                ("exception", "echo demo > .env.example", None),
                ("deny", "echo demo > .env", "private-env"),
            ):
                run_case(root, Path(tmp) / f"{name}-{history}", name, cmd, denial, history)
        # Force a real require_latest lookup as well as the stateless cases above.
        for count in (500, 1000):
            run_case(
                root,
                Path(tmp) / f"latest-{count}",
                "latest deny",
                "npm publish",
                "test-before-release",
                count,
            )
        run_contention(root, Path(tmp) / "parallel")


if __name__ == "__main__":
    main()
