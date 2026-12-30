"""Offline refinement from reviewed interventions. No provider calls or live hook state changes."""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path

from scargate import dsl, hook_runtime as rt, lifecycle
from scargate.backtest import backtest_gate_on_sessions, temporal_split_sessions

_FLAGS = {"--dry-run", "--help", "--version", "--check", "--collect-only"}
_HISTORY_FIELDS = {"sequence": ("since_event", "arm_event"), "count": ("count_event",)}


def _source(state_dir: Path, gate_id: str, project_dir: Path | None):
    """Keep the original document, including sibling rules in a multi-gate file."""
    directory = project_dir / ".scargate" / "gates" if project_dir else state_dir / "gates"
    found = []
    for path in sorted(directory.iterdir()) if directory.is_dir() else []:
        if path.suffix.lower() not in (".json", ".yaml", ".yml"):
            continue
        if path.is_symlink() or not path.resolve().is_relative_to((project_dir or state_dir).resolve()):
            raise ValueError("Refinement requires a local gate file")
        raw = path.read_bytes()
        doc = dsl._parse_structured_file(path, raw.decode("utf-8-sig"))
        for gate in doc if isinstance(doc, list) else [doc]:
            if isinstance(gate, dict) and gate.get("id") == gate_id:
                found.append((path, raw, doc, gate))
    if len(found) != 1:
        raise ValueError(f"Expected one definition of '{gate_id}', found {len(found)}")
    errors = dsl.validate_gate(found[0][-1])
    if errors:
        raise ValueError(", ".join(errors))
    return found[0]


def _evidence(state_dir: Path, gate: dict, project_dir: Path | None):
    """Use the accounting verdict, then recover unredacted local inputs only for replay."""
    rows = defaultdict(list)
    for row in lifecycle._read_jsonl(state_dir / "ledger.jsonl"):
        rows[(row.get("session_id", ""), row.get("client", ""))].append(row)
    feedback = lifecycle.load_feedback_map(state_dir)
    fp, saves, live = [], [], []
    missing = 0
    for (sid, client), ledger in rows.items():
        if not any(r.get("winning_gate") == gate["id"] or gate["id"] in (r.get("shadow_hits") or []) for r in ledger):
            continue
        events = lifecycle.load_session_events(state_dir, sid, client)
        accounting = lifecycle.compute_gate_accounting(
            [gate], ledger, session_events_by_id={sid: events}, feedback_map=feedback,
        )
        positions = {e["event_id"]: i for i, e in enumerate(events) if e.get("event_id")}
        # The hook stores the delivered deny *after* evaluation. Reconstruct the original input.
        replay = [
            dict(e, outcome="unknown" if e["kind"] == "pre_tool" else "ok", decision="allow", winning_gate=None)
            if e.get("outcome") == "blocked" and e.get("winning_gate") == gate["id"] else e
            for e in events
        ]
        live.append({"session_id": sid, "client": client, "events": replay})
        for record in accounting["evidence_records"]:
            positive = record["user_confirmed"] or record["verdict"] == "verified_save"
            if not positive and record["feedback"] != "false_positive":
                continue
            idx = positions.get(record["event_id"])
            if idx is None:
                if positive:
                    raise ValueError("Missing protected event history. Cannot verify preservation.")
                missing += 1
                continue
            ev = replay[idx]
            if project_dir and ev.get("cwd") and not Path(ev["cwd"]).resolve().is_relative_to(project_dir.resolve()):
                continue
            (saves if positive else fp).append((ev, events[:idx]))
    return fp, saves, live, missing


def _paths(samples, spec, history_field):
    paths = set()
    for ev, history in samples:
        for item in history if history_field else [ev]:
            if not rt.matches_spec(item, spec):
                continue
            for path in [item.get("path"), *(item.get("write_targets") or [])]:
                if path and rt._match_path_globs([path], spec.get("path_globs", []), spec.get("exclude_path_globs", [])):
                    paths.add(rt.normalize_path(path).lower())
    return paths


