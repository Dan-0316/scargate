"""Two-stage high-SNR miner, `AGENTS.md` audit scanner, and `scar pin` compiler.

Stage 1 (100% deterministic, zero LLM):
  - Extracts real correction windows, strict user rejections, and consecutive >=3 error loops.
  - Scans existing AGENTS.md / CLAUDE.md rules against historical sessions for violation evidence.

Stage 2 (LLM strictly translates redacted windows to validated Gate DSL JSON):
  - Retries <= 2 times on JSON Schema errors.
  - Model NEVER writes unit tests: code verifies that the gate actually triggers on its cited
    historical incident event(s), discarding hallucinated/non-matching rules immediately.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from scargate.backtest import backtest_gates_temporal
from scargate.dsl import validate_gate
from scargate.hook_runtime import USER_REJECTION_MARKERS, command_signature, evaluate_gate
from scargate.providers import LLMProvider
from scargate.redact import redact_args, redact_text

CORRECTION_PATTERNS = [
    r"别(?:再|乱|直接|动|改|用|跑|写|删|猜|编|装|开|问|老是|总|一上来|抢|提|放)",
    r"不要(?:再|乱|直接|动|改|用|跑|写|删|猜|编|装|开|抢|提|放|总是|每次)",
    r"不用(?:使用|用|跑|开|管|再)",
    r"不准",
    r"禁止",
    r"不能(?:直接|这样|用|改|删|抢)",
    r"不是(?:这样|这个|那个|让你|要你|指|说好)",
    r"(?:你|这|都|写|算|搞|弄)错了",
    r"没让你",
    r"谁让你",
    r"我说过",
    r"刚才说",
    r"之前说",
    r"为什么又",
    r"怎么又",
    r"停停停|暂停|立刻停|立即停|先停|可以停",
    r"回退|撤销|重来",
    r"你根本没|你没有",
    r"先查|先看|先审核",
    r"记住|以后都|长期保存",
    r"抢我的焦点|改坏|覆盖了|重新输出",
    r"\bdon'?t\b|\bdo not\b|\brevert\b|\bundo\b|\bnever\b|\binstead of\b|\bwhy did you\b|\byou forgot\b",
]
CORRECTION_RE = re.compile("|".join(CORRECTION_PATTERNS), re.IGNORECASE)

RHETORICAL_FP_RE = re.compile(r"对不对|不知道.*对不对|我有点忘了|我懒得写了", re.IGNORECASE)
TEMP_EXCEPTION_RE = re.compile(r"这次先|今天先|临时先|先凑合|急着交|just this once|for now only|temporarily skip", re.IGNORECASE)
VAGUE_ONLY_RE = re.compile(r"^(?:不对|错了|太丑了|不好看|不行|重来|重新做|还是不对|不满意|太慢了|好烦)[！!。.?？\s]*$", re.IGNORECASE)

DSL_SYSTEM_PROMPT = """You compile developer corrections of AI coding agents into strict JSON scargate DSL rules.
Output ONLY a single JSON object (no markdown fences, no prose).
Schema:
{
  "enforceable": true | false,
  "is_temporary_exception": true | false,
  "unforceable_reason": "if enforceable is false, explain briefly why",
  "gate": {
    "id": "kebab-case-id",
    "title": "short human title",
    "track": "objective" | "preference",
    "action": "deny" | "ask" | "hint",
    "state": "candidate",
    "high_risk": false,
    "reason": "one clear line shown to the agent when blocked/reminded",
    "requires_events": ["pre_tool"],
    "applies_when": {
      "workspace_types": ["python_project" | "js_project" | "git_repo" | "latex_notes" | "ml_training"],
      "workspace_markers_any": ["optional file/dir markers"],
      "cwd_globs": ["optional cwd glob"],
      "session_signals_any": [{"tool": "shell", "command_regex": "optional signal"}]
    },
    "condition": {
      "type": "match" | "sequence" | "count",
      ...
    }
  },
  "cited_event_id": "event_id from the provided window where this gate MUST trigger (optional for pin)"
}
Allowed condition structures:
1) match: {"type": "match", "match": {"kind": "pre_tool", "tool": "shell|edit|write|cua|...", "program": "...", "args_contains_all": [...], "args_contains_any": [...], "command_regex": "...", "path_globs": [...], "args_regex": "..."}}
2) sequence: {"type": "sequence", "mode": "require_prior" | "require_latest" | "forbid_until", "trigger": {...}, "since_event": {...}, "require_event": {...}, "arm_event": {...}, "release_event": {...}}
   Use require_latest for checks where newer results supersede older ones (GPU, tests). Set require_event.kind to "post_tool", identify the check by tool and arguments, and specify outcome "ok" plus any text_regex/not_text_regex on its result. Use require_prior if any earlier success suffices.
   NOTE: forbid_until MUST include both arm_event and release_event!
