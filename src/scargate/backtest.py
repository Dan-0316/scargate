"""Zero-LLM offline historical backtester sharing the exact hot-path evaluator."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from scargate.hook_runtime import (
    TRI_MATCHED,
    TRI_NOT_MATCHED,
    TRI_UNKNOWN,
    _walk_specs,
    canonicalize_client,
    check_applies_when_tri,
    check_gate_client_compatibility,
    evaluate_gate_tri,
    matches_spec_tri,
    normalized_tool_use_id,
)
from scargate.redact import redact_text

CONTROL_WARNINGS = {"reject_counterexample", "insufficient_controls"}


def _utc_seconds(value: Any) -> float:
    raw = str(value).strip()
    try:
        stamp = float(raw)
    except ValueError:
        try:
            dt = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith("Z") else raw)
        except ValueError:
            return -math.inf
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()
    if not math.isfinite(stamp):
        return -math.inf
    return stamp / 1000 if abs(stamp) >= 1e12 else stamp


def _unique_sessions(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique = {}
    for session in sessions:
        key = (canonicalize_client(session.get("client", "")), session.get("session_id"))
        unique.setdefault(key, session)
    return list(unique.values())


def temporal_split_sessions(
    sessions: list[dict[str, Any]],
    *,
    split_ratio: float = 0.7,
    cutoff_timestamp: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Chronologically split sessions into train (T-) and holdout (T+) to prevent leakage."""
    ordered = _unique_sessions(sorted(sessions, key=lambda s: _utc_seconds(s.get("started_at"))))
    if not ordered:
        return [], [], ""
    if cutoff_timestamp:
        boundary = _utc_seconds(cutoff_timestamp)
        train = [s for s in ordered if _utc_seconds(s.get("started_at")) < boundary]
        holdout = ordered[len(train):]
        return train, holdout, cutoff_timestamp

    idx = max(1, min(len(ordered) - 1, int(len(ordered) * split_ratio))) if len(ordered) > 1 else len(ordered)
    train = ordered[:idx]
    holdout = ordered[idx:]
    cutoff = str((holdout[0] if holdout else ordered[-1]).get("started_at") or "")
    return train, holdout, cutoff


def _gate_observable_on_session(gate: dict[str, Any], sess: dict[str, Any]) -> bool:
    """Check whether a session's offline transcript actually recorded the event phases `gate` needs (P1-M)."""
    obs = sess.get("observed_capabilities")
    if obs is None:
        return True
    obs_set = set(obs)
    for req in gate.get("requires_events") or []:
        if req == "post_tool_failure" and ("post_tool_failure" in obs_set or "post_tool" in obs_set):
            continue
        if req not in obs_set:
            return False
    # A missing post-tool record prevents proving recovery, not replaying the trigger.
    for sp in _walk_specs({"condition": gate.get("condition")}):
        kind = sp.get("kind")
        kinds = {kind} if isinstance(kind, str) and kind else (set(kind) if isinstance(kind, list) else set())
        if "post_tool" in kinds and "post_tool" not in obs_set:
            return False
    return True


def replay_controls(gate: dict) -> list[dict]:
    """Input-only examples that should remain possible under this gate."""
    controls = list(gate.get("must_allow") or [])
    recovery = gate.get("resolved_by") or {}
    # A successful retry can legitimately be blocked earlier by a stateful gate.
    # Only project unambiguous alternatives from stateless rules onto their inputs.
    if (
        (gate.get("condition") or {}).get("type") == "match"
        and recovery.get("kind", "post_tool") in ("post_tool", ["post_tool"])
        and recovery.get("outcome", "ok") in ("ok", ["ok"])
        and not {"text_regex", "not_text_regex", "source"}.intersection(recovery)
        and {"program", "args_contains_all", "args_contains_any", "command_regex", "args_regex", "path_globs"}.intersection(recovery)
    ):
        controls.append({k: v for k, v in recovery.items() if k not in ("kind", "outcome")})
    return controls


