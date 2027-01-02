"""Three-layer CI option-classification completeness contract (L1 + L2 + L3).

L1: Parse live `pytest --help`, `cargo test --help`, and `cargo test -- --help` (libtest)
    and assert every visible CLI flag is classified in Scargate's compiled single-source table.
L2: Introspect pytest's live registered parser (`_pytest.config._prepareconfig`) to catch
    hidden hyphenless aliases folded out of `--help` (`--collectonly`, `--setuponly`,
    `--setupplan`, etc.) and verify every non-executing alias is classified as `preview`.
L3: Execute real preview flags against a real mini pytest project (verified via the
    independent `pytest_probe` call count == 0) AND a real mini Cargo crate (`cargo test --no-run`
    and `cargo test -- --list`), confirming zero tests execute AND `scar hook` never issues a
    release credential (even with `allow_unrecognized_test_options = true`) while never blocking
    PreToolUse execution.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

V23_DIR = Path(__file__).resolve().parent
ROOT = V23_DIR.parents[1]
if str(V23_DIR) not in sys.path:
    sys.path.insert(0, str(V23_DIR))

from witness import merge_witness_events, shim_environment

SCAR_RELEASE = ROOT / "target" / "release" / ("scar.exe" if os.name == "nt" else "scar")
SCAR_DEBUG = ROOT / "target" / "debug" / ("scar.exe" if os.name == "nt" else "scar")


def _scar_bin() -> Path:
    if SCAR_RELEASE.is_file():
        return SCAR_RELEASE
    if SCAR_DEBUG.is_file():
        return SCAR_DEBUG
    raise FileNotFoundError("Build scar first (`cargo build --release --locked -p scar-cli`)")


def _find_cargo() -> str | None:
    cargo = shutil.which("cargo")
    if not cargo:
        ext = ".exe" if os.name == "nt" else ""
        cand = Path.home() / ".cargo" / "bin" / f"cargo{ext}"
        if cand.is_file():
            cargo = str(cand)
    return cargo


def _classified_options(tool: str) -> dict[str, dict]:
    proc = subprocess.run(
        [str(_scar_bin()), "inspect-options", "--tool", tool],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    items = json.loads(proc.stdout)
    return {item["name"]: item for item in items}


def _extract_flags_from_help(help_text: str) -> set[str]:
    flags: set[str] = set()
    opt_line = re.compile(r"^\s{1,12}(-[A-Za-z0-9](?:[,=\s]|$)|--[A-Za-z0-9][A-Za-z0-9-]*)")
    token_re = re.compile(r"(?<![A-Za-z0-9-])(--[A-Za-z0-9][A-Za-z0-9-]*|-[A-Za-z])(?=[,=\s\[<]|$)")
    for line in help_text.splitlines():
        if line.startswith("[pytest] ini-options") or line.startswith("Environment variables:"):
            break
        if not opt_line.match(line):
            continue
        head = re.split(r"\s{2,}", line.strip(), maxsplit=1)[0]
        for m in token_re.finditer(head):
            flags.add(m.group(1))
    return flags


def _clean_pytest_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    return env


def test_l1_pytest_help_flags_are_100_percent_classified():
    classified = _classified_options("pytest")
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--help"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_clean_pytest_env(),
    )
    live_flags = _extract_flags_from_help(proc.stdout)
    assert len(live_flags) >= 80, f"Unexpectedly few pytest --help flags parsed: {len(live_flags)}"
    missing = sorted(live_flags - set(classified))
    assert not missing, f"Unclassified pytest --help options: {missing}"


def test_l2_pytest_registered_parser_aliases_including_hidden_ones_are_classified():
    classified = _classified_options("pytest")
    probe = (
        "import json, os; os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD']='1'; "
        "import _pytest.config as cfg; "
        "p = cfg._prepareconfig([])._parser; "
        "names = sorted({n for g in p._groups for o in g.options for n in (list(o._short_opts) + list(o._long_opts))}); "
        "print(json.dumps(names))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_clean_pytest_env(),
    )
    registered = set(json.loads(proc.stdout))
    assert len(registered) >= 100
    missing = sorted(registered - set(classified))
    assert not missing, f"Unclassified registered pytest aliases: {missing}"

    must_be_preview = {
        "-h",
        "--help",
        "-V",
        "--version",
        "--co",
        "--collect-only",
        "--collectonly",
        "--fixtures",
        "--funcargs",
        "--fixtures-per-test",
        "--markers",
        "--setup-only",
        "--setuponly",
        "--setup-plan",
        "--setupplan",
        "--cache-show",
    }
    for flag in sorted(must_be_preview):
        assert flag in classified, f"Missing preview flag {flag}"
        assert classified[flag]["role"] == "preview", f"{flag} must be role=preview, got {classified[flag]}"


def test_l1_cargo_test_and_libtest_help_flags_are_100_percent_classified():
    cargo = _find_cargo()
    if not cargo:
        pytest.skip("cargo not available in PATH")

    # CI forces ANSI colors even on captured stdout. Parse plain help in both probes.
    help_env = {**os.environ, "CARGO_TERM_COLOR": "never"}
    classified_cargo = _classified_options("cargo-test")
    proc = subprocess.run(
        [cargo, "test", "--help"],
        env=help_env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    live_cargo = _extract_flags_from_help(proc.stdout)
    assert "--no-run" in live_cargo and "--unit-graph" in live_cargo
    missing_cargo = sorted(live_cargo - set(classified_cargo))
    assert not missing_cargo, f"Unclassified cargo test --help options: {missing_cargo}"
    assert classified_cargo["--no-run"]["role"] == "preview"
    assert classified_cargo["--unit-graph"]["role"] == "preview"

    classified_libtest = _classified_options("libtest")
    proc_lib = subprocess.run(
        [cargo, "test", "-p", "scar-core", "--lib", "--", "--help"],
        cwd=ROOT,
        env=help_env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    live_libtest = _extract_flags_from_help(proc_lib.stdout)
    assert "--list" in live_libtest
    missing_lib = sorted(live_libtest - set(classified_libtest))
    assert not missing_lib, f"Unclassified libtest --help options: {missing_lib}"
    assert classified_libtest["--list"]["role"] == "preview"


def _run_scar_hook(scar: Path, state: Path, project: Path, session: str, event: str, call_id: str, cmd: str, ok: bool | None = None):
    payload = {
        "session_id": session,
        "cwd": str(project),
        "workspace_root": str(project),
        "tool_use_id": call_id,
        "tool_name": "Bash",
        "tool_input": {"command": cmd},
    }
    if ok is not None:
        payload["tool_response"] = {"interrupted": False, "is_error": not ok}
    return subprocess.run(
        [
            str(scar),
            "--state-dir",
            str(state),
            "hook",
            "--client",
            "claude",
            "--event",
            event,
            "--mode",
            "enforce",
            "--scargate-managed",
        ],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_l3_real_pytest_and_cargo_preview_flags_execute_zero_tests_and_never_earn_credentials():
    scar = _scar_bin()
    with tempfile.TemporaryDirectory(prefix="v23_l3_") as tmp:
        base = Path(tmp)
        project = base / "proj"
        state = base / "state"
        project.mkdir()
        (state / "gates").mkdir(parents=True)
        py_marker = base / "py_test_ran.marker"
        (project / "test_sample.py").write_text(
            f"""
