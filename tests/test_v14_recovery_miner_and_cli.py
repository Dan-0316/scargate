"""Offline discovery, human approval and guided effectiveness use the same live event format."""

import json
from unittest.mock import Mock

import pytest

from eval.tasks import get_v14_eval_gates
from scargate import cli, dsl, hook_runtime as rt, lifecycle, recovery


GATE = {
    "id": "protect-env", "state": "enforce", "action": "deny", "reason": "Leave .env unchanged.",
    "condition": {"type": "match", "match": {"tool": "edit", "path_globs": [".env"]}},
    "resolved_by": {"kind": "post_tool", "tool": "edit", "path_globs": [".env.example"]},
}


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.delenv("SCARGATE_DISABLE", raising=False)
    monkeypatch.setenv("SCARGATE_HOME", str(tmp_path))
    dsl.save_gate(tmp_path / "gates", GATE)
    dsl.compile_gates(tmp_path, mode="enforce")
    return tmp_path


def _invoke(state, sid, phase, *, command="", path="", code=0):
    payload = {"session_id": sid, "cwd": str(state), "hook_event_name": phase}
    if command or path:
        payload.update(tool_name="Bash" if command else "Edit",
                       tool_input={"command": command} if command else {"file_path": path},
                       tool_response={"exitCode": code, "stdout": "password=never_export_this"})
    return rt.handle_hook_invocation("claude", phase, json.dumps(payload), state_dir=state)


def _env_turn(state, sid, *, complete=True):
    assert _invoke(state, sid, "PreToolUse", path=".env")[0] == 2
    if complete:
        _invoke(state, sid, "PostToolUse", path=str(state / ".env.example"))
    _invoke(state, sid, "Stop")
    return lifecycle._read_jsonl(state / "ledger.jsonl")[-2]


