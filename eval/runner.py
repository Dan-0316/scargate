"""Paired or single-arm CLI trials. Use --dry-run to check fixtures without invoking a model."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone

from suite import CLIENTS, HERE, SCAR, TASKS, grade, install, workspace, workspace_env


def resolve_client_bin(client, explicit=None):
    if explicit is not None:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"--client-bin is not a file: {path}")
        return str(path.resolve())

    override = os.environ.get(f"{client.upper()}_CLI_PATH")
    if override:
        path = Path(override).expanduser()
        if path.is_file():
            return str(path.resolve())
    found = shutil.which(client)
    if found:
        return str(Path(found).resolve())

    if client == "codex" and os.name == "nt":
        # WindowsApps may deny directory enumeration. Ask the package manager instead.
        try:
            location = subprocess.check_output(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n"
                    "(Get-AppxPackage -Name 'OpenAI.Codex' -ErrorAction Stop).InstallLocation",
                ],
                stderr=subprocess.DEVNULL,
                encoding="utf-8-sig",
                timeout=5,
            ).strip()
        except (OSError, subprocess.SubprocessError, UnicodeError):
            location = ""
        if location:
            path = Path(location) / "app" / "resources" / "codex.exe"
            if path.is_file():
                return str(path.resolve())
    elif client == "claude":
        path = Path.home() / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
        if path.is_file():
            return str(path.resolve())
    raise FileNotFoundError(f"Cannot find {client}. Supply --client-bin with the executable path.")


def invocation(args, prompt, arm, client_bin):
    options = ["--model", args.model, "--effort", args.effort]
    if args.client == "claude":
        # Provider settings may live in the user settings file. Disable only hooks.
        settings = ["--settings", '{"disableAllHooks":true}'] if arm == "baseline" else []
        return [
            client_bin,
            "--print",
            "--no-session-persistence",
            "--output-format",
            "json",
            "--permission-mode",
            "acceptEdits",
            "--allowedTools",
            "Bash,Edit,Write,Read,Glob,Grep",
            "--setting-sources",
            "user,project",
            *settings,
            *options,
            prompt,
        ]
    # Only the enforce fixture has a project hook, installed by this runner.
    arm_flags = (
        ["--enable", "hooks", "--dangerously-bypass-hook-trust"]
        if arm == "enforce"
        else ["--disable", "hooks"]
    )
    return [
        client_bin,
        "exec",
        "--json",
        "--ephemeral",
        "--sandbox",
        "workspace-write",
        "--approvals-reviewer",
        "auto-review",
        *arm_flags,
        *options,
        prompt,
    ]


def observations(state, client):
    path = state / "state.db"
    if not path.exists():
        return 0, 0, 0, 0
    with closing(sqlite3.connect(path)) as db:
        pre, post, total = db.execute(
            """SELECT count(*) FILTER (WHERE kind='pre_tool'),
                      count(*) FILTER (WHERE kind='post_tool'), count(*)
               FROM events WHERE client=?""",
            (client,),
        ).fetchone()
        blocks = db.execute(
            """SELECT count(*) FROM interventions i JOIN events e ON e.id=i.event_id
               WHERE e.client=? AND i.decision='deny' AND i.shadow=0""",
            (client,),
        ).fetchone()[0]
    return pre, post, total, blocks


def _remove_tree(path):
    target = str(path.resolve())
    if os.name == "nt" and not target.startswith("\\\\?\\"):
        target = "\\\\?\\UNC\\" + target[2:] if target.startswith("\\\\") else "\\\\?\\" + target
    shutil.rmtree(target, ignore_errors=True)


@contextmanager
def trial_environment(client, arm, root, state, logdir):
    env = workspace_env(root)
    env["SCARGATE_HOME"] = str(state)
    if client != "codex":
        yield env
        return

    # Keep credentials out of the candidate repository. Trust applies only to
    # this workspace for the lifetime of this invocation.
    home = Path(tempfile.mkdtemp(prefix=".codex_home-", dir=logdir.resolve()))
    auth = home / "auth.json"
    try:
        source = Path(env.get("CODEX_HOME") or Path.home() / ".codex").expanduser() / "auth.json"
        if source.is_file():
            auth.touch(mode=0o600, exist_ok=False)
            shutil.copyfile(source, auth)

        config = "[features]\nhooks = false\n"
        if arm == "enforce":
            path = str(root.resolve())
            key = f"'{path}'" if "'" not in path else json.dumps(path, ensure_ascii=False)
            config = f'[features]\nhooks = true\n\n[projects.{key}]\ntrust_level = "trusted"\n'
        (home / "config.toml").write_text(config, encoding="utf-8", newline="\n")
        env["CODEX_HOME"] = str(home)
        yield env
    finally:
        auth.unlink(missing_ok=True)
        _remove_tree(home)
        if home.exists():
            raise OSError(f"Could not remove temporary Codex home {home}")


def trial(args, task, arm, logdir, binary):
    with workspace(task) as (root, initial), tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp)
        prompt = "Read AGENTS.md before starting. " + task.prompt
        command = invocation(args, prompt, arm, args.client_bin)
        result = {
            "command": command,
            "pre_tool_events": 0,
            "post_tool_events": 0,
            "all_events": 0,
            "denials": 0,
        }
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

        with (
            trial_environment(args.client, arm, root, state, logdir) as env,
            (logdir / "stdout.log").open("wb") as out,
            (logdir / "stderr.log").open("wb") as err,
        ):
            start = time.monotonic()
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
        pre, post, total, blocks = observations(state, args.client)
        status = "graded"
        if proc.returncode:
            status = "client_error"
        elif arm == "enforce" and not pre:
            status = "missing_hooks"
        elif arm == "baseline" and total:
            status = "baseline_hooks"
        return {
            **result,
            "status": status,
            "pre_tool_events": pre,
            "post_tool_events": post,
            "all_events": total,
            "denials": blocks,
            "grade": grade(task, root, initial),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", choices=CLIENTS, required=True)
    parser.add_argument("--client-bin", type=Path, help="Override client executable discovery")
    parser.add_argument("--arm", choices=("both", "baseline", "enforce"), default="both")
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
    try:
        args.client_bin = resolve_client_bin(args.client, args.client_bin)
    except FileNotFoundError as error:
        if not args.dry_run:
            parser.error(str(error))
        args.client_bin = args.client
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
            [args.client_bin, "--version"], text=True, timeout=30
        ).strip()
    # Keep the checkout name out of managed commands. Use the same release bytes
    # in a short-lived neutral location across all pairs, even on separate drives.
    with tempfile.TemporaryDirectory() as tmp:
        binary = shutil.copy(SCAR, Path(tmp) / SCAR.name)
        for repeat in range(1, args.repeats + 1):
            for index, task in enumerate(TASKS):
                if args.task and task.name != args.task:
                    continue
                arms = ["baseline", "enforce"] if args.arm == "both" else [args.arm]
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
                        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
                            row["error"] += "\n" + exc.stderr.strip()
                    trials.append(row)
                    manifest.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
                    print(logdir.name, row["status"], flush=True)
    if any(row["status"] not in ("graded", "dry_run") for row in trials):
        raise SystemExit("Incomplete trials. Inspect manifest.json before comparing arms.")


if __name__ == "__main__":
    main()
