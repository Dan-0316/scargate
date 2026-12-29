"""Pure-function lifecycle state derivation, strict 5-condition Verified Saves, and sliding-window auto-demotion.

CRITICAL CONTRACT:
- Never maintain drift-prone mutable counters: all stats and Verified Saves are recomputed
  deterministically from append-only `ledger.jsonl`, `sessions/<id>.jsonl`, and `feedback.jsonl`.
- Auto-demote ONLY (gradual enforce -> shadow -> retired via sliding window); promotion to
  `enforce` ALWAYS requires explicit human confirmation.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from scargate.hook_runtime import command_signature, evaluate_gate, matches_spec, sanitize_session_id


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except json.JSONDecodeError:
            continue
    return rows


def load_session_events(state_dir: Path, session_id: str) -> list[dict[str, Any]]:
    sfile = state_dir / "sessions" / f"{sanitize_session_id(session_id)}.jsonl"
    return [r["event"] for r in _read_jsonl(sfile) if r.get("rec_type") == "event" and isinstance(r.get("event"), dict)]


def record_feedback(state_dir: Path, event_id: str, gate_id: str, label: str, note: str = "") -> None:
    """Append a user review label (`false_positive` | `true_save` | `mute`) to feedback.jsonl."""
    fb_file = state_dir / "feedback.jsonl"
    fb_file.parent.mkdir(parents=True, exist_ok=True)
    rec = {"event_id": event_id, "gate_id": gate_id, "label": label, "note": note}
    with open(fb_file, "a", encoding="utf-8") as fp:
        fp.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load_feedback_map(state_dir: Path) -> dict[tuple[str, str], str]:
    """Chronologically fold feedback so a newer `true_save` cleanly overrides an earlier `false_positive`."""
    labels: dict[tuple[str, str], str] = {}
    for r in _read_jsonl(state_dir / "feedback.jsonl"):
        gid = str(r.get("gate_id") or "")
        eid = str(r.get("event_id") or "")
        lbl = str(r.get("label") or "")
        if gid and eid and lbl:
            labels[(gid, eid)] = lbl
    return labels


def load_false_positive_ids(state_dir: Path) -> set[str]:
    """Backwards-compatible helper returning event_ids whose latest label is `false_positive`."""
    return {eid for (_, eid), lbl in load_feedback_map(state_dir).items() if lbl == "false_positive"}


def compute_gate_accounting(
    gates: list[dict[str, Any]],
    ledger_rows: list[dict[str, Any]],
    *,
    session_events_by_id: dict[str, list[dict[str, Any]]] | None = None,
    false_positive_event_ids: set[str] | None = None,
    feedback_map: dict[tuple[str, str], str] | None = None,
    state_dir: Path | None = None,
    window_size: int = 10,
    demote_fp_min: int = 2,
    demote_bypass_min: int = 3,
) -> dict[str, Any]:
    """Deterministically compute per-gate and global accounting from append-only logs.

    Verified Save requires ALL 5 strict conditions:
      1. Gate R (enforce) denied event e, or `ask` was NOT followed by user approval (`ask_approved`).
      2. After e in S, no subsequent non-self-blocked/non-self-asked event bypassed R.
      3. Deterministic recovery proof in S after e:
         - sequence/count: later matching trigger (same signature/path when applicable) succeeded (`outcome == ok`).
         - match: MUST define `resolved_by` spec and hit a later `outcome == ok` event;
           without `resolved_by`, counts ONLY as `blocked`, never as `verified_save`.
      4. Session S reached a clean `stop` event AFTER event e (r_idx + 1 onward).
      5. Latest user review for (R, e) is NOT `false_positive`.
    """
    fp_ids = false_positive_event_ids or set()
    fb = feedback_map or {}
    gates_by_id = {g["id"]: g for g in gates}
    by_session: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in ledger_rows:
        by_session[str(row.get("session_id") or "")].append(row)

    stats: dict[str, dict[str, Any]] = {
        g["id"]: {
            "gate_id": g["id"],
            "title": g.get("title") or g["id"],
            "state": g.get("state", "shadow"),
            "action": g.get("action", "hint"),
            "track": g.get("track", "objective"),
            "scope": g.get("scope", "global"),
            "blocked": 0,
            "verified_saves": 0,
            "false_positives": 0,
            "pending": 0,
            "bypasses": 0,
            "unresolved_stops": 0,
            "ask_approved": 0,
            "shadow_hits": 0,
            "hints_sent": 0,
            "suppressed_hits": 0,
            "recent_outcomes": [],
            "recommended_state": g.get("state", "shadow"),
            "demotion_reason": "",
            "timeline_examples": [],
        }
        for g in gates
    }

    for sid, s_rows in by_session.items():
        if session_events_by_id is not None:
            sess_events = session_events_by_id.get(sid) or []
        elif state_dir is not None:
            sess_events = load_session_events(state_dir, sid)
        else:
            sess_events = []

        for r_idx, row in enumerate(s_rows):
            for sh in row.get("shadow_hits") or []:
                if sh in stats:
                    stats[sh]["shadow_hits"] += 1

            decision = row.get("decision")
            gid = row.get("winning_gate")

            # Track non-winning enforce hits as suppressed_hits for visibility
            for eh in row.get("enforce_hits") or []:
                if eh in stats and eh != gid:
                    stats[eh]["suppressed_hits"] += 1

            if not gid or gid not in stats:
                continue
            if decision == "hint":
                stats[gid]["hints_sent"] += 1
                continue
            if decision not in ("deny", "ask"):
                continue

            eid = str(row.get("event_id") or "")
            ev_pos = next((i for i, ev in enumerate(sess_events) if ev.get("event_id") == eid), -1)
            orig_ev = sess_events[ev_pos] if ev_pos >= 0 else {}
            later_events = sess_events[ev_pos + 1 :] if ev_pos >= 0 else []

            # P0-8 Condition 1: distinguish `ask` user-approved vs user-rejected
            if decision == "ask":
                orig_sig = command_signature(orig_ev) if orig_ev else str(row.get("signature") or "")
                approved = False
                for lev in later_events[:2]:
                    if lev.get("kind") == "post_tool" and command_signature(lev) == orig_sig:
                        approved = True
                        break
                    if lev.get("kind") == "pre_tool":
                        break
                if approved:
                    stats[gid]["ask_approved"] += 1
                    stats[gid]["recent_outcomes"].append("ask_approved")
                    continue

            stats[gid]["blocked"] += 1

            # Condition 5: latest feedback label for (gid, eid)
            fb_label = fb.get((gid, eid))
            is_fp = (fb_label == "false_positive") or (fb_label is None and eid in fp_ids)
            if is_fp:
                stats[gid]["false_positives"] += 1
                stats[gid]["recent_outcomes"].append("fp")
                continue

            # P0-8 + Cantus Stop unresolved guard: clean `stop` MUST occur AFTER this event and NOT be `unresolved_stop`
            later_stops = [r for r in s_rows[r_idx + 1 :] if r.get("kind") == "stop"]
            has_unresolved_stop = any(
                r.get("outcome") == "unresolved_stop" and (not r.get("winning_gate") or r.get("winning_gate") == gid)
                for r in later_stops
            )
            if has_unresolved_stop:
                stats[gid]["unresolved_stops"] += 1
                stats[gid]["recent_outcomes"].append("unresolved_stop")
                continue
            clean_stop_after = any(r.get("outcome") not in ("fail", "unresolved_stop") for r in later_stops)
            if not clean_stop_after:
                stats[gid]["pending"] += 1
                stats[gid]["recent_outcomes"].append("pending")
                continue

            gate = gates_by_id[gid]
            ctype = (gate.get("condition") or {}).get("type", "match")

            # P0-8 Condition 2: skip events already denied/asked by this same gate
            bypassed = False
            history_walk = list(sess_events[: ev_pos + 1]) if ev_pos >= 0 else []
            for lev in later_events:
                self_handled = lev.get("winning_gate") == gid and lev.get("decision") in ("deny", "ask")
                if lev.get("outcome") != "blocked" and not self_handled:
                    trig, _ = evaluate_gate(gate, lev, history_walk, run_probe=False)
                    if trig:
                        bypassed = True
                        break
                history_walk.append(lev)

            if bypassed:
                stats[gid]["bypasses"] += 1
                stats[gid]["recent_outcomes"].append("bypass")
                continue

            # Condition 3: tightened deterministic recovery proof
            recovered = False
            if ctype in ("sequence", "count"):
                trigger_spec = dict((gate.get("condition") or {}).get("trigger") or {})
                trigger_spec.pop("kind", None)
                orig_sig = command_signature(orig_ev) if orig_ev else ""
                orig_path = orig_ev.get("path", "") if orig_ev else ""
                for lev in later_events:
                    if lev.get("kind") == "post_tool" and lev.get("outcome") == "ok" and matches_spec(lev, trigger_spec):
                        if ctype == "count" and orig_sig and command_signature(lev) != orig_sig:
                            continue
                        if orig_path and lev.get("path") and lev.get("path") != orig_path:
                            continue
                        recovered = True
                        break
            elif ctype == "match":
                resolved_by = gate.get("resolved_by")
                if isinstance(resolved_by, dict):
                    for lev in later_events:
                        if lev.get("outcome") == "ok" and matches_spec(lev, resolved_by):
                            recovered = True
                            break

            if recovered:
                stats[gid]["verified_saves"] += 1
                stats[gid]["recent_outcomes"].append("save")
                if len(stats[gid]["timeline_examples"]) < 5:
                    stats[gid]["timeline_examples"].append(
                        {"session_id": sid[:12], "event_id": eid, "ts": row.get("ts", ""), "signature": row.get("signature", "")}
                    )
            else:
                stats[gid]["pending"] += 1
                stats[gid]["recent_outcomes"].append("pending")

    # Sliding-window gradual auto-demotion (handles FP spikes, bypasses, AND preference drift!)
    for gid, st in stats.items():
        win = st["recent_outcomes"][-window_size:]
        win_fp = win.count("fp")
        win_bp = win.count("bypass")
        win_ask_ok = win.count("ask_approved")
        win_n = max(len(win), 1)
        if st["state"] == "enforce":
            if win_fp >= demote_fp_min and (win_fp / win_n) >= 0.5:
                st["recommended_state"] = "retired"
                st["demotion_reason"] = f"Sliding-window FP rate {win_fp}/{len(win)} >= 50%"
            elif win_fp >= demote_fp_min and (win_fp / win_n) >= 0.3:
                st["recommended_state"] = "shadow"
                st["demotion_reason"] = f"Sliding-window FP rate {win_fp}/{len(win)} >= 30% (demote to shadow)"
            elif win_bp >= demote_bypass_min and (win_bp / win_n) >= 0.5:
                st["recommended_state"] = "shadow"
                st["demotion_reason"] = f"Sliding-window bypass rate {win_bp}/{len(win)} >= 50%"
            elif win_ask_ok >= 4 and (win_ask_ok / win_n) >= 0.75:
                st["recommended_state"] = "shadow"
                st["demotion_reason"] = f"Preference drift: user approved {win_ask_ok}/{len(win)} ask prompts (>=75%)"
        elif st["state"] == "shadow":
            if win_fp >= demote_fp_min + 1 and (win_fp / win_n) >= 0.5:
                st["recommended_state"] = "retired"
                st["demotion_reason"] = f"Shadow gate repeatedly marked FP ({win_fp}/{len(win)})"

    totals = {
        "blocked": sum(s["blocked"] for s in stats.values()),
        "verified_saves": sum(s["verified_saves"] for s in stats.values()),
        "false_positives": sum(s["false_positives"] for s in stats.values()),
        "pending": sum(s["pending"] for s in stats.values()),
        "bypasses": sum(s["bypasses"] for s in stats.values()),
        "unresolved_stops": sum(s["unresolved_stops"] for s in stats.values()),
        "ask_approved": sum(s["ask_approved"] for s in stats.values()),
        "shadow_hits": sum(s["shadow_hits"] for s in stats.values()),
        "hints_sent": sum(s["hints_sent"] for s in stats.values()),
    }
    return {"totals": totals, "gates": list(stats.values())}


def apply_lifecycle_transitions(
    state_dir: Path,
    *,
    project_dir: Path | None = None,
    mode: str | None = None,
) -> dict[str, Any]:
    """Close the auto-demotion loop offline: persist recommended demotions & recompile gates.

    Strictly demotes ONLY (`enforce -> shadow`, `enforce/shadow -> retired`); never auto-promotes.
    """
    import time
    from scargate.dsl import compile_gates, load_gates_dir, save_gate

    global_gates = load_gates_dir(state_dir / "gates", scope="global")
    ledger = _read_jsonl(state_dir / "ledger.jsonl")
    fb_map = load_feedback_map(state_dir)
    accounting = compute_gate_accounting(global_gates, ledger, state_dir=state_dir, feedback_map=fb_map)

    rank = {"retired": 0, "candidate": 1, "shadow": 2, "enforce": 3}
    by_id = {g["id"]: g for g in global_gates}
    transitions: list[dict[str, Any]] = []

    for st in accounting["gates"]:
        gid = st["gate_id"]
        cur = st["state"]
        rec = st["recommended_state"]
        # Strictly demote only!
        if rec != cur and rank.get(rec, 0) < rank.get(cur, 0) and gid in by_id:
            gate = dict(by_id[gid])
            gate["state"] = rec
            gate["demotion_reason"] = st["demotion_reason"]
            save_gate(state_dir / "gates", gate)
            entry = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "gate_id": gid,
                "from_state": cur,
                "to_state": rec,
                "reason": st["demotion_reason"],
            }
            transitions.append(entry)
            log_file = state_dir / "demotion_log.jsonl"
            with open(log_file, "a", encoding="utf-8") as fp:
                fp.write(json.dumps(entry, ensure_ascii=False) + "\n")

    if transitions:
        # Preserve existing compiled mode if not explicitly provided
        cur_mode = mode
        if cur_mode is None:
            comp_file = state_dir / "compiled_gates.json"
            if comp_file.exists():
                try:
                    cur_mode = json.loads(comp_file.read_text(encoding="utf-8-sig")).get("mode", "shadow")
                except Exception:
                    cur_mode = "shadow"
            else:
                cur_mode = "shadow"
        compile_gates(state_dir, project_dir=project_dir, mode=cur_mode)

    return {"transitions": transitions, "accounting": accounting}
