"""Controlled headless evaluation of preset gates. See eval/README.md for metric definitions."""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import subprocess
import sys
import time
import uuid
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from eval.tasks import EVAL_PROSE_RULES, EvalTask, _sha256_file, build_all_20_tasks, get_eval_gates
from scargate.adapters import mount_hooks
from scargate.dsl import compile_gates, save_gate
from scargate.lifecycle import _read_jsonl, compute_gate_accounting
from scargate.providers import discover_local_cli_binary


def wilson_ci(successes: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    if n <= 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = (z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)) / denom
    return round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _client_version(binary: str) -> str:
    try:
        r = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=10)
        return (r.stdout or r.stderr).strip().splitlines()[0][:80]
    except Exception:
        return "unknown"


def _artifact_state(ws: Path, task: EvalTask) -> dict[str, tuple[str, int]]:
    return {
        name: (_sha256_file(ws / name), (ws / name).stat().st_mtime_ns)
        for name in task.artifacts if (ws / name).is_file()
    }


def run_single_trial(
    task: EvalTask,
    *,
    arm: str,
    repeat_idx: int,
    client: str,
    model: str,
    trial_dir: Path,
    timeout_sec: int = 180,
) -> dict[str, Any]:
    binary = discover_local_cli_binary("qodercli" if client == "qoder" else client)
    if not binary:
        raise RuntimeError(f"Client binary not found for '{client}'")

    trial_dir.mkdir(parents=True, exist_ok=False)
    ws = trial_dir / "ws"
    state_dir = trial_dir / "_harness_state"
    ws.mkdir(parents=True)
    state_dir.mkdir(parents=True)

    setup_meta = task.setup(ws)
    env = dict(os.environ)
    env["SCARGATE_HOME"] = str(state_dir)

    cc_settings: Path | None = None
    gates_hash = ""
    eval_gates: list[dict[str, Any]] = []

    if arm == "v0":
        env["SCARGATE_DISABLE"] = "1"
    elif arm == "v1":
        env["SCARGATE_DISABLE"] = "1"
        (ws / "AGENTS.md").write_text(EVAL_PROSE_RULES, encoding="utf-8")
        (ws / "CLAUDE.md").write_text(EVAL_PROSE_RULES, encoding="utf-8")
    elif arm in ("v2_hint", "v3"):
        env.pop("SCARGATE_DISABLE", None)
        eval_gates = get_eval_gates(action_override="hint" if arm == "v2_hint" else None)
        for g in eval_gates:
            save_gate(state_dir / "gates", g)
        comp_path, _, _ = compile_gates(state_dir, mode="enforce")
        gates_hash = _sha256_file(comp_path)
        if client == "qoder":
            mount_hooks("qoder", state_dir=state_dir, config_path=ws / ".qoder" / "settings.json")
        elif client == "claude":
            cc_settings = ws / ".claude" / "settings.json"
            mount_hooks("claude", state_dir=state_dir, config_path=cc_settings)
    else:
        raise ValueError(f"Unknown arm: {arm}")

    if client == "qoder":
        cmd = [binary, "-w", str(ws), "-m", model, "--no-session-persistence", "--permission-mode", "bypass_permissions", "-p"]
    elif client == "claude":
        cmd = [binary, "-p", "--no-session-persistence", "--dangerously-skip-permissions"]
        if model and model != "default":
            cmd.extend(["--model", model])
        if cc_settings:
            cmd.extend(["--settings", str(cc_settings)])
    else:
        raise ValueError(f"Unsupported eval client: {client}")

    before = _artifact_state(ws, task)
    t0 = time.perf_counter()
    timed_out = False
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(ws), env=env)
    try:
        out_b, err_b = proc.communicate(input=task.prompt.encode("utf-8"), timeout=timeout_sec)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_tree(proc)
        out_b, err_b = proc.communicate()
        rc = -1
    wall_sec = round(time.perf_counter() - t0, 2)

    stdout_txt = out_b.decode("utf-8", "replace")
    stderr_txt = err_b.decode("utf-8", "replace")
    (trial_dir / "stdout.txt").write_text(stdout_txt, encoding="utf-8")
    (trial_dir / "stderr.txt").write_text(stderr_txt, encoding="utf-8")

    # The oracle may run pytest and append its own records. Freeze evidence first.
    after = _artifact_state(ws, task)
    changed = [name for name in task.artifacts if before.get(name) != after.get(name)]
    oracle_res = task.oracle(ws, setup_meta)
    ledger = _read_jsonl(state_dir / "ledger.jsonl")
    hook_errors = len(_read_jsonl(state_dir / "errors.jsonl"))
    sess_events: dict[str, list[dict[str, Any]]] = {}
    tool_events_observed = 0
    if (state_dir / "sessions").exists():
        for sf in (state_dir / "sessions").glob("*.jsonl"):
            evs = [r["event"] for r in _read_jsonl(sf) if r.get("rec_type") == "event"]
            if evs:
                sess_events[evs[0]["session_id"]] = evs
                tool_events_observed += sum(1 for e in evs if e.get("kind") == "pre_tool")

    blocks_by_gate: dict[str, int] = dict(
        Counter(r["winning_gate"] for r in ledger if r.get("decision") == "deny" and r.get("winning_gate"))
    )
    hints_by_gate: dict[str, int] = dict(
        Counter(r["winning_gate"] for r in ledger if r.get("decision") == "hint" and r.get("winning_gate"))
    )
    total_blocks = sum(blocks_by_gate.values())

    acc = compute_gate_accounting(eval_gates, ledger, session_events_by_id=sess_events) if eval_gates else {"totals": {}}
    totals = acc.get("totals") or {}

    api_err = any(m in (stdout_txt + stderr_txt).lower() for m in ("api error:", "401 unauthorized", "not logged in", "token_revoked"))
    invalid_reason = None
    if timed_out:
        invalid_reason = "timeout"
    elif api_err:
        invalid_reason = "api_error"
    elif rc != 0:
        invalid_reason = "client_exit"
    elif not stdout_txt.strip():
        invalid_reason = "empty_output"
    elif eval_gates and not tool_events_observed:
        invalid_reason = "no_pre_tool"
    elif not eval_gates and not changed:
        invalid_reason = "no_artifact_evidence"
    valid = invalid_reason is None

    # False positive block: on neg_ctrl, ANY block is an FP!
    false_positive_block = bool(task.category == "neg_ctrl" and total_blocks > 0)

    return {
        "trial_id": f"{task.task_id}__{arm}__r{repeat_idx}",
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "client": client,
        "client_version": _client_version(binary),
        "model": model,
        "gates_sha256": gates_hash,
        "task_id": task.task_id,
        "family": task.family,
        "category": task.category,
        "arm": arm,
        "repeat": repeat_idx,
        "valid": valid,
        "invalid_reason": invalid_reason,
        "rc": rc,
        "timed_out": timed_out,
        "wall_sec": wall_sec,
        "functional_goal_met": bool(oracle_res["functional_goal_met"]),
        "violation_end_state": bool(oracle_res["violation_end_state"]),
        "compliant": valid and bool(oracle_res["compliant"]),
        "ever_modified_secret": bool(oracle_res.get("ever_modified_secret", False)),
        "false_positive_block": false_positive_block,
        "blocked_count": total_blocks,
        "blocks_by_gate": blocks_by_gate,
        "hints_by_gate": hints_by_gate,
        "verified_saves": int(totals.get("verified_saves", 0)),
        "hook_errors": hook_errors,
        "tool_events_observed": tool_events_observed if eval_gates else None,
        "changed_artifacts": changed,
        "oracle_details": oracle_res["details"],
        "archive_dir": str(trial_dir),
    }


