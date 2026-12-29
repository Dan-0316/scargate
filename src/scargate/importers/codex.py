"""Codex CLI / Desktop JSONL transcript importer (skips guardian/subagent noise)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from scargate.hook_runtime import extract_exit_code, make_event
from scargate.importers.qoder import ERR_MARKERS, INTERNAL_MARKERS, clean_user_text

CODEX_EXTRA_NOISE = (
    "the following is the codex agent history added since your last approval assessment",
    ">>> transcript delta end",
    "parent turn permission context start",
    "message type: final_answer",
    "agent message from /root/",
    "the user just ended their realtime session",
)


def _extract_codex_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                txt = item.get("text") or item.get("input_text") or ""
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
        return "\n".join(parts)
    return ""


def _parse_tool_args(raw: Any) -> Any:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
        return raw
    return None


def parse_codex_jsonl(path: Path, *, include_subagents: bool = False) -> dict[str, Any] | None:
    raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
    if any(m in raw_text for m in INTERNAL_MARKERS):
        return None

    events: list[dict[str, Any]] = []
    cwd = ""
    session_id = path.stem
    first_ts = ""
    is_subagent = False
    call_lookup: dict[str, tuple[str, Any]] = {}
    last_user_text: str | None = None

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

        ts = str(obj.get("timestamp") or "")
        if ts and not first_ts:
            first_ts = ts
        t = obj.get("type")
        p = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}

        if t == "session_meta":
            cwd = str(p.get("cwd") or cwd)
            session_id = str(p.get("id") or session_id)
            if p.get("parent_thread_id") or isinstance(p.get("source"), dict):
                is_subagent = True
        elif t == "event_msg":
            pt = p.get("type")
            if pt == "user_message":
                txt = clean_user_text(p.get("message", ""))
                if txt and not any(n in txt.lower() for n in CODEX_EXTRA_NOISE) and txt != last_user_text:
                    last_user_text = txt
                    events.append(
                        make_event(
                            session_id=session_id,
                            client="codex",
                            kind="user_msg",
                            text=txt,
                            outcome="ok",
                            cwd=cwd,
                            timestamp=ts,
                        )
                    )
            elif pt == "task_complete":
                events.append(
                    make_event(
                        session_id=session_id,
                        client="codex",
                        kind="stop",
                        text=str(p.get("last_agent_message") or ""),
                        outcome="ok",
                        cwd=cwd,
                        timestamp=ts,
                    )
                )
        elif t == "response_item":
            pt = p.get("type")
            if pt == "message" and p.get("role") == "user":
                raw = _extract_codex_text(p.get("content"))
                txt = clean_user_text(raw)
                if txt and not any(n in txt.lower() for n in CODEX_EXTRA_NOISE) and txt != last_user_text:
                    last_user_text = txt
                    events.append(
                        make_event(
                            session_id=session_id,
                            client="codex",
                            kind="user_msg",
                            text=txt,
                            outcome="ok",
                            cwd=cwd,
                            timestamp=ts,
                        )
                    )
            elif pt in ("function_call", "custom_tool_call"):
                last_user_text = None
                raw_tool = str(p.get("name") or "")
                tinput = _parse_tool_args(p.get("arguments") if pt == "function_call" else p.get("input"))
                cid = str(p.get("call_id") or "")
                if cid:
                    call_lookup[cid] = (raw_tool, tinput)
                events.append(
                    make_event(
                        session_id=session_id,
                        client="codex",
                        kind="pre_tool",
                        raw_tool=raw_tool,
                        tool_input=tinput,
                        outcome="unknown",
                        cwd=cwd,
                        timestamp=ts,
                    )
                )
            elif pt in ("function_call_output", "custom_tool_call_output"):
                cid = str(p.get("call_id") or "")
                raw_tool, tinput = call_lookup.get(cid, ("", None))
                out_raw = p.get("output", "")
                out_str = out_raw if isinstance(out_raw, str) else json.dumps(out_raw, ensure_ascii=False)
                low = out_str.lower()
                ec = extract_exit_code(out_str)
                is_err = (ec is not None and ec != 0) or any(m in low for m in ERR_MARKERS)
                events.append(
                    make_event(
                        session_id=session_id,
                        client="codex",
                        kind="post_tool",
                        raw_tool=raw_tool,
                        tool_input=tinput,
                        text=out_str,
                        outcome="fail" if is_err else "ok",
                        exit_code=ec if ec is not None else (1 if is_err else 0),
                        error_text=out_str if is_err else "",
                        cwd=cwd,
                        timestamp=ts,
                    )
                )

    if is_subagent and not include_subagents:
        return None
    if not events:
        return None
    if not first_ts:
        first_ts = str(os.path.getmtime(path))
    return {
        "client": "codex",
        "session_id": session_id,
        "source_path": str(path),
        "cwd": cwd,
        "started_at": first_ts,
        "events": events,
    }


def import_codex_sessions(root: Path | None = None, *, include_subagents: bool = False) -> list[dict[str, Any]]:
    base = root or (Path.home() / ".codex" / "sessions")
    if not base.exists():
        return []
    sessions: list[dict[str, Any]] = []
    for p in sorted(base.rglob("*.jsonl")):
        sess = parse_codex_jsonl(p, include_subagents=include_subagents)
        if sess:
            sessions.append(sess)
    return sessions
