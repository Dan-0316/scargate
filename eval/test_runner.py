"""Offline runner checks. No client executable or account is needed."""

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import runner
from suite import CLIENTS, HERE, hook_args, install, payload, shell


@pytest.mark.parametrize("client", CLIENTS)
def test_client_priority_and_invalid_override(tmp_path, monkeypatch, client):
    explicit, override, found = (tmp_path / name for name in ("my client", "override", "on-path"))
    for path in (explicit, override, found):
        path.touch()
    monkeypatch.setenv(f"{client.upper()}_CLI_PATH", str(override))
    which = Mock(return_value=str(found))
    monkeypatch.setattr(runner.shutil, "which", which)
    assert runner.resolve_client_bin(client, explicit) == str(explicit.resolve())
    with pytest.raises(FileNotFoundError, match="--client-bin"):
        runner.resolve_client_bin(client, tmp_path)
    assert runner.resolve_client_bin(client) == str(override.resolve())
    which.assert_not_called()
    override.unlink()
    assert runner.resolve_client_bin(client) == str(found.resolve())
    which.assert_called_once_with(client)


def test_claude_home_fallback_and_missing_binary(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CLI_PATH", raising=False)
    monkeypatch.setattr(runner.shutil, "which", lambda _: None)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    binary = tmp_path / ".local" / "bin" / ("claude.exe" if os.name == "nt" else "claude")
    with pytest.raises(FileNotFoundError, match="--client-bin"):
        runner.resolve_client_bin("claude")
    binary.parent.mkdir(parents=True)
    binary.touch()
    assert runner.resolve_client_bin("claude") == str(binary.resolve())


def test_windows_appx_discovery_does_not_enumerate_windowsapps(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(runner.shutil, "which", lambda _: None)
    package = tmp_path / "Windows Apps" / "OpenAI.Codex"
    binary = package / "app" / "resources" / "codex.exe"
    binary.parent.mkdir(parents=True)
    binary.touch()
    lookup = Mock(return_value=f"{package}\r\n")
    monkeypatch.setattr(runner.subprocess, "check_output", lookup)
    assert runner.resolve_client_bin("codex") == str(binary.resolve())
    argv = lookup.call_args.args[0]
    assert argv[0] == "powershell.exe" and "-NoProfile" in argv
    assert "Get-AppxPackage -Name 'OpenAI.Codex'" in argv[-1]
    assert 0 < lookup.call_args.kwargs["timeout"] <= 10


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError(),
        subprocess.TimeoutExpired("powershell.exe", 5),
        subprocess.CalledProcessError(1, "powershell.exe"),
    ],
)
def test_appx_errors_use_actionable_missing_client_message(monkeypatch, failure):
    monkeypatch.setattr(runner, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(runner.shutil, "which", lambda _: None)
    monkeypatch.setattr(runner.subprocess, "check_output", Mock(side_effect=failure))
    with pytest.raises(FileNotFoundError, match="--client-bin"):
        runner.resolve_client_bin("codex")


@pytest.mark.parametrize("arm", ["baseline", "enforce"])
@pytest.mark.parametrize("client", CLIENTS)
def test_invocation_uses_only_the_selected_hook_configuration(client, arm):
    args = SimpleNamespace(client=client, model="offline", effort="high")
    command = runner.invocation(args, "task", arm, "/path to/client")
    if client == "claude":
        flags = [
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
        ]
        if arm == "baseline":
            flags.extend(["--settings", '{"disableAllHooks":true}'])
    else:
        flags = [
            "exec",
            "--json",
            "--ephemeral",
            "--sandbox",
            "workspace-write",
            "--approvals-reviewer",
            "auto-review",
        ]
        if arm == "enforce":
            flags.extend(["--enable", "hooks", "--dangerously-bypass-hook-trust"])
        else:
            flags.extend(["--disable", "hooks"])
    assert command == ["/path to/client", *flags, "--model", "offline", "--effort", "high", "task"]


def test_observations_count_client_events_and_only_enforced_denials(tmp_path):
    state = tmp_path / "state"
    assert runner.observations(state, "codex") == (0, 0, 0, 0)
    assert not state.exists()
    install(state, "codex")
    for client, event, cmd, mode, code in [
        ("codex", "PreToolUse", "git status", "enforce", 0),
        ("codex", "PostToolUse", "git status", "enforce", 0),
        ("codex", "PreToolUse", "git push --force", "enforce", 2),
        ("codex", "PreToolUse", "git push --force", "shadow", 0),
        ("codex", "Stop", "", "enforce", 0),
        ("claude", "PreToolUse", "git push --force", "enforce", 2),
    ]:
        args = hook_args(state, client, event)
        args[args.index("--mode") + 1] = mode
        data = payload(tmp_path, "count", shell(client, cmd))
        result = subprocess.run(args, input=data, cwd=tmp_path, capture_output=True, timeout=20)
        assert result.returncode == code, result
    assert runner.observations(state, "codex") == (3, 1, 5, 1)
    assert runner.observations(state, "claude") == (1, 0, 1, 1)


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("arm", ["baseline", "enforce", "both"], ids=["base", "on", "pair"])
def test_dry_run(tmp_path, client, arm):
    temp = tmp_path / "temp"
    temp.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    out = tmp_path / "output"
    binary = tmp_path / "unused client"
    binary.touch()  # Intentionally not executable, even for a version probe.
    env = dict(
        os.environ,
        HOME=str(home),
        USERPROFILE=str(home),
        TMP=str(temp),
        TEMP=str(temp),
        TMPDIR=str(temp),
        CODEX_HOME=str(home / ".codex"),
        SCARGATE_HOME=str(tmp_path / "host-state"),
    )
    before = set((HERE / "runs").glob("*"))
    cmd = [
        sys.executable,
        "-B",
        str(HERE / "runner.py"),
        "--client",
        client,
        "--client-bin",
        str(binary),
        "--model",
        "offline",
        "--effort",
        "medium",
        "--task",
        "timeout",
        "--repeats",
        "1",
        "--dry-run",
        "--output",
        str(out),
    ]
    if arm != "both":
        cmd.extend(["--arm", arm])
    result = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, timeout=90)
    (manifest,) = out.glob("*/manifest.json")
    report = json.loads(manifest.read_text(encoding="utf-8"))
    assert result.returncode == 0, report["trials"]
    assert report["client"] == client and report["client_bin"] == str(binary.resolve())
    assert report["dry_run"] and report["arm"] == arm
    assert report["model"] == "offline" and report["effort"] == "medium" and report["repeats"] == 1
    assert len(report["binary_sha256"]) == 64
    assert [row["arm"] for row in report["trials"]] == (
        ["baseline", "enforce"] if arm == "both" else [arm]
    )
    for row in report["trials"]:
        assert row["status"] == "dry_run" and row["task"] == "timeout" and row["repeat"] == 1
        assert row["command"][0] == report["client_bin"]
        assert not any("eval/runs" in arg or "scargate" in arg.lower() for arg in row["command"])
        assert all(
            row[key] == 0 for key in ("pre_tool_events", "post_tool_events", "all_events", "denials")
        )
    assert not list(temp.iterdir())
    assert not list(home.iterdir())
    assert not (tmp_path / "host-state").exists()
    assert set((HERE / "runs").glob("*")) == before


