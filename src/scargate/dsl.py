"""Offline DSL schema validation, scope merging, atomic compilation, and project trust."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from scargate import recovery
from scargate.hook_runtime import (
    ACTION_PRIORITY,
    CLIENT_CAPABILITIES,
    MAX_REGEX_LEN,
    WORKSPACE_PRESETS,
    check_gate_client_compatibility,
    compute_project_gates_hash,
    project_compiled_key,
)

VALID_CONDITIONS = {"match", "sequence", "count"}
VALID_ACTIONS = {"deny", "ask", "hint"}
VALID_STATES = {"candidate", "shadow", "enforce", "retired"}
VALID_TRACKS = {"objective", "preference", "soft"}
VALID_SCOPES = {"global", "project"}
VALID_SEQUENCE_MODES = {"require_prior", "require_latest", "forbid_until"}
VALID_WORKSPACE_TYPES = set(WORKSPACE_PRESETS.keys())
MAX_ACTIVE_ENFORCE_BUDGET = 15


def _atomic_write_text(path: Path, text: str, *, newline: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as fp:
            fp.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _parse_structured_file(path: Path, raw: str) -> Any:
    if path.suffix.lower() == ".json":
        return json.loads(raw)
    try:
        import yaml  # type: ignore

        return yaml.safe_load(raw)
    except ImportError as exc:
        raise RuntimeError(f"PyYAML required to read {path.name}; use .json or install PyYAML") from exc


def _dump_structured_file(path: Path, data: Any) -> Path:
    if path.suffix.lower() == ".json":
        _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return path
    try:
        import yaml  # type: ignore

        _atomic_write_text(path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
        return path
    except ImportError:
        actual = path.with_suffix(".json")
        _atomic_write_text(actual, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return actual


def _validate_regex_fields(obj: Any, path_prefix: str, errors: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.endswith("_regex") and isinstance(v, str):
                if len(v) > MAX_REGEX_LEN:
                    errors.append(f"{path_prefix}.{k}: regex exceeds {MAX_REGEX_LEN} chars")
                else:
                    try:
                        re.compile(v)
                    except re.error as e:
                        errors.append(f"{path_prefix}.{k}: invalid regex ({e})")
            else:
                _validate_regex_fields(v, f"{path_prefix}.{k}", errors)
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _validate_regex_fields(item, f"{path_prefix}[{i}]", errors)


SPEC_FIELDS = (
    "match", "trigger", "since_event", "require_event", "arm_event", "release_event", "count_event", "reset_event"
)


def _validate_spec(spec: Any, path: str, errors: list[str]) -> None:
    if not isinstance(spec, dict) or not spec:
        errors.append(f"{path} must be a non-empty object")
        return
    for key, value in spec.items():
        field = f"{path}.{key}"
        if key in ("kind", "tool", "program", "outcome", "args_contains_all", "args_contains_any", "path_globs", "exclude_path_globs"):
            values = value
            if isinstance(value, str) and key in ("kind", "tool", "program", "outcome"):
                values = [value]
            if not isinstance(values, list) or not values or not all(isinstance(v, str) and v.strip() for v in values):
                errors.append(f"{field} must contain non-empty strings in the expected list or scalar format")
            elif key == "kind" and not set(values) <= {"pre_tool", "post_tool", "user_msg", "stop"}:
                errors.append(f"{field} contains an unsupported event kind")
            elif key == "outcome" and not set(values) <= {"ok", "fail", "blocked", "unknown", "incomplete", "unresolved_stop"}:
                errors.append(f"{field} contains an unsupported outcome")
        elif key in ("args_regex", "command_regex", "exclude_command_regex", "text_regex", "not_text_regex"):
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{field} must be a non-empty string")
        elif key == "source":
            if value not in ("output", "error"):
                errors.append(f"{field} must be 'output' or 'error'")
        elif key == "include_shell_writes":
            if not isinstance(value, bool):
                errors.append(f"{field} must be boolean")
        else:
            errors.append(f"Unknown spec field {field}")


def validate_gate(gate: dict[str, Any]) -> list[str]:
    """Validate a single declarative gate dict. Returns a list of human-readable errors."""
    errors: list[str] = []
    if not isinstance(gate, dict):
        return ["Gate must be a mapping/object"]

    gid = gate.get("id")
    if not isinstance(gid, str) or not re.match(r"^[a-z0-9][a-z0-9_-]{1,63}$", gid):
        errors.append("id must match ^[a-z0-9][a-z0-9_-]{1,63}$")

    action = gate.get("action")
    for key, default, allowed in (
        ("action", None, VALID_ACTIONS),
        ("state", "candidate", VALID_STATES),
        ("track", "objective", VALID_TRACKS),
        ("scope", "global", VALID_SCOPES),
    ):
        value = gate.get(key, default)
        if not isinstance(value, str) or value not in allowed:
            errors.append(f"{key} must be one of {sorted(allowed)}")
    if not isinstance(gate.get("reason"), str) or not gate["reason"].strip():
        errors.append("reason must be a non-empty string")

    cond = gate.get("condition")
    if not isinstance(cond, dict) or not isinstance(cond.get("type"), str) or cond["type"] not in VALID_CONDITIONS:
        errors.append(f"condition.type must be one of {sorted(VALID_CONDITIONS)}")
    else:
        ctype = cond["type"]
        for key in SPEC_FIELDS:
            if key in cond:
                _validate_spec(cond[key], f"condition.{key}", errors)
        for key in ("same_signature", "exact_command", "always_require", "auto_release_on_followup"):
            if key in cond and not isinstance(cond[key], bool):
                errors.append(f"condition.{key} must be boolean")
        if "max_blocks_per_arm" in cond and (type(cond["max_blocks_per_arm"]) is not int or cond["max_blocks_per_arm"] < 0):
            errors.append("condition.max_blocks_per_arm must be a non-negative integer")
        if ctype == "match" and not isinstance(cond.get("match"), dict):
            errors.append("match condition requires 'match' object")
        elif ctype == "sequence":
            if not isinstance(cond.get("trigger"), dict):
                errors.append("sequence condition requires 'trigger' object")
            mode = cond.get("mode", "require_prior")
            if not isinstance(mode, str) or mode not in VALID_SEQUENCE_MODES:
                errors.append(f"sequence.mode must be one of {sorted(VALID_SEQUENCE_MODES)}")
            elif mode in ("require_prior", "require_latest"):
                required = cond.get("require_event")
                if not isinstance(required, dict):
                    errors.append(f"sequence({mode}) requires 'require_event' object")
                elif mode == "require_latest" and required.get("kind") not in ("post_tool", ["post_tool"]):
                    errors.append("sequence(require_latest) requires require_event.kind to be 'post_tool'")
            elif mode == "forbid_until":
                if not isinstance(cond.get("arm_event"), dict):
                    errors.append("sequence(forbid_until) requires 'arm_event' object")
                if not isinstance(cond.get("release_event"), dict):
                    errors.append("sequence(forbid_until) requires 'release_event' object (prevents sticky lockout)")
        elif ctype == "count":
            if not isinstance(cond.get("trigger"), dict) or not isinstance(cond.get("count_event"), dict):
                errors.append("count condition requires 'trigger' and 'count_event' objects")
            thr = cond.get("threshold", 3)
            if type(thr) is not int or thr < 1 or thr > 100:
                errors.append("count condition threshold must be int in [1, 100]")

        # P0-7: Enforce per-event action protocol compatibility
        trigger = cond.get("match" if ctype == "match" else "trigger")
        kind = trigger.get("kind", "pre_tool") if isinstance(trigger, dict) else "pre_tool"
        kinds = {k for k in (kind if isinstance(kind, list) else [kind]) if isinstance(k, str)}
        if action == "ask" and not kinds.issubset({"pre_tool"}):
            errors.append("action 'ask' is only supported on pre_tool events")
        if action == "deny" and not kinds.issubset({"pre_tool", "stop"}):
            errors.append("action 'deny' is only supported on pre_tool or stop events")
        if action == "hint" and not kinds.issubset({"pre_tool", "post_tool", "user_msg"}):
            errors.append("action 'hint' is only supported on pre_tool, post_tool, or user_msg events")

    if "resolved_by" in gate:
        _validate_spec(gate["resolved_by"], "resolved_by", errors)
    if "must_allow" in gate:
        controls = gate["must_allow"]
        if not isinstance(controls, list) or not controls:
            errors.append("must_allow must be a non-empty list of pre-tool specs")
        else:
            for i, spec in enumerate(controls):
                _validate_spec(spec, f"must_allow[{i}]", errors)
                if isinstance(spec, dict) and (
                    spec.get("kind", "pre_tool") not in ("pre_tool", ["pre_tool"])
                    or {"outcome", "text_regex", "not_text_regex", "source"}.intersection(spec)
                    or not set(spec) - {"kind", "include_shell_writes"}
                ):
                    errors.append(f"must_allow[{i}] must describe a tool input without result fields")
    for key in ("provenance", "intent"):
        if key in gate and not isinstance(gate[key], dict):
            errors.append(f"{key} must be an object")
    _validate_applies_when(gate.get("applies_when"), errors)
    _validate_regex_fields(gate, "gate", errors)
    if not errors:
        try:
            json.dumps(gate)
        except TypeError as exc:
            errors.append(f"gate contains non-JSON-serializable value: {exc}")
    return errors


def _validate_applies_when(applies_when: Any, errors: list[str]) -> None:
    if applies_when is None:
        return
    if not isinstance(applies_when, dict):
        errors.append("applies_when must be an object")
        return
    lists = {"cwd_globs", "exclude_cwd_globs", "workspace_markers_any", "workspace_markers_none"}
    for key, value in applies_when.items():
        if key in lists:
            if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
                errors.append(f"applies_when.{key} must be a non-empty list of strings")
        elif key not in ("workspace_types", "session_signals_any"):
            errors.append(f"Unknown applies_when field {key}")
    signals = applies_when.get("session_signals_any", [])
    if not isinstance(signals, list):
        errors.append("applies_when.session_signals_any must be a list")
    else:
        for i, signal in enumerate(signals):
            _validate_spec(signal, f"applies_when.session_signals_any[{i}]", errors)
    wtypes = applies_when.get("workspace_types")
    if wtypes is not None:
        if not isinstance(wtypes, list) or not all(str(w).lower() in VALID_WORKSPACE_TYPES for w in wtypes):
            errors.append(f"applies_when.workspace_types must be subset of {sorted(VALID_WORKSPACE_TYPES)}")


def load_gates_dir(gates_dir: Path, scope: str, *, contents: dict[str, bytes] | None = None) -> list[dict[str, Any]]:
    gates: list[dict[str, Any]] = []
    if contents is None and not gates_dir.exists():
        return gates
    files = (gates_dir / name for name in contents) if contents is not None else gates_dir.iterdir()
    for f in sorted(files):
        if f.suffix.lower() not in (".json", ".yaml", ".yml"):
            continue
        raw = contents[f.name].decode("utf-8-sig") if contents is not None else f.read_text(encoding="utf-8-sig")
        data = _parse_structured_file(f, raw)
        items = data if isinstance(data, list) else [data]
        for g in items:
            if isinstance(g, dict):
                gates.append({"state": "candidate", "track": "objective", **g, "scope": scope})
    return gates


def set_gate_mode(gate: dict[str, Any], mode: str) -> None:
    """Keep a temporary hint reversible across CLI and UI changes."""
    if mode == "hint":
        if gate["action"] != "hint":
            gate["original_action"] = gate["action"]
        gate["action"] = "hint"
        gate["state"] = "enforce"
    else:
        if mode == "enforce" and gate["action"] == "hint" and gate.get("original_action") in ("ask", "deny"):
            gate["action"] = gate.pop("original_action")
        gate["state"] = mode


def save_gate(gates_dir: Path, gate: dict[str, Any], fmt: str = "json") -> Path:
    errs = validate_gate(gate)
    if errs:
        raise ValueError(f"Invalid gate {gate.get('id')}: {'; '.join(errs)}")
    ext = ".yaml" if fmt == "yaml" else ".json"
    out = gates_dir / f"{gate['id']}{ext}"
    return _dump_structured_file(out, gate)


def _load_trust_map(state_dir: Path) -> dict[str, str]:
    trust_file = state_dir / "trusted_projects.json"
    if not trust_file.exists():
        return {}
    return json.loads(trust_file.read_text(encoding="utf-8-sig"))


def is_project_trusted(state_dir: Path, project_dir: Path) -> bool:
    current_hash = compute_project_gates_hash(project_dir)
    if not current_hash:
        return True
    data = _load_trust_map(state_dir)
    key = os.path.normcase(os.path.abspath(str(project_dir)))
    return data.get(key) == current_hash


def trust_project(state_dir: Path, project_dir: Path) -> str:
    trust_file = state_dir / "trusted_projects.json"
    current_hash = compute_project_gates_hash(project_dir)
    data = _load_trust_map(state_dir)
    data[os.path.normcase(os.path.abspath(str(project_dir)))] = current_hash
    _atomic_write_text(trust_file, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return current_hash


def merge_and_budget_gates(
    global_gates: list[dict[str, Any]],
    project_gates: list[dict[str, Any]] | None = None,
    *,
    max_enforce_budget: int = MAX_ACTIVE_ENFORCE_BUDGET,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Merge global and project gates enforcing security & budget invariants:
    1. All gates validated; invalid gates skipped with warning.
    2. Project gates NEVER displace/overwrite global gates (same-id project gate coexists with
       `project:<id>` prefix so a repo can never shadow a global rule with a dead matcher!).
    3. Reserve the enforce budget for global gates first, then sort by action severity within each scope.
    """
    warnings: list[str] = []
    merged: list[dict[str, Any]] = []
    global_ids: set[str] = set()

    for g in global_gates:
        g_copy = dict(g)
        g_copy["scope"] = "global"
        g_copy.setdefault("state", "candidate")
        errs = validate_gate(g_copy)
        if errs:
            warnings.append(f"Skipped invalid global gate '{g_copy.get('id', '?')}': {'; '.join(errs)}")
            continue
        global_ids.add(g_copy["id"])
        merged.append(g_copy)

    for pg in project_gates or []:
        p_copy = dict(pg)
        p_copy["scope"] = "project"
        p_copy.setdefault("state", "candidate")
        errs = validate_gate(p_copy)
        if errs:
            warnings.append(f"Skipped invalid project gate '{p_copy.get('id', '?')}': {'; '.join(errs)}")
            continue
        if p_copy["id"] in global_ids:
            warnings.append(
                f"Project gate '{p_copy['id']}' collides with global rule; keeping both (project scoped as 'project:{p_copy['id']}')."
            )
            p_copy["id"] = f"project:{p_copy['id']}"
        merged.append(p_copy)

    enforce_gates = [g for g in merged if g.get("state") == "enforce"]
    non_enforce = [g for g in merged if g.get("state") != "enforce"]

    enforce_gates.sort(
        key=lambda g: (
            1 if g.get("scope") == "global" else 0,
            ACTION_PRIORITY.get(g.get("action", "hint"), 0),
            g.get("id", ""),
        ),
        reverse=True,
    )
    if len(enforce_gates) > max_enforce_budget:
        overflow = enforce_gates[max_enforce_budget:]
        enforce_gates = enforce_gates[:max_enforce_budget]
        for ov in overflow:
            downgraded = dict(ov)
            downgraded["state"] = "shadow"
            non_enforce.append(downgraded)
            warnings.append(
                f"Gate '{ov['id']}' downgraded to shadow due to active enforce budget ({max_enforce_budget})."
            )

    return enforce_gates + non_enforce, warnings


