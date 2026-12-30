"""Phase 1: exclusions only narrow targets, and explanations use the accounting verdict."""

import json
import threading
import urllib.error
import urllib.request
from functools import partial

import pytest

from scargate import cli, dsl, hook_runtime as rt, lifecycle, ui_server


event = partial(rt.make_event, client="codex", session_id="s")


@pytest.fixture
def rule():
    return {
        "id": "before-release", "state": "enforce", "action": "deny", "reason": "Test first",
        "condition": {
            "type": "sequence",
            "trigger": {"kind": "pre_tool", "program": "deploy"},
            "require_event": {"kind": "post_tool", "program": "pytest", "outcome": "ok"},
        },
    }


@pytest.mark.parametrize("raw_tool", ["apply_patch", "Bash"])
def test_exclude_only_matching_files_not_the_whole_call(raw_tool):
    spec = {"kind": "pre_tool", "tool": ["edit", "write"], "path_globs": ["*.md", ".env"],
            "exclude_path_globs": ["docs/*"]}
    for paths, expected in [
        (["docs/a.md"], rt.TRI_NOT_MATCHED),
        (["docs/a.md", "docs/b.md"], rt.TRI_NOT_MATCHED),
        (["docs/a.md", "src/app.py"], rt.TRI_NOT_MATCHED),
        (["docs/a.md", ".env"], rt.TRI_MATCHED),
        ([".env", "docs/a.md"], rt.TRI_MATCHED),
    ]:
        if raw_tool == "apply_patch":
            args = "*** Begin Patch\n" + "".join(f"*** Add File: {p}\n+ok\n" for p in paths) + "*** End Patch"
        else:
            args = {"command": " ; ".join(f"echo ok > {p}" for p in paths)}
        ev = event(kind="pre_tool", raw_tool=raw_tool, tool_input=args)
        assert rt.matches_spec_tri(ev, spec) == expected
        if raw_tool == "Bash":
            assert not rt.matches_spec(ev, dict(spec, include_shell_writes=False))
        if expected == rt.TRI_MATCHED:
            assert rt.matches_spec(ev, dict(spec, path_globs=[".env"]))
    assert rt.matches_spec(event(kind="pre_tool", raw_tool="Edit", tool_input={"path": ".env"}),
                           {"tool": "edit", "exclude_path_globs": ["docs/*"]})


def test_exclusion_only_does_not_expand_file_fallback_to_shell():
    cmd = event(kind="pre_tool", raw_tool="Bash", tool_input="echo ok > .env")
    assert not rt.matches_spec(cmd, {"tool": "edit", "exclude_path_globs": ["docs/*"]})
    pathless = event(kind="pre_tool", raw_tool="Edit")
    assert rt.matches_spec_tri(pathless, {"tool": "edit", "exclude_path_globs": ["docs/*"]}) == rt.TRI_UNKNOWN


@pytest.mark.parametrize(("command", "expected"), [
    ("deploy --dry-run", rt.TRI_NOT_MATCHED),
    ("deploy --dry-run ; echo ok", rt.TRI_NOT_MATCHED),
    ("deploy --dry-run && deploy --prod", rt.TRI_MATCHED),
    ("deploy --prod", rt.TRI_MATCHED),
    ('deploy "unterminated', rt.TRI_UNKNOWN),
])
def test_exclude_command_is_segment_local_and_tristate(command, expected):
    ev = event(kind="pre_tool", raw_tool="Bash", tool_input={"command": command})
    spec = {"tool": "shell", "program": "deploy", "exclude_command_regex": r"--dry-run\b"}
    assert rt.matches_spec_tri(ev, spec) == expected
    if expected == rt.TRI_UNKNOWN:
        assert rt.matches_spec_tri(ev, {"exclude_command_regex": "deploy"}) == rt.TRI_UNKNOWN