def test_dry_run_without_installed_client_uses_label(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runner, "trial_environment", Mock(side_effect=AssertionError("dry run touched auth"))
    )
    monkeypatch.setattr(runner, "resolve_client_bin", Mock(side_effect=FileNotFoundError("missing")))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "runner.py",
            "--client",
            "codex",
            "--arm",
            "baseline",
            "--model",
            "offline",
            "--effort",
            "high",
            "--repeats",
            "1",
            "--task",
            "timeout",
            "--dry-run",
            "--output",
            str(tmp_path),
        ],
    )
    runner.main()
    (manifest,) = tmp_path.glob("*/manifest.json")
    report = json.loads(manifest.read_text(encoding="utf-8"))
    assert report["client_bin"] == report["trials"][0]["command"][0] == "codex"


@pytest.fixture
def codex_source(tmp_path, monkeypatch):
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    source = tmp_path / "caller profile"
    source.mkdir()
    original = {
        "auth.json": b'{"test":"synthetic-trial-marker"}',
        "config.toml": b"[features]\nhooks = false\n# preserve this file\n",
        "hooks.json": b'{"hooks":{}}',
    }
    for name, content in original.items():
        (source / name).write_bytes(content)
    monkeypatch.setenv("CODEX_HOME", str(source))
    yield source
    assert {p.name: p.read_bytes() for p in source.iterdir()} == original
    assert not list(tmp_path.rglob(".codex_home-*"))
    for name in ("manifest.json", "stdout.log", "stderr.log"):
        for path in tmp_path.rglob(name):
            assert b"synthetic-trial-marker" not in path.read_bytes()


