"""Three-layer harness version-drift diagnostics & safe declarative repair (`scar doctor`).

Layer 1 (Hot path, 0 LLM): `hook_runtime.py` fails open and records deduplicated key-only
  schema anomalies into `state_dir/drift.jsonl`.
Layer 2 (`scar doctor`, 0 LLM): Inspects detected clients, runs synthetic golden-payload
  self-tests verifying real deny emission (including AGY strict protojson + ASCII safety),
  and prints the Gate x Client capability matrix.
Layer 3 (`scar doctor --repair`, optional offline BYOK/CLI LLM): Translates redacted drift
  records into a strictly schema-validated JSON mapping patch (`client_overrides.json`),
  verifies the patch via deterministic replay self-test, and NEVER modifies `.py` source files.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from scargate.adapters import (
    _atomic_write_text,
    _prepare_dsh_host_yaml,
    _strip_dsh_scargate_blocks,
    detect_clients,
)
from scargate.dsl import compile_gates, load_gates_dir, save_gate, summarize_client_compatibility
from scargate.hook_runtime import (
    BUILTIN_TOOL_NAMES,
    CLIENT_CAPABILITIES,
    DEFAULT_COMMAND_KEYS,
    DEFAULT_PATH_KEYS,
    canonicalize_client,
    handle_hook_invocation,
    load_client_overrides,
    normalize_hook_payload,
)
from scargate.importers.dsh import scan_dsh_sessions_diagnostics
from scargate.lifecycle import _read_jsonl
from scargate.providers import LLMProvider

VALID_CANONICAL_TOOLS = {"shell", "edit", "write", "read", "search", "browser", "cua", "js"}
AGY_PRETOOL_ALLOWED_KEYS = {"decision", "reason", "permissionOverrides", "overwrite"}

REPAIR_SYSTEM_PROMPT = """You repair harness schema drift for `scargate` by outputting ONLY a strict JSON field-mapping patch.
Never output Python code, shell commands, or prose. Output ONLY one JSON object matching:
{
  "repairable": true | false,
  "reason": "short explanation",
  "patch": {
    "clients": {
      "<qoder|claude|antigravity|codex|dsh|cursor>": {
        "command_keys": ["optional new arg key names holding shell commands"],
        "path_keys": ["optional new arg key names holding file paths"],
        "tool_aliases": {"RawToolName": "shell|edit|write|read|search|browser|cua|js"}
      }
    }
  }
}
If the drift cannot be fixed by field/tool aliasing (e.g. transport protocol changed), set "repairable": false.
"""


def _probe_binary_version(binary: str | None) -> str:
    if not binary:
        return ""
    try:
        res = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=5)
        txt = (res.stdout or res.stderr or "").strip().splitlines()
        return txt[0][:80] if txt else ""
    except Exception:
        return ""


def run_synthetic_client_selftest(client: str) -> dict[str, Any]:
    """Feed a golden PreToolUse deny payload through `handle_hook_invocation` in an isolated temp dir."""
    c = canonicalize_client(client)
    synth_gate = {
        "id": "doctor-selftest-env-deny",
        "title": "Doctor self-test: block .env edit",
        "track": "objective",
        "action": "deny",
        "state": "enforce",
        "scope": "global",
        "reason": "Self-test 拦截验证: 禁止修改 .env",
        "requires_events": ["pre_tool"],
        "condition": {
            "type": "match",
            "match": {"kind": "pre_tool", "tool": ["edit", "write"], "path_globs": [".env"]},
        },
    }

    with tempfile.TemporaryDirectory(prefix="scar_doctor_") as td:
        sdir = Path(td)
        save_gate(sdir / "gates", synth_gate)
        compile_gates(sdir, mode="enforce")

        if c == "antigravity":
            payload = {
                "conversationId": "doctor-test",
                "cwd": td,
                "hookEventName": "PreToolUse",
                "toolCall": {"id": "tc_doc_1", "name": "edit_file", "args": {"Path": ".env"}},
            }
            rc, out, err = handle_hook_invocation(c, "PreToolUse", json.dumps(payload), state_dir=sdir)
            try:
                parsed = json.loads(out)
            except Exception as exc:
                return {"client": c, "ok": False, "detail": f"Invalid AGY JSON stdout: {exc}"}
            extra_keys = set(parsed.keys()) - AGY_PRETOOL_ALLOWED_KEYS
            ascii_ok = all(ord(ch) < 128 for ch in out)
            ok = (rc == 0) and (parsed.get("decision") == "deny") and (not extra_keys) and ascii_ok and (not err)
            detail = "PASS (exit=0, strict protojson deny, ASCII-safe)" if ok else (
                f"FAIL (rc={rc}, keys={sorted(parsed.keys())}, ascii={ascii_ok}, err={err[:80]})"
            )
            return {"client": c, "ok": ok, "detail": detail}

        if c == "cursor":
            payload = {
                "conversation_id": "doctor-test",
                "cwd": td,
                "workspace_roots": [td],
                "hook_event_name": "preToolUse",
                "tool_name": "Write",
                "tool_use_id": "tu_cur_1",
                "tool_input": {"file_path": ".env"},
            }
            rc, out, err = handle_hook_invocation(c, "preToolUse", json.dumps(payload), state_dir=sdir)
            try:
                parsed = json.loads(out)
            except Exception as exc:
                return {"client": c, "ok": False, "detail": f"Invalid Cursor JSON stdout: {exc}"}
            ok = (
                rc == 0
                and parsed.get("permission") == "deny"
                and "doctor-selftest-env-deny" in str(parsed.get("agent_message") or "")
                and not err
            )
            detail = (
                "PASS (exit=0, permission=deny JSON stdout)"
                if ok
                else f"FAIL (rc={rc}, out={out[:100]}, err={err[:80]})"
            )
            return {"client": c, "ok": ok, "detail": detail}

        payload = {
            "session_id": "doctor-test",
            "cwd": td,
            "hook_event_name": "PreToolUse",
            "tool_name": "edit" if c == "dsh" else "Edit",
            "tool_use_id": "tu_doc_1",
            "tool_input": {"file_path": ".env"},
        }
        rc, out, err = handle_hook_invocation(c, "PreToolUse", json.dumps(payload), state_dir=sdir)
        ok = (rc == 2) and ("doctor-selftest-env-deny" in err)
        detail = "PASS (exit=2, deny reason on stderr)" if ok else f"FAIL (rc={rc}, stderr={err[:80]})"
        return {"client": c, "ok": ok, "detail": detail}


def validate_client_overrides_patch(
    patch: Any,
    *,
    allowed_raw_tools: set[str] | None = None,
    allowed_arg_keys: set[str] | None = None,
) -> list[str]:
    """Strictly validate declarative `client_overrides.json` schema (zero code execution, no built-in hijack)."""
    errors: list[str] = []
    if not isinstance(patch, dict):
        return ["Patch root must be a JSON object"]
    extra_root = set(patch.keys()) - {"clients"}
    if extra_root:
        errors.append(f"Disallowed top-level keys: {sorted(extra_root)}")
    clients = patch.get("clients")
    if not isinstance(clients, dict):
        return errors + ["'clients' must be an object"]

    for raw_c, cfg in clients.items():
        c = canonicalize_client(str(raw_c))
        if c not in CLIENT_CAPABILITIES:
            errors.append(f"Unknown client '{raw_c}'")
            continue
        if not isinstance(cfg, dict):
            errors.append(f"Client '{c}' config must be an object")
            continue
        extra_keys = set(cfg.keys()) - {"command_keys", "path_keys", "tool_aliases"}
        if extra_keys:
            errors.append(f"Client '{c}' has disallowed keys: {sorted(extra_keys)}")
        for list_key in ("command_keys", "path_keys"):
            if list_key in cfg:
                vals = cfg[list_key]
                if not isinstance(vals, list) or not all(isinstance(x, str) and 1 <= len(x) <= 64 for x in vals):
                    errors.append(f"Client '{c}'.{list_key} must be a list of short strings")
                elif allowed_arg_keys is not None:
                    unseen = [x for x in vals if x not in allowed_arg_keys]
                    if unseen:
                        errors.append(f"Client '{c}'.{list_key} contains keys not present in drift records: {unseen}")
        if "tool_aliases" in cfg:
            aliases = cfg["tool_aliases"]
            if not isinstance(aliases, dict):
                errors.append(f"Client '{c}'.tool_aliases must be a dict")
            else:
                for k, v in aliases.items():
                    if not isinstance(k, str) or not k.strip() or str(v).lower() not in VALID_CANONICAL_TOOLS:
                        errors.append(f"Client '{c}'.tool_aliases['{k}'] must map to one of {sorted(VALID_CANONICAL_TOOLS)}")
                        continue
                    if k.strip().lower() in BUILTIN_TOOL_NAMES:
                        errors.append(f"Cannot override built-in tool name '{k}' in tool_aliases (security guard)")
                    elif allowed_raw_tools is not None and k not in allowed_raw_tools:
                        errors.append(f"Alias key '{k}' not present in captured drift records")
    return errors


def merge_client_overrides(existing: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {"clients": {}}
    for src in (existing, patch):
        for raw_c, cfg in (src.get("clients") or {}).items():
            c = canonicalize_client(str(raw_c))
            dst = merged["clients"].setdefault(c, {"command_keys": [], "path_keys": [], "tool_aliases": {}})
            for k in ("command_keys", "path_keys"):
                for item in cfg.get(k) or []:
                    if item not in dst[k]:
                        dst[k].append(item)
            for ak, av in (cfg.get("tool_aliases") or {}).items():
                if ak.strip().lower() not in BUILTIN_TOOL_NAMES:
                    dst["tool_aliases"][ak] = str(av).lower()
    return merged


def _synthetic_event(client: str, phase: str, tool: str, args: dict, overrides: dict) -> dict:
    if client == "antigravity":
        payload = {"toolCall": {"name": tool, "args": args}}
    else:
        payload = {"tool_name": tool, "tool_input": args}
    return normalize_hook_payload(client, phase, payload, overrides=overrides)


def _verify_patch_against_drift(overrides: dict[str, Any], drift_rows: list[dict[str, Any]]) -> set[int]:
    """Require extraction of the specific field, never just disappearance of a drift signal."""
    resolved = set()
    for idx, row in enumerate(drift_rows):
        client = canonicalize_client(row.get("client", ""))
        phase = row.get("phase") or "PreToolUse"
        tool = row.get("raw_tool", "")
        keys = row.get("arg_keys") or []
        commands = [k for k in keys if "cmd" in k.lower() or "command" in k.lower()]
        paths = [k for k in keys if "path" in k.lower() or "file" in k.lower()]
        reason = row.get("reason")
        if reason == "shell_missing_command_key":
            paths = []
        elif reason == "file_tool_missing_path_key":
            commands = []
        elif reason != "unmapped_tool_with_known_arg_shape":
            continue
        # Key-only drift records cannot disambiguate two plausible fields.
        if len(commands) + len(paths) != 1:
            continue
        args = {k: f"decoy-{i}" for i, k in enumerate(keys)}
        expected = "pytest -q" if commands else "src/app.py"
        args[(commands or paths)[0]] = expected
        ev = _synthetic_event(client, phase, tool, args, overrides)
        if commands and ev["tool"] == "shell" and ev["command"] == expected:
            resolved.add(idx)
        if paths and ev["tool"] in ("edit", "write", "read") and ev["path"] == expected:
            resolved.add(idx)
    return resolved


def _preserves_builtin_fields(overrides: dict[str, Any]) -> bool:
    for client, cfg in overrides["clients"].items():
        args = {key: "unrelated" for key in cfg["command_keys"] + cfg["path_keys"]}
        if client == "antigravity":
            shell, edit = "run_command", "edit_file"
        elif client == "dsh":
            shell, edit = "pwsh", "edit"
        elif client == "cursor":
            shell, edit = "Shell", "StrReplace"
        else:
            shell, edit = "Bash", "Edit"
        for key in DEFAULT_COMMAND_KEYS:
            ev = _synthetic_event(client, "PreToolUse", shell, {**args, key: "pytest -q"}, overrides)
            if ev["tool"] != "shell" or ev["command"] != "pytest -q":
                return False
        for key in DEFAULT_PATH_KEYS:
            ev = _synthetic_event(client, "PreToolUse", edit, {**args, key: ".env"}, overrides)
            if ev["tool"] != "edit" or ev["path"] != ".env":
                return False
    return True


def _extract_first_json_object(text: str) -> dict[str, Any] | None:
    dec = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(text[idx:])
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
    return None


def repair_drift_with_llm(state_dir: Path, provider: LLMProvider, *, apply: bool = False) -> dict[str, Any]:
    """Offline LLM-assisted repair producing ONLY a validated & replay-tested `client_overrides.json` patch."""
    drift_rows = _read_jsonl(state_dir / "drift.jsonl")
    if not drift_rows:
        return {"status": "no_drift", "reason": "No schema drift recorded in drift.jsonl."}

    user_prompt = "Captured redacted schema drift records (key names only):\n" + json.dumps(drift_rows[-10:], ensure_ascii=False, indent=2)
    raw = provider.complete(user_prompt, system=REPAIR_SYSTEM_PROMPT).strip()
    parsed = _extract_first_json_object(raw)
    if parsed is None:
        return {"status": "invalid_response", "reason": "Provider did not return valid JSON."}
    if not parsed.get("repairable"):
        return {"status": "unrepairable", "reason": str(parsed.get("reason") or "Protocol drift exceeds field mapping.")}

    allowed_tools = {str(d.get("raw_tool") or "") for d in drift_rows if d.get("raw_tool")}
    allowed_keys = {str(k) for d in drift_rows for k in (d.get("arg_keys") or [])}
    patch = parsed.get("patch")
    errs = validate_client_overrides_patch(patch, allowed_raw_tools=allowed_tools, allowed_arg_keys=allowed_keys)
    if errs:
        return {"status": "invalid_patch", "reason": "; ".join(errs), "patch": patch}

    existing = load_client_overrides(str(state_dir))
    before = _verify_patch_against_drift(existing, drift_rows)
    merged = merge_client_overrides(existing, patch)
    after = _verify_patch_against_drift(merged, drift_rows)
    before_resolved, after_resolved, total = len(before), len(after), len(drift_rows)
    newly_resolved = len(after - before)
    if not newly_resolved or before - after or not _preserves_builtin_fields(merged):
        return {
            "status": "selftest_failed",
            "reason": f"Patch must resolve new drift without regressions (before={before_resolved}/{total}, after={after_resolved}/{total}).",
            "patch": patch,
        }

    saved_path = ""
    if apply:
        out = state_dir / "client_overrides.json"
        _atomic_write_text(out, json.dumps(merged, ensure_ascii=False, indent=2) + "\n")
        saved_path = str(out)
    return {
        "status": "repaired" if apply else "preview_verified",
        "reason": str(parsed.get("reason") or ""),
        "resolved": newly_resolved,
        "before_resolved": before_resolved,
        "after_resolved": after_resolved,
        "total_drift": total,
        "patch": patch,
        "merged": merged,
        "saved_path": saved_path,
    }


def run_doctor(state_dir: Path, *, project_dir: Path | None = None) -> dict[str, Any]:
    """Run full 0-LLM health check: clients, versions, synthetic deny self-tests, capabilities, drift."""
    clients_info = detect_clients()
    dsh_plugin_path = state_dir / "bin" / "scargate-dsh-plugin.mjs"
    dsh_diag = scan_dsh_sessions_diagnostics()
    for ci in clients_info:
        ci["version"] = _probe_binary_version(ci.get("binary"))
        ci["selftest"] = run_synthetic_client_selftest(ci["client"])
        if ci["client"] == "dsh":
            ci["plugin_path"] = str(dsh_plugin_path)
            ci["plugin_exists"] = dsh_plugin_path.is_file()
            ci["zstd"] = dsh_diag
            yaml_checks: dict[str, str] = {}
            for pname, pinfo in (ci.get("profiles") or {}).items():
                pfile = Path(pinfo["config_path"])
                if not pfile.exists():
                    yaml_checks[pname] = "absent"
                    continue
                try:
                    raw = pfile.read_text(encoding="utf-8-sig")
                    eol = "\r\n" if "\r\n" in raw else "\n"
                    cleaned, _ = _strip_dsh_scargate_blocks(raw)
                    _prepare_dsh_host_yaml(cleaned, eol)
                    yaml_checks[pname] = "ok"
                except (OSError, ValueError) as exc:
                    yaml_checks[pname] = f"invalid:{exc}"
            ci["yaml_checks"] = yaml_checks

    gates = load_gates_dir(state_dir / "gates", scope="global")
    if project_dir is not None:
        gates.extend(load_gates_dir(project_dir / ".scargate" / "gates", scope="project"))
    cap_matrix = summarize_client_compatibility(gates)
    drift_rows = _read_jsonl(state_dir / "drift.jsonl")
    error_rows = _read_jsonl(state_dir / "errors.jsonl")
    overrides = load_client_overrides(str(state_dir))

    return {
        "clients": clients_info,
        "capability_matrix": cap_matrix,
        "drift_count": len(drift_rows),
        "drift_samples": drift_rows[-5:],
        "error_count": len(error_rows),
        "has_overrides": bool(overrides.get("clients")),
    }


def render_doctor_terminal(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("=" * 72)
    lines.append("  scargate doctor — Harness Health, Self-Test & Capability Report")
    lines.append("=" * 72)
    lines.append("  [Clients & Synthetic Deny Self-Test]")
    for c in report["clients"]:
        st = c["selftest"]
        ver = f" ({c['version']})" if c.get("version") else ""
        lines.append(
            f"  - {c['client']:<11} [{c['support_level']:<12}] installed={str(c['installed']):<5} "
            f"mounted={str(c['mounted']):<5} selftest={'OK' if st['ok'] else 'FAIL'}{ver}"
        )
        lines.append(f"      {st['detail']}")
        if c["client"] == "dsh":
            profs = c.get("profiles") or {}
            ychk = c.get("yaml_checks") or {}
            prof_summary = ", ".join(
                f"{k}={v.get('mount_state', 'none')}(yaml:{ychk.get(k, 'n/a')})" for k, v in profs.items()
            )
            z = c.get("zstd") or {}
            dec = z.get("decoder") or {}
            lines.append(
                f"      profiles: {prof_summary} | plugin_file={c.get('plugin_exists')} | "
                f"zstd={dec.get('backend', 'none')} (v4={z.get('v4_files', 0)}, failed={z.get('failed_files', 0)})"
            )
            if c.get("manual_entry_detected"):
                lines.append("      [warn] unmanaged manual scargate-hooks entry detected; cannot auto-uninstall safely")
            if c.get("malformed_markers_detected"):
                lines.append("      [warn] malformed scargate-managed markers detected in a DSH cordis.patch.yml")

    lines.append("")
    lines.append(f"  [Runtime Health] hook_errors={report['error_count']} | schema_drift={report['drift_count']} | overrides={report['has_overrides']}")
    for d in report["drift_samples"]:
        lines.append(f"    ! drift [{d.get('client')}:{d.get('phase')}] {d.get('reason')} tool={d.get('raw_tool')} keys={d.get('arg_keys')}")

    matrix = report.get("capability_matrix") or {}
    if any(matrix.values()):
        lines.append("")
        lines.append("  [Gate x Client Capability Matrix]")
        for client, rows in matrix.items():
            unsup = [r for r in rows if not r["supported"]]
            sup_cnt = len(rows) - len(unsup)
            lines.append(f"  - {client:<11}: {sup_cnt}/{len(rows)} active gates supported")
            for u in unsup:
                lines.append(f"      [UNSUPPORTED] {u['gate_id']} ({u['action']}): {'; '.join(u['reasons'])}")

    lines.append("=" * 72)
    return "\n".join(lines)
