"""Offline in-process hook latency. JSON goes to stdout, the summary table to stderr."""

from __future__ import annotations

import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from eval.tasks import get_v14_eval_gates, get_v14_eval_playbooks
from scargate.dsl import compile_gates, save_gate
from scargate.hook_runtime import (
    format_recovery_suffix, handle_hook_invocation, make_event, select_recovery_playbook, session_file_key,
)
from scargate.recovery import save_playbook

WARMUPS = 5
SAMPLES = 60
ARMS = ("gates", "gates+recovery")


def benchmark_selector(workspace: Path) -> dict:
    """Measure both pure in-memory ranking/formatting and selector+cwd marker checks transparently."""
    playbooks = get_v14_eval_playbooks()
    in_mem_playbooks = [{k: v for k, v in pb.items() if k != "applies_when"} for pb in playbooks]
    event = make_event(
        client="qoder", session_id="bench", cwd=str(workspace),
        raw_tool="Edit", tool_input={"file_path": ".env"}, kind="pre_tool",
    )

    def _measure(pbs: list[dict]) -> dict:
        times = []
        for i in range(50 + 500):
            start = time.perf_counter_ns()
            pb = select_recovery_playbook("eval-protect-env-edit", "deny", event, [], pbs)
            suffix = format_recovery_suffix(pb, "deny") if pb else ""
            elapsed_ms = (time.perf_counter_ns() - start) / 1e6
            if "[recovery:example-config]" not in suffix:
                raise RuntimeError(f"Expected example-config suffix, got {suffix!r}")
            if i >= 50:
                times.append(elapsed_ms)
        return {
            "samples": len(times),
            "p50_ms": round(statistics.median(times), 4),
            "p95_ms": round(statistics.quantiles(times, n=20, method="inclusive")[-1], 4),
        }

    return {
        "selector_pure_memory": _measure(in_mem_playbooks),
        "selector_with_cwd_check": _measure(playbooks),
    }


def _history(workspace: Path, count: int) -> bytes:
    lines = []
    for i in range(count):
        event = make_event(
            client="qoder", session_id="bench", cwd=str(workspace), history_index=i,
            raw_tool="Read", tool_input={"file_path": "config.py"},
            kind="post_tool" if i % 2 else "pre_tool", outcome="ok" if i % 2 else "unknown",
        )
        lines.append(json.dumps({"rec_type": "event", "epoch": i + 1, "event": event}) + "\n")
    return "".join(lines).encode("utf-8")


def benchmark(root: Path) -> list[dict]:
    workspace = root / "ws"
    workspace.mkdir()
    (workspace / "check_config.py").touch()
    payload = json.dumps({
        "session_id": "bench", "cwd": str(workspace), "hook_event_name": "PreToolUse",
        "tool_name": "Edit", "tool_input": {"file_path": ".env"},
    })
    session = Path("sessions") / (session_file_key("qoder", "bench") + ".jsonl")
    for arm in ARMS:
        state = root / arm
        (state / "sessions").mkdir(parents=True)
        for gate in get_v14_eval_gates():
            save_gate(state / "gates", gate)
        if arm == "gates+recovery":
            for pb in get_v14_eval_playbooks():
                save_playbook(state / "playbooks", pb)
        compile_gates(state, mode="enforce")

    rows = []
    for count in (20, 200, 2000):
        history = _history(workspace, count)
        samples = {arm: [] for arm in ARMS}
        for arm in ARMS:
            (root / arm / session).write_bytes(history)

        # Alternate order and restore identical history outside the timed region.
        for i in range(WARMUPS + SAMPLES):
            for arm in ARMS if i % 2 else reversed(ARMS):
                state = root / arm
                start = time.perf_counter_ns()
                code, _, err = handle_hook_invocation("qoder", "PreToolUse", payload, state_dir=state)
                elapsed_ms = (time.perf_counter_ns() - start) / 1e6
                guided = "[recovery:example-config]" in err
                if code != 2 or "[scargate:eval-protect-env-edit]" not in err or guided != (arm == "gates+recovery"):
                    raise RuntimeError(f"Expected a matching denial for {arm}, got {code}, {err!r}")
                if i >= WARMUPS:
                    samples[arm].append(elapsed_ms)
                with (state / session).open("r+b") as fp:
                    fp.truncate(len(history))
        for arm, times in samples.items():
            rows.append({
                "events": count, "arm": arm, "samples": len(times),
                "p50_ms": round(statistics.median(times), 3),
                "p95_ms": round(statistics.quantiles(times, n=20, method="inclusive")[-1], 3),
            })
    return rows


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix=".bench-", dir=ROOT) as tmp:
        tmp_path = Path(tmp)
        results = benchmark(tmp_path)
        selector = benchmark_selector(tmp_path / "ws")
    print(json.dumps({"end_to_end": results, **selector}))
    print("events  arm               p50 ms    p95 ms", file=sys.stderr)
    for row in results:
        print(f"{row['events']:6}  {row['arm']:<16} {row['p50_ms']:8.3f}  {row['p95_ms']:8.3f}", file=sys.stderr)
    for key in ("selector_pure_memory", "selector_with_cwd_check"):
        item = selector[key]
        print(f"{key} ({item['samples']} samples): p50={item['p50_ms']:.4f} ms  p95={item['p95_ms']:.4f} ms", file=sys.stderr)
