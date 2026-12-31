"""CLI entrypoint for `scar` (`scargate`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from scargate import __version__, recovery
from scargate.adapters import detect_clients, mount_hooks, unmount_hooks
from scargate.backtest import (
    CONTROL_WARNINGS,
    backtest_gates_temporal,
    backtest_split,
    needs_file_control,
    replay_controls,
    temporal_split_sessions,
)
from scargate.doctor import render_doctor_terminal, repair_drift_with_llm, run_doctor
from scargate.dsl import (
    MAX_ACTIVE_ENFORCE_BUDGET,
    compile_gates,
    load_gates_dir,
    load_trusted_rules,
    save_gate,
    set_gate_mode,
    trust_project,
)
from scargate.hook_runtime import canonicalize_client
from scargate.importers import SUPPORTED_CLIENTS, load_sessions
from scargate.lifecycle import (
    _read_jsonl,
    apply_lifecycle_transitions,
    compute_gate_accounting,
    explain_event,
    load_feedback_map,
    record_feedback,
    render_explain_terminal,
)
from scargate.miner import (
    archive_soft_preference,
    extract_stage1_signals,
    load_soft_preferences,
    mine_candidate_from_window,
    parse_agents_md_rules,
    pin_rule,
)
from scargate.providers import ExportPromptProvider, build_provider
from scargate.refine import apply_refinement, preview_refinements, render_preview, rollback_refinement
from scargate.report import render_audit_terminal, write_static_report


def default_state_dir() -> Path:
    override = os.environ.get("SCARGATE_HOME")
    return Path(override) if override else (Path.home() / ".scargate")


def _load_all_gates(state_dir: Path, project_dir: Path | None = None) -> list[dict[str, Any]]:
    gates = load_gates_dir(state_dir / "gates", scope="global")
    if project_dir is not None:
        gates.extend(load_gates_dir(project_dir / ".scargate" / "gates", scope="project"))
    return gates


def _print_warnings(warnings: list[str]) -> None:
    for warning in warnings:
        print(f"  [warn] {warning}", file=sys.stderr)


def _print_counterexamples(result: dict) -> None:
    if result["verdict"] == "insufficient_controls":
        print("  [warn] Mined wildcard has no observed must-allow case in holdout.", file=sys.stderr)
    for sample in result.get("counterexamples", [])[:3]:
        print(f"  [must allow] {sample['client']} {sample['event_id']} | {sample['preview']}", file=sys.stderr)


def _build_agents_md_matrix(agents_md: Path | None, gates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not agents_md or not agents_md.exists():
        return []
    raw_rules = parse_agents_md_rules(agents_md)
    by_source = {
        str((g.get("provenance") or {}).get("agents_md_line") or ""): g
        for g in gates
        if (g.get("provenance") or {}).get("agents_md_line")
    }
    rows: list[dict[str, Any]] = []
    for r in raw_rules:
        linked = by_source.get(str(r["line"]))
        if linked:
            st = "green" if linked.get("state") == "enforce" else "yellow"
            rows.append({**r, "status": st, "gate_id": linked["id"]})
        else:
            rows.append({**r, "status": "red", "gate_id": ""})
    return rows


def cmd_audit(args: argparse.Namespace) -> int:
    sdir = default_state_dir()
    clients = [c.strip() for c in args.clients.split(",") if c.strip()]
    sessions = load_sessions(clients)
    stage1 = extract_stage1_signals(sessions)
    proj = Path(args.project) if args.project else None
    gates = _load_all_gates(sdir, proj)
    bt = backtest_gates_temporal(gates, sessions, split_ratio=args.split)
    ledger = _read_jsonl(sdir / "ledger.jsonl")
    fb_map = load_feedback_map(sdir)
    accounting = compute_gate_accounting(gates, ledger, state_dir=sdir, feedback_map=fb_map)
    hook_errors = len(_read_jsonl(sdir / "errors.jsonl"))
    agents_rows = _build_agents_md_matrix(Path(args.agents_md) if args.agents_md else None, gates)
    soft_prefs = load_soft_preferences(sdir)

    print(
        render_audit_terminal(
            stage1=stage1,
            backtest=bt,
            accounting=accounting,
            agents_md_rows=agents_rows,
            hook_errors=hook_errors,
        )
    )
    if args.html:
        out = write_static_report(
            Path(args.html),
            stage1=stage1,
            backtest=bt,
            accounting=accounting,
            agents_md_rows=agents_rows,
            soft_preferences=soft_prefs,
            hook_errors=hook_errors,
        )
        print(f"Static HTML report written to: {out}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    sdir = default_state_dir()
    clients = [c.strip() for c in args.clients.split(",") if c.strip()]
    sessions = load_sessions(clients)
    stage1 = extract_stage1_signals(sessions)
    proj = Path(args.project) if args.project else None
    gates = _load_all_gates(sdir, proj)
    bt = backtest_gates_temporal(gates, sessions, split_ratio=args.split)
    ledger = _read_jsonl(sdir / "ledger.jsonl")
    fb_map = load_feedback_map(sdir)
    accounting = compute_gate_accounting(gates, ledger, state_dir=sdir, feedback_map=fb_map)
    hook_errors = len(_read_jsonl(sdir / "errors.jsonl"))
    agents_rows = _build_agents_md_matrix(Path(args.agents_md) if args.agents_md else None, gates)
    soft_prefs = load_soft_preferences(sdir)

    out_path = Path(args.static) if args.static else (sdir / "report.html")
    written = write_static_report(
        out_path,
        stage1=stage1,
        backtest=bt,
        accounting=accounting,
        agents_md_rows=agents_rows,
        soft_preferences=soft_prefs,
        hook_errors=hook_errors,
    )
    print(f"Static 4-card HTML report written to: {written}")
    return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    sdir = default_state_dir()
    clients = [c.strip() for c in args.clients.split(",") if c.strip()]
    sessions = load_sessions(clients)
    gates = _load_all_gates(sdir, Path(args.project) if args.project else None)
    bt = backtest_gates_temporal(gates, sessions, split_ratio=args.split)
    if args.json:
        print(json.dumps(bt, ensure_ascii=False, indent=2))
    else:
        print(render_audit_terminal(stage1={"funnel": {"sessions_scanned": len(sessions)}}, backtest=bt))
    return 0


def cmd_pin(args: argparse.Namespace) -> int:
    if args.scope == "project" and not args.project:
        print("--scope project requires --project <directory>", file=sys.stderr)
        return 2
    sdir = default_state_dir()
    clients = [c.strip() for c in args.clients.split(",") if c.strip()]
    sessions = load_sessions(clients)
    if args.export_prompt:
        provider = ExportPromptProvider(Path(args.export_prompt))
    else:
        provider = build_provider({"provider": args.provider, "model": args.model})

    res = pin_rule(args.rule, provider, sessions, scope=args.scope)
    if not res["enforceable"]:
        print(f"[Soft preference / not deterministically enforceable]: {res['reason']}")
        archive_soft_preference(sdir, res["soft_text"], reason=res["reason"])
        print(f"Archived to personal soft-preference card: {sdir / 'soft_preferences.md'}")
        return 0

    gate = res["gate"]
    bt = res["backtest"]
    print(json.dumps(gate, ensure_ascii=False, indent=2))
    print(
        f"\nOffline backtest on {bt['total_sessions']} sessions: "
        f"{bt['total_hits']} historical hits across {bt['sessions_hit']} sessions."
    )
    split = res["temporal_backtest"]["gates"][0]
    print(f"Train hits={split['train_hits']} | Holdout hits={split['holdout_hits']} | Verdict={split['verdict']}")
    _print_counterexamples(split)
    if args.enforce and split["verdict"] == "reject_counterexample":
        print("Rule conflicts with an allowed action. Save in shadow mode and run scar review.", file=sys.stderr)
        return 2
    for sample in bt["sample_hits"][:5]:
        print(f"  - [{sample['client']}:{sample['session_id']}] {sample['tool']} | {sample['preview']}")

    if not sessions:
        print("[warn] 0 历史证据 (no historical sessions).", file=sys.stderr)
    state = "enforce" if args.enforce else "shadow"
    if args.yes or input(f"\nSave gate as {state}? [y/N]: ").strip().lower() == "y":
        gate["state"] = state
        project = Path(args.project) if args.scope == "project" else None
        target_dir = project / ".scargate" / "gates" if project else sdir / "gates"
        saved = save_gate(target_dir, gate)
        _, _, warnings = compile_gates(sdir, project_dir=project, mode="enforce" if args.enforce else None)
        _print_warnings(warnings)
        print(f"Saved gate to {saved} (state={gate['state']}).")
    return 0


def cmd_mine(args: argparse.Namespace) -> int:
    sdir = default_state_dir()
    clients = [c.strip() for c in args.clients.split(",") if c.strip()]
    sessions = load_sessions(clients)
    train, holdout, cutoff = temporal_split_sessions(sessions, split_ratio=args.split)
    stage1 = extract_stage1_signals(train)
    windows = stage1["correction_windows"][: args.max_windows]
    print(f"Training on {len(train)} sessions, reserving {len(holdout)} for holdout.")
    print(f"Stage-1 found {len(stage1['correction_windows'])} windows; translating top {len(windows)}...")
    if args.export_prompt:
        ExportPromptProvider(Path(args.export_prompt)).complete(json.dumps(windows, ensure_ascii=False, indent=2))
        return 0

    provider = build_provider({"provider": args.provider, "model": args.model})
    gates_dir = sdir / "gates"
    existing_ids = {g["id"] for g in load_gates_dir(gates_dir, scope="global")}
    saved_gates: list[dict[str, Any]] = []
    soft_cnt = 0
    skipped_one_off = 0
    discarded_cnt = 0

    for w in windows:
        try:
            out = mine_candidate_from_window(w, provider, train)
        except Exception as e:
            print(f"  [skip] window {w['window_id']}: {e}")
            continue
        status = out["status"]
        if status == "candidate":
            g = out["gate"]
            if g["id"] in existing_ids or (gates_dir / f"{g['id']}.json").exists():
                print(f"  [skip] Gate '{g['id']}' already exists. No changes made.")
                discarded_cnt += 1
                continue
            save_gate(gates_dir, g)
            existing_ids.add(g["id"])
            saved_gates.append(g)
            print(f"  [candidate] {g['id']} ({g['action']})")
        elif status == "soft_preference":
            archive_soft_preference(
                sdir,
                out.get("user_message") or w["user_message"],
                reason=out.get("reason", ""),
                session_id=w.get("session_id", ""),
            )
            soft_cnt += 1
            print(f"  [soft_preference -> archived] {out.get('reason', '')[:70]}")
        elif status == "skipped_one_off":
            skipped_one_off += 1
            print(f"  [skipped_one_off] {out.get('reason', '')[:70]}")
        else:
            discarded_cnt += 1
            print(f"  [{status}] {out.get('reason', '')[:70]}")

    print(
        f"\nMining funnel: windows={len(windows)} | candidates={len(saved_gates)} | "
        f"soft_archived={soft_cnt} | skipped_one_off={skipped_one_off} | discarded={discarded_cnt}"
    )
    if saved_gates:
        bt = backtest_split(saved_gates, train, holdout, cutoff)
        print("\nInstant temporal backtest on mined candidates:")
        for r in bt["gates"]:
            print(
                f"  - {r['gate_id']:<30} train={r['train_hits']}({r['train_sessions']}s) "
                f"holdout={r['holdout_hits']}({r['holdout_sessions']}s) => {r['verdict']}"
            )
            _print_counterexamples(r)
    return 0


def cmd_recovery(args: argparse.Namespace) -> int:
    state = default_state_dir()
    project = Path(args.project).resolve() if args.project else None
    directory = project / ".scargate" / "playbooks" if project else state / "playbooks"
    scope = "project" if project else "global"
    action = args.recovery_action
    try:
        warnings = []
        playbooks = recovery.load_playbooks_dir(directory, scope, warnings=warnings)
        if action == "list":
            if args.json:
                print(json.dumps({"playbooks": playbooks, "warnings": warnings}, ensure_ascii=False, indent=2))
            else:
                _print_warnings(warnings)
                for pb in playbooks:
                    print(f"{pb['id']}  [{pb['state']}]  {pb['title']}  ({', '.join(pb['gate_ids'])})")
                if not playbooks:
                    print("No recovery playbooks.")
            return 0

        existing = {pb["id"]: pb for pb in playbooks}
        if action == "mine":
            gates, _, warnings = load_trusted_rules(state, project)
            provider = build_provider({"provider": args.provider, "model": args.model}) if args.provider else None
            result = recovery.mine_recovery_playbooks(state, gates, provider=provider, project_dir=project)
            result["warnings"].extend(warnings)
            result["saved"] = []
            if args.save:
                for pb in result["candidates"]:
                    if pb["id"] in existing:
                        result["warnings"].append(f"Skipped existing playbook '{pb['id']}'.")
                        continue
                    recovery.save_playbook(directory, pb)
                    existing[pb["id"]] = pb
                    result["saved"].append(pb["id"])
                if result["saved"]:
                    _, _, warnings = compile_gates(state, project_dir=project)
                    result["warnings"].extend(w for w in warnings if w not in result["warnings"])
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(f"Verified saves: {result['verified_saves']} | Guided skipped: {result['skipped_guided']}")
                for pb in result["candidates"]:
                    status = "saved" if pb["id"] in result["saved"] else "candidate"
                    print(f"  [{status}] {pb['id']}  {pb['title']}  ({pb['provenance']['evidence_tier']})")
                    for i, step in enumerate(pb["steps"], 1):
                        print(f"    {i}. {step}")
                _print_warnings(result["warnings"])
            return 0

        if action == "add":
            if args.pb_id in existing:
                raise ValueError(f"Playbook '{args.pb_id}' already exists in {directory}")
            pb = recovery.build_manual_playbook(
                args.gate, args.pb_id, args.title, args.step, scope=scope, approve=args.approve,
                ask_tip=args.ask_tip, verify_hint=args.verify_hint,
            )
        else:
            pid = args.pb_id.removeprefix("project:") if project else args.pb_id
            if pid not in existing:
                raise ValueError(f"Playbook '{pid}' not found in {directory}")
            pb = dict(existing[pid], state="approved" if action == "approve" else "retired")
        path = recovery.save_playbook(directory, pb)
        _, _, warnings = compile_gates(state, project_dir=project)
        _print_warnings(warnings)
        print(f"Saved playbook '{pb['id']}' ({pb['state']}) to {path}")
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"Recovery {action} failed: {exc}", file=sys.stderr)
        return 1


def _print_demotions(transitions: list[dict]) -> None:
    if transitions:
        print(f"Applied {len(transitions)} lifecycle demotion(s) and recompiled:")
        for t in transitions:
            name = t.get("gate_id") or f"playbook {t['playbook_id']}"
            print(f"  - {name}: {t['from_state']} -> {t['to_state']} ({t['reason']})")


def cmd_review(args: argparse.Namespace) -> int:
    """Interactive single-key review of candidate/shadow gates + auto-demotion sync."""
    sdir = default_state_dir()
    proj = Path(args.project) if args.project else None
    rec = apply_lifecycle_transitions(sdir, project_dir=proj)
    _print_warnings(rec["warnings"])
    _print_demotions(rec["transitions"])

    gates_dir = (proj / ".scargate" / "gates") if proj else (sdir / "gates")
    gates = load_gates_dir(gates_dir, scope="project" if proj else "global")
    to_review = [g for g in gates if g.get("state") in ("candidate", "shadow")]
    if not to_review:
        print("No candidate/shadow gates waiting for review.")

    clients = [c.strip() for c in args.clients.split(",") if c.strip()]
    sessions = load_sessions(clients) if to_review and not args.no_backtest else []
    bt_map = {
        r["gate_id"]: r
        for r in (backtest_gates_temporal(to_review, sessions)["gates"] if sessions else [])
    }

    changed = False
    quit_review = False
    for idx, g in enumerate(to_review, 1):
        bt = bt_map.get(g["id"])
        print(f"\n[{idx}/{len(to_review)}] {g['id']} (state={g['state']}, action={g['action']}, track={g.get('track')})")
        print(f"  Reason      : {g.get('reason')}")
        if g.get("applies_when"):
            print(f"  Applies when: {json.dumps(g['applies_when'], ensure_ascii=False)}")
        if bt:
            print(
                f"  Backtest    : train={bt['train_hits']} ({bt['train_sessions']}s) | "
                f"holdout={bt['holdout_hits']} ({bt['holdout_sessions']}s) | verdict={bt['verdict']}"
            )
            _print_counterexamples(bt)
        verdict = bt["verdict"] if bt else "no_backtest"
        if verdict != "admit":
            print(f"  [WARNING] {verdict} — Enforce requires an explicit override.", file=sys.stderr)
        choice = input("  Action [y=Enforce / s=Shadow / h=Hint / r=Retire / n=Skip / q=Quit]: ").strip().lower()
        if choice == "q":
            quit_review = True
            break
        if choice == "y" and verdict != "admit":
            if input(f"  Type OVERRIDE to enforce '{g['id']}' despite {verdict}: ").strip() != "OVERRIDE":
                print("  Enforcement cancelled. Gate unchanged.")
                continue
        if choice in ("y", "s", "h", "r"):
            set_gate_mode(g, {"y": "enforce", "s": "shadow", "h": "hint", "r": "retired"}[choice])
            if choice == "r":
                g["demotion_reason"] = "Manually retired during scar review"
            save_gate(gates_dir, g)
            changed = True

    if not quit_review:
        pb_dir = gates_dir.parent / "playbooks"
        for pb in recovery.load_playbooks_dir(pb_dir, scope="project" if proj else "global"):
            if pb["state"] != "candidate":
                continue
            print(f"\nRecovery playbook {pb['id']} · {pb['title']} ({', '.join(pb['gate_ids'])})")
            for i, step in enumerate(pb["steps"], 1):
                print(f"  {i}. {step}")
            for field in ("ask_tip", "verify_hint", "applies_when"):
                if pb.get(field):
                    print(f"  {field}: {pb[field]}")
            choice = input("  Action [y=Approve / r=Retire / n=Skip / q=Quit]: ").strip().lower()
            if choice == "q":
                break
            if choice in ("y", "r"):
                pb["state"] = "approved" if choice == "y" else "retired"
                recovery.save_playbook(pb_dir, pb)
                changed = True

    if changed:
        out, merged, warns = compile_gates(sdir, project_dir=proj)
        print(f"\nRecompiled {len(merged)} gates -> {out}")
        _print_warnings(warns)
    return 0


def cmd_reconcile(args: argparse.Namespace) -> int:
    """Apply sliding-window auto-demotions & drift retirements to disk and recompile."""
    sdir = default_state_dir()
    proj = Path(args.project) if args.project else None
    res = apply_lifecycle_transitions(sdir, project_dir=proj)
    _print_warnings(res["warnings"])
    if not res["transitions"]:
        print("Lifecycle up to date: 0 demotions triggered.")
    _print_demotions(res["transitions"])
    return 0


def cmd_refine(args: argparse.Namespace) -> int:
    state = default_state_dir()
    project = Path(args.project).resolve() if args.project else None
    try:
        if args.rollback:
            result = rollback_refinement(state, args.gate_id, project_dir=project)
        else:
            sessions = load_sessions([c.strip() for c in args.clients.split(",") if c.strip()])
            result = preview_refinements(state, args.gate_id, sessions, project_dir=project)
            if args.apply:
                if not 1 <= args.pick <= len(result["candidates"]):
                    raise ValueError("No such candidate. Run scar refine without --apply to review the options.")
                if not args.yes:
                    print(render_preview(result), file=sys.stderr)
                    print(f"Apply candidate {args.pick} to {args.gate_id}? [y/N] ", file=sys.stderr, end="", flush=True)
                    if input().strip().lower() != "y":
                        print('{"cancelled": true}' if args.json else "Cancelled. No changes made.")
                        return 0
                result = apply_refinement(state, result, sessions, pick=args.pick, project_dir=project)
    except (ValueError, OSError, RuntimeError, EOFError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"Refinement failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.apply or args.rollback:
        print(f"{result['action']} completed for {args.gate_id}. Backup: {result['backup']}")
        _print_warnings(result["warnings"])
    else:
        print(render_preview(result))
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    result = explain_event(
        default_state_dir(), args.event_id, gate_id=args.gate,
        project_dir=Path(args.project) if args.project else None,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render_explain_terminal(result))
    return {"ok": 0, "not_found": 1, "ambiguous": 2, "invalid": 2}[result["status"]]


def cmd_feedback(args: argparse.Namespace) -> int:
    sdir = default_state_dir()
    record_feedback(sdir, args.event_id, args.gate_id, args.label, note=args.note)
    print(f"Recorded feedback: ({args.gate_id}, {args.event_id}) -> {args.label}")
    if args.reconcile:
        _print_warnings(apply_lifecycle_transitions(sdir)["warnings"])
    return 0


def cmd_mode(args: argparse.Namespace) -> int:
    sdir = default_state_dir()
    proj = Path(args.project) if args.project else None
    gates_dir = (proj / ".scargate" / "gates") if proj else (sdir / "gates")
    for f in sorted(gates_dir.glob("*.json")) if gates_dir.exists() else []:
        g = json.loads(f.read_text(encoding="utf-8-sig"))
        if g.get("id") == args.gate_id:
            set_gate_mode(g, args.new_mode)
            if args.new_mode == "enforce" and (replay_controls(g) or needs_file_control(g)):
                result = backtest_gates_temporal([g], load_sessions(list(SUPPORTED_CLIENTS)))["gates"][0]
                if result["verdict"] in CONTROL_WARNINGS:
                    _print_counterexamples(result)
                    print(f"{result['verdict']}: check the rule or run scar review.", file=sys.stderr)
                    return 2
            save_gate(gates_dir, g)
            _, _, warnings = compile_gates(sdir, project_dir=proj)
            _print_warnings(warnings)
            print(f"Updated gate '{args.gate_id}' -> state={g['state']}, action={g['action']}")
            return 0
    print(f"Gate '{args.gate_id}' not found in {gates_dir}", file=sys.stderr)
    return 1


def cmd_init(args: argparse.Namespace) -> int:
    sdir = default_state_dir()
    proj = Path(args.project) if args.project else None
    client_canon = canonicalize_client(args.client)

    # P1-G: Validate and mount target config FIRST so a failed mount NEVER mutates existing client_modes!
    res = mount_hooks(
        args.client,
        state_dir=sdir,
        project_dir=proj,
        config_path=Path(args.config_path) if args.config_path else None,
        profile=getattr(args, "profile", None) or None,
    )

    compiled_file = sdir / "compiled_gates.json"
    existing_modes: dict[str, str] = {}
    if compiled_file.exists():
        try:
            existing_modes = dict((json.loads(compiled_file.read_text(encoding="utf-8-sig")).get("client_modes") or {}))
        except (OSError, ValueError):
            existing_modes = {}

    if args.enforce:
        mode = "enforce"
    elif args.shadow:
        mode = "shadow"
    elif client_canon in existing_modes:
        mode = existing_modes[client_canon]
    else:
        mode = "shadow"

    prev_mode = existing_modes.get(client_canon)
    compiled_path, merged, warns = compile_gates(
        sdir, project_dir=proj, client_modes={client_canon: mode}
    )
    print(f"Mounted scargate ({mode} mode) to {res['client']} -> {res['config_path']}")
    if prev_mode and prev_mode != mode:
        print(f"  [notice] Updated shared mode for '{client_canon}': {prev_mode} -> {mode}")
    print(f"Compiled {len(merged)} gates to {compiled_path}")
    _print_warnings(list(warns) + list(res.get("warnings") or []))
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    proj = Path(args.project) if args.project else None
    res = unmount_hooks(
        args.client,
        project_dir=proj,
        config_path=Path(args.config_path) if args.config_path else None,
        profile=getattr(args, "profile", None) or None,
    )
    print(f"Unmounted {res['removed']} scargate hook entries from {res['config_path']} (user settings preserved).")
    return 0


def cmd_trust(args: argparse.Namespace) -> int:
    sdir = default_state_dir()
    proj = Path(args.project_dir).resolve()
    h = trust_project(sdir, proj)
    out, _, warnings = compile_gates(sdir, project_dir=proj)
    print(f"Trusted .scargate/gates/ and .scargate/playbooks/ at {proj} (SHA-256 prefix {h}). Compiled to {out}")
    _print_warnings(warnings)
    return 0


def cmd_ui(args: argparse.Namespace) -> int:
    from scargate.ui_server import run_ui_server

    run_ui_server(
        state_dir=default_state_dir(),
        clients=[c.strip() for c in args.clients.split(",") if c.strip()],
        agents_md=Path(args.agents_md) if args.agents_md else None,
        project_dir=Path(args.project) if args.project else None,
        open_browser=not args.no_browser,
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    sdir = default_state_dir()
    gates = _load_all_gates(sdir)
    enforced = [g for g in gates if g.get("state") == "enforce"]
    errors = len(_read_jsonl(sdir / "errors.jsonl"))
    drifts = len(_read_jsonl(sdir / "drift.jsonl"))
    soft = load_soft_preferences(sdir)
    compiled = sdir / "compiled_gates.json"
    data = json.loads(compiled.read_text(encoding="utf-8-sig")) if compiled.exists() else {}
    mode = data.get("mode", "shadow")
    print(f"scargate v{__version__} | state_dir={sdir} | default_mode={mode}")
    print(
        f"Gates: total={len(gates)} | enforce={len(enforced)}/{MAX_ACTIVE_ENFORCE_BUDGET} | "
        f"soft_prefs={len(soft)} | hook_errors={errors} | schema_drift={drifts}"
    )
    print("Detected clients:")
    for c in detect_clients():
        cfg_display = c["config_path"]
        if c["client"] == "dsh" and isinstance(c.get("profiles"), dict):
            mounted_profs = [k for k, v in c["profiles"].items() if v.get("mounted")]
            if mounted_profs:
                cfg_display = ", ".join(f"{k}:{c['profiles'][k]['config_path']}" for k in mounted_profs)
        print(
            f"  - {c['client']:<11} [{c['support_level']:<12}] installed={c['installed']} "
            f"mounted={c['mounted']} mode={data.get('client_modes', {}).get(c['client'], mode)} config={cfg_display}"
        )
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    sdir = default_state_dir()
    proj = Path(args.project) if args.project else None
    rep = run_doctor(sdir, project_dir=proj)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(render_doctor_terminal(rep))
    if args.repair:
        if rep["drift_count"] == 0:
            print("No schema drift recorded; nothing to repair.")
            return 0
        provider = build_provider({"provider": args.provider, "model": args.model})
        res = repair_drift_with_llm(sdir, provider, apply=False)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if res.get("status") == "preview_verified":
            if args.yes or input("\nApply verified client_overrides.json patch? [y/N]: ").strip().lower() == "y":
                from scargate.adapters import _atomic_write_text

                out = sdir / "client_overrides.json"
                _atomic_write_text(out, json.dumps(res["merged"], ensure_ascii=False, indent=2) + "\n")
                print(f"Saved verified overrides -> {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="scar", description="scargate — Turn AI coding corrections into executable hook gates")
    p.add_argument("--version", action="version", version=f"scargate {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    pa = sub.add_parser("audit", help="Zero-mutation read-only audit of history & AGENTS.md")
    pa.add_argument("--clients", default=",".join(SUPPORTED_CLIENTS))
    pa.add_argument("--agents-md", default="")
    pa.add_argument("--project", default="")
    pa.add_argument("--split", type=float, default=0.7)
    pa.add_argument("--html", default="")
    pa.set_defaults(func=cmd_audit)

    pr = sub.add_parser("report", help="Export single-file 4-card static HTML dashboard")
    pr.add_argument("--static", default="")
    pr.add_argument("--clients", default=",".join(SUPPORTED_CLIENTS))
    pr.add_argument("--agents-md", default="")
    pr.add_argument("--project", default="")
    pr.add_argument("--split", type=float, default=0.7)
    pr.set_defaults(func=cmd_report)

    pb = sub.add_parser("backtest", help="Offline temporal-split backtest of gates ($0 LLM cost)")
    pb.add_argument("--clients", default=",".join(SUPPORTED_CLIENTS))
    pb.add_argument("--project", default="")
    pb.add_argument("--split", type=float, default=0.7)
    pb.add_argument("--json", action="store_true")
    pb.set_defaults(func=cmd_backtest)

    pm = sub.add_parser("mine", help="Two-stage mining of candidate gates from local sessions")
    pm.add_argument("--clients", default=",".join(SUPPORTED_CLIENTS))
    pm.add_argument("--provider", default=None)
    pm.add_argument("--model", default=None)
    pm.add_argument("--max-windows", type=int, default=12)
    pm.add_argument("--split", type=float, default=0.7)
    pm.add_argument("--export-prompt", default="")
    pm.set_defaults(func=cmd_mine)

    pp = sub.add_parser("pin", help="Compile a natural-language rule and backtest it immediately")
    pp.add_argument("rule")
    pp.add_argument("--clients", default=",".join(SUPPORTED_CLIENTS))
    pp.add_argument("--scope", choices=("global", "project"), default="global")
    pp.add_argument("--project", default="")
    pp.add_argument("--provider", default=None)
    pp.add_argument("--model", default=None)
    pp.add_argument("--export-prompt", default="")
    pp.add_argument("--enforce", action="store_true")
    pp.add_argument("-y", "--yes", action="store_true")
    pp.set_defaults(func=cmd_pin)

    recovery_parser = sub.add_parser("recovery", help="Mine, inspect and review recovery playbooks")
    actions = recovery_parser.add_subparsers(dest="recovery_action", required=True)
    mine = actions.add_parser("mine", help="Propose playbooks from verified organic recoveries")
    mine.add_argument("--provider", help="Optional provider for step wording. Omit for local templates.")
    mine.add_argument("--model")
    mine.add_argument("--save", action="store_true", help="Save new candidates without overwriting existing IDs")
    listing = actions.add_parser("list", help="List playbooks in the selected scope")
    for action in (mine, listing):
        action.add_argument("--json", action="store_true")
    add = actions.add_parser("add", help="Write a manual playbook")
    add.add_argument("--gate", required=True)
    add.add_argument("--id", dest="pb_id", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--step", action="append", required=True)
    add.add_argument("--ask-tip")
    add.add_argument("--verify-hint")
    add.add_argument("--approve", action="store_true")
    approve = actions.add_parser("approve", help="Approve a recovery playbook")
    retire = actions.add_parser("retire", help="Retire a recovery playbook")
    for action in (approve, retire):
        action.add_argument("pb_id")
    for action in (mine, listing, add, approve, retire):
        action.add_argument("--project", metavar="DIR", help="Use project playbooks instead of global ones")
        action.set_defaults(func=cmd_recovery)

    prv = sub.add_parser("review", help="Review candidate/shadow gates and candidate recovery playbooks")
    prv.add_argument("--clients", default=",".join(SUPPORTED_CLIENTS))
    prv.add_argument("--project", default="")
    prv.add_argument("--no-backtest", action="store_true")
    prv.set_defaults(func=cmd_review)

    prec = sub.add_parser("reconcile", help="Apply sliding-window auto-demotions & drift retirements to disk")
    prec.add_argument("--project", default="")
    prec.set_defaults(func=cmd_reconcile)

    pref = sub.add_parser("refine", help="Preview evidence-based gate narrowing or restore a previous version")
    pref.add_argument("gate_id")
    pref.add_argument("--project", metavar="DIR")
    pref.add_argument("--clients", default=",".join(SUPPORTED_CLIENTS))
    operation = pref.add_mutually_exclusive_group()
    operation.add_argument("--apply", action="store_true")
    operation.add_argument("--rollback", action="store_true")
    pref.add_argument("--pick", type=int, default=1)
    pref.add_argument("-y", "--yes", action="store_true")
    pref.add_argument("--json", action="store_true")
    pref.set_defaults(func=cmd_refine)

    pe = sub.add_parser("explain", help="Trace one intervention by full event ID or unique prefix")
    pe.add_argument("event_id")
    pe.add_argument("--gate", metavar="ID")
    pe.add_argument("--project", metavar="DIR")
    pe.add_argument("--json", action="store_true")
    pe.set_defaults(func=cmd_explain)

    pfb = sub.add_parser("feedback", help="Label a gate intervention or mark its playbook unhelpful")
    pfb.add_argument("gate_id")
    pfb.add_argument("event_id")
    pfb.add_argument("label", choices=("false_positive", "true_save", "mute", "unhelpful"))
    pfb.add_argument("--note", default="")
    pfb.add_argument("--reconcile", action="store_true")
    pfb.set_defaults(func=cmd_feedback)

    pmd = sub.add_parser("mode", help="Switch a gate state/mode (enforce|shadow|hint|retired)")
    pmd.add_argument("gate_id")
    pmd.add_argument("new_mode", choices=("enforce", "shadow", "hint", "retired"))
    pmd.add_argument("--project", default="")
    pmd.set_defaults(func=cmd_mode)

    pi = sub.add_parser("init", help="Idempotently mount scargate hooks (defaults to --shadow)")
    pi.add_argument(
        "--client",
        choices=("qoder", "claude", "antigravity", "agy", "codex", "dsh", "deepseek", "deepseek-harness", "deepseek_harness", "cursor", "cursor-agent"),
        default="qoder",
    )
    pi.add_argument("--shadow", action="store_true")
    pi.add_argument("--enforce", action="store_true")
    pi.add_argument("--project", default="")
    pi.add_argument("--config-path", default="")
    pi.add_argument("--profile", choices=("desktop", "headless", "home"), default="")
    pi.set_defaults(func=cmd_init)

    pu = sub.add_parser("uninstall", help="Losslessly remove only scargate-managed hook entries")
    pu.add_argument(
        "--client",
        choices=("qoder", "claude", "antigravity", "agy", "codex", "dsh", "deepseek", "deepseek-harness", "deepseek_harness", "cursor", "cursor-agent"),
        default="qoder",
    )
    pu.add_argument("--project", default="")
    pu.add_argument("--config-path", default="")
    pu.add_argument("--profile", choices=("desktop", "headless", "home"), default="")
    pu.set_defaults(func=cmd_uninstall)

    trust_help = "Trust project .scargate/gates/ and .scargate/playbooks/ by content hash"
    pt = sub.add_parser("trust", help=trust_help, description=trust_help)
    pt.add_argument("project_dir", nargs="?", default=".")
    pt.set_defaults(func=cmd_trust)

    pui = sub.add_parser("ui", help="Launch on-demand local 4-tab console (127.0.0.1, one-time token)")
    pui.add_argument("--clients", default=",".join(SUPPORTED_CLIENTS))
    pui.add_argument("--agents-md", default="")
    pui.add_argument("--project", default="")
    pui.add_argument("--no-browser", action="store_true")
    pui.set_defaults(func=cmd_ui)

    ps = sub.add_parser("status", help="Show detected clients, gate budget, and hook health")
    ps.set_defaults(func=cmd_status)

    pdoc = sub.add_parser("doctor", help="0-LLM harness self-test, capability matrix & drift diagnostics")
    pdoc.add_argument("--project", default="")
    pdoc.add_argument("--json", action="store_true")
    pdoc.add_argument("--repair", action="store_true", help="Offline LLM-assisted repair for logged drift.jsonl")
    pdoc.add_argument("--provider", default=None)
    pdoc.add_argument("--model", default=None)
    pdoc.add_argument("-y", "--yes", action="store_true")
    pdoc.set_defaults(func=cmd_doctor)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