def _directory_patterns(paths):
    """Use clean directory components only. Never insert a full user path into a rule."""
    patterns = set()
    for path in paths:
        parent, sep, _ = path.rpartition("/")
        if not sep:
            continue
        absolute = parent.startswith("/") or re.match(r"^[a-z]:/", parent)
        component = parent.rsplit("/", 1)[-1] if absolute else parent.split("/", 1)[0]
        if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", component):
            patterns.add(("*/" if absolute else "") + component + "/*")
    return patterns


def _path_changes(spec, bad, good):
    excluded = spec.get("exclude_path_globs", [])
    extra = sorted(p for p in _directory_patterns(bad) if not rt._match_path_globs(list(good), [p], []))
    if extra:
        yield "exclude_path_globs", excluded + extra

    old = spec.get("path_globs", [])
    # Adding the first path_globs to an Edit gate can activate Shell redirection fallback.
    tools = spec.get("tool", [])
    tools = [tools] if isinstance(tools, str) else tools
    if not old and spec.get("include_shell_writes", True) and set(tools) & {"edit", "write"}:
        return
    for pattern in sorted(_directory_patterns(good)):
        if any(not fnmatch.fnmatchcase(path, pattern) for path in good):
            continue
        if rt._match_path_globs(list(bad), [pattern], []):
            continue
        # Prefixing a basename glob preserves its original suffix constraint, e.g. src/*.py.
        narrowed = []
        for glob in old or ["*"]:
            if "/" not in glob and (glob.startswith("*") or not re.search(r"[*?\[]", glob)):
                narrowed.append(pattern[:-1] + glob)
            elif glob.startswith("**/"):
                narrowed.append(pattern[:-1] + glob[3:])
            elif glob.lower().startswith(pattern[:-1]):
                narrowed.append(glob)
        if narrowed and narrowed != old:
            yield "path_globs", narrowed


def _changes(gate, fp, saves):
    """Emit one field per proposal. Negative state-machine positions are never visited."""
    ctx = gate.get("applies_when") or {}
    allowed = ctx.get("workspace_types") or []
    # Explicit markers and presets are ORed. Adding a preset to existing markers could widen scope.
    if saves and not ctx.get("workspace_markers_any") and not ctx.get("workspace_markers_none"):
        covered = set()
        presets = []
        for preset in sorted(allowed or rt.WORKSPACE_PRESETS):
            workspace = {"workspace_types": [preset]}
            if any(rt.check_applies_when_tri(workspace, e, h) == rt.TRI_MATCHED for e, h in fp):
                continue
            found = {
                idx for idx, (ev, history) in enumerate(saves)
                if ev.get("cwd") and os.path.isdir(ev["cwd"])
                and rt.check_applies_when_tri(workspace, ev, history) == rt.TRI_MATCHED
            }
            if len(found) == len(saves):
                presets = [preset]
                covered = found
                break
            if found - covered:
                covered.update(found)
                presets.append(preset)
        if len(covered) == len(saves) and set(presets) != set(allowed):
            yield "applies_when", "workspace_types", presets

    cwd_patterns = set()
    bad_cwds = [rt.normalize_path(e.get("cwd", "")).lower().rstrip("/") for e, _ in fp]
    good_cwds = [rt.normalize_path(e.get("cwd", "")).lower() for e, _ in saves]
    for cwd in bad_cwds:
        # Prefer a specific notes subdirectory over an enclosing temporary root.
        for part in reversed(cwd.split("/")):
            match = re.fullmatch(r"(notes|scratch|docs|examples|temp|tmp)[a-z0-9_-]*", part)
            if match:
                pattern = "*/" + match[1] + "*"
                if not any(fnmatch.fnmatchcase(s, pattern) for s in good_cwds):
                    cwd_patterns.add(pattern)
                break
    # Outside common scratch directories, require repeated evidence and use an exact leaf.
    if not cwd_patterns and len(bad_cwds) > 1 and len(set(bad_cwds)) == 1:
        leaf = bad_cwds[0].rsplit("/", 1)[-1]
        if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", leaf):
            pattern = "*/" + leaf
            if not any(fnmatch.fnmatchcase(s, pattern) for s in good_cwds):
                cwd_patterns.add(pattern)
    if cwd_patterns:
        yield "applies_when", "exclude_cwd_globs", ctx.get("exclude_cwd_globs", []) + sorted(cwd_patterns)

    cond = gate["condition"]
    main = "match" if cond["type"] == "match" else "trigger"
    for key in (main, *_HISTORY_FIELDS.get(cond["type"], ())):
        spec = cond.get(key)
        if not spec:
            continue
        bad = _paths(fp, spec, key != main)
        if bad:
            good = _paths(saves, spec, key != main)
            for field, value in _path_changes(spec, bad, good):
                yield key, field, value

    spec = cond[main]
    programs = spec.get("program")
    bad_segments = [seg for ev, _ in fp for seg in ev.get("command_segments", []) if seg]
    good_segments = [seg for ev, _ in saves for seg in ev.get("command_segments", []) if seg]
    if isinstance(programs, list):
        unique = {rt._prog_name(s[0]) for s in bad_segments} - {rt._prog_name(s[0]) for s in good_segments}
        reduced = [p for p in programs if p.lower() not in unique]
        if reduced and reduced != programs:
            yield main, "program", reduced

    flags = _FLAGS.difference(arg.lower() for seg in good_segments for arg in seg[1:])
    for ev, _ in fp:
        flags.intersection_update(arg.lower() for seg in ev.get("command_segments", []) for arg in seg[1:])
    for flag in sorted(flags):
        previous = spec.get("exclude_command_regex")
        pattern = r"(?:^|\s)" + re.escape(flag) + r"(?=\s|$)"
        yield main, "exclude_command_regex", f"{previous}|{pattern}" if previous else pattern


