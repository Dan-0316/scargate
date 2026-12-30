"""Refinement must improve real feedback without introducing new historical interventions."""

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from scargate import cli, dsl, hook_runtime as rt, lifecycle, refine, ui_server


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("SCARGATE_HOME", str(tmp_path / "state"))
    return tmp_path / "state"


def gate(**spec):
    return {"id": "guard", "state": "shadow", "action": "deny", "scope": "global", "reason": "Check",
            "condition": {"type": "match", "match": {"kind": "pre_tool", **spec}}}


def call(cmd="", *, path="", cwd="", kind="pre_tool", outcome="unknown", uid=""):
    return rt.make_event(session_id="s", client="codex", kind=kind, raw_tool="Edit" if path else "Bash",
                         tool_input={"file_path": path} if path else {"command": cmd},
                         cwd=str(cwd), outcome=outcome, tool_use_id=uid)


def review(state, sid, event, label, *, prior=(), denied=False, recovery=None, gid="guard"):
    row = dict(event, event_id=sid, decision="deny" if denied else "allow",
               session_id=sid, winning_gate=gid if denied else None, shadow_hits=[] if denied else [gid])
    if denied:
        row["outcome"] = "blocked"
    events = [*prior, row]
    if recovery:
        events.extend([recovery, dict(rt.make_event(client="codex", session_id=sid, kind="stop",
                                                    outcome="ok"), decision="allow")])
    for ev in events:
        rt._append_jsonl(str(state / "sessions" / f"{rt.session_file_key('codex', sid)}.jsonl"),
                         {"rec_type": "event", "event": dict(ev, session_id=sid)})
    rt._append_jsonl(str(state / "ledger.jsonl"), row)
    if recovery:
        rt._append_jsonl(str(state / "ledger.jsonl"), events[-1])
    if label:
        lifecycle.record_feedback(state, sid, gid, label)


def history(*events):
    return [{"client": "codex", "session_id": f"h{i}", "started_at": i, "events": [ev]}
            for i, ev in enumerate(events)]


def candidates(preview):
    options = preview["candidates"]
    assert 1 <= len(options) <= 3, preview
    for item in options:
        assert item["fp_eliminated"] > 0
        assert item["saves_lost"] == item["new_hits_outside_original"] == 0
        assert item["after"]["protected_hits"] == item["before"]["protected_hits"] > 0
        assert dsl.validate_gate(item["gate"]) == []
        assert item["field"] in item["diff"] and "@@" in item["diff"]
    return {item["strategy"]: item["gate"] for item in options}


def test_workspace_and_disjoint_cwd_and_verified_recovery(state, tmp_path):
    app, notes = tmp_path / "app", tmp_path / "notes-2026"
    app.mkdir()
    notes.mkdir()
    (app / "pyproject.toml").touch()
    rule = dict(gate(tool="shell", program="ship"), state="enforce",
                resolved_by={"kind": "post_tool", "program": "safe-release", "outcome": "ok"})
    dsl.save_gate(state / "gates", rule)
    bad, good = call("ship", cwd=notes), call("ship", cwd=app)
    review(state, "false", bad, "false_positive", denied=True)
    review(state, "saved", good, None, denied=True,
           recovery=call("safe-release", cwd=app, kind="post_tool", outcome="ok"))
    result = refine.preview_refinements(state, "guard", history(bad, good))
    choices = candidates(result)
    assert choices["workspace_types"]["applies_when"]["workspace_types"] == ["python_project"]
    assert choices["exclude_cwd_globs"]["applies_when"]["exclude_cwd_globs"] == ["*/notes*"]
    assert all(g["resolved_by"] == rule["resolved_by"] for g in choices.values())
    assert result["protected_samples"] == 1
    for option in result["candidates"]:
        assert option["before"]["train_hits"] == 1 and option["after"]["train_hits"] == 0
        assert option["before"]["holdout_hits"] == option["after"]["holdout_hits"] == 1
    # Combining new workspace presets with markers_any would be OR, expanding the scope.
    (app / "marker").touch()
    (notes / "marker").touch()
    dsl.save_gate(state / "gates", dict(rule, applies_when={"workspace_markers_any": ["marker"]}))
    assert "workspace_types" not in candidates(refine.preview_refinements(state, "guard", []))