def _project_sources(project: str, approved: str | None, warnings: list[str]) -> tuple[list, list] | None:
    """Check trust and parse only bytes captured during that check."""
    directory = Path(project) / ".scargate"
    gates: dict[str, bytes] = {}
    playbooks: dict[str, bytes] = {}
    if not approved and not directory.is_dir():
        return None
    current = compute_project_gates_hash(project, contents=gates, playbook_contents=playbooks)
    if not current or current != approved:
        if current or approved:
            warnings.append(f'Untrusted project gates and playbooks at {directory} skipped. Review and run `scar trust "{project}"`.')
        return None
    return (
        load_gates_dir(directory / "gates", "project", contents=gates),
        recovery.load_playbooks_dir(directory / "playbooks", "project", contents=playbooks, warnings=warnings),
    )


def load_trusted_rules(state_dir: Path, project_dir: Path | None = None) -> tuple[list[dict], list[dict], list[str]]:
    """Load editable sources with the same identities as the compiler, before enforcing its budget."""
    warnings = []
    gates = load_gates_dir(state_dir / "gates", "global")
    playbooks = recovery.load_playbooks_dir(state_dir / "playbooks", "global", warnings=warnings)
    local_gates, local_pbs = [], []
    if project_dir is not None:
        project = os.path.normcase(os.path.abspath(project_dir))
        local_gates, local_pbs = _project_sources(project, _load_trust_map(state_dir).get(project), warnings) or ([], [])
    merged, issues = merge_and_budget_gates(gates, local_gates, max_enforce_budget=len(gates) + len(local_gates))
    return merged, recovery.merge_playbooks(playbooks, local_pbs), warnings + issues


