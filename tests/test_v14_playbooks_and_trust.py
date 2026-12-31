"""Trust, selection and the six wire protocols, without starting any client."""
import hashlib
import json
from unittest.mock import Mock

import pytest

from scargate import dsl, hook_runtime as rt, lifecycle, recovery
from scargate.ui_server import UIContext


GATE = {
    "id": "protect-env", "action": "deny", "state": "enforce", "reason": "Protected file",
    "condition": {"type": "match", "match": {"tool": "edit", "path_globs": [".env"]}},
}
PB = {
    "id": "safe-env", "gate_ids": ["protect-env"], "title": "Use a template",
    "steps": ["Edit .env.example.", "Run the check."], "ask_tip": "Try the template.",
    "verify_hint": "Wait for success.", "state": "approved",
}


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.delenv("SCARGATE_DISABLE", raising=False)


def test_playbook_validation_and_gate_metadata(tmp_path):
    assert not dsl.validate_gate(dict(GATE, provenance={"future": True}, intent={"goal": "safety"}))
    assert dsl.validate_gate(dict(GATE, intent=[]))
    assert not recovery.validate_playbook(PB)
    for overrides in [
        {"id": "a"}, {"id": "../bad"}, {"id": "x" * 65}, {"gate_ids": []}, {"gate_ids": [""]},
        {"title": " "}, {"title": "x" * 121}, {"steps": ["one\nline"]}, {"steps": ["ok", "\x1b[1m"]},
        {"steps": ["ok"] * 5}, {"steps": []}, {"steps": ["\t"]}, {"state": "enforce"}, {"scope": []},
        {"ask_tip": "x" * 141}, {"verify_hint": 1}, {"applies_when": {"workspace_types": ["unknown"]}},
        {"applies_when": {"session_signals_any": [{"command_regex": "["}]}},
        {"applies_when": {"session_signals_any": [{"mystery": True}]}},
        {"provenance": {"source": "forged", "evidence_tier": "L3_verified"}},
        {"provenance": {"source": "team_pack", "evidence_tier": "L4"}},
        {"stats": {"verified_recoveries": True, "failed_recoveries": 1}},
        {"stats": {"verified_recoveries": 1, "failed_recoveries": -1}},
    ]:
        assert recovery.validate_playbook({**PB, **overrides}), overrides
    with pytest.raises(ValueError):
        recovery.save_playbook(tmp_path, dict(PB, id="../bad"))
    (tmp_path / "playbooks").mkdir()
    (tmp_path / "playbooks/bad.json").write_text("{")
    (tmp_path / "playbooks/broken.json").write_text(json.dumps(dict(PB, steps=[])))
    dsl.save_gate(tmp_path / "gates", GATE)
    path, gates, issues = dsl.compile_gates(tmp_path, mode="enforce")
    assert len(gates) == 1 and len(issues) == 2
    assert json.loads(path.read_text())["playbooks"] == []


def test_v13_digest_survives_empty_playbooks_and_adds_exact_project_bytes(tmp_path):
    directory = tmp_path / ".scargate"
    pbs = directory / "playbooks"
    gates = directory / "gates"
    assert rt.compute_project_gates_hash(tmp_path) == ""
    (pbs / "nested").mkdir(parents=True)
    (pbs / "nested/ignored.yaml").write_text("ignored")
    (pbs / "notes.txt").write_text("ignored")
    gates.mkdir()
    assert rt.compute_project_gates_hash(tmp_path) == ""
    (gates / "g.json").write_bytes(b"{}\r\n")
    expected = hashlib.sha256(b"g.json\0{}\r\n\0")
    assert rt.compute_project_gates_hash(tmp_path) == expected.hexdigest()[:16]
    (pbs / "z.yaml").write_bytes(b"[]")
    (pbs / "b.yml").write_bytes(b"---\n{}")
    (pbs / "a.json").write_bytes(b"\xef\xbb\xbf{}")
    expected.update(b"\x01playbooks\0a.json\0\xef\xbb\xbf{}\0b.yml\0---\n{}\0z.yaml\0[]\0")
    captured, playbooks = {}, {}
    assert rt.compute_project_gates_hash(tmp_path, contents=captured, playbook_contents=playbooks) == expected.hexdigest()[:16]
    assert captured == {"g.json": b"{}\r\n"}
    assert playbooks == {"z.yaml": b"[]", "b.yml": b"---\n{}", "a.json": b"\xef\xbb\xbf{}"}