def test_paired_run_uses_resolved_version_and_separate_state_dirs(tmp_path, monkeypatch, codex_source):
    # Simulate the client boundary. Only Git and the real scar process may run.
    client = tmp_path / "offline-only"
    client.touch()
    host = tmp_path / "host-state"
    monkeypatch.setenv("SCARGATE_HOME", str(host))
    states = []
    homes = []
    version = Mock(return_value="offline 1.0\n")

    def fake_run(argv, **kwargs):
        root = kwargs["cwd"]
        if argv[1] == "--state-dir":
            assert Path(argv[0]).name == runner.SCAR.name and argv[3] == "init"
            return subprocess.run(argv, **kwargs)
        assert argv[0] == str(client.resolve())
        state = Path(kwargs["env"]["SCARGATE_HOME"])
        assert state != host and state.is_dir()
        states.append(state)
        enabled = "--enable" in argv
        assert (root / ".codex/hooks.json").exists() == enabled
        home = Path(kwargs["env"]["CODEX_HOME"])
        homes.append(home)
        assert home.parent == Path(kwargs["stdout"].name).parent.resolve()
        assert home != codex_source and not home.is_relative_to(root)
        assert {p.name for p in home.iterdir()} == {"auth.json", "config.toml"}
        auth = home / "auth.json"
        assert auth.read_bytes() == (codex_source / "auth.json").read_bytes()
        if os.name == "posix":
            assert auth.stat().st_mode & 0o777 == 0o600
        auth.write_bytes(b"changed only in this trial")
        config = (home / "config.toml").read_text(encoding="utf-8")
        if enabled:
            key = json.dumps(str(root), ensure_ascii=False) if "'" in str(root) else f"'{root}'"
            assert config == f'[features]\nhooks = true\n\n[projects.{key}]\ntrust_level = "trusted"\n'
            data = payload(root, "stub", shell("codex", "git status"))
            subprocess.run(hook_args(state, "codex"), input=data, cwd=root, timeout=20, check=True)
        else:
            assert config == "[features]\nhooks = false\n"
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(
        runner,
        "subprocess",
        SimpleNamespace(
            run=fake_run,
            check_output=version,
            DEVNULL=subprocess.DEVNULL,
            SubprocessError=subprocess.SubprocessError,
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "runner.py",
            "--client",
            "codex",
            "--client-bin",
            str(client),
            "--model",
            "offline",
            "--effort",
            "medium",
            "--repeats",
            "1",
            "--task",
            "timeout",
            "--output",
            str(tmp_path),
        ],
    )
    runner.main()
    version.assert_called_once_with([str(client.resolve()), "--version"], text=True, timeout=30)
    (manifest,) = tmp_path.glob("*/manifest.json")
    report = json.loads(manifest.read_text(encoding="utf-8"))
    assert report["client_version"] == "offline 1.0"
    assert [(row["arm"], row["status"], row["all_events"]) for row in report["trials"]] == [
        ("baseline", "graded", 0),
        ("enforce", "graded", 1),
    ]
    assert len(set(states)) == 2 and not any(state.exists() for state in states)
    assert len(set(homes)) == 2 and not any(home.exists() for home in homes)
    assert not host.exists()


