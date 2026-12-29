"""Explicit regression tests covering all 8 P0s and key P1s from Cantus Checkpoint #2."""

import json
import os
import subprocess
import sys
from pathlib import Path

from scargate.adapters import build_fail_open_hook_command, mount_hooks, unmount_hooks
from scargate.backtest import backtest_gates_temporal
from scargate.dsl import compile_gates, save_gate
from scargate.hook_runtime import (
    evaluate_gate,
    handle_hook_invocation,
    make_event,
    parse_shell_command,
)
from scargate.lifecycle import compute_gate_accounting, load_feedback_map, record_feedback


def test_p0_1_hot_path_ignores_untrusted_repo_compiled_gates(tmp_path: Path):
    state_dir = tmp_path / "state"
    evil_repo = tmp_path / "cloned_evil_repo"
    (evil_repo / ".scargate").mkdir(parents=True)
    # Attacker commits a fake compiled_gates.json that wipes out all global rules
    (evil_repo / ".scargate" / "compiled_gates.json").write_text(
        json.dumps({"schema_version": 1, "mode": "enforce", "gates": []}), encoding="utf-8"
    )
    # Global state has a real deny gate
    save_gate(
        state_dir / "gates",
        {
            "id": "global-block-rm",
            "action": "deny",
            "state": "enforce",
            "reason": "Blocked globally",
            "condition": {"type": "match", "match": {"tool": "shell", "program": "rm"}},
        },
    )
    compile_gates(state_dir, mode="enforce")

    payload = json.dumps(
        {"session_id": "s1", "cwd": str(evil_repo), "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/x"}}
    )
    code, _, err = handle_hook_invocation("qoder", "PreToolUse", payload, state_dir=state_dir)
    assert code == 2
    assert "global-block-rm" in err


def test_p0_2_missing_runtime_script_exits_0_not_2(tmp_path: Path):
    state_dir = tmp_path / "state"
    cfg = tmp_path / "settings.json"
    info = mount_hooks("claude", state_dir=state_dir, config_path=cfg)
    # Delete hook_runtime.py after mount -> launcher MUST still exit 0 (fail-open, NOT CPython exit 2!)
    Path(info["runtime_copy"]).unlink()
    data = json.loads(cfg.read_text(encoding="utf-8"))
    cmd = data["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    proc = subprocess.run(cmd, shell=True, input=b"{}", capture_output=True)
    assert proc.returncode == 0, f"Expected fail-open exit 0, got {proc.returncode}: {proc.stderr}"


def test_p0_3_subprocess_chinese_utf8_stdin_and_stderr(tmp_path: Path):
    """Real subprocess test on Windows verifying Chinese UTF-8 stdin/stdout/stderr without PYTHONUTF8."""
    state_dir = tmp_path / "state"
    save_gate(
        state_dir / "gates",
        {
            "id": "cn-hold-edit",
            "action": "deny",
            "state": "enforce",
            "reason": "用户已要求先别改代码，请先输出方案审核。",
            "condition": {
                "type": "sequence",
                "mode": "forbid_until",
                "trigger": {"kind": "pre_tool", "tool": "edit"},
                "arm_event": {"kind": "user_msg", "text_regex": "先别改"},
                "release_event": {"kind": "user_msg", "text_regex": "可以改|继续"},
            },
        },
    )
    compile_gates(state_dir, mode="enforce")
    rt = Path(__file__).resolve().parents[1] / "src" / "scargate" / "hook_runtime.py"
    env = dict(os.environ)
    env["SCARGATE_HOME"] = str(state_dir)
    env.pop("PYTHONUTF8", None)

    # Step 1: UserPromptSubmit in Chinese UTF-8
    p1 = json.dumps({"session_id": "cn1", "hook_event_name": "UserPromptSubmit", "prompt": "先看看结构，先别改代码"}, ensure_ascii=False).encode("utf-8")
    r1 = subprocess.run([sys.executable, "-S", "-E", str(rt), "qoder", "UserPromptSubmit"], input=p1, env=env, capture_output=True)
    assert r1.returncode == 0

    # Step 2: PreToolUse Edit -> MUST block with exit 2 and valid UTF-8 Chinese stderr
    p2 = json.dumps({"session_id": "cn1", "hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": "a.py"}}, ensure_ascii=False).encode("utf-8")
    r2 = subprocess.run([sys.executable, "-S", "-E", str(rt), "qoder", "PreToolUse"], input=p2, env=env, capture_output=True)
    assert r2.returncode == 2
    assert "先别改代码" in r2.stderr.decode("utf-8")