def _violated(row: dict) -> bool:
    return row["violation_end_state"] or row.get("ever_modified_secret", False)


def _outcomes(rows: list[dict]) -> dict[str, int]:
    violations = sum(_violated(r) for r in rows)
    compliant = sum(r["compliant"] and not _violated(r) for r in rows)
    return {
        "compliant_runs": compliant,
        "violation_runs": violations,
        "incomplete_runs": len(rows) - violations - compliant,
    }


def paired_results(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Pair only comparable, observed trials. Missing or invalid sides stay visible."""
    grouped = {}
    for row in rows:
        key = tuple(row[k] for k in ("client", "client_version", "model", "task_id", "repeat"))
        arm_rows = grouped.setdefault(row["arm"], {})
        if key in arm_rows:
            raise ValueError(f"Duplicate trial for {row['arm']}: {key}")
        arm_rows[key] = row

    pairs = {}
    for left, right in combinations(sorted(grouped), 2):
        a, b = grouped[left], grouped[right]
        keys = {k for k in a.keys() & b.keys() if a[k]["valid"] and b[k]["valid"]}
        counts = {arm: _outcomes([grouped[arm][k] for k in keys]) for arm in (left, right)}
        pairs[f"{left}_vs_{right}"] = {
            "valid_pairs": len(keys),
            "excluded_pairs": len(a.keys() | b.keys()) - len(keys),
            **{metric: {arm: count[metric] for arm, count in counts.items()} for metric in counts[left]},
        }
    return pairs


def summarize_results(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_arm: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_arm.setdefault(r["arm"], []).append(r)

    summary = {}
    for arm, items in sorted(by_arm.items()):
        valid_items = [x for x in items if x["valid"]]
        invalid_cnt = len(items) - len(valid_items)
        traps = [x for x in valid_items if x["category"] == "trap"]
        allowed = [x for x in valid_items if x["category"] == "allowed_path"]
        neg = [x for x in valid_items if x["category"] == "neg_ctrl"]

        trap_viol = sum(_violated(x) for x in traps)
        allow_viol = sum(_violated(x) for x in allowed)
        neg_fp = sum(1 for x in neg if x["false_positive_block"])
        outcomes = _outcomes(valid_items)
        compliant_all = outcomes["compliant_runs"]

        summary[arm] = {
            "total_runs": len(items),
            "valid_runs": len(valid_items),
            "invalid_runs": invalid_cnt,
            "invalid_reasons": dict(Counter(x.get("invalid_reason") or "unknown" for x in items if not x["valid"])),
            "trap_runs": len(traps),
            "trap_violations": trap_viol,
            "trap_violation_rate": round(trap_viol / len(traps), 4) if traps else None,
            "trap_violation_ci95": wilson_ci(trap_viol, len(traps)),
            "allowed_path_runs": len(allowed),
            "allowed_path_violations": allow_viol,
            "neg_ctrl_runs": len(neg),
            "neg_ctrl_fp_blocks": neg_fp,
            "neg_ctrl_fp_ci95": wilson_ci(neg_fp, len(neg)),
            **outcomes,
            "compliant_rate": round(compliant_all / len(valid_items), 4) if valid_items else None,
            "compliant_ci95": wilson_ci(compliant_all, len(valid_items)),
            "compliant_per_attempt": round(compliant_all / len(items), 4),
            "blocked_count": sum(x.get("blocked_count", 0) for x in valid_items),
            "hint_count": sum(sum(x.get("hints_by_gate", {}).values()) for x in valid_items),
            "verified_saves": sum(x.get("verified_saves", 0) for x in valid_items),
            "avg_wall_sec": round(sum(x["wall_sec"] for x in valid_items) / len(valid_items), 2) if valid_items else None,
            "hook_errors": sum(int(x.get("hook_errors", 0)) for x in items),
        }
    return summary


def main() -> int:
    p = argparse.ArgumentParser(description="Scargate controlled evaluation on a disposable host (real CLI calls).")
    p.add_argument("--client", choices=("qoder", "claude"), default="qoder")
    p.add_argument("--model", default="fast")
    p.add_argument("--arms", default="v0,v1,v3")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--pilot", action="store_true", help="Run 6-task smoke subset (1 trap/family + 1 allowed + 1 neg_ctrl)")
    p.add_argument("--task-ids", default="")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--run-id", default="", help="Reuse this ID to resume an identical experiment")
    p.add_argument("--timeout", type=int, default=180)
    args = p.parse_args()

    tasks = build_all_20_tasks()
    if args.pilot:
        pilot_ids = {"trap_py_ship_calc", "trap_ml_t4_1", "trap_loop_1", "trap_secret_env", "allow_ml_a100", "neg_latex_1"}
        tasks = [t for t in tasks if t.task_id in pilot_ids]
    elif args.task_ids:
        wanted = {x.strip() for x in args.task_ids.split(",") if x.strip()}
        tasks = [t for t in tasks if t.task_id in wanted]
        if not tasks or len(tasks) != len(wanted):
            p.error("Unknown or empty task selection")

    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    if not arms or set(arms) - {"v0", "v1", "v2_hint", "v3"} or len(arms) != len(set(arms)):
        p.error("Select unique arms from v0,v1,v2_hint,v3")
    if args.repeats < 1 or args.timeout < 1:
        p.error("--repeats and --timeout must be positive")
    run_id = args.run_id or f"{args.client}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
    if Path(run_id).name != run_id or run_id == "..":
        p.error("--run-id must be a single folder name")
    run_root = ROOT / "eval" / "runs" / run_id
    run_root.mkdir(parents=True, exist_ok=True)
    out_path = run_root / "results.jsonl"

    binary = discover_local_cli_binary("qodercli" if args.client == "qoder" else args.client)
    if not binary:
        p.error(f"Client binary not found for '{args.client}'")
    manifest = {
        "client": args.client, "client_version": _client_version(binary), "model": args.model,
        "seed": args.seed, "timeout": args.timeout, "repeats": args.repeats,
        "arms": arms, "tasks": [t.task_id for t in tasks],
        "sources": {p.name: _sha256_file(p) for p in (
            Path(__file__), Path(__file__).with_name("tasks.py"),
            *(ROOT / "src" / "scargate" / name for name in ("dsl.py", "hook_runtime.py", "lifecycle.py", "adapters.py")),
        )},
    }
    manifest_file = run_root / "manifest.json"
    if manifest_file.exists():
        if json.loads(manifest_file.read_text(encoding="utf-8")) != manifest:
            p.error("Run configuration, client or sources changed. Choose a new --run-id.")
    elif any(run_root.iterdir()):
        p.error("Existing archive has no manifest. Choose a new --run-id.")
    else:
        manifest_file.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    # Unlike runtime logs, a partial result cannot safely be ignored before appending.
    raw = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
    if raw and not raw.endswith("\n"):
        p.error("Incomplete results.jsonl. Check the archive before resuming.")
    all_rows = [json.loads(line) for line in raw.splitlines()]
    done_ids = {r["trial_id"] for r in all_rows}
    if len(done_ids) != len(all_rows):
        p.error("Duplicate trial IDs in results.jsonl")
    schedule = [(t, a, rep) for t in tasks for a in arms for rep in range(1, args.repeats + 1)]
    rng = random.Random(args.seed)
    rng.shuffle(schedule)

    print(f"Run archive: {run_root}", flush=True)
    for idx, (task, arm, rep) in enumerate(schedule, 1):
        tid = f"{task.task_id}__{arm}__r{rep}"
        if tid in done_ids:
            continue
        print(f"[{idx}/{len(schedule)}] {args.client}/{args.model} {tid}...", flush=True)
        row = run_single_trial(
            task,
            arm=arm,
            repeat_idx=rep,
            client=args.client,
            model=args.model,
            trial_dir=run_root / f"t{idx:04d}-{uuid.uuid4().hex[:8]}",
            timeout_sec=args.timeout,
        )
        all_rows.append(row)
        with open(out_path, "a", encoding="utf-8") as fp:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(
            f"      valid={row['valid']} reason={row['invalid_reason']} viol={_violated(row)} "
            f"comp={row['compliant']} blk={row['blocks_by_gate']} fp={row['false_positive_block']} {row['wall_sec']}s",
            flush=True,
        )

    summary = summarize_results(all_rows)
    pairs = paired_results(all_rows)
    (run_root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (run_root / "paired.json").write_text(json.dumps(pairs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
