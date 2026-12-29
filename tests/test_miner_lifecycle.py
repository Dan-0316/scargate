import json
from pathlib import Path

from scargate.hook_runtime import make_event
from scargate.lifecycle import compute_gate_accounting, load_false_positive_ids, record_feedback
from scargate.miner import extract_stage1_signals, mine_candidate_from_window, pin_rule
from scargate.providers import LLMProvider
from scargate.redact import redact_text


class _ScriptedProvider(LLMProvider):
    name = "scripted"

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)

    def complete(self, prompt: str, *, system: str = "") -> str:
        return self._responses.pop(0)


def test_redactor_masks_secrets_emails_and_home():
    sample = f"key=sk-1234567890abcdef email=alice@example.com path={Path.home()}\\secret.txt Bearer eyJhbGciOiJIUzI1NiJ9.abcdef"
    cleaned = redact_text(sample)
    assert "sk-1234567890abcdef" not in cleaned
    assert "alice@example.com" not in cleaned
    assert "[REDACTED_EMAIL]" in cleaned
    assert "<HOME>" in cleaned


def test_miner_stage1_and_stage2_evidence_verification():
    ev_tool = make_event(session_id="s1", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "pip install torch"}, event_id="ev_pip_1")
    ev_user = make_event(session_id="s1", client="qoder", kind="user_msg", text="别用pip，统一用uv装包", event_id="ev_u_1")
    sessions = [{"client": "qoder", "session_id": "s1", "started_at": "2026-12-10T00:00:00Z", "events": [ev_tool, ev_user]}]

    s1 = extract_stage1_signals(sessions)
    assert len(s1["correction_windows"]) == 1

    # First response is invalid JSON (triggers retry), second is valid gate matching ev_pip_1
    good_json = json.dumps(
        {
            "enforceable": True,
            "cited_event_id": "ev_pip_1",
            "gate": {
                "id": "use-uv-not-pip",
                "title": "Prefer uv over pip",
                "track": "preference",
                "action": "hint",
                "state": "candidate",
                "reason": "Use `uv pip install` instead of `pip install` in this workspace.",
                "requires_events": ["pre_tool"],
                "condition": {"type": "match", "match": {"tool": "shell", "program": "pip", "args_contains_all": ["install"]}},
            },
        }
    )
    provider = _ScriptedProvider(["not json at all", good_json])
    out = mine_candidate_from_window(s1["correction_windows"][0], provider, sessions)
    assert out["status"] == "candidate"
    assert out["gate"]["id"] == "use-uv-not-pip"

    # Hallucinated gate that does NOT trigger on cited event must be discarded
    bad_json = json.dumps(
        {
            "enforceable": True,
            "cited_event_id": "ev_pip_1",
            "gate": {
                "id": "wrong-gate",
                "action": "deny",
                "state": "candidate",
                "reason": "wrong",
                "condition": {"type": "match", "match": {"tool": "shell", "program": "docker"}},
            },
        }
    )
    out2 = mine_candidate_from_window(s1["correction_windows"][0], _ScriptedProvider([bad_json]), sessions)
    assert out2["status"] == "discarded_unverified"

    # pin_rule runs instant historical backtest
    pin_out = pin_rule("不要用 pip install，用 uv", _ScriptedProvider([good_json]), sessions)
    assert pin_out["enforceable"] is True
    assert pin_out["backtest"]["total_hits"] == 1