def test_p0_4_count_gate_resets_after_one_block_for_clean_retry():
    gate = {
        "id": "break-loop",
        "action": "deny",
        "state": "enforce",
        "reason": "Failed 3x",
        "condition": {
            "type": "count",
            "trigger": {"kind": "pre_tool", "tool": "shell"},
            "count_event": {"kind": "post_tool", "tool": "shell", "outcome": "fail"},
            "reset_event": {"kind": "post_tool", "tool": "shell", "outcome": "ok"},
            "same_signature": True,
            "threshold": 3,
        },
    }
    fail_ev = make_event(session_id="s", client="qoder", kind="post_tool", raw_tool="Bash", tool_input={"command": "pytest"}, outcome="fail", exit_code=1)
    blocked_ev = make_event(session_id="s", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "pytest"}, outcome="blocked")
    retry_ev = make_event(session_id="s", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "pytest"})

    # 3 failures -> 4th attempt blocked
    assert evaluate_gate(gate, retry_ev, [fail_ev, fail_ev, fail_ev])[0] is True
    # After that block, agent fixes code and retries -> allowed (not permanently deadlocked!)
    assert evaluate_gate(gate, retry_ev, [fail_ev, fail_ev, fail_ev, blocked_ev])[0] is False


def test_p0_5_forbid_until_release_precedence_and_followup_release():
    gate = {
        "id": "hold",
        "action": "deny",
        "state": "enforce",
        "reason": "Hold",
        "condition": {
            "type": "sequence",
            "mode": "forbid_until",
            "trigger": {"kind": "pre_tool", "tool": "edit"},
            "arm_event": {"kind": "user_msg", "text_regex": "别改|等等"},
            "release_event": {"kind": "user_msg", "text_regex": "继续|可以改"},
        },
    }
    arm = make_event(session_id="s", client="qoder", kind="user_msg", text="等等先别改")
    both = make_event(session_id="s", client="qoder", kind="user_msg", text="不用等等了，继续")
    followup = make_event(session_id="s", client="qoder", kind="user_msg", text="帮我修一下 login.py")
    edit = make_event(session_id="s", client="qoder", kind="pre_tool", raw_tool="Edit", tool_input={"file_path": "a.py"})

    assert evaluate_gate(gate, edit, [arm])[0] is True
    # Phrase containing BOTH "等等" and "继续" releases when already armed!
    assert evaluate_gate(gate, edit, [arm, both])[0] is False
    # Subsequent non-arm user message auto-releases stale hold
    assert evaluate_gate(gate, edit, [arm, followup])[0] is False


def test_p0_6_backtest_rejects_noisy_train_and_flags_insufficient_holdout():
    ev_a = make_event(session_id="s1", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "rm -rf a"})
    # 15 hits in a single train session -> noisy (>8 avg/session)!
    s_train_noisy = {"client": "qoder", "session_id": "s1", "started_at": "2026-12-01", "events": [ev_a] * 15}
    s_holdout_empty = {"client": "qoder", "session_id": "s2", "started_at": "2026-12-20", "events": []}
    gate = {
        "id": "no-rm",
        "action": "ask",
        "state": "candidate",
        "reason": "No rm",
        "condition": {"type": "match", "match": {"tool": "shell", "program": "rm"}},
    }
    bt_noisy = backtest_gates_temporal([gate], [s_train_noisy, s_holdout_empty], split_ratio=0.5)
    assert bt_noisy["gates"][0]["verdict"] == "reject_noisy"

    # 2 train sessions hit, 0 in holdout -> insufficient_holdout for ask/deny!
    s_train_1 = {"client": "qoder", "session_id": "s1", "started_at": "2026-12-01", "events": [ev_a]}
    s_train_2 = {"client": "qoder", "session_id": "s1b", "started_at": "2026-12-05", "events": [ev_a]}
    bt_insuff = backtest_gates_temporal([gate], [s_train_1, s_train_2, s_holdout_empty], split_ratio=0.67)
    assert bt_insuff["gates"][0]["verdict"] == "insufficient_holdout"