def _measure(gate, fp, saves, partitions):
    def classify(samples):
        return [rt.evaluate_gate_tri(gate, ev, history, run_probe=False)[0] for ev, history in samples]

    fp_states, save_states = classify(fp), classify(saves)
    metrics = {"fp_hits": fp_states.count(rt.TRI_MATCHED), "protected_hits": save_states.count(rt.TRI_MATCHED)}
    positions = set()
    for name, sessions in partitions:
        hits = set()
        stats = backtest_gate_on_sessions(gate, sessions, max_samples=0, hit_positions=hits)
        metrics[name + "_hits"] = stats["total_hits"]
        metrics[name + "_unknown"] = stats["unknown_sessions"]
        positions.update((name, *key) for key in hits)
    return metrics, positions, fp_states, save_states


def _diff(field: str, before, after) -> str:
    old, new = [json.dumps({field: value}, ensure_ascii=False, indent=2).splitlines() for value in (before, after)]
    return "\n".join(difflib.unified_diff(old, new, fromfile="original/" + field, tofile="candidate/" + field, lineterm=""))


def preview_refinements(
    state_dir: Path, gate_id: str, sessions: list[dict], *, project_dir: Path | None = None,
) -> dict:
    """Read-only. Compare event positions on identical splits, not just aggregate counts."""
    if project_dir and not dsl.is_project_trusted(state_dir, project_dir):
        raise ValueError(f'Untrusted project rules. Review them and run scar trust "{project_dir}" first.')
    path, raw, _, gate = _source(state_dir, gate_id, project_dir)
    runtime_id = gate_id
    if project_dir and any(g["id"] == gate_id for g in dsl.load_gates_dir(state_dir / "gates", "global")):
        runtime_id = "project:" + gate_id
    original = dict(gate, id=runtime_id)
    fp, saves, live, missing = _evidence(state_dir, original, project_dir)
    train, holdout, cutoff = temporal_split_sessions(sessions)
    partitions = [("train", train), ("holdout", holdout), ("live", live)]
    before, old_hits, old_fp, old_saves = _measure(original, fp, saves, partitions)
    warnings = []
    candidates = []
    result = {
        "gate_id": gate_id, "scope": "project" if project_dir else "global", "state": gate.get("state", "candidate"),
        "source_hash": hashlib.sha256(raw).hexdigest(), "source_file": path.name,
        "fp_samples": len(fp), "protected_samples": len(saves), "cutoff_timestamp": cutoff,
        "train_sessions": len(train), "holdout_sessions": len(holdout),
        "before": before, "warnings": warnings, "candidates": candidates,
    }
    if missing:
        warnings.append(f"{missing} false-positive events had no session history and were skipped.")
    if rt.TRI_MATCHED not in old_fp:
        warnings.append("No confirmed false positives reproduce under the current rule.")
        return result
    if any(s != rt.TRI_MATCHED for s in old_saves):
        warnings.append("Some protected saves cannot be reproduced. No safe proposal.")
        return result
    if not saves:
        warnings.append("No protected saves are available for comparison.")

    # Previously fixed incidents still participate in the subset check, but do not seed new proposals.
    reproducible = [sample for sample, state in zip(fp, old_fp) if state == rt.TRI_MATCHED]
    for key, name, value in _changes(gate, reproducible, saves):
        # Replace a single spec. Even a shared YAML anchor cannot mutate a reverse condition.
        if key == "applies_when":
            target = gate.get(key) or {}
            candidate = dict(gate, applies_when={**target, name: value})
        else:
            if key not in ("match", "trigger", "since_event", "arm_event", "count_event"):
                raise ValueError(f"Unsafe refinement target: {key}")
            target = gate["condition"][key]
            candidate = dict(gate, condition={**gate["condition"], key: {**target, name: value}})
        previous = target.get(name)
        if previous == value or dsl.validate_gate(candidate):
            continue
        after, new_hits, new_fp, _ = _measure(dict(candidate, id=runtime_id), fp, saves, partitions)
        outside = len(new_hits - old_hits) + sum(
            a != rt.TRI_MATCHED and b == rt.TRI_MATCHED for a, b in zip(old_fp, new_fp)
        )
        eliminated = sum(a == rt.TRI_MATCHED and b == rt.TRI_NOT_MATCHED for a, b in zip(old_fp, new_fp))
        lost = len(saves) - after["protected_hits"]
        if not eliminated or outside or (saves and lost == len(saves)):
            continue
        field = f"{key}.{name}" if key == "applies_when" else f"condition.{key}.{name}"
        candidates.append({
            "strategy": name, "field": field, "gate": candidate, "diff": _diff(field, previous, value),
            "before": before, "after": after, "fp_eliminated": eliminated, "saves_lost": lost,
            "new_hits_outside_original": outside,
        })
    candidates.sort(key=lambda c: (
        c["saves_lost"] != 0, -c["fp_eliminated"], c["saves_lost"], len(c["diff"]), c["field"], c["diff"],
    ))
    del candidates[3:]
    if not candidates:
        warnings.append("No candidate passed the false-positive, save and hit-subset checks.")
    return result


