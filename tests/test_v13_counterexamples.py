"""A repeat hit on the user's alternative is evidence *against* a rule."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from scargate import backtest, cli, dsl, miner, ui_server
from scargate.hook_runtime import make_event


def file_gate(glob=".env*"):
    return {
        "id": "protect-env", "action": "deny", "state": "candidate",
        "reason": "Use .env.example instead",
        "condition": {"type": "match", "match": {"tool": ["edit", "write"], "path_globs": [glob]}},
        "resolved_by": {"kind": "post_tool", "outcome": "ok", "tool": ["edit", "write"],
                        "path_globs": [".env.example"]},
    }


def session(i, path):
    sid = str(i)
    event = make_event(client="claude", session_id=sid, event_id="edit-" + sid, kind="pre_tool",
                       raw_tool="Edit", tool_input={"file_path": path})
    return {"client": "claude", "session_id": sid, "started_at": i, "events": [event]}


@pytest.mark.parametrize("pre_only", [False, True])
def test_mining_does_not_reward_blocking_the_recommended_alternative(pre_only):
    first, later = session(1, ".env"), session(2, ".env.example")
    first["events"].append(make_event(client="claude", session_id="1", kind="user_msg",
                                      text="不要再改 .env，去改 .env.example"))
    if pre_only:
        later["observed_capabilities"] = ["pre_tool"]
    window = miner.extract_stage1_signals([first])["correction_windows"][0]
    for glob, verdict in [(".env*", "reject_counterexample"), (".env", "one_off_shadow_only")]:
        provider = Mock()
        provider.complete.return_value = json.dumps({"gate": file_gate(glob), "cited_event_id": "edit-1"})
        candidate = miner.mine_candidate_from_window(window, provider, [first])["gate"]
        result = backtest.backtest_gates_temporal([candidate], [later, first])["gates"][0]
        assert result["verdict"] == verdict
        assert result["holdout_controls"] == 1
        assert result["holdout_conflicts"] == int(glob == ".env*")
        if glob == ".env*":
            assert result["counterexamples"][0]["event_id"] == "edit-2"


def test_missing_alternative_cannot_validate_a_mined_wildcard():
    gate = dict(file_gate(), provenance={"source": "mined"})
    del gate["resolved_by"]
    history = [session(1, ".env"), session(2, ".env.example")]
    result = backtest.backtest_gates_temporal([gate], history)["gates"][0]
    assert result["verdict"] == "insufficient_controls"
    gate["must_allow"] = [{"tool": "edit", "path_globs": [".env.example"]}]
    gate["condition"]["match"]["exclude_path_globs"] = [".env.example"]
    history[1]["events"].append(dict(session(2, ".env")["events"][0], event_id="second-edit"))
    result = backtest.backtest_gates_temporal([gate], history)["gates"][0]
    assert result["verdict"] == "admit"
    assert result["holdout_controls"] == 1 and result["holdout_conflicts"] == 0
    gate["applies_when"] = {"cwd_globs": ["*/backend"]}
    history[0]["events"][0]["cwd"] = history[1]["events"][1]["cwd"] = "/repo/backend"
    history[1]["events"][0]["cwd"] = "/repo/notes"
    result = backtest.backtest_gates_temporal([gate], history)["gates"][0]
    assert result["verdict"] == "insufficient_controls"


def test_shipped_file_example_catches_regression_without_runtime_whitelisting():
    gate = json.loads((Path(__file__).parents[1] / "examples" / "protect-env.json").read_text(encoding="utf-8"))
    assert dsl.validate_gate(gate) == []
    sessions = [session(1, ".env"), session(2, ".env.example")]
    before = backtest.backtest_gate_on_sessions(gate, sessions)
    assert (before["total_hits"], before["controls"], before["conflicts"]) == (1, 1, 0)
    gate["condition"]["match"]["path_globs"] = [".env*"]
    after = backtest.backtest_gate_on_sessions(gate, sessions)
    assert (after["total_hits"], after["controls"], after["conflicts"]) == (2, 1, 1)


def test_replay_controls_are_not_limited_to_sample_preview_or_waived_for_pinned_rules():
    gate = file_gate()
    gate["provenance"] = {"source": "pinned"}
    gate["must_allow"] = [{"tool": "edit", "path_globs": [".env.defaults"]}]
    del gate["resolved_by"]
    early = session(1, ".env")
    early["events"] *= 11
    early["events"].extend(session(2, ".env.defaults")["events"])
    result = backtest.backtest_gates_temporal([gate], [early, session(3, ".env")])["gates"][0]
    assert result["train_conflicts"] == 1
    assert result["verdict"] == "reject_counterexample"
    assert len(result["train_samples"]) == 10


def test_mixed_operations_and_output_dependent_recoveries_are_not_safe_controls():
    gate = file_gate()
    mixed = session(2, ".env.example")
    mixed["events"][0]["write_targets"] = [".env.example", ".env"]
    history = [session(1, ".env"), mixed]
    assert backtest.backtest_gates_temporal([gate], history)["gates"][0]["verdict"] == "admit"
    gate["resolved_by"]["text_regex"] = "success"
    result = backtest.backtest_gates_temporal([gate], [history[0], session(2, ".env.example")])
    assert result["gates"][0]["holdout_controls"] == 0


def test_conflicting_rule_requires_review_in_cli_and_console(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SCARGATE_HOME", str(tmp_path))
    sessions = [session(1, ".env"), session(2, ".env.example")]
    monkeypatch.setattr(cli, "load_sessions", lambda _: sessions)
    provider = Mock()
    provider.complete.return_value = json.dumps({"gate": file_gate()})
    monkeypatch.setattr(cli, "build_provider", lambda _: provider)
    assert cli.main(["pin", "protect", "--yes", "--enforce"]) != 0
    assert not (tmp_path / "gates").exists()
    ctx = ui_server.UIContext(state_dir=tmp_path, sessions=sessions, provider_override=provider)
    pid = ctx.run_action({"action": "pin_preview", "rule": "protect"})["preview_id"]
    with pytest.raises(ValueError, match="reject_counterexample"):
        ctx.run_action({"action": "pin_save", "state": "enforce", "preview_id": pid})
    dsl.save_gate(tmp_path / "gates", file_gate())
    with pytest.raises(ValueError, match="reject_counterexample"):
        ctx.run_action({"action": "set_mode", "gate_id": "protect-env", "new_mode": "enforce"})
    assert cli.main(["mode", "protect-env", "enforce"]) != 0
    monkeypatch.setattr("builtins.input", Mock(side_effect=["y", "no"]))
    assert cli.main(["review"]) == 0
    assert "reject_counterexample" in capsys.readouterr().err
    assert dsl.load_gates_dir(tmp_path / "gates", "global")[0]["state"] == "candidate"


@pytest.mark.parametrize("invalid", ["edit", [], [{}], [{"program": ""}], [{"kind": "stop"}],
                                     [{"outcome": "ok"}], [{"text_regex": "ok"}]])
def test_must_allow_uses_validated_pre_action_specs(invalid):
    assert dsl.validate_gate(dict(file_gate(), must_allow=invalid))