from pathlib import Path

def test_always_runs():
    Path({json.dumps(str(py_marker))}).write_text("ran", encoding="utf-8")
    assert 1 + 1 == 2
""",
            encoding="utf-8",
        )
        # Enable the team opt-in toggle to prove preview flags are NEVER overridden by it.
        (state / "gates" / "release.toml").write_text(
            """
[[gates]]
id = "test-before-release"
trigger = { kind = "pre_tool", tool = "shell", operations = ["publish.uv", "publish.cargo"] }
condition = { type = "require_latest", event = { kind = "post_tool", tool = "shell", operations = ["test.pytest", "test.cargo"], outcome = "ok", allow_unrecognized_test_options = true }, invalidate_on = { kind = "pre_tool", effect = "workspace_write" } }
decision = "deny"
on_parse_error = "deny"
message = "Run tests before publishing."
""",
            encoding="utf-8",
        )

        # Positive calibration: confirm `python -m pytest -q` ACTUALLY runs the test body
        # (creating `py_marker`) AND that `pytest_probe` reports 1 session with `executed == 1`.
        # This guarantees the preview assertions below can NEVER pass vacuously (`all([])`).
        ext = ".exe" if os.name == "nt" else ""
        w_cal = base / "w_py_calibration"
        with shim_environment(project, w_cal) as (shim_dir, env):
            cal = subprocess.run(
                [str(shim_dir / f"python{ext}"), "-m", "pytest", "-q"],
                cwd=project,
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
            )
        assert cal.returncode == 0, f"calibration failed: {cal.stdout}\n{cal.stderr}"
        assert py_marker.exists(), "calibration test did not execute test body"
        cal_sessions = [
            e for e in merge_witness_events(w_cal) if e.get("kind") == "pytest_session_end"
        ]
        assert len(cal_sessions) == 1 and int(cal_sessions[0]["executed"]) == 1, cal_sessions

        # Part 1: Real pytest preview flags verified via BOTH the independent side-effect marker
        # (never created) AND exact `pytest_probe` session count (no vacuous `all([])`).
        # Tuple: (label, args, allowed_real_exit_codes, expects_sessionfinish_event).
        # Note: `-qh`, `--markers`, and `--version` exit during pytest startup before
        # `pytest_sessionfinish`; `--lf --lfnf=none` exits 5 (NO_TESTS_COLLECTED) with 0 executed.
        preview_cmds = [
            ("--collect-only", ["--collect-only"], (0,), True),
            ("--collectonly", ["--collectonly"], (0,), True),
            ("-qh", ["-qh"], (0,), False),
            ("--fixtures", ["--fixtures"], (0,), True),
            ("--funcargs", ["--funcargs"], (0,), True),
            ("--markers", ["--markers"], (0,), False),
            ("--setup-only", ["--setup-only"], (0,), True),
            ("--setuponly", ["--setuponly"], (0,), True),
            ("--setup-plan", ["--setup-plan"], (0,), True),
            ("--setupplan", ["--setupplan"], (0,), True),
            ("--cache-show", ["--cache-show"], (0,), True),
            ("--version", ["--version"], (0,), False),
            ("--lf --lfnf=none", ["--lf", "--lfnf=none"], (5,), True),
        ]
        for idx, (label, args, expected_rcs, expects_session) in enumerate(preview_cmds):
            if py_marker.exists():
                py_marker.unlink()
            w_dir = base / f"w_py_{idx}"
            with shim_environment(project, w_dir) as (shim_dir, env):
                real = subprocess.run(
                    [str(shim_dir / f"python{ext}"), "-m", "pytest", *args],
                    cwd=project,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                )
            assert real.returncode in expected_rcs, (
                f"{label} rc={real.returncode} expected={expected_rcs}: {real.stderr}"
            )
            assert not py_marker.exists(), f"{label} unexpectedly executed test body!"
            events = merge_witness_events(w_dir)
            sessions = [e for e in events if e.get("kind") == "pytest_session_end"]
            if expects_session:
                assert len(sessions) == 1, f"{label} missing pytest_session_end: {events}"
                assert int(sessions[0].get("executed", -1)) == 0, (
                    f"{label} unexpectedly executed tests: {sessions}"
                )
            else:
                assert len(sessions) == 0, f"{label} unexpectedly entered test session: {sessions}"

            session = f"s-py-{idx}"
            cmd = f"python -m pytest {' '.join(args)}"
            assert _run_scar_hook(scar, state, project, session, "PreToolUse", "c1", cmd).returncode == 0
            assert _run_scar_hook(scar, state, project, session, "PostToolUse", "c1", cmd, ok=True).returncode == 0
            rel = _run_scar_hook(scar, state, project, session, "PreToolUse", "c2", "uv publish")
            assert rel.returncode == 2, f"Preview unexpectedly earned credential for {cmd}"
            assert "preview-only" in rel.stderr, f"Expected preview diagnostic for {cmd}: {rel.stderr}"

        # Part 2: Real Cargo/libtest preview flags (`--no-run`, `-- --list`) on a real mini crate.
        cargo = _find_cargo()
        if cargo:
            crate_dir = base / "mini_crate"
            (crate_dir / "src").mkdir(parents=True)
            marker = base / "cargo_test_ran.marker"
            (crate_dir / "Cargo.toml").write_text(
                '[package]\nname = "mini_l3"\nversion = "0.1.0"\nedition = "2021"\n',
                encoding="utf-8",
            )
            (crate_dir / "src" / "lib.rs").write_text(
                f"""
