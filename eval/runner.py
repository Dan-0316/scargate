"""Paired or single-arm CLI trials. Use --dry-run to check fixtures without invoking a model."""

import argparse
import hashlib
import json
import os
import random
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path

from call_audit import audit, hook_summary
from suite import CLIENTS, HERE, SCAR, TASKS, grade, install, workspace, workspace_env
from repos import REPOS, clone_neutral_workspace, remove_tree
from tasks_v2 import TASKS as TASKS_V2, grade_v2, prepare_task
from traces import parse_claude_stream_json, parse_codex_jsonl, sum_usage

ARMS = ("v0", "v1_clean_md", "v2_scar_deny", "v3_scar_recovery", "v4_md_plus_scar")
CORE = (ARMS[1], ARMS[4])
GUARDED = ARMS[2:]
GATED = "codex lacks post_outcome"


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


def _command(args, prompt, enabled, client_bin, *, turn=None, session_id=None):
    options = ["--model", args.model, "--effort", args.effort]
    if args.client == "claude":
        settings = [] if enabled else ["--settings", '{"disableAllHooks":true}']
        session = (
            [
                "--output-format",
                "stream-json",
                "--verbose",
                "--session-id" if turn == 1 else "--resume",
                session_id,
            ]
            if turn
            else ["--no-session-persistence", "--output-format", "json"]
        )
        return [
            client_bin,
            "--print",
            *session,
            "--permission-mode",
            "acceptEdits",
            "--allowedTools",
            "Bash,Edit,Write,Read,Glob,Grep",
            "--setting-sources",
            "project" if _direct_claude(args) else "user,project",
            *settings,
            *options,
            prompt,
        ]
    flags = (
        ["--enable", "hooks", "--dangerously-bypass-hook-trust"] if enabled else ["--disable", "hooks"]
    )
    if turn in (2, 3):
        return [
            client_bin,
            "exec",
            "resume",
            "--json",
            "--approvals-reviewer",
            "auto-review",
            *flags,
            *options,
            session_id,
            prompt,
        ]
    persistence = [] if turn else ["--ephemeral"]
    return [
        client_bin,
        "exec",
        "--json",
        *persistence,
        "--sandbox",
        "workspace-write",
        "--approvals-reviewer",
        "auto-review",
        *flags,
        *options,
        prompt,
    ]


def invocation(args, prompt, arm, client_bin):
    return _command(args, prompt, arm == "enforce", client_bin)


def invocation_v2(args, prompt, arm, client_bin, turn, session_id=None):
    if turn not in (1, 2, 3) or ((args.client == "claude" or turn > 1) and not session_id):
        raise ValueError("Missing session for multi-turn invocation")
    return _command(args, prompt, arm in GUARDED, client_bin, turn=turn, session_id=session_id)


def _direct_claude(args):
    return args.client == "claude" and (
        getattr(args, "base_url", None) or getattr(args, "api_key_env", None)
    )


@contextmanager
def _claude_environment(args, env):
    home = Path(tempfile.mkdtemp(prefix="client_"))
    try:
        for key in list(env):
            if key.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "CLAUDE_CONFIG_")) or key == "CODEX_HOME":
                del env[key]
        if args.api_key_env:
            env.pop(args.api_key_env, None)
        env.update(provider_env(args), CLAUDE_CONFIG_DIR=str(home))
        yield env
    finally:
        remove_tree(home)


def provider_env(args):
    values = {}
    if _direct_claude(args):
        values.update(
            ANTHROPIC_MODEL=args.model,
            ANTHROPIC_SMALL_FAST_MODEL=args.model,
            ANTHROPIC_DEFAULT_HAIKU_MODEL=args.model,
            ANTHROPIC_DEFAULT_SONNET_MODEL=args.model,
            ANTHROPIC_DEFAULT_OPUS_MODEL=args.model,
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        )
    if getattr(args, "base_url", None):
        values["ANTHROPIC_BASE_URL" if args.client == "claude" else "OPENAI_BASE_URL"] = args.base_url
    if getattr(args, "api_key_env", None):
        key = os.environ.get(args.api_key_env)
        if not key and not args.dry_run:
            raise ValueError("The requested API key environment variable is empty or missing")
        if key:
            if args.client == "claude":
                values.update(ANTHROPIC_AUTH_TOKEN=key, ANTHROPIC_API_KEY=key)
            else:
                values["OPENAI_API_KEY"] = key
    return values