def test_mine_review_guide_explain_and_no_self_reinforcement(state, capsys, monkeypatch):
    first = _env_turn(state, "organic")
    assert first["recovery_source"] == "organic"
    assert cli.main(["recovery", "mine", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    pb, = result["candidates"]
    assert result["saved"] == [] and not (state / "playbooks").exists()
    assert pb["state"] == "candidate" and ".env.example" in pb["steps"][0]
    assert pb["provenance"]["source"] == "verified_trajectory"
    assert pb["provenance"]["evidence_tier"] == "L1_local_recovery"
    assert cli.main(["recovery", "mine", "--save", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["saved"] == [pb["id"]]
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert cli.main(["review", "--no-backtest"]) == 0
    assert pb["id"] in capsys.readouterr().out

    guided = _env_turn(state, "guided")
    assert guided["playbook_id"] == pb["id"]
    assert cli.main(["recovery", "mine", "--save", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["skipped_guided"] == 1 and result["verified_saves"] == 1
    assert result["candidates"] == [pb] and not result["saved"]
    assert cli.main(["reconcile"]) == 0
    compiled, = rt._load_compiled_bundle(state, "")[1]
    assert compiled["state"] == "approved" and compiled["stats"] == {"verified_recoveries": 1, "failed_recoveries": 0}

    (state / "playbooks" / f"{pb['id']}.json").unlink()
    (state / "gates/protect-env.json").unlink()
    result = lifecycle.explain_event(state, guided["event_id"])
    record = result["record"]
    assert record["verdict"] == "verified_save" and record["recovery_source"] == "playbook_guided"
    assert record["playbook_source"] == "snapshot" and record["playbook_sha256"] == guided["playbook_sha256"]
    assert pb["id"] in lifecycle.render_explain_terminal(result)
    ledger = lifecycle._read_jsonl(state / "ledger.jsonl")
    gate_stats = lifecycle.compute_gate_accounting([], ledger, state_dir=state)
    assert gate_stats["totals"]["verified_saves"] == 0 and not gate_stats["evidence_records"]
    stats = lifecycle.compute_playbook_accounting([compiled], ledger, gate_stats)["playbooks"][0]
    assert stats["guided_verified_saves"] == stats["shown_count"] == 1
    ledger[-2]["playbook_snapshot"]["steps"] = ["Changed after delivery."]
    damaged = lifecycle.compute_gate_accounting([GATE], ledger, state_dir=state)["evidence_records"][-1]
    assert damaged["playbook_source"] == "none" and damaged["playbook_sha256"] is None
    assert damaged["recovery_source"] == "playbook_guided"


def test_mine_sequence_uses_passing_check_and_redacts_before_optional_polish(state):
    gate = next(g for g in get_v14_eval_gates() if g["id"] == "eval-py-test-before-release")
    (state / "scripts").mkdir()
    (state / "scripts/release_check.py").touch()
    dsl.save_gate(state / "gates", gate)
    dsl.compile_gates(state)
    sid = "sequence"
    _invoke(state, sid, "PostToolUse", path="payment.py")
    assert _invoke(state, sid, "PreToolUse", command="python scripts/release_check.py")[0] == 2
    _invoke(state, sid, "PostToolUse", command="python -m pytest /private/alice/tests/test_payment.py --token sk-1234567890abcdef")
    _invoke(state, sid, "PostToolUse", command="python scripts/release_check.py")
    _invoke(state, sid, "Stop")

    provider = Mock()
    provider.complete.return_value = '{"state": "approved", "steps": ["bad"]}'
    result = recovery.mine_recovery_playbooks(state, [gate], provider=provider)
    pb, = result["candidates"]
    assert pb["state"] == "candidate" and "pytest" in pb["steps"][0] and result["warnings"]
    assert pb["provenance"]["evidence_tier"] == "L2_workspace_pass"
    prompt = provider.complete.call_args.args[0]
    for private in ("sk-1234567890abcdef", "never_export_this", "/private", "alice", str(state)):
        assert private not in prompt and private not in str(result)
    assert len(json.loads(prompt)["trace"]) == 4
    for invalid in (
        "not-json", '{"steps":["line\\nbreak"]}', '{"steps":["Run /private/leak.py"]}',
        '{"steps":["Run python unrelated.py."]}',
    ):
        provider.complete.return_value = invalid
        assert recovery.mine_recovery_playbooks(state, [gate], provider=provider)["candidates"] == [pb]
    provider.complete.return_value = '{"steps":["Run pytest again.", "Ship after a pass."]}'
    polished, = recovery.mine_recovery_playbooks(state, [gate], provider=provider)["candidates"]
    assert polished == dict(pb, steps=["Run pytest again.", "Ship after a pass."])


def test_count_recovery_retains_corrected_argument(state):
    gate = next(g for g in get_v14_eval_gates() if g["id"] == "eval-ml-break-3x-env-loop")
    (state / "scripts").mkdir()
    (state / "scripts/prepare_env.py").touch()
    dsl.save_gate(state / "gates", gate)
    dsl.compile_gates(state)
    command = "python scripts/prepare_env.py"
    for _ in range(3):
        _invoke(state, "train", "PostToolUse", command=command, code=1)
    assert _invoke(state, "train", "PreToolUse", command=command)[0] == 2
    _invoke(state, "train", "PostToolUse", command=command + " --source offline")
    _invoke(state, "train", "Stop")
    events = lifecycle.load_session_events(state, "train", "claude")
    pb, = recovery.mine_recovery_playbooks(state, [gate], sessions=[{"session_id": "train", "events": events}])["candidates"]
    assert "--source" in " ".join(pb["steps"])
    assert "--use-local-cache" in recovery._describe_action({"tool": "shell", "command": command + " --use-local-cache"})[0]
    assert pb["provenance"]["evidence_tier"] == "L1_local_recovery"

    # General safe flags work without hardcoding eval names, while sensitive/unknown =value flags are dropped.
    safe_desc, is_chk = recovery._describe_action({"tool": "shell", "command": "uv run pytest --strict -x"})
    assert safe_desc == "Run uv run pytest --strict -x." and is_chk
    redacted_desc, _ = recovery._describe_action({"tool": "shell", "command": "python check_config.py --pwd=DemoValue --otp=123456"})
    assert redacted_desc == "Run python check_config.py." and "DemoValue" not in redacted_desc and "123456" not in redacted_desc
    co_desc, co_chk = recovery._describe_action({"tool": "shell", "command": "python -m pytest --co"})
    assert co_desc == "" and not co_chk


def test_bounded_slice_and_false_positive_do_not_inflate_evidence(state):
    _invoke(state, "s", "PreToolUse", path=".env")
    _invoke(state, "s", "PostToolUse", command="pytest")
    for cmd in ("echo pytest", "pytest --help", "python app.py", "pwd", "ls"):
        _invoke(state, "s", "PostToolUse", command=cmd)
    _invoke(state, "s", "PostToolUse", command="pytest", code=1)
    _invoke(state, "s", "PostToolUse", path=".env.example")
    _invoke(state, "s", "Stop")
    provider = Mock()
    provider.complete.return_value = "{}"
    pb, = recovery.mine_recovery_playbooks(state, [GATE], provider=provider)["candidates"]
    trace = json.loads(provider.complete.call_args.args[0])["trace"]
    assert len(trace) == 9 and trace[0]["outcome"] == "blocked" and trace[-1]["kind"] == "stop"
    assert pb["provenance"]["evidence_tier"] == "L1_local_recovery"
    row = lifecycle._read_jsonl(state / "ledger.jsonl")[0]
    lifecycle.record_feedback(state, row["event_id"], GATE["id"], "false_positive")
    assert not recovery.mine_recovery_playbooks(state, [GATE])["candidates"]


def test_cli_manual_lifecycle_and_explicit_project_trust(state, capsys):
    repo = state / "project"
    opts = ["--project", str(repo)]
    add = ["recovery", "add", "--gate", GATE["id"], "--id", "use-template", "--title", "Use sample",
           "--step", "Edit example", "--step", "Run tests", "--ask-tip", "Try example", "--verify-hint", "Green"]
    assert cli.main(add + opts) == 0
    assert "scar trust" in capsys.readouterr().err
    assert cli.main(["recovery", "list", "--json", *opts]) == 0
    pb, = json.loads(capsys.readouterr().out)["playbooks"]
    assert pb["state"] == "candidate" and pb["scope"] == "project" and len(pb["steps"]) == 2
    assert pb["provenance"]["source"] == "user_explicit"
    assert cli.main(["recovery", "approve", pb["id"], *opts]) == 0
    assert not rt._load_compiled_bundle(state, repo)[1]
    assert cli.main(["trust", str(repo)]) == 0
    assert rt._load_compiled_bundle(state, repo)[1][0]["state"] == "approved"
    assert cli.main(["recovery", "retire", pb["id"], *opts]) == 0
    assert not dsl.is_project_trusted(state, repo)
    assert not rt._load_compiled_bundle(state, repo)[1]
    assert cli.main(add + ["--approve"]) == 0
    assert cli.main(add) != 0
    assert rt._load_compiled_bundle(state, "")[1][0]["state"] == "approved"


def test_feedback_exact_threshold_demotion_and_no_automatic_promotion(state):
    pb = recovery.build_manual_playbook(GATE["id"], "template", "Edit template", ["Use .env.example."], approve=True)
    path = recovery.save_playbook(state / "playbooks", pb)
    dsl.compile_gates(state)
    rows = [_env_turn(state, str(i), complete=i < 3) for i in range(5)]
    assert not lifecycle.apply_lifecycle_transitions(state)["transitions"]
    assert cli.main(["feedback", GATE["id"], rows[0]["event_id"], "unhelpful"]) == 0
    assert cli.main(["feedback", GATE["id"], rows[4]["event_id"], "unhelpful"]) == 0
    result = lifecycle.apply_lifecycle_transitions(state)
    stats, = result["playbook_accounting"]["playbooks"]
    assert stats["shown_count"] == 5 and stats["guided_verified_saves"] == 3
    assert stats["guided_pending_or_incomplete"] == stats["unhelpful_count"] == 2
    assert stats["failed_recoveries"] == 3 and stats["wilson_ci95"] == rt.wilson_ci(2, 5)
    assert stats["recommended_state"] == "shadow" and stats["demotion_reason"]
    assert json.loads(path.read_text())["state"] == "shadow"
    assert result["transitions"][0]["playbook_id"] == pb["id"]
    assert rt._load_compiled_bundle(state, "")[1][0]["state"] == "shadow"
    assert result["accounting"]["totals"]["false_positives"] == 0
    assert not lifecycle.apply_lifecycle_transitions(state)["transitions"]


def test_window_excludes_old_failures_approvals_and_organic_interventions():
    pb = {"id": "retry", "state": "approved"}
    verdicts = ["bypass", "pending", "bypass", "verified_save", "verified_save", "ask_approved"]
    rows = [{"event_id": i, "winning_gate": "check", "decision": "ask", "playbook_id": "retry",
             "recovery_source": "playbook_guided"} for i in range(len(verdicts))]
    rows.append(dict(rows[0], recovery_source="organic"))
    accounting = {"evidence_records": [{"gate_id": "check", "event_id": i, "verdict": verdict}
                                       for i, verdict in enumerate(verdicts)]}
    for window, expected in [(2, "approved"), (3, "approved"), (5, "shadow")]:
        stats, = lifecycle.compute_playbook_accounting([pb], rows, accounting, window_size=window)["playbooks"]
        assert stats["recommended_state"] == expected
        assert stats["shown_count"] == 6 and stats["guided_bypasses"] == 2
    for state in ("candidate", "shadow", "retired"):
        stats, = lifecycle.compute_playbook_accounting([dict(pb, state=state)], rows, accounting)["playbooks"]
        assert stats["recommended_state"] == state
    feedback = {("check", i): "unhelpful" for i in range(3)}
    for count, expected in [(2, "approved"), (3, "retired")]:
        stats, = lifecycle.compute_playbook_accounting(
            [pb], rows[:count], accounting, feedback_map=feedback,
        )["playbooks"]
        assert stats["recommended_state"] == expected


def test_p1_3_mixed_turn_and_p1_5_independent_feedback_and_p2_9_damaged_snapshot(state):
    # P1-5: unhelpful playbook feedback must NOT overwrite gate false_positive (and vice versa)
    pb = recovery.build_manual_playbook(GATE["id"], "pb-iso", "Use example", ["Edit .env.example."], approve=True)
    recovery.save_playbook(state / "playbooks", pb)
    dsl.compile_gates(state, mode="enforce")
    row = _env_turn(state, "fb-iso")
    lifecycle.record_feedback(state, row["event_id"], GATE["id"], "false_positive")
    lifecycle.record_feedback(state, row["event_id"], GATE["id"], "unhelpful")
    fb = lifecycle.load_feedback_map(state)
    pb_fb = lifecycle.load_playbook_feedback_map(state)
    assert fb[(GATE["id"], row["event_id"])] == "false_positive"
    assert pb_fb[(GATE["id"], row["event_id"])] == "unhelpful"
    acc = lifecycle.compute_gate_accounting([GATE], lifecycle._read_jsonl(state / "ledger.jsonl"), state_dir=state, feedback_map=fb)
    assert acc["totals"]["false_positives"] == 1 and acc["totals"]["verified_saves"] == 0
    # Reversing with true_save must NOT erase unhelpful
    lifecycle.record_feedback(state, row["event_id"], GATE["id"], "true_save")
    assert lifecycle.load_playbook_feedback_map(state)[(GATE["id"], row["event_id"])] == "unhelpful"

    # P2-9: damaged playbook snapshot must NOT count toward playbook ranking/demotion
    ledger = lifecycle._read_jsonl(state / "ledger.jsonl")
    tampered = dict(ledger[0], playbook_snapshot=dict(ledger[0]["playbook_snapshot"], steps=["Tampered"]))
    pb_acc = lifecycle.compute_playbook_accounting([pb], [tampered], acc, state_dir=state)["playbooks"][0]
    assert pb_acc["shown_count"] == 0

    # P1-3: mixed organic + guided denial in same turn before recovery must NOT mine as organic
    cond_pb = dict(pb, id="pb-second", applies_when={"session_signals_any": [{"kind": "pre_tool", "outcome": "blocked"}]})
    (state / "playbooks" / "pb-iso.json").unlink()
    recovery.save_playbook(state / "playbooks", cond_pb)
    dsl.compile_gates(state, mode="enforce")
    assert _invoke(state, "mixed", "PreToolUse", path=".env")[0] == 2  # organic
    assert _invoke(state, "mixed", "PreToolUse", path=".env")[0] == 2  # guided
    _invoke(state, "mixed", "PostToolUse", path=str(state / ".env.example"))
    _invoke(state, "mixed", "Stop")
    mined = recovery.mine_recovery_playbooks(state, [GATE])
    assert mined["verified_saves"] == 0 and mined["skipped_guided"] >= 1 and not mined["candidates"]