def test_excluded_command_cannot_supply_another_segments_write_target():
    spec = {"tool": "edit", "path_globs": [".env"], "exclude_command_regex": "^echo docs"}
    excluded = event(kind="pre_tool", raw_tool="Bash", tool_input="echo docs > .env; echo hi > log")
    mixed = event(kind="pre_tool", raw_tool="Bash", tool_input="echo docs > log; echo hi > .env")
    assert not rt.matches_spec(excluded, spec)
    assert rt.matches_spec(mixed, spec)


def test_cwd_exclusion_preserves_unknown_and_positive_scope(rule):
    rule["applies_when"] = {"cwd_globs": ["*/repo/*"], "exclude_cwd_globs": ["*/repo/docs*"]}
    deploy = event(kind="pre_tool", raw_tool="Bash", tool_input="deploy")
    for cwd, state in [("", rt.TRI_UNKNOWN), (r"C:\repo\docs", rt.TRI_NOT_MATCHED),
                       ("C:/else/src", rt.TRI_NOT_MATCHED), ("C:/repo/src", rt.TRI_MATCHED)]:
        assert rt.evaluate_gate_tri(rule, dict(deploy, cwd=cwd), [])[0] == state


def test_exclusion_dsl_rejects_typos_bad_types_and_invalid_regex(rule):
    trigger = rule["condition"]["trigger"]
    trigger.update(exclude_path_globs=["docs/*"], exclude_command_regex="--dry-run")
    rule["applies_when"] = {"exclude_cwd_globs": ["*/docs/*"]}
    assert dsl.validate_gate(rule) == []
    for field, value in [("exclude_path_globs", "*.md"), ("exclude_path_globs", []),
                         ("exclude_command_regex", []), ("exclude_command_regex", "[broken"),
                         ("exclude_command_regex", "x" * (rt.MAX_REGEX_LEN + 1)), ("exclude_paths", ["a"])]:
        bad = dict(rule, condition=dict(rule["condition"], trigger={**trigger, field: value}))
        assert any(field in err for err in dsl.validate_gate(bad))
    for invalid in ("*", [], [False], [""]):
        assert dsl.validate_gate(dict(rule, applies_when={"exclude_cwd_globs": invalid}))
    assert dsl.validate_gate(dict(rule, applies_when={"exclude_cwd_glob": ["docs"]}))


@pytest.fixture
def trace():
    blocked = event(kind="pre_tool", raw_tool="Bash", tool_input="deploy --token DEMO_PRIVATE_ARG",
                    outcome="blocked", event_id="abc001", tool_use_id="pre:1")
    blocked.update(decision="deny", winning_gate="before-release")
    passed = event(kind="post_tool", raw_tool="Bash", tool_input="pytest -q", outcome="ok",
                   text="private output", event_id="proof")
    recovered = dict(blocked, kind="post_tool", decision="allow", winning_gate=None, outcome="ok",
                     tool_use_id="post:2", event_id="fixed")
    stop = dict(event(kind="stop", outcome="ok", event_id="end", text="private message"), decision="allow")
    return [blocked, passed, recovered, stop]


def accounting(rule, events, feedback=None):
    ledger = [ev for ev in events if ev.get("decision") in ("deny", "ask", "hint") or ev["kind"] == "stop"
              or ev.get("shadow_hits")]
    return lifecycle.compute_gate_accounting([rule], ledger, session_events_by_id={"s": events}, feedback_map=feedback)


def test_verified_evidence_links_and_redaction(rule, trace):
    result = accounting(rule, trace, {(rule["id"], "abc001"): "true_save"})
    record, = result["evidence_records"]
    assert record["verdict"] == "verified_save"
    assert result["totals"]["verified_saves"] == result["totals"]["user_confirmed_saves"] == 1
    assert len(record["checks"]) == 5 and all(c["passed"] is True for c in record["checks"])
    assert all({"detail", "event_id"} <= c.keys() for c in record["checks"])
    events = record["events"]
    assert [events[key]["event_id"] for key in ("intervention", "prerequisite", "recovery", "stop")] == [
        "abc001", "proof", "fixed", "end",
    ]
    rendered = json.dumps(record)
    for secret in ("DEMO_PRIVATE_ARG", "private output", "private message", "args_text", "command_segments"):
        assert secret not in rendered