def test_playbook_only_trust_and_compile_uses_captured_bytes(tmp_path, monkeypatch):
    state, repo = tmp_path / "state", tmp_path / "repo"
    dsl.save_gate(state / "gates", GATE)
    recovery.save_playbook(state / "playbooks", PB)
    path = recovery.save_playbook(repo / ".scargate/playbooks", dict(PB, title="Local"))
    assert not dsl.is_project_trusted(state, repo)
    assert dsl.compile_gates(state, project_dir=repo)[2]
    digest = dsl.trust_project(state, repo)
    assert digest == hashlib.sha256(b"\x01playbooks\0safe-env.json\0" + path.read_bytes() + b"\0").hexdigest()[:16]

    def change_after_read(*args, **kwargs):
        result = rt.compute_project_gates_hash(*args, **kwargs)
        path.write_text(json.dumps(dict(PB, title="Changed after trust")))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(dsl, "compute_project_gates_hash", change_after_read)
        compiled, _, issues = dsl.compile_gates(state, project_dir=repo, mode="enforce")
    assert not issues and compiled.parent == state / "compiled"
    merged = json.loads(compiled.read_text())["playbooks"]
    assert [(p["id"], p["title"]) for p in merged] == [("safe-env", PB["title"]), ("project:safe-env", "Local")]
    assert not dsl.is_project_trusted(state, repo)
    gates, books, mode, passive = rt._load_compiled_bundle(state, repo)
    assert len(books) == 1 and books[0]["scope"] == "global"
    assert not passive and rt._load_compiled_gates(state, repo) == (gates, mode)
    assert dsl.compile_gates(state, project_dir=repo)[2] and not compiled.exists()


def test_team_pack_defaults_and_review_preserve_yaml_siblings(tmp_path):
    pytest.importorskip("yaml")
    path = tmp_path / "team.yml"
    doc = [dict(PB, id="first"), {k: v for k, v in PB.items() if k != "state"}]
    dsl._dump_structured_file(path, doc)
    _, pb = recovery.load_playbooks_dir(tmp_path, "project")
    assert pb["state"] == "candidate" and pb["scope"] == "project"
    assert recovery.save_playbook(tmp_path, dict(pb, state="approved")) == path
    saved = dsl._parse_structured_file(path, path.read_text())
    assert saved[0] == doc[0] and saved[1]["state"] == "approved"


def test_rank_specificity_before_wilson_then_ascending_id(tmp_path):
    event = {"kind": "pre_tool", "cwd": str(tmp_path)}
    (tmp_path / "RUNBOOK.md").touch()
    scoped = dict(PB, id="runbook", applies_when={"workspace_markers_any": ["RUNBOOK.md"]})
    project = dict(PB, id="local", scope="project")
    good = dict(PB, id="zz", stats={"verified_recoveries": 9, "failed_recoveries": 1})
    best = dict(good, id="aa")
    lucky = dict(PB, id="01", stats={"verified_recoveries": 1, "failed_recoveries": 0})
    choices = [lucky, good, best, dict(project, state="shadow"), dict(project, state="candidate")]
    select = rt.select_recovery_playbook
    assert select("protect-env", "ask", event, [], choices) == best
    assert select("protect-env", "deny", event, [], choices + [scoped]) == scoped
    assert select("protect-env", "deny", event, [], choices + [scoped, project]) == project
    assert select("project:protect-env", "deny", event, [], [PB]) is None
    assert select("project:protect-env", "deny", event, [], [project]) == project
    assert select("protect-env", "deny", {}, [], [scoped]) is None
    assert select("protect-env", "ask", {"kind": "stop"}, [], [PB]) is None
    assert select("protect-env", "deny", {"kind": "stop"}, [], [PB]) == PB
    for decision in ("hint", "allow"):
        assert select("protect-env", decision, event, [], [PB]) is None
        assert not rt.format_recovery_suffix(PB, decision)
    assert rt.format_recovery_suffix(PB, "deny").endswith("1. Edit .env.example. 2. Run the check. Verify: Wait for success.")
    assert rt.format_recovery_suffix(PB, "ask") == "[recovery:safe-env] Try the template."
    long = dict(PB, ask_tip="", steps=["核" * 600])
    assert len(rt.format_recovery_suffix(long, "ask")) == 140
    assert len(rt.format_recovery_suffix(long, "deny")) == 400


def test_p2_10_and_p2_12_reject_oversized_step_and_non_json_yaml(tmp_path):
    assert recovery.validate_playbook({**PB, "steps": ["x" * 141]})
    import datetime
    assert recovery.validate_playbook({**PB, "provenance": {
        "source": "team_pack", "evidence_tier": "L3_verified", "reviewed": datetime.date(2026, 12, 30),
    }})
    assert dsl.validate_gate({**GATE, "provenance": {"reviewed": datetime.date(2026, 12, 30)}})


