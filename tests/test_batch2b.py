"""Regression traces for credit, evidence boundaries and chronological replay."""

import json
from unittest.mock import Mock

import pytest

from scargate import backtest, cli, dsl, hook_runtime as rt, lifecycle, miner, ui_server


def rule(kind="match"):
    target = {"kind": "pre_tool", "tool": "shell", "program": "deploy"}
    conditions = {
        "match": {"type": "match", "match": target},
        "sequence": {"type": "sequence", "trigger": dict(target, program=["deploy", "publish"]),
                     "require_event": {"kind": "post_tool", "program": "pytest", "outcome": "ok"}},
        "count": {"type": "count", "threshold": 1, "trigger": {"kind": "pre_tool", "tool": "shell"},
                  "count_event": {"kind": "post_tool", "outcome": "fail"}},
    }
    return {"id": "release", "reason": "Check first", "state": "enforce", "action": "deny",
            "condition": conditions[kind]}


def tool(eid, command="deploy", *, kind="post_tool", outcome="ok", uid="", **extra):
    event = rt.make_event(session_id="s", client="codex", kind=kind, raw_tool="Bash",
                          tool_input={"command": command}, outcome=outcome, tool_use_id=uid, event_id=eid)
    return dict(event, **extra)


def denied(eid="d", command="deploy"):
    return tool(eid, command, kind="pre_tool", outcome="blocked", decision="deny", winning_gate="release")


def stop(eid="stop", *, decision="allow", outcome="ok"):
    return {"session_id": "s", "client": "codex", "event_id": eid, "kind": "stop",
            "decision": decision, "outcome": outcome}


def account(gate, events, feedback=None):
    ledger = [ev for ev in events if "decision" in ev or ev["kind"] == "stop"]
    result = lifecycle.compute_gate_accounting([gate], ledger, session_events_by_id={"s": events}, feedback_map=feedback)
    return result["gates"][0]


def session(sid, started_at, *events, client="codex"):
    return {"session_id": sid, "client": client, "started_at": started_at, "events": list(events)}


RESOLUTION = {"kind": "post_tool", "tool": "shell", "program": "safe-release", "outcome": "ok"}


@pytest.mark.parametrize(("decision", "outcome"), [
    ("deny", "blocked"), ("deny", "ok"), ("allow", "fail"), ("allow", "unknown"), ("allow", "unresolved_stop"),
])
def test_only_clean_stop_can_finish_turn(decision, outcome):
    events = [denied(), tool("fixed", "safe-release"), stop(decision=decision, outcome=outcome)]
    assert account(dict(rule(), resolved_by=RESOLUTION), events)["verified_saves"] == 0


def test_same_turn_only_and_no_later_bypass_or_unresolved_contamination():
    gate = dict(rule(), resolved_by=RESOLUTION)
    recovery = tool("r", "safe-release")
    prompt = rt.make_event(session_id="s", client="codex", kind="user_msg", text="new task")
    assert account(gate, [denied(), stop(), recovery])["verified_saves"] == 0
    assert account(gate, [denied(), prompt, recovery, stop()])["verified_saves"] == 0
    assert account(gate, [denied(), stop(), prompt, recovery, stop("s2")])["verified_saves"] == 0
    unres = stop("s2", outcome="unresolved_stop")
    assert account(gate, [denied(), recovery, stop(), prompt, unres])["verified_saves"] == 1
    retry_stop = stop("first", decision="deny", outcome="blocked")
    assert account(gate, [denied(), retry_stop, recovery, stop()])["verified_saves"] == 1
    assert account(gate, [denied(), recovery, retry_stop, dict(unres, winning_gate="another")])["verified_saves"] == 0
    bypass = tool("b", kind="pre_tool", outcome="unknown")
    assert account(gate, [denied(), bypass, recovery, stop()])["bypasses"] == 1
    assert account(gate, [denied(), recovery, stop(), prompt, bypass])["verified_saves"] == 1
    assert account(gate, [denied(), recovery, stop()], {("release", "d"): "false_positive"})["verified_saves"] == 0


