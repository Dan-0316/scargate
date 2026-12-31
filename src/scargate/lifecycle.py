"""Pure-function lifecycle state derivation, strict 5-condition Verified Saves, and sliding-window auto-demotion.

CRITICAL CONTRACT:
- Never maintain drift-prone mutable counters: all stats and Verified Saves are recomputed
  deterministically from append-only `ledger.jsonl`, `sessions/<id>.jsonl`, and `feedback.jsonl`.
- Auto-demote ONLY (gradual enforce -> shadow -> retired via sliding window); promotion to
  `enforce` ALWAYS requires explicit human confirmation.
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from scargate.hook_runtime import (
    CLIENT_CAPABILITIES,
    USER_REJECTION_MARKERS,
    TRI_MATCHED,
    TRI_NOT_MATCHED,
    TRI_UNKNOWN,
    canonicalize_client,
    evaluate_gate_tri,
    gate_snapshot_sha256,
    matches_spec,
    matches_spec_tri,
    normalized_tool_use_id,
    playbook_snapshot_sha256,
    sanitize_session_id,
    session_file_key,
    wilson_ci,
)
from scargate.redact import redact_text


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


def load_session_events(state_dir: Path, session_id: str, client: str = "") -> list[dict[str, Any]]:
    """Read legacy sessions first, filtering collisions by the original ID and client."""
    clients = [canonicalize_client(client)] if client else CLIENT_CAPABILITIES
    keys = [sanitize_session_id(session_id), *(session_file_key(c, session_id) for c in clients)]
    events = []
    for key in keys:
        for row in _read_jsonl(state_dir / "sessions" / f"{key}.jsonl"):
            ev = row.get("event")
            if row.get("rec_type") != "event" or not isinstance(ev, dict):
                continue
            if ev.get("session_id", session_id) != session_id:
                continue
            if client and ev.get("client") and canonicalize_client(ev["client"]) not in clients:
                continue
            events.append(ev)
    return events


def record_feedback(state_dir: Path, event_id: str, gate_id: str, label: str, note: str = "") -> None:
    """Append a gate review or an `unhelpful` playbook label to feedback.jsonl."""
    fb_file = state_dir / "feedback.jsonl"
    fb_file.parent.mkdir(parents=True, exist_ok=True)
    rec = {"event_id": event_id, "gate_id": gate_id, "label": label, "note": note}
    with open(fb_file, "a", encoding="utf-8") as fp:
        fp.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load_feedback_map(state_dir: Path) -> dict[tuple[str, str], str]:
    """Chronologically fold gate review feedback (`false_positive` | `true_save` | `mute`)."""
    labels: dict[tuple[str, str], str] = {}
    for r in _read_jsonl(state_dir / "feedback.jsonl"):
        gid = str(r.get("gate_id") or "")
        eid = str(r.get("event_id") or "")
        lbl = str(r.get("label") or "")
        if gid and eid and lbl in ("false_positive", "true_save", "mute"):
            labels[(gid, eid)] = lbl
    return labels


def load_playbook_feedback_map(state_dir: Path) -> dict[tuple[str, str], str]:
    """Chronologically fold playbook-specific feedback (`unhelpful` | `helpful`) independently from gate reviews."""
    labels: dict[tuple[str, str], str] = {}
    for r in _read_jsonl(state_dir / "feedback.jsonl"):
        gid = str(r.get("gate_id") or "")
        eid = str(r.get("event_id") or "")
        lbl = str(r.get("label") or "")
        if gid and eid and lbl in ("unhelpful", "helpful"):
            labels[(gid, eid)] = lbl
    return labels


def load_false_positive_ids(state_dir: Path) -> set[str]:
    """Backwards-compatible helper returning event_ids whose latest label is `false_positive`."""
    return {eid for (_, eid), lbl in load_feedback_map(state_dir).items() if lbl == "false_positive"}


def _same_target(before: dict, after: dict) -> bool:
    """Require the same operation. Changes to the command need explicit recovery evidence."""
    if before.get("tool") != after.get("tool") or before.get("cwd") != after.get("cwd"):
        return False
    if before.get("path") != after.get("path") or before.get("write_targets") != after.get("write_targets"):
        return False
    if before.get("tool") == "shell":
        segments = before.get("command_segments")
        return bool(segments) and segments == after.get("command_segments") and (
            before.get("command_connectors", []) == after.get("command_connectors", [])
        )
    return bool(before.get("path")) or before.get("args_text") == after.get("args_text")


def _successful_post(event: dict) -> bool:
    if event.get("kind") != "post_tool" or event.get("outcome") != "ok":
        return False
    message = (event.get("error_text") or event.get("text") or "").lower()
    return (
        event.get("exit_code") in (None, 0)
        and not str(event.get("tool_use_id", "")).startswith("fail:")
        and not any(marker in message for marker in USER_REJECTION_MARKERS)
    )


def _approval_event(original: dict, following: list[dict]) -> dict | None:
    call_id = normalized_tool_use_id(original)
    if call_id:
        for event in following:
            if normalized_tool_use_id(event) != call_id:
                continue
            if event.get("kind") == "pre_tool":
                return None  # Reused ID, no unambiguous result for the original request.
            if event.get("kind") == "post_tool":
                if event.get("approval_decision") == "approved":
                    return event
                return event if _successful_post(event) else None
    # Legacy clients without IDs can only prove an adjacent, identical operation.
    if not following or (call_id and normalized_tool_use_id(following[0])):
        return None
    first = following[0]
    return first if _successful_post(first) and _same_target(original, first) else None


def _recovery_event(gate: dict, original: dict, following: list[dict], used: set[str]) -> dict | None:
    condition = gate.get("condition") or {}
    retry = condition.get("type") in ("sequence", "count")
    trigger = dict(condition.get("trigger") or {}, kind="post_tool", outcome="ok")
    resolved_by = gate.get("resolved_by")
    for event in following:
        eid = event.get("event_id")
        if not eid or eid in used or not _successful_post(event):
            continue
        if resolved_by and matches_spec(event, resolved_by):
            return event
        if retry and _same_target(original, event) and matches_spec(event, trigger):
            return event
    return None


def _event_summary(event: dict | None) -> dict | None:
    """Never return raw prompts, command arguments, patch bodies, stdout or feedback notes."""
    if not event:
        return None
    paths = event.get("write_targets") or [event.get("path", "")]
    preview = ", ".join(p.rsplit("/", 1)[-1] for p in paths[:4] if p)
    if event.get("tool") == "shell":
        programs = [s[0].replace("\\", "/").rsplit("/", 1)[-1] for s in event.get("command_segments", []) if s]
        preview = " ".join(filter(None, [" / ".join(programs[:4]), preview]))
    return {
        "event_id": event.get("event_id"), "kind": event.get("kind"), "tool": event.get("tool"),
        "ts": event.get("timestamp") or event.get("ts"), "outcome": event.get("outcome"),
        "preview": " ".join(redact_text(preview).split())[:160],
    }


def _turn_after(events: list[dict], pos: int, rows: list[tuple[int, dict]], row_pos: int) -> tuple[list[dict], dict]:
    # Ledger-only stops exist in older sessions. A denied Stop permits a continuation.
    stop = {}
    for i in range(row_pos + 1, len(rows)):
        candidate = rows[i][1]
        if candidate.get("kind") == "user_msg":
            break
        if candidate.get("kind") == "stop":
            stop = candidate
            if stop.get("decision") != "deny" and stop.get("outcome") != "blocked":
                break
    following = []
    if pos >= 0:
        for i in range(pos + 1, len(events)):
            ev = events[i]
            if ev.get("kind") == "user_msg":
                stop = {}
                break
            if ev.get("kind") == "stop" and ev.get("outcome") != "blocked" and ev.get("decision") != "deny":
                if ev.get("event_id") != stop.get("event_id"):
                    stop = {}
                break
            following.append(ev)
    return following, stop


def _intervention_evidence(
    gate: dict, row: dict, original: dict, preceding: list[dict], following: list[dict], stop: dict,
    used: set[str], feedback: str | None, *, shadow: bool, playbook_feedback: str | None = None,
) -> dict:
    gid, eid = gate["id"], row.get("event_id")
    source, digest = "legacy_current", None
    if "gate_snapshots" in row:
        snapshots = row["gate_snapshots"]
        entry = snapshots.get(gid) if isinstance(snapshots, dict) else None
        saved = entry.get("gate") if isinstance(entry, dict) else None
        if (isinstance(saved, dict) and saved.get("id") == gid
                and isinstance(saved.get("condition"), dict) and gate_snapshot_sha256(saved) == entry.get("sha256")):
            gate, source, digest = saved, "snapshot", entry["sha256"]
        else:
            # Never silently substitute today's rule for a damaged historical snapshot.
            source = "invalid_snapshot"
    decision = row.get("decision")
    # A shadow hit on the same event never delivered the winning gate's advice.
    guided = not shadow and decision in ("deny", "ask") and (
        row.get("recovery_source") == "playbook_guided" or bool(row.get("playbook_id"))
    )
    pb_id = row.get("playbook_id") if guided else None
    snapshot = row.get("playbook_snapshot")
    pb_digest = None
    if (pb_id and isinstance(snapshot, dict) and snapshot.get("id") == pb_id
            and playbook_snapshot_sha256(snapshot) == row.get("playbook_sha256")):
        pb_digest = row["playbook_sha256"]
    approval = _approval_event(original, following) if decision == "ask" and not shadow else None
    blocked = not shadow and decision in ("deny", "ask") and approval is None
    clean = stop.get("decision") == "allow" and stop.get("outcome") == "ok"
    is_fp = feedback == "false_positive"
    bypass = recovery = prerequisite = uncertain = None
    condition = gate.get("condition") or {}
    prior = preceding[-2] if len(preceding) >= 2 and preceding[-2].get("kind") != "stop" else None
    if blocked and original and source != "invalid_snapshot":
        trigger = dict(condition.get("match" if condition.get("type") == "match" else "trigger") or {})
        trigger.setdefault("kind", "pre_tool")
        for ev in following:
            handled = ev.get("winning_gate") == gid and ev.get("decision") in ("deny", "ask")
            if ev.get("outcome") != "blocked" and not handled:
                state, _ = evaluate_gate_tri(gate, ev, preceding, run_probe=False)
                if state == TRI_MATCHED:
                    bypass = ev
                    break
                if state == TRI_UNKNOWN and matches_spec_tri(ev, trigger) != TRI_NOT_MATCHED:
                    uncertain = ev
            preceding.append(ev)
        recovery = _recovery_event(gate, original, following, used)
        required = condition.get("require_event") or condition.get("release_event")
        if required:
            for ev in following:
                if ev is recovery:
                    break
                if matches_spec(ev, required):
                    prerequisite = ev

    if shadow:
        verdict = "shadow_hit"
    elif decision == "hint":
        verdict = "hint_sent"
    elif approval:
        verdict = "ask_approved"
    elif is_fp:
        verdict = "false_positive"
    elif stop.get("outcome") == "unresolved_stop" and stop.get("winning_gate") in (None, gid):
        verdict = "unresolved_stop"
    elif not clean:
        verdict = "pending"
    elif bypass:
        verdict = "bypass"
    elif not recovery or uncertain:
        verdict = "pending"
    else:
        verdict = "verified_save"
        used.add(recovery["event_id"])

    checks = []

    def check(key: str, passed: bool | None, detail: str, ev: dict | None = None) -> None:
        checks.append({"key": key, "passed": passed, "detail": detail, "event_id": ev.get("event_id") if ev else None})

    if approval:
        if approval.get("outcome") == "ok":
            check("blocked", False, "确认后工具已成功执行", approval)
        else:
            check("blocked", False, "用户已批准放行（工具后续执行未成功）", approval)
    elif blocked:
        check("blocked", True, "门禁拒绝执行" if decision == "deny" else "请求确认后未见批准执行", row)
    else:
        check("blocked", False, "影子命中，本门禁未拦截" if shadow else "仅发送提醒", row)
    if bypass:
        check("no_bypass", False, "同轮另一次违规操作未被拦下", bypass)
    elif uncertain or not (blocked and original and clean) or source == "invalid_snapshot":
        check("no_bypass", None, "没有足够证据核验整轮操作", uncertain)
    else:
        check("no_bypass", True, "同轮未发现绕过")
    if recovery:
        check("recovery", True, "找到成功恢复事件", recovery)
    elif not blocked or not original or not stop or source == "invalid_snapshot":
        check("recovery", None, "尚无法核验恢复")
    elif condition.get("type") == "match" and not gate.get("resolved_by"):
        check("recovery", False, "匹配规则未声明 resolved_by")
    else:
        check("recovery", False, "未找到可独立记功的成功恢复事件")
    if blocked and stop:
        check("clean_stop", clean, "同轮正常结束" if clean else "同轮未正常结束", stop)
    else:
        check("clean_stop", None, "未核验同轮收尾")
    check("not_false_positive", not is_fp, "用户标记为误拦" if is_fp else "未被标记为误拦", row)
    return {
        "event_id": eid, "gate_id": gid, "client": row.get("client") or original.get("client", ""),
        "gate_source": source, "gate_sha256": digest,
        "playbook_id": pb_id, "playbook_sha256": pb_digest,
        "playbook_source": "snapshot" if pb_digest else "none",
        "playbook_feedback": playbook_feedback if guided else None,
        "recovery_source": "playbook_guided" if guided else "organic",
        "session_id": row.get("session_id", ""), "ts": row.get("ts") or original.get("timestamp", ""),
        "user_confirmed": feedback == "true_save",
        "decision": decision, "verdict": verdict, "feedback": feedback, "checks": checks,
        "events": {
            "intervention": _event_summary(original or row), "prior": _event_summary(prior),
            "prerequisite": _event_summary(prerequisite),
            "recovery": _event_summary(recovery), "stop": _event_summary(stop),
            "approval": _event_summary(approval), "bypass": _event_summary(bypass),
        },
    }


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
      2. No subsequent bypass in the same turn.
      3. A unique successful recovery before Stop, either explicitly resolved_by or
         a successful retry of the same target for sequence/count.
      4. The turn ended in an allowed, successful Stop.
      5. Latest user review for (R, e) is NOT `false_positive`.
    """
    fp_ids = false_positive_event_ids or set()
    fb = feedback_map
    if fb is None:
        fb = load_feedback_map(state_dir) if state_dir is not None else {}
    pb_fb = load_playbook_feedback_map(state_dir) if state_dir is not None else {}
    gates_by_id = {g["id"]: g for g in gates}
    by_session: dict[tuple[str, str], list[tuple[int, dict]]] = defaultdict(list)
    by_row: list[list[dict]] = []
    for index, row in enumerate(ledger_rows):
        # As in explain_event, a snapshot can prove a recovery after its gate is gone.
        winner = row.get("winning_gate")
        if winner and row.get("playbook_id") and "gate_snapshots" in row:
            gates_by_id.setdefault(winner, {"id": winner})
        key = (str(row.get("session_id") or ""), str(row.get("client") or ""))
        by_session[key].append((index, row))
        by_row.append([])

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
            "user_confirmed_saves": 0,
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

    for (sid, client), s_rows in by_session.items():
        if session_events_by_id is not None:
            sess_events = [
                ev for ev in session_events_by_id.get(sid, [])
                if not client or not ev.get("client") or ev["client"] == client
            ]
        elif state_dir is not None:
            sess_events = load_session_events(state_dir, sid, client)
        else:
            sess_events = []

        positions = {ev["event_id"]: i for i, ev in enumerate(sess_events) if ev.get("event_id")}
        used_recovery_ids: dict[str, set[str]] = defaultdict(set)
        for r_idx, (ledger_idx, row) in enumerate(s_rows):
            eid = str(row.get("event_id") or "")
            winner = row.get("winning_gate")
            for gid in row.get("enforce_hits") or []:
                if gid in stats and gid != winner:
                    stats[gid]["suppressed_hits"] += 1

            hits = {gid: True for gid in row.get("shadow_hits") or [] if gid in stats}
            if winner in gates_by_id and row.get("decision") in ("deny", "ask", "hint"):
                hits[winner] = False
            if not hits:
                continue
            pos = positions.get(eid, -1)
            original = sess_events[pos] if pos >= 0 else {}
            for gid, shadow in hits.items():
                if "gate_snapshots" not in row and "condition" not in gates_by_id[gid]:
                    # A newer snapshot for the same ID cannot supply a missing legacy rule.
                    continue
                feedback = fb.get((gid, eid))
                if feedback is None and eid in fp_ids:
                    feedback = "false_positive"
                if shadow or row.get("decision") == "hint":
                    following, stop = [], {}
                    preceding = sess_events[max(0, pos - 1):pos + 1]
                else:
                    following, stop = _turn_after(sess_events, pos, s_rows, r_idx)
                    preceding = sess_events[:pos + 1]
                by_row[ledger_idx].append(_intervention_evidence(
                    gates_by_id[gid], row, original, preceding, following, stop,
                    used_recovery_ids[gid], feedback, shadow=shadow,
                    playbook_feedback=pb_fb.get((gid, eid)),
                ))

    # Fold the very same records exposed by explain, in global ledger order.
    evidence_records = []
    archived_guided_records = []
    confirmed = set()
    outcomes = {
        "verified_save": ("verified_saves", "save"),
        "false_positive": ("false_positives", "fp"),
        "bypass": ("bypasses", "bypass"),
        "unresolved_stop": ("unresolved_stops", "unresolved_stop"),
        "pending": ("pending", "pending"),
        "ask_approved": ("ask_approved", "ask_approved"),
    }
    for row, records in zip(ledger_rows, by_row):
        for record in records:
            gid, eid = record["gate_id"], record["event_id"]
            if gid not in stats:
                # Keep archived evidence out of current gate reports and refinement.
                if record["recovery_source"] == "playbook_guided":
                    archived_guided_records.append(record)
                continue
            evidence_records.append(record)
            st = stats[gid]
            verdict, feedback = record["verdict"], record["feedback"]
            if record["user_confirmed"] and (gid, eid) not in confirmed:
                confirmed.add((gid, eid))
                st["user_confirmed_saves"] += 1
            if verdict == "shadow_hit":
                st["shadow_hits"] += 1
                if feedback == "false_positive":
                    st["false_positives"] += 1
                    st["recent_outcomes"].append("fp")
                elif feedback == "true_save":
                    st["recent_outcomes"].append("shadow_ok")
                continue
            if verdict == "hint_sent":
                st["hints_sent"] += 1
                continue
            if verdict != "ask_approved":
                st["blocked"] += 1
            counter, label = outcomes[verdict]
            st[counter] += 1
            st["recent_outcomes"].append(label)
            if verdict == "verified_save" and len(st["timeline_examples"]) < 5:
                events = record["events"]
                st["timeline_examples"].append({
                    "session_id": record["session_id"][:12], "event_id": eid, "ts": record["ts"],
                    "signature": row.get("signature", ""), "recovery_event_id": events["recovery"]["event_id"],
                    "stop_event_id": events["stop"]["event_id"],
                })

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
        "user_confirmed_saves": sum(s["user_confirmed_saves"] for s in stats.values()),
        "false_positives": sum(s["false_positives"] for s in stats.values()),
        "pending": sum(s["pending"] for s in stats.values()),
        "bypasses": sum(s["bypasses"] for s in stats.values()),
        "unresolved_stops": sum(s["unresolved_stops"] for s in stats.values()),
        "ask_approved": sum(s["ask_approved"] for s in stats.values()),
        "shadow_hits": sum(s["shadow_hits"] for s in stats.values()),
        "hints_sent": sum(s["hints_sent"] for s in stats.values()),
    }
    return {
        "totals": totals, "gates": list(stats.values()), "evidence_records": evidence_records,
        "archived_guided_records": archived_guided_records,
    }


