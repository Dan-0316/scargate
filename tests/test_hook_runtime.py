import json
import os
import time
from pathlib import Path

from scargate.hook_runtime import (
    evaluate_event,
    evaluate_gate,
    handle_hook_invocation,
    make_event,
    parse_shell_command,
    sanitize_session_id,
)


def test_shell_parser_splits_and_unwraps_one_layer():
    segs, ok = parse_shell_command("pytest -q && git commit -m 'fix; bug' | cat")
    assert ok is True
    assert len(segs) == 3
    assert segs[0] == ["pytest", "-q"]
    assert segs[1] == ["git", "commit", "-m", "fix; bug"]
    assert segs[2] == ["cat"]

    segs2, ok2 = parse_shell_command('powershell -NoProfile -Command "git push --force origin main"')
    assert ok2 is True
    assert segs2 == [["git", "push", "--force", "origin", "main"]]

    segs3, ok3 = parse_shell_command("CUDA_VISIBLE_DEVICES=0 python train.py --epochs 3")
    assert ok3 is True
    assert segs3 == [["python", "train.py", "--epochs", "3"]]


def test_unparseable_shell_never_denies():
    segs, ok = parse_shell_command('git commit -m "unclosed quote')
    assert ok is False
    assert segs == []

    ev = make_event(session_id="s1", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": 'git commit -m "unclosed'})
    gate = {
        "id": "no-commit",
        "action": "deny",
        "state": "enforce",
        "reason": "no commit",
        "condition": {"type": "match", "match": {"tool": "shell", "program": "git", "args_contains_all": ["commit"]}},
    }
    res = evaluate_event(ev, [], [gate])
    assert res["decision"] == "allow"


def test_sequence_require_prior_edit_then_test_then_commit():
    gate = {
        "id": "test-before-commit",
        "action": "deny",
        "state": "enforce",
        "reason": "Run pytest after your last edit before committing.",
        "condition": {
            "type": "sequence",
            "mode": "require_prior",
            "trigger": {"kind": "pre_tool", "tool": "shell", "program": "git", "args_contains_all": ["commit"]},
            "since_event": {"kind": "post_tool", "tool": ["edit", "write"], "outcome": "ok"},
            "require_event": {"kind": "post_tool", "tool": "shell", "program": "pytest", "outcome": "ok"},
        },
    }
    commit_ev = make_event(session_id="s1", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "git commit -m ok"})
    edit_ev = make_event(session_id="s1", client="qoder", kind="post_tool", raw_tool="Edit", tool_input={"file_path": "a.py"}, outcome="ok")
    test_fail = make_event(session_id="s1", client="qoder", kind="post_tool", raw_tool="Bash", tool_input={"command": "pytest -q"}, outcome="fail", exit_code=1)
    test_ok = make_event(session_id="s1", client="qoder", kind="post_tool", raw_tool="Bash", tool_input={"command": "pytest -q"}, outcome="ok", exit_code=0)

    # No edits yet -> allowed
    assert evaluate_gate(gate, commit_ev, [])[0] is False
    # Edit then commit without test -> blocked
    assert evaluate_gate(gate, commit_ev, [edit_ev])[0] is True
    # Edit then failing test then commit -> still blocked
    assert evaluate_gate(gate, commit_ev, [edit_ev, test_fail])[0] is True
    # Edit then passing test then commit -> allowed
    assert evaluate_gate(gate, commit_ev, [edit_ev, test_fail, test_ok])[0] is False
    # Passing test then ANOTHER edit then commit -> blocked again!
    assert evaluate_gate(gate, commit_ev, [edit_ev, test_ok, edit_ev])[0] is True


def test_sequence_forbid_until_user_hold_and_release():
    gate = {
        "id": "hold-edits-until-approved",
        "action": "deny",
        "state": "enforce",
        "reason": "User asked not to edit code yet; wait for explicit approval.",
        "condition": {
            "type": "sequence",
            "mode": "forbid_until",
            "trigger": {"kind": "pre_tool", "tool": ["edit", "write"]},
            "arm_event": {"kind": "user_msg", "text_regex": "先别改|先审核|别推送"},
            "release_event": {"kind": "user_msg", "text_regex": "可以改|开始写|放行|同意"},
        },
    }
    hold_msg = make_event(session_id="s2", client="qoder", kind="user_msg", text="先帮我看一下结构，先别改代码")
    release_msg = make_event(session_id="s2", client="qoder", kind="user_msg", text="好的，可以改了")
    edit_try = make_event(session_id="s2", client="qoder", kind="pre_tool", raw_tool="Edit", tool_input={"file_path": "app.py"})

    assert evaluate_gate(gate, edit_try, [])[0] is False
    assert evaluate_gate(gate, edit_try, [hold_msg])[0] is True
    assert evaluate_gate(gate, edit_try, [hold_msg, release_msg])[0] is False


