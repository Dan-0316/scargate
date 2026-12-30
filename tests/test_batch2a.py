"""Live/offline event parity and session boundaries (Round 2A)."""

import json
from unittest.mock import Mock

import pytest

from scargate import dsl, hook_runtime as rt, lifecycle, miner
from scargate.importers import load_sessions
from scargate.importers.antigravity import parse_antigravity_jsonl
from scargate.importers.codex import parse_codex_jsonl


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    return path


def shell(command, kind="pre_tool", **kw):
    return rt.make_event(session_id="s", client="codex", kind=kind, raw_tool="Bash",
                         tool_input={"command": command}, **kw)


def gate(gid="deny-env"):
    return {"id": gid, "action": "deny", "state": "enforce", "reason": "Protected",
            "condition": {"type": "match", "match": {"tool": "edit", "path_globs": [".env"]}}}


@pytest.mark.parametrize(("cmd", "targets"), [
    ("echo hi> .env", [".env"]),
    ('echo ">.env"', []),
    ('echo ">" .env', []),
    (r"Set-Content -Path .\config\.env -Value abc", ["./config/.env"]),
    ("echo hi>.env>log", [".env", "log"]),
    ('echo hi>>"a b/.env" 2>&1', ["a b/.env"]),
    ("echo hi &>.env", [".env"]),
    (r"echo \>.env", []),
])
def test_redirect_targets(cmd, targets):
    segments, ok = rt.parse_shell_command(cmd)
    assert ok and rt.extract_shell_write_targets(segments) == targets
    assert shell(cmd)["write_targets"] == targets


@pytest.mark.parametrize(("cmd", "ops", "state"), [
    ("pytest -q", [], rt.TRI_MATCHED),
    ("cd src && pytest", ["&&"], rt.TRI_MATCHED),
    ("echo ready || pytest", ["||"], rt.TRI_UNKNOWN),
    ("pytest ; echo done", [";"], rt.TRI_UNKNOWN),
    ("pytest | cat", ["|"], rt.TRI_UNKNOWN),
    ('bash -lc "pytest || echo failed" && echo done', ["||", "&&"], rt.TRI_UNKNOWN),
    ('echo "a;b" && pytest', ["&&"], rt.TRI_MATCHED),
])
def test_sequence_requires_proven_success(cmd, ops, state):
    req = {"kind": "post_tool", "program": "pytest", "outcome": "ok"}
    event = shell(cmd, "post_tool", outcome="ok")
    assert event["command_connectors"] == ops
    assert rt.matches_spec_tri(event, req) == state
    rule = {"condition": {"type": "sequence", "trigger": {"program": "deploy"}, "require_event": req}}
    result = rt.evaluate_gate_tri(rule, shell("deploy"), [event])[0]
    assert result == (rt.TRI_UNKNOWN if state == rt.TRI_UNKNOWN else rt.TRI_NOT_MATCHED)
    assert rt.matches_spec(shell(cmd), {"kind": "pre_tool", "program": "pytest"})


def test_long_patch_and_full_input_dedup(tmp_path):
    dsl.save_gate(tmp_path / "gates", gate())
    dsl.compile_gates(tmp_path, mode="enforce")
    long = "*** Begin Patch\n*** Update File: a b.md\n@@\n+" + "x" * 1600
    first = long + "\n*** End Patch"
    second = long + "\n*** Add File: .env\n+data\n*** End Patch"
    change = rt.normalize_hook_payload("codex", "PreToolUse", {"tool_name": "apply_patch", "tool_input": second})
    assert change["write_targets"] == ["a b.md", ".env"] and change["path"] == "a b.md"
    assert len(change["args_text"]) == rt.MAX_ARGS_TEXT
    for name, inputs in [
        ("Bash", [{"command": "echo hi > output.txt"}, {"command": "echo hi > .env"}]),
        ("apply_patch", [first, second]),
    ]:
        for args, expected in zip([*inputs, inputs[1]], [0, 2, 2]):
            data = {"session_id": "s", "tool_name": name, "tool_input": args, "tool_use_id": name}
            assert rt.handle_hook_invocation("codex", "PreToolUse", json.dumps(data), state_dir=tmp_path)[0] == expected
    assert len(lifecycle.load_session_events(tmp_path, "s", "codex")) == 4
    assert len(lifecycle._read_jsonl(tmp_path / "ledger.jsonl")) == 2


