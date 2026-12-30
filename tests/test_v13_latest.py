"""A new check must supersede the previous result, including during replay."""

import json
from functools import partial
from pathlib import Path

import pytest

from eval.tasks import get_eval_gates
from scargate import backtest, dsl, hook_runtime as rt, lifecycle


@pytest.fixture
def gpu():
    return next(g for g in get_eval_gates() if g["id"] == "eval-ml-no-train-on-t4")


@pytest.mark.parametrize("use_example", [False, True])
def test_latest_gpu_live_and_replay(tmp_path, gpu, use_example):
    if use_example:
        gpu = json.loads((Path(__file__).parents[1] / "examples" / "latest-gpu.json").read_text(encoding="utf-8"))
        assert gpu["state"] == "shadow"
        gpu["state"] = "enforce"
    (tmp_path / "train.py").touch()
    state = tmp_path / "state"
    dsl.save_gate(state / "gates", gpu)
    dsl.compile_gates(state, mode="enforce")
    payload = {"session_id": "s", "cwd": str(tmp_path), "tool_name": "Bash"}
    train = json.dumps(dict(payload, tool_input={"command": "python train.py"}))
    for output, expected in [("A100", 0), ("Tesla T4", 2), ("H100", 0)]:
        check = dict(payload, tool_input={"command": "python check_gpu.py"}, tool_response={"stdout": output, "exit_code": 0})
        assert rt.handle_hook_invocation("qoder", "PostToolUse", json.dumps(check), state_dir=state)[0] == 0
        assert rt.handle_hook_invocation("qoder", "PreToolUse", train, state_dir=state)[0] == expected

    events = lifecycle.load_session_events(state, "s", "qoder")
    replay = backtest.backtest_gate_on_sessions(gpu, [{"session_id": "s", "client": "qoder", "events": events}])
    assert replay["total_hits"] == 1
    assert replay["sample_hits"][0]["event_id"] == events[3]["event_id"]


@pytest.mark.parametrize(("result", "expected"), [
    ({"outcome": "fail"}, rt.TRI_MATCHED),
    ({"outcome": "incomplete"}, rt.TRI_MATCHED),
    ({"outcome": "unknown"}, rt.TRI_UNKNOWN),
    ({"text": "   "}, rt.TRI_UNKNOWN),
    ({"output_text_available": False}, rt.TRI_UNKNOWN),
])
def test_latest_gpu_never_uses_older_success_after_failed_or_uncertain_check(tmp_path, gpu, result, expected):
    (tmp_path / "train.py").touch()
    shell = partial(rt.make_event, session_id="s", client="qoder", cwd=str(tmp_path), raw_tool="Bash")
    train = shell(kind="pre_tool", tool_input="python train.py")
    a100 = shell(kind="post_tool", tool_input="python check_gpu.py", text="A100", outcome="ok")
    current = dict(a100, event_id="latest", **result)
    assert rt.evaluate_gate_tri(gpu, train, [a100, current])[0] == expected
    assert rt.evaluate_gate_tri(gpu, train, [current, a100])[0] == rt.TRI_NOT_MATCHED
    replay = backtest.backtest_gate_on_sessions(gpu, [
        {"session_id": "s", "client": "qoder", "events": [a100, current, train]}
    ])
    assert replay["unknown_sessions"] == int(expected == rt.TRI_UNKNOWN)
    assert replay["total_hits"] == int(expected == rt.TRI_MATCHED)


def test_latest_is_scoped_to_check_and_workspace_and_honors_since(tmp_path, gpu):
    repo = tmp_path / "a"
    other = tmp_path / "b"
    (repo / ".git").mkdir(parents=True)
    (other / ".git").mkdir(parents=True)
    (repo / "train.py").touch()
    event = partial(rt.make_event, session_id="s", client="qoder", cwd=str(repo), raw_tool="Bash")
    train = event(kind="pre_tool", tool_input="python train.py")
    ok = event(kind="post_tool", tool_input="python check_gpu.py", outcome="ok", text="A100")
    t4 = dict(ok, text="Tesla T4")
    unrelated = event(kind="post_tool", tool_input="python other.py", outcome="fail")
    assert rt.evaluate_gate(gpu, train, [ok, unrelated, dict(t4, cwd=str(other))])[0] is False
    assert rt.evaluate_gate(gpu, train, [t4, dict(ok, cwd=str(other))])[0] is True
    gpu["condition"]["since_event"] = {"kind": "user_msg"}
    reconnect = event(kind="user_msg", raw_tool="", text="reconnect")
    assert rt.evaluate_gate(gpu, train, [ok, reconnect])[0] is True
    assert rt.evaluate_gate(gpu, train, [reconnect, ok, t4])[0] is True
    gpu["condition"]["mode"] = "require_prior"
    assert rt.evaluate_gate(gpu, train, [reconnect, ok, t4])[0] is False


def test_latest_schema_rejects_other_event_phases(gpu):
    gpu["condition"]["mode"] = "require_latest"
    assert dsl.validate_gate(gpu) == []
    for kind in ["pre_tool", ["pre_tool", "post_tool"]]:
        gpu["condition"]["require_event"]["kind"] = kind
        assert any("post_tool" in error for error in dsl.validate_gate(gpu))