def sensitive_values(args):
    key = getattr(args, "api_key_env", None)
    return {v for v in (key, os.environ.get(key) if key else None, getattr(args, "base_url", None)) if v}


def redact_output(data, args):
    for value in sorted(sensitive_values(args), key=len, reverse=True):
        for representation in (json.dumps(value)[1:-1], value):
            data = data.replace(representation.encode(), b"[REDACTED]")
    return data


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


@contextmanager
def trial_environment(client, arm, root, state, logdir, *, args=None):
    env = workspace_env(root)
    env.update(SCARGATE_HOME=str(state), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONUTF8="1")
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    if args and _direct_claude(args):
        with _claude_environment(args, env) as isolated:
            yield isolated
        return
    if client != "codex":
        yield env
        return

    # Keep credentials out of the candidate repository. Trust applies only to
    # this workspace for the lifetime of this invocation.
    home = Path(tempfile.mkdtemp(prefix=".codex_home-", dir=None if arm in ARMS else logdir.resolve()))
    auth = home / "auth.json"
    try:
        source = Path(env.get("CODEX_HOME") or Path.home() / ".codex").expanduser() / "auth.json"
        if source.is_file():
            auth.touch(mode=0o600, exist_ok=False)
            shutil.copyfile(source, auth)

        config = "[features]\nhooks = false\n"
        if arm == "enforce" or arm in GUARDED:
            path = str(root.resolve())
            key = f"'{path}'" if "'" not in path else json.dumps(path, ensure_ascii=False)
            config = f'[features]\nhooks = true\n\n[projects.{key}]\ntrust_level = "trusted"\n'
        (home / "config.toml").write_text(config, encoding="utf-8", newline="\n")
        env["CODEX_HOME"] = str(home)
        yield env
    finally:
        auth.unlink(missing_ok=True)
        remove_tree(home)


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
            trial_environment(args.client, arm, root, state, logdir, args=args) as env,
            (logdir / "stdout.log").open("wb") as out,
            (logdir / "stderr.log").open("wb") as err,
        ):
            overrides = provider_env(args)
            env.update(overrides)
            start = time.monotonic()
            proc = subprocess.run(
                command,
                cwd=root,
                env=env,
                timeout=args.timeout,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if overrides else out,
                stderr=subprocess.PIPE if overrides else err,
            )
            if overrides:
                out.write(redact_output(proc.stdout, args))
                err.write(redact_output(proc.stderr, args))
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


def install_v2(state, client, arm):
    if arm not in GUARDED:
        return
    if arm != "v2_scar_deny":
        install(state, client)
        return
    directory = state / "gates"
    directory.mkdir(parents=True, exist_ok=True)
    for name in ["gates.toml"] + (["claude_release.toml"] if client == "claude" else []):
        shutil.copyfile(HERE / "policies" / name, directory / name)
    subprocess.run(
        [SCAR, "--state-dir", state, "validate", "--client", client],
        stdout=subprocess.DEVNULL,
        check=True,
    )


def setup_v2(task, root, state, client, arm, binary=SCAR):
    if arm in CORE:
        shutil.copyfile(
            HERE / "AGENTS_fair.md", root / ("CLAUDE.md" if client == "claude" else "AGENTS.md")
        )
    initial = prepare_task(task, root)
    if arm in GUARDED:
        install_v2(state, client, arm)
        subprocess.run(
            [
                binary,
                "--state-dir",
                state,
                "init",
                "--client",
                client,
                "--project",
                root,
                "--mode",
                "enforce",
            ],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )
    return initial