def test_code_mode_strings_many_calls_and_dynamic_input(tmp_path):
    js = r'''
    // tools.exec_command({cmd:"fake"})
    const sample = 'tools.apply_patch("fake")';
    text(await tools.exec_command({"cmd":"echo \"ok\" && pytest"}))
    await tools.exec_command({cmd:'echo it\'s'})
    await tools.apply_patch("*** Begin Patch\n*** Add File: dir/a b\n+x\n*** End Patch")
    await tools.apply_patch(`*** Begin Patch
*** Update File: a.md
@@
+\`ok\`
*** Move to: .env
*** End Patch`)
    await tools.exec_command({cmd: prefix + "pytest"})
    await tools.exec_command({cmd: "pytest" + suffix})
    await tools.apply_patch(`*** Begin Patch\n*** Add File: ${name}\n*** End Patch`)
    '''
    rows = [
        {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "t", "input": js}},
        {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "t", "output": "Exit code: 0"}},
    ]
    path = write_rows(tmp_path / "c.jsonl", rows)
    events = parse_codex_jsonl(path)["events"]
    assert len(events) == 14
    assert events[0]["command"] == 'echo "ok" && pytest'
    assert events[1]["command"] == "echo it's"
    assert events[2]["path"] == "dir/a b"
    assert events[3]["write_targets"] == ["a.md", ".env"]
    assert all(not ev["parse_ok"] for ev in events[4:7])
    assert rt.matches_spec_tri(events[4], {"program": "pytest"}) == rt.TRI_UNKNOWN
    assert rt.matches_spec_tri(events[6], {"tool": "edit", "path_globs": [".env"]}) == rt.TRI_UNKNOWN
    assert len({ev["tool_use_id"] for ev in events}) == len(events)
    assert all(ev["outcome"] == "unknown" for ev in events[7:])
    assert parse_codex_jsonl(path)["events"] == events


@pytest.mark.parametrize(("response", "outcome"), [
    ("Exit code: 0", "ok"),
    ("Exit code 0", "ok"),
    ({"exitCode": 0, "stdout": "command failed"}, "ok"),
    ("=== 1 failed, 2 passed in 0.12s ===", "fail"),
    ("Command exited with code 7", "fail"),
])
def test_result_parity_and_stable_imports(tmp_path, monkeypatch, response, outcome):
    monkeypatch.setenv("SCARGATE_HOME", str(tmp_path))
    overrides = {"clients": {c: {"tool_aliases": {"JobV2": "shell"}, "command_keys": ["JobCmd"]}
                             for c in ("codex", "qoder", "claude", "antigravity")}}
    (tmp_path / "client_overrides.json").write_text(json.dumps(overrides), encoding="utf8")
    args = {"JobCmd": "pytest"}
    common = [
        {"type": "user", "message": {"content": "run tests"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "x", "name": "JobV2", "input": args}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "x", "content": response}]}},
    ]
    roots = {c: tmp_path / c for c in overrides["clients"]}
    for c in ("claude", "qoder"):
        write_rows(roots[c] / "log.jsonl", common)
    write_rows(roots["codex"] / "log.jsonl", [
        {"type": "event_msg", "payload": {"type": "user_message", "message": "run tests"}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "JobV2", "arguments": args, "call_id": "x"}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "x", "output": response}},
    ])
    write_rows(roots["antigravity"] / "brain/s/transcript.jsonl", [
        {"type": "USER_INPUT", "content": "run tests"},
        {"type": "PLANNER_RESPONSE", "tool_calls": [{"id": "x", "name": "JobV2", "args": args}]},
        {"type": "GENERIC", "content": response},
    ])
    sessions = load_sessions(roots=roots)
    assert len(sessions) == 4 and sessions == load_sessions(roots=roots)
    all_ids = [ev["event_id"] for s in sessions for ev in s["events"]]
    assert len(set(all_ids)) == len(all_ids)
    for s in sessions:
        user, pre, post = s["events"]
        assert (pre["tool_use_id"], post["tool_use_id"]) == ("pre:x", "post:x")
        assert pre["command"] == post["command"] == "pytest"
        assert post["tool"] == "shell" and post["outcome"] == outcome
        if s["client"] == "antigravity":
            assert post["output_text_available"] is False
        else:
            live = rt.normalize_hook_payload(s["client"], "PostToolUse", {
                "tool_name": "JobV2", "tool_input": args, "tool_response": response,
            }, overrides=overrides)
            for k in ("exit_code", "outcome", "output_text_available", "text", "error_text"):
                assert live[k] == post[k]


