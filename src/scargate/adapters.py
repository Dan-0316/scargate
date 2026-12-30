"""Idempotent hook installation & lossless tagged uninstall for Qoder, Claude Code, and Codex.

CRITICAL CONTRACTS (hardened after Checkpoint #2):
- P0-2 Fail-Open Path Guard: copy `hook_runtime.py` into `state_dir/bin/` and wrap hook command
  with `os.path.isfile(p) or sys.exit(0)` + `-S -E` so deleting/moving source dirs NEVER triggers
  CPython exit code 2 (which would brick tool calls!).
- Never overwrite/restore full settings file on uninstall; filter ONLY sub-hooks containing
  `--scargate-managed` inside each hook group, preserving co-located user hooks & later edits.
- Atomic writes via temp file + `os.replace`; true one-time `.orig.bak` backup.
- Resolve base (non-venv) Python interpreter path so deleting a venv never breaks hooks.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from scargate.providers import discover_local_cli_binary

SCARGATE_TAG = "--scargate-managed"
AGY_HOOK_NAME = "scargate"
HOOK_EVENTS_CLAUDE_LIKE = ("PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop", "UserPromptSubmit")
HOOK_EVENTS_CODEX = ("PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")
HOOK_EVENTS_AGY = ("PreToolUse", "PostToolUse", "PreInvocation", "Stop")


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


def detect_clients() -> list[dict[str, Any]]:
    """Fast detection across the 4 known client paths (no full-disk scan)."""
    home = Path.home()
    specs = [
        ("qoder", "verified", home / ".qoder" / "settings.json", "qodercli"),
        ("claude", "verified", home / ".claude" / "settings.json", "claude"),
        ("antigravity", "verified", home / ".gemini" / "config" / "hooks.json", "agy"),
        ("codex", "verified", home / ".codex" / "hooks.json", "codex"),
    ]
    found: list[dict[str, Any]] = []
    for name, support_level, cfg_path, cli_key in specs:
        binary = discover_local_cli_binary(cli_key)
        cfg_exists = cfg_path.exists()
        mounted = _is_mounted_in_file(cfg_path, client=name) if cfg_exists else False
        installed = bool(binary or cfg_path.parent.exists() or (name == "antigravity" and (home / ".gemini" / "antigravity").exists()))
        found.append(
            {
                "client": name,
                "support_level": support_level,
                "binary": binary,
                "installed": installed,
                "config_path": str(cfg_path),
                "mounted": mounted,
            }
        )
    return found


def _resolve_stable_python_exe() -> str:
    """Resolve base (non-venv) Python executable so deleting a disposable venv never breaks hooks."""
    base_prefix = Path(getattr(sys, "base_prefix", sys.prefix))
    if base_prefix != Path(sys.prefix):
        for cand in (base_prefix / "python.exe", base_prefix / "bin" / "python3", base_prefix / "bin" / "python"):
            if cand.exists():
                return cand.resolve().as_posix()
    return Path(sys.executable).resolve().as_posix()


def _install_stable_runtime_copy(state_dir: Path, python_exe: str) -> tuple[str, str]:
    """Copy `hook_runtime.py` + cross-shell fail-open launcher (`scar-hook.cmd`/`.sh`) into `state_dir/bin/`."""
    src = Path(__file__).resolve().parent / "hook_runtime.py"
    bin_dir = state_dir / "bin"
    dest_py = bin_dir / "hook_runtime.py"
    _atomic_write_text(dest_py, src.read_text(encoding="utf-8"))

    if os.name == "nt":
        py_win = python_exe.replace("/", "\\")
        launcher = bin_dir / "scar-hook.cmd"
        cmd_body = (
            "@echo off\r\n"
            'if not exist "%~dp0hook_runtime.py" exit /b 0\r\n'
            f'"{py_win}" -S -E "%~dp0hook_runtime.py" %*\r\n'
        )
        _atomic_write_text(launcher, cmd_body)
        launcher_str = launcher.resolve().as_posix()
        # Use Windows 8.3 short path only if path contains spaces (avoids PowerShell quote-as-string syntax error)
        if " " in launcher_str:
            try:
                import ctypes

                buf = ctypes.create_unicode_buffer(512)
                if ctypes.windll.kernel32.GetShortPathNameW(str(launcher.resolve()), buf, 512):
                    launcher_str = buf.value.replace("\\", "/")
            except Exception:
                pass
        return dest_py.resolve().as_posix(), launcher_str

    launcher = bin_dir / "scar-hook.sh"
    sh_body = (
        "#!/bin/sh\n"
        'DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\n'
        '[ -f "$DIR/hook_runtime.py" ] || exit 0\n'
        f'exec "{python_exe}" -S -E "$DIR/hook_runtime.py" "$@"\n'
    )
    _atomic_write_text(launcher, sh_body)
    os.chmod(launcher, 0o755)
    return dest_py.resolve().as_posix(), launcher.resolve().as_posix()


def _is_scargate_subhook(sub: Any) -> bool:
    if not isinstance(sub, dict):
        return False
    cmd = str(sub.get("command") or "")
    normalized = cmd.replace("\\", "/")
    return bool(
        re.search(r"""(?:^|[\s"'])--scargate-managed(?=$|[\s"'])""", cmd)
        or re.search(
            r"""(?:^|[/\s"'])\.?scargate/bin/(?:hook_runtime\.py|scar-hook\.(?:sh|cmd))(?=$|[\s"'])""",
            normalized, re.IGNORECASE,
        )
    )


def _strip_scargate_from_entries(entries: list[Any]) -> tuple[list[Any], int]:
    """Filter ONLY scargate sub-hooks inside each group; drop group only if its hooks list becomes empty."""
    kept_groups: list[Any] = []
    removed = 0
    for grp in entries:
        if not isinstance(grp, dict):
            kept_groups.append(grp)
            continue
        subhooks = grp.get("hooks")
        if isinstance(subhooks, list):
            kept_subs = [s for s in subhooks if not _is_scargate_subhook(s)]
            diff = len(subhooks) - len(kept_subs)
            removed += diff
            if kept_subs or not diff:
                new_grp = dict(grp)
                new_grp["hooks"] = kept_subs
                kept_groups.append(new_grp)
        elif _is_scargate_subhook(grp):
            removed += 1
        else:
            kept_groups.append(grp)
    return kept_groups, removed


def _canonical_adapter_client(client: str) -> str:
    c = (client or "").lower().strip()
    return "antigravity" if c in ("agy", "antigravity") else c


def _is_mounted_in_file(path: Path, *, client: str = "") -> bool:
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    if _canonical_adapter_client(client) == "antigravity" or AGY_HOOK_NAME in data:
        blk = data.get(AGY_HOOK_NAME)
        if isinstance(blk, dict):
            for entries in blk.values():
                if isinstance(entries, list):
                    _, cnt = _strip_scargate_from_entries(entries)
                    if cnt > 0:
                        return True
        if _canonical_adapter_client(client) == "antigravity":
            return False
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    for entries in hooks.values():
        if isinstance(entries, list):
            _, cnt = _strip_scargate_from_entries(entries)
            if cnt > 0:
                return True
    return False


def _resolve_target_path(client: str, *, project_dir: Path | None = None, config_path: Path | None = None) -> Path:
    if config_path is not None:
        return config_path
    c = _canonical_adapter_client(client)
    if c == "antigravity":
        if project_dir is not None:
            return project_dir / ".agents" / "hooks.json"
        return Path.home() / ".gemini" / "config" / "hooks.json"
    base = project_dir if project_dir is not None else Path.home()
    if c == "qoder":
        return base / ".qoder" / "settings.json"
    if c == "claude":
        return base / ".claude" / "settings.json"
    if c == "codex":
        return base / ".codex" / "hooks.json"
    raise ValueError(f"Unsupported client '{client}'. Choose from qoder, claude, antigravity (agy), codex.")


def _backup_once(target: Path, backup_dir: Path) -> Path | None:
    """Create a single untouched `.orig.bak` backup on first mount only."""
    if not target.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / f"{target.parent.name}_{target.name}.orig.bak"
    if not dest.exists():
        shutil.copy2(target, dest)
        return dest
    return dest


def build_fail_open_hook_command(launcher_path: str, client: str, event_name: str) -> str:
    """Cross-shell (PowerShell / cmd / Git Bash / POSIX sh) fail-open hook command."""
    lp = launcher_path.replace("\\", "/")
    if " " in lp and os.name != "nt":
        lp = f'"{lp}"'
    return f"{lp} {client} {event_name} {SCARGATE_TAG}"


def mount_hooks(
    client: str,
    *,
    state_dir: Path,
    project_dir: Path | None = None,
    config_path: Path | None = None,
    python_exe: str | None = None,
) -> dict[str, Any]:
    """Idempotently mount scargate hooks without clobbering co-located user hooks/settings."""
    c = _canonical_adapter_client(client)
    target = _resolve_target_path(c, project_dir=project_dir, config_path=config_path)
    backup = _backup_once(target, state_dir / "backups")

    if target.exists():
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError(f"Config file {target} does not contain a JSON object.")
    else:
        data = {}

    py = python_exe or _resolve_stable_python_exe()
    rt, launcher = _install_stable_runtime_copy(state_dir, py)

    if c == "antigravity":
        # AGY hooks.json schema: top-level named hook key (`"scargate"`), preserving all sibling hooks!
        agy_block: dict[str, Any] = {
            "enabled": True,
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": build_fail_open_hook_command(launcher, "antigravity", "PreToolUse"),
                            "timeout": 15,
                        }
                    ],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": build_fail_open_hook_command(launcher, "antigravity", "PostToolUse"),
                            "timeout": 15,
                        }
                    ],
                }
            ],
            "PreInvocation": [
                {
                    "type": "command",
                    "command": build_fail_open_hook_command(launcher, "antigravity", "PreInvocation"),
                    "timeout": 15,
                }
            ],
            "Stop": [
                {
                    "type": "command",
                    "command": build_fail_open_hook_command(launcher, "antigravity", "Stop"),
                    "timeout": 15,
                }
            ],
        }
        existing = data.get(AGY_HOOK_NAME, {})
        if not isinstance(existing, dict):
            raise ValueError("Expected an object for the scargate hook group")
        for event in HOOK_EVENTS_AGY:
            prior = existing.get(event, [])
            if not isinstance(prior, list):
                raise ValueError(f"Expected a list for scargate.{event}")
            kept, _ = _strip_scargate_from_entries(prior)
            agy_block[event] = kept + agy_block[event]
        data[AGY_HOOK_NAME] = {**existing, **agy_block}
        _atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return {
            "client": c,
            "config_path": str(target),
            "runtime_copy": rt,
            "backup_path": str(backup) if backup else None,
            "events_mounted": list(HOOK_EVENTS_AGY),
        }

    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
        data["hooks"] = hooks

    events = HOOK_EVENTS_CODEX if c == "codex" else HOOK_EVENTS_CLAUDE_LIKE

    for ev_name in events:
        existing = hooks.get(ev_name)
        cleaned, _ = _strip_scargate_from_entries(existing if isinstance(existing, list) else [])
        entry: dict[str, Any] = {
            "hooks": [
                {
                    "type": "command",
                    "command": build_fail_open_hook_command(launcher, c, ev_name),
                    "timeout": 15,
                }
            ]
        }
        if ev_name in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
            entry["matcher"] = ".*"
        cleaned.append(entry)
        hooks[ev_name] = cleaned

    _atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {
        "client": c,
        "config_path": str(target),
        "runtime_copy": rt,
        "backup_path": str(backup) if backup else None,
        "events_mounted": list(events),
    }


