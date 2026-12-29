"""Zero-LLM offline historical backtester sharing the exact hot-path evaluator."""

from __future__ import annotations

from typing import Any

from scargate.hook_runtime import TRI_MATCHED, TRI_UNKNOWN, evaluate_gate_tri
from scargate.redact import redact_text


def temporal_split_sessions(
    sessions: list[dict[str, Any]],
    *,
    split_ratio: float = 0.7,
    cutoff_timestamp: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Chronologically split sessions into train (T-) and holdout (T+) to prevent leakage."""
    ordered = sorted(sessions, key=lambda s: str(s.get("started_at") or ""))
    if not ordered:
        return [], [], ""
    if cutoff_timestamp:
        train = [s for s in ordered if str(s.get("started_at") or "") < cutoff_timestamp]
        holdout = [s for s in ordered if str(s.get("started_at") or "") >= cutoff_timestamp]
        return train, holdout, cutoff_timestamp

    idx = max(1, min(len(ordered) - 1, int(len(ordered) * split_ratio))) if len(ordered) > 1 else len(ordered)
    train = ordered[:idx]
    holdout = ordered[idx:]
    cutoff = str(holdout[0].get("started_at") or "") if holdout else str(ordered[-1].get("started_at") or "")
    return train, holdout, cutoff


def backtest_gate_on_sessions(
    gate: dict[str, Any],
    sessions: list[dict[str, Any]],
    *,
    max_samples: int = 20,
) -> dict[str, Any]:
    """Single-pass replay of ONE gate at $0 LLM cost with runtime-matched block simulation."""
    samples: list[dict[str, Any]] = []
    sessions_hit: set[str] = set()
    unknown_sessions: set[str] = set()
    total_hits = 0
    total_events = 0
    shell_events = 0
    unparsed_shell_events = 0
    is_deny = gate.get("action") == "deny"

    for sess in sessions:
        evs = sess.get("events") or []
        history: list[dict[str, Any]] = []
        sess_key = f"{sess.get('client')}:{sess.get('session_id')}"
        sess_saw_unknown = False
        sess_had_known = False
        for ev in evs:
            total_events += 1
            if ev.get("tool") == "shell" and ev.get("kind") == "pre_tool":
                shell_events += 1
                if not ev.get("parse_ok", True):
                    unparsed_shell_events += 1

            tri_state, detail = evaluate_gate_tri(gate, ev, history, run_probe=False)
            stored = dict(ev)
            if tri_state == TRI_UNKNOWN:
                sess_saw_unknown = True
            else:
                sess_had_known = True
            if tri_state == TRI_MATCHED:
                total_hits += 1
                sessions_hit.add(sess_key)
                # P0-4 parity: simulate blocked outcome in history so count/forbid_until match live runtime!
                if is_deny:
                    stored["outcome"] = "blocked"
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
        if sess_saw_unknown and not sess_had_known and sess_key not in sessions_hit:
            unknown_sessions.add(sess_key)

    n_sess_hit = len(sessions_hit)
    n_unknown = len(unknown_sessions)
    effective_sessions = max(len(sessions) - n_unknown, 0)
    return {
        "gate_id": gate.get("id", "unknown"),
        "total_hits": total_hits,
        "sessions_hit": n_sess_hit,
        "unknown_sessions": n_unknown,
        "effective_sessions": effective_sessions,
        "avg_hits_per_hit_session": round(total_hits / n_sess_hit, 2) if n_sess_hit else 0.0,
        "session_hit_ratio": round(n_sess_hit / effective_sessions, 4) if effective_sessions else 0.0,
        "total_sessions": len(sessions),
        "total_events": total_events,
        "shell_events": shell_events,
        "unparsed_shell_events": unparsed_shell_events,
        "unparsed_shell_rate": round(unparsed_shell_events / shell_events, 4) if shell_events else 0.0,
        "sample_hits": samples,
    }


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
    train, holdout, cutoff = temporal_split_sessions(
        sessions, split_ratio=split_ratio, cutoff_timestamp=cutoff_timestamp
    )
    results: list[dict[str, Any]] = []
    shell_total = 0
    shell_unparsed = 0

    for sess in sessions:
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
        action = gate.get("action", "hint")
        high_risk = bool(gate.get("high_risk", False))
        is_pinned = (gate.get("provenance") or {}).get("source") == "pinned"

        noisy = _is_noisy(tr, max_avg_per_session=max_avg_hits_per_session, max_session_ratio=max_session_ratio) or _is_noisy(
            ho, max_avg_per_session=max_avg_hits_per_session, max_session_ratio=max_session_ratio
        )

        if noisy:
            verdict = "reject_noisy"
        elif tr_hits == 0 and ho_hits == 0:
            verdict = "reject_zero_hit"
        elif not high_risk and not is_pinned and total_unique_sessions < 2:
            # Anti-noise recurrence gate: single-session exceptions stay in shadow, never auto-admitted!
            verdict = "one_off_shadow_only"
        elif action in ("deny", "ask") and ho_hits < 1:
            # P0-6: deny/ask rules with 0 holdout hits cannot jump straight to enforce -> shadow only
            verdict = "insufficient_holdout"
        else:
            verdict = "admit"

        results.append(
            {
                "gate_id": gate.get("id", "unknown"),
                "action": action,
                "condition_type": (gate.get("condition") or {}).get("type", "match"),
                "train_hits": tr_hits,
                "train_sessions": tr["sessions_hit"],
                "train_avg_per_session": tr["avg_hits_per_session"] if "avg_hits_per_session" in tr else tr["avg_hits_per_hit_session"],
                "holdout_hits": ho_hits,
                "holdout_sessions": ho["sessions_hit"],
                "holdout_avg_per_session": ho["avg_hits_per_hit_session"],
                "unknown_sessions": tr.get("unknown_sessions", 0) + ho.get("unknown_sessions", 0),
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