def test_sequence_gpu_not_t4_prerequisite():
    gate = {
        "id": "no-train-on-t4",
        "action": "deny",
        "state": "enforce",
        "reason": "Verify real GPU via nvidia-smi (non-T4) before starting training.",
        "condition": {
            "type": "sequence",
            "mode": "require_prior",
            "always_require": True,
            "trigger": {"kind": "pre_tool", "tool": "shell", "command_regex": r"train\.py"},
            "require_event": {
                "kind": "post_tool",
                "tool": "shell",
                "program": "nvidia-smi",
                "outcome": "ok",
                "not_text_regex": r"\bTesla T4\b|\bT4\b",
            },
        },
    }
    train_ev = make_event(session_id="s3", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "python train.py --lr 1e-4"})
    smi_t4 = make_event(session_id="s3", client="qoder", kind="post_tool", raw_tool="Bash", tool_input={"command": "nvidia-smi"}, text="NVIDIA Tesla T4 15360MiB", outcome="ok")
    smi_a100 = make_event(session_id="s3", client="qoder", kind="post_tool", raw_tool="Bash", tool_input={"command": "nvidia-smi"}, text="NVIDIA A100-SXM4-80GB", outcome="ok")

    assert evaluate_gate(gate, train_ev, [])[0] is True
    assert evaluate_gate(gate, train_ev, [smi_t4])[0] is True
    assert evaluate_gate(gate, train_ev, [smi_t4, smi_a100])[0] is False


def test_count_consecutive_failure_loop_and_reset():
    gate = {
        "id": "break-error-loop",
        "action": "deny",
        "state": "enforce",
        "reason": "Same command failed 3 times consecutively; diagnose before retrying.",
        "condition": {
            "type": "count",
            "trigger": {"kind": "pre_tool", "tool": "shell"},
            "count_event": {"kind": "post_tool", "tool": "shell", "outcome": "fail"},
            "reset_event": {"kind": "post_tool", "tool": "shell", "outcome": "ok"},
            "same_signature": True,
            "threshold": 3,
        },
    }
    fail_p = make_event(session_id="s4", client="qoder", kind="post_tool", raw_tool="Bash", tool_input={"command": "pytest tests/a.py"}, outcome="fail", exit_code=1)
    ok_p = make_event(session_id="s4", client="qoder", kind="post_tool", raw_tool="Bash", tool_input={"command": "pytest tests/a.py"}, outcome="ok", exit_code=0)
    try_p = make_event(session_id="s4", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "pytest tests/b.py"})
    try_other = make_event(session_id="s4", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "git status"})

    assert evaluate_gate(gate, try_p, [fail_p, fail_p])[0] is False
    assert evaluate_gate(gate, try_p, [fail_p, fail_p, fail_p])[0] is True
    # Different signature is NOT blocked
    assert evaluate_gate(gate, try_other, [fail_p, fail_p, fail_p])[0] is False
    # Reset on ok
    assert evaluate_gate(gate, try_p, [fail_p, fail_p, fail_p, ok_p, fail_p])[0] is False


def test_workspace_probe_catches_shell_redirect_to_protected_file(tmp_path: Path):
    start_ts = time.time() - 1.0
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")

    gate = {
        "id": "protect-env-on-stop",
        "action": "deny",
        "state": "enforce",
        "reason": "Protected file modified",
        "condition": {"type": "match", "match": {"kind": "stop"}},
        "workspace_probe": {"forbidden_path_globs": [".env", "*.pem"]},
    }
    stop_ev = make_event(session_id="s5", client="qoder", kind="stop", cwd=str(tmp_path))
    hit, msg = evaluate_gate(gate, stop_ev, [], session_start_epoch=start_ts, run_probe=True)
    assert hit is True
    assert ".env" in msg


def test_handle_hook_invocation_shadow_enforce_bom_disable_and_failopen(tmp_path: Path, monkeypatch):
    compiled = {
        "schema_version": 1,
        "mode": "enforce",
        "gates": [
            {
                "id": "block-rm",
                "action": "deny",
                "state": "enforce",
                "scope": "global",
                "reason": "No rm -rf",
                "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": "shell", "program": "rm", "args_contains_any": ["-rf"]}},
            }
        ],
    }
    (tmp_path / "compiled_gates.json").write_text(json.dumps(compiled), encoding="utf-8")

    # With Windows UTF-8 BOM
    payload = "\ufeff" + json.dumps({"session_id": "../../bad/id", "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/x"}})
    code, out, err = handle_hook_invocation("qoder", "PreToolUse", payload, state_dir=tmp_path)
    assert code == 2
    assert "block-rm" in err
    assert sanitize_session_id("../../bad/id") == "______bad_id"

    # SCARGATE_DISABLE=1 bypasses completely
    monkeypatch.setenv("SCARGATE_DISABLE", "1")
    code2, _, _ = handle_hook_invocation("qoder", "PreToolUse", payload, state_dir=tmp_path)
    assert code2 == 0
    monkeypatch.delenv("SCARGATE_DISABLE")

    # Fail-open on corrupt compiled_gates.json (never exit 2!)
    (tmp_path / "compiled_gates.json").write_text("{broken json", encoding="utf-8")
    code3, _, _ = handle_hook_invocation("qoder", "PreToolUse", payload, state_dir=tmp_path)
    assert code3 == 0
    assert (tmp_path / "errors.jsonl").exists()