@pytest.mark.parametrize("client", ["qoder", "claude", "codex", "antigravity", "cursor", "dsh"])
@pytest.mark.parametrize("action", ["deny", "ask"])
def test_guidance_survives_each_wire_protocol_and_passive_never_evaluates(tmp_path, monkeypatch, client, action):
    dsl.save_gate(tmp_path / "gates", dict(GATE, action=action))
    recovery.save_playbook(tmp_path / "playbooks", PB)
    path, _, _ = dsl.compile_gates(tmp_path, mode="enforce")
    payload = json.dumps({
        "session_id": "trial", "tool_name": "Edit", "tool_input": {"file_path": ".env"},
        "toolCall": {"name": "edit_file", "args": {"Path": ".env"}},
    })
    code, out, err = rt.handle_hook_invocation(client, "PreToolUse", payload, state_dir=tmp_path)
    if client == "antigravity":
        assert code == 0 and json.loads(out)["decision"] == action
    elif client == "cursor":
        assert code == 0 and json.loads(out)["permission"] == action
    elif action == "deny":
        assert code == 2 and not out
    else:
        assert code == 0 and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert rt.format_recovery_suffix(PB, action) in (out + err)
    ledger = tmp_path / "ledger.jsonl"
    row, = lifecycle._read_jsonl(ledger)
    event, = lifecycle.load_session_events(tmp_path, "trial", client)
    for key in ("playbook_id", "playbook_snapshot", "playbook_sha256", "recovery_source"):
        assert row[key] == event[key]
    assert row["playbook_id"] == "safe-env" and row["recovery_source"] == "playbook_guided"
    assert "title" not in row["playbook_snapshot"] and "stats" not in row["playbook_snapshot"]
    assert row["playbook_sha256"] == rt.playbook_snapshot_sha256(dict(PB, scope="global", title="Other"))
    path.write_text(json.dumps(dict(json.loads(path.read_text()), observe_only=True)))
    evaluate = Mock(side_effect=AssertionError("passive hook evaluated"))
    monkeypatch.setattr(rt, "evaluate_event", evaluate)
    expected = "{}\n" if client in ("antigravity", "cursor") else ""
    assert rt.handle_hook_invocation(client, "PreToolUse", payload, state_dir=tmp_path) == (0, expected, "")
    evaluate.assert_not_called()
    assert lifecycle._read_jsonl(ledger) == [row]
    observed = lifecycle.load_session_events(tmp_path, "trial", client)
    assert len(observed) == 2 and observed[-1]["kind"] == "pre_tool" and observed[-1]["path"] == ".env"


def test_faulty_guidance_never_weakens_decision(tmp_path, monkeypatch):
    dsl.save_gate(tmp_path / "gates", GATE)
    recovery.save_playbook(tmp_path / "playbooks", PB)
    dsl.compile_gates(tmp_path, mode="enforce")
    monkeypatch.setattr(rt, "format_recovery_suffix", Mock(side_effect=ValueError("damaged")))
    payload = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": ".env"}})
    code, _, err = rt.handle_hook_invocation("claude", "PreToolUse", payload, state_dir=tmp_path)
    assert code == 2 and "Protected file" in err and "[recovery:" not in err
    row, = lifecycle._read_jsonl(tmp_path / "ledger.jsonl")
    assert row["recovery_source"] == "organic" and not row["playbook_id"]


def test_stop_guidance_only_attaches_to_the_actual_denial(tmp_path):
    gate = dict(GATE, condition={"type": "match", "match": {"kind": "stop"}})
    dsl.save_gate(tmp_path / "gates", gate)
    recovery.save_playbook(tmp_path / "playbooks", PB)
    dsl.compile_gates(tmp_path, mode="enforce")
    payload = {"session_id": "stopping"}
    code, _, err = rt.handle_hook_invocation("claude", "Stop", json.dumps(payload), state_dir=tmp_path)
    assert code == 2 and "[recovery:safe-env]" in err
    payload["stop_hook_active"] = True
    assert rt.handle_hook_invocation("claude", "Stop", json.dumps(payload), state_dir=tmp_path) == (0, "", "")
    blocked, allowed = lifecycle._read_jsonl(tmp_path / "ledger.jsonl")
    assert blocked["playbook_id"] == "safe-env"
    assert allowed["outcome"] == "unresolved_stop" and not allowed["playbook_id"]


def test_agy_preinvocation_nonzero_still_short_circuits_in_observe_only(tmp_path):
    (tmp_path / "compiled_gates.json").write_text(json.dumps({"observe_only": True, "gates": [], "playbooks": []}))
    payload = json.dumps({"hookEventName": "PreInvocation", "conversationId": "c1", "invocationNum": 2, "lastUserInput": "hi"})
    assert rt.handle_hook_invocation("antigravity", "PreInvocation", payload, state_dir=tmp_path) == (0, "{}\n", "")
    assert not (tmp_path / "sessions").exists()