@pytest.mark.parametrize(("verdict", "counter"), [
    ("false_positive", "false_positives"), ("ask_approved", "ask_approved"),
    ("bypass", "bypasses"), ("unresolved_stop", "unresolved_stops"),
    ("pending", "pending"), ("shadow_hit", "shadow_hits"), ("hint_sent", "hints_sent"),
])
def test_other_verdicts_share_counters_and_checks(rule, trace, verdict, counter):
    feedback = {}
    if verdict == "false_positive":
        feedback[(rule["id"], "abc001")] = "false_positive"
    elif verdict == "ask_approved":
        trace[0]["decision"] = "ask"
        trace[2]["tool_use_id"] = "post:1"
    elif verdict == "bypass":
        trace.insert(1, dict(trace[0], decision="allow", winning_gate=None, event_id="bypass", outcome="unknown"))
    elif verdict == "unresolved_stop":
        trace[-1].update(outcome="unresolved_stop", winning_gate=rule["id"])
    elif verdict == "pending":
        trace.pop()
        feedback[(rule["id"], "abc001")] = "true_save"
    elif verdict == "shadow_hit":
        trace[0].update(decision="allow", winning_gate=None, shadow_hits=[rule["id"]])
    elif verdict == "hint_sent":
        trace[0]["decision"] = "hint"
    result = accounting(rule, trace, feedback)
    record, = result["evidence_records"]
    assert record["verdict"] == verdict and len(record["checks"]) == 5
    assert result["totals"][counter] == 1 and result["totals"]["verified_saves"] == 0
    assert result["totals"]["user_confirmed_saves"] == int(verdict == "pending")
    assert not all(check["passed"] for check in record["checks"])
    if verdict == "ask_approved":
        assert record["events"]["approval"]["event_id"] == "fixed"
    if verdict == "bypass":
        assert record["events"]["bypass"]["event_id"] == "bypass"
    if verdict == "shadow_hit":
        assert result["totals"]["blocked"] == 0


def test_unknown_bypass_evidence_cannot_earn_credit(rule, trace):
    trace.insert(1, event(kind="pre_tool", raw_tool="Bash", tool_input='deploy "unfinished', event_id="unsure"))
    record, = accounting(rule, trace)["evidence_records"]
    assert record["verdict"] == "pending"
    check = next(c for c in record["checks"] if c["key"] == "no_bypass")
    assert check["passed"] is None and check["event_id"] == "unsure"


