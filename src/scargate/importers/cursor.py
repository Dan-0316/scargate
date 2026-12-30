"""Cursor IDE / Cursor Agent CLI JSONL transcript importer (`~/.cursor/projects/*/agent-transcripts`).

Note: Cursor transcripts record user turns, assistant `tool_use` calls (with inputs), and
`turn_ended` markers, while omitting most tool outputs to keep logs compact. When `tool_result`
blocks are present they are also imported; otherwise imported sessions honestly reflect
`pre_tool`-only history (live hooks still receive full `postToolUse` / `postToolUseFailure`).
"""

from __future__ import annotations

from collections import Counter
import datetime
import json
from pathlib import Path
from typing import Any

from scargate.hook_runtime import (
    _normalize_cursor_tool_output,
    classify_tool_result,
    make_event,
    normalized_tool_use_id,
)
from scargate.importers.qoder import INTERNAL_MARKERS, clean_user_text


def _extract_text_blocks(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in ("text", "input_text", None):
                txt = item.get("text") or item.get("input_text") or ""
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return "\n".join(parts)
    return ""


def _mtime_iso(path: Path) -> str:
    try:
        dt = datetime.datetime.fromtimestamp(path.stat().st_mtime, tz=datetime.timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
    except OSError:
        return ""


def parse_cursor_jsonl(
    path: Path,
    *,
    include_subagents: bool = False,
    overrides: dict | None = None,
) -> dict[str, Any] | None:
    if not include_subagents and "subagents" in path.parts:
        return None
    try:
        raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None

    events: list[dict[str, Any]] = []
    session_id = path.stem
    cwd = ""
    first_ts = ""
    call_lookup: dict[str, tuple[str, Any]] = {}

    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            # Cursor appends live JSONL; gracefully ignore torn EOF lines.
            continue
        if not isinstance(obj, dict):
            continue

        ts = str(obj.get("timestamp") or obj.get("ts") or "")
        if ts and not first_ts:
            first_ts = ts
        if not cwd:
            if obj.get("cwd"):
                cwd = str(obj["cwd"])
            elif isinstance(obj.get("workspace_roots"), list) and obj["workspace_roots"]:
                cwd = str(obj["workspace_roots"][0])

        rec_type = str(obj.get("type") or "").strip().lower()
        role = str(obj.get("role") or "").strip().lower()
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        if not role and msg.get("role"):
            role = str(msg["role"]).strip().lower()
        content = msg.get("content") if "content" in msg else obj.get("content")

        if rec_type == "turn_ended":
            status = str(obj.get("status") or "success").lower()
            err_txt = str(obj.get("error") or "")
            is_fail = status in ("error", "failed", "aborted") or bool(err_txt)
            events.append(
                make_event(
                    session_id=session_id,
                    client="cursor",
                    kind="stop",
                    text=err_txt or status,
                    outcome="fail" if is_fail else "ok",
                    error_text=err_txt if is_fail else "",
                    cwd=cwd,
                    timestamp=ts,
                    history_index=len(events),
                    overrides=overrides,
                )
            )
            continue

        if role == "user" or rec_type == "user":
            if isinstance(content, list):
                tool_results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
                for tr in tool_results:
                    cid = str(tr.get("tool_use_id") or tr.get("id") or "")
                    raw_tool, tinput = call_lookup.pop(cid, ("", None))
                    tr_content = tr.get("content")
                    tr_text = _extract_text_blocks(tr_content) if isinstance(tr_content, list) else tr_content
                    tr_norm = _normalize_cursor_tool_output(tr_text)
                    events.append(
                        make_event(
                            session_id=session_id,
                            client="cursor",
                            kind="post_tool",
                            raw_tool=raw_tool,
                            tool_input=tinput,
                            **classify_tool_result(tr_norm, is_error=bool(tr.get("is_error"))),
                            cwd=cwd,
                            timestamp=ts,
                            tool_use_id=f"post:{cid}" if cid else "",
                            history_index=len(events),
                            overrides=overrides,
                        )
                    )
                text_blocks = [b for b in content if not (isinstance(b, dict) and b.get("type") == "tool_result")]
                txt = clean_user_text(_extract_text_blocks(text_blocks))
            else:
                txt = clean_user_text(_extract_text_blocks(content))
            if txt and any(m in txt for m in INTERNAL_MARKERS):
                return None
            if txt:
                events.append(
                    make_event(
                        session_id=session_id,
                        client="cursor",
                        kind="user_msg",
                        text=txt,
                        outcome="ok",
                        cwd=cwd,
                        timestamp=ts,
                        history_index=len(events),
                        overrides=overrides,
                    )
                )
            continue

        if role == "assistant" or rec_type == "assistant":
            if isinstance(content, list):
                for idx, block in enumerate(content):
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    raw_tool = str(block.get("name") or "")
                    tinput = block.get("input")
                    cid = str(block.get("id") or f"cur_{len(events)}_{idx}")
                    call_lookup[cid] = (raw_tool, tinput)
                    events.append(
                        make_event(
                            session_id=session_id,
                            client="cursor",
                            kind="pre_tool",
                            raw_tool=raw_tool,
                            tool_input=tinput,
                            outcome="unknown",
                            cwd=cwd,
                            timestamp=ts,
                            tool_use_id=f"pre:{cid}",
                            history_index=len(events),
                            overrides=overrides,
                        )
                    )

    if not events:
        return None
    # P1-M: Disclose honest offline observability using multiset (Counter) pairing so even duplicate
    # or empty tool_use_id calls cannot mask a missing `post_tool` result in backtests!
    pre_counts = Counter(normalized_tool_use_id(e) for e in events if e.get("kind") == "pre_tool")
    post_counts = Counter(normalized_tool_use_id(e) for e in events if e.get("kind") == "post_tool")
    post_complete = bool(pre_counts) and all(
        cid != "" and post_counts[cid] >= cnt for cid, cnt in pre_counts.items()
    )
    observed = ["pre_tool", "user_prompt_submit", "stop"]
    if post_complete:
        observed.extend(["post_tool", "post_tool_failure", "error_text"])
        if all(e.get("output_text_available") for e in events if e.get("kind") == "post_tool"):
            observed.append("post_output_text")
    return {
        "session_id": session_id,
        "client": "cursor",
        "cwd": cwd,
        "started_at": first_ts or _mtime_iso(path),
        "source_path": str(path),
        "observed_capabilities": observed,
        "events": events,
    }


def import_cursor_sessions(
    root: Path | None = None,
    *,
    include_subagents: bool = False,
    overrides: dict | None = None,
) -> list[dict[str, Any]]:
    base = root or (Path.home() / ".cursor" / "projects")
    if not base.exists():
        return []
    candidates = sorted(
        p for p in base.rglob("*.jsonl") if p.is_file() and ("agent-transcripts" in p.parts or root is not None)
    )
    sessions: list[dict[str, Any]] = []
    for p in candidates:
        try:
            sess = parse_cursor_jsonl(p, include_subagents=include_subagents, overrides=overrides)
            if sess:
                sessions.append(sess)
        except (OSError, ValueError, TypeError):
            continue
    return sessions
