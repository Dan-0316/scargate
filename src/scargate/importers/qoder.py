"""Shared transcript parser for Qoder CLI and Claude Code JSONL sessions."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from scargate.hook_runtime import extract_exit_code, make_event

INTERNAL_MARKERS = ("SCARGATE_DISABLE", "[SCARGATE_INTERNAL]", "SCARGATE_BLOCK_ME")

NOISE_SUBSTRINGS = (
    "<environment_context>",
    "<permissions instructions>",
    "<INSTRUCTIONS>",
    "# AGENTS.md instructions",
    "<collaboration_mode>",
    "<in-app-browser-context",
    "[SYSTEM NOTIFICATION - NOT USER INPUT]",
    "# Response annotations:",
    "# Open LaTeX document",
    "# Files mentioned by the user:",
    "This session is being continued from a previous conversation",
    "<SYSTEM_MESSAGE>",
    "<CONTEXT_SUMMARY>",
    "这是一次独立的数值选择记录",
    "これは独立した数値選択の記録です",
)

ERR_MARKERS = (
    "exit code ",
    "exit code:",
    "command failed",
    "traceback (most recent",
    "non-zero exit",
    "tool_use_error",
    "script failed",
    "aborted by user",
    "rejected by user",
    "user declined",
    "browser use rejected",
)


def clean_user_text(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    t = raw.strip()
    if not t:
        return ""
    if "<realtime_delegation>" in t:
        m = re.search(r"<input>(.*?)</input>", t, re.S)
        t = m.group(1).strip() if m else ""
    if t.startswith("> "):
        t = "\n".join(ln for ln in t.splitlines() if not ln.strip().startswith(">")).strip()
    low = t.lower()
    if any(ns.lower() in low for ns in NOISE_SUBSTRINGS):
        return ""
    if t.startswith("<") and ">" in t[:40]:
        return ""
    if len(t) < 2 or len(t) > 1500:
        return ""
    return t


def parse_claude_like_jsonl(path: Path, *, client: str = "qoder") -> dict[str, Any] | None:
    """Parse one Qoder or Claude Code JSONL session into canonical scargate Events.

    Returns None if the session is marked as a scargate self-generated/eval session.
    """
    events: list[dict[str, Any]] = []
    cwd = ""
    session_id = path.stem
    first_ts = ""
    call_lookup: dict[str, tuple[str, Any]] = {}

    raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
    if any(m in raw_text for m in INTERNAL_MARKERS):
        return None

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
        if obj.get("cwd") and not cwd:
            cwd = str(obj["cwd"])
        if obj.get("sessionId") and session_id == path.stem:
            session_id = str(obj["sessionId"])

        rec_type = obj.get("type")
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        content = msg.get("content")

        if rec_type == "assistant" and isinstance(content, list):
            for blk in content:
                if not isinstance(blk, dict):
                    continue
                if blk.get("type") == "tool_use":
                    raw_tool = str(blk.get("name") or "")
                    tool_input = blk.get("input")
                    cid = str(blk.get("id") or "")
                    if cid:
                        call_lookup[cid] = (raw_tool, tool_input)
                    events.append(
                        make_event(
                            session_id=session_id,
                            client=client,
                            kind="pre_tool",
                            raw_tool=raw_tool,
                            tool_input=tool_input,
                            outcome="unknown",
                            cwd=cwd,
                            timestamp=ts,
                        )
                    )
        elif rec_type == "user":
            if isinstance(content, str):
                txt = clean_user_text(content)
                if txt:
                    events.append(
                        make_event(
                            session_id=session_id,
                            client=client,
                            kind="user_msg",
                            text=txt,
                            outcome="ok",
                            cwd=cwd,
                            timestamp=ts,
                        )
                    )
            elif isinstance(content, list):
                for blk in content:
                    if not isinstance(blk, dict):
                        continue
                    btype = blk.get("type")
                    if btype == "text":
                        txt = clean_user_text(blk.get("text"))
                        if txt:
                            events.append(
                                make_event(
                                    session_id=session_id,
                                    client=client,
                                    kind="user_msg",
                                    text=txt,
                                    outcome="ok",
                                    cwd=cwd,
                                    timestamp=ts,
                                )
                            )
                    elif btype == "tool_result":
                        cid = str(blk.get("tool_use_id") or "")
                        raw_tool, tool_input = call_lookup.get(cid, ("", None))
                        out_raw = blk.get("content", "")
                        out_str = out_raw if isinstance(out_raw, str) else json.dumps(out_raw, ensure_ascii=False)
                        low_out = out_str.lower()
                        is_err = bool(blk.get("is_error"))
                        ec = extract_exit_code(out_str)
                        if ec is not None and ec != 0:
                            is_err = True
                        elif not is_err and any(m in low_out for m in ERR_MARKERS):
                            is_err = True
                        outcome = "fail" if is_err else "ok"
                        events.append(
                            make_event(
                                session_id=session_id,
                                client=client,
                                kind="post_tool",
                                raw_tool=raw_tool,
                                tool_input=tool_input,
                                text=out_str,
                                outcome=outcome,
                                exit_code=ec if ec is not None else (1 if is_err else 0),
                                error_text=out_str if is_err else "",
                                cwd=cwd,
                                timestamp=ts,
                            )
                        )

    if not events:
        return None
    if not first_ts:
        first_ts = str(os.path.getmtime(path))
    return {
        "client": client,
        "session_id": session_id,
        "source_path": str(path),
        "cwd": cwd,
        "started_at": first_ts,
        "events": events,
    }


def import_qoder_sessions(root: Path | None = None) -> list[dict[str, Any]]:
    base = root or (Path.home() / ".qoder" / "projects")
    if not base.exists():
        return []
    sessions: list[dict[str, Any]] = []
    for p in sorted(base.rglob("*.jsonl")):
        sess = parse_claude_like_jsonl(p, client="qoder")
        if sess:
            sessions.append(sess)
    return sessions