def needs_file_control(gate: dict) -> bool:
    """Recurrence alone cannot validate the breadth of a mined file pattern."""
    if (gate.get("provenance") or {}).get("source") != "mined" or gate.get("action") not in ("deny", "ask"):
        return False
    match = (gate.get("condition") or {}).get("match") or {}
    return any(char in pattern for pattern in match.get("path_globs", []) for char in "*?[")


def _is_control(event: dict, controls: list[dict]) -> bool:
    if event.get("kind") != "pre_tool" or not event.get("parse_ok", True):
        return False
    # One safe command or file cannot vouch for the rest of a compound invocation.
    if len(event.get("command_segments") or []) > 1:
        return False
    paths = {p for p in [event.get("path"), *(event.get("write_targets") or [])] if p}
    return len(paths) <= 1 and any(matches_spec_tri(event, spec) == TRI_MATCHED for spec in controls)


def backtest_gate_on_sessions(
    gate: dict[str, Any],
    sessions: list[dict[str, Any]],
    *,
    max_samples: int = 20,
    hit_positions: set[tuple[str, str, int]] | None = None,
) -> dict[str, Any]:
    """Single-pass replay of ONE gate at $0 LLM cost with runtime-matched block simulation."""
    samples: list[dict[str, Any]] = []
    controls = replay_controls(gate)
    control_count = conflicts = 0
    counterexamples = []
    sessions = _unique_sessions(sessions)
    n_sess_hit = n_unknown = unsupported = 0
    total_hits = 0
    total_events = 0
    shell_events = 0
    unparsed_shell_events = 0
    action = gate.get("action", "hint")
    cond = gate.get("condition") or {}
    trigger = dict(cond.get("match" if cond.get("type") == "match" else "trigger") or {})
    trigger.setdefault("kind", "pre_tool")

    for sess in sessions:
        evs = sess.get("events") or []
        client = sess.get("client") or (evs[0].get("client") if evs else "")
        if not check_gate_client_compatibility(gate, client)[0] or not _gate_observable_on_session(gate, sess):
            unsupported += 1
            n_unknown += 1
            continue
        history: list[dict[str, Any]] = []
        blocked_ids: set[str] = set()
        sess_saw_unknown = hit = False
        for position, ev in enumerate(evs):
            call_id = normalized_tool_use_id(ev)
            if call_id and ev.get("kind") == "post_tool" and call_id in blocked_ids:
                blocked_ids.remove(call_id)
                continue
            if call_id and ev.get("kind") == "pre_tool":
                blocked_ids.discard(call_id)
            total_events += 1
            if ev.get("tool") == "shell" and ev.get("kind") == "pre_tool":
                shell_events += 1
                if not ev.get("parse_ok", True):
                    unparsed_shell_events += 1

            if action == "hint" and (hit or ev.get("kind") == "stop"):
                history.append(ev)
                continue
            tri_state, detail = evaluate_gate_tri(gate, ev, history, run_probe=False)
            control = (
                bool(controls) and tri_state != TRI_UNKNOWN and _is_control(ev, controls)
                and check_applies_when_tri(gate.get("applies_when") or {}, ev, history) == TRI_MATCHED
            )
            if control:
                control_count += 1
            stored = ev
            if tri_state == TRI_UNKNOWN and matches_spec_tri(ev, trigger) != TRI_NOT_MATCHED:
                sess_saw_unknown = True
            if tri_state == TRI_MATCHED:
                if control:
                    conflicts += 1
                    if len(counterexamples) < max_samples:
                        counterexamples.append({
                            "client": client, "session_id": str(sess.get("session_id", ""))[:12],
                            "event_id": ev.get("event_id", ""), "tool": ev.get("tool", ""),
                            "preview": redact_text(ev.get("path") or ev.get("command") or "")[:160],
                        })
                total_hits += 1
                hit = True
                if hit_positions is not None:
                    # Compare every intervention, including events past the preview limit and repeated IDs.
                    hit_positions.add((canonicalize_client(client), str(sess.get("session_id", "")), position))
                if action == "deny":
                    stored = dict(ev, outcome="blocked", decision="deny", winning_gate=gate["id"])
                    if call_id and ev.get("kind") == "pre_tool":
                        blocked_ids.add(call_id)
                if len(samples) < max_samples:
                    samples.append(
                        {
                            "client": sess.get("client", ""),
                            "session_id": str(sess.get("session_id", ""))[:12],
                            "event_id": ev.get("event_id", ""),
                            "timestamp": ev.get("timestamp", ""),
                            "kind": ev.get("kind", ""),
                            "tool": ev.get("tool", ""),
                            "preview": redact_text(
                                (ev.get("command") or ev.get("path") or ev.get("text") or ev.get("args_text") or "")[:160]
                            ),
                            "detail": detail,
                        }
                    )
            history.append(stored)
        if hit:
            n_sess_hit += 1
        elif sess_saw_unknown:
            n_unknown += 1

    return _replay_stats(
        gate_id=gate.get("id", "unknown"), total_hits=total_hits, sessions_hit=n_sess_hit,
        unknown_sessions=n_unknown, unsupported_sessions=unsupported, total_sessions=len(sessions),
        total_events=total_events, shell_events=shell_events, unparsed_shell_events=unparsed_shell_events,
        sample_hits=samples, controls=control_count, conflicts=conflicts, counterexamples=counterexamples,
    )