def test_repeated_directory_uses_exact_leaf_without_positive_evidence(state):
    dsl.save_gate(state / "gates", gate(tool="shell"))
    for sid in ("first", "second"):
        review(state, sid, call("ship", cwd="/work/playground"), "false_positive")
    preview = refine.preview_refinements(state, "guard", [])
    option, = preview["candidates"]
    assert option["gate"]["applies_when"]["exclude_cwd_globs"] == ["*/playground"]
    assert option["fp_eliminated"] == 2 and not option["new_hits_outside_original"]
    assert preview["warnings"] and "No protected saves" in preview["warnings"][0]
    assert refine.apply_refinement(state, preview, [])["warnings"] == preview["warnings"]


def test_file_scope_preserves_suffix_and_exclusions(state):
    rule = gate(tool=["edit", "write"], path_globs=["*.py"], exclude_path_globs=["vendor/*"])
    dsl.save_gate(state / "gates", rule)
    good, bad = call(path="src/pay.py"), call(path="examples/demo.py")
    review(state, "bad", bad, "false_positive")
    review(state, "good", good, "true_save")
    options = candidates(refine.preview_refinements(state, "guard", history(good, bad, call(path="src/notes.md"))))
    assert options["exclude_path_globs"]["condition"]["match"]["exclude_path_globs"] == ["vendor/*", "examples/*"]
    assert options["path_globs"]["condition"]["match"]["path_globs"] == ["src/*.py"]
    for choice in options.values():
        assert rt.evaluate_gate(choice, good, [])[0] and not rt.evaluate_gate(choice, bad, [])[0]
        assert not rt.evaluate_gate(choice, call(path="src/notes.md"), [])[0]
    dsl.save_gate(state / "gates", gate(tool="edit"))
    assert "path_globs" not in candidates(refine.preview_refinements(state, "guard", []))


@pytest.mark.parametrize(("slot", "protected"), [
    ("since_event", "require_event"), ("arm_event", "release_event"), ("count_event", "reset_event"),
])
def test_only_positive_state_positions_change(state, slot, protected):
    rule = gate()
    spec = {"kind": "post_tool", "tool": "edit", "path_globs": ["*.py"]}
    cond = {"type": "count" if slot == "count_event" else "sequence",
            "trigger": {"kind": "pre_tool", "program": "ship"}, slot: spec,
            protected: {"kind": "post_tool", "program": "pytest", "outcome": "ok"}}
    if slot == "count_event":
        cond["threshold"] = 1
    if slot == "arm_event":
        cond["mode"] = "forbid_until"
    rule.update(condition=cond, resolved_by={"kind": "post_tool", "path_globs": ["*.py"]})
    dsl.save_gate(state / "gates", rule)
    for sid, path, label in [("bad", "docs/a.py", "false_positive"), ("saved", "src/b.py", "true_save")]:
        review(state, sid, call("ship"), label, prior=[call(path=path, kind="post_tool", outcome="ok")])
    preview = refine.preview_refinements(state, "guard", [])
    for candidate in candidates(preview).values():
        assert candidate["condition"][slot] != spec
        assert candidate["condition"][protected] == cond[protected]
        assert candidate["resolved_by"] == rule["resolved_by"]


@pytest.fixture
def shell_case(state):
    path = dsl.save_gate(state / "gates", gate(tool="shell", program=["deploy", "publish"]))
    bad, good = call("publish --dry-run"), call("deploy --prod")
    review(state, "bad", bad, "false_positive")
    review(state, "saved", good, "true_save")
    return path, history(bad, good)


def test_shell_program_and_exact_flag_with_deterministic_ranking(state, shell_case):
    _, sessions = shell_case
    preview = refine.preview_refinements(state, "guard", sessions)
    assert preview == refine.preview_refinements(state, "guard", sessions)
    options = candidates(preview)
    assert options["program"]["condition"]["match"]["program"] == ["deploy"]
    excluded = options["exclude_command_regex"]
    assert not rt.evaluate_gate(excluded, call("deploy --dry-run"), [])[0]
    assert rt.evaluate_gate(excluded, call("deploy --dry-runner"), [])[0]
    assert rt.evaluate_gate(excluded, call("deploy --dry-run && deploy --prod"), [])[0]
    lifecycle.record_feedback(state, "bad", "guard", "true_save")
    assert not refine.preview_refinements(state, "guard", sessions)["candidates"]


