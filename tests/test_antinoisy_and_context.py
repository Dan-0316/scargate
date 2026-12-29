"""Tests for context-aware applicability (`applies_when`), anti-noise recurrence gating,
soft-preference archiving, preference-drift detection, and closed-loop demotion persistence."""

import json
from pathlib import Path

from scargate.backtest import backtest_gates_temporal
from scargate.dsl import compile_gates, load_gates_dir, save_gate, validate_gate
from scargate.hook_runtime import evaluate_gate, make_event
from scargate.lifecycle import apply_lifecycle_transitions, compute_gate_accounting, record_feedback
from scargate.miner import (
    archive_soft_preference,
    extract_stage1_signals,
    load_soft_preferences,
    mine_candidate_from_window,
)
from scargate.providers import LLMProvider


class _DummyProvider(LLMProvider):
    name = "dummy"

    def complete(self, prompt: str, *, system: str = "") -> str:
        raise AssertionError("Should not invoke LLM for pre-filtered one-off or vague windows!")


def test_applies_when_isolates_python_repo_vs_latex_notes_and_ml_sessions(tmp_path: Path):
    py_repo = tmp_path / "py_app"
    notes_dir = tmp_path / "course_notes"
    py_repo.mkdir()
    notes_dir.mkdir()
    (py_repo / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (notes_dir / "hw1.tex").write_text("\\documentclass{article}\n", encoding="utf-8")

    py_test_gate = {
        "id": "require-pytest-in-py-repos",
        "action": "deny",
        "state": "enforce",
        "reason": "Run pytest before commit in Python repos.",
        "applies_when": {"workspace_types": ["python_project"]},
        "condition": {
            "type": "sequence",
            "mode": "require_prior",
            "trigger": {"kind": "pre_tool", "tool": "shell", "program": "git", "args_contains_all": ["commit"]},
            "since_event": {"kind": "post_tool", "tool": "edit", "outcome": "ok"},
            "require_event": {"kind": "post_tool", "tool": "shell", "program": "pytest", "outcome": "ok"},
        },
    }
    assert validate_gate(py_test_gate) == []

    edit_py = make_event(session_id="s1", client="qoder", kind="post_tool", raw_tool="Edit", tool_input={"file_path": "a.py"}, outcome="ok", cwd=str(py_repo))
    commit_py = make_event(session_id="s1", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "git commit -m ok"}, cwd=str(py_repo))
    # In Python repo -> triggers!
    assert evaluate_gate(py_test_gate, commit_py, [edit_py])[0] is True

    edit_tex = make_event(session_id="s2", client="qoder", kind="post_tool", raw_tool="Edit", tool_input={"file_path": "hw1.tex"}, outcome="ok", cwd=str(notes_dir))
    commit_tex = make_event(session_id="s2", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "git commit -m notes"}, cwd=str(notes_dir))
    # In LaTeX notes dir (no Python markers!) -> stays 100% silent!
    assert evaluate_gate(py_test_gate, commit_tex, [edit_tex])[0] is False

    # Session-signal guard: GPU gate activates ONLY when session mentions GPU/training
    gpu_gate = {
        "id": "no-t4-train",
        "action": "deny",
        "state": "enforce",
        "reason": "Verify non-T4 GPU before training",
        "applies_when": {"session_signals_any": [{"tool": "shell", "command_regex": r"train\.py|nvidia-smi|torch"}]},
        "condition": {"type": "match", "match": {"tool": "shell", "command_regex": r"train\.py"}},
    }
    web_ev = make_event(session_id="s3", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "npm run dev"})
    ml_ev = make_event(session_id="s4", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "python train.py"})
    assert evaluate_gate(gpu_gate, web_ev, [])[0] is False
    assert evaluate_gate(gpu_gate, ml_ev, [])[0] is True


def test_cross_session_recurrence_blocks_single_session_one_off_promotion():
    ev = make_event(session_id="s1", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "pip install foo"})
    s_empty = {"client": "qoder", "session_id": "s0", "started_at": "2026-12-01", "events": []}
    s_one = {"client": "qoder", "session_id": "s1", "started_at": "2026-12-20", "events": [ev]}
    gate = {
        "id": "prefer-uv",
        "action": "hint",
        "state": "candidate",
        "reason": "Use uv",
        "condition": {"type": "match", "match": {"tool": "shell", "program": "pip"}},
    }
    # Seen in ONLY 1 session (not high_risk, not pinned) -> MUST be one_off_shadow_only!
    bt = backtest_gates_temporal([gate], [s_empty, s_one], split_ratio=0.5)
    assert bt["gates"][0]["verdict"] == "one_off_shadow_only"

    # High-risk gate (e.g. rm -rf /) IS allowed even with 1 session
    gate_hr = dict(gate, high_risk=True)
    bt_hr = backtest_gates_temporal([gate_hr], [s_empty, s_one], split_ratio=0.5)
    assert bt_hr["gates"][0]["verdict"] == "admit"