def _commit(state_dir, project_dir, path, old, document, entry):
    """Restore the exact source and rebuild if compilation or audit logging fails."""
    compiled = state_dir / "compiled_gates.json"
    settings = json.loads(compiled.read_text(encoding="utf-8-sig")) if compiled.exists() else {}
    budget = settings.get("max_enforce_budget", dsl.MAX_ACTIVE_ENFORCE_BUDGET)
    if path.read_bytes() != old:
        raise ValueError("Gate changed before commit. Preview again.")
    try:
        if entry["action"] == "rollback":
            dsl._atomic_write_text(path, document, newline="")
        else:
            dsl._dump_structured_file(path, document)
        entry["after_hash"] = hashlib.sha256(path.read_bytes()).hexdigest()
        _, _, warnings = dsl.compile_gates(state_dir, project_dir=project_dir, max_enforce_budget=budget)
        rt._append_jsonl(str(state_dir / "refinements.jsonl"), entry)
    except Exception:
        dsl._atomic_write_text(path, old.decode("utf-8"), newline="")
        dsl.compile_gates(state_dir, project_dir=project_dir, max_enforce_budget=budget)
        raise
    return {"ok": True, **entry, "warnings": warnings}


def apply_refinement(
    state_dir: Path, preview: dict, sessions: list[dict], *, pick: int = 1, project_dir: Path | None = None,
) -> dict:
    """Apply only a reproduced proposal, never a caller-supplied rule."""
    if type(pick) is not int or not 1 <= pick <= len(preview["candidates"]):
        raise ValueError("Invalid candidate number")
    gate_id = preview["gate_id"]
    fresh = preview_refinements(state_dir, gate_id, sessions, project_dir=project_dir)
    if fresh != preview:
        raise ValueError("Stale or altered refinement preview. Preview again.")
    selected = fresh["candidates"][pick - 1]
    path, raw, doc, gate = _source(state_dir, gate_id, project_dir)
    digest = hashlib.sha256(raw).hexdigest()
    if digest != fresh["source_hash"] or path.name != fresh["source_file"]:
        raise ValueError("Gate changed while applying refinement")
    stamp = time.time_ns()
    backup = state_dir / "gate_history" / f"{gate_id}_{stamp}_{digest[:12]}.json"
    text = raw.decode("utf-8")
    if path.suffix.lower() != ".json":
        text = json.dumps(text, ensure_ascii=False)
    dsl._atomic_write_text(backup, text, newline="")
    gate.update(selected["gate"])
    result = _commit(state_dir, project_dir, path, raw, doc, {
        "ts": stamp, "action": "apply", "gate_id": gate_id, "scope": fresh["scope"],
        "source": str(path.resolve()), "before_hash": digest, "backup": str(backup.resolve()),
        "field": selected["field"], "diff": selected["diff"], "before": selected["before"], "after": selected["after"],
        "fp_eliminated": selected["fp_eliminated"], "saves_lost": selected["saves_lost"],
        "new_hits_outside_original": selected["new_hits_outside_original"],
    })
    result["warnings"] = fresh["warnings"] + result["warnings"]
    return result