def test_ask_pairing_fallback_rejection_and_parallel_calls():
    gate = dict(rule(), action="ask")
    ask = dict(denied(), decision="ask", outcome="unknown", tool_use_id="pre:run:1")
    other = tool("other", uid="post:run:2")
    success = tool("success", uid="post:run:1")
    unrelated = tool("pre", kind="pre_tool", outcome="unknown", uid="pre:run:2")
    stats = account(gate, [ask, unrelated, other, success, stop()])
    assert stats["ask_approved"] == 1 and stats["blocked"] == 0
    for wrong in (other, dict(success, outcome="fail"), dict(success, exit_code=1),
                  dict(success, tool_use_id="fail:run:1"), dict(success, error_text="Rejected by user")):
        assert account(gate, [ask, wrong, stop()])["ask_approved"] == 0
    assert account(gate, [ask, stop(), success])["ask_approved"] == 0
    failed = dict(success, outcome="fail")
    assert account(gate, [ask, tool("unidentified"), failed, stop()])["ask_approved"] == 0
    assert account(gate, [ask, tool("unidentified"), success, stop()])["ask_approved"] == 1
    no_id = dict(ask, tool_use_id="")
    assert account(gate, [no_id, tool("a"), stop()])["ask_approved"] == 1
    assert account(gate, [no_id, unrelated, tool("a"), stop()])["ask_approved"] == 0
    assert account(gate, [no_id, tool("a", "publish"), stop()])["ask_approved"] == 0


@pytest.mark.parametrize("kind", ["match", "sequence", "count"])
def test_explicit_alternate_recovery_and_default_identity(kind):
    gate = rule(kind)
    command = "python build.py" if kind == "count" else "deploy"
    wrong = "python notes.py" if kind == "count" else "publish"
    blocked = denied(command=command)
    passed = tool("test", "pytest")
    assert account(gate, [blocked, passed, tool("w", wrong), stop()])["verified_saves"] == 0
    assert account(gate, [blocked, passed, tool("ok", command), stop()])["verified_saves"] == int(kind != "match")
    explicit = dict(gate, resolved_by=RESOLUTION)
    alternate = tool("alternate", "safe-release")
    assert account(explicit, [blocked, passed, alternate, stop()])["verified_saves"] == 1
    assert account(explicit, [blocked, dict(alternate, outcome="fail"), stop()])["verified_saves"] == 0


def test_recovery_is_consumed_once_per_gate():
    gate = dict(rule(), resolved_by=RESOLUTION)
    events = [denied("a"), denied("b"), tool("fixed", "safe-release"), stop()]
    stats = account(gate, events)
    assert (stats["blocked"], stats["verified_saves"], stats["pending"]) == (2, 1, 1)
    assert stats["timeline_examples"][0]["recovery_event_id"] == "fixed"
    assert stats["timeline_examples"][0]["stop_event_id"] == "stop"
    events.insert(-1, tool("fixed-again", "safe-release"))
    assert account(gate, events)["verified_saves"] == 2


def test_sliding_window_uses_ledger_order_and_shadow_feedback(tmp_path):
    gate = rule()
    ids = ["A"] + ["B"] * 10 + ["A"] * 5
    ledger = [dict(denied(str(i)), session_id=sid) for i, sid in enumerate(ids)]
    fp = {("release", str(i)): "false_positive" for i in range(11, 16)}
    stats = lifecycle.compute_gate_accounting([gate], ledger, feedback_map=fp)["gates"][0]
    assert stats["recent_outcomes"][-10:] == ["pending"] * 5 + ["fp"] * 5
    assert stats["recommended_state"] == "retired"
    dsl.save_gate(tmp_path / "gates", dict(gate, state="shadow"))
    for i in range(3):
        rt._append_jsonl(str(tmp_path / "ledger.jsonl"), {
            "session_id": "s", "event_id": str(i), "decision": "allow", "shadow_hits": ["release"],
        })
        lifecycle.record_feedback(tmp_path, str(i), "release", "false_positive")
    lifecycle.record_feedback(tmp_path, "1", "release", "true_save")
    first = lifecycle.apply_lifecycle_transitions(tmp_path)
    assert not first["transitions"] and first["accounting"]["totals"]["verified_saves"] == 0
    lifecycle.record_feedback(tmp_path, "1", "release", "false_positive")
    result = lifecycle.apply_lifecycle_transitions(tmp_path)
    assert result["transitions"][0]["to_state"] == "retired"
    assert result["accounting"]["totals"]["false_positives"] == 3
    assert result["accounting"]["totals"]["blocked"] == 0