3) count: {"type": "count", "trigger": {...}, "count_event": {...}, "reset_event": {...}, "same_signature": true, "threshold": 3}
Rules:
- NEVER invent arbitrary shell commands or Python code.
- When a correction explicitly names safe alternatives, add gate.must_allow as a list of pre_tool input specs for replay. Never guess alternatives. Example: "edit .env.example instead" -> [{"tool":["edit","write"],"path_globs":[".env.example"]}]. Never include outcome or output fields here.
- For a concrete substitute that resolves the issue, also set gate.resolved_by to its successful post_tool spec. Omit both fields if there is no alternative.
- Include `applies_when` whenever the rule is task/domain specific (e.g. pytest -> workspace_types: ["python_project"]; GPU/T4 -> workspace_types: ["ml_training"]). Omit `applies_when` ONLY for truly universal rules.
- If the feedback is vague/emotional ("too ugly", "wrong", "don't talk like that") or purely stylistic, set "enforceable": false.
- If the feedback is clearly a one-off rush exception ("skip tests just this once"), set "is_temporary_exception": true and "enforceable": false.
- Prefer structured `program` / `args_contains_all` / `tool` / `path_globs` over broad regexes.
"""


def extract_stage1_signals(sessions: list[dict[str, Any]], *, window_radius: int = 4) -> dict[str, Any]:
    """Deterministic Stage-1 coarse screener across normalized sessions (0 LLM calls)."""
    correction_windows: list[dict[str, Any]] = []
    rejections: list[dict[str, Any]] = []
    error_loops: list[dict[str, Any]] = []
    seen_hashes: set[str] = set()

    for sess in sessions:
        evs = sess.get("events") or []
        has_prior_tool = False
        consec_err = 0
        last_sig = ""

        for idx, ev in enumerate(evs):
            kind = ev.get("kind")
            if kind == "pre_tool":
                has_prior_tool = True
            elif kind == "post_tool":
                has_prior_tool = True
                low_err = (ev.get("error_text") or ev.get("text") or "").lower()
                if any(m in low_err for m in USER_REJECTION_MARKERS):
                    rejections.append(
                        {
                            "client": sess["client"],
                            "session_id": sess["session_id"],
                            "event_id": ev["event_id"],
                            "tool": ev.get("tool", ""),
                            "preview": (redact_text(ev.get("command", "")) or redact_args(ev.get("args_text", "")))[:140],
                            "error": redact_text(low_err[:120]),
                        }
                    )
                sig = command_signature(ev)
                if ev.get("outcome") == "fail":
                    if sig == last_sig:
                        consec_err += 1
                    else:
                        last_sig = sig
                        consec_err = 1
                    if consec_err == 3:
                        error_loops.append(
                            {
                                "client": sess["client"],
                                "session_id": sess["session_id"],
                                "event_id": ev["event_id"],
                                "signature": sig,
                                "tool": ev.get("tool", ""),
                                "preview": (redact_text(ev.get("command", "")) or redact_args(ev.get("args_text", "")))[:140],
                            }
                        )
                elif ev.get("outcome") == "ok":
                    consec_err = 0
                    last_sig = ""
            elif kind == "user_msg":
                txt = ev.get("text") or ""
                if not txt or RHETORICAL_FP_RE.search(txt):
                    continue
                hits = CORRECTION_RE.findall(txt)
                if hits and (has_prior_tool or idx > 0):
                    h = hashlib.md5(txt.strip().encode("utf-8")).hexdigest()
                    if h in seen_hashes:
                        continue
                    seen_hashes.add(h)
                    start = max(0, idx - window_radius)
                    prior = [
                        {
                            "event_id": pe["event_id"],
                            "kind": pe["kind"],
                            "tool": pe.get("tool", ""),
                            "outcome": pe.get("outcome", "unknown"),
                            "command": redact_text(pe.get("command", ""))[:140],
                            "path": redact_text(pe.get("path", ""))[:120],
                            "args_preview": redact_args(pe.get("args_text", ""))[:140],
                        }
                        for pe in evs[start:idx]
                        if pe.get("kind") in ("pre_tool", "post_tool")
                    ]
                    correction_windows.append(
                        {
                            "window_id": h[:10],
                            "client": sess["client"],
                            "session_id": sess["session_id"],
                            "started_at": sess.get("started_at", ""),
                            "event_id": ev["event_id"],
                            "matched_keywords": sorted({m.lower() for m in hits})[:5],
                            "likely_one_off": bool(TEMP_EXCEPTION_RE.search(txt)),
                            "likely_vague": bool(VAGUE_ONLY_RE.match(txt.strip())),
                            "user_message": redact_text(txt)[:260],
                            "prior_events": prior,
                        }
                    )

    return {
        "total_sessions": len(sessions),
        "correction_windows": correction_windows,
        "user_rejections": rejections,
        "error_loops": error_loops,
        "funnel": {
            "sessions_scanned": len(sessions),
            "correction_windows": len(correction_windows),
            "user_rejections": len(rejections),
            "error_loops": len(error_loops),
        },
    }


def _extract_json_object(raw: str) -> dict[str, Any]:
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in model response")
    obj = json.loads(s[start : end + 1])
    if not isinstance(obj, dict):
        raise ValueError("Top-level JSON must be an object")
    return obj


def translate_with_retries(
    provider: LLMProvider,
    user_prompt: str,
    *,
    max_retries: int = 2,
) -> dict[str, Any]:
    """Call LLMProvider and enforce JSON + DSL schema validation with <= max_retries retries."""
    prompt = user_prompt
    last_err = ""
    for attempt in range(max_retries + 1):
        raw = provider.complete(prompt, system=DSL_SYSTEM_PROMPT)
        try:
            parsed = _extract_json_object(raw)
        except Exception as e:
            last_err = f"JSON parse error: {e}"
            prompt = f"{user_prompt}\n\nPrevious attempt failed with: {last_err}. Return ONLY valid JSON."
            continue

        if parsed.get("enforceable") is False:
            return parsed

        gate = parsed.get("gate")
        errs = validate_gate(gate) if isinstance(gate, dict) else ["Missing 'gate' object"]
        if not errs:
            return parsed
        last_err = "; ".join(errs)
        prompt = f"{user_prompt}\n\nPrevious gate failed schema validation: {last_err}. Fix and return ONLY valid JSON."

    raise ValueError(f"Failed to produce a valid gate after {max_retries + 1} attempts: {last_err}")


def verify_gate_against_cited_event(
    gate: dict[str, Any],
    sessions: list[dict[str, Any]],
    cited_event_id: str,
) -> bool:
    """Code-verify that a mined gate ACTUALLY triggers on the exact historical event it cites."""
    if not cited_event_id:
        return False
    for sess in sessions:
        history: list[dict[str, Any]] = []
        for ev in sess.get("events") or []:
            if ev.get("event_id") == cited_event_id:
                hit, _ = evaluate_gate(gate, ev, history, run_probe=False)
                return hit
            history.append(ev)
    return False


def archive_soft_preference(
    state_dir: Path,
    text: str,
    *,
    reason: str = "",
    session_id: str = "",
) -> dict[str, Any]:
    """Deduplicate and persist soft preferences into JSON + human-readable Markdown card."""
    json_path = state_dir / "soft_preferences.json"
    md_path = state_dir / "soft_preferences.md"
    state_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = json.loads(json_path.read_text(encoding="utf-8-sig")) if json_path.exists() else []
    clean = redact_text(text.strip())[:240]
    key = hashlib.md5(clean.lower().encode("utf-8")).hexdigest()[:12]

    existing = next((it for it in items if it.get("id") == key), None)
    if existing:
        existing["occurrences"] = int(existing.get("occurrences", 1)) + 1
        if session_id and session_id not in (existing.get("sessions") or []):
            existing.setdefault("sessions", []).append(session_id)
        entry = existing
    else:
        entry = {
            "id": key,
            "text": clean,
            "reason": reason or "Not deterministically enforceable",
            "occurrences": 1,
            "sessions": [session_id] if session_id else [],
        }
        items.append(entry)

    json_path.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_lines = [
        "# Personal Soft Preferences (Unenforced)",
        "",
        "> Honest note: These preferences are stylistic or context-ambiguous and are NOT enforced by deterministic hooks.",
        "",
    ]
    for it in sorted(items, key=lambda x: x.get("occurrences", 1), reverse=True):
        md_lines.append(f"- {it['text']} *(软偏好 · 未强制 · seen {it['occurrences']}x — {it['reason']})*")
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return entry


def load_soft_preferences(state_dir: Path) -> list[str]:
    json_path = state_dir / "soft_preferences.json"
    if not json_path.exists():
        return []
    try:
        items = json.loads(json_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    return [f"{it['text']} (seen {it.get('occurrences', 1)}x)" for it in items if isinstance(it, dict) and it.get("text")]


def mine_candidate_from_window(
    window: dict[str, Any],
    provider: LLMProvider,
    sessions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Stage 2: translate ONE redacted correction window into a code-verified candidate gate."""
    # Pre-filter unambiguous noise without wasting LLM tokens
    if window.get("likely_one_off"):
        return {
            "status": "skipped_one_off",
            "window_id": window["window_id"],
            "reason": "Temporary one-off exception phrase detected; not compiled into a permanent gate.",
            "user_message": window["user_message"],
        }
    if window.get("likely_vague"):
        return {
            "status": "soft_preference",
            "window_id": window["window_id"],
            "reason": "Vague/emotional feedback without deterministic tool target",
            "user_message": window["user_message"],
        }

    prompt = (
        "Compile this developer correction into a scargate gate if enforceable:\n"
        + json.dumps(window, ensure_ascii=False, indent=2)
    )
    res = translate_with_retries(provider, prompt, max_retries=2)
    if res.get("is_temporary_exception"):
        return {
            "status": "skipped_one_off",
            "window_id": window["window_id"],
            "reason": res.get("unforceable_reason", "Model classified as one-off temporary exception"),
            "user_message": window["user_message"],
        }
    if res.get("enforceable") is False:
        return {
            "status": "soft_preference",
            "window_id": window["window_id"],
            "reason": res.get("unforceable_reason", "Not deterministically enforceable"),
            "user_message": window["user_message"],
        }

    gate = dict(res["gate"], state="candidate", scope="global", high_risk=False)
    cited_id = res.get("cited_event_id")
    prior_ids = {ev["event_id"] for ev in window.get("prior_events", [])}
    source = [
        s for s in sessions
        if s["client"] == window["client"] and s["session_id"] == window["session_id"]
    ]
    gate["provenance"] = {
        "source": "mined",
        "window_id": window["window_id"],
        "session_id": window["session_id"],
        "client": window["client"],
        "cited_event_id": cited_id,
    }

    if (
        not isinstance(cited_id, str)
        or not cited_id.strip()
        or cited_id not in prior_ids
        or not verify_gate_against_cited_event(gate, source, cited_id)
    ):
        return {
            "status": "discarded_unverified",
            "window_id": window["window_id"],
            "gate_id": gate["id"],
            "reason": "Missing or unverified evidence in this correction window",
        }

    return {"status": "candidate", "window_id": window["window_id"], "gate": gate}