def _nearest_trusted_project(cwd: str, trusted_roots: set[str]) -> str:
    import os

    if not cwd or not trusted_roots:
        return ""
    cur = os.path.normcase(os.path.abspath(cwd))
    while cur not in trusted_roots:
        parent = os.path.dirname(cur)
        if parent == cur:
            return ""
        cur = parent
    return cur


def compute_playbook_accounting(
    playbooks: list[dict], ledger_rows: list[dict], gate_accounting: dict, *,
    feedback_map: dict[tuple[str, str], str] | None = None,
    playbook_feedback_map: dict[tuple[str, str], str] | None = None,
    window_size: int = 10,
    state_dir: Path | None = None,
    project_dir: Path | None = None,
) -> dict[str, Any]:
    """Join guided interventions to gate verdicts in ledger order, counting each outcome once."""
    import os

    if not playbooks:
        return {"playbooks": []}
    records = {
        (r["gate_id"], r["event_id"]): r
        for key in ("evidence_records", "archived_guided_records")
        for r in gate_accounting.get(key, [])
    }
    pb_fb = playbook_feedback_map
    if pb_fb is None and state_dir is not None:
        pb_fb = load_playbook_feedback_map(state_dir)
    trusted_roots: set[str] = set()
    if state_dir is not None:
        trust_file = state_dir / "trusted_projects.json"
        if trust_file.is_file():
            try:
                loaded = json.loads(trust_file.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    trusted_roots = {os.path.normcase(os.path.abspath(k)) for k in loaded}
            except (OSError, ValueError):
                pass
    stats = {
        pb["id"]: {
            "playbook_id": pb["id"], "title": pb.get("title", pb["id"]),
            "scope": pb.get("scope", "global"), "state": pb.get("state", "candidate"),
            "shown_count": 0, "guided_verified_saves": 0, "guided_pending_or_incomplete": 0,
            "guided_bypasses": 0, "unhelpful_count": 0, "verified_recoveries": 0,
            "failed_recoveries": 0, "recommended_state": pb.get("state", "candidate"),
            "demotion_reason": "",
        }
        for pb in playbooks
    }
    windows = defaultdict(lambda: deque(maxlen=window_size))
    project = project_dir.resolve() if project_dir else None
    project_norm = os.path.normcase(os.path.abspath(str(project))) if project else ""
    for row in ledger_rows:
        pid = row.get("playbook_id")
        if (pid not in stats or row.get("decision") not in ("deny", "ask")
                or row.get("recovery_source") == "organic"):
            continue
        st = stats[pid]
        snapshot = row.get("playbook_snapshot")
        if "playbook_snapshot" in row:
            if (not isinstance(snapshot, dict) or snapshot.get("id") != pid
                    or playbook_snapshot_sha256(snapshot) != row.get("playbook_sha256")):
                continue
        if isinstance(snapshot, dict) and snapshot.get("scope", st["scope"]) != st["scope"]:
            continue
        if st["scope"] == "project" and project:
            snap_proj = snapshot.get("project_dir") if isinstance(snapshot, dict) else None
            if isinstance(snap_proj, str) and snap_proj:
                if os.path.normcase(os.path.abspath(snap_proj)) != project_norm:
                    continue
            elif row.get("cwd"):
                nearest = _nearest_trusted_project(row["cwd"], trusted_roots)
                if nearest:
                    if nearest != project_norm:
                        continue
                elif not Path(row["cwd"]).resolve().is_relative_to(project):
                    continue
        key = (row.get("winning_gate"), row.get("event_id"))
        record = records.get(key, {})
        verdict = record.get("verdict")
        fb_val = (pb_fb or {}).get(key)
        if fb_val is None and feedback_map:
            cand = feedback_map.get(key)
            if cand in ("unhelpful", "helpful"):
                fb_val = cand
        if fb_val is None:
            fb_val = record.get("playbook_feedback")
        unhelpful = fb_val == "unhelpful"
        st["shown_count"] += 1
        if unhelpful:
            st["unhelpful_count"] += 1
        if verdict == "verified_save":
            st["guided_verified_saves"] += 1
        elif verdict == "bypass":
            st["guided_bypasses"] += 1
        elif verdict != "ask_approved":
            st["guided_pending_or_incomplete"] += 1
        # Approved asks need no recovery. Explicit criticism still counts, even on a save.
        if unhelpful:
            outcome = "unhelpful"
        elif not verdict or verdict == "ask_approved" or record.get("gate_source") == "invalid_snapshot":
            continue
        else:
            outcome = "save" if verdict == "verified_save" else "failure"
        st["verified_recoveries" if outcome == "save" else "failed_recoveries"] += 1
        windows[pid].append(outcome)

    for pid, st in stats.items():
        saves = st["verified_recoveries"]
        st["wilson_ci95"] = wilson_ci(saves, saves + st["failed_recoveries"])
        window = windows[pid]
        n = len(window)
        failures = n - window.count("save")
        if st["state"] == "approved" and n >= 3 and failures / n >= 0.6:
            st["recommended_state"] = "retired" if window.count("unhelpful") == n else "shadow"
            st["demotion_reason"] = f"Failed or unhelpful guided recoveries: {failures}/{n} (>=60%)"
    return {"playbooks": list(stats.values())}


def explain_event(
    state_dir: Path, event_id: str, *, gate_id: str | None = None, project_dir: Path | None = None,
) -> dict[str, Any]:
    """Read-only lookup. Keep complete matching sessions so earlier recovery claims still count."""
    from scargate.dsl import load_gates_dir
    from scargate.hook_runtime import _load_compiled_gates

    prefix = event_id.strip()
    if not prefix:
        return {"status": "invalid", "error": "event_id is required"}
    ledger = _read_jsonl(state_dir / "ledger.jsonl")
    sessions = {
        (row.get("client"), row.get("session_id"))
        for row in ledger if str(row.get("event_id") or "").startswith(prefix)
    }
    if not sessions:
        return {"status": "not_found", "error": "No matching intervention"}
    rows = [r for r in ledger if (r.get("client"), r.get("session_id")) in sessions]
    gates = []
    if any("gate_snapshots" not in row for row in rows):
        gates = load_gates_dir(state_dir / "gates", scope="global")
        if project_dir is not None:
            # Legacy project rows still require a trusted, current project rule.
            compiled, _ = _load_compiled_gates(str(state_dir), str(project_dir))
            gates.extend(g for g in compiled if g.get("scope") == "project")
    # A snapshot remains explainable after its source file has been removed.
    archived_ids = {
        gid for row in rows if "gate_snapshots" in row
        for gid in [row.get("winning_gate"), *(row.get("shadow_hits") or [])] if gid
    }
    gates.extend({"id": gid} for gid in archived_ids - {g["id"] for g in gates})
    accounting = compute_gate_accounting(gates, rows, state_dir=state_dir)
    matches = [
        r for r in accounting["evidence_records"]
        if str(r["event_id"] or "").startswith(prefix) and (not gate_id or gate_id == r["gate_id"])
    ]
    exact = [r for r in matches if r["event_id"] == prefix]
    matches = exact or matches
    if not matches:
        return {"status": "not_found", "error": "No matching intervention"}
    if len(matches) > 1:
        keys = ("event_id", "gate_id", "client", "ts", "verdict")
        return {"status": "ambiguous", "candidates": [{k: r[k] for k in keys} for r in matches]}
    return {"status": "ok", "record": matches[0]}


def render_explain_terminal(result: dict[str, Any]) -> str:
    if result["status"] == "ambiguous":
        lines = ["匹配到多条干预，请使用更长的事件 ID 或 --gate 指定门禁。"]
        for item in result["candidates"]:
            lines.append(f"  {item['event_id']}  {item['gate_id']}  {item['client']}  {item['verdict']}")
        return "\n".join(lines)
    if result["status"] != "ok":
        return result["error"]

    record = result["record"]
    lines = [
        f"{record['verdict']}  ·  {record['gate_id']}  ·  {record['event_id']}",
        f"{record['client']}  {record['ts']}  {record['decision']}  反馈 {record['feedback'] or '未标记'}",
    ]
    if record["gate_source"] == "snapshot":
        lines.append(f"决策时规则快照  SHA-256  {record['gate_sha256']}")
    elif record["gate_source"] == "legacy_current":
        lines.append("旧记录无快照，按当前规则重算，结果可能随规则变更。")
    else:
        lines.append("规则快照缺失或校验失败，无法核验恢复。")
    lines.append(f"恢复来源  {record['recovery_source']}  ·  {record['playbook_source']}")
    if record["playbook_id"]:
        lines.append(f"恢复手册  {record['playbook_id']}  SHA-256  {record['playbook_sha256'] or '未核验'}")
    markers = {True: "✓", False: "✗", None: "○"}
    for check in record["checks"]:
        ref = f"  [{check['event_id']}]" if check["event_id"] else ""
        lines.append(f"  {markers[check['passed']]} {check['detail']}{ref}")

    labels = {"prior": "前序", "intervention": "干预", "approval": "确认", "bypass": "绕过",
              "prerequisite": "前置条件", "recovery": "恢复", "stop": "收尾"}
    for key, label in labels.items():
        ev = record["events"].get(key)
        if ev:
            lines.append(f"  {label}  {ev['event_id']}  {ev['tool'] or ev['kind']}  {ev['preview']}  {ev['outcome']}")
    return "\n".join(lines)


def apply_lifecycle_transitions(
    state_dir: Path,
    *,
    project_dir: Path | None = None,
    mode: str | None = None,
) -> dict[str, Any]:
    """Persist demotions offline and refresh compiled recovery statistics. Never promote."""
    import time
    from scargate.dsl import compile_gates, load_trusted_rules, save_gate
    from scargate.recovery import save_playbook

    gates, playbooks, warnings = load_trusted_rules(state_dir, project_dir)
    ledger = _read_jsonl(state_dir / "ledger.jsonl")
    fb_map = load_feedback_map(state_dir)
    pb_fb_map = load_playbook_feedback_map(state_dir)
    accounting = compute_gate_accounting(gates, ledger, state_dir=state_dir, feedback_map=fb_map)
    pb_accounting = compute_playbook_accounting(
        playbooks, ledger, accounting, feedback_map=fb_map, playbook_feedback_map=pb_fb_map,
        state_dir=state_dir, project_dir=project_dir,
    )

    rank = {"retired": 0, "candidate": 1, "shadow": 2, "enforce": 3}
    by_id = {g["id"]: g for g in gates if g.get("scope") != "project"}
    transitions: list[dict[str, Any]] = []

    def log_demotion(st: dict, key: str) -> None:
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), key: st[key],
            "from_state": st["state"], "to_state": st["recommended_state"],
            "reason": st["demotion_reason"],
        }
        transitions.append(entry)
        with open(state_dir / "demotion_log.jsonl", "a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry, ensure_ascii=False) + "\n")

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
            log_demotion(st, "gate_id")

    pb_by_id = {pb["id"]: pb for pb in playbooks}
    for st in pb_accounting["playbooks"]:
        if st["state"] != "approved" or st["recommended_state"] not in ("shadow", "retired"):
            continue
        pid = st["playbook_id"]
        if st["scope"] == "project":
            # Never auto-edit project playbooks on disk: mutating `.scargate/playbooks/` would
            # invalidate the joint trust hash and silently disable unrelated trusted project gates!
            warnings.append(
                f"Project playbook '{pid}' recommended for {st['recommended_state']} ({st['demotion_reason']}); "
                f"run `scar recovery retire {pid.removeprefix('project:')} --project \"{project_dir}\"` and re-run `scar trust`."
            )
            continue
        pb = dict(pb_by_id[pid], state=st["recommended_state"])
        save_playbook(state_dir / "playbooks", pb)
        log_demotion(st, "playbook_id")

    if transitions or any(st["shown_count"] for st in pb_accounting["playbooks"]):
        _, _, compile_warnings = compile_gates(state_dir, project_dir=project_dir, mode=mode)
        warnings.extend(w for w in compile_warnings if w not in warnings)

    return {
        "transitions": transitions, "accounting": accounting, "playbook_accounting": pb_accounting,
        "warnings": warnings,
    }