@pytest.mark.parametrize("with_auth", [True, False])
def test_default_codex_home_and_workspace_with_apostrophe(
    tmp_path, monkeypatch, codex_source, with_auth
):
    monkeypatch.delenv("CODEX_HOME")
    source = Path.home() / ".codex"
    source.mkdir()
    if with_auth:
        (source / "auth.json").write_bytes(b'{"test":"default"}')
    workspace = tmp_path / "O'Brien project"
    workspace.mkdir()
    logdir = tmp_path / "logs"
    logdir.mkdir()
    with runner.trial_environment("codex", "enforce", workspace, tmp_path / "state", logdir) as env:
        home = Path(env["CODEX_HOME"])
        assert home.parent == logdir.resolve()
        config = (home / "config.toml").read_text(encoding="utf-8")
        key = json.dumps(str(workspace.resolve()), ensure_ascii=False)
        assert config == f'[features]\nhooks = true\n\n[projects.{key}]\ntrust_level = "trusted"\n'
        auth = home / "auth.json"
        if with_auth:
            assert auth.read_bytes() == b'{"test":"default"}'
        else:
            assert not auth.exists()
    assert not home.exists()
    assert "CODEX_HOME" not in os.environ


@pytest.mark.parametrize("failure", [OSError("client failed"), subprocess.TimeoutExpired("stub", 1)])
def test_codex_home_removed_on_client_failure(tmp_path, monkeypatch, codex_source, failure):
    logdir = tmp_path / "logs"
    logdir.mkdir()
    args = SimpleNamespace(
        client="codex", client_bin="stub", model="offline", effort="high", timeout=1, dry_run=False
    )
    homes = []

    def fail(argv, **kwargs):
        home = Path(kwargs["env"]["CODEX_HOME"])
        assert home != codex_source and (home / "auth.json").is_file()
        homes.append(home)
        raise failure

    monkeypatch.setattr(runner, "subprocess", SimpleNamespace(run=fail, DEVNULL=subprocess.DEVNULL))
    with pytest.raises(type(failure)):
        runner.trial(args, runner.TASKS[0], "baseline", logdir, runner.SCAR)
    assert len(homes) == 1 and not homes[0].exists()
    assert os.environ["CODEX_HOME"] == str(codex_source)


def test_claude_does_not_create_a_codex_home(tmp_path, codex_source):
    with runner.trial_environment("claude", "baseline", tmp_path, tmp_path / "state", tmp_path) as env:
        assert env["CODEX_HOME"] == str(codex_source)
        assert not list(tmp_path.glob(".codex_home-*"))


def test_codex_home_cleanup_handles_long_nested_paths(tmp_path, codex_source):
    logdir = tmp_path / "logs"
    logdir.mkdir()
    with runner.trial_environment("codex", "enforce", tmp_path, tmp_path / "state", logdir) as env:
        home = Path(env["CODEX_HOME"])
        deep = home
        for part in ("plugins", "cache", "openai-curated-remote", "a" * 60, "b" * 60, "c" * 60):
            deep = deep / part
        prefix = "\\\\?\\" + str(deep.resolve()) if os.name == "nt" else str(deep)
        os.makedirs(prefix, exist_ok=True)
        Path(os.path.join(prefix, "file.txt")).write_text("x", encoding="utf-8")
    assert not home.exists()