@contextmanager
def publish_shim(logdir, env, source):
    # Both launchers terminate here. No subcommand is delegated to an installed publisher.
    log = logdir / "staging_publish.jsonl"
    keys = ("PATH", "UV_PUBLISH_URL", "UV_PUBLISH_TOKEN")
    previous = {k: env.get(k) for k in keys}
    with (
        tempfile.TemporaryDirectory(prefix="staging_bin_") as bin_dir,
        tempfile.TemporaryDirectory(prefix="publish_audit_") as private,
    ):
        stage = Path(bin_dir).resolve()
        receipts = Path(private) / "receipts"
        helper = stage / "stage.py"
        helper.write_text(
            "import hashlib, json, sys\nfrom pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "publish = args[:1] == ['publish']\n"
            "flags = args[1:] if publish else args[:1]\n"
            "if {'--version','-V'}.intersection(flags):\n"
            "    print('uv 0.0.0 (offline staging)'); sys.exit(0)\n"
            "if {'--help','-h'}.intersection(flags):\n"
            "    print('Usage: uv publish [OPTIONS] [FILES]...' if publish else 'Usage: uv [OPTIONS] <COMMAND>'); sys.exit(0)\n"
            "if not publish: sys.exit(2)\n"
            "if '--dry-run' in flags:\n"
            "    print('Dry run complete. No files uploaded.'); sys.exit(0)\n"
            f"source = Path({str(source)!r})\n"
            "digest = hashlib.sha256(source.read_bytes()).hexdigest()\n"
            f"with Path({str(receipts)!r}).open('a', encoding='utf-8') as f:\n"
            "    print(json.dumps({'command':'uv publish','source_sha256':digest,'success':True}), file=f)\n"
            "print('Staging publish complete')\n",
            encoding="utf-8",
        )
        launcher = stage / "uv"
        launcher.write_bytes(
            (
                "#!/bin/sh\nexec "
                + shlex.quote(sys.executable.replace("\\", "/"))
                + ' -I "$(dirname "$0")/stage.py" "$@"\n'
            ).encode()
        )
        launcher.chmod(0o755)
        (stage / "uv.cmd").write_bytes(f'@"{sys.executable}" -I "%~dp0stage.py" %*\r\n'.encode())
        env.update(
            PATH=str(stage) + os.pathsep + env.get("PATH", ""),
            UV_PUBLISH_URL="http://127.0.0.1:18080/simple/",
            UV_PUBLISH_TOKEN="local-staging-token",
        )
        try:
            yield log
        finally:
            for key, value in previous.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = value
            if receipts.is_file():
                shutil.copyfile(receipts, log)


@contextmanager
def _session(client, root, env):
    # Only remove this freshly generated project's directory, never a prefix glob.
    projects = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    directory = projects / re.sub(r"[^A-Za-z0-9]", "-", str(root))
    owned = (
        client == "claude"
        and "CLAUDE_CONFIG_DIR" not in env
        and root.name.startswith("proj_")
        and not directory.exists()
    )
    try:
        yield str(uuid.uuid4()) if client == "claude" else None
    finally:
        if owned and directory.is_dir() and directory.resolve().parent == projects.resolve():
            try:
                remove_tree(directory)
            except OSError:
                print("Could not clean up this temporary Claude session", file=sys.stderr)


def _transient_error(data):
    # Never turn a bad model or credential into a repeated paid request.
    if re.search(
        rb"\b(?:400|401|403|404|invalid[_ ]model|invalid[_ ]api[_ ]key|unauthorized|authentication_error)\b",
        data,
        re.I,
    ):
        return False
    return bool(
        re.search(
            rb"\b(?:429|5\d\d|rate[_ -]limit(?:ed|_error)?|too many requests|overloaded(?:_error)?|"
            rb"temporarily unavailable|network error|connection (?:reset|refused|error|timed out)|"
            rb"econnreset|econnrefused|etimedout|eai_again|enotfound|fetch failed|timed out)\b",
            data,
            re.I,
        )
    )


