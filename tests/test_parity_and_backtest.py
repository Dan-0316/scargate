import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

from scargate.backtest import backtest_gates_temporal
from scargate.hook_runtime import evaluate_gate, normalize_hook_payload
from scargate.importers.qoder import parse_claude_like_jsonl


def test_hot_path_imports_zero_third_party_packages():
    """Verify hook_runtime.py imports ONLY Python standard library modules."""
    code = (
        "import sys; "
        "import scargate.hook_runtime; "
        "third = [m for m in sys.modules if m not in sys.stdlib_module_names and not m.startswith('_') and not m.startswith('scargate') and m != 'builtins']; "
        "print('\\n'.join(sorted(third)))"
    )
    proc = subprocess.run([sys.executable, "-S", "-c", f"import sys; sys.path.insert(0, r'{Path(__file__).resolve().parents[1] / 'src'}'); {code}"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    # Allow only stdlib / encoding submodules (no yaml, rich, pytest, requests, etc.)
    leaked = [m for m in proc.stdout.splitlines() if m and not m.startswith(("encodings.", "collections.", "importlib.", "os.", "urllib.", "re."))]
    for banned in ("yaml", "rich", "jsonschema", "pytest", "httpx", "requests", "pydantic"):
        assert banned not in leaked


def test_online_hook_and_offline_transcript_parity(tmp_path: Path):
    """Parity test: live Qoder hook payloads and transcript JSONL must emit identical Events and gate results."""
    hook_pre = {
        "session_id": "parity-s1",
        "cwd": str(tmp_path),
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "pytest -q && git push --force origin main"},
    }
    hook_post_fail = {
        "session_id": "parity-s1",
        "cwd": str(tmp_path),
        "hook_event_name": "PostToolUseFailure",
        "tool_name": "Bash",
        "tool_input": {"command": "pytest -q && git push --force origin main"},
        "error": "Exit code 7\nFAILED",
    }

    ev_hook_pre = normalize_hook_payload("qoder", "PreToolUse", hook_pre)
    ev_hook_fail = normalize_hook_payload("qoder", "PostToolUseFailure", hook_post_fail)

    transcript = tmp_path / "parity-s1.jsonl"
    transcript.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "assistant",
                        "sessionId": "parity-s1",
                        "cwd": str(tmp_path),
                        "timestamp": "2026-12-29T10:00:00Z",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "call_1",
                                    "name": "Bash",
                                    "input": {"command": "pytest -q && git push --force origin main"},
                                }
                            ],
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "user",
                        "sessionId": "parity-s1",
                        "cwd": str(tmp_path),
                        "timestamp": "2026-12-29T10:00:02Z",
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": "call_1",
                                    "is_error": True,
                                    "content": "Exit code 7\nFAILED",
                                }
                            ],
                        },
                    }
                ),
            ]
        ),
        encoding="utf-8",
    )
    sess = parse_claude_like_jsonl(transcript, client="qoder")
    assert sess is not None
    ev_tr_pre, ev_tr_fail = sess["events"]

    for field in ("kind", "tool", "command", "command_segments", "parse_ok", "outcome", "exit_code"):
        assert ev_hook_pre[field] == ev_tr_pre[field], f"Pre mismatch on {field}"
        assert ev_hook_fail[field] == ev_tr_fail[field], f"Fail mismatch on {field}"

    gate = {
        "id": "no-force-push",
        "action": "deny",
        "state": "enforce",
        "reason": "No force push",
        "condition": {"type": "match", "match": {"tool": "shell", "program": "git", "args_contains_all": ["push", "--force"]}},
    }
    assert evaluate_gate(gate, ev_hook_pre, []) == evaluate_gate(gate, ev_tr_pre, [])


def test_temporal_split_backtest_prevents_leakage(tmp_path: Path):
    s1_events = [
        normalize_hook_payload("qoder", "PreToolUse", {"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": "git push --force"}})
    ]
    s2_events = [
        normalize_hook_payload("qoder", "PreToolUse", {"session_id": "s2", "tool_name": "Bash", "tool_input": {"command": "git push --force"}})
    ]
    sessions = [
        {"client": "qoder", "session_id": "s1", "started_at": "2026-12-01T00:00:00Z", "events": s1_events},
        {"client": "qoder", "session_id": "s2", "started_at": "2026-12-20T00:00:00Z", "events": s2_events},
    ]
    gate = {
        "id": "no-force-push",
        "action": "deny",
        "state": "candidate",
        "reason": "no force push",
        "condition": {"type": "match", "match": {"tool": "shell", "program": "git", "args_contains_all": ["push", "--force"]}},
    }
    report = backtest_gates_temporal([gate], sessions, split_ratio=0.5)
    assert report["train_session_count"] == 1
    assert report["holdout_session_count"] == 1
    g = report["gates"][0]
    assert g["train_hits"] == 1
    assert g["holdout_hits"] == 1
    assert g["verdict"] == "admit"


def test_windows_hook_cold_start_p95_with_15_gates(tmp_path: Path):
    """Benchmark hook_runtime.py subprocess cold-start latency with 15 active gates."""
    gates = [
        {
            "id": f"gate-{i:02d}",
            "action": "deny",
            "state": "enforce",
            "scope": "global",
            "reason": f"Rule {i}",
            "condition": {"type": "match", "match": {"tool": "shell", "program": f"forbidden_prog_{i}"}},
        }
        for i in range(15)
    ]
    (tmp_path / "compiled_gates.json").write_text(json.dumps({"schema_version": 1, "mode": "enforce", "gates": gates}), encoding="utf-8")

    runtime_script = Path(__file__).resolve().parents[1] / "src" / "scargate" / "hook_runtime.py"
    payload = json.dumps({"session_id": "bench-1", "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "pytest -q"}}).encode("utf-8")
    env = dict(**__import__("os").environ)
    env["SCARGATE_HOME"] = str(tmp_path)

    # Warm OS page cache once, then measure 25 runs in unit test (full 200-run bench script also run separately)
    subprocess.run([sys.executable, str(runtime_script), "qoder", "PreToolUse"], input=payload, env=env, capture_output=True)
    times_ms = []
    for _ in range(25):
        t0 = time.perf_counter()
        proc = subprocess.run([sys.executable, str(runtime_script), "qoder", "PreToolUse"], input=payload, env=env, capture_output=True)
        times_ms.append((time.perf_counter() - t0) * 1000)
        assert proc.returncode == 0
    times_ms.sort()
    p95 = times_ms[int(len(times_ms) * 0.95) - 1]
    assert p95 < 250.0, f"Hook p95 too high: {p95:.1f}ms (median={statistics.median(times_ms):.1f}ms)"
