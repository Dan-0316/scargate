"""Declarative recovery instructions and offline discovery from verified interventions."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from scargate import lifecycle
from scargate.hook_runtime import parse_shell_command
from scargate.providers import LLMProvider
from scargate.redact import redact_text

_STATES = ("candidate", "approved", "shadow", "retired")
_SOURCES = ("verified_trajectory", "user_explicit", "contrastive_trajectory", "ai_autonomous", "team_pack")
_TIERS = ("L1_local_recovery", "L2_workspace_pass", "L3_verified")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")


def _line(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not _CONTROL.search(value)


def validate_playbook(pb: dict) -> list[str]:
    if not isinstance(pb, dict):
        return ["Playbook must be an object"]
    errors = []
    if not isinstance(pb.get("id"), str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,63}", pb["id"]):
        errors.append("id must match ^[a-z0-9][a-z0-9_-]{1,63}$")
    ids = pb.get("gate_ids")
    if not isinstance(ids, list) or not ids or not all(_line(gid) for gid in ids):
        errors.append("gate_ids must be a non-empty list of non-empty strings")
    if not _line(pb.get("title")) or len(pb["title"]) > 120:
        errors.append("title must contain 1..120 characters on one line")
    steps = pb.get("steps")
    if (not isinstance(steps, list) or not 1 <= len(steps) <= 4
            or not all(_line(step) and len(step) <= 140 for step in steps)):
        errors.append("steps must contain 1..4 non-empty single-line strings of at most 140 characters")
    if pb.get("state", "candidate") not in _STATES:
        errors.append(f"state must be one of {_STATES}")
    if pb.get("scope", "global") not in ("global", "project"):
        errors.append("scope must be global or project")
    for field in ("ask_tip", "verify_hint"):
        if field in pb and (not isinstance(pb[field], str) or len(pb[field]) > 140 or _CONTROL.search(pb[field])):
            errors.append(f"{field} must be a single-line string of at most 140 characters")
    if "applies_when" in pb:
        from scargate.dsl import _validate_applies_when, _validate_regex_fields

        _validate_applies_when(pb["applies_when"], errors)
        _validate_regex_fields(pb["applies_when"], "applies_when", errors)
    if "provenance" in pb:
        provenance = pb["provenance"]
        if not isinstance(provenance, dict):
            errors.append("provenance must be an object")
        else:
            if provenance.get("source") not in _SOURCES:
                errors.append(f"provenance.source must be one of {_SOURCES}")
            if provenance.get("evidence_tier") not in _TIERS:
                errors.append(f"provenance.evidence_tier must be one of {_TIERS}")
            origins = provenance.get("origin_sessions", [])
            if not isinstance(origins, list) or not all(_line(sid) for sid in origins):
                errors.append("provenance.origin_sessions must be a list of session IDs")
    if "stats" in pb:
        stats = pb["stats"]
        if not isinstance(stats, dict):
            errors.append("stats must be an object")
        else:
            for key in ("verified_recoveries", "failed_recoveries"):
                if type(stats.get(key)) is not int or stats[key] < 0:
                    errors.append(f"stats.{key} must be a non-negative integer")
            if "last_verified_ts" in stats and not isinstance(stats["last_verified_ts"], str):
                errors.append("stats.last_verified_ts must be a timestamp string")
    if not errors:
        try:
            json.dumps(pb)
        except TypeError as exc:
            errors.append(f"playbook contains non-JSON-serializable value: {exc}")
    return errors


def _documents(directory: Path, contents: dict[str, bytes] | None = None, *, warnings=None):
    from scargate.dsl import _parse_structured_file

    if contents is None and not directory.is_dir():
        return
    paths = (directory / name for name in contents) if contents is not None else directory.iterdir()
    for path in sorted(paths):
        if path.suffix.lower() not in (".json", ".yaml", ".yml"):
            continue
        try:
            raw = contents[path.name] if contents is not None else path.read_bytes()
            document = _parse_structured_file(path, raw.decode("utf-8-sig"))
        except Exception as exc:
            if warnings is None:
                raise
            warnings.append(f"Skipped unreadable playbook {path.name}: {exc}")
            continue
        yield path, document


def load_playbooks_dir(
    playbooks_dir: Path, scope: str, *, contents: dict[str, bytes] | None = None, warnings: list[str] | None = None,
) -> list[dict]:
    playbooks = []
    issues = warnings if warnings is not None else []
    for path, doc in _documents(playbooks_dir, contents, warnings=issues):
        for item in doc if isinstance(doc, list) else [doc]:
            errors = validate_playbook(item)
            if errors:
                issues.append(f"Skipped invalid {scope} playbook in {path.name}: {'; '.join(errors)}")
                continue
            playbooks.append({"state": "candidate", **item, "scope": scope})
    return playbooks


def save_playbook(playbooks_dir: Path, pb: dict) -> Path:
    from scargate.dsl import _dump_structured_file

    errors = validate_playbook(pb)
    if errors:
        raise ValueError("Invalid playbook: " + "; ".join(errors))
    # Preserve YAML and sibling definitions when approving or retiring a team pack.
    target = playbooks_dir / f"{pb['id']}.json"
    matches = []
    for path, doc in _documents(playbooks_dir):
        for item in doc if isinstance(doc, list) else [doc]:
            if isinstance(item, dict) and item.get("id") == pb["id"]:
                matches.append((path, doc, item))
    if len(matches) > 1:
        raise ValueError(f"Multiple definitions of playbook {pb['id']}")
    if matches:
        path, doc, item = matches[0]
        item.clear()
        item.update(pb)
        return _dump_structured_file(path, doc)
    if target.exists():
        raise ValueError(f"Refusing to overwrite unrelated playbook file {target.name}")
    return _dump_structured_file(target, pb)


def merge_playbooks(global_pbs: list[dict], project_pbs: list[dict]) -> list[dict]:
    merged = [{"state": "candidate", **pb, "scope": "global"} for pb in global_pbs if not validate_playbook(pb)]
    global_ids = {pb["id"] for pb in merged}
    for pb in project_pbs:
        if not validate_playbook(pb):
            local = {"state": "candidate", **pb, "scope": "project"}
            if pb["id"] in global_ids:
                local["id"] = "project:" + pb["id"]
            merged.append(local)
    return merged


def refresh_compiled_stats(
    state_dir: Path, gates: list[dict], playbooks: list[dict], warnings: list[str], project_dir: Path | None = None,
) -> None:
    """Overlay observed ranking data on compiled copies without mutating any trusted source."""
    if not playbooks:
        return
    try:
        ledger = lifecycle._read_jsonl(state_dir / "ledger.jsonl")
        ids = {pb["id"] for pb in playbooks}
        if not any(row.get("playbook_id") in ids for row in ledger):
            return
        feedback = lifecycle.load_feedback_map(state_dir)
        pb_feedback = lifecycle.load_playbook_feedback_map(state_dir)
        gates_acc = lifecycle.compute_gate_accounting(gates, ledger, state_dir=state_dir, feedback_map=feedback)
        stats = lifecycle.compute_playbook_accounting(
            playbooks, ledger, gates_acc, feedback_map=feedback, playbook_feedback_map=pb_feedback,
            state_dir=state_dir, project_dir=project_dir,
        )
        by_id = {row["playbook_id"]: row for row in stats["playbooks"]}
        for pb in playbooks:
            row = by_id[pb["id"]]
            if row["verified_recoveries"] + row["failed_recoveries"]:
                pb["stats"] = {k: row[k] for k in ("verified_recoveries", "failed_recoveries")}
    except Exception as exc:
        warnings.append(f"Could not refresh playbook ranking from history: {exc}")


def build_manual_playbook(
    gate_id: str, pb_id: str, title: str, steps: list[str], *, ask_tip: str | None = None,
    verify_hint: str | None = None, scope: str = "global", approve: bool = False,
) -> dict:
    pb = {
        "id": pb_id, "gate_ids": [gate_id], "title": title, "steps": steps, "scope": scope,
        "state": "approved" if approve else "candidate",
        "provenance": {"source": "user_explicit", "evidence_tier": "L1_local_recovery"},
    }
    if ask_tip is not None:
        pb["ask_tip"] = ask_tip
    if verify_hint is not None:
        pb["verify_hint"] = verify_hint
    errors = validate_playbook(pb)
    if errors:
        raise ValueError("Invalid playbook: " + "; ".join(errors))
    return pb


_CHECK = re.compile(
    r"^(?:pytest|unittest|tox|(?:python\d*(?:\.\d+)? (?:-m (?:pytest|unittest|build)|"
    r"(?:test|check|build)(?:[_-][\w.-]+)?\.py))|"
    r"(?:make|npm|pnpm|yarn|cargo|go|dotnet|ruff|mvn|gradle)(?: run)? (?:test|check|build))\b",
    re.IGNORECASE,
)
_ABSOLUTE = re.compile(r"(?:[a-zA-Z]:[\\/]|\\\\|(?<![\w.])/|<HOME>)")
_SECRET = re.compile(r"(?i)\b(?:api[_-]?key|password|passwd|token|secret|bearer)\b[\s=:]")


def _safe_name(path: str) -> str:
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    if re.fullmatch(r"[\w.-]{1,64}", name) and redact_text(name) == name:
        return name
    return ""


_SAFE_SUBCOMMANDS = frozenset(
    {"-m", "pytest", "unittest", "test", "check", "build", "run", "sync", "lint", "fmt", "typecheck", "verify"}
)
_SAFE_BOOL_FLAG = re.compile(r"^--?[a-zA-Z0-9][a-zA-Z0-9._-]{0,31}$")
_SAFE_KV_FLAG = re.compile(r"^--([a-zA-Z][a-zA-Z0-9_-]{0,23})=([a-zA-Z0-9._-]{1,32})$")
_SAFE_KV_KEYS = frozenset(
    {"target", "profile", "mode", "format", "level", "log-level", "tb", "color", "maxfail", "workers", "jobs", "suite", "config"}
)
_SENSITIVE_FLAG = re.compile(
    r"(?i)(?:pwd|otp|pin|cvv|ssn|token|key|secret|pass|auth|cookie|header|cred|env|url|uri|host|user|email|bearer|sig|jwt|pat|session)"
)


def _is_safe_flag(arg: str) -> bool:
    if _ABSOLUTE.search(arg) or redact_text(arg) != arg:
        return False
    m = _SAFE_KV_FLAG.fullmatch(arg)
    if m:
        key = m.group(1).lower()
        return key in _SAFE_KV_KEYS and not _SENSITIVE_FLAG.search(key)
    if _SAFE_BOOL_FLAG.fullmatch(arg):
        return not _SENSITIVE_FLAG.search(arg)
    return False


def _describe_action(event: dict) -> tuple[str, bool]:
    """Summarize only the executable and safe operands. Never copy free-form args, output or patches."""
    tool = event.get("tool")
    if tool in ("edit", "write"):
        target = event.get("path") or next(iter(event.get("write_targets") or []), "")
        name = _safe_name(target)
        return (f"Update {name}." if name else "Update the safe alternative file."), False
    if tool != "shell":
        return "", False
    segments = event.get("command_segments")
    if segments is None:
        segments, _ = parse_shell_command(event.get("command", ""))
    if len(segments) != 1:
        return "", False
    tokens = segments[0]
    prefix = []
    if tokens[:2] in (["uv", "run"], ["poetry", "run"]):
        prefix = tokens[:2]
        tokens = tokens[2:]
    if not tokens:
        return "", False
    program = _safe_name(tokens[0]).removesuffix(".exe")
    python = re.fullmatch(r"python\d*(?:\.\d+)?", program)
    if not python and program not in {"pytest", "tox", "make", "npm", "pnpm", "yarn", "cargo", "go",
                                     "dotnet", "ruff", "mvn", "gradle", "node", "bash", "sh"}:
        return "", False
    args = tokens[1:]
    if any(arg in ("--help", "-h", "--version", "--co", "--collect-only", "--dry-run") for arg in args):
        return "", False
    words = [program]
    for arg in args[:5]:
        if arg in _SAFE_SUBCOMMANDS or _is_safe_flag(arg):
            words.append(arg)
        elif arg.endswith((".py", ".js", ".sh")) and (name := _safe_name(arg)):
            # Preserve a runnable test target without exposing a checkout path.
            parent = arg.replace("\\", "/").rpartition("/")[0]
            words.append("tests/" + name if parent.rsplit("/", 1)[-1] == "tests" else name)
        else:
            break
    if (python or program in ("node", "bash", "sh")) and (len(words) == 1 or words[-1] == "-m"):
        return "", False
    command = " ".join(words)
    return f"Run {' '.join(prefix + words)}.", bool(_CHECK.match(command))


def _recovery_steps(kind: str, actions: list[tuple[str, bool]], prerequisite: str) -> list[str]:
    recovery, _ = actions[-1]
    if kind == "sequence":
        return [prerequisite or "Complete the required prerequisite.",
                "Confirm the latest result meets the gate before retrying the blocked operation."]
    if kind == "count":
        return ["Stop repeating the failing command and inspect its last error.",
                recovery or "Fix the cause and try the corrected operation once."]
    alternative = next((step for step, _ in reversed(actions) if step.startswith("Update ")), "")
    steps = [alternative or recovery or "Use the permitted alternative described by the gate."]
    if recovery and recovery not in steps:
        steps.append(recovery)
    return steps


_CMD_TOKEN = re.compile(
    r"\b(?:python\d*(?:\.\d+)?|pytest|unittest|tox|uv|poetry|pip|npm|pnpm|yarn|make|cargo|go|dotnet|ruff|mvn|gradle|node|bash|sh|curl|wget|rm|chmod|git)\b"
    r"|\b[\w.-]+\.(?:py|sh|js|ts|ps1|cmd|bat)\b",
    re.IGNORECASE,
)


def _command_tokens(texts: list[str]) -> set[str]:
    return {m.group(0).lower() for text in texts for m in _CMD_TOKEN.finditer(text)}


def _polish_steps(provider: LLMProvider, pb: dict, trace: list[dict]) -> list[str]:
    prompt = json.dumps({"trace": trace, "steps": pb["steps"]}, ensure_ascii=False)
    raw = provider.complete(
        redact_text(prompt),
        system='Polish only these recovery steps without adding commands. Return JSON {"steps":["..."]} only.',
    )
    result = json.loads(raw)
    if not isinstance(result, dict) or set(result) != {"steps"} or validate_playbook({**pb, **result}):
        raise ValueError("Invalid recovery steps")
    allowed_cmds = _command_tokens(pb["steps"] + [str(item.get("action") or "") for item in trace])
    for step in result["steps"]:
        if len(step) > 140 or _ABSOLUTE.search(step) or _SECRET.search(step) or redact_text(step) != step:
            raise ValueError("Unsafe or oversized recovery step")
        if not _command_tokens([step]).issubset(allowed_cmds):
            raise ValueError("Polished step introduced an unobserved command or script")
    return result["steps"]


def mine_recovery_playbooks(
    state_dir: Path, gates: list[dict], *, sessions=None, provider: LLMProvider | None = None,
    project_dir: Path | None = None,
) -> dict:
    """Propose one reproducible, highest-evidence organic recovery per gate. Never auto-approve."""
    ledger = lifecycle._read_jsonl(state_dir / "ledger.jsonl")
    events = {}
    if sessions is None:
        for row in ledger:
            sid = row.get("session_id", "")
            if sid not in events:
                events[sid] = lifecycle.load_session_events(state_dir, sid)
    elif isinstance(sessions, dict):
        events = sessions
    else:
        for session in sessions:
            events.setdefault(session["session_id"], []).extend(session["events"])
    accounting = lifecycle.compute_gate_accounting(
        gates, ledger, session_events_by_id=events, feedback_map=lifecycle.load_feedback_map(state_dir),
    )
    by_gate = {g["id"]: g for g in gates}
    selected = {}
    origins = {}
    warnings = []
    verified = skipped = 0
    for record in accounting["evidence_records"]:
        if record["verdict"] != "verified_save":
            continue
        if record.get("recovery_source") == "playbook_guided" or record.get("playbook_id"):
            skipped += 1
            continue
        sid, gid = record["session_id"], record["gate_id"]
        turn = [event for event in events[sid] if not record["client"] or not event.get("client")
                or event["client"] == record["client"]]
        positions = {e["event_id"]: i for i, e in enumerate(turn) if e.get("event_id")}
        start = positions[record["event_id"]]
        end = positions[record["events"]["recovery"]["event_id"]]
        blocked, recovered = turn[start], turn[end]
        cwd = blocked.get("cwd")
        if project_dir and (not cwd or not Path(cwd).resolve().is_relative_to(project_dir.resolve())):
            continue
        if cwd and recovered.get("cwd") and recovered["cwd"] != cwd:
            continue
        # Reject mixed organic+guided turns: any guided intervention between block and recovery taints organic discovery.
        if any(
            ev.get("recovery_source") == "playbook_guided" or bool(ev.get("playbook_id"))
            for ev in turn[start:end + 1]
        ):
            skipped += 1
            continue
        # Use the last six events before the successful action. Stop may exist only in a legacy ledger.
        window = turn[max(start + 1, end - 6):end + 1]
        prerequisite_id = (record["events"]["prerequisite"] or {}).get("event_id")
        prerequisite = ""
        actions = []
        trace = [{"kind": blocked["kind"], "action": _describe_action(blocked)[0], "outcome": "blocked"}]
        for ev in window:
            if cwd and ev.get("cwd") and ev["cwd"] != cwd:
                continue
            action, check = _describe_action(ev)
            trace.append({"kind": ev["kind"], "action": action, "outcome": ev.get("outcome")})
            if lifecycle._successful_post(ev):
                actions.append((action, check))
                if ev.get("event_id") == prerequisite_id:
                    prerequisite = action
        trace.append({"kind": "stop", "outcome": "ok"})
        tier = "L2_workspace_pass" if any(passed for _, passed in actions) else "L1_local_recovery"
        verified += 1
        origins.setdefault(gid, set()).add(hashlib.sha256(sid.encode()).hexdigest()[:16])
        if gid not in selected or selected[gid][0] < tier:
            steps = _recovery_steps(by_gate[gid]["condition"]["type"], actions, prerequisite)
            selected[gid] = tier, steps, trace

    candidates = []
    for gid, (tier, steps, trace) in sorted(selected.items()):
        slug = gid.replace(":", "-")
        if len(slug) > 56:
            slug = slug[:47] + "-" + hashlib.sha256(gid.encode()).hexdigest()[:8]
        gate = by_gate[gid]
        pb = {
            "id": "recover-" + slug, "gate_ids": [gid], "title": f"Recover from {gid}",
            "state": "candidate", "scope": "project" if project_dir else gate.get("scope", "global"),
            "steps": steps,
            "provenance": {"source": "verified_trajectory", "evidence_tier": tier,
                           "origin_sessions": sorted(origins[gid])},
        }
        if provider is not None:
            try:
                pb["steps"] = _polish_steps(provider, pb, trace)
            except Exception:
                warnings.append(f"Using deterministic steps for {gid}: provider unavailable or invalid response.")
        errors = validate_playbook(pb)
        if errors:
            warnings.append(f"Skipped {gid}: {'; '.join(errors)}")
        else:
            candidates.append(pb)
    return {"candidates": candidates, "warnings": warnings, "verified_saves": verified, "skipped_guided": skipped}