def test_same_count_shifted_intervention_is_rejected_after_preview_limit(state):
    rule = dict(gate(), condition={
        "type": "count", "trigger": {"program": "ship"}, "threshold": 1,
        "count_event": {"kind": "post_tool", "outcome": "fail"},
    })
    dsl.save_gate(state / "gates", rule)
    fail = call("ship", kind="post_tool", outcome="fail")
    bad, good = call("ship --check"), call("ship")
    review(state, "bad", bad, "false_positive", prior=[fail])
    review(state, "good", good, "true_save", prior=[fail])
    option, = refine.preview_refinements(state, "guard", [])["candidates"]
    events = [fail, good] * 25 + [fail, bad, good]
    sessions = [{"client": "codex", "session_id": "long", "events": events}]
    before = refine.backtest_gate_on_sessions(rule, sessions)
    after = refine.backtest_gate_on_sessions(option["gate"], sessions)
    assert before["total_hits"] == after["total_hits"] == 26
    assert not refine.preview_refinements(state, "guard", sessions)["candidates"]


def test_cli_preview_shadow_apply_exact_backup_and_rollback(state, shell_case, monkeypatch, capsys):
    path, sessions = shell_case
    original = path.read_bytes()
    dsl.compile_gates(state, client_modes={"codex": "enforce"})
    files = {p: p.read_bytes() for p in state.rglob("*") if p.is_file()}
    monkeypatch.setattr(cli, "load_sessions", lambda c: sessions)
    cmd = ["refine", "guard", "--clients", "codex"]
    assert cli.main(cmd) == 0
    assert "Protected saves" in capsys.readouterr().out
    assert cli.main(cmd + ["--json"]) == 0
    preview = json.loads(capsys.readouterr().out)
    candidates(preview)
    monkeypatch.setattr("builtins.input", lambda: "n")
    assert cli.main(cmd + ["--apply", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["cancelled"]
    assert files == {p: p.read_bytes() for p in state.rglob("*") if p.is_file()}
    assert cli.main(cmd + ["--apply", "--pick", "2", "-y", "--json"]) == 0
    applied = json.loads(capsys.readouterr().out)
    backup = Path(applied["backup"])
    assert backup.parent == state / "gate_history" and backup.read_bytes() == original
    assert json.loads(path.read_bytes()) == preview["candidates"][1]["gate"]
    compiled = json.loads((state / "compiled_gates.json").read_bytes())
    assert compiled["gates"][0]["state"] == "shadow" and compiled["client_modes"]["codex"] == "enforce"
    assert cli.main(cmd + ["--rollback", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "rollback"
    assert path.read_bytes() == original
    assert [e["action"] for e in lifecycle._read_jsonl(state / "refinements.jsonl")] == ["apply", "rollback"]
    with pytest.raises(ValueError):
        refine.rollback_refinement(state, "guard")


def test_audit_failure_restores_source_and_compiled_rules(state, shell_case, monkeypatch):
    path, sessions = shell_case
    original = path.read_bytes()
    compiled, _, _ = dsl.compile_gates(state, mode="enforce", max_enforce_budget=4)
    baseline = compiled.read_bytes()
    preview = refine.preview_refinements(state, "guard", sessions)

    def fail_log(filename, entry):
        assert Path(filename) == state / "refinements.jsonl"
        assert Path(entry["backup"]).read_bytes() == original
        assert path.read_bytes() != original and compiled.read_bytes() != baseline
        raise OSError("Full disk")

    monkeypatch.setattr(rt, "_append_jsonl", fail_log)
    with pytest.raises(OSError, match="Full disk"):
        refine.apply_refinement(state, preview, sessions)
    assert path.read_bytes() == original and compiled.read_bytes() == baseline
    assert not (state / "refinements.jsonl").exists()


def test_project_requires_explicit_retrust_and_keeps_global(state, tmp_path):
    project = tmp_path / "repo"
    rule = dict(gate(tool="shell"), scope="project")
    path = dsl.save_gate(project / ".scargate/gates", rule)
    dsl.save_gate(state / "gates", gate(tool="edit"))
    original = path.read_bytes()
    dsl.trust_project(state, project)
    dsl.compile_gates(state, mode="enforce")
    review(state, "bad", call("ship --help", cwd=project), "false_positive", gid="project:guard")
    review(state, "good", call("ship", cwd=project), "true_save", gid="project:guard")
    preview = refine.preview_refinements(state, "guard", [], project_dir=project)
    candidates(preview)
    result = refine.apply_refinement(state, preview, [], project_dir=project)
    assert any("scar trust" in w for w in result["warnings"])
    assert not dsl.is_project_trusted(state, project)
    assert len(rt._load_compiled_gates(str(state), str(project))[0]) == 1
    assert json.loads(path.read_bytes())["scope"] == "project"
    with pytest.raises(ValueError):
        refine.rollback_refinement(state, "guard")
    refine.rollback_refinement(state, "guard", project_dir=project)
    assert path.read_bytes() == original and dsl.is_project_trusted(state, project)
    assert len(rt._load_compiled_gates(str(state), str(project))[0]) == 2


def test_stale_preview_changed_feedback_and_untrusted_backup_rejected(state, shell_case):
    path, sessions = shell_case
    original = path.read_bytes()
    preview = refine.preview_refinements(state, "guard", sessions)
    lifecycle.record_feedback(state, "bad", "guard", "true_save")
    with pytest.raises(ValueError, match="Stale"):
        refine.apply_refinement(state, preview, sessions)
    lifecycle.record_feedback(state, "bad", "guard", "false_positive")
    preview["candidates"][0]["gate"]["state"] = "enforce"
    with pytest.raises(ValueError, match="altered"):
        refine.apply_refinement(state, preview, sessions)
    assert path.read_bytes() == original
    clean = refine.preview_refinements(state, "guard", sessions)
    result = refine.apply_refinement(state, clean, sessions)
    updated = path.read_bytes()
    path.write_bytes(updated + b" ")
    with pytest.raises(ValueError, match="later edits"):
        refine.rollback_refinement(state, "guard")
    path.write_bytes(updated)
    Path(result["backup"]).write_bytes(b"{}")
    with pytest.raises(ValueError, match="Backup content"):
        refine.rollback_refinement(state, "guard")
    assert path.read_bytes() == updated


def test_rejects_losing_every_positive_and_missing_evidence(state):
    dsl.save_gate(state / "gates", gate(tool="shell"))
    review(state, "bad", call("ship --check"), "false_positive")
    review(state, "good", call('ship --note "example --check result"'), "true_save")
    assert not refine.preview_refinements(state, "guard", [])["candidates"]
    missing = {"session_id": "missing", "client": "codex", "event_id": "lost", "shadow_hits": ["guard"]}
    rt._append_jsonl(str(state / "ledger.jsonl"), missing)
    lifecycle.record_feedback(state, "lost", "guard", "true_save")
    with pytest.raises(ValueError, match="Missing protected"):
        refine.preview_refinements(state, "guard", [])


def test_two_refinements_restore_in_reverse_order(state):
    path = dsl.save_gate(state / "gates", gate(tool="shell"))
    original = path.read_bytes()
    review(state, "good", call("ship"), "true_save")
    review(state, "first", call("ship --check"), "false_positive")
    refine.apply_refinement(state, refine.preview_refinements(state, "guard", []), [])
    first = path.read_bytes()
    review(state, "second", call("ship --help"), "false_positive")
    refine.apply_refinement(state, refine.preview_refinements(state, "guard", []), [])
    assert path.read_bytes() != first
    refine.rollback_refinement(state, "guard")
    assert path.read_bytes() == first
    refine.rollback_refinement(state, "guard")
    assert path.read_bytes() == original


def test_refine_api_auth_and_preview_binding(state, shell_case):
    path, sessions = shell_case
    ctx = ui_server.UIContext(state_dir=state, sessions=sessions)
    server = ui_server.create_ui_server(ctx)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    def post(action, authenticated=True, **body):
        headers = {"Content-Type": "application/json", "Origin": base}
        if authenticated:
            headers["X-Scargate-Token"] = ctx.token
        req = urllib.request.Request(base + "/api/action", headers=headers,
                                     data=json.dumps({"action": action, **body}).encode())
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.load(resp)

    try:
        original = path.read_bytes()
        for action in ("refine_preview", "refine_apply"):
            with pytest.raises(urllib.error.HTTPError) as err:
                post(action, authenticated=False)
            assert err.value.code == 403
        preview = post("refine_preview", gate_id="guard")
        pid = preview["preview_id"]
        for body in ({"preview_id": "invalid"}, {"preview_id": pid, "gate": {"state": "enforce"}}):
            with pytest.raises(urllib.error.HTTPError) as err:
                post("refine_apply", pick=1, **body)
            assert err.value.code == 400
        assert path.read_bytes() == original
        assert post("refine_apply", preview_id=pid, pick=1)["ok"]
        assert json.loads(path.read_bytes()) == preview["result"]["candidates"][0]["gate"]
        with pytest.raises(urllib.error.HTTPError) as err:
            post("refine_apply", preview_id=pid, pick=1)
        assert err.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