def test_mine_never_exposes_holdout_to_generation_or_verification(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SCARGATE_HOME", str(tmp_path))
    train_event = tool("early", kind="pre_tool", outcome="unknown")
    correction = rt.make_event(session_id="s", client="codex", kind="user_msg", text="不要再发布")
    withheld = dict(correction, session_id="h", text="不要再发布 HOLDOUT_ONLY")
    train = session("s", "2026-01-01", train_event, correction)
    holdout = session("h", "2026-03-01", dict(train_event, session_id="h", event_id="late"), withheld)
    monkeypatch.setattr(cli, "load_sessions", lambda _: [holdout, train])
    provider = Mock()
    provider.complete.return_value = json.dumps({"enforceable": True, "gate": rule(), "cited_event_id": "early"})
    monkeypatch.setattr(cli, "build_provider", lambda _: provider)
    verify = Mock(wraps=cli.mine_candidate_from_window)
    monkeypatch.setattr(cli, "mine_candidate_from_window", verify)
    assert cli.main(["mine", "--split", "0.5"]) == 0
    assert provider.complete.call_count == verify.call_count == 1
    assert "HOLDOUT_ONLY" not in provider.complete.call_args.args[0]
    assert verify.call_args.args[2] == [train]
    assert "holdout=1(1s) => admit" in capsys.readouterr().out
    assert dsl.load_gates_dir(tmp_path / "gates", "global")[0]["state"] == "candidate"


def test_pin_temporal_and_zero_history_shadow(tmp_path, monkeypatch, capsys):
    provider = Mock()
    provider.complete.return_value = json.dumps({"enforceable": True, "gate": rule()})
    history = [session(sid, i, tool(sid, kind="pre_tool")) for i, sid in enumerate(("a", "b"))]
    result = miner.pin_rule("rule", provider, history)
    assert result["backtest"]["total_hits"] == 2
    assert result["backtest"] == backtest.backtest_gate_on_sessions(result["gate"], history, max_samples=10)
    split = result["temporal_backtest"]["gates"][0]
    assert split["train_hits"] == split["holdout_hits"] == 1
    monkeypatch.setenv("SCARGATE_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "load_sessions", lambda _: [])
    monkeypatch.setattr(cli, "build_provider", lambda _: provider)
    assert cli.main(["pin", "rule", "--yes"]) == 0
    assert "0 历史证据" in capsys.readouterr().err
    assert dsl.load_gates_dir(tmp_path / "gates", "global")[0]["state"] == "shadow"


@pytest.mark.parametrize("verdict", ["reject_noisy", "reject_zero_hit", "one_off_shadow_only", "insufficient_holdout"])
def test_review_requires_explicit_override(tmp_path, monkeypatch, capsys, verdict):
    monkeypatch.setenv("SCARGATE_HOME", str(tmp_path))
    path = dsl.save_gate(tmp_path / "gates", dict(rule(), state="candidate"))
    monkeypatch.setattr(cli, "load_sessions", lambda _: [{}])
    summary = {"gate_id": "release", "verdict": verdict, "train_hits": 0, "holdout_hits": 0,
               "train_sessions": 0, "holdout_sessions": 0}
    monkeypatch.setattr(cli, "backtest_gates_temporal", lambda *_: {"gates": [summary]})
    for confirm, expected in (("y", "candidate"), ("OVERRIDE", "enforce")):
        choices = iter(["y", confirm])
        monkeypatch.setattr("builtins.input", lambda _: next(choices))
        assert cli.main(["review"]) == 0
        assert verdict in capsys.readouterr().err
        assert json.loads(path.read_text(encoding="utf-8"))["state"] == expected


def test_replay_drops_only_paired_post_and_preserves_input():
    failed = tool("failed", outcome="fail", uid="fail:old")
    blocked = tool("p", kind="pre_tool", outcome="unknown", uid="pre:run:1")
    ghost = tool("ghost", outcome="fail", uid="fail:run:1")
    unrelated = tool("other", "notes", uid="post:run:2")
    retry = dict(blocked, event_id="again", tool_use_id="pre:new")
    history = session("s", 0, failed, blocked, unrelated, ghost, retry)
    result = backtest.backtest_gate_on_sessions(rule("count"), [history])
    assert (result["total_hits"], result["total_events"]) == (1, 4)
    assert blocked["outcome"] == "unknown" and "winning_gate" not in blocked
    ghost["tool_use_id"] = "post:other"
    result = backtest.backtest_gate_on_sessions(rule("count"), [history])
    assert result["total_hits"] == 2 and result["total_events"] == 5


def test_hint_budget_and_capabilities():
    repeated = [tool(str(i), kind="pre_tool") for i in range(3)]
    sessions = [session("s", 0, *repeated), session("t", 1, *repeated),
                session("x", 2, *repeated, client="antigravity")]
    result = backtest.backtest_gate_on_sessions(dict(rule(), action="hint"), sessions)
    assert result["total_hits"] == result["sessions_hit"] == 2
    assert result["unsupported_sessions"] == 1 and result["effective_sessions"] == 2
    assert backtest.backtest_gate_on_sessions(rule(), sessions)["total_hits"] == 9


def test_unavailable_probe_and_unrelated_events_keep_unknown():
    read = rt.make_event(session_id="s", client="codex", kind="pre_tool", raw_tool="Read")
    probe = dict(rule(), condition={"type": "match", "match": {"kind": "stop"}},
                 workspace_probe={"required_files": ["output.txt"]})
    assert rt.evaluate_gate_tri(probe, stop(), [], run_probe=False)[0] == rt.TRI_UNKNOWN
    result = backtest.backtest_gate_on_sessions(probe, [session("s", 0, read, stop(), read)])
    assert result["total_hits"] == result["effective_sessions"] == 0
    assert result["unknown_sessions"] == 1
    unknown = tool("bad", 'deploy "unclosed', kind="pre_tool")
    good = tool("ok", kind="pre_tool")
    sessions = [session("s", 0, read, unknown), session("t", 1, unknown, good), session("u", 2, read)]
    stats = backtest.backtest_gate_on_sessions(rule(), sessions)
    assert (stats["unknown_sessions"], stats["sessions_hit"], stats["effective_sessions"]) == (1, 1, 2)


def test_utc_cutoff_and_unique_client_session_pairs():
    pre = tool("p", kind="pre_tool")
    early = session("same", "2026-12-30T10:00:00+08:00", pre)
    middle = session("other", "1798597800", pre)  # 02:30 UTC
    late = session("same", "2026-12-30T03:00:00Z", pre, client="claude")
    duplicate = dict(early, started_at="2026-12-30T05:00:00Z")
    sessions = [late, duplicate, middle, early]
    train, holdout, _ = backtest.temporal_split_sessions(sessions, cutoff_timestamp="2026-12-30T02:30:00Z")
    assert train == [early] and holdout == [middle, late]
    assert backtest.backtest_gate_on_sessions(rule(), sessions)["total_sessions"] == 3
    one = backtest.backtest_gates_temporal([rule()], [early, duplicate])["gates"][0]
    assert one["total_unique_sessions"] == 1 and one["verdict"] == "one_off_shadow_only"
    two = backtest.backtest_gates_temporal([rule()], [early, late])["gates"][0]
    assert two["total_unique_sessions"] == 2 and two["verdict"] == "admit"


@pytest.mark.parametrize("name", ["agy", "codex"])
def test_ui_cli_provider_preview_includes_tool_warning(tmp_path, name):
    provider = Mock()
    provider.complete.return_value = json.dumps({"gate": rule(), "enforceable": True})
    ctx = ui_server.UIContext(state_dir=tmp_path, sessions=[], provider_override=provider)
    result = ctx.run_action({"action": "pin_preview", "rule": "rule", "provider": name})
    assert result["result"]["temporal_backtest"]["holdout_session_count"] == 0
    html = ui_server._render_ui_html(ctx.token, ctx.csp_nonce)
    assert f'value="{name}"' in html and "尚未验证工具调用已完全禁用" in html