def pin_rule(
    natural_language_rule: str,
    provider: LLMProvider,
    sessions: list[dict[str, Any]],
    *,
    scope: str = "global",
) -> dict[str, Any]:
    """`scar pin "<rule>"`: translate natural language rule to DSL + instant offline backtest."""
    redacted_rule = redact_text(natural_language_rule)
    prompt = f"Compile this explicit user rule into a scargate gate:\nRule: {redacted_rule}"
    res = translate_with_retries(provider, prompt, max_retries=2)

    if res.get("enforceable") is False:
        return {
            "enforceable": False,
            "reason": res.get("unforceable_reason", "Pure style/soft preference"),
            "soft_text": redacted_rule,
        }

    gate = dict(res["gate"], scope=scope, state="candidate", high_risk=False)
    gate["provenance"] = {"source": "pinned", "raw_rule": redacted_rule}
    temporal = backtest_gates_temporal([gate], sessions)
    result = temporal["gates"][0]
    bt = dict(result["overall"], sample_hits=(result["train_samples"] + result["holdout_samples"])[:10])
    return {
        "enforceable": True,
        "gate": gate,
        "backtest": bt,
        "temporal_backtest": temporal,
    }


def parse_agents_md_rules(agents_md_path: Path) -> list[dict[str, Any]]:
    """Extract bulleted/numbered candidate rule lines from an AGENTS.md / CLAUDE.md file."""
    if not agents_md_path.exists():
        return []
    rules: list[dict[str, Any]] = []
    section = "General"
    for idx, line in enumerate(agents_md_path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
        s = line.strip()
        if s.startswith("#"):
            section = s.lstrip("#").strip()
            continue
        m = re.match(r"^(?:[-*]|\d+\.)\s+(.+)$", s)
        if m:
            body = m.group(1).strip()
            if len(body) >= 8:
                rules.append({"line": idx, "section": section, "text": body})
    return rules
