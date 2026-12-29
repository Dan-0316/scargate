"""Optional 50-line example: governing a custom Python Agent with the exact same scargate GateEvaluator.

Not part of the core CLI narrative — demonstrates architectural unification of the Event+Gate control plane.
"""

from __future__ import annotations

from typing import Any, Callable

from scargate.hook_runtime import evaluate_event, make_event


class ScargateBlockedError(RuntimeError):
    """Raised when a scargate enforce gate blocks a custom Python Agent tool call."""


class PythonAgentGuard:
    """Drop-in decorator wrapper feeding custom Python tool calls into scargate's deterministic engine."""

    def __init__(self, gates: list[dict[str, Any]], *, session_id: str = "py-agent-1") -> None:
        self.gates = gates
        self.session_id = session_id
        self.history: list[dict[str, Any]] = []
        self.sent_hints: set[str] = set()

    def guard(self, raw_tool: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            def wrapped(*args: Any, **kwargs: Any) -> Any:
                payload = kwargs if kwargs else ({"command": args[0]} if args and raw_tool == "Bash" else {"args": list(args)})
                pre = make_event(session_id=self.session_id, client="python", kind="pre_tool", raw_tool=raw_tool, tool_input=payload)
                res = evaluate_event(pre, self.history, self.gates, hints_already_sent=self.sent_hints)
                if res["decision"] == "deny":
                    pre["outcome"] = "blocked"
                    self.history.append(pre)
                    raise ScargateBlockedError(f"[scargate:{res['winning_gate']}] {res['reason']}")
                self.history.append(pre)
                try:
                    out = fn(*args, **kwargs)
                    self.history.append(make_event(session_id=self.session_id, client="python", kind="post_tool", raw_tool=raw_tool, tool_input=payload, text=str(out), outcome="ok"))
                    return out
                except Exception as exc:
                    self.history.append(make_event(session_id=self.session_id, client="python", kind="post_tool", raw_tool=raw_tool, tool_input=payload, outcome="fail", error_text=str(exc)))
                    raise

            return wrapped

        return decorator