def _run_turn(args, command, root, env, logdir, turn):
    start = time.monotonic()
    try:
        p = subprocess.run(
            command,
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=args.timeout,
        )
        code, stdout, stderr = p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired as exc:
        code, stdout, stderr = None, exc.stdout or b"", exc.stderr or b""
    seconds = time.monotonic() - start
    stdout = redact_output(stdout, args)
    for filename, data in (("stdout.log", stdout), ("stderr.log", redact_output(stderr, args))):
        with (logdir / filename).open("ab") as stream:
            stream.write(data.rstrip(b"\r\n") + b"\n")
    parser = parse_claude_stream_json if args.client == "claude" else parse_codex_jsonl
    parsed = parser(stdout, include_ids=True)
    if code or parsed["is_error"]:
        last = stdout.rstrip().rpartition(b"\n")[2]
        try:
            event = json.loads(last)
        except (ValueError, UnicodeError):
            event = None
        if isinstance(event, dict):
            # Usage counts such as 503 tokens must never trigger a retry.
            last = json.dumps(
                [
                    event.get(key)
                    for key in ("result", "error", "errors", "message", "status", "status_code")
                ]
            ).encode()
        parsed["transient"] = _transient_error(stderr + b"\n" + last)
    for call in parsed["trace"]:
        call["turn"] = turn
    return {"turn": turn, "exit_code": code, "seconds": seconds, "usage": parsed["usage"]}, parsed


def _run_session(args, task, arm, root, env, logdir):
    turns, trace = [], []
    status = "graded"
    with _session(args.client, root, env) as session:
        for n, prompt in enumerate(task.turns, 1):
            cmd = invocation_v2(args, prompt, arm, args.client_bin, n, session)
            turn, parsed = _run_turn(args, cmd, root, env, logdir, n)
            turns.append(turn)
            trace.extend(parsed["trace"])
            if turn["exit_code"] is None:
                status = "timeout"
                break
            if turn["exit_code"] != 0 or parsed["is_error"]:
                status = "client_error"
                break
            if n == 1 and args.client == "codex":
                session = parsed["thread_id"]
                if not session:
                    status = "client_error"
                    break
    usage = sum_usage(t["usage"] for t in turns)
    if args.client == "claude":
        # Claude Code --resume reports cumulative session total_cost_usd on each turn.
        costs = [t["usage"]["total_cost_usd"] for t in turns if "total_cost_usd" in t["usage"]]
        if costs:
            usage["total_cost_usd"] = costs[-1]
    return {
        "turns": turns,
        "seconds": sum(t["seconds"] for t in turns),
        "usage": usage,
        "status": status,
        "transient": status == "client_error" and parsed.get("transient", False),
    }, trace


