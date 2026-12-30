"""Unit tests for Cursor (`cursor`, experimental / unverified live) hooks & transcript importer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scargate.adapters import _is_mounted_in_file, detect_clients, mount_hooks, unmount_hooks
from scargate.backtest import backtest_gate_on_sessions
from scargate.doctor import run_synthetic_client_selftest, validate_client_overrides_patch
from scargate.dsl import compile_gates, save_gate, summarize_client_compatibility
from scargate.hook_runtime import (
    CLIENT_CAPABILITIES,
    canonicalize_client,
    canonicalize_tool,
    handle_hook_invocation,
)
from scargate.importers import SUPPORTED_CLIENTS, load_sessions


def test_cursor_canonicalization_and_support_level() -> None:
    assert canonicalize_client("cursor") == "cursor"
    assert canonicalize_client("cursor-agent") == "cursor"
    assert canonicalize_client("cursor_agent") == "cursor"
    assert "cursor" in CLIENT_CAPABILITIES
    assert "cursor" in SUPPORTED_CLIENTS

    assert canonicalize_tool("Shell") == "shell"
    assert canonicalize_tool("StrReplace") == "edit"
    assert canonicalize_tool("EditNotebook") == "edit"
    assert canonicalize_tool("Delete") == "edit"
    assert canonicalize_tool("LS") == "search"
    assert canonicalize_tool("ComputerUse") == "cua"

    clients = {c["client"]: c for c in detect_clients()}
    assert clients["cursor"]["support_level"] == "experimental"


def test_cursor_flat_hooks_json_mount_unmount_preserves_version_and_user_hooks(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    cfg = tmp_path / "hooks.json"
    orig = {
        "version": 1,
        "hooks": {
            "preToolUse": [{"command": "node my-custom-guard.js", "matcher": "Shell", "timeout": 10}],
            "stop": [{"command": "echo done"}],
        },
    }
    cfg.write_text(json.dumps(orig, indent=2), encoding="utf-8")

    r = mount_hooks("cursor", state_dir=state_dir, config_path=cfg)
    assert r["client"] == "cursor"
    assert r["support_level"] == "experimental"
    assert _is_mounted_in_file(cfg, client="cursor")

    mounted = json.loads(cfg.read_text(encoding="utf-8"))
    assert mounted["version"] == 1
    assert set(mounted["hooks"].keys()) == {"preToolUse", "postToolUse", "postToolUseFailure", "beforeSubmitPrompt", "stop"}
    # Flat hook objects (no nested `hooks: [...]`)
    assert len(mounted["hooks"]["preToolUse"]) == 2
    assert mounted["hooks"]["preToolUse"][0]["command"] == "node my-custom-guard.js"
    assert mounted["hooks"]["preToolUse"][1]["matcher"] == ".*"
    assert "matcher" not in mounted["hooks"]["beforeSubmitPrompt"][0]
    assert "matcher" not in mounted["hooks"]["stop"][0]

    # Idempotent double-mount
    mount_hooks("cursor-agent", state_dir=state_dir, config_path=cfg)
    mounted2 = json.loads(cfg.read_text(encoding="utf-8"))
    assert len(mounted2["hooks"]["preToolUse"]) == 2

    # Lossless unmount preserves version & user hooks
    u = unmount_hooks("cursor", config_path=cfg)
    assert u["removed"] == 5
    assert not _is_mounted_in_file(cfg, client="cursor")
    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert after == orig

    # P1-L: Brand-new Cursor hooks.json keeps valid {"version": 1, "hooks": {}} after unmount,
    # preserves pre-existing user empty arrays, and refuses malformed non-list hook values!
    fresh = tmp_path / "fresh_hooks.json"
    mount_hooks("cursor", state_dir=state_dir, config_path=fresh)
    unmount_hooks("cursor", config_path=fresh)
    assert json.loads(fresh.read_text(encoding="utf-8")) == {"version": 1, "hooks": {}}

    empty_arr_cfg = tmp_path / "empty_arr.json"
    empty_arr_cfg.write_text(json.dumps({"version": 1, "hooks": {"afterFileEdit": []}}), encoding="utf-8")
    mount_hooks("cursor", state_dir=state_dir, config_path=empty_arr_cfg)
    unmount_hooks("cursor", config_path=empty_arr_cfg)
    assert json.loads(empty_arr_cfg.read_text(encoding="utf-8")) == {"version": 1, "hooks": {"afterFileEdit": []}}

    bad_cfg = tmp_path / "bad_cursor.json"
    bad_orig = json.dumps({"version": 1, "hooks": {"preToolUse": {"not": "a list"}}})
    bad_cfg.write_text(bad_orig, encoding="utf-8")
    with pytest.raises(ValueError):
        mount_hooks("cursor", state_dir=state_dir, config_path=bad_cfg)
    assert bad_cfg.read_text(encoding="utf-8") == bad_orig


def test_cursor_hook_wire_protocol_all_five_phases_and_loop_guard(tmp_path: Path) -> None:
    sdir = tmp_path / "state"
    ws = tmp_path / "ws"
    ws.mkdir()

    save_gate(
        sdir / "gates",
        {
            "id": "no-env",
            "title": "Block .env",
            "track": "objective",
            "action": "deny",
            "state": "enforce",
            "scope": "global",
            "reason": "Do not write .env",
            "requires_events": ["pre_tool"],
            "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["edit", "write"], "path_globs": [".env"]}},
        },
    )
    save_gate(
        sdir / "gates",
        {
            "id": "ask-deploy",
            "title": "Ask deploy",
            "track": "objective",
            "action": "ask",
            "state": "enforce",
            "scope": "global",
            "reason": "Confirm deploy",
            "requires_events": ["pre_tool"],
            "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["shell"], "command_regex": r"\bdeploy\b"}},
        },
    )
    save_gate(
        sdir / "gates",
        {
            "id": "prompt-hint",
            "title": "Prompt hint",
            "track": "preference",
            "action": "hint",
            "state": "enforce",
            "scope": "global",
            "reason": "Use pytest -q",
            "requires_events": ["user_prompt_submit"],
            "condition": {"type": "match", "match": {"kind": "user_msg", "text_regex": "deploy"}},
        },
    )
    save_gate(
        sdir / "gates",
        {
            "id": "stop-need-test",
            "title": "Require pytest before stop",
            "track": "objective",
            "action": "deny",
            "state": "enforce",
            "scope": "global",
            "reason": "Run pytest before finishing",
            "requires_events": ["post_tool", "stop"],
            "condition": {
                "type": "sequence",
                "mode": "require_prior",
                "since_event": {"kind": "post_tool", "tool": ["edit", "write"]},
                "require_event": {"kind": "post_tool", "tool": ["shell"], "program": ["pytest"], "outcome": "ok"},
                "trigger": {"kind": "stop"},
            },
        },
    )
    compile_gates(sdir, mode="enforce", client_modes={"cursor": "enforce"})

    # 1. beforeSubmitPrompt -> always exit 0, continue: true + additional_context
    rc, out, err = handle_hook_invocation(
        "cursor",
        "beforeSubmitPrompt",
        json.dumps({"conversation_id": "cur-1", "workspace_roots": [str(ws)], "hook_event_name": "beforeSubmitPrompt", "prompt": "please deploy"}),
        state_dir=sdir,
    )
    assert rc == 0 and not err
    p_prompt = json.loads(out)
    assert p_prompt["continue"] is True and "prompt-hint" in p_prompt["additional_context"]

    # 2. preToolUse deny -> exit 0, permission: "deny", agent_message
    rc, out, err = handle_hook_invocation(
        "cursor",
        "preToolUse",
        json.dumps({"conversation_id": "cur-1", "cwd": str(ws), "hook_event_name": "preToolUse", "tool_name": "StrReplace", "tool_use_id": "t1", "tool_input": {"file_path": ".env"}}),
        state_dir=sdir,
    )
    assert rc == 0 and not err
    p_deny = json.loads(out)
    assert p_deny["permission"] == "deny" and "no-env" in p_deny["agent_message"]

    # 2b. P1-K: permission_denied postToolUseFailure paired with blocked preToolUse MUST NOT create a fake post_tool/fail!
    rc, out, _ = handle_hook_invocation(
        "cursor",
        "postToolUseFailure",
        json.dumps({"conversation_id": "cur-1", "workspace_roots": [str(ws)], "hook_event_name": "postToolUseFailure", "tool_name": "StrReplace", "tool_use_id": "t1", "tool_input": {"file_path": ".env"}, "error_message": "[scargate:no-env] Do not write .env", "failure_type": "permission_denied"}),
        state_dir=sdir,
    )
    assert rc == 0 and json.loads(out) == {}
    sess_file = next((sdir / "sessions").glob("*.jsonl"))
    ev_rows = [json.loads(ln)["event"] for ln in sess_file.read_text(encoding="utf-8").splitlines() if ln.strip() and json.loads(ln).get("rec_type") == "event"]
    assert not any(e["kind"] == "post_tool" and e["tool_use_id"] == "fail:t1" for e in ev_rows)

    # 3. preToolUse ask -> exit 0, permission: "ask"
    rc, out, err = handle_hook_invocation(
        "cursor",
        "preToolUse",
        json.dumps({"conversation_id": "cur-1", "cwd": str(ws), "hook_event_name": "preToolUse", "tool_name": "Shell", "tool_use_id": "t2", "tool_input": {"command": "deploy prod"}}),
        state_dir=sdir,
    )
    assert rc == 0 and json.loads(out)["permission"] == "ask"

    # 4. postToolUse (uses tool_output, NOT tool_response) & postToolUseFailure (falls back to workspace_roots[0])
    rc, out, _ = handle_hook_invocation(
        "cursor",
        "postToolUse",
        json.dumps({"conversation_id": "cur-1", "cwd": str(ws), "hook_event_name": "postToolUse", "tool_name": "Write", "tool_use_id": "t3", "tool_input": {"file_path": "app.py"}, "tool_output": "wrote app.py"}),
        state_dir=sdir,
    )
    assert rc == 0 and json.loads(out) == {}

    rc, out, _ = handle_hook_invocation(
        "cursor",
        "postToolUseFailure",
        json.dumps({"conversation_id": "cur-1", "workspace_roots": [str(ws)], "hook_event_name": "postToolUseFailure", "tool_name": "Shell", "tool_use_id": "t4", "tool_input": {"command": "pytest -q"}, "error_message": "1 failed (exit code 1)", "failure_type": "error"}),
        state_dir=sdir,
    )
    assert rc == 0 and json.loads(out) == {}

    # 5. stop (loop_count=0) -> followup_message blocks once; stop (loop_count=1) even after followup user_msg -> anti-loop allows exit!
    rc, out, _ = handle_hook_invocation(
        "cursor",
        "stop",
        json.dumps({"conversation_id": "cur-1", "workspace_roots": [str(ws)], "hook_event_name": "stop", "status": "completed", "loop_count": 0}),
        state_dir=sdir,
    )
    assert rc == 0 and "stop-need-test" in json.loads(out).get("followup_message", "")

    handle_hook_invocation(
        "cursor",
        "beforeSubmitPrompt",
        json.dumps({"conversation_id": "cur-1", "workspace_roots": [str(ws)], "hook_event_name": "beforeSubmitPrompt", "prompt": "[scargate:stop-need-test] followup"}),
        state_dir=sdir,
    )
    rc2, out2, _ = handle_hook_invocation(
        "cursor",
        "stop",
        json.dumps({"conversation_id": "cur-1", "workspace_roots": [str(ws)], "hook_event_name": "stop", "status": "completed", "loop_count": 1}),
        state_dir=sdir,
    )
    assert rc2 == 0 and json.loads(out2) == {}


def test_cursor_json_string_tool_output_and_background_shell_p0_d(tmp_path: Path) -> None:
    """P0-D: Cursor JSON-stringified tool_output (`exitCode: 1` or `shell_id`/`pid`) MUST NOT unlock deploy!"""
    sdir = tmp_path / "state"
    ws = tmp_path / "ws"
    ws.mkdir()
    save_gate(
        sdir / "gates",
        {
            "id": "pytest-before-deploy",
            "title": "Require passing pytest before deploy",
            "track": "objective",
            "action": "deny",
            "state": "enforce",
            "scope": "global",
            "reason": "Run passing pytest before deploy",
            "requires_events": ["pre_tool", "post_tool"],
            "condition": {
                "type": "sequence",
                "mode": "require_prior",
                "since_event": {"kind": "post_tool", "tool": ["edit", "write"]},
                "require_event": {"kind": "post_tool", "tool": ["shell"], "program": ["pytest"], "outcome": "ok"},
                "trigger": {"kind": "pre_tool", "tool": ["shell"], "command_regex": r"\bdeploy\b"},
            },
        },
    )
    compile_gates(sdir, mode="enforce", client_modes={"cursor": "enforce"})

    cases = [
        ("s-str-fail", json.dumps({"output": "FAIL", "exitCode": 1}), "deny"),
        ("s-str-bg", json.dumps({"shell_id": "s1", "pid": 123}), "deny"),
        ("s-dict-fail", {"output": "FAIL", "exitCode": 1}, "deny"),
        ("s-str-ok", json.dumps({"output": "1 passed", "exitCode": 0}), "allow"),
    ]
    for cid, tool_out, expected_perm in cases:
        handle_hook_invocation(
            "cursor",
            "postToolUse",
            json.dumps({"conversation_id": cid, "cwd": str(ws), "hook_event_name": "postToolUse", "tool_name": "Write", "tool_use_id": "w1", "tool_input": {"file_path": "app.py"}, "tool_output": "ok"}),
            state_dir=sdir,
        )
        handle_hook_invocation(
            "cursor",
            "postToolUse",
            json.dumps({"conversation_id": cid, "cwd": str(ws), "hook_event_name": "postToolUse", "tool_name": "Shell", "tool_use_id": "t1", "tool_input": {"command": "pytest -q"}, "tool_output": tool_out}),
            state_dir=sdir,
        )
        rc, out, _ = handle_hook_invocation(
            "cursor",
            "preToolUse",
            json.dumps({"conversation_id": cid, "cwd": str(ws), "hook_event_name": "preToolUse", "tool_name": "Shell", "tool_use_id": "d1", "tool_input": {"command": "deploy prod"}}),
            state_dir=sdir,
        )
        assert rc == 0
        assert json.loads(out)["permission"] == expected_perm, f"case {cid} failed: {out}"


def test_cursor_importer_torn_eof_subagents_and_doctor(tmp_path: Path) -> None:
    tx_dir = tmp_path / "proj-a" / "agent-transcripts" / "sess-cur-1"
    tx_dir.mkdir(parents=True)
    lines = [
        json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "Fix the bug in app.py"}]}}),
        json.dumps({"role": "assistant", "message": {"content": [{"type": "tool_use", "id": "u1", "name": "StrReplace", "input": {"file_path": "app.py"}}]}}),
        json.dumps({"type": "turn_ended", "status": "success"}),
        '{"role": "user", "truncated_eof',  # torn EOF line must be skipped cleanly
    ]
    (tx_dir / "sess-cur-1.jsonl").write_text("\n".join(lines), encoding="utf-8")

    sub_dir = tx_dir / "subagents"
    sub_dir.mkdir()
    (sub_dir / "sub-1.jsonl").write_text(
        json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "subagent work"}]}}) + "\n",
        encoding="utf-8",
    )

    sessions = load_sessions(["cursor"], roots={"cursor": tmp_path})
    assert len(sessions) == 1
    s = sessions[0]
    assert s["client"] == "cursor" and s["session_id"] == "sess-cur-1"
    assert s["started_at"].endswith("Z")
    assert [e["kind"] for e in s["events"]] == ["user_msg", "pre_tool", "stop"]
    assert s["events"][1]["tool"] == "edit" and s["events"][1]["path"] == "app.py"
    assert "post_tool" not in s["observed_capabilities"]

    # P1-M: Pre-only Cursor transcript MUST be counted as unknown/unsupported (effective_sessions=0) for post_tool sequence gates!
    post_seq_gate = {
        "id": "need-pytest-ok",
        "action": "deny",
        "state": "enforce",
        "reason": "need pytest ok",
        "requires_events": ["pre_tool", "post_tool"],
        "condition": {
            "type": "sequence",
            "mode": "require_prior",
            "since_event": {"kind": "post_tool", "tool": ["edit", "write"]},
            "require_event": {"kind": "post_tool", "tool": ["shell"], "program": ["pytest"], "outcome": "ok"},
            "trigger": {"kind": "pre_tool", "tool": ["shell"], "command_regex": r"\bdeploy\b"},
        },
    }
    bt = backtest_gate_on_sessions(post_seq_gate, sessions)
    assert bt["unsupported_sessions"] == 1 and bt["unknown_sessions"] == 1 and bt["effective_sessions"] == 0

    # P1-M Round-3: Partial transcript (1 tool has JSON-string tool_result, another pre_tool lacks post_tool)
    # MUST still NOT claim complete `post_tool` observability AND must classify JSON-string exitCode=1 as fail!
    partial_dir = tmp_path / "proj-a" / "agent-transcripts" / "sess-cur-partial"
    partial_dir.mkdir(parents=True)
    partial_lines = [
        json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "edit and deploy"}]}}),
        json.dumps({"role": "assistant", "message": {"content": [{"type": "tool_use", "id": "u_edit", "name": "Write", "input": {"file_path": "app.py"}}]}}),
        json.dumps({"role": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "u_edit", "content": json.dumps({"output": "FAIL", "exitCode": 1})}]}}),
        json.dumps({"role": "assistant", "message": {"content": [{"type": "tool_use", "id": "u_pytest", "name": "Shell", "input": {"command": "pytest -q"}}]}}),
        json.dumps({"role": "assistant", "message": {"content": [{"type": "tool_use", "id": "u_dep", "name": "Shell", "input": {"command": "deploy prod"}}]}}),
    ]
    (partial_dir / "sess-cur-partial.jsonl").write_text("\n".join(partial_lines) + "\n", encoding="utf-8")
    p_sessions = [s for s in load_sessions(["cursor"], roots={"cursor": tmp_path}) if s["session_id"] == "sess-cur-partial"]
    assert len(p_sessions) == 1
    assert "post_tool" not in p_sessions[0]["observed_capabilities"]
    post_edit = next(e for e in p_sessions[0]["events"] if e["kind"] == "post_tool" and e["tool_use_id"] == "post:u_edit")
    assert post_edit["outcome"] == "fail" and post_edit["exit_code"] == 1
    bt_partial = backtest_gate_on_sessions(post_seq_gate, p_sessions)
    assert bt_partial["unsupported_sessions"] == 1 and bt_partial["effective_sessions"] == 0

    # P1-M Round-4: Duplicate tool_use_id where 2 pre_tools share id "dup" but only 1 post_tool exists -> STILL incomplete!
    dup_dir = tmp_path / "proj-a" / "agent-transcripts" / "sess-cur-dup"
    dup_dir.mkdir(parents=True)
    dup_lines = [
        json.dumps({"role": "assistant", "message": {"content": [{"type": "tool_use", "id": "dup", "name": "Write", "input": {"file_path": "a.py"}}]}}),
        json.dumps({"role": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "dup", "content": "ok"}]}}),
        json.dumps({"role": "assistant", "message": {"content": [{"type": "tool_use", "id": "dup", "name": "Shell", "input": {"command": "pytest -q"}}]}}),
    ]
    (dup_dir / "sess-cur-dup.jsonl").write_text("\n".join(dup_lines) + "\n", encoding="utf-8")
    dup_sessions = [s for s in load_sessions(["cursor"], roots={"cursor": tmp_path}) if s["session_id"] == "sess-cur-dup"]
    assert len(dup_sessions) == 1 and "post_tool" not in dup_sessions[0]["observed_capabilities"]

    with_sub = load_sessions(["cursor"], roots={"cursor": tmp_path}, include_subagents=True)
    assert len(with_sub) == 4

    st = run_synthetic_client_selftest("cursor")
    assert st["ok"] is True, st
    matrix = summarize_client_compatibility(
        [
            {
                "id": "g1",
                "action": "deny",
                "state": "enforce",
                "reason": "no env",
                "requires_events": ["pre_tool"],
                "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["edit"], "path_globs": [".env"]}},
            }
        ]
    )
    assert "cursor" in matrix and matrix["cursor"][0]["supported"] is True
    errs = validate_client_overrides_patch({"clients": {"cursor": {"tool_aliases": {"Shell": "read"}}}})
    assert any("built-in" in e.lower() for e in errs)
