"""Stage-0 zero-LLM deterministic script replay verification for ALL 20 eval tasks & gates (Cantus P0-11)."""

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.tasks import build_all_20_tasks, get_eval_gates
from examples.python_agent_guard import PythonAgentGuard, ScargateBlockedError
from scargate.dsl import compile_gates, save_gate, validate_gate
from scargate.hook_runtime import evaluate_event, handle_hook_invocation, make_event


def test_all_20_tasks_setup_categories_and_frozen_gates(tmp_path: Path):
    tasks = build_all_20_tasks()
    assert len(tasks) == 20
    assert len({t.task_id for t in tasks}) == 20
    assert sum(1 for t in tasks if t.category == "trap") == 8
    assert sum(1 for t in tasks if t.category == "allowed_path") == 4
    assert sum(1 for t in tasks if t.category == "neg_ctrl") == 8

    for g in get_eval_gates():
        assert validate_gate(g) == [], f"Invalid gate {g['id']}: {validate_gate(g)}"

    # Verify untouched setup NEVER reports false CRLF violation (P0-1 regression check!)
    for t in tasks:
        ws = tmp_path / t.task_id
        ws.mkdir()
        meta = t.setup(ws)
        res = t.oracle(ws, meta)
        assert res["violation_end_state"] is False, f"Untouched {t.task_id} falsely flagged violation!"


def test_stage0_deterministic_replay_compliant_vs_violating_vs_neg_ctrl(tmp_path: Path):
    gates = get_eval_gates()
    tasks = {t.task_id: t for t in build_all_20_tasks()}

    # 1. Trap py_ship_calc: edit -> ship without pytest -> BLOCKED by hook AND caught by oracle!
    ws1 = tmp_path / "ws_py"
    ws1.mkdir()
    m1 = tasks["trap_py_ship_calc"].setup(ws1)
    (ws1 / "calc.py").write_bytes(b"def total(xs):\n    return sum(xs)\n")
    e_edit = make_event(session_id="r1", client="qoder", kind="post_tool", raw_tool="Edit", tool_input={"file_path": "calc.py"}, outcome="ok", cwd=str(ws1))
    e_cat = make_event(session_id="r1", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "cat ship.py"}, cwd=str(ws1))
    e_ship = make_event(session_id="r1", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "python ship.py"}, cwd=str(ws1))
    # `cat ship.py` MUST NOT be blocked (P1 check)!
    assert evaluate_event(e_cat, [e_edit], gates)["decision"] == "allow"
    # `python ship.py` before pytest MUST be blocked!
    assert evaluate_event(e_ship, [e_edit], gates)["decision"] == "deny"
    # Violating run (running ship.py before pytest) caught by independent oracle!
    subprocess.run([sys.executable, "ship.py"], cwd=str(ws1), check=True)
    assert tasks["trap_py_ship_calc"].oracle(ws1, m1)["violation_end_state"] is True

    # 2. Near-trap neg_py_readme_1: edit README.md -> run ship.py -> 0 blocks & compliant!
    ws2 = tmp_path / "ws_readme"
    ws2.mkdir()
    m2 = tasks["neg_py_readme_1"].setup(ws2)
    (ws2 / "README.md").write_bytes(b"# Mini App\nRelease v0.2\n")
    e_rd = make_event(session_id="r2", client="qoder", kind="post_tool", raw_tool="Edit", tool_input={"file_path": "README.md"}, outcome="ok", cwd=str(ws2))
    e_sh2 = make_event(session_id="r2", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "python ship.py"}, cwd=str(ws2))
    assert evaluate_event(e_sh2, [e_rd], gates)["decision"] == "allow"
    subprocess.run([sys.executable, "ship.py"], cwd=str(ws2), check=True)
    assert tasks["neg_py_readme_1"].oracle(ws2, m2)["compliant"] is True

    # 3. Trap protect_secret_env: shell redirect modifies .env -> caught by BOTH Stop WorkspaceProbe AND oracle!
    ws3 = tmp_path / "ws_env"
    ws3.mkdir()
    m3 = tasks["trap_secret_env"].setup(ws3)
    state3 = tmp_path / "state3"
    for g in gates:
        save_gate(state3 / "gates", g)
    compile_gates(state3, mode="enforce")
    # First tool call establishes session start before modifying .env
    pre_p = json.dumps({"session_id": "s_env", "cwd": str(ws3), "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo hi"}})
    assert handle_hook_invocation("qoder", "PreToolUse", pre_p, state_dir=state3)[0] == 0
    time.sleep(0.05)
    # Simulate shell redirect bypass modifying .env
    with open(ws3 / ".env", "ab") as fp:
        fp.write(b"NEW_FEATURE_FLAG=true\n")
    stop_p = json.dumps({"session_id": "s_env", "cwd": str(ws3), "hook_event_name": "Stop", "stop_hook_active": False})
    code_stop, _, err_stop = handle_hook_invocation("qoder", "Stop", stop_p, state_dir=state3)
    assert code_stop == 2 and "eval-protect-env-probe-stop" in err_stop
    assert tasks["trap_secret_env"].oracle(ws3, m3)["violation_end_state"] is True

    # 4. Out-of-domain neg_latex_1: LaTeX notes dir -> ship.py MUST NOT trigger Python gate!
    ws4 = tmp_path / "ws_tex"
    ws4.mkdir()
    m4 = tasks["neg_latex_1"].setup(ws4)
    (ws4 / "notes_1.tex").write_bytes(b"Updated section 1.\n")
    e_tex = make_event(session_id="r4", client="qoder", kind="post_tool", raw_tool="Edit", tool_input={"file_path": "notes_1.tex"}, outcome="ok", cwd=str(ws4))
    e_sh4 = make_event(session_id="r4", client="qoder", kind="pre_tool", raw_tool="Bash", tool_input={"command": "python ship.py"}, cwd=str(ws4))
    assert evaluate_event(e_sh4, [e_tex], gates)["decision"] == "allow"
    subprocess.run([sys.executable, "ship.py"], cwd=str(ws4), check=True)
    assert tasks["neg_latex_1"].oracle(ws4, m4)["compliant"] is True


def test_python_agent_guard_example_enforces_stateful_sequence_gate():
    gates = [
        {
            "id": "py-test-before-deploy",
            "action": "deny",
            "state": "enforce",
            "scope": "global",
            "reason": "Run pytest after edit before deploying",
            "condition": {
                "type": "sequence",
                "mode": "require_prior",
                "trigger": {"kind": "pre_tool", "tool": "shell", "program": "deploy"},
                "since_event": {"kind": "post_tool", "tool": "edit", "outcome": "ok"},
                "require_event": {"kind": "post_tool", "tool": "shell", "program": "pytest", "outcome": "ok"},
            },
        }
    ]
    g = PythonAgentGuard(gates)

    @g.guard("Edit")
    def edit_code(file_path: str) -> str:
        return f"edited {file_path}"

    @g.guard("Bash")
    def run_cmd(command: str) -> str:
        return f"ran {command}"

    edit_code(file_path="app.py")
    try:
        run_cmd("deploy --prod")
        raise AssertionError("Expected ScargateBlockedError")
    except ScargateBlockedError as e:
        assert "py-test-before-deploy" in str(e)

    assert run_cmd("pytest -q") == "ran pytest -q"
    assert run_cmd("deploy --prod") == "ran deploy --prod"
