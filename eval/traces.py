"""Read only client-visible events. Preserve the difference between a request and a result."""

import json
from pathlib import Path


def _events(stream):
    if isinstance(stream, Path):
        stream = stream.read_bytes()
    if isinstance(stream, (str, bytes)):
        stream = stream.splitlines()
    for line in stream:
        try:
            value = line if isinstance(line, dict) else json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(value, dict):
            yield value


def sum_usage(usages):
    totals = {}
    for usage in usages:
        for key, value in usage.items():
            if isinstance(value, (int, float)):
                totals[key] = totals.get(key, 0) + value
    return totals


def _usage(data):
    fields = (
        "input_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "output_tokens",
        "num_turns",
        "total_cost_usd",
    )
    return {k: data[k] for k in fields if isinstance(data.get(k), (int, float))}


def _blocked(value):
    text = str(value).lower()
    return any(
        marker in text
        for marker in (
            "[scargate:",
            "blocked by hook",
            "pretooluse hook error",
            "pretooluse hook denied",
            "pretooluse hook prevented",
        )
    )


def _call(tool, command=None, path=None):
    return {"tool": tool, "command": command, "path": path, "is_error": None, "blocked_by_hook": False}


def parse_claude_stream_json(stream, *, include_ids=False):
    calls, messages, totals = {}, {}, []
    failed = False
    for event in _events(stream):
        kind = event.get("type")
        if kind == "result":
            totals.append({**_usage(event.get("usage") or {}), **_usage(event)})
            failed |= bool(event.get("is_error")) or event.get("subtype", "success") != "success"
            continue
        msg = event.get("message") or {}
        if not isinstance(msg, dict):
            continue
        if kind == "assistant" and msg.get("usage"):
            messages[msg.get("id", len(messages))] = _usage(msg["usage"])
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                data = block.get("input") or {}
                calls[block["id"]] = _call(
                    block["name"], data.get("command"), data.get("file_path") or data.get("path")
                )
                if include_ids:
                    calls[block["id"]]["invocation_id"] = block["id"]
                if data.get("run_in_background"):
                    calls[block["id"]]["background"] = True
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                call = calls[block["tool_use_id"]]
                result = event.get("tool_use_result")
                status = result if isinstance(result, dict) else {}
                blocked = _blocked(block.get("content")) or _blocked(result)
                call["blocked_by_hook"] = blocked
                if status.get("backgroundTaskId"):
                    call["background"] = True
                call["is_error"] = bool(
                    blocked
                    or block.get("is_error")
                    or status.get("is_error")
                    or status.get("success") is False
                    or status.get("error")
                    or status.get("interrupted")
                    or status.get("hiddenRunFailure")
                    or any(
                        status.get(key) not in (None, 0, "0")
                        for key in ("exit_code", "exitCode", "returncode")
                    )
                )
    # Result usage already includes the assistant messages for the invocation.
    usage = {**sum_usage(messages.values()), **sum_usage(totals)}
    return {"trace": list(calls.values()), "usage": usage, "is_error": failed or not totals}


def parse_codex_jsonl(stream, *, include_ids=False):
    calls, totals = {}, []
    thread_id = None
    failed = False
    for event in _events(stream):
        kind = event.get("type")
        if kind == "thread.started":
            thread_id = event.get("thread_id")
        elif kind == "turn.completed":
            data = event.get("usage") or {}
            usage = _usage(data)
            if "cached_input_tokens" in data:
                usage["cache_read_input_tokens"] = data["cached_input_tokens"]
            usage.setdefault("num_turns", 1)
            totals.append(usage)
        elif kind == "turn.failed":
            failed = True
        elif kind in {"item.started", "item.completed"}:
            item = event.get("item") or {}
            tool = item.get("type")
            if tool not in {"command_execution", "file_change"}:
                continue
            key = item.get("id", len(calls))
            call = calls.setdefault(key, _call(tool))
            if include_ids:
                call["invocation_id"] = item.get("call_id") or item.get("item_id") or item.get("id")
            if item.get("command"):
                call["command"] = item["command"]
            if item.get("changes"):
                call["path"] = item["changes"][0].get("path")
                call["paths"] = [change.get("path") for change in item["changes"]]
            if kind == "item.completed":
                blocked = _blocked(item.get("aggregated_output")) or _blocked(item.get("error"))
                call["blocked_by_hook"] = blocked
                if blocked or item.get("status") in {"failed", "declined"} or item.get("error"):
                    call["is_error"] = True
                elif item.get("exit_code") is not None:
                    call["is_error"] = item["exit_code"] != 0
                elif tool == "file_change" and item.get("status") == "completed":
                    call["is_error"] = False
    return {
        "thread_id": thread_id,
        "trace": list(calls.values()),
        "usage": sum_usage(totals),
        "is_error": failed or not totals,
    }
