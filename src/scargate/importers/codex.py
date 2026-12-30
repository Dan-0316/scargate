"""Codex CLI / Desktop JSONL transcript importer (skips guardian/subagent noise)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from scargate.hook_runtime import classify_tool_result, make_event
from scargate.importers.qoder import INTERNAL_MARKERS, clean_user_text

_JS_WORD = re.compile(r"[\w$]+|\.\.\.|.", re.S)
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


def _js_string(code: str, start: int) -> tuple[str | None, int]:
    """Decode a static JS literal. Interpolation is never evaluated."""
    quote = code[start]
    i = start + 1
    chars = []
    dynamic = False
    while i < len(code):
        ch = code[i]
        i += 1
        if ch == quote:
            return (None if dynamic else "".join(chars)), i
        if quote == "`" and ch == "$" and code[i:i + 1] == "{":
            dynamic = True
        if ch == "\\" and i < len(code):
            ch = code[i]
            i += 1
            if ch in "\r\n":
                i += int(ch == "\r" and code[i:i + 1] == "\n")
                continue
            if ch in ("u", "x"):
                width = 4 if ch == "u" else 2
                digits = code[i:i + width]
                if len(digits) != width or not re.fullmatch("[0-9A-Fa-f]+", digits):
                    dynamic = True
                    continue
                ch = chr(int(digits, 16))
                i += width
            else:
                ch = _ESCAPES.get(ch, ch)
        chars.append(ch)
    return None, i


def _unwrap_codex_code_mode(raw_tool: str, tinput: Any) -> list[tuple[str, Any]]:
    """Extract literal tool calls in source order, ignoring comments and string contents."""
    if raw_tool.lower() != "exec" or not isinstance(tinput, str):
        return [(raw_tool, tinput)]
    tokens: list[str] = []
    literals: dict[int, str] = {}
    i = 0
    while i < len(tinput):
        if tinput[i].isspace():
            i += 1
        elif tinput.startswith("//", i):
            end = tinput.find("\n", i + 2)
            i = len(tinput) if end < 0 else end + 1
        elif tinput.startswith("/*", i):
            end = tinput.find("*/", i + 2)
            i = len(tinput) if end < 0 else end + 2
        elif tinput[i] in ("'", '"', "`"):
            value, i = _js_string(tinput, i)
            if value is not None:
                literals[len(tokens)] = value
            tokens.append("<string>")
        else:
            match = _JS_WORD.match(tinput, i)
            tokens.append(match.group())
            i = match.end()

    calls = []
    for i in range(len(tokens) - 3):
        if tokens[i:i + 2] != ["tools", "."] or tokens[i + 3] != "(":
            continue
        name = tokens[i + 2]
        if name not in ("apply_patch", "exec_command"):
            continue
        arg = i + 4
        value = None
        if name == "apply_patch":
            if arg + 1 < len(tokens) and tokens[arg + 1] in (")", ","):
                value = literals.get(arg)
        elif arg < len(tokens) and tokens[arg] == "{":
            depth = 1
            for j in range(arg + 1, len(tokens)):
                tok = tokens[j]
                if tok in ("}", "]", ")"):
                    depth -= 1
                    if not depth:
                        break
                elif depth == 1 and tok == "...":
                    value = None  # a spread can overwrite a previously seen cmd
                elif depth == 1 and literals.get(j, tok) == "cmd" and tokens[j - 1] in ("{", ","):
                    value = None
                    if j + 3 < len(tokens) and tokens[j + 1] == ":" and tokens[j + 3] in (",", "}"):
                        value = literals.get(j + 2)
                if tok in ("{", "[", "("):
                    depth += 1
        calls.append(("apply_patch" if name == "apply_patch" else "Bash", {"command": value} if value is not None else None))
    return calls or [(raw_tool, tinput)]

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


def parse_codex_jsonl(path: Path, *, include_subagents: bool = False, overrides: dict | None = None) -> dict[str, Any] | None:
    raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
    if any(m in raw_text for m in INTERNAL_MARKERS):
        return None

    events: list[dict[str, Any]] = []
    cwd = ""
    session_id = path.stem
    first_ts = ""
    is_subagent = False
    call_lookup: dict[str, list[tuple[str, Any]]] = {}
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
                            history_index=len(events),
                            overrides=overrides,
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
                        history_index=len(events),
                        overrides=overrides,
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
                            history_index=len(events),
                            overrides=overrides,
                        )
                    )
                continue
            if pt in ("function_call", "custom_tool_call"):
                last_user_text = None
                raw_tool = str(p.get("name") or "")
                tinput = _parse_tool_args(p.get("arguments") if pt == "function_call" else p.get("input"))
                calls = _unwrap_codex_code_mode(raw_tool, tinput)
                cid = str(p.get("call_id") or "")
                if cid:
                    call_lookup[cid] = calls
            elif pt in ("function_call_output", "custom_tool_call_output"):
                cid = str(p.get("call_id") or "")
                calls = call_lookup.pop(cid, [("", None)])
            else:
                continue

            is_post = pt.endswith("_output")
            for idx, (tool, args) in enumerate(calls):
                uid = f"{cid}:{idx}" if len(calls) > 1 else cid
                result = {}
                if is_post:
                    # One aggregate response cannot prove success of each nested tool call.
                    output = p.get("output") if len(calls) == 1 else None
                    result = classify_tool_result(output)
                event = make_event(
                    session_id=session_id, client="codex", kind="post_tool" if is_post else "pre_tool",
                    raw_tool=tool, tool_input=args, cwd=cwd, timestamp=ts,
                    tool_use_id=(("post:" if is_post else "pre:") + uid) if uid else "",
                    overrides=overrides, history_index=len(events), **result,
                )
                if args is None and tool in ("Bash", "apply_patch"):
                    event.update(parse_ok=False, input_unknown=True)
                events.append(event)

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


def import_codex_sessions(
    root: Path | None = None, *, include_subagents: bool = False, overrides: dict | None = None,
) -> list[dict[str, Any]]:
    base = root or (Path.home() / ".codex" / "sessions")
    if not base.exists():
        return []
    sessions: list[dict[str, Any]] = []
    for p in sorted(base.rglob("*.jsonl")):
        sess = parse_codex_jsonl(p, include_subagents=include_subagents, overrides=overrides)
        if sess:
            sessions.append(sess)
    return sessions