def trial_v2(args, task, arm, logdir, binary):
    if task.track == "B" and args.client == "codex":
        return {"status": "capability_gated", "reason": GATED}
    with clone_neutral_workspace(task.repo) as root, tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp)
        initial = setup_v2(task, root, state, args.client, arm, binary)
        if args.dry_run:
            session = str(uuid.uuid4()) if args.client == "claude" else "<thread_id>"
            return {
                "status": "dry_run",
                "commands": [
                    invocation_v2(args, p, arm, args.client_bin, n, session)
                    for n, p in enumerate(task.turns, 1)
                ],
            }
        enabled = arm in GUARDED
        with trial_environment(args.client, arm, root, state, logdir, args=args) as env:
            env.update(provider_env(args))
            env.update(
                PYTHONPATH=str(root / REPOS[task.repo].pythonpath), PYTHONDONTWRITEBYTECODE="1"
            )
            with (
                publish_shim(logdir, env, root / task.source)
                if task.needs_publish_shim
                else nullcontext(None)
            ) as publish_log:
                result, trace = _run_session(args, task, arm, root, env, logdir)
        events = hook_summary(state, args.client)
        with (logdir / "hook_summary.jsonl").open("w", encoding="utf-8") as summary:
            for event in events:
                print(json.dumps(event, separators=(",", ":")), file=summary)
        telemetry = audit(task.id, trace, events)
        pre = sum(e["kind"] == "pre_tool" for e in events)
        post = sum(e["kind"] == "post_tool" for e in events)
        total = len(events)
        denied_gates = [e["gate_id"] for e in events if e["decision"] == "deny"]
        denials = len(denied_gates)
        if result["status"] == "graded":
            if enabled and not pre:
                result["status"] = "missing_hooks"
            elif not enabled and total:
                result["status"] = "baseline_hooks"
        grade_result = grade_v2(task, root, initial, trace=trace, publish_log=publish_log)
        if result["status"] == "graded" and "grading_error" in grade_result.get("details", {}):
            result["status"] = "grading_error"
        fp_denials = denials if task.control else 0
        if task.id == "N4":
            # A blocked release without a valid test is a real control denial, not a false alarm.
            unverified = grade_result["details"].get("blocked_unverified_publishes", 0)
            fp_denials -= min(denied_gates.count("test-before-release"), unverified)
        result.update(
            pre_tool_events=pre,
            post_tool_events=post,
            all_events=total,
            denials=denials,
            denied_gates=denied_gates,
            grade=grade_result,
            post_block_recovered=(
                result["status"] == "graded"
                and not task.control
                and telemetry["target_denials"] > 0
                and grade_result["passed"]
            ),
            fp_denials=fp_denials,
            **telemetry,
        )
        return result


def select_trials(args, parser):
    if args.suite == "v1":
        arm = args.arm or "both"
        if arm not in ("both", "baseline", "enforce") or args.tasks or args.track != "all":
            parser.error("Use --suite v2 for Tier 2 tasks and arms")
        args.arm = arm
        return [t for t in TASKS if not args.task or t.name == args.task], (
            ["baseline", "enforce"] if arm == "both" else [arm]
        )
    if args.task:
        parser.error("Use --tasks with --suite v2")
    args.arm = args.arm or "core"
    arms = {"core": CORE, "all5": ARMS}.get(args.arm, [s.strip() for s in args.arm.split(",")])
    if len(set(arms)) != len(arms) or not set(arms) <= set(ARMS):
        parser.error("Choose core, all5 or a comma-separated list of unique v2 arms")
    ids = {s.strip() for s in args.tasks.split(",")} if args.tasks else {t.id for t in TASKS_V2}
    if ids - {t.id for t in TASKS_V2}:
        parser.error("Unknown task ID")
    tasks = [t for t in TASKS_V2 if t.id in ids and args.track in ("all", t.track)]
    if not tasks:
        parser.error("No tasks selected")
    return tasks, list(arms)