def unmount_hooks(
    client: str,
    *,
    project_dir: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Losslessly remove ONLY scargate-managed sub-hooks, preserving co-located user hooks & edits."""
    c = _canonical_adapter_client(client)
    target = _resolve_target_path(c, project_dir=project_dir, config_path=config_path)
    if not target.exists():
        return {"client": c, "config_path": str(target), "removed": 0}

    data = json.loads(target.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        return {"client": c, "config_path": str(target), "removed": 0}

    if c == "antigravity":
        blk = data.get(AGY_HOOK_NAME)
        if not isinstance(blk, dict):
            return {"client": c, "config_path": str(target), "removed": 0}
        removed = 0
        for ev_name in list(blk.keys()):
            entries = blk.get(ev_name)
            if isinstance(entries, list):
                kept, cnt = _strip_scargate_from_entries(entries)
                removed += cnt
                if kept:
                    blk[ev_name] = kept
                else:
                    blk.pop(ev_name, None)
        if not any(isinstance(v, list) and v for v in blk.values()):
            data.pop(AGY_HOOK_NAME, None)
        _atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return {"client": c, "config_path": str(target), "removed": removed}

    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return {"client": c, "config_path": str(target), "removed": 0}

    removed = 0
    empty_keys: list[str] = []
    for ev_name, entries in list(hooks.items()):
        if not isinstance(entries, list):
            continue
        kept, cnt = _strip_scargate_from_entries(entries)
        removed += cnt
        if kept:
            hooks[ev_name] = kept
        else:
            empty_keys.append(ev_name)

    for k in empty_keys:
        hooks.pop(k, None)
    if not hooks:
        data.pop("hooks", None)

    _atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {"client": c, "config_path": str(target), "removed": removed}