def compile_gates(
    state_dir: Path,
    *,
    project_dir: Path | None = None,
    mode: str | None = None,
    client_modes: dict[str, str] | None = None,
    max_enforce_budget: int | None = None,
    observe_only: bool | None = None,
) -> tuple[Path, list[dict[str, Any]], list[str]]:
    """Compile a global baseline and bind each project cache to it and to the approved content."""
    global_path = state_dir / "compiled_gates.json"
    previous = {}
    if global_path.exists():
        try:
            previous = json.loads(global_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            pass
    prev_budget = previous.get("max_enforce_budget")
    if max_enforce_budget is None:
        effective_budget = prev_budget if type(prev_budget) is int and prev_budget >= 1 else MAX_ACTIVE_ENFORCE_BUDGET
    else:
        effective_budget = max_enforce_budget
    effective_observe = previous.get("observe_only") is True if observe_only is None else bool(observe_only)
    modes = {**previous.get("client_modes", {}), **(client_modes or {})}
    global_gates = load_gates_dir(state_dir / "gates", scope="global")
    baseline, warnings = merge_and_budget_gates(global_gates, max_enforce_budget=effective_budget)
    playbooks = recovery.load_playbooks_dir(state_dir / "playbooks", "global", warnings=warnings)
    recovery.refresh_compiled_stats(state_dir, baseline, playbooks, warnings)
    payload = {
        "schema_version": 1,
        "mode": mode or previous.get("mode", "shadow"),
        "client_modes": modes,
        "max_enforce_budget": effective_budget,
        "gates": baseline,
        "playbooks": playbooks,
    }
    if effective_observe:
        payload["observe_only"] = True
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(global_path, raw)
    global_hash = hashlib.sha256(raw.encode()).hexdigest()
    out_path, merged = global_path, baseline
    selected = os.path.normcase(os.path.abspath(project_dir)) if project_dir is not None else None
    trust = _load_trust_map(state_dir)
    cache_dir = state_dir / "compiled"
    active = set()
    for project in sorted(set(trust) | ({selected} if selected else set())):
        approved = trust.get(project)
        try:
            sources = _project_sources(project, approved, warnings)
            if sources is None:
                continue
            local, local_pbs = sources
            combined, issues = merge_and_budget_gates(global_gates, local, max_enforce_budget=effective_budget)
            combined_pbs = recovery.merge_playbooks(playbooks, local_pbs)
            for pb in combined_pbs[len(playbooks):]:
                pb["project_dir"] = project
            recovery.refresh_compiled_stats(state_dir, combined, combined_pbs[len(playbooks):], warnings, Path(project))
        except Exception as exc:
            warnings.append(f"Skipped project {project}: {exc}")
            continue
        warnings.extend(f"{project}: {issue}" for issue in issues if issue not in warnings)
        cache = cache_dir / f"{project_compiled_key(project)}.json"
        compiled = dict(payload, gates=combined, playbooks=combined_pbs, project_dir=project,
                        project_hash=approved, global_hash=global_hash)
        _atomic_write_text(cache, json.dumps(compiled, ensure_ascii=False, indent=2) + "\n")
        active.add(cache)
        if selected == project:
            out_path, merged = cache, combined

    for cache in cache_dir.glob("*.json"):
        if cache not in active and re.fullmatch(r"[0-9a-f]{16}\.json", cache.name):
            cache.unlink(missing_ok=True)
    return out_path, merged, warnings


def summarize_client_compatibility(
    gates: list[dict[str, Any]],
    clients: tuple[str, ...] = ("qoder", "claude", "antigravity", "codex", "dsh", "cursor"),
) -> dict[str, list[dict[str, Any]]]:
    """Build per-client supported/unsupported gate matrix (honest reporting, never silent degradation)."""
    matrix: dict[str, list[dict[str, Any]]] = {}
    for client in clients:
        if client not in CLIENT_CAPABILITIES:
            continue
        caps = CLIENT_CAPABILITIES[client]
        rows: list[dict[str, Any]] = []
        for g in gates:
            if g.get("state") == "retired":
                continue
            ok, reasons = check_gate_client_compatibility(g, client)
            notes: list[str] = []
            if ok and g.get("action") == "hint" and "pre_inline_hint" not in caps and "post_inline_hint" in caps:
                cond = g.get("condition") or {}
                trig = cond.get("match") if cond.get("type") == "match" else cond.get("trigger")
                tk = (trig or {}).get("kind", "pre_tool")
                tks = {tk} if isinstance(tk, str) else set(tk or ["pre_tool"])
                if "pre_tool" in tks:
                    notes.append("deferred to post-tool next-step context (post_inline_hint)")
            row: dict[str, Any] = {
                "gate_id": g.get("id", "unknown"),
                "state": g.get("state", "shadow"),
                "action": g.get("action", "hint"),
                "supported": ok,
                "reasons": reasons,
            }
            if notes:
                row["notes"] = notes
            rows.append(row)
        matrix[client] = rows
    return matrix