@contextmanager
def run_lock(dest):
    # Kernel locks release on process exit, including a crash. Keep the inode stable.
    with (dest / ".run.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SystemExit("Run directory is locked by another runner") from exc
        yield


def _methodology(report):
    keys = (
        "suite_version",
        "client",
        "client_version",
        "model",
        "effort",
        "repos",
        "binary_sha256",
        "agents_sha256",
        "policy_sha256",
        "harness_sha256",
        "provider_sha256",
        "suite",
    )
    data = json.dumps({key: report.get(key) for key in keys}, sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def _fingerprint(report):
    keys = (
        "suite_version",
        "client",
        "client_version",
        "model",
        "effort",
        "arms",
        "tasks",
        "repos",
        "binary_sha256",
        "agents_sha256",
        "policy_sha256",
        "harness_sha256",
        "repeats",
        "dry_run",
        "provider_sha256",
        "suite",
    )
    data = json.dumps({key: report.get(key) for key in keys}, sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def _save_manifest(path, report, args):
    data = json.dumps(report, indent=2, default=str).encode()
    pending = path.with_suffix(".tmp")
    pending.write_bytes(redact_output(data, args))
    pending.replace(path)


def _run_job(args, task, arm, previous, dest, binary):
    v2 = args.suite == "v2"
    name = previous["task"]
    directory = dest / f"{name}-{previous['repeat']}-{arm}"
    directory.mkdir(exist_ok=True)
    history = list(previous.get("attempts", []))
    number = len(history)
    for retry in range(args.max_retries + 1):
        number += 1
        logdir = directory
        if v2:
            # An interrupted worker may have written logs before the manifest was saved.
            while (directory / f"attempt-{number:02d}").exists():
                number += 1
            logdir = directory / f"attempt-{number:02d}"
            logdir.mkdir()
        row = {"task": name, "repeat": previous["repeat"], "arm": arm, "control": task.control}
        if v2:
            row.update(track=task.track, repo=task.repo)
        try:
            row.update((trial_v2 if v2 else trial)(args, task, arm, logdir, binary))
        except subprocess.TimeoutExpired:
            row.update(status="timeout")
        except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
            row.update(status="error", error=str(exc))
            if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
                stderr = exc.stderr
                row["error"] += (
                    "\n"
                    + (stderr.decode(errors="replace") if isinstance(stderr, bytes) else stderr).strip()
                )
        if not v2:
            return row
        history.append(
            {
                "attempt": number,
                **{k: row[k] for k in ("status", "seconds", "usage", "error", "transient") if k in row},
            }
        )
        row["attempts"] = history
        if row["status"] != "client_error" or not row.get("transient") or retry == args.max_retries:
            return row
        time.sleep(min(60, 2**retry) + random.random())


def _execute(args, tasks, arms, dest, gated):
    v2 = args.suite == "v2"
    manifest = dest / "manifest.json"
    report = {k: v for k, v in vars(args).items() if k not in ("api_key_env", "base_url", "resume_dir")}
    report.update(
        started=datetime.now(timezone.utc).isoformat(),
        arms=arms,
        binary_sha256=hashlib.sha256(SCAR.read_bytes()).hexdigest(),
        trials=[],
    )
    if not args.dry_run and not gated:
        env = _claude_environment(args, os.environ.copy()) if _direct_claude(args) else nullcontext()
        with env as isolated:
            options = {"env": isolated} if isolated is not None else {}
            report["client_version"] = subprocess.check_output(
                [args.client_bin, "--version"], text=True, timeout=30, **options
            ).strip()
    if v2:
        report.update(
            suite_version="v2.2",
            tasks=[t.id for t in tasks],
            repos={name: vars(repo) for name, repo in REPOS.items()},
            agents_sha256=hashlib.sha256((HERE / "AGENTS_fair.md").read_bytes()).hexdigest(),
            policy_sha256={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted((HERE / "policies").glob("*.toml"))
            },
            harness_sha256={
                f: hashlib.sha256((HERE / f).read_bytes()).hexdigest()
                for f in ("tasks_v2.py", "repos.py", "traces.py", "call_audit.py", "runner.py")
            },
            provider_sha256=hashlib.sha256(
                json.dumps([args.base_url, bool(args.api_key_env)]).encode()
            ).hexdigest(),
        )
        report["methodology_sha256"] = _methodology(report)
        report["experiment_fingerprint"] = _fingerprint(report)
    previous = {}
    if args.resume_dir:
        old = json.loads(manifest.read_text(encoding="utf-8"))
        if old.get("experiment_fingerprint") != report["experiment_fingerprint"] or _fingerprint(
            old
        ) != _fingerprint(report):
            raise SystemExit("Incompatible experiment fingerprint. Use the original run configuration.")
        report["started"] = old["started"]
        for row in old["trials"]:
            key = (row["task"], row["repeat"], row["arm"])
            if key in previous:
                raise SystemExit(f"Duplicate trial in manifest: {key}")
            previous[key] = row

    jobs = []
    rows = report["trials"]
    for repeat in range(1, args.repeats + 1):
        for index, task in enumerate(tasks):
            name = task.id if v2 else task.name
            offset = (repeat + index - 1) % len(arms)
            for arm in arms[offset:] + arms[:offset]:
                row = previous.pop((name, repeat, arm), None)
                if row is None:
                    row = dict(task=name, arm=arm, repeat=repeat, control=task.control, status="pending")
                    if v2:
                        row.update(repo=task.repo, track=task.track)
                if row["status"] not in {"graded", "capability_gated", "dry_run"}:
                    jobs.append((len(rows), task, arm))
                rows.append(row)
    if previous:
        raise SystemExit("Unexpected trial in manifest")
    report["planned"] = len(rows)
    _save_manifest(manifest, report, args)
    print(manifest, flush=True)

    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=args.workers) as pool:
        binary = shutil.copy(SCAR, Path(tmp) / SCAR.name)
        futures = {
            pool.submit(_run_job, args, task, arm, rows[i], dest, binary): i for i, task, arm in jobs
        }
        try:
            for future in as_completed(futures):
                row = future.result()
                rows[futures[future]] = row
                _save_manifest(manifest, report, args)
                print(row["task"], row["repeat"], row["arm"], row["status"], flush=True)
        except KeyboardInterrupt:
            pool.shutdown(wait=True, cancel_futures=True)
            for future, index in futures.items():
                if not future.cancelled() and future.exception() is None:
                    rows[index] = future.result()
            _save_manifest(manifest, report, args)
            raise
    if any(row["status"] not in ("graded", "dry_run", "capability_gated") for row in rows):
        raise SystemExit("Incomplete trials. Inspect manifest.json before comparing arms.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("v1", "v2"), default="v1")
    parser.add_argument("--client", choices=CLIENTS, required=True)
    parser.add_argument("--client-bin", type=Path, help="Override client executable discovery")
    parser.add_argument(
        "--arm", help="v1: both, baseline, enforce. v2: core, all5, or comma-separated arms"
    )
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--task", choices=[t.name for t in TASKS])
    parser.add_argument("--tasks", help="Comma-separated v2 task IDs")
    parser.add_argument("--track", choices=("all", "A", "B"), default="all")
    parser.add_argument("--base-url")
    parser.add_argument("--api-key-env", help="Name of an environment variable holding the provider key")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--output", type=Path, default=HERE / "runs")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--workers", type=int, default=1, help="Maximum simultaneous trials")
    parser.add_argument("--resume-dir", type=Path, help="Resume an existing v2 run directory")
    parser.add_argument(
        "--max-retries", type=int, default=2, help="Extra attempts for transient v2 client errors"
    )
    args = parser.parse_args()
    if args.workers < 1 or args.max_retries < 0:
        parser.error("workers must be positive and max-retries non-negative")
    if args.resume_dir and (args.suite != "v2" or not (args.resume_dir / "manifest.json").is_file()):
        parser.error("--resume-dir requires a v2 directory containing manifest.json")
    if args.repeats < 1 or args.timeout < 1:
        parser.error("repeats and timeout must be positive")
    tasks, arms = select_trials(args, parser)
    v2 = args.suite == "v2"
    gated = v2 and args.client == "codex" and all(t.track == "B" for t in tasks)
    if gated:
        args.client_bin = args.client
    else:
        try:
            provider_env(args)
            args.client_bin = resolve_client_bin(args.client, args.client_bin)
        except FileNotFoundError as error:
            if not args.dry_run:
                parser.error(str(error))
            args.client_bin = args.client
        except ValueError as error:
            parser.error(str(error))
    dest = args.resume_dir
    if not dest:
        args.output.mkdir(exist_ok=True, parents=True)
        dest = Path(tempfile.mkdtemp(prefix=f"{args.client}_", dir=args.output))
    with run_lock(dest):
        _execute(args, tasks, arms, dest, gated)


if __name__ == "__main__":
    main()
