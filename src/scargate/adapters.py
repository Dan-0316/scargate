"""Idempotent hook installation & lossless tagged uninstall for Qoder, Claude Code, Antigravity, Codex, DeepSeek Harness, and Cursor.

CRITICAL CONTRACTS (hardened after Checkpoint #2 & Codex P0/P1 audit):
- P0-2 Fail-Open Path Guard: copy `hook_runtime.py` into `state_dir/bin/` and wrap hook command
  with `os.path.isfile(p) or sys.exit(0)` + `-S -E` so deleting/moving source dirs NEVER triggers
  CPython exit code 2 (which would brick tool calls!).
- Never overwrite/restore full settings file on uninstall; filter ONLY sub-hooks containing
  `--scargate-managed` inside each hook group, preserving co-located user hooks & later edits.
- Atomic writes via temp file + `os.replace`; true one-time `.orig.bak` backup.
- Resolve base (non-venv) Python interpreter path so deleting a venv never breaks hooks.
- DSH YAML edits strictly validate managed markers and host YAML shape, preserving BOM, line
  endings, nested `[]`, block scalars (`|+`), comments, and `!!js` expressions untouched.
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

from scargate.dsh_plugin import render_dsh_plugin_mjs
from scargate.providers import discover_local_cli_binary

SCARGATE_TAG = "--scargate-managed"
AGY_HOOK_NAME = "scargate"
DSH_BLOCK_START = "# scargate-managed-start"
DSH_BLOCK_END = "# scargate-managed-end"
DSH_PROFILES = ("desktop", "headless", "home")
HOOK_EVENTS_CLAUDE_LIKE = ("PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop", "UserPromptSubmit")
HOOK_EVENTS_CODEX = ("PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")
HOOK_EVENTS_AGY = ("PreToolUse", "PostToolUse", "PreInvocation", "Stop")
HOOK_EVENTS_DSH = ("PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop")
HOOK_EVENTS_CURSOR = ("preToolUse", "postToolUse", "postToolUseFailure", "beforeSubmitPrompt", "stop")
CURSOR_TOOL_MATCHER_EVENTS = {"preToolUse", "postToolUse", "postToolUseFailure"}
_EMPTY_ARRAY_LINE_RE = re.compile(r"^\[\](?:[ \t]*(#.*))?$")
_YAML_DOC_END_RE = re.compile(r"^\.\.\.(?:[ \t]+(?:#.*)?|[ \t]*#.*)?$")
_YAML_DOC_START_RE = re.compile(r"^---(?:[ \t]+(?:#.*)?|[ \t]*#.*)?$")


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


def resolve_dsh_home() -> Path:
    """Canonical DSH_HOME resolver aligned with DSH `dsh-home-paths` (blank fallback, `~` expand, resolve)."""
    env_home = os.environ.get("DSH_HOME")
    if not env_home or not env_home.strip():
        return (Path.home() / ".dsh").resolve()
    return Path(env_home.strip()).expanduser().resolve()


def dsh_profile_patch_paths(dsh_home: Path | None = None) -> dict[str, Path]:
    base = dsh_home or resolve_dsh_home()
    return {
        "desktop": base / "profiles" / "desktop" / "cordis.patch.yml",
        "headless": base / "profiles" / "headless" / "cordis.patch.yml",
        "home": base / "cordis.patch.yml",
    }


def _dsh_mount_state(path: Path) -> str:
    """Return `'managed'`, `'manual'`, `'malformed'`, or `'none'` for a DSH patch file."""
    if not path.exists():
        return "none"
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return "none"
    try:
        _, count = _strip_dsh_scargate_blocks(raw)
        if count > 0:
            return "managed"
    except ValueError:
        return "malformed"
    if "scargate-dsh-plugin.mjs" in raw and "scargate-hooks" in raw:
        return "manual"
    return "none"


def detect_clients() -> list[dict[str, Any]]:
    """Fast detection across known client paths (no full-disk scan)."""
    home = Path.home()
    dsh_home = resolve_dsh_home()
    dsh_paths = dsh_profile_patch_paths(dsh_home)
    specs = [
        ("qoder", "verified", home / ".qoder" / "settings.json", "qodercli"),
        ("claude", "verified", home / ".claude" / "settings.json", "claude"),
        ("antigravity", "verified", home / ".gemini" / "config" / "hooks.json", "agy"),
        ("codex", "verified", home / ".codex" / "hooks.json", "codex"),
        ("dsh", "verified", dsh_paths["desktop"], "dsh"),
        ("cursor", "experimental", home / ".cursor" / "hooks.json", "cursor-agent"),
    ]
    found: list[dict[str, Any]] = []
    for name, support_level, cfg_path, cli_key in specs:
        binary = discover_local_cli_binary(cli_key)
        cfg_exists = cfg_path.exists()
        extra: dict[str, Any] = {}
        if name == "dsh":
            prof_states = {p: _dsh_mount_state(pth) for p, pth in dsh_paths.items()}
            mounted = any(st == "managed" for st in prof_states.values())
            extra["profiles"] = {
                p: {
                    "config_path": str(pth),
                    "exists": pth.exists(),
                    "mount_state": prof_states[p],
                    "mounted": prof_states[p] == "managed",
                }
                for p, pth in dsh_paths.items()
            }
            if any(st == "manual" for st in prof_states.values()):
                extra["manual_entry_detected"] = True
            if any(st == "malformed" for st in prof_states.values()):
                extra["malformed_markers_detected"] = True
        else:
            mounted = _is_mounted_in_file(cfg_path, client=name) if cfg_exists else False

        installed = bool(
            binary
            or cfg_path.parent.exists()
            or (name == "antigravity" and (home / ".gemini" / "antigravity").exists())
            or (name == "dsh" and dsh_home.exists())
            or (name == "cursor" and (home / ".cursor").exists())
        )
        row: dict[str, Any] = {
            "client": name,
            "support_level": support_level,
            "binary": binary,
            "installed": installed,
            "config_path": str(cfg_path),
            "mounted": mounted,
        }
        row.update(extra)
        found.append(row)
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
        _atomic_write_text(launcher, cmd_body, newline="")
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
    _atomic_write_text(launcher, sh_body, newline="")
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
            normalized,
            re.IGNORECASE,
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
    if c in ("agy", "antigravity"):
        return "antigravity"
    if c in ("dsh", "deepseek", "deepseek-harness", "deepseek_harness"):
        return "dsh"
    if c in ("cursor", "cursor-agent", "cursor_agent"):
        return "cursor"
    return c


_MANAGED_ALLOWED_KEYS = frozenset(
    {"name", "disabled", "config", "pythonExe", "runtimePath", "stateDir", "client", "tag"}
)


def _validate_dsh_managed_block_body(block_lines: list[str]) -> None:
    """Strictly verify managed block contains ONLY scargate's single `scargate-hooks` insert entry (P0-C).

    Rejects both top-level user items AND sibling plugin items inserted inside `- insert:`.
    """
    non_empty = [ln.rstrip("\r\n") for ln in block_lines if ln.strip() and not ln.strip().startswith("#")]
    if not non_empty:
        raise ValueError("Empty scargate managed block; refusing to edit.")
    top_items = [ln for ln in non_empty if ln == "-" or ln.startswith("- ")]
    if len(top_items) != 1 or top_items[0].strip() != "- insert:" or non_empty[0] != "- insert:":
        raise ValueError("Unexpected top-level YAML entries inside scargate managed markers; refusing to edit.")

    nested_list_items = [ln for ln in non_empty[1:] if re.match(r"^[ \t]+-(?:[ \t]+|$)", ln)]
    if len(nested_list_items) != 1 or nested_list_items[0].strip() != "- id: scargate-hooks":
        raise ValueError("Extra or modified plugin entry inside scargate managed `- insert:` block; refusing to edit.")

    for ln in non_empty[1:]:
        if ln == nested_list_items[0]:
            continue
        m = re.match(r"^[ \t]+([A-Za-z_][A-Za-z0-9_]*)\s*:", ln)
        if not m or m.group(1) not in _MANAGED_ALLOWED_KEYS:
            raise ValueError(f"Unrecognized line inside scargate managed block ({ln.strip()[:40]}); refusing to edit.")

    joined = "\n".join(non_empty)
    if "--scargate-managed" not in joined:
        raise ValueError("Managed marker block missing scargate tag; refusing to edit.")


def _strip_dsh_scargate_blocks(text: str) -> tuple[str, int]:
    """Strictly remove only balanced 0-indent scargate-managed YAML blocks without altering adjacent user newlines.

    Raises `ValueError` (leaving caller's file untouched) if orphan, nested, indented, or
    user-modified managed blocks exist, and preserves all user whitespace/CRLF/comments/`|+` scalars.
    """
    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    block_buf: list[str] = []
    in_block = False
    removed = 0
    for ln in lines:
        no_eol = ln.rstrip("\r\n")
        stripped = no_eol.strip()
        is_start = stripped == DSH_BLOCK_START
        is_end = stripped == DSH_BLOCK_END
        if is_start or is_end:
            if no_eol != stripped:
                raise ValueError("Indented scargate marker found in DSH patch YAML; refusing to edit.")
            if is_start:
                if in_block:
                    raise ValueError("Nested # scargate-managed-start marker found in DSH patch YAML.")
                in_block = True
                block_buf = []
                continue
            if is_end:
                if not in_block:
                    raise ValueError("Orphan # scargate-managed-end marker found in DSH patch YAML.")
                _validate_dsh_managed_block_body(block_buf)
                in_block = False
                block_buf = []
                removed += 1
                continue
        if in_block:
            block_buf.append(ln)
        else:
            kept.append(ln)
    if in_block:
        raise ValueError("Unclosed # scargate-managed-start marker found in DSH patch YAML.")
    return "".join(kept), removed


def _has_yaml_entries(text: str) -> bool:
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or _YAML_DOC_START_RE.match(s) or _EMPTY_ARRAY_LINE_RE.match(s):
            continue
        return True
    return False


def _prepare_dsh_host_yaml(text: str, eol: str) -> str:
    """Validate host DSH YAML structure and remove standalone top-level empty array `[]` only.

    Never strips nested `[]`, never corrupts `|+` block scalars or inline comments, and raises
    `ValueError` on unsupported top-level YAML shapes (flow arrays, indented sequences, mappings, `...`).
    """
    lines = text.splitlines(keepends=True)
    significant: list[tuple[int, str]] = []
    saw_doc_start = False
    for idx, ln in enumerate(lines):
        no_eol = ln.rstrip("\r\n")
        st = no_eol.strip()
        if not st or st.startswith("#"):
            continue
        if _YAML_DOC_END_RE.match(st):
            raise ValueError("Unsupported YAML document-end marker ('...') in DSH patch file; refusing to append.")
        if _YAML_DOC_START_RE.match(st):
            if saw_doc_start or significant:
                raise ValueError("Unsupported multi-document YAML ('---') in DSH patch file; refusing to append.")
            saw_doc_start = True
            continue
        significant.append((idx, no_eol))

    if not significant:
        return text

    # Case 1: entire non-comment document is a single top-level empty array `[]` (optionally with `# comment`)
    if len(significant) == 1:
        idx, no_eol = significant[0]
        m = _EMPTY_ARRAY_LINE_RE.match(no_eol)
        if m and no_eol == no_eol.lstrip():
            comment = m.group(1)
            new_lines = list(lines)
            if comment:
                new_lines[idx] = comment + eol
            else:
                new_lines.pop(idx)
            return "".join(new_lines)

    # Case 2: non-empty user YAML — must be a 0-indent top-level block sequence (`- ...`)
    _, first_no_eol = significant[0]
    first_stripped = first_no_eol.lstrip()
    if first_stripped.startswith("["):
        raise ValueError("Unsupported top-level flow array in DSH patch file; convert to block sequence before mounting.")
    if first_no_eol != first_stripped:
        raise ValueError("Unsupported indented top-level YAML sequence in DSH patch file; refusing to append.")
    if not (first_no_eol == "-" or first_no_eol.startswith("- ")):
        raise ValueError("Unsupported non-sequence top-level YAML in DSH patch file; expected a list of patch entries.")

    return text


def _build_dsh_patch_block(plugin_path: Path, python_exe: str, runtime_path: str, state_dir: Path, eol: str = "\n") -> str:
    plugin_uri = plugin_path.resolve().as_uri()
    plugin_posix = plugin_path.resolve().as_posix()
    py_posix = python_exe.replace("\\", "/")
    rt_posix = runtime_path.replace("\\", "/")
    sd_posix = state_dir.resolve().as_posix()
    # P1-8: statSync().isFile() with try/catch returning true (fail-open disabled) if missing or non-file or unsupported runtime
    disabled_expr = (
        f"(() => {{ try {{ return !process.getBuiltinModule('node:fs').statSync({json.dumps(plugin_posix)}).isFile() }} "
        f"catch {{ return true }} }})()"
    )
    rows = [
        DSH_BLOCK_START,
        "- insert:",
        "    - id: scargate-hooks",
        f"      name: {json.dumps(plugin_uri)}",
        f"      disabled: !!js {json.dumps(disabled_expr)}",
        "      config:",
        f"        pythonExe: {json.dumps(py_posix)}",
        f"        runtimePath: {json.dumps(rt_posix)}",
        f"        stateDir: {json.dumps(sd_posix)}",
        "        client: dsh",
        f"        tag: {json.dumps(SCARGATE_TAG)}",
        DSH_BLOCK_END,
    ]
    return eol.join(rows) + eol


def _is_mounted_in_file(path: Path, *, client: str = "") -> bool:
    if not path.exists():
        return False
    c = _canonical_adapter_client(client)
    if c == "dsh" or path.suffix.lower() in (".yml", ".yaml"):
        return _dsh_mount_state(path) == "managed"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    if c == "antigravity" or AGY_HOOK_NAME in data:
        blk = data.get(AGY_HOOK_NAME)
        if isinstance(blk, dict):
            for entries in blk.values():
                if isinstance(entries, list):
                    _, cnt = _strip_scargate_from_entries(entries)
                    if cnt > 0:
                        return True
        if c == "antigravity":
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


def _resolve_target_path(
    client: str,
    *,
    project_dir: Path | None = None,
    config_path: Path | None = None,
    profile: str | None = None,
) -> Path:
    if config_path is not None:
        return config_path
    c = _canonical_adapter_client(client)
    if c == "antigravity":
        if project_dir is not None:
            return project_dir / ".agents" / "hooks.json"
        return Path.home() / ".gemini" / "config" / "hooks.json"
    if c == "dsh":
        if project_dir is not None:
            return project_dir / ".dsh" / "cordis.patch.yml"
        prof = (profile or "desktop").strip().lower()
        paths = dsh_profile_patch_paths()
        if prof not in paths:
            raise ValueError(f"Unsupported DSH profile '{profile}'. Choose from {', '.join(DSH_PROFILES)}.")
        return paths[prof]
    base = project_dir if project_dir is not None else Path.home()
    if c == "qoder":
        return base / ".qoder" / "settings.json"
    if c == "claude":
        return base / ".claude" / "settings.json"
    if c == "codex":
        return base / ".codex" / "hooks.json"
    if c == "cursor":
        return base / ".cursor" / "hooks.json"
    raise ValueError(f"Unsupported client '{client}'. Choose from qoder, claude, antigravity (agy), codex, dsh, cursor.")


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
    profile: str | None = None,
) -> dict[str, Any]:
    """Idempotently mount scargate hooks without clobbering co-located user hooks/settings."""
    c = _canonical_adapter_client(client)
    target = _resolve_target_path(c, project_dir=project_dir, config_path=config_path, profile=profile)
    backup = _backup_once(target, state_dir / "backups")

    py = python_exe or _resolve_stable_python_exe()
    rt, launcher = _install_stable_runtime_copy(state_dir, py)

    if c == "dsh":
        raw_bytes = target.read_bytes() if target.exists() else b""
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        raw_existing = raw_bytes.decode("utf-8-sig") if raw_bytes else ""
        eol = "\r\n" if "\r\n" in raw_existing else "\n"
        # Validate BEFORE mutating plugin or target file
        cleaned, _ = _strip_dsh_scargate_blocks(raw_existing)
        host_body = _prepare_dsh_host_yaml(cleaned, eol)

        plugin_path = state_dir / "bin" / "scargate-dsh-plugin.mjs"
        _atomic_write_text(plugin_path, render_dsh_plugin_mjs(), newline="")
        block = _build_dsh_patch_block(plugin_path, py, rt, state_dir, eol=eol)

        # P0-C: Append managed block directly without inserting/removing external blank lines,
        # so trailing `|+` block scalar newlines round-trip byte-for-byte on mount & unmount!
        if host_body:
            if not host_body.endswith(("\n", "\r")):
                host_body += eol
            new_text = host_body + block
        else:
            new_text = block
        if has_bom:
            new_text = "\ufeff" + new_text
        _atomic_write_text(target, new_text, newline="")
        out: dict[str, Any] = {
            "client": c,
            "profile": profile or ("project" if project_dir is not None else "desktop"),
            "config_path": str(target),
            "runtime_copy": rt,
            "plugin_path": str(plugin_path),
            "backup_path": str(backup) if backup else None,
            "events_mounted": list(HOOK_EVENTS_DSH),
        }
        if project_dir is not None and config_path is None:
            out["warnings"] = [
                f"DSH does not auto-load project-local patch files; launch with `dsh --patch \"{target}\"` "
                f"or mount to `--profile home` / `--profile desktop` / `--profile headless`."
            ]
        return out

    if target.exists():
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError(f"Config file {target} does not contain a JSON object.")
    else:
        data = {}

    if c == "antigravity":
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
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": build_fail_open_hook_command(launcher, "antigravity", "PreInvocation"),
                            "timeout": 15,
                        }
                    ],
                }
            ],
            "Stop": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": build_fail_open_hook_command(launcher, "antigravity", "Stop"),
                            "timeout": 15,
                        }
                    ],
                }
            ],
        }
        # Keep PreInvocation without matcher (matches AGY protojson schema)
        agy_block["PreInvocation"] = [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": build_fail_open_hook_command(launcher, "antigravity", "PreInvocation"),
                        "timeout": 15,
                    }
                ],
            }
        ]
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

    if c == "cursor":
        # Cursor hooks.json schema (v1): {"version": 1, "hooks": { "<event>": [ {"command": "...", "matcher": ".*", "timeout": 15} ] }}
        data.setdefault("version", 1)
        if "hooks" in data and not isinstance(data["hooks"], dict):
            raise ValueError(f"Expected 'hooks' to be an object in {target}; refusing to overwrite.")
        hooks = data.setdefault("hooks", {})
        for ev_name in HOOK_EVENTS_CURSOR:
            if ev_name in hooks and not isinstance(hooks[ev_name], list):
                raise ValueError(f"Expected 'hooks.{ev_name}' to be a list in {target}; refusing to overwrite.")
            existing = hooks.get(ev_name)
            cleaned, _ = _strip_scargate_from_entries(existing or [])
            entry: dict[str, Any] = {
                "command": build_fail_open_hook_command(launcher, "cursor", ev_name),
                "timeout": 15,
            }
            if ev_name in CURSOR_TOOL_MATCHER_EVENTS:
                entry["matcher"] = ".*"
            cleaned.append(entry)
            hooks[ev_name] = cleaned
        _atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return {
            "client": c,
            "support_level": "experimental",
            "config_path": str(target),
            "runtime_copy": rt,
            "backup_path": str(backup) if backup else None,
            "events_mounted": list(HOOK_EVENTS_CURSOR),
        }

    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
        data["hooks"] = hooks

    events = HOOK_EVENTS_CODEX if c == "codex" else HOOK_EVENTS_CLAUDE_LIKE

    for ev_name in events:
        existing = hooks.get(ev_name)
        cleaned, _ = _strip_scargate_from_entries(existing if isinstance(existing, list) else [])
        entry = {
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
    profile: str | None = None,
) -> dict[str, Any]:
    """Losslessly remove ONLY scargate-managed sub-hooks, preserving co-located user hooks & edits."""
    c = _canonical_adapter_client(client)
    target = _resolve_target_path(c, project_dir=project_dir, config_path=config_path, profile=profile)
    if not target.exists():
        return {"client": c, "config_path": str(target), "removed": 0}

    if c == "dsh":
        raw_bytes = target.read_bytes()
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        raw = raw_bytes.decode("utf-8-sig")
        eol = "\r\n" if "\r\n" in raw else "\n"
        cleaned, removed = _strip_dsh_scargate_blocks(raw)
        if removed:
            if _has_yaml_entries(cleaned):
                # Preserve exact user lines (including `|+` block scalar trailing spaces!)
                new_text = cleaned
                if new_text and not new_text.endswith(("\n", "\r")):
                    new_text += eol
            elif cleaned.strip():
                body = cleaned if cleaned.endswith(("\n", "\r")) else (cleaned + eol)
                new_text = body + "[]" + eol
            else:
                new_text = "[]" + eol
            if has_bom:
                new_text = "\ufeff" + new_text
            _atomic_write_text(target, new_text, newline="")
        return {"client": c, "config_path": str(target), "removed": removed}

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
        elif cnt > 0:
            # Only drop keys that became empty because scargate removed its own entries (preserve user empty arrays!)
            empty_keys.append(ev_name)

    for k in empty_keys:
        hooks.pop(k, None)
    # P1-L: Cursor requires `"hooks": {}` object alongside `"version": 1`; never delete `hooks` on Cursor.
    if not hooks and c != "cursor":
        data.pop("hooks", None)

    _atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {"client": c, "config_path": str(target), "removed": removed}