def test_agy_out_of_order_calls_and_missing_stdout(tmp_path):
    rows = [
        {"type": "PLANNER_RESPONSE", "tool_calls": [
            {"id": "a", "name": "run_command", "args": {"CommandLine": "pytest"}},
            {"id": "b", "name": "run_command", "args": {"CommandLine": "pwd"}},
        ]},
        {"type": "GENERIC", "call_id": "b", "content": "Exit code: 0"},
        {"type": "GENERIC", "content": "Exit code: 1"},
    ]
    events = parse_antigravity_jsonl(write_rows(tmp_path / "transcript.jsonl", rows))["events"]
    assert [(ev["command"], ev["outcome"]) for ev in events[2:]] == [("pwd", "ok"), ("pytest", "fail")]
    assert rt.matches_spec_tri(events[2], {"not_text_regex": "failed"}) == rt.TRI_UNKNOWN
    assert rt.matches_spec(events[3], {"source": "error", "text_regex": "Exit code: 1"})


def test_tristate_count_release_signals_and_other_gate_blocks():
    pre = shell("pytest")
    missing = rt.normalize_hook_payload("codex", "PostToolUse", {"tool_name": "Bash", "tool_input": {"command": "pytest"}})
    assert not missing["output_text_available"] and missing["outcome"] == "unknown"
    check = {"kind": "post_tool", "text_regex": "success"}
    assert rt.matches_spec_tri(missing, {"not_text_regex": "failed"}) == rt.TRI_UNKNOWN
    success = shell("pytest", "post_tool", outcome="ok", text="success")
    fail = shell("pytest", "post_tool", outcome="fail", text="failed")
    signals = {"session_signals_any": [check]}
    assert rt.check_applies_when_tri(signals, pre, [missing]) == rt.TRI_UNKNOWN
    assert rt.check_applies_when_tri(signals, pre, [missing, success]) == rt.TRI_MATCHED
    count = {"type": "count", "trigger": {"program": "pytest"}, "threshold": 1,
             "count_event": {"kind": "post_tool", "outcome": "fail"}, "reset_event": check}
    rule = dict(gate("retry"), condition=count)
    assert rt.evaluate_gate_tri(rule, pre, [fail, missing])[0] == rt.TRI_UNKNOWN
    assert rt.evaluate_gate_tri(rule, pre, [missing, success])[0] == rt.TRI_NOT_MATCHED
    assert rt.evaluate_gate_tri(rule, pre, [missing, fail])[0] == rt.TRI_MATCHED
    uncertain_count = dict(rule, condition=dict(count, count_event=check, reset_event=None))
    assert rt.evaluate_gate_tri(uncertain_count, pre, [missing])[0] == rt.TRI_UNKNOWN
    other = dict(pre, outcome="blocked", decision="deny", winning_gate="different")
    assert rt.evaluate_gate(rule, pre, [fail, other])[0]
    assert not rt.evaluate_gate(rule, pre, [fail, dict(other, winning_gate="retry")])[0]
    hold = dict(gate("hold"), condition={
        "type": "sequence", "mode": "forbid_until", "trigger": {"program": "pytest"},
        "arm_event": {"kind": "user_msg", "text_regex": "pause"}, "release_event": check,
    })
    arm = rt.make_event(session_id="s", client="codex", kind="user_msg", text="pause")
    assert rt.evaluate_gate_tri(hold, pre, [arm, missing])[0] == rt.TRI_UNKNOWN
    assert rt.evaluate_gate_tri(hold, pre, [arm, missing, success])[0] == rt.TRI_NOT_MATCHED
    assert rt.evaluate_gate(hold, pre, [arm, other, other])[0]
    own = dict(other, winning_gate="hold")
    assert rt.evaluate_gate(hold, pre, [arm, own])[0]
    assert not rt.evaluate_gate(hold, pre, [arm, own, own])[0]
    assert not rt.evaluate_gate(hold, pre, [arm, dict(arm, text="another task")])[0]


