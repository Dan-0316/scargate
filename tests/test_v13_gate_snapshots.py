"""Intervention evidence must survive edits to the live rule."""

import json

import pytest

from scargate import dsl, hook_runtime as rt, lifecycle


@pytest.fixture
def intervention(tmp_path, monkeypatch):
    monkeypatch.delenv("SCARGATE_DISABLE", raising=False)
    gate = {
        "id": "protect-env", "state": "enforce", "action": "deny",
        "reason": "PRIVATE_REASON", "provenance": {"raw_rule": "PRIVATE_CORRECTION"},
        "condition": {"type": "match", "match": {"tool": "edit", "path_globs": [".env"]}},
        "resolved_by": {"kind": "post_tool", "tool": "edit", "path_globs": [".env.example"]},
    }
    path = dsl.save_gate(tmp_path / "gates", gate)
    dsl.compile_gates(tmp_path, mode="enforce")
    for phase, target in [
        ("PreToolUse", ".env"), ("PreToolUse", ".env.example"), ("PostToolUse", ".env.example"), ("Stop", ""),
    ]:
        payload = {"session_id": "one", "hook_event_name": phase}
        if target:
            payload.update(tool_name="Edit", tool_input={"file_path": target}, tool_response={"exitCode": 0})
        rt.handle_hook_invocation("claude", phase, json.dumps(payload), state_dir=tmp_path)
    rows = lifecycle._read_jsonl(tmp_path / "ledger.jsonl")
    eid = rows[0]["event_id"]
    assert lifecycle.explain_event(tmp_path, eid)["record"]["verdict"] == "verified_save"
    return gate, path, rows, eid


def test_decision_time_rule_survives_edit_and_deletion(tmp_path, intervention):
    gate, path, rows, eid = intervention
    before = lifecycle.explain_event(tmp_path, eid)
    gate["resolved_by"]["path_globs"] = [".env.template"]
    dsl.save_gate(tmp_path / "gates", gate)
    dsl.compile_gates(tmp_path, mode="enforce")
    assert lifecycle.explain_event(tmp_path, eid) == before
    assert before["record"]["gate_source"] == "snapshot"
    assert len(before["record"]["gate_sha256"]) == 64
    assert before["record"]["gate_sha256"] in lifecycle.render_explain_terminal(before)
    assert "PRIVATE_" not in json.dumps([rows, before])
    assert "resolved_by" not in json.dumps(before)
    events = lifecycle.load_session_events(tmp_path, "one", "claude")
    acc = lifecycle.compute_gate_accounting([gate], rows, session_events_by_id={"one": events})
    assert acc["totals"]["verified_saves"] == 1
    assert acc["evidence_records"] == [before["record"]]
    path.unlink()
    assert lifecycle.explain_event(tmp_path, eid) == before
    lifecycle.record_feedback(tmp_path, eid, gate["id"], "false_positive")
    assert lifecycle.explain_event(tmp_path, eid)["record"]["verdict"] == "false_positive"


def test_legacy_rows_and_damaged_snapshots_are_distinguished(tmp_path, intervention):
    gate, _, rows, eid = intervention
    snapshots = rows[0].pop("gate_snapshots")
    legacy = lifecycle.compute_gate_accounting([gate], rows, state_dir=tmp_path)["evidence_records"][0]
    assert legacy["gate_source"] == "legacy_current" and legacy["gate_sha256"] is None
    assert legacy["verdict"] == "verified_save"
    snapshots[gate["id"]]["gate"]["resolved_by"]["path_globs"] = [".env.template"]
    rows[0]["gate_snapshots"] = snapshots
    acc = lifecycle.compute_gate_accounting([gate], rows, state_dir=tmp_path)
    assert acc["totals"]["verified_saves"] == 0
    assert acc["evidence_records"][0]["gate_source"] == "invalid_snapshot"
    assert acc["evidence_records"][0]["verdict"] == "pending"


def test_deferred_hint_keeps_pre_tool_rule_and_separate_shadow(tmp_path, monkeypatch):
    monkeypatch.delenv("SCARGATE_DISABLE", raising=False)
    gate = {
        "id": "prefer-uv", "state": "enforce", "action": "hint", "reason": "Prefer uv",
        "condition": {"type": "match", "match": {"tool": "shell", "program": "pip"}},
    }
    dsl.save_gate(tmp_path / "gates", gate)
    dsl.save_gate(tmp_path / "gates", dict(gate, id="other", state="shadow"))
    dsl.compile_gates(tmp_path, mode="enforce")
    payload = {"session_id": "dsh", "tool_use_id": "call", "tool_name": "pwsh", "tool_input": {"command": "pip list"}}
    rt.handle_hook_invocation("dsh", "PreToolUse", json.dumps(payload), state_dir=tmp_path)
    gate["condition"]["match"]["program"] = "python"
    dsl.save_gate(tmp_path / "gates", gate)
    dsl.compile_gates(tmp_path)
    payload.update(tool_response={"exitCode": 0}, delivered_pre_hint_gate_id="prefer-uv")
    rt.handle_hook_invocation("dsh", "PostToolUse", json.dumps(payload), state_dir=tmp_path)
    shadow, hint = lifecycle._read_jsonl(tmp_path / "ledger.jsonl")
    assert hint["gate_snapshots"]["prefer-uv"]["gate"]["condition"]["match"]["program"] == "pip"
    for row, verdict in [(shadow, "shadow_hit"), (hint, "hint_sent")]:
        record = lifecycle.explain_event(tmp_path, row["event_id"])["record"]
        assert record["gate_source"] == "snapshot" and record["verdict"] == verdict
