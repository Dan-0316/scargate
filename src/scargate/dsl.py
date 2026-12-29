"""Offline DSL schema validation, scope merging, atomic compilation, and project trust."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from scargate.hook_runtime import (
    ACTION_PRIORITY,
    CLIENT_CAPABILITIES,
    MAX_REGEX_LEN,
    WORKSPACE_PRESETS,
    check_gate_client_compatibility,
    project_compiled_key,
)

VALID_CONDITIONS = {"match", "sequence", "count"}
VALID_ACTIONS = {"deny", "ask", "hint"}
VALID_STATES = {"candidate", "shadow", "enforce", "retired"}
VALID_TRACKS = {"objective", "preference", "soft"}
VALID_SCOPES = {"global", "project"}
VALID_SEQUENCE_MODES = {"require_prior", "forbid_until"}
VALID_WORKSPACE_TYPES = set(WORKSPACE_PRESETS.keys())
MAX_ACTIVE_ENFORCE_BUDGET = 15


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _load_structured_file(path: Path) -> Any:
    raw = path.read_text(encoding="utf-8-sig")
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
            if k.endswith("_regex") and isinstance(v, str):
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


def _trigger_kinds(cond: dict[str, Any]) -> set[str]:
    ctype = cond.get("type")
    if ctype == "match":
        k = (cond.get("match") or {}).get("kind", "pre_tool")
    else:
        k = (cond.get("trigger") or {}).get("kind", "pre_tool")
    return {k} if isinstance(k, str) else set(k or ["pre_tool"])


def validate_gate(gate: dict[str, Any]) -> list[str]:
    """Validate a single declarative gate dict. Returns a list of human-readable errors."""
    errors: list[str] = []
    if not isinstance(gate, dict):
        return ["Gate must be a mapping/object"]

    gid = gate.get("id")
    if not isinstance(gid, str) or not re.match(r"^[a-z0-9][a-z0-9_-]{1,63}$", gid):
        errors.append("id must match ^[a-z0-9][a-z0-9_-]{1,63}$")

    action = gate.get("action")
    if action not in VALID_ACTIONS:
        errors.append(f"action must be one of {sorted(VALID_ACTIONS)}")
    if gate.get("state", "candidate") not in VALID_STATES:
        errors.append(f"state must be one of {sorted(VALID_STATES)}")
    if gate.get("track", "objective") not in VALID_TRACKS:
        errors.append(f"track must be one of {sorted(VALID_TRACKS)}")
    if gate.get("scope", "global") not in VALID_SCOPES:
        errors.append(f"scope must be one of {sorted(VALID_SCOPES)}")
    if not isinstance(gate.get("reason"), str) or not gate["reason"].strip():
        errors.append("reason must be a non-empty string")

    cond = gate.get("condition")
    if not isinstance(cond, dict) or cond.get("type") not in VALID_CONDITIONS:
        errors.append(f"condition.type must be one of {sorted(VALID_CONDITIONS)}")
    else:
        ctype = cond["type"]
        if ctype == "match" and not isinstance(cond.get("match"), dict):
            errors.append("match condition requires 'match' object")
        elif ctype == "sequence":
            if not isinstance(cond.get("trigger"), dict):
                errors.append("sequence condition requires 'trigger' object")
            mode = cond.get("mode", "require_prior")
            if mode not in VALID_SEQUENCE_MODES:
                errors.append(f"sequence.mode must be one of {sorted(VALID_SEQUENCE_MODES)}")
            elif mode == "require_prior" and not isinstance(cond.get("require_event"), dict):
                errors.append("sequence(require_prior) requires 'require_event' object")
            elif mode == "forbid_until":
                if not isinstance(cond.get("arm_event"), dict):
                    errors.append("sequence(forbid_until) requires 'arm_event' object")
                if not isinstance(cond.get("release_event"), dict):
                    errors.append("sequence(forbid_until) requires 'release_event' object (prevents sticky lockout)")
        elif ctype == "count":
            if not isinstance(cond.get("trigger"), dict) or not isinstance(cond.get("count_event"), dict):
                errors.append("count condition requires 'trigger' and 'count_event' objects")
            thr = cond.get("threshold", 3)
            if not isinstance(thr, int) or thr < 1 or thr > 100:
                errors.append("count condition threshold must be int in [1, 100]")

        # P0-7: Enforce per-event action protocol compatibility
        kinds = _trigger_kinds(cond)
        if action == "ask" and not kinds.issubset({"pre_tool"}):
            errors.append("action 'ask' is only supported on pre_tool events")
        if action == "deny" and not kinds.issubset({"pre_tool", "stop"}):
            errors.append("action 'deny' is only supported on pre_tool or stop events")

    applies_when = gate.get("applies_when")
    if applies_when is not None:
        if not isinstance(applies_when, dict):
            errors.append("applies_when must be an object")
        else:
            wtypes = applies_when.get("workspace_types")
            if wtypes is not None:
                if not isinstance(wtypes, list) or not all(str(w).lower() in VALID_WORKSPACE_TYPES for w in wtypes):
                    errors.append(f"applies_when.workspace_types must be subset of {sorted(VALID_WORKSPACE_TYPES)}")

    _validate_regex_fields(gate, "gate", errors)
    return errors


def load_gates_dir(gates_dir: Path, scope: str) -> list[dict[str, Any]]:
    gates: list[dict[str, Any]] = []
    if not gates_dir.exists():
        return gates
    for f in sorted(gates_dir.iterdir()):
        if f.suffix.lower() not in (".json", ".yaml", ".yml"):
            continue
        data = _load_structured_file(f)
        items = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
        for g in items:
            if isinstance(g, dict):
                g_copy = dict(g)
                g_copy["scope"] = scope
                g_copy.setdefault("state", "candidate")
                g_copy.setdefault("track", "objective")
                gates.append(g_copy)
    return gates


def save_gate(gates_dir: Path, gate: dict[str, Any], fmt: str = "json") -> Path:
    errs = validate_gate(gate)
    if errs:
        raise ValueError(f"Invalid gate {gate.get('id')}: {'; '.join(errs)}")
    ext = ".yaml" if fmt == "yaml" else ".json"
    out = gates_dir / f"{gate['id']}{ext}"
    return _dump_structured_file(out, gate)


def compute_project_gates_hash(project_dir: Path) -> str:
    """Deterministic content hash over project `.scargate/gates/` for first-time trust verification."""
    gates_dir = project_dir / ".scargate" / "gates"
    h = hashlib.sha256()
    if not gates_dir.exists():
        return ""
    for f in sorted(gates_dir.iterdir()):
        if f.is_file() and f.suffix.lower() in (".json", ".yaml", ".yml"):
            h.update(f.name.encode("utf-8"))
            h.update(b"\0")
            h.update(f.read_bytes())
            h.update(b"\0")
    return h.hexdigest()[:16]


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
    3. Budget <= `max_enforce_budget`: sorted by action severity first (deny > ask > hint),
       protecting global deny gates from being crowded out by project hints.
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

    # Sort by severity FIRST (deny > ask > hint), then global safety preference, then id
    enforce_gates.sort(
        key=lambda g: (
            ACTION_PRIORITY.get(g.get("action", "hint"), 0),
            1 if g.get("scope") == "global" else 0,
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


def compile_gates(
    state_dir: Path,
    *,
    project_dir: Path | None = None,
    mode: str = "shadow",
    max_enforce_budget: int = MAX_ACTIVE_ENFORCE_BUDGET,
) -> tuple[Path, list[dict[str, Any]], list[str]]:
    """Atomically compile gates ONLY into trusted `state_dir` (NEVER inside repo `cwd`)."""
    global_gates = load_gates_dir(state_dir / "gates", scope="global")
    project_gates: list[dict[str, Any]] = []
    warnings: list[str] = []

    if project_dir is not None:
        if is_project_trusted(state_dir, project_dir):
            project_gates = load_gates_dir(project_dir / ".scargate" / "gates", scope="project")
        else:
            warnings.append(
                f"Untrusted project gates at {project_dir / '.scargate' / 'gates'} skipped; run `scar trust` first."
            )

    merged, merge_warns = merge_and_budget_gates(global_gates, project_gates, max_enforce_budget=max_enforce_budget)
    warnings.extend(merge_warns)

    if project_dir is not None:
        pkey = project_compiled_key(str(project_dir))
        out_path = state_dir / "compiled" / f"{pkey}.json"
    else:
        out_path = state_dir / "compiled_gates.json"

    payload = {
        "schema_version": 1,
        "mode": mode,
        "max_enforce_budget": max_enforce_budget,
        "gates": merged,
    }
    _atomic_write_text(out_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

    # P1 fix: refresh all previously compiled trusted projects whenever global rules are recompiled
    if project_dir is None:
        for proj_str in _load_trust_map(state_dir):
            p = Path(proj_str)
            if p.exists() and is_project_trusted(state_dir, p):
                pgs = load_gates_dir(p / ".scargate" / "gates", scope="project")
                m_proj, _ = merge_and_budget_gates(global_gates, pgs, max_enforce_budget=max_enforce_budget)
                pkey = project_compiled_key(str(p))
                _atomic_write_text(
                    state_dir / "compiled" / f"{pkey}.json",
                    json.dumps(
                        {"schema_version": 1, "mode": mode, "max_enforce_budget": max_enforce_budget, "gates": m_proj},
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n",
                )

    return out_path, merged, warnings


def summarize_client_compatibility(
    gates: list[dict[str, Any]],
    clients: tuple[str, ...] = ("qoder", "claude", "antigravity", "codex"),
) -> dict[str, list[dict[str, Any]]]:
    """Build per-client supported/unsupported gate matrix (honest reporting, never silent degradation)."""
    matrix: dict[str, list[dict[str, Any]]] = {}
    for client in clients:
        if client not in CLIENT_CAPABILITIES:
            continue
        rows: list[dict[str, Any]] = []
        for g in gates:
            if g.get("state") == "retired":
                continue
            ok, reasons = check_gate_client_compatibility(g, client)
            rows.append(
                {
                    "gate_id": g.get("id", "unknown"),
                    "state": g.get("state", "shadow"),
                    "action": g.get("action", "hint"),
                    "supported": ok,
                    "reasons": reasons,
                }
            )
        matrix[client] = rows
    return matrix