def _replay_stats(**counts: Any) -> dict[str, Any]:
    hits = counts["sessions_hit"]
    effective = counts["total_sessions"] - counts["unknown_sessions"]
    shells = counts["shell_events"]
    return dict(
        counts, effective_sessions=effective,
        avg_hits_per_hit_session=round(counts["total_hits"] / hits, 2) if hits else 0.0,
        session_hit_ratio=round(hits / effective, 4) if effective else 0.0,
        unparsed_shell_rate=round(counts["unparsed_shell_events"] / shells, 4) if shells else 0.0,
    )


def _is_noisy(stats: dict[str, Any], *, max_avg_per_session: float, max_session_ratio: float) -> bool:
    if stats["total_hits"] == 0:
        return False
    if stats["avg_hits_per_hit_session"] > max_avg_per_session:
        return True
    eff = stats.get("effective_sessions", stats["total_sessions"])
    if eff >= 10 and stats["session_hit_ratio"] > max_session_ratio and stats["total_hits"] > 10:
        return True
    return False


def backtest_gates_temporal(
    gates: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    *,
    split_ratio: float = 0.7,
    cutoff_timestamp: str | None = None,
    max_avg_hits_per_session: float = 8.0,
    max_session_ratio: float = 0.5,
) -> dict[str, Any]:
    """Run leak-free temporal-split backtest with scale-aware train+holdout noise gating (P0-6)."""
    split = temporal_split_sessions(sessions, split_ratio=split_ratio, cutoff_timestamp=cutoff_timestamp)
    return backtest_split(
        gates, *split, max_avg_hits_per_session=max_avg_hits_per_session, max_session_ratio=max_session_ratio
    )


