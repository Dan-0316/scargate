"""Antigravity read-only transcript.jsonl importer with online/offline parity via `normalize_agy_tool`."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from scargate.hook_runtime import classify_tool_result, make_event, normalize_agy_tool
from scargate.importers.qoder import INTERNAL_MARKERS, NOISE_SUBSTRINGS


def _extract_ag_user(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, re.S)
    t = m.group(1).strip() if m else raw.strip()
    t = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", t, flags=re.S).strip()
    t = re.sub(r"<CONTEXT_SUMMARY>.*?</CONTEXT_SUMMARY>", "", t, flags=re.S).strip()
    if not t or len(t) < 2 or len(t) > 1500:
        return ""
    low = t.lower()
    if any(ns.lower() in low for ns in NOISE_SUBSTRINGS):
        return ""
    if t.startswith("<SYSTEM_MESSAGE>") or t.startswith("The following is a <SYSTEM_MESSAGE>"):
        return ""
    return t


def _infer_cwd_from_args(args: dict[str, Any]) -> str:
    for k in ("Path", "TargetFile", "Cwd", "cwd", "AbsolutePath"):
        val = args.get(k)
        if isinstance(val, str) and (":\\" in val or ":/" in val or val.startswith("/")):
            p = Path(val)
            return str(p.parent) if p.suffix else str(p)
    return ""


def parse_antigravity_jsonl(path: Path, *, overrides: dict | None = None) -> dict[str, Any] | None:
    """Parse AGY `transcript.jsonl` pairing `PLANNER_RESPONSE.tool_calls` with `GENERIC` results."""
    raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
    if any(m in raw_text for m in INTERNAL_MARKERS):
        return None

    parts = path.parts
    session_id = path.parent.name
    if "brain" in parts:
        idx = parts.index("brain")
        if idx + 1 < len(parts):
            session_id = parts[idx + 1]

    events: list[dict[str, Any]] = []
    pending_calls: dict[str, tuple[str, dict[str, Any]]] = {}
    first_ts = ""
    session_cwd = ""

    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        ts = str(obj.get("created_at") or "")
        if ts and not first_ts:
            first_ts = ts
        t = obj.get("type")
        content = obj.get("content")

        if t == "USER_INPUT":
            pending_calls.clear()
            txt = _extract_ag_user(content)
            if txt:
                events.append(
                    make_event(
                        session_id=session_id,
                        client="antigravity",
                        kind="user_msg",
                        text=txt,
                        outcome="ok",
                        cwd=session_cwd,
                        timestamp=ts,
                        history_index=len(events),
                        overrides=overrides,
                    )
                )
        elif t == "PLANNER_RESPONSE":
            tcs = obj.get("tool_calls")
            if isinstance(tcs, list):
                for idx_tc, tc in enumerate(tcs):
                    if not isinstance(tc, dict):
                        continue
                    raw_name, norm_args = normalize_agy_tool(str(tc.get("name") or ""), tc.get("args"))
                    if not raw_name:
                        continue
                    inferred = _infer_cwd_from_args(norm_args)
                    if inferred and not session_cwd:
                        session_cwd = inferred
                    call_id = tc.get("id") or tc.get("call_id") or tc.get("tool_call_id") or tc.get("toolCallId")
                    tuid = str(call_id or f"ag:{obj.get('step_index', len(events))}:{idx_tc}")
                    events.append(
                        make_event(
                            session_id=session_id,
                            client="antigravity",
                            kind="pre_tool",
                            raw_tool=raw_name,
                            tool_input=norm_args,
                            outcome="unknown",
                            cwd=session_cwd,
                            timestamp=ts,
                            history_index=len(events),
                            overrides=overrides,
                            tool_use_id=f"pre:{tuid}",
                        )
                    )
                    pending_calls[tuid] = (raw_name, norm_args)
        elif t == "GENERIC" and isinstance(content, (str, dict)):
            raw_tool = ""
            tinput: Any = None
            tuid = str(obj.get("call_id") or obj.get("tool_call_id") or obj.get("toolCallId") or "")
            if pending_calls:
                if tuid not in pending_calls:
                    tuid = next(iter(pending_calls))
                raw_tool, tinput = pending_calls.pop(tuid)
            else:
                m_cmd = re.search(r"CommandLine:\s*(.+)", content) if isinstance(content, str) else None
                raw_tool = "run_command" if m_cmd else "tool"
                tinput = {"CommandLine": m_cmd.group(1).strip()} if m_cmd else None

            events.append(
                make_event(
                    session_id=session_id,
                    client="antigravity",
                    kind="post_tool",
                    raw_tool=raw_tool,
                    tool_input=tinput,
                    **classify_tool_result(content, agy=True),
                    cwd=session_cwd,
                    timestamp=ts,
                    history_index=len(events),
                    overrides=overrides,
                    tool_use_id=f"post:{tuid}" if tuid else "",
                )
            )

    if not events:
        return None
    if not first_ts:
        first_ts = str(os.path.getmtime(path))
    return {
        "client": "antigravity",
        "session_id": session_id,
        "source_path": str(path),
        "cwd": session_cwd,
        "started_at": first_ts,
        "events": events,
    }


def import_antigravity_sessions(
    root: Path | None = None,
    *,
    exclude_session_ids: set[str] | None = None,
    overrides: dict | None = None,
) -> list[dict[str, Any]]:
    base = root or (Path.home() / ".gemini" / "antigravity" / "brain")
    if not base.exists():
        return []
    excluded = exclude_session_ids or set()
    candidates: list[Path] = []
    # Fast O(conversations) probe avoiding massive scratch/browser_sandbox trees
    for child in sorted(base.iterdir()):
        if not child.is_dir():
            continue
        p = child / ".system_generated" / "logs" / "transcript.jsonl"
        if p.exists():
            candidates.append(p)
    if not candidates:
        for dp, dirs, fns in os.walk(base):
            dirs[:] = [d for d in dirs if d not in ("scratch", "browser_sandbox", "__pycache__", ".git", "node_modules")]
            if "transcript.jsonl" in fns:
                candidates.append(Path(dp) / "transcript.jsonl")

    sessions: list[dict[str, Any]] = []
    for p in candidates:
        if any(ex and ex in str(p) for ex in excluded):
            continue
        sess = parse_antigravity_jsonl(p, overrides=overrides)
        if sess:
            sessions.append(sess)
    return sessions
