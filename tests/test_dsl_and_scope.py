from pathlib import Path

from scargate.dsl import (
    compile_gates,
    is_project_trusted,
    merge_and_budget_gates,
    save_gate,
    trust_project,
    validate_gate,
)


def _sample_gate(gid: str, *, action: str = "deny", state: str = "enforce") -> dict:
    return {
        "id": gid,
        "action": action,
        "state": state,
        "track": "objective",
        "scope": "global",
        "reason": f"Reason for {gid}",
        "condition": {"type": "match", "match": {"tool": "shell", "program": "rm"}},
    }


def test_validate_gate_catches_invalid_schema_regex_and_event_protocols():
    assert validate_gate(_sample_gate("valid-gate-1")) == []
    bad = _sample_gate("Bad ID!")
    bad["condition"]["match"]["command_regex"] = "[unclosed"
    assert len(validate_gate(bad)) >= 2

    # P0-5: forbid_until MUST have release_event
    sticky = {
        "id": "sticky-hold",
        "action": "deny",
        "state": "candidate",
        "reason": "hold",
        "condition": {"type": "sequence", "mode": "forbid_until", "trigger": {"tool": "edit"}, "arm_event": {"kind": "user_msg", "text_regex": "wait"}},
    }
    assert any("release_event" in e for e in validate_gate(sticky))

    # P0-7: ask only on pre_tool; deny not on user_msg
    bad_ask = {
        "id": "ask-on-stop",
        "action": "ask",
        "state": "candidate",
        "reason": "bad",
        "condition": {"type": "match", "match": {"kind": "stop"}},
    }
    assert any("ask" in e for e in validate_gate(bad_ask))


def test_project_cannot_shadow_or_weaken_global_gate():
    global_gates = [_sample_gate("no-force-push", action="deny", state="enforce")]
    project_same_id = [_sample_gate("no-force-push", action="hint", state="shadow")]
    merged, warns = merge_and_budget_gates(global_gates, project_same_id)
    assert len(warns) == 1
    by_id = {g["id"]: g for g in merged}
    # Global gate remains untouched; project gate coexists under project: prefix
    assert "no-force-push" in by_id and by_id["no-force-push"]["action"] == "deny" and by_id["no-force-push"]["scope"] == "global"
    assert "project:no-force-push" in by_id and by_id["project:no-force-push"]["scope"] == "project"


def test_enforce_budget_cap_protects_global_deny_from_project_hints():
    global_denies = [_sample_gate(f"g-{i:02d}", action="deny") for i in range(5)]
    project_hints = [_sample_gate(f"p-{i:02d}", action="hint") for i in range(15)]
    merged, warns = merge_and_budget_gates(global_denies, project_hints, max_enforce_budget=15)
    enforced = [g for g in merged if g["state"] == "enforce"]
    assert len(enforced) == 15
    enforced_ids = {g["id"] for g in enforced}
    # ALL 5 global deny gates MUST survive ahead of project hints!
    for i in range(5):
        assert f"g-{i:02d}" in enforced_ids
    assert len(warns) == 5


def test_project_trust_hash_and_compiled_path_lives_only_in_state_dir(tmp_path: Path):
    state_dir = tmp_path / "global_scargate"
    proj_dir = tmp_path / "repo"
    save_gate(proj_dir / ".scargate" / "gates", _sample_gate("proj-only"))

    assert is_project_trusted(state_dir, proj_dir) is False
    out_before, merged_before, warns = compile_gates(state_dir, project_dir=proj_dir, mode="enforce")
    assert str(state_dir) in str(out_before)  # P0-1: compiled artifact NEVER lives in repo cwd!
    assert merged_before == []
    assert any("Untrusted" in w for w in warns)

    trust_project(state_dir, proj_dir)
    assert is_project_trusted(state_dir, proj_dir) is True
    out_after, merged_after, warns2 = compile_gates(state_dir, project_dir=proj_dir, mode="enforce")
    assert str(state_dir) in str(out_after)
    assert [g["id"] for g in merged_after] == ["proj-only"]
    assert warns2 == []

    # Tampering invalidates trust hash automatically
    save_gate(proj_dir / ".scargate" / "gates", _sample_gate("proj-only", action="hint"))
    assert is_project_trusted(state_dir, proj_dir) is False