def backtest_split(
    gates: list[dict[str, Any]],
    train: list[dict[str, Any]],
    holdout: list[dict[str, Any]],
    cutoff: str,
    *,
    max_avg_hits_per_session: float = 8.0,
    max_session_ratio: float = 0.5,
) -> dict[str, Any]:
    """Evaluate exactly the partitions frozen before candidate generation."""
    results: list[dict[str, Any]] = []
    shell_total = 0
    shell_unparsed = 0

    for sess in train + holdout:
        for ev in sess.get("events") or []:
            if ev.get("tool") == "shell" and ev.get("kind") == "pre_tool":
                shell_total += 1
                if not ev.get("parse_ok", True):
                    shell_unparsed += 1

    for gate in gates:
        tr = backtest_gate_on_sessions(gate, train, max_samples=10)
        ho = backtest_gate_on_sessions(gate, holdout, max_samples=15)

        tr_hits = tr["total_hits"]
        ho_hits = ho["total_hits"]
        total_unique_sessions = tr["sessions_hit"] + ho["sessions_hit"]
        # Pin previews need the original aggregate metrics without replaying both partitions twice.
        overall = _replay_stats(
            gate_id=tr["gate_id"], total_hits=tr_hits + ho_hits, sessions_hit=total_unique_sessions,
            unknown_sessions=tr["unknown_sessions"] + ho["unknown_sessions"],
            unsupported_sessions=tr["unsupported_sessions"] + ho["unsupported_sessions"],
            total_sessions=tr["total_sessions"] + ho["total_sessions"],
            total_events=tr["total_events"] + ho["total_events"],
            shell_events=tr["shell_events"] + ho["shell_events"],
            unparsed_shell_events=tr["unparsed_shell_events"] + ho["unparsed_shell_events"],
            controls=tr["controls"] + ho["controls"], conflicts=tr["conflicts"] + ho["conflicts"],
            counterexamples=(tr["counterexamples"] + ho["counterexamples"])[:10],
        )
        action = gate.get("action", "hint")
        high_risk = bool(gate.get("high_risk", False))
        is_pinned = (gate.get("provenance") or {}).get("source") == "pinned"

        noisy = _is_noisy(tr, max_avg_per_session=max_avg_hits_per_session, max_session_ratio=max_session_ratio) or _is_noisy(
            ho, max_avg_per_session=max_avg_hits_per_session, max_session_ratio=max_session_ratio
        )

        if overall["conflicts"]:
            verdict = "reject_counterexample"
        elif noisy:
            verdict = "reject_noisy"
        elif tr_hits == 0 and ho_hits == 0:
            verdict = "insufficient_evidence" if tr["unknown_sessions"] + ho["unknown_sessions"] else "reject_zero_hit"
        elif not high_risk and not is_pinned and total_unique_sessions < 2:
            # Anti-noise recurrence gate: single-session exceptions stay in shadow, never auto-admitted!
            verdict = "one_off_shadow_only"
        elif action in ("deny", "ask") and ho_hits < 1:
            # P0-6: deny/ask rules with 0 holdout hits cannot jump straight to enforce -> shadow only
            verdict = "insufficient_holdout"
        elif needs_file_control(gate) and not ho["controls"]:
            verdict = "insufficient_controls"
        else:
            verdict = "admit"

        results.append(
            {
                "gate_id": gate.get("id", "unknown"),
                "action": action,
                "condition_type": (gate.get("condition") or {}).get("type", "match"),
                "train_hits": tr_hits,
                "train_controls": tr["controls"],
                "train_conflicts": tr["conflicts"],
                "holdout_controls": ho["controls"],
                "holdout_conflicts": ho["conflicts"],
                "counterexamples": overall["counterexamples"],
                "train_sessions": tr["sessions_hit"],
                "train_avg_per_session": tr["avg_hits_per_hit_session"],
                "holdout_hits": ho_hits,
                "holdout_sessions": ho["sessions_hit"],
                "holdout_avg_per_session": ho["avg_hits_per_hit_session"],
                "unknown_sessions": overall["unknown_sessions"],
                "unsupported_sessions": overall["unsupported_sessions"],
                "overall": overall,
                "total_unique_sessions": total_unique_sessions,
                "verdict": verdict,
                "holdout_samples": ho["sample_hits"],
                "train_samples": tr["sample_hits"],
            }
        )

    return {
        "cutoff_timestamp": cutoff,
        "train_session_count": len(train),
        "holdout_session_count": len(holdout),
        "shell_events": shell_total,
        "unparsed_shell_events": shell_unparsed,
        "unparsed_shell_rate": round(shell_unparsed / shell_total, 4) if shell_total else 0.0,
        "gates": results,
    }
