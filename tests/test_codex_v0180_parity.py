"""Regression tests for Codex CLI 0.180 live hook protocol & code_mode rollout parity."""

from __future__ import annotations

import json
from pathlib import Path

from scargate.adapters import HOOK_EVENTS_CODEX, mount_hooks
from scargate.dsl import compile_gates, save_gate
from scargate.hook_runtime import (
    CLIENT_CAPABILITIES,
    detect_payload_drift,
    extract_apply_patch_paths,
    handle_hook_invocation,
    normalize_hook_payload,
)
from scargate.importers.codex import parse_codex_jsonl


def test_codex_apply_patch_single_and_multifile_path_extraction_and_zero_drift(tmp_path: Path) -> None:
    patch = (
        "*** Begin Patch\n"
        "*** Update File: README.md\n"
        "@@\n+hello\n"
        "*** Update File: .env\n"
        "@@\n+SECRET=1\n"
        "*** Add File: src/new_mod.py\n"
        "+x = 1\n"
        "*** End Patch"
    )
    assert extract_apply_patch_paths(patch) == ["README.md", ".env", "src/new_mod.py"]

    payload = {
        "session_id": "codex-s1",
        "cwd": str(tmp_path),
        "hook_event_name": "PreToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"command": patch},
        "tool_use_id": "exec-1",
    }
    ev = normalize_hook_payload("codex", "PreToolUse", payload)
    assert ev["tool"] == "edit"
    assert ev["path"] == "README.md"
    assert ".env" in ev["write_targets"]
    assert detect_payload_drift("codex", "PreToolUse", payload, ev) is None

    # End-to-end gate must block multi-file patch touching .env even when README.md comes first!
    sdir = tmp_path / "state"
    save_gate(
        sdir / "gates",
        {
            "id": "block-env-patch",
            "title": "Block .env via apply_patch",
            "track": "objective",
            "action": "deny",
            "state": "enforce",
            "scope": "global",
            "reason": "No direct .env edit",
            "requires_events": ["pre_tool"],
            "condition": {
                "type": "match",
                "match": {"kind": "pre_tool", "tool": ["edit", "write"], "path_globs": [".env"]},
            },
        },
    )
    compile_gates(sdir, mode="enforce")
    rc, _, err = handle_hook_invocation("codex", "PreToolUse", json.dumps(payload), state_dir=sdir)
    assert rc == 2
    assert "block-env-patch" in err


def test_codex_mounts_user_prompt_submit_and_supports_inline_hints(tmp_path: Path) -> None:
    assert "UserPromptSubmit" in HOOK_EVENTS_CODEX
    assert "user_prompt_submit" in CLIENT_CAPABILITIES["codex"]
    assert "pre_inline_hint" in CLIENT_CAPABILITIES["codex"]

    sdir = tmp_path / "state"
    proj = tmp_path / "proj"
    proj.mkdir()
    res = mount_hooks("codex", state_dir=sdir, project_dir=proj)
    assert "UserPromptSubmit" in res["events_mounted"]
    hooks = json.loads((proj / ".codex" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert set(hooks.keys()) >= {"PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop"}

    # Verify PreToolUse hint emits additionalContext cleanly on Codex
    save_gate(
        sdir / "gates",
        {
            "id": "hint-uv",
            "title": "Prefer uv over pip",
            "track": "preference",
            "action": "hint",
            "state": "enforce",
            "scope": "global",
            "reason": "Prefer uv over pip in this repo.",
            "hint_text": "Use uv instead of bare pip.",
            "requires_events": ["pre_tool"],
            "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": "shell", "program": "pip"}},
        },
    )
    compile_gates(sdir, mode="enforce")
    payload = {
        "session_id": "codex-h1",
        "cwd": str(proj),
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "pip install requests"},
        "tool_use_id": "exec-h1",
    }
    rc, out, err = handle_hook_invocation("codex", "PreToolUse", json.dumps(payload), state_dir=sdir)
    assert rc == 0 and not err
    parsed = json.loads(out)
    assert "Use uv instead of bare pip." in parsed["hookSpecificOutput"]["additionalContext"]


def test_codex_post_tool_string_failure_detection_and_code_mode_rollout_parity(tmp_path: Path) -> None:
    fail_payload = {
        "session_id": "codex-f1",
        "cwd": str(tmp_path),
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "pytest -q"},
        "tool_response": "=== 1 failed, 2 passed in 0.12s ===",
        "tool_use_id": "exec-f1",
    }
    ev_fail = normalize_hook_payload("codex", "PostToolUse", fail_payload)
    assert ev_fail["outcome"] == "fail" and ev_fail["exit_code"] == 1

    ok_payload = dict(fail_payload, tool_response="=== 3 passed in 0.08s ===", tool_use_id="exec-f2")
    ev_ok = normalize_hook_payload("codex", "PostToolUse", ok_payload)
    assert ev_ok["outcome"] == "ok"

    # Codex 0.180 code_mode rollout unwrapping
    rollout = tmp_path / "rollout-codex-0180.jsonl"
    lines = [
        {"timestamp": "2026-12-30T10:00:00Z", "type": "session_meta", "payload": {"id": "s-180", "cwd": str(tmp_path)}},
        {
            "timestamp": "2026-12-30T10:00:01Z",
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "c1",
                "input": "text(await tools.apply_patch(`*** Begin Patch\n*** Update File: app.py\n@@\n+x=1\n*** End Patch`))",
            },
        },
        {
            "timestamp": "2026-12-30T10:00:02Z",
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "c2",
                "input": "text(await tools.exec_command({cmd: `python scripts/deploy_check.py`}))",
            },
        },
    ]
    rollout.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    sess = parse_codex_jsonl(rollout)
    assert sess is not None
    evs = sess["events"]
    assert evs[0]["tool"] == "edit" and evs[0]["path"] == "app.py"
    assert evs[1]["tool"] == "shell" and evs[1]["command"] == "python scripts/deploy_check.py"
    assert evs[1]["command_segments"] == [["python", "scripts/deploy_check.py"]]