def rollback_refinement(state_dir: Path, gate_id: str, *, project_dir: Path | None = None) -> dict:
    """Undo the newest refinement not already rolled back for this gate and file."""
    path, raw, _, _ = _source(state_dir, gate_id, project_dir)
    source = str(path.resolve())
    undone = set()
    for entry in reversed(lifecycle._read_jsonl(state_dir / "refinements.jsonl")):
        if entry.get("gate_id") != gate_id or entry.get("source") != source:
            continue
        if entry["action"] == "rollback":
            undone.add(entry["backup"])
        elif entry["backup"] not in undone:
            break
    else:
        raise ValueError(f"No refinement left to roll back for '{gate_id}'")
    if hashlib.sha256(raw).hexdigest() != entry["after_hash"]:
        raise ValueError("Gate changed since refinement. Refusing to overwrite later edits.")
    backup = Path(entry["backup"]).resolve()
    if backup.parent != (state_dir / "gate_history").resolve():
        raise ValueError("Invalid backup path")
    text = backup.read_bytes().decode("utf-8")
    if path.suffix.lower() != ".json":
        text = json.loads(text)
    if hashlib.sha256(text.encode()).hexdigest() != entry["before_hash"]:
        raise ValueError("Backup content changed")
    return _commit(state_dir, project_dir, path, raw, text, {
        "ts": time.time_ns(), "action": "rollback", "gate_id": gate_id, "scope": entry["scope"],
        "source": source, "before_hash": entry["after_hash"], "backup": str(backup),
    })


def render_preview(preview: dict) -> str:
    lines = [f"{preview['gate_id']} · {preview['scope']} · {preview['state']}"]
    for idx, item in enumerate(preview["candidates"], 1):
        lines.append(f"\n[{idx}] {item['field']}\n{item['diff']}")
        lines.append(f"{'Metric':<22}{'Before':>8}{'After':>8}")
        for label, key in (("Confirmed FP", "fp_hits"), ("Protected saves", "protected_hits"),
                           ("Train hits", "train_hits"), ("Holdout hits", "holdout_hits")):
            lines.append(f"{label:<22}{item['before'][key]:>8}{item['after'][key]:>8}")
        lines.append(f"FP eliminated={item['fp_eliminated']}  Saves lost={item['saves_lost']}  "
                     f"New hits outside original={item['new_hits_outside_original']}")
    lines.extend(f"[warn] {warning}" for warning in preview["warnings"])
    return "\n".join(lines)