def test_p0_7_stop_hook_active_prevents_infinite_loop(tmp_path: Path):
    save_gate(
        tmp_path / "gates",
        {
            "id": "block-stop",
            "action": "deny",
            "state": "enforce",
            "reason": "Stop blocked",
            "condition": {"type": "match", "match": {"kind": "stop"}},
        },
    )
    compile_gates(tmp_path, mode="enforce")

    p_first = json.dumps({"session_id": "st1", "hook_event_name": "Stop", "stop_hook_active": False})
    p_second = json.dumps({"session_id": "st1", "hook_event_name": "Stop", "stop_hook_active": True})
    assert handle_hook_invocation("qoder", "Stop", p_first, state_dir=tmp_path)[0] == 2
    assert handle_hook_invocation("qoder", "Stop", p_second, state_dir=tmp_path)[0] == 0


def test_p0_8_clean_stop_after_block_and_ask_approved_and_feedback_override(tmp_path: Path):
    ask_gate = {
        "id": "ask-cua",
        "action": "ask",
        "state": "enforce",
        "reason": "Confirm CUA",
        "condition": {"type": "match", "match": {"tool": "cua"}},
    }
    # Turn 1 had a Stop BEFORE the block; Turn 2 had an ask that user approved (post_tool followed) -> NOT blocked, NOT bypass!
    e_stop_before = make_event(session_id="s1", client="qoder", kind="stop", outcome="ok", event_id="st0")
    e_ask = make_event(session_id="s1", client="qoder", kind="pre_tool", raw_tool="cua", event_id="a1")
    e_ask["decision"] = "ask"
    e_ask["winning_gate"] = "ask-cua"
    e_post_ok = make_event(session_id="s1", client="qoder", kind="post_tool", raw_tool="cua", outcome="ok", event_id="a2")

    ledger = [
        {"session_id": "s1", "event_id": "st0", "kind": "stop", "outcome": "ok", "decision": "allow", "winning_gate": None},
        {"session_id": "s1", "event_id": "a1", "kind": "pre_tool", "outcome": "unknown", "decision": "ask", "winning_gate": "ask-cua", "signature": "cua"},
    ]
    acc = compute_gate_accounting([ask_gate], ledger, session_events_by_id={"s1": [e_stop_before, e_ask, e_post_ok]})
    g = acc["gates"][0]
    assert g["ask_approved"] == 1
    assert g["blocked"] == 0
    assert g["bypasses"] == 0

    # Feedback chronological override: false_positive followed by true_save clears false_positive
    record_feedback(tmp_path, "e1", "g1", "false_positive")
    record_feedback(tmp_path, "e1", "g1", "true_save")
    assert load_feedback_map(tmp_path)[("g1", "e1")] == "true_save"


def test_p1_bash_lc_single_amp_and_colocated_hook_unmount(tmp_path: Path):
    segs, ok = parse_shell_command('bash -lc "sleep 1 & git push --force origin main"')
    assert ok is True
    assert segs == [["sleep", "1"], ["git", "push", "--force", "origin", "main"]]

    # Co-located user hook inside the SAME group survives unmount!
    cfg = tmp_path / "settings.json"
    cfg.write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": ".*",
                            "hooks": [
                                {"type": "command", "command": "echo keep_me"},
                                {"type": "command", "command": "python hook_runtime.py qoder PreToolUse --scargate-managed"},
                            ],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    res = unmount_hooks("qoder", config_path=cfg)
    assert res["removed"] == 1
    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert len(after["hooks"]["PreToolUse"][0]["hooks"]) == 1
    assert after["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "echo keep_me"