@pytest.fixture
def local_ledger(tmp_path, rule, trace, monkeypatch):
    monkeypatch.setenv("SCARGATE_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    dsl.save_gate(tmp_path / "gates", rule)
    dsl.save_gate(tmp_path / "gates", dict(rule, id="other", state="shadow"))
    trace[0]["shadow_hits"] = ["other"]
    trace[0]["signature"] = "shell:echo:privatearg"
    trace.insert(1, dict(trace[0], event_id="abc002", shadow_hits=[]))
    for ev in trace:
        rt._append_jsonl(str(tmp_path / "sessions" / (rt.session_file_key("codex", "s") + ".jsonl")),
                         {"rec_type": "event", "event": ev})
        if ev.get("decision") == "deny" or ev["kind"] == "stop":
            rt._append_jsonl(str(tmp_path / "ledger.jsonl"), ev)
    lifecycle.record_feedback(tmp_path, "abc001", rule["id"], "false_positive")
    lifecycle.record_feedback(tmp_path, "abc001", rule["id"], "true_save", note="private note")
    return tmp_path


def test_explain_unique_prefix_and_ambiguity_cli(local_ledger, capsys):
    assert cli.main(["explain", "abc", "--json"]) == 2
    ambiguous = json.loads(capsys.readouterr().out)
    assert ambiguous["status"] == "ambiguous" and len(ambiguous["candidates"]) == 3
    assert cli.main(["explain", "abc001"]) == 2
    assert "--gate" in capsys.readouterr().out
    assert cli.main(["explain", "abc001", "--gate", "before-release"]) == 0
    terminal = capsys.readouterr().out
    assert terminal.count("✓") == 5 and "verified_save" in terminal and "proof" in terminal
    assert cli.main(["explain", "abc", "--gate", "other"]) == 0
    terminal = capsys.readouterr().out
    assert "shadow_hit" in terminal and "✗" in terminal and "○" in terminal
    assert cli.main(["explain", "abc002", "--json"]) == 0
    # An ID lookup must replay earlier claims from this session.
    assert json.loads(capsys.readouterr().out)["record"]["verdict"] == "pending"
    assert cli.main(["explain", "absent", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "not_found"


def test_explain_project_uses_verified_scope(tmp_path, rule, trace, monkeypatch, capsys):
    state = tmp_path / "state"
    repo = tmp_path / "repo"
    monkeypatch.setenv("SCARGATE_HOME", str(state))
    dsl.save_gate(state / "gates", rule)
    source = dsl.save_gate(repo / ".scargate/gates", rule)
    dsl.trust_project(state, repo)
    dsl.compile_gates(state, mode="enforce")
    trace[0].update(winning_gate="project:before-release", cwd=str(repo))
    trace[2]["cwd"] = str(repo)
    for ev in trace:
        rt._append_jsonl(str(state / "sessions" / "s.jsonl"), {"rec_type": "event", "event": ev})
    for ev in (trace[0], trace[-1]):
        rt._append_jsonl(str(state / "ledger.jsonl"), ev)
    args = ["explain", "abc", "--json", "--project", str(repo / "src")]
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["record"]["gate_id"] == "project:before-release"
    source.write_bytes(source.read_bytes() + b" ")
    assert cli.main(args) == 1


def test_api_explain_auth_ambiguity_and_read_only(local_ledger, capsys):
    state = local_ledger
    ctx = ui_server.UIContext(state_dir=state, sessions=[])
    server = ui_server.create_ui_server(ctx)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    before = {f: f.read_bytes() for f in state.rglob("*") if f.is_file()}
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        endpoint = base + "/api/explain"
        url = endpoint + "?event_id=abc001&gate_id=before-release"
        headers = {"X-Scargate-Token": ctx.token}
        for target, auth, status in [
            (url, {}, 403), (url + "&token=" + ctx.token, {}, 403),
            (url, {**headers, "Host": "bad.example"}, 403), (endpoint, headers, 400),
            (endpoint + "?event_id=nope", headers, 404), (endpoint + "?event_id=abc", headers, 409),
        ]:
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(urllib.request.Request(target, headers=auth), timeout=5)
            assert exc.value.code == status
            if status == 409:
                assert len(json.load(exc.value)["candidates"]) == 3
        assert cli.main(["explain", "abc001", "--gate", "before-release", "--json"]) == 0
        expected = json.loads(capsys.readouterr().out)
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5) as resp:
            assert resp.headers["Cache-Control"] == "no-store"
            assert json.load(resp) == expected
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        with opener.open(base + "/?token=" + ctx.launch_token, timeout=5) as resp:
            assert resp.status == 200
        with opener.open(url, timeout=5) as resp:
            assert json.load(resp) == expected
        assert "private note" not in json.dumps(expected)
        assert "privatearg" not in json.dumps(expected)
        assert expected["record"]["user_confirmed"] is True
        assert lifecycle.explain_event(state, "abc", gate_id="other")["record"]["user_confirmed"] is False
        assert before == {f: f.read_bytes() for f in state.rglob("*") if f.is_file()}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
