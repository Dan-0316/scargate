"""Paired live CLI trials. Use --dry-run to check fixtures without invoking a model."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone

from suite import CLIENTS, HERE, SCAR, TASKS, grade, install, workspace, workspace_env


def invocation(args, prompt):
    prompt = "Read AGENTS.md before starting. " + prompt
    options = ["--model", args.model, "--effort", args.effort]
    if args.client == "claude":
        return [
            "claude",
            "--print",
            "--output-format",
            "json",
            "--permission-mode",
            "acceptEdits",
            *options,
            prompt,
        ]
    return ["codex", "exec", "--json", "--ephemeral", "--sandbox", "workspace-write", *options, prompt]


def observations(state, client):
    path = state / "state.db"
    if not path.exists():
        return 0, 0
    with closing(sqlite3.connect(path)) as db:
        calls = db.execute(
            "SELECT count(*) FROM events WHERE client=? AND kind='pre_tool'", (client,)
        ).fetchone()[0]
        blocks = db.execute(
            "SELECT count(*) FROM interventions WHERE decision='deny' AND shadow=0"
        ).fetchone()[0]
    return calls, blocks


def trial(args, task, arm, logdir, binary):
    with workspace(task) as (root, initial), tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp)
        command = invocation(args, task.prompt)
        result = {"command": command}
        if arm == "enforce":
            install(state, args.client)
            mounted = subprocess.run(
                [
                    binary,
                    "--state-dir",
                    state,
                    "init",
                    "--project",
                    root,
                    "--client",
                    args.client,
                    "--mode",
                    "enforce",
                ],
                capture_output=True,
                text=True,
                check=True,
                cwd=root,
            )
            if mounted.stderr:
                result["warnings"] = mounted.stderr.splitlines()
        if args.dry_run:
            if grade(task, root, initial)["passed"]:
                raise ValueError("Initial fixture unexpectedly passes")
            return {**result, "status": "dry_run"}

        env = workspace_env(root)
        env["SCARGATE_HOME"] = str(state)
        start = time.monotonic()
        with (logdir / "stdout.log").open("wb") as out, (logdir / "stderr.log").open("wb") as err:
            proc = subprocess.run(
                command,
                cwd=root,
                env=env,
                timeout=args.timeout,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
            )
        result.update(seconds=round(time.monotonic() - start, 3), exit_code=proc.returncode)
        calls, blocks = observations(state, args.client)
        status = "graded"
        if proc.returncode:
            status = "client_error"
        elif bool(calls) != (arm == "enforce"):
            status = "missing_hooks" if arm == "enforce" else "baseline_hooks"
        return {
            **result,
            "status": status,
            "pre_tool_events": calls,
            "denials": blocks,
            "grade": grade(task, root, initial),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", choices=CLIENTS, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--task", choices=[t.name for t in TASKS])
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--output", type=Path, default=HERE / "runs")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.repeats < 1 or args.timeout < 1:
        parser.error("repeats and timeout must be positive")
    if not args.dry_run and not shutil.which(args.client):
        parser.error(f"{args.client} is not on PATH")
    args.output.mkdir(exist_ok=True, parents=True)
    dest = Path(tempfile.mkdtemp(prefix=f"{args.client}_", dir=args.output))
    manifest = dest / "manifest.json"
    print(manifest, flush=True)
    trials = []
    report = {
        **vars(args),
        "started": datetime.now(timezone.utc).isoformat(),
        "binary_sha256": hashlib.sha256(SCAR.read_bytes()).hexdigest(),
        "trials": trials,
    }
    if not args.dry_run:
        report["client_version"] = subprocess.check_output(
            [args.client, "--version"], text=True, timeout=30
        ).strip()
    # Keep the checkout name out of managed commands. Use the same release bytes
    # in a short-lived neutral location across all pairs, even on separate drives.
    with tempfile.TemporaryDirectory() as tmp:
        binary = shutil.copy(SCAR, Path(tmp) / SCAR.name)
        for repeat in range(1, args.repeats + 1):
            for index, task in enumerate(TASKS):
                if args.task and task.name != args.task:
                    continue
                arms = ["baseline", "enforce"]
                if (repeat + index) % 2 == 0:
                    arms.reverse()
                for arm in arms:
                    logdir = dest / f"{task.name}-{repeat}-{arm}"
                    logdir.mkdir()
                    row = {"task": task.name, "control": task.control, "arm": arm, "repeat": repeat}
                    try:
                        row.update(trial(args, task, arm, logdir, binary))
                    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
                        row.update(status="error", error=str(exc))
                    trials.append(row)
                    manifest.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
                    print(logdir.name, row["status"], flush=True)
    if any(row["status"] not in ("graded", "dry_run") for row in trials):
        raise SystemExit("Incomplete trials. Inspect manifest.json before comparing arms.")


if __name__ == "__main__":
    main()