def test_miner_prefilters_temp_exception_and_vague_feedback_and_archives_soft_prefs(tmp_path: Path):
    ev_t = make_event(session_id="s1", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "pytest"})
    ev_temp = make_event(session_id="s1", client="qoder", kind="user_msg", text="这次先别跑测试，急着交")
    ev_vague = make_event(session_id="s1", client="qoder", kind="user_msg", text="重来！")
    sessions = [{"client": "qoder", "session_id": "s1", "started_at": "2026-12-10", "events": [ev_t, ev_temp, ev_vague]}]

    s1 = extract_stage1_signals(sessions)
    wins = {w["user_message"]: w for w in s1["correction_windows"]}
    # Both pre-filtered WITHOUT calling LLM!
    out_temp = mine_candidate_from_window(wins["这次先别跑测试，急着交"], _DummyProvider(), sessions)
    assert out_temp["status"] == "skipped_one_off"

    out_vague = mine_candidate_from_window(wins["重来！"], _DummyProvider(), sessions)
    assert out_vague["status"] == "soft_preference"

    # Archive & deduplicate soft preferences
    archive_soft_preference(tmp_path, "回答请用通俗大白话", reason="Style preference", session_id="s1")
    archive_soft_preference(tmp_path, "回答请用通俗大白话", reason="Style preference", session_id="s2")
    prefs = load_soft_preferences(tmp_path)
    assert len(prefs) == 1
    assert "seen 2x" in prefs[0]
    assert (tmp_path / "soft_preferences.md").exists()


def test_preference_drift_ask_approved_and_apply_lifecycle_transitions_closes_loop(tmp_path: Path):
    ask_gate = {
        "id": "ask-old-habit",
        "action": "ask",
        "state": "enforce",
        "track": "preference",
        "scope": "global",
        "reason": "Old preference",
        "condition": {"type": "match", "match": {"tool": "cua"}},
    }
    save_gate(tmp_path / "gates", ask_gate)
    compile_gates(tmp_path, mode="enforce")

    # Simulate user approving the `ask` prompt 4 times in a row (clear preference drift!)
    sess_file = tmp_path / "sessions" / "s_drift.jsonl"
    sess_file.parent.mkdir(parents=True)
    ledger_rows = []
    for i in range(4):
        e_ask = make_event(session_id="s_drift", client="qoder", kind="pre_tool", raw_tool="cua", event_id=f"a{i}")
        e_ask["decision"] = "ask"
        e_ask["winning_gate"] = "ask-old-habit"
        e_ok = make_event(session_id="s_drift", client="qoder", kind="post_tool", raw_tool="cua", outcome="ok", event_id=f"p{i}")
        with open(sess_file, "a", encoding="utf-8") as fp:
            fp.write(json.dumps({"rec_type": "event", "epoch": i * 2.0, "event": e_ask}) + "\n")
            fp.write(json.dumps({"rec_type": "event", "epoch": i * 2.0 + 1, "event": e_ok}) + "\n")
        ledger_rows.append({"session_id": "s_drift", "event_id": f"a{i}", "kind": "pre_tool", "outcome": "unknown", "decision": "ask", "winning_gate": "ask-old-habit", "signature": "cua"})

    (tmp_path / "ledger.jsonl").write_text("\n".join(json.dumps(r) for r in ledger_rows) + "\n", encoding="utf-8")

    # Close the loop: apply_lifecycle_transitions persists demotion to disk AND recompiles!
    res = apply_lifecycle_transitions(tmp_path)
    assert len(res["transitions"]) == 1
    assert res["transitions"][0]["from_state"] == "enforce"
    assert res["transitions"][0]["to_state"] == "shadow"
    assert "Preference drift" in res["transitions"][0]["reason"]

    reloaded = load_gates_dir(tmp_path / "gates", scope="global")
    assert reloaded[0]["state"] == "shadow"
    compiled = json.loads((tmp_path / "compiled_gates.json").read_text(encoding="utf-8"))
    assert compiled["gates"][0]["state"] == "shadow"
    assert (tmp_path / "demotion_log.jsonl").exists()