def test_stop_current_gate_and_original_gate(tmp_path):
    for name in ("first", "second"):
        rule = dict(gate(name), reason=f"fix {name}", condition={"type": "match", "match": {"kind": "stop", "text_regex": name}})
        dsl.save_gate(tmp_path / "gates", rule)
    dsl.compile_gates(tmp_path, mode="enforce")
    for msg, active, code in [("first", False, 2), ("second", True, 0)]:
        payload = {"session_id": "s", "last_assistant_message": msg, "stop_hook_active": active}
        assert rt.handle_hook_invocation("codex", "Stop", json.dumps(payload), state_dir=tmp_path)[0] == code
    ledger = lifecycle._read_jsonl(tmp_path / "ledger.jsonl")
    event = lifecycle.load_session_events(tmp_path, "s")[-1]
    for record in (ledger[-1], event):
        assert record["winning_gate"] == "second" and record["previous_stop_gate"] == "first"
        assert record["outcome"] == "unresolved_stop"
    raw = json.dumps({"session_id": "s", "prompt": "next"})
    output = rt.handle_hook_invocation("codex", "UserPromptSubmit", raw, state_dir=tmp_path)[1]
    assert "unresolved:second" in output and "fix second" in output
    assert not rt.handle_hook_invocation("codex", "UserPromptSubmit", raw, state_dir=tmp_path)[1]


def test_session_keys_and_legacy_reader(tmp_path):
    ids = [("codex", "x.1"), ("codex", "x/1"), ("claude", "x/1"),
           ("codex", "a" * 90 + "b"), ("codex", "a" * 90 + "c")]
    for client, sid in ids:
        payload = {"session_id": sid, "prompt": "new"}
        rt.handle_hook_invocation(client, "UserPromptSubmit", json.dumps(payload), state_dir=tmp_path)
    assert len(list((tmp_path / "sessions").glob("*.jsonl"))) == len(ids)
    for client, sid in ids:
        events = lifecycle.load_session_events(tmp_path, sid, client)
        assert [(e["client"], e["session_id"]) for e in events] == [(client, sid)]
    write_rows(tmp_path / "sessions/x_1.jsonl", [
        {"rec_type": "event", "event": {"client": "codex", "session_id": "x.1", "text": "old"}},
    ])
    assert [e["text"] for e in lifecycle.load_session_events(tmp_path, "x.1", "codex")] == ["old", "new"]
    assert len(lifecycle.load_session_events(tmp_path, "x/1", "codex")) == 1


def test_pin_defaults_and_longest_trusted_ancestor(tmp_path):
    provider = Mock()
    provider.complete.return_value = json.dumps({"gate": dict(gate(), high_risk=True), "enforceable": True})
    pinned = miner.pin_rule("protect env", provider, [], scope="project")["gate"]
    assert (pinned["scope"], pinned["state"], pinned["high_risk"]) == ("project", "candidate", False)
    state = tmp_path / "state"
    root = tmp_path / "repo"
    child = root / "nested"
    for repo, name in [(root, "outer"), (child, "inner")]:
        dsl.save_gate(repo / ".scargate/gates", gate(name))
        dsl.trust_project(state, repo)
    dsl.save_gate(state / "gates", gate("baseline"))
    dsl.compile_gates(state, mode="enforce")
    for cwd, expected in [(root / "src", ["baseline", "outer"]), (child / "src", ["baseline", "inner"]),
                          (tmp_path / "repo2", ["baseline"])]:
        assert [g["id"] for g in rt._load_compiled_gates(str(state), str(cwd))[0]] == expected
    dsl.save_gate(child / ".scargate/gates", dict(gate("inner"), reason="changed"))
    assert [g["id"] for g in rt._load_compiled_gates(str(state), str(child / "src"))[0]] == ["baseline"]
