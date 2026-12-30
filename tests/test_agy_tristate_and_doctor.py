"""Tests for Cantus Top-5 upgrades + 3-layer drift resilience:
1. Tri-state evaluation + Client capability matrix (AGY missing stdout, missing cwd backtest)
2. Antigravity native `hooks.json` adapter, strict ASCII protojson emitter, double-mount dedup
3. Shared `normalize_agy_tool()` + `importers/antigravity.py` online/offline parity
4. Shell write-target extraction + `Stop` unresolved carryover (never miscounted as Verified Save)
5. Schema drift capture (`drift.jsonl`), `scar doctor` self-test, and validated `client_overrides.json` repair
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scargate.adapters import detect_clients, mount_hooks, unmount_hooks
from scargate.backtest import backtest_gate_on_sessions
from scargate.doctor import (
    repair_drift_with_llm,
    run_doctor,
    run_synthetic_client_selftest,
    validate_client_overrides_patch,
)
from scargate.dsl import compile_gates, save_gate, summarize_client_compatibility
from scargate.hook_runtime import (
    TRI_MATCHED,
    TRI_NOT_MATCHED,
    TRI_UNKNOWN,
    check_gate_client_compatibility,
    evaluate_event,
    evaluate_gate_tri,
    extract_shell_write_targets,
    handle_hook_invocation,
    make_event,
    normalize_hook_payload,
    parse_shell_command,
)
from scargate.importers.antigravity import parse_antigravity_jsonl
from scargate.lifecycle import _read_jsonl, compute_gate_accounting
from scargate.providers import LLMProvider


class _MockRepairProvider(LLMProvider):
    def __init__(self, reply: str) -> None:
        self.reply = reply

    def complete(self, prompt: str, *, system: str = "") -> str:
        return self.reply


def test_tristate_prevents_vacuous_agy_not_text_regex_and_honest_capabilities():
    gpu_gate = {
        "id": "ml-no-t4",
        "title": "Block train on Tesla T4 using post_tool stdout",
        "track": "objective",
        "action": "deny",
        "state": "enforce",
        "scope": "global",
        "reason": "Never launch on T4",
        "requires_events": ["pre_tool", "post_tool"],
        "condition": {
            "type": "sequence",
            "mode": "require_prior",
            "always_require": True,
            "trigger": {"kind": "pre_tool", "tool": "shell", "command_regex": r"train\.py"},
            "require_event": {
                "kind": "post_tool",
                "tool": "shell",
                "command_regex": r"check_gpu\.py",
                "outcome": "ok",
                "not_text_regex": r"Tesla T4",
            },
        },
    }

    # Capability matrix honestly marks this gate supported on qoder/claude, UNSUPPORTED on antigravity!
    assert check_gate_client_compatibility(gpu_gate, "qoder")[0] is True
    assert check_gate_client_compatibility(gpu_gate, "claude")[0] is True
    agy_ok, agy_reasons = check_gate_client_compatibility(gpu_gate, "antigravity")
    assert agy_ok is False
    assert any("post_output_text" in r for r in agy_reasons)

    # Even directly in evaluate_gate_tri: AGY PostToolUse sets output_text_available=False -> TRI_UNKNOWN!
    post_agy = normalize_hook_payload(
        "antigravity",
        "PostToolUse",
        {
            "conversationId": "c1",
            "cwd": "/tmp",
            "hookEventName": "PostToolUse",
            "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": "python check_gpu.py"}},
        },
    )
    assert post_agy["output_text_available"] is False
    pre_train = normalize_hook_payload(
        "antigravity",
        "PreToolUse",
        {
            "conversationId": "c1",
            "cwd": "/tmp",
            "hookEventName": "PreToolUse",
            "toolCall": {"id": "t2", "name": "run_command", "args": {"CommandLine": "python train.py"}},
        },
    )
    tri, _ = evaluate_gate_tri(gpu_gate, pre_train, [post_agy], run_probe=False)
    assert tri == TRI_UNKNOWN

    # Meanwhile a gate explicitly reading `source: "error"` IS supported on AGY!
    err_gate = {
        "id": "agy-err-source-ok",
        "title": "Match explicit error text",
        "track": "objective",
        "action": "deny",
        "state": "enforce",
        "scope": "global",
        "reason": "Error pattern detected",
        "requires_events": ["pre_tool", "post_tool"],
        "condition": {
            "type": "count",
            "trigger": {"kind": "pre_tool", "tool": "shell", "program": "pytest"},
            "count_event": {"kind": "post_tool", "tool": "shell", "outcome": "fail", "source": "error", "text_regex": "exit status 1"},
            "threshold": 2,
        },
    }
    assert check_gate_client_compatibility(err_gate, "antigravity")[0] is True

    # Tool-level hint is UNSUPPORTED on AGY (never silently upgraded to ask!); session user_msg hint IS supported!
    tool_hint = {
        "id": "tool-hint-uv",
        "action": "hint",
        "state": "enforce",
        "reason": "Use uv",
        "requires_events": ["pre_tool"],
        "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": "shell", "program": "pip"}},
    }
    sess_hint = {
        "id": "session-hint-style",
        "action": "hint",
        "state": "enforce",
        "reason": "Remember workspace policy",
        "requires_events": ["user_prompt_submit"],
        "condition": {"type": "match", "match": {"kind": "user_msg", "text_regex": "deploy"}},
    }
    assert check_gate_client_compatibility(tool_hint, "antigravity")[0] is False
    assert check_gate_client_compatibility(sess_hint, "antigravity")[0] is True


def test_tristate_backtest_counts_unknown_missing_cwd_separately():
    gate = {
        "id": "ml-marker-gate",
        "action": "deny",
        "state": "enforce",
        "reason": "Require check",
        "applies_when": {"workspace_markers_any": ["special_ml_marker.toml"]},
        "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": "shell", "program": "python"}},
    }
    s_unknown = {
        "client": "qoder",
        "session_id": "s_deleted",
        "started_at": "2026-12-01T00:00:00Z",
        "events": [
            make_event(session_id="s_deleted", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "python app.py"}, cwd="/nonexistent/deleted_repo"),
        ],
    }
    s_hit = {
        "client": "qoder",
        "session_id": "s_hit",
        "started_at": "2026-12-02T00:00:00Z",
        "events": [
            make_event(session_id="s_hit", client="qoder", kind="pre_tool", raw_tool="Read", tool_input={"file_path": "special_ml_marker.toml"}, cwd="/nonexistent/ml_repo"),
            make_event(session_id="s_hit", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "python train.py"}, cwd="/nonexistent/ml_repo"),
        ],
    }
    bt = backtest_gate_on_sessions(gate, [s_unknown, s_hit])
    assert bt["total_hits"] == 1
    assert bt["unknown_sessions"] == 1
    assert bt["effective_sessions"] == 1
    assert bt["session_hit_ratio"] == 1.0


def test_agy_mount_unmount_strict_emitter_preinvocation_and_double_mount_dedup(tmp_path: Path):
    sdir = tmp_path / "state"
    proj = tmp_path / "repo"
    hooks_json = proj / ".agents" / "hooks.json"
    hooks_json.parent.mkdir(parents=True)
    # Co-existing user hook must be preserved losslessly!
    hooks_json.write_text(
        json.dumps({"lint-checker": {"PostToolUse": [{"matcher": "run_command", "hooks": [{"type": "command", "command": "./lint.sh"}]}]}}),
        encoding="utf-8",
    )

    res = mount_hooks("agy", state_dir=sdir, project_dir=proj)
    assert res["client"] == "antigravity"
    mounted_data = json.loads(hooks_json.read_text(encoding="utf-8"))
    assert "lint-checker" in mounted_data
    assert "scargate" in mounted_data
    assert set(mounted_data["scargate"].keys()) >= {"PreToolUse", "PostToolUse", "PreInvocation", "Stop"}

    # Save gates: 1 PreToolUse deny, 1 PreInvocation session hint, 1 count=2 gate
    save_gate(
        sdir / "gates",
        {
            "id": "agy-deny-env",
            "title": "Deny .env",
            "action": "deny",
            "state": "enforce",
            "reason": "禁止修改敏感文件 .env",
            "requires_events": ["pre_tool"],
            "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["edit", "write"], "path_globs": [".env"]}},
        },
    )
    save_gate(
        sdir / "gates",
        {
            "id": "agy-session-hint",
            "title": "Deploy hint",
            "action": "hint",
            "state": "enforce",
            "reason": "提醒：发布前先核对变更日志",
            "requires_events": ["user_prompt_submit"],
            "condition": {"type": "match", "match": {"kind": "user_msg", "text_regex": "发布|deploy"}},
        },
    )
    save_gate(
        sdir / "gates",
        {
            "id": "agy-count-2",
            "title": "Break 2x fail loop",
            "action": "deny",
            "state": "enforce",
            "reason": "连续失败 2 次请先排查",
            "requires_events": ["pre_tool", "post_tool"],
            "condition": {
                "type": "count",
                "trigger": {"kind": "pre_tool", "tool": "shell", "program": "pytest"},
                "count_event": {"kind": "post_tool", "tool": "shell", "program": "pytest", "outcome": "fail"},
                "same_signature": True,
                "threshold": 2,
            },
        },
    )
    compile_gates(sdir, mode="enforce")

    # 1. Strict AGY PreToolUse deny: exit 0, ASCII-safe JSON, strict keys
    rc, out, err = handle_hook_invocation(
        "antigravity",
        "PreToolUse",
        json.dumps(
            {
                "conversationId": "conv-agy-1",
                "cwd": str(proj),
                "hookEventName": "PreToolUse",
                "toolCall": {"id": "tc_1", "name": "edit_file", "args": {"Path": ".env"}},
            }
        ),
        state_dir=sdir,
    )
    assert rc == 0 and err == ""
    assert all(ord(ch) < 128 for ch in out), "AGY JSON must use ensure_ascii=True for Windows .cmd safety"
    parsed = json.loads(out)
    assert parsed["decision"] == "deny" and "agy-deny-env" in parsed["reason"]
    assert set(parsed.keys()) == {"decision", "reason"}

    # 2. PreInvocation: invocationNum==0 injects hint, invocationNum==1 returns {} without spamming
    rc0, out0, _ = handle_hook_invocation(
        "antigravity",
        "PreInvocation",
        json.dumps({"conversationId": "conv-agy-1", "cwd": str(proj), "hookEventName": "PreInvocation", "invocationNum": 0, "lastUserInput": "帮我准备发布"}),
        state_dir=sdir,
    )
    assert rc0 == 0 and "agy-session-hint" in json.loads(out0)["injectSteps"][0]["systemMessage"]["systemMessage"]
    rc1, out1, _ = handle_hook_invocation(
        "antigravity",
        "PreInvocation",
        json.dumps({"conversationId": "conv-agy-1", "cwd": str(proj), "hookEventName": "PreInvocation", "invocationNum": 1, "lastUserInput": "帮我准备发布"}),
        state_dir=sdir,
    )
    assert rc1 == 0 and json.loads(out1) == {}

    # 3. Double-mount dedup: same failed toolCall.id sent TWICE must count ONCE (not reach threshold=2!)
    fail_payload = json.dumps(
        {
            "conversationId": "conv-agy-2",
            "cwd": str(proj),
            "hookEventName": "PostToolUse",
            "toolCall": {"id": "dup_call_1", "name": "run_command", "args": {"CommandLine": "pytest -q"}},
            "error": "exit status 1",
        }
    )
    handle_hook_invocation("antigravity", "PostToolUse", fail_payload, state_dir=sdir)
    handle_hook_invocation("antigravity", "PostToolUse", fail_payload, state_dir=sdir)  # duplicate!
    rc_next, out_next, _ = handle_hook_invocation(
        "antigravity",
        "PreToolUse",
        json.dumps(
            {
                "conversationId": "conv-agy-2",
                "cwd": str(proj),
                "hookEventName": "PreToolUse",
                "toolCall": {"id": "call_2", "name": "run_command", "args": {"CommandLine": "pytest -q"}},
            }
        ),
        state_dir=sdir,
    )
    assert rc_next == 0 and json.loads(out_next) == {}, "Duplicate PostToolUse must NOT double-count!"

    # 4. Lossless unmount preserves user's lint-checker hook
    unm = unmount_hooks("antigravity", project_dir=proj)
    assert unm["removed"] >= 4
    after = json.loads(hooks_json.read_text(encoding="utf-8"))
    assert "scargate" not in after
    assert "lint-checker" in after


def test_agy_importer_and_live_hook_parity(tmp_path: Path):
    transcript = tmp_path / "brain" / "conv-parity" / ".system_generated" / "logs" / "transcript.jsonl"
    transcript.parent.mkdir(parents=True)
    rows = [
        {"type": "USER_INPUT", "created_at": "2026-12-29T10:00:00Z", "content": "<USER_REQUEST>Fix billing.py</USER_REQUEST>"},
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 2,
            "created_at": "2026-12-29T10:00:05Z",
            "tool_calls": [
                {"name": "edit_file", "args": {"Path": json.dumps(r"e:\repo\src\billing.py")}},
                {"name": "run_command", "args": {"CommandLine": json.dumps("pytest -q")}},
            ],
        },
        {"type": "GENERIC", "created_at": "2026-12-29T10:00:06Z", "content": "Made 1 replacement"},
        {"type": "GENERIC", "created_at": "2026-12-29T10:00:07Z", "content": "Command exited with code 1.\nAssertionError"},
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    sess = parse_antigravity_jsonl(transcript)
    assert sess is not None
    evs = sess["events"]
    pre_edit = next(e for e in evs if e["kind"] == "pre_tool" and e["tool"] == "edit")
    pre_shell = next(e for e in evs if e["kind"] == "pre_tool" and e["tool"] == "shell")
    post_shell = next(e for e in evs if e["kind"] == "post_tool" and e["tool"] == "shell")

    live_edit = normalize_hook_payload(
        "antigravity",
        "PreToolUse",
        {"conversationId": "conv-parity", "cwd": "e:\\repo", "hookEventName": "PreToolUse", "toolCall": {"id": "1", "name": "edit_file", "args": {"Path": "e:\\repo\\src\\billing.py"}}},
    )
    live_shell = normalize_hook_payload(
        "antigravity",
        "PreToolUse",
        {"conversationId": "conv-parity", "cwd": "e:\\repo", "hookEventName": "PreToolUse", "toolCall": {"id": "2", "name": "run_command", "args": {"CommandLine": "pytest -q"}}},
    )
    assert pre_edit["path"] == live_edit["path"] == "e:/repo/src/billing.py"
    assert pre_shell["command_segments"] == live_shell["command_segments"] == [["pytest", "-q"]]
    assert post_shell["outcome"] == "fail" and post_shell["exit_code"] == 1


def test_shell_write_target_extraction_and_stop_unresolved_carryover(tmp_path: Path):
    # 1. Shell write-target extraction catches redirects, tee, sed -i, cp, Set-Content — ignores /dev/null & cat
    for cmd, expected in [
        ("echo 'KEY=1' >> .env", ".env"),
        ("echo hi | tee -a config/secrets.yaml", "config/secrets.yaml"),
        ("sed -i 's/a/b/' .env", ".env"),
        ("cp .env.example .env", ".env"),
        ("Set-Content -Path .env -Value 'X=1'", ".env"),
    ]:
        segs, ok = parse_shell_command(cmd)
        assert ok
        assert expected in extract_shell_write_targets(segs), f"Missed write target in: {cmd}"

    segs_safe, _ = parse_shell_command("cat .env > /dev/null")
    assert extract_shell_write_targets(segs_safe) == []

    # 2. Existing edit/write path_globs gate catches `echo KEY=1 >> .env` in PreToolUse!
    sdir = tmp_path / "state"
    ws = tmp_path / "ws"
    ws.mkdir()
    env_file = ws / ".env"
    env_file.write_text("SECRET=1\n", encoding="utf-8")

    edit_gate = {
        "id": "protect-env",
        "action": "deny",
        "state": "enforce",
        "reason": "Do not modify .env",
        "requires_events": ["pre_tool"],
        "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": ["edit", "write"], "path_globs": [".env"]}},
    }
    stop_gate = {
        "id": "stop-probe-env",
        "action": "deny",
        "state": "enforce",
        "reason": "Workspace probe caught .env modification",
        "requires_events": ["stop"],
        "condition": {"type": "match", "match": {"kind": "stop"}},
        "workspace_probe": {"forbidden_path_globs": [".env"]},
    }
    save_gate(sdir / "gates", edit_gate)
    save_gate(sdir / "gates", stop_gate)
    compile_gates(sdir, mode="enforce")

    rc_sh, _, err_sh = handle_hook_invocation(
        "qoder",
        "PreToolUse",
        json.dumps({"session_id": "s-sh", "cwd": str(ws), "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "u1", "tool_input": {"command": "echo 'X=1' >> .env"}}),
        state_dir=sdir,
    )
    assert rc_sh == 2 and "protect-env" in err_sh

    # 3. Stop #1 deny + Stop #2 continuationActive -> unresolved_stop, carryover injected, NOT counted as Verified Save!
    rc_s1, out_s1, _ = handle_hook_invocation(
        "antigravity",
        "Stop",
        json.dumps({"conversationId": "s-unres", "cwd": str(ws), "hookEventName": "Stop", "continuationActive": False}),
        state_dir=sdir,
    )
    assert rc_s1 == 0 and json.loads(out_s1)["decision"] == "continue"

    rc_s2, out_s2, _ = handle_hook_invocation(
        "antigravity",
        "Stop",
        json.dumps({"conversationId": "s-unres", "cwd": str(ws), "hookEventName": "Stop", "continuationActive": True}),
        state_dir=sdir,
    )
    assert rc_s2 == 0 and json.loads(out_s2) == {}

    # Next turn's PreInvocation receives the unresolved carryover note once
    rc_next, out_next, _ = handle_hook_invocation(
        "antigravity",
        "PreInvocation",
        json.dumps({"conversationId": "s-unres", "cwd": str(ws), "hookEventName": "PreInvocation", "invocationNum": 0, "lastUserInput": "next task"}),
        state_dir=sdir,
    )
    assert rc_next == 0 and "unresolved" in json.loads(out_next)["injectSteps"][0]["systemMessage"]["systemMessage"].lower()

    # Lifecycle accounting MUST NOT credit unresolved_stop as a Verified Save!
    ledger = _read_jsonl(sdir / "ledger.jsonl")
    acc = compute_gate_accounting([edit_gate, stop_gate], ledger, state_dir=sdir)
    stop_stat = next(g for g in acc["gates"] if g["gate_id"] == "stop-probe-env")
    assert stop_stat["unresolved_stops"] == 1
    assert stop_stat["verified_saves"] == 0


def test_drift_capture_doctor_selftests_and_validated_llm_override_repair(tmp_path: Path, monkeypatch):
    # Exercise the synthetic protocol checks without starting installed clients.
    monkeypatch.setattr("scargate.adapters.discover_local_cli_binary", lambda _: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    sdir = tmp_path / "state"
    # 1. All 4 client synthetic deny self-tests pass out-of-the-box (0 LLM)
    for c in ("qoder", "claude", "antigravity", "codex"):
        st = run_synthetic_client_selftest(c)
        assert st["ok"] is True, f"Doctor selftest failed for {c}: {st}"

    # 2. Simulate an AGY future version renaming tool + command arg key
    drifted_payload = {
        "conversationId": "conv-drift",
        "cwd": str(tmp_path),
        "hookEventName": "PreToolUse",
        "toolCall": {"id": "d1", "name": "run_shell_v2", "args": {"ShellCmd": "pytest -q"}},
    }
    rc, out, _ = handle_hook_invocation("antigravity", "PreToolUse", json.dumps(drifted_payload), state_dir=sdir)
    assert rc == 0 and json.loads(out) == {}  # fail-open!
    drifts = _read_jsonl(sdir / "drift.jsonl")
    assert len(drifts) == 1
    assert drifts[0]["raw_tool"] == "run_shell_v2"
    assert "pytest" not in json.dumps(drifts[0])  # NEVER leaks raw command values!

    # 3. Validate patch rejects unsafe keys
    assert validate_client_overrides_patch({"clients": {"antigravity": {"exec": "rm -rf"}}}) != []

    # 4. Offline LLM repair produces validated JSON patch, verifies via replay, and saves client_overrides.json
    mock_prov = _MockRepairProvider(
        json.dumps(
            {
                "repairable": True,
                "reason": "Map AGY v2 run_shell_v2 -> shell and ShellCmd -> command",
                "patch": {
                    "clients": {
                        "antigravity": {
                            "command_keys": ["ShellCmd"],
                            "tool_aliases": {"run_shell_v2": "shell"},
                        }
                    }
                },
            }
        )
    )
    rep_res = repair_drift_with_llm(sdir, mock_prov, apply=True)
    assert rep_res["status"] == "repaired"
    assert rep_res["resolved"] == 1
    assert (sdir / "client_overrides.json").exists()

    # 5. Re-evaluating the exact drifted payload now parses cleanly with ZERO new drift!
    ev = normalize_hook_payload(
        "antigravity",
        "PreToolUse",
        drifted_payload,
        overrides=json.loads((sdir / "client_overrides.json").read_text(encoding="utf-8")),
    )
    assert ev["tool"] == "shell" and ev["command"] == "pytest -q"

    # 6. Full doctor report runs cleanly
    doc = run_doctor(sdir)
    assert {"qoder", "claude", "antigravity", "codex", "dsh"}.issubset({c["client"] for c in doc["clients"]})
    assert doc["has_overrides"] is True


def test_cantus_cp4_p0_and_p1_regressions(tmp_path: Path):
    from scargate.hook_runtime import canonicalize_tool

    # P0-4 & P1: Shell write targets handle trailing redirects, quoted `=>`, sudo, PowerShell flags, sed --in-place=.bak
    segs1, _ = parse_shell_command("cp a secret.py > /dev/null 2>&1")
    assert extract_shell_write_targets(segs1) == ["secret.py"]

    segs2, _ = parse_shell_command('git commit -m "a => b"')
    assert extract_shell_write_targets(segs2) == []

    segs3, _ = parse_shell_command("Out-File -Encoding utf8 .env")
    assert extract_shell_write_targets(segs3) == [".env"]

    segs4, _ = parse_shell_command("sudo tee .env")
    assert extract_shell_write_targets(segs4) == [".env"]

    segs5, _ = parse_shell_command("sed --in-place=.bak 's/a/b/' .env secrets.yaml")
    assert set(extract_shell_write_targets(segs5)) == {".env", "secrets.yaml"}

    # P0-5: Built-in tool hijack blocked in BOTH validator AND canonicalize_tool; drift-silencing & no-op patches rejected
    assert validate_client_overrides_patch({"clients": {"antigravity": {"tool_aliases": {"Bash": "read"}}}}) != []
    assert canonicalize_tool("Bash", tool_aliases={"Bash": "read"}) == "shell"

    sdir = tmp_path / "drift_sec"
    drifted = {
        "conversationId": "c-sec",
        "cwd": str(tmp_path),
        "hookEventName": "PreToolUse",
        "toolCall": {"id": "d1", "name": "run_shell_v2", "args": {"ShellCmd": "pytest"}},
    }
    handle_hook_invocation("antigravity", "PreToolUse", json.dumps(drifted), state_dir=sdir)

    # Aliasing shell tool to `search` silences drift without extracting `command` -> MUST FAIL selftest!
    bad_silence = _MockRepairProvider(
        json.dumps({"repairable": True, "reason": "bad", "patch": {"clients": {"antigravity": {"tool_aliases": {"run_shell_v2": "search"}}}}})
    )
    assert repair_drift_with_llm(sdir, bad_silence)["status"] == "selftest_failed"

    # Malformed non-JSON reply handled cleanly without crashing
    assert repair_drift_with_llm(sdir, _MockRepairProvider("{not valid json"))["status"] == "invalid_response"

    # Real repair succeeds once, then re-running same patch is rejected as 0 newly_resolved!
    good_prov = _MockRepairProvider(
        json.dumps({"repairable": True, "reason": "ok", "patch": {"clients": {"antigravity": {"command_keys": ["ShellCmd"], "tool_aliases": {"run_shell_v2": "shell"}}}}})
    )
    assert repair_drift_with_llm(sdir, good_prov, apply=True)["status"] == "repaired"
    assert repair_drift_with_llm(sdir, good_prov, apply=False)["status"] == "selftest_failed"

    # P0-1 & P0-2 & P1: Stop external stop_hook_active still evaluates; reused tool_use_id with new cmd NOT skipped; string invocationNum="3" skipped
    sdir2 = tmp_path / "stop_dedup"
    ws = tmp_path / "ws2"
    ws.mkdir()
    (ws / ".env").write_text("K=1\n", encoding="utf-8")
    save_gate(
        sdir2 / "gates",
        {
            "id": "deny-env-stop",
            "action": "deny",
            "state": "enforce",
            "reason": "env modified",
            "requires_events": ["stop"],
            "condition": {"type": "match", "match": {"kind": "stop"}},
            "workspace_probe": {"forbidden_path_globs": [".env"]},
        },
    )
    save_gate(
        sdir2 / "gates",
        {
            "id": "deny-rm",
            "action": "deny",
            "state": "enforce",
            "reason": "no rm",
            "requires_events": ["pre_tool"],
            "condition": {"type": "match", "match": {"kind": "pre_tool", "tool": "shell", "program": "rm"}},
        },
    )
    compile_gates(sdir2, mode="enforce")

    # External hook set stop_hook_active=True without prior scargate stop deny -> scargate MUST still evaluate & deny!
    rc_ext, _, err_ext = handle_hook_invocation(
        "qoder",
        "Stop",
        json.dumps({"session_id": "s-ext", "cwd": str(ws), "hook_event_name": "Stop", "stop_hook_active": True}),
        state_dir=sdir2,
    )
    assert rc_ext == 2 and "deny-env-stop" in err_ext

    # Reused tool_use_id with different command (`rm` after `echo`) MUST NOT inherit earlier `allow`!
    handle_hook_invocation(
        "qoder",
        "PreToolUse",
        json.dumps({"session_id": "s-reuse", "cwd": str(ws), "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "same_id", "tool_input": {"command": "echo ok"}}),
        state_dir=sdir2,
    )
    rc_rm, _, err_rm = handle_hook_invocation(
        "qoder",
        "PreToolUse",
        json.dumps({"session_id": "s-reuse", "cwd": str(ws), "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "same_id", "tool_input": {"command": "rm -rf build"}}),
        state_dir=sdir2,
    )
    assert rc_rm == 2 and "deny-rm" in err_rm

    # P1: protojson string invocationNum="3" skipped; unknown client returns False
    rc_str_inv, out_str_inv, _ = handle_hook_invocation(
        "antigravity",
        "PreInvocation",
        json.dumps({"conversationId": "c-inv", "cwd": str(ws), "hookEventName": "PreInvocation", "invocationNum": "3", "lastUserInput": "hi"}),
        state_dir=sdir2,
    )
    assert rc_str_inv == 0 and json.loads(out_str_inv) == {}
    assert check_gate_client_compatibility({"id": "g", "action": "deny", "condition": {"type": "match", "match": {"kind": "pre_tool"}}}, "unknown_ide")[0] is False