def test_p1_1_and_p1_2_and_p1_6_reconcile_preserves_trust_budget_and_nested_isolation(tmp_path):
    state = tmp_path / "state"
    parent = tmp_path / "parent"
    child = parent / "child"
    parent.mkdir()
    child.mkdir()
    # Two global gates compiled with custom budget=1: reconcile must preserve budget=1 (not reset to 15!)
    dsl.save_gate(state / "gates", dict(GATE, id="g1"))
    dsl.save_gate(state / "gates", dict(GATE, id="g2"))
    dsl.compile_gates(state, mode="enforce", max_enforce_budget=1)
    assert sum(1 for g in json.loads((state / "compiled_gates.json").read_text())["gates"] if g["state"] == "enforce") == 1
    lifecycle.apply_lifecycle_transitions(state)
    after = json.loads((state / "compiled_gates.json").read_text())
    assert after["max_enforce_budget"] == 1
    assert sum(1 for g in after["gates"] if g["state"] == "enforce") == 1

    # Restore full budget so both g1/g2 and project gates enforce for the nested-project test
    dsl.compile_gates(state, mode="enforce", max_enforce_budget=15)

    # Trusted parent & child projects with same-ID project playbooks + unrelated trusted project gate
    other_gate = dict(GATE, id="protect-secret", scope="project",
                      condition={"type": "match", "match": {"tool": "edit", "path_globs": ["secrets.yaml"]}})
    dsl.save_gate(parent / ".scargate/gates", other_gate)
    recovery.save_playbook(parent / ".scargate/playbooks", dict(PB, id="shared-pb", gate_ids=["g2"], scope="project"))
    recovery.save_playbook(child / ".scargate/playbooks", dict(PB, id="shared-pb", gate_ids=["g2"], title="Child", scope="project"))
    dsl.trust_project(state, parent)
    dsl.trust_project(state, child)
    dsl.compile_gates(state, project_dir=parent, mode="enforce")
    dsl.compile_gates(state, project_dir=child, mode="enforce")

    # Record 3 failed guided recoveries strictly inside child
    for i in range(3):
        p = json.dumps({"session_id": f"c{i}", "cwd": str(child), "tool_name": "Edit", "tool_input": {"file_path": ".env"}})
        assert rt.handle_hook_invocation("claude", "PreToolUse", p, state_dir=state)[0] == 2
        rt.handle_hook_invocation("claude", "Stop", json.dumps({"session_id": f"c{i}", "cwd": str(child)}), state_dir=state)

    # Reconciling parent must NOT attribute child failures to parent OR break parent project trust
    res_parent = lifecycle.apply_lifecycle_transitions(state, project_dir=parent)
    parent_pb = next(x for x in res_parent["playbook_accounting"]["playbooks"] if x["playbook_id"] == "shared-pb")
    assert parent_pb["shown_count"] == 0 and parent_pb["recommended_state"] == "approved"
    assert dsl.is_project_trusted(state, parent)
    # Reconciling child warns rather than auto-mutating project playbook and invalidating trust
    res_child = lifecycle.apply_lifecycle_transitions(state, project_dir=child)
    child_pb = next(x for x in res_child["playbook_accounting"]["playbooks"] if x["playbook_id"] == "shared-pb")
    assert child_pb["shown_count"] == 3 and child_pb["recommended_state"] == "shadow"
    assert any("Project playbook" in w for w in res_child["warnings"])
    assert dsl.is_project_trusted(state, child)
    # Unrelated trusted project gate in parent still enforces!
    p_sec = json.dumps({"session_id": "psec", "cwd": str(parent), "tool_name": "Edit", "tool_input": {"file_path": "secrets.yaml"}})
    assert rt.handle_hook_invocation("claude", "PreToolUse", p_sec, state_dir=state)[0] == 2


def test_ui_state_exposes_only_trusted_linked_playbooks(tmp_path, monkeypatch):
    state, repo = tmp_path / "state", tmp_path / "workspace"
    monkeypatch.setattr("scargate.ui_server.detect_clients", lambda: [])
    ctx = UIContext(state_dir=state, project_dir=repo, sessions=[])
    dsl.save_gate(state / "gates", GATE)
    recovery.save_playbook(state / "playbooks", PB)
    path = recovery.save_playbook(repo / ".scargate/playbooks", dict(PB, title="<team>"))
    assert len(ctx.build_state()["playbooks"]) == 1
    dsl.trust_project(state, repo)
    dsl.compile_gates(state, project_dir=repo, mode="enforce")
    payload = {"tool_name": "Edit", "tool_input": {"file_path": ".env"}, "cwd": str(repo)}
    rt.handle_hook_invocation("claude", "PreToolUse", json.dumps(payload), state_dir=state)
    global_pb, local = ctx.build_state()["playbooks"]
    assert global_pb["accounting"]["shown_count"] == 0
    assert local["id"] == "project:safe-env" and local["accounting"]["shown_count"] == 1
    path.write_text("{}")
    assert ctx.build_state()["playbooks"] == [global_pb]
