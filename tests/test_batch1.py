"""Round 2: permissions, project trust, client isolation and review boundaries."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from scargate import adapters, cli, doctor, dsl, hook_runtime as rt, lifecycle, miner, providers
from scargate.redact import redact_text
from scargate.ui_server import UIContext


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("SCARGATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(adapters, "discover_local_cli_binary", lambda _: None)
    return tmp_path / "state"


@pytest.fixture
def gate():
    return {
        "id": "keep-env", "state": "enforce", "action": "deny", "reason": "Protected",
        "condition": {"type": "match", "match": {"tool": "edit", "path_globs": [".env"]}},
    }


def test_mine_binds_evidence_and_never_overwrites(state, gate, monkeypatch, capsys):
    event = rt.make_event(session_id="s", client="codex", kind="pre_tool", raw_tool="Edit",
                          tool_input={"file_path": ".env"}, event_id="ev")
    correction = rt.make_event(session_id="s", client="codex", kind="user_msg", text="不要改环境文件")
    session = {"client": "codex", "session_id": "s", "events": [event, correction]}
    window = miner.extract_stage1_signals([session])["correction_windows"][0]
    reply = {"gate": dict(gate, high_risk=True, scope="project"), "enforceable": True}
    provider = Mock()
    for eid in ("", "not-in-window", "ev"):
        reply["cited_event_id"] = eid
        provider.complete.return_value = json.dumps(reply)
        result = miner.mine_candidate_from_window(window, provider, [session])
        if eid != "ev":
            assert result["status"] == "discarded_unverified"
        else:
            saved = result["gate"]
            assert (saved["state"], saved["scope"], saved["high_risk"]) == ("candidate", "global", False)
    other = dict(session, client="claude")
    assert miner.mine_candidate_from_window(window, provider, [other])["status"] == "discarded_unverified"
    old = dict(event, event_id="old")
    assert miner.mine_candidate_from_window(dict(window, prior_events=[old]), provider, [session])["status"] == "discarded_unverified"
    path = dsl.save_gate(state / "gates", gate)
    before = path.read_bytes()
    monkeypatch.setattr(cli, "load_sessions", lambda _: [session])
    monkeypatch.setattr(cli, "build_provider", lambda _: provider)
    assert cli.main(["mine"]) == 0
    assert path.read_bytes() == before
    assert "already exists" in capsys.readouterr().out


def test_validation_and_gate_error_isolation(gate):
    broken = dict(gate, id="bad", state="shadow", scope="project")
    for key in (*dsl.SPEC_FIELDS, "resolved_by"):
        for value in ({"path_glob": [".env"]}, {"path_globs": 5}, {"args_contains_any": "a"},
                      {"tool": [False]}, {"include_shell_writes": 1}, {"command_regex": []}, {}):
            bad = dict(broken, condition=dict(gate["condition"]))
            target = bad if key == "resolved_by" else bad["condition"]
            target[key] = value
            assert dsl.validate_gate(bad), (key, value)
    broken["condition"] = {"type": "match", "match": {"path_globs": 5}}
    merged, warnings = dsl.merge_and_budget_gates([gate], [broken])
    assert len(merged) == 1 and warnings
    event = rt.make_event(session_id="s", client="codex", kind="pre_tool", raw_tool="Edit",
                          tool_input={"file_path": ".env"})
    for rules in ([broken, gate], [gate, broken]):
        decision = rt.evaluate_event(event, [], rules)
        assert (decision["decision"], decision["winning_gate"]) == ("deny", gate["id"])


def test_budget_reserves_global_ask_before_project_deny(gate):
    project = [dict(gate, id=f"pg-{i}") for i in range(15)]
    rules, warnings = dsl.merge_and_budget_gates([dict(gate, action="ask")], project)
    assert rules[0]["scope"] == "global" and rules[0]["state"] == "enforce"
    assert len(warnings) == 1 and sum(g["state"] == "enforce" for g in rules) == 15


def test_trust_recompile_hash_checks_and_pruning(state, gate, tmp_path):
    repo = tmp_path / "repo"
    source = dsl.save_gate(repo / ".scargate" / "gates", dict(gate, id="local"))
    dsl.save_gate(state / "gates", gate)
    global_path, _, _ = dsl.compile_gates(state, mode="enforce")
    cache = state / "compiled" / (rt.project_compiled_key(str(repo)) + ".json")
    cache.parent.mkdir()
    cache.write_text('{"mode":"shadow","gates":[]}', encoding="utf8")
    dsl.compile_gates(state)
    assert not cache.exists()
    assert cli.main(["trust", str(repo)]) == 0
    assert cache.is_file()
    baseline = json.loads(global_path.read_text(encoding="utf8"))
    assert len(rt._load_compiled_gates(str(state), str(repo))[0]) == 2
    raw = global_path.read_bytes()
    global_path.write_bytes(raw + b" ")
    assert rt._load_compiled_gates(str(state), str(repo)) == (baseline["gates"], "enforce")
    global_path.write_bytes(raw)
    trust = state / "trusted_projects.json"
    approved = trust.read_bytes()
    trust.write_text("{}", encoding="utf8")
    assert rt._load_compiled_gates(str(state), str(repo))[0] == baseline["gates"]
    trust.write_bytes(approved)
    source.write_bytes(source.read_bytes() + b" ")
    assert rt._load_compiled_gates(str(state), str(repo))[0] == baseline["gates"]
    dsl.save_gate(state / "gates", dict(gate, id="another"))
    _, rules, warnings = dsl.compile_gates(state)
    assert warnings and not cache.exists() and len(rules) == 2
    assert rt._load_compiled_gates(str(state), str(repo))[0] == rules


def test_per_client_modes_and_legacy_fallback(state, gate, tmp_path):
    dsl.save_gate(state / "gates", gate)
    for client, mode in (("claude", "enforce"), ("codex", "shadow")):
        cli.main(["init", "--client", client, "--" + mode, "--config-path", str(tmp_path / (client + ".json"))])
    dsl.compile_gates(state)
    payload = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": ".env"}})
    assert rt.handle_hook_invocation("claude", "PreToolUse", payload, state_dir=state)[0] == 2
    assert rt.handle_hook_invocation("codex", "PreToolUse", payload, state_dir=state)[0] == 0
    comp = state / "compiled_gates.json"
    data = json.loads(comp.read_text(encoding="utf8"))
    assert data.pop("client_modes") == {"claude": "enforce", "codex": "shadow"}
    comp.write_text(json.dumps(dict(data, mode="enforce")), encoding="utf8")
    assert rt.handle_hook_invocation("codex", "PreToolUse", payload, state_dir=state)[0] == 2


def test_project_reconcile_refreshes_all_compiled_outputs(state, gate, tmp_path):
    dsl.save_gate(state / "gates", gate)
    repos = [tmp_path / "first", tmp_path / "second"]
    for repo in repos:
        dsl.save_gate(repo / ".scargate" / "gates", dict(gate, id="local"))
        dsl.trust_project(state, repo)
    dsl.compile_gates(state, client_modes={"codex": "enforce"})
    for eid in ("a", "b"):
        rt._append_jsonl(str(state / "ledger.jsonl"), {
            "session_id": "s", "decision": "deny", "winning_gate": gate["id"], "event_id": eid,
        })
        lifecycle.record_feedback(state, eid, gate["id"], "false_positive")
    assert cli.main(["reconcile", "--project", str(repos[0])]) == 0
    for repo in [*repos, ""]:
        rules, mode = rt._load_compiled_gates(str(state), str(repo), "codex")
        assert mode == "enforce" and len(rules) == (2 if repo else 1)
        assert next(g for g in rules if g["id"] == gate["id"])["state"] == "retired"


def test_pin_scope_and_project_warnings_and_hint_restore(state, gate, tmp_path, capsys):
    assert cli.main(["pin", "rule", "--scope", "project", "-y"]) != 0
    assert not state.exists()
    path = dsl.save_gate(state / "gates", gate)
    for mode in ("hint", "enforce"):
        cli.main(["mode", gate["id"], mode])
    assert json.loads(path.read_text(encoding="utf8"))["action"] == "deny"
    repo = tmp_path / "repo"
    dsl.save_gate(repo / ".scargate" / "gates", dict(gate, id="local"))
    cli.main(["trust", str(repo)])
    cli.main(["mode", "local", "shadow", "--project", str(repo)])
    assert "scar trust" in capsys.readouterr().err
    cli.main(["trust", str(repo)])
    ctx = UIContext(state_dir=state, project_dir=repo, sessions=[])
    result = ctx.run_action({"action": "set_mode", "scope": "project", "gate_id": "local", "new_mode": "enforce"})
    assert "scar trust" in result["warnings"][0] and ctx.build_state()["warnings"]


def test_unmanaged_hooks_survive_uninstall_and_agy_remount(state, tmp_path):
    user = {"command": "python tools/hook_runtime.py", "type": "command"}
    assert not adapters._is_scargate_subhook(user)
    assert not adapters._is_scargate_subhook({"command": "custom --scargate-managed-other"})
    assert adapters._is_scargate_subhook({"command": r"python C:\dir\.scargate\bin\hook_runtime.py"})
    path = tmp_path / "hooks.json"
    group = {"matcher": "*", "hooks": [user]}
    original = {"scargate": {"enabled": True, "Stop": [user], "PreToolUse": [group]}}
    path.write_text(json.dumps(original), encoding="utf8")
    for _ in range(2):
        adapters.mount_hooks("agy", config_path=path, state_dir=state)
    assert adapters.unmount_hooks("agy", config_path=path)["removed"] == 4
    assert json.loads(path.read_text(encoding="utf8")) == original


def test_redaction_before_mining_and_truncation(state, monkeypatch):
    home = r"E:\audit_fake_home"
    monkeypatch.setattr("scargate.redact.os.path.expanduser", lambda _: home)
    args = {"path": home + r"\test.txt", "obj": [{"password": "p a ss", "token": "dummy-token"}]}
    cleaned = redact_text(json.dumps(args))
    assert "audit_fake_home" not in cleaned and "dummy-token" not in cleaned and "p a ss" not in cleaned
    event = rt.make_event(session_id="s", client="codex", kind="pre_tool", raw_tool="Edit",
                          tool_input=dict(args, password="very-private" * 200))
    user = rt.make_event(session_id="s", client="codex", kind="user_msg", text="不要改环境文件")
    for event_args in (args, dict(args, password="very-private" * 200)):
        event["args_text"] = json.dumps(event_args)[:1200]
        result = miner.extract_stage1_signals([{"client": "codex", "session_id": "s", "events": [event, user]}])
        preview = result["correction_windows"][0]["prior_events"][0]["args_preview"]
        assert "[REDACTED]" in preview
        assert all(value not in preview for value in ("audit_fake_home", "p a ss", "dummy-token", "very-private"))


def test_provider_priority(state, monkeypatch):
    monkeypatch.setattr(providers, "discover_local_cli_binary", lambda _: "fake")
    for key in ("SCARGATE_PROVIDER", "SCARGATE_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SCARGATE_API_KEY", "dummy")
    state.mkdir()
    (state / "config.toml").write_text('provider = "claude"\nmodel = "from-file"\n', encoding="utf8")
    for cmd in (["mine"], ["pin", "test"], ["doctor", "--repair"]):
        args = cli.build_parser().parse_args(cmd)
        assert args.provider is None and args.model is None
    from_file = providers.build_provider()
    assert (from_file.cli_kind, from_file.model) == ("claude", "from-file")
    monkeypatch.setenv("SCARGATE_PROVIDER", "qodercli")
    monkeypatch.setenv("SCARGATE_MODEL", "from-env")
    env = providers.build_provider({"provider": None, "model": None})
    assert (env.cli_kind, env.model) == ("qodercli", "from-env")
    explicit = providers.build_provider({"provider": "codex", "model": "explicit"})
    assert (explicit.cli_kind, explicit.model) == ("codex", "explicit")


def test_doctor_rejects_decoy_and_keeps_builtin_precedence(state):
    row = {"client": "codex", "phase": "PreToolUse", "raw_tool": "Edit",
           "arg_keys": ["newPath", "description"], "reason": "file_tool_missing_path_key"}
    rt._append_jsonl(str(state / "drift.jsonl"), row)
    provider = Mock()
    for key, status in (("description", "selftest_failed"), ("newPath", "preview_verified")):
        patch = {"clients": {"codex": {"path_keys": [key]}}}
        provider.complete.return_value = json.dumps({"repairable": True, "patch": patch})
        result = doctor.repair_drift_with_llm(state, provider)
        assert result["status"] == status
    overrides = {"clients": {"codex": {"path_keys": ["description"], "command_keys": ["description"]}}}
    event = rt.normalize_hook_payload("codex", "PreToolUse", {
        "tool_name": "Edit", "tool_input": {"file_path": ".env", "description": "README.md"},
    }, overrides=overrides)
    assert event["path"] == ".env"
    event = rt.normalize_hook_payload("codex", "PreToolUse", {
        "tool_name": "Bash", "tool_input": {"command": "pytest", "description": "notes"},
    }, overrides=overrides)
    assert event["command"] == "pytest"