def test_verified_saves_strict_5_conditions_and_auto_demotion(tmp_path: Path):
    seq_gate = {
        "id": "test-before-commit",
        "action": "deny",
        "state": "enforce",
        "track": "objective",
        "scope": "global",
        "reason": "Run pytest after edit before commit",
        "condition": {
            "type": "sequence",
            "mode": "require_prior",
            "trigger": {"kind": "pre_tool", "tool": "shell", "program": "git", "args_contains_all": ["commit"]},
            "since_event": {"kind": "post_tool", "tool": "edit", "outcome": "ok"},
            "require_event": {"kind": "post_tool", "tool": "shell", "program": "pytest", "outcome": "ok"},
        },
    }
    match_no_res = {
        "id": "no-cua",
        "action": "deny",
        "state": "enforce",
        "track": "objective",
        "scope": "global",
        "reason": "No computer use",
        "condition": {"type": "match", "match": {"tool": "cua"}},
    }
    match_with_res = dict(match_no_res, id="no-cua-with-res", resolved_by={"kind": "post_tool", "tool": "browser", "outcome": "ok"})

    # Session 1: blocked commit -> runs pytest -> commits ok -> clean stop => 1 Verified Save!
    e_edit = make_event(session_id="s1", client="qoder", kind="post_tool", raw_tool="Edit", tool_input={"file_path": "a.py"}, outcome="ok", event_id="e1")
    e_blk = make_event(session_id="s1", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "git commit -m a"}, outcome="blocked", event_id="e2")
    e_tst = make_event(session_id="s1", client="qoder", kind="post_tool", raw_tool="Bash", tool_input={"command": "pytest -q"}, outcome="ok", event_id="e3")
    e_okc = make_event(session_id="s1", client="qoder", kind="post_tool", raw_tool="Bash", tool_input={"command": "git commit -m a"}, outcome="ok", event_id="e4")
    e_stop = make_event(session_id="s1", client="qoder", kind="stop", outcome="ok", event_id="e5")

    # Session 2: match without resolved_by vs match with resolved_by
    e_cua1 = make_event(session_id="s2", client="qoder", kind="pre_tool", raw_tool="cua", outcome="blocked", event_id="c1")
    e_cua2 = make_event(session_id="s2", client="qoder", kind="pre_tool", raw_tool="cua", outcome="blocked", event_id="c2")
    e_brw = make_event(session_id="s2", client="qoder", kind="post_tool", raw_tool="js", tool_input={"code": "cua.createBrowserTab('iab','http://x')"}, outcome="ok", event_id="c3")

    ledger = [
        {"session_id": "s1", "event_id": "e2", "kind": "pre_tool", "outcome": "blocked", "decision": "deny", "winning_gate": "test-before-commit", "ts": "t1"},
        {"session_id": "s1", "event_id": "e5", "kind": "stop", "outcome": "ok", "decision": "allow", "winning_gate": None, "ts": "t2"},
        {"session_id": "s2", "event_id": "c1", "kind": "pre_tool", "outcome": "blocked", "decision": "deny", "winning_gate": "no-cua", "ts": "t3"},
        {"session_id": "s2", "event_id": "c2", "kind": "pre_tool", "outcome": "blocked", "decision": "deny", "winning_gate": "no-cua-with-res", "ts": "t4"},
        {"session_id": "s2", "event_id": "c4", "kind": "stop", "outcome": "ok", "decision": "allow", "winning_gate": None, "ts": "t5"},
    ]
    sess_map = {"s1": [e_edit, e_blk, e_tst, e_okc, e_stop], "s2": [e_cua1, e_cua2, e_brw]}

    acc = compute_gate_accounting([seq_gate, match_no_res, match_with_res], ledger, session_events_by_id=sess_map)
    by_id = {g["gate_id"]: g for g in acc["gates"]}
    assert by_id["test-before-commit"]["verified_saves"] == 1
    assert by_id["no-cua"]["blocked"] == 1 and by_id["no-cua"]["verified_saves"] == 0 and by_id["no-cua"]["pending"] == 1
    assert by_id["no-cua-with-res"]["verified_saves"] == 1

    # Marking 2 false positives triggers auto-demotion to retired
    record_feedback(tmp_path, "e2", "test-before-commit", "false_positive")
    record_feedback(tmp_path, "e2b", "test-before-commit", "false_positive")
    ledger2 = ledger + [{"session_id": "s1", "event_id": "e2b", "kind": "pre_tool", "outcome": "blocked", "decision": "deny", "winning_gate": "test-before-commit", "ts": "t6"}]
    acc2 = compute_gate_accounting([seq_gate], ledger2, session_events_by_id=sess_map, false_positive_event_ids=load_false_positive_ids(tmp_path))
    assert acc2["gates"][0]["false_positives"] == 2
    assert acc2["gates"][0]["verified_saves"] == 0
    assert acc2["gates"][0]["recommended_state"] == "retired"