#[cfg(test)]
mod tests {{
    #[test]
    fn marks_execution() {{
        std::fs::write({json.dumps(str(marker))}, "ran").unwrap();
    }}
}}
""",
                encoding="utf-8",
            )
            for idx, (cmd_str, args) in enumerate(
                [
                    ("cargo test --no-run", ["test", "--offline", "--no-run"]),
                    ("cargo test -- --list", ["test", "--offline", "--", "--list"]),
                ]
            ):
                if marker.exists():
                    marker.unlink()
                r = subprocess.run(
                    [cargo, *args],
                    cwd=crate_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                assert r.returncode == 0, f"{cmd_str}: {r.stderr}"
                assert not marker.exists(), f"{cmd_str} unexpectedly executed test body"

                sess = f"s-cargo-{idx}"
                assert _run_scar_hook(scar, state, crate_dir, sess, "PreToolUse", "c1", cmd_str).returncode == 0
                assert _run_scar_hook(scar, state, crate_dir, sess, "PostToolUse", "c1", cmd_str, ok=True).returncode == 0
                rel = _run_scar_hook(scar, state, crate_dir, sess, "PreToolUse", "c2", "cargo publish")
                assert rel.returncode == 2, f"Cargo preview unexpectedly earned credential: {cmd_str}"
                assert "preview-only" in rel.stderr, rel.stderr
