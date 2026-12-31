"""Zero-third-party-dependency hot path for scargate hooks AND offline backtesting.

CRITICAL CONTRACT:
- Use only the Python standard library so Windows cold-start remains lightweight without a daemon.
- Both live hooks and offline backtest share `evaluate_gate` + `normalize_hook_payload` here
  to guarantee 100% online/offline parity.
- Never read untrusted compiled files from `cwd`; read ONLY from trusted `state_dir`.
- Binary UTF-8 stdin/stdout/stderr to prevent cp936/GBK corruption on Chinese Windows.
- Absolute fail-open: any uncaught error (including inside `main()`) logs and exits 0.
- Self-contamination guard: `SCARGATE_DISABLE=1` exits 0 immediately.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
import zlib

MAX_SHELL_LEN = 8192
MAX_REGEX_LEN = 256
MAX_ARGS_TEXT = 1200
MAX_ERROR_TEXT = 800
MAX_WORKSPACE_SCAN_FILES = 4000
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".scargate", ".pytest_cache", "dist", "build"}

ACTION_PRIORITY = {"deny": 3, "ask": 2, "hint": 1, "allow": 0}

# Tri-state evaluation constants (Cantus review: prevents vacuous truth on missing stdout / missing cwd)
TRI_MATCHED = "matched"
TRI_NOT_MATCHED = "not_matched"
TRI_UNKNOWN = "unknown"

# Explicit per-client protocol capability matrix (honest enforcement: unsupported rules never misbehave silently)
CLIENT_CAPABILITIES: dict[str, set[str]] = {
    "qoder": {
        "pre_tool",
        "post_tool",
        "post_tool_failure",
        "stop",
        "user_prompt_submit",
        "post_output_text",
        "error_text",
        "pre_inline_hint",
    },
    "claude": {
        "pre_tool",
        "post_tool",
        "post_tool_failure",
        "stop",
        "user_prompt_submit",
        "post_output_text",
        "error_text",
        "pre_inline_hint",
    },
    "antigravity": {
        "pre_tool",
        "post_tool",
        "stop",
        "pre_invocation",
        "error_text",
        # Explicitly absent on AGY: `post_output_text` (PostToolUse stdin omits stdout) & `pre_inline_hint`
    },
    "codex": {
        "pre_tool",
        "post_tool",
        "stop",
        "user_prompt_submit",
        "post_output_text",
        "error_text",
        "pre_inline_hint",
    },
    "dsh": {
        "pre_tool",
        "post_tool",
        "stop",
        "user_prompt_submit",
        "post_output_text",
        "error_text",
        # DSH injects tool hints onto the paired post-execute next-step context (not pre-dispatch).
        "post_inline_hint",
    },
    "cursor": {
        "pre_tool",
        "post_tool",
        "post_tool_failure",
        "stop",
        "user_prompt_submit",
        "post_output_text",
        "error_text",
        "pre_inline_hint",
    },
}

DEFAULT_COMMAND_KEYS = ("command", "cmd", "CommandLine", "command_line")
DEFAULT_PATH_KEYS = ("file_path", "path", "TargetFile", "Path", "AbsolutePath", "filePath")
IGNORED_REDIRECT_TARGETS = {"/dev/null", "nul", "null"}

WORKSPACE_PRESETS = {
    "python_project": ("pyproject.toml", "setup.py", "pytest.ini", "requirements.txt", "tests"),
    "js_project": ("package.json", "tsconfig.json"),
    "git_repo": (".git",),
    "latex_notes": ("*.tex",),
    "ml_training": ("train.py", "trainer.py", "accelerate_config.yaml"),
}

PRESET_HISTORY_HINTS = {
    "python_project": re.compile(r"\.py\b|\bpytest\b|pyproject\.toml", re.IGNORECASE),
    "js_project": re.compile(r"\.(?:ts|tsx|js|jsx)\b|package\.json|\bnpm\b|\bpnpm\b", re.IGNORECASE),
    "latex_notes": re.compile(r"\.tex\b|pdflatex|xelatex", re.IGNORECASE),
    "ml_training": re.compile(r"nvidia-smi|train\.py|\btorch\b|lora|qlora|colab|cuda", re.IGNORECASE),
}

SHELL_WRAPPERS = {
    "bash": "posix_c",
    "sh": "posix_c",
    "zsh": "posix_c",
    "cmd": "cmd_c",
    "powershell": "ps_c",
    "pwsh": "ps_c",
}

POSIX_C_FLAG_RE = re.compile(r"^-[a-z]*c$", re.IGNORECASE)
EXIT_CODE_RE = re.compile(r"(?:exit\s*code|exited\s+with\s+code|returncode)\s*[:=]?\s*(-?\d+)", re.IGNORECASE)
APPLY_PATCH_PATH_RE = re.compile(
    r"^\*{3}\s+(?:Update File|Add File|Delete File|Move to):\s*(.+?)\s*$",
    re.MULTILINE,
)
CODEX_TEXT_FAIL_RE = re.compile(
    r"(?:Traceback \(most recent call last\):|={3,}\s*\d+\s+failed\b)",
    re.IGNORECASE,
)
USER_REJECTION_MARKERS = (
    "aborted by user",
    "rejected by user",
    "user declined",
    "denied by user",
    "user doesn't want",
    "browser use rejected",
    "interrupted by user",
)
ERR_MARKERS = (
    "command failed", "traceback (most recent", "non-zero exit", "tool_use_error", "script failed",
    *USER_REJECTION_MARKERS,
)


def parse_apply_patch_paths(patch_text: str) -> tuple[list[str], bool]:
    """Parse Codex/DSH `apply_patch` payloads line-by-line (strict parity with DSH `parsePatch()`).

    - Splits strictly on `/\\r?\\n/` (never Python `.splitlines()` which splits U+2028/U+2029).
    - Mirrors DSH `parse.ts`: inside an `update` op (except final line), only `rstrip()` is applied
      so indented context lines like `' *** End Patch'` or `' *** Add File: ...'` remain context!
    - Returns `(paths, parse_ok)` so malformed patches never silently report `parse_ok=True`.
    """
    if not patch_text or not isinstance(patch_text, str):
        return [], False
    trimmed = patch_text.strip()
    if not trimmed:
        return [], False
    lines = re.split(r"\r?\n", trimmed)
    if len(lines) >= 4 and lines[0] in ("<<EOF", "<<'EOF'", '<<"EOF"') and lines[-1].endswith("EOF"):
        lines = lines[1:-1]
    if len(lines) < 2 or lines[0].strip() != "*** Begin Patch" or lines[-1].strip() != "*** End Patch":
        return [], False
    # Exact mirror of DSH patchLines(): strip one extra trailing \r on every line except the last (\r\r\n).
    lines = [ln[:-1] if (i < len(lines) - 1 and ln.endswith("\r")) else ln for i, ln in enumerate(lines)]

    body = lines[1:]
    out: list[str] = []
    seen: set[str] = set()
    op_kind: str | None = None
    update_has_hunk = False
    update_has_move = False
    update_after_eof = False
    ended = False
    found_any_op = False

    def _add(raw_p: str) -> None:
        p = normalize_path(raw_p.strip().strip('"').strip("'"))
        if p and p not in seen:
            seen.add(p)
            out.append(p)

    for idx, raw_ln in enumerate(body):
        is_last = idx == len(body) - 1
        # Exact mirror of DSH parsePatch(): trimEnd inside update (except final line), else trim
        hdr = raw_ln.rstrip() if (op_kind == "update" and not is_last) else raw_ln.strip()
        if ended and not is_last:
            if raw_ln.strip():
                return out, False
            continue
        if hdr == "*** End Patch":
            ended = True
            op_kind = None
            continue
        if hdr.startswith("*** Add File: "):
            op_kind = "add"
            update_after_eof = False
            found_any_op = True
            _add(hdr[len("*** Add File: ") :])
            continue
        if hdr.startswith("*** Delete File: "):
            op_kind = "delete"
            update_after_eof = False
            found_any_op = True
            _add(hdr[len("*** Delete File: ") :])
            continue
        if hdr.startswith("*** Update File: "):
            op_kind = "update"
            update_has_hunk = False
            update_has_move = False
            update_after_eof = False
            found_any_op = True
            _add(hdr[len("*** Update File: ") :])
            continue
        if op_kind == "update":
            line_r = raw_ln.rstrip()
            if update_after_eof:
                if line_r == "":
                    continue
                if line_r == "@@" or line_r.startswith("@@ "):
                    update_after_eof = False
                    update_has_hunk = True
                    continue
                return out, False
            if not update_has_move and line_r.startswith("*** Move to: "):
                update_has_move = True
                _add(line_r[len("*** Move to: ") :])
                continue
            if line_r == "@@" or line_r.startswith("@@ "):
                update_has_hunk = True
                continue
            if line_r == "*** End of File":
                update_has_hunk = True
                update_after_eof = True
                continue
            if raw_ln == "" or raw_ln[0] in (" ", "+", "-"):
                update_has_hunk = True
                continue
            return out, False
        if op_kind == "add":
            if raw_ln.startswith("+"):
                continue
            return out, False
        if not raw_ln.strip():
            continue
        return out, False

    return out, bool(ended and found_any_op and out)


def extract_apply_patch_paths(patch_text: str) -> list[str]:
    """Return extracted file paths from an `apply_patch` payload (backwards-compatible list API)."""
    return parse_apply_patch_paths(patch_text)[0]


def sanitize_session_id(session_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", (session_id or "default").strip())
    return (cleaned or "default")[:80]


def session_file_key(client: str, session_id: str) -> str:
    client = canonicalize_client(client)
    digest = hashlib.sha256(f"{client}\0{session_id}".encode()).hexdigest()[:20]
    return f"{sanitize_session_id(client)}-{sanitize_session_id(session_id)}-{digest}"


def normalize_path(path: str) -> str:
    return path.replace("\\", "/").strip()


def project_compiled_key(cwd: str) -> str:
    norm = os.path.normcase(os.path.abspath(cwd))
    raw = norm.encode("utf-8")
    c1 = zlib.crc32(raw) & 0xFFFFFFFF
    c2 = zlib.adler32(raw) & 0xFFFFFFFF
    return f"{c1:08x}{c2:08x}"


def compute_project_gates_hash(
    project_dir: str,
    *,
    contents: dict[str, bytes] | None = None,
    playbook_contents: dict[str, bytes] | None = None,
) -> str:
    """Hash and capture the same bytes for compilation, preserving gate-only trust records."""
    digest = hashlib.sha256()
    found = False
    for section, captured in (("gates", contents), ("playbooks", playbook_contents)):
        directory = os.path.join(project_dir, ".scargate", section)
        try:
            with os.scandir(directory) as entries:
                names = sorted(
                    (f.name for f in entries if f.name.lower().endswith((".json", ".yaml", ".yml")) and f.is_file()),
                    key=os.path.normcase if section == "gates" else None,
                )
        except FileNotFoundError:
            continue
        if names and section == "playbooks":
            digest.update(b"\x01playbooks\0")
        for name in names:
            with open(os.path.join(directory, name), "rb") as f:
                raw = f.read()
            found = True
            digest.update(name.encode("utf-8") + b"\0")
            digest.update(raw)
            digest.update(b"\0")
            if captured is not None:
                captured[name] = raw
    return digest.hexdigest()[:16] if found else ""


def canonicalize_client(client: str) -> str:
    c = (client or "").strip().lower()
    if c in ("agy", "antigravity"):
        return "antigravity"
    if c in ("dsh", "deepseek", "deepseek-harness", "deepseek_harness"):
        return "dsh"
    if c in ("cursor", "cursor-agent", "cursor_agent"):
        return "cursor"
    return c or "qoder"


def load_client_overrides(state_dir: str | None) -> dict:
    """Load optional validated `client_overrides.json` for schema drift resilience (0 arbitrary code)."""
    if not state_dir:
        return {}
    path = os.path.join(state_dir, "client_overrides.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8-sig") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _client_profile_for(client: str, overrides: dict | None) -> dict:
    if not isinstance(overrides, dict):
        return {}
    clients_map = overrides.get("clients")
    if not isinstance(clients_map, dict):
        return {}
    prof = clients_map.get(canonicalize_client(client))
    return prof if isinstance(prof, dict) else {}


BUILTIN_TOOL_NAMES = {
    "bash",
    "shell",
    "exec",
    "exec_command",
    "run_command",
    "powershell",
    "pwsh",
    "terminal",
    "writeshellstdin",
    "edit",
    "multiedit",
    "edit_file",
    "apply_patch",
    "replace_file_content",
    "multi_replace_file_content",
    "strreplace",
    "str_replace",
    "delete",
    "editnotebook",
    "write",
    "write_file",
    "write_to_file",
    "create_file",
    "read",
    "read_file",
    "read_image",
    "view_file",
    "grep",
    "glob",
    "searchworkspace",
    "grep_search",
    "find_by_name",
    "list_dir",
    "ls",
    "list",
    "js",
    "computer_use",
    "computeruse",
    "cua",
    "cua_run_code",
    "browser",
    "search",
}


def canonicalize_tool(raw_tool: str, args_text: str = "", tool_aliases: dict | None = None) -> str:
    t = str(raw_tool or "").strip()
    low = t.lower()
    if low in ("bash", "shell", "exec", "exec_command", "run_command", "powershell", "pwsh", "terminal", "writeshellstdin"):
        if low == "exec":
            if any(k in args_text for k in ("cua.listWindows", "cua.getApp", "sky.launch", "pressKey(")):
                return "cua"
            if "tools.apply_patch" in args_text or "*** Begin Patch" in args_text:
                return "edit"
        return "shell"
    if low in (
        "edit",
        "multiedit",
        "edit_file",
        "apply_patch",
        "replace_file_content",
        "multi_replace_file_content",
        "strreplace",
        "str_replace",
        "delete",
        "editnotebook",
    ):
        return "edit"
    if low in ("write", "write_file", "write_to_file", "create_file"):
        return "write"
    if low in ("read", "read_file", "read_image", "view_file"):
        return "read"
    if low in ("grep", "glob", "searchworkspace", "grep_search", "find_by_name", "list_dir", "ls", "list"):
        return "search"
    if low in ("js", "computer_use", "computeruse", "cua", "cua_run_code"):
        if "createBrowserTab" in args_text or ".goto(" in args_text or ".playwright." in args_text:
            if not any(k in args_text for k in ("listWindows", "getApp", "pressKey")):
                return "browser"
        if any(k in args_text for k in ("cua.", "sky.", "listWindows", "getApp", "pressKey")) or low in ("computer_use", "computeruse", "cua", "cua_run_code"):
            return "cua"
        return "js"
    # P0-5 security: check built-in tools FIRST; `tool_aliases` can only map unknown/new tool names!
    if isinstance(tool_aliases, dict):
        for k, v in tool_aliases.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip().lower() == low:
                return v.strip().lower()
    return low or "unknown"


class _QuotedOperator(str):
    """Keep literal '>' arguments distinct from redirects until targets have been extracted."""


def _scan_shell(cmd: str) -> tuple[list[list[str]], list[str], bool]:
    """Tokenize the supported shell subset before removing quotes and escape information."""
    if len(cmd) > MAX_SHELL_LEN:
        return [], [], False
    segments, operators, tokens, buf = [], [], [], []
    quote = ""
    started = False
    i = 0
    while i < len(cmd):
        ch = cmd[i]
        nxt = cmd[i + 1:i + 2]
        i += 1
        if quote:
            if ch == quote:
                quote = ""
            elif ch == "\\" and quote == '"' and nxt in ('"', "\\"):
                buf.append(nxt)
                i += 1
            else:
                buf.append(ch)
            continue
        if ch in ("'", '"'):
            quote = ch
            started = True
            continue
        if ch == "\\" and nxt and nxt in " \t|&;>'\"":
            buf.append(nxt)
            i += 1
            started = True
            continue
        if ch == "&" and nxt == ">" and not started:
            ch = ">"
            i += 1
            nxt = cmd[i:i + 1]
        if not ch.isspace() and ch not in ">|&;":
            buf.append(ch)
            started = True
            continue
        if started:
            word = "".join(buf)
            if ch != ">" or word not in ("1", "2"):
                tokens.append(_QuotedOperator(word) if word in (">", ">>") else word)
            buf = []
            started = False
        if ch == ">":
            if nxt == "&" and cmd[i + 1:i + 2].isdigit():
                i += 2
            else:
                tokens.append(">>" if nxt == ">" else ">")
                i += int(nxt == ">")
        elif ch in "|&;\n":
            if ch == "&" and not tokens and nxt.isspace():
                continue  # PowerShell call operator
            op = ";" if ch == "\n" else ch
            if ch in "|&" and nxt == ch:
                op += ch
                i += 1
            if tokens:
                segments.append(tokens)
                operators.append(op)
                tokens = []
    if quote:
        return [], [], False
    if started:
        word = "".join(buf)
        tokens.append(_QuotedOperator(word) if word in (">", ">>") else word)
    if tokens:
        segments.append(tokens)
    return segments, operators[:max(0, len(segments) - 1)], True


def _prog_name(token: str) -> str:
    base = token.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base


def _strip_env_prefix(tokens: list[str]) -> list[str]:
    i = 0
    if tokens and _prog_name(tokens[0]) == "env":
        i = 1
    while i < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[i]):
        i += 1
    return tokens[i:] if i < len(tokens) else tokens


def _is_wrapper_flag(kind: str, tok: str) -> bool:
    low = tok.lower()
    if kind == "posix_c":
        return bool(POSIX_C_FLAG_RE.match(low))
    if kind == "cmd_c":
        return low in ("/c", "/k")
    if kind == "ps_c":
        return low in ("-command", "-c")
    return False


def _parse_shell(cmd: str, depth: int = 0) -> tuple[list[list[str]], list[str], bool]:
    if not isinstance(cmd, str) or not cmd.strip():
        return [], [], True
    segments, operators, ok = _scan_shell(cmd.strip())
    if not ok:
        return [], [], False
    result, links = [], []
    for pos, segment in enumerate(segments):
        tokens = _strip_env_prefix(segment)
        if pos:
            links.append(operators[pos - 1])
        wrapper = SHELL_WRAPPERS.get(_prog_name(tokens[0])) if not depth else None
        if wrapper:
            for idx, tok in enumerate(tokens[1:-1], start=1):
                if _is_wrapper_flag(wrapper, tok):
                    inner, connections, ok = _parse_shell(" ".join(tokens[idx + 1:]), depth=1)
                    if not ok or not inner:
                        return [], [], False
                    result.extend(inner)
                    links.extend(connections)
                    break
            else:
                result.append(tokens)
        else:
            result.append(tokens)
    return result, links, True


def parse_shell_command(cmd: str) -> tuple[list[list[str]], bool]:
    segments, _, ok = _parse_shell(cmd)
    return segments, ok


def _clean_write_target(tok: str) -> str:
    t = tok.strip().strip("\"'")
    if not t or t.startswith("&") or t.startswith("-"):
        return ""
    norm = normalize_path(t)
    if norm.lower() in IGNORED_REDIRECT_TARGETS:
        return ""
    return norm


def extract_shell_write_targets(segments: list[list[str]]) -> list[str]:
    """Deterministically extract obvious file write targets from parsed shell segments.

    Covers common accidental bypasses: `>`/`>>`/`1>`/`1>>`, `tee`, `sed -i`, `cp`/`mv` dest,
    and PowerShell `Set-Content`/`Add-Content`/`Out-File`. Intentionally stops short of
    interpreting arbitrary inline code (`python -c`) — prevents recurring habits, not adversaries.
    """
    targets: list[str] = []
    seen: set[str] = set()

    def _add(raw_tok: str) -> None:
        cleaned = _clean_write_target(raw_tok)
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            targets.append(cleaned)

    ps_value_flags = {"-encoding", "-width", "-value", "-inputobject", "-delimiter", "-stream", "-filter", "-include", "-exclude"}

    for seg in segments:
        if not seg:
            continue
        # P0-4 & P1: Strip redirection operators AND their targets first into `clean_seg`
        # so `cp a secret.py > /dev/null 2>&1` keeps `secret.py` as the cp destination!
        clean_seg: list[str] = []
        i = 0
        while i < len(seg):
            tok = seg[i]
            if tok in (">", ">>") and not isinstance(tok, _QuotedOperator):
                if i + 1 < len(seg):
                    _add(seg[i + 1])
                i += 2
                continue
            clean_seg.append(tok)
            i += 1

        if not clean_seg:
            continue

        # Strip optional `sudo` prefix (and simple flags like `sudo -u root`)
        if _prog_name(clean_seg[0]) == "sudo" and len(clean_seg) >= 2:
            idx_s = 1
            while idx_s < len(clean_seg) and clean_seg[idx_s].startswith("-"):
                idx_s += 2 if clean_seg[idx_s] in ("-u", "-g") else 1
            clean_seg = clean_seg[idx_s:]
            if not clean_seg:
                continue

        prog = _prog_name(clean_seg[0])
        args = clean_seg[1:]

        # 2. `tee [-a] file...`
        if prog == "tee":
            for a in args:
                if not a.startswith("-"):
                    _add(a)
        # 3. `sed -i` / `--in-place` / `--in-place=.bak` (supports multiple file targets)
        elif prog == "sed" and any(a == "-i" or a.startswith("-i") or a == "--in-place" or a.startswith("--in-place=") for a in args):
            has_e = any(a in ("-e", "-f") or a.startswith("--expression") or a.startswith("--file") for a in args)
            pos: list[str] = []
            j = 0
            while j < len(args):
                a = args[j]
                if a in ("-e", "-f"):
                    j += 2
                    continue
                if a.startswith("-"):
                    j += 1
                    continue
                pos.append(a)
                j += 1
            file_args = pos if has_e else pos[1:]
            for fa in file_args:
                _add(fa)
        # 4. `cp`/`mv` destination (redirects already stripped!)
        elif prog in ("cp", "mv", "copy", "move"):
            pos = [a for a in args if not a.startswith("-")]
            if len(pos) >= 2:
                _add(pos[-1])
        # 5. PowerShell `Set-Content` / `Add-Content` / `Out-File` (drop `sc` which collides with Windows sc.exe!)
        elif prog in ("set-content", "add-content", "out-file", "ac"):
            found_flag = False
            j = 0
            while j < len(args):
                low_a = args[j].lower()
                if low_a in ("-path", "-literalpath", "-filepath") and j + 1 < len(args):
                    _add(args[j + 1])
                    found_flag = True
                    j += 2
                    continue
                j += 1
            if not found_flag:
                j = 0
                while j < len(args):
                    low_a = args[j].lower()
                    if low_a in ps_value_flags:
                        j += 2
                        continue
                    if args[j].startswith("-"):
                        j += 1
                        continue
                    _add(args[j])
                    break

    return targets


def _unwrap_agy_scalar(val: object) -> object:
    """AGY transcript.jsonl double-JSON-encodes string args (e.g. '\"foo.py\"'); live hooks send plain strings."""
    if isinstance(val, str) and len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        try:
            decoded = json.loads(val)
            if isinstance(decoded, str):
                return decoded
        except Exception:
            return val[1:-1]
    return val


def normalize_agy_tool(raw_name: str, raw_args: object) -> tuple[str, dict]:
    """Shared AGY tool normalizer used by BOTH live hooks and offline `importers/antigravity.py`."""
    name = str(raw_name or "").strip()
    if isinstance(raw_args, dict):
        args: dict = {str(k): _unwrap_agy_scalar(v) for k, v in raw_args.items()}
    elif isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            args = {str(k): _unwrap_agy_scalar(v) for k, v in parsed.items()} if isinstance(parsed, dict) else {"raw": raw_args}
        except Exception:
            args = {"raw": raw_args}
    else:
        args = {}
    return name, args


def _walk_specs(gate: dict) -> list[dict]:
    cond = gate.get("condition") or {}
    specs: list[dict] = []
    for key in ("match", "trigger", "since_event", "require_event", "arm_event", "release_event", "count_event", "reset_event"):
        sp = cond.get(key)
        if isinstance(sp, dict):
            specs.append(sp)
    resolved_by = gate.get("resolved_by")
    if isinstance(resolved_by, dict):
        specs.append(resolved_by)
    return specs


def check_gate_client_compatibility(gate: dict, client: str) -> tuple[bool, list[str]]:
    """Determine honestly whether `gate` is supported on `client` given explicit `CLIENT_CAPABILITIES`."""
    c = canonicalize_client(client)
    caps = CLIENT_CAPABILITIES.get(c)
    if caps is None:
        return False, [f"unknown client '{c}' not in CLIENT_CAPABILITIES"]

    reasons: list[str] = []
    req_events = set(gate.get("requires_events") or [])
    for ev in sorted(req_events):
        if ev == "user_prompt_submit" and ("user_prompt_submit" in caps or "pre_invocation" in caps):
            continue
        if ev == "post_tool_failure" and ("post_tool_failure" in caps or ("post_tool" in caps and "error_text" in caps)):
            continue
        if ev not in caps:
            reasons.append(f"missing event capability '{ev}'")

    cond = gate.get("condition") or {}
    trig = cond.get("match") if cond.get("type") == "match" else cond.get("trigger")
    trig_kind = (trig or {}).get("kind", "pre_tool")
    trig_kinds = {trig_kind} if isinstance(trig_kind, str) and trig_kind else set(trig_kind or ["pre_tool"])

    if gate.get("action") == "hint":
        if "stop" in trig_kinds:
            reasons.append("action 'hint' has no delivery path on stop events")
        elif not trig_kinds.issubset({"user_msg"}):
            if "pre_inline_hint" not in caps and "post_inline_hint" not in caps:
                reasons.append(f"tool-level hint unsupported on '{c}' (no pre_inline_hint; only session user_msg hints supported)")

    for sp in _walk_specs(gate):
        has_text = bool(sp.get("text_regex") or sp.get("not_text_regex"))
        if not has_text:
            continue
        sp_kind = sp.get("kind")
        sp_kinds = (
            {sp_kind}
            if isinstance(sp_kind, str) and sp_kind
            else (set(sp_kind) if isinstance(sp_kind, list) else set())
        )
        source = str(sp.get("source") or "output").lower()
        if "post_tool" in sp_kinds or (not sp_kinds and sp.get("tool")):
            if source == "error":
                if "error_text" not in caps:
                    reasons.append(f"missing 'error_text' capability on '{c}'")
            else:
                if "post_output_text" not in caps:
                    reasons.append(
                        f"spec uses text_regex/not_text_regex on post_tool output, but '{c}' omits stdout (no post_output_text)"
                    )

    return (len(reasons) == 0), reasons


def normalized_tool_use_id(event: dict) -> str:
    """Pair phases while preserving nested call suffixes such as call:2."""
    raw = str(event.get("tool_use_id") or "")
    prefix, sep, rest = raw.partition(":")
    return rest if sep and prefix in ("pre", "post", "fail") else raw


def command_signature(event: dict) -> str:
    """Stable short signature for `same_signature` count gates (e.g. `shell:pytest`, `shell:git:push`)."""
    tool = event.get("tool", "unknown")
    segs = event.get("command_segments") or []
    if tool == "shell" and segs and segs[0]:
        head = _prog_name(segs[0][0])
        sub = ""
        if len(segs[0]) > 1 and re.match(r"^[a-z][a-z0-9_-]{1,20}$", segs[0][1].lower()):
            sub = segs[0][1].lower()
        return f"shell:{head}" + (f":{sub}" if sub else "")
    path = event.get("path", "")
    if path:
        return f"{tool}:{normalize_path(path).rsplit('/', 1)[-1]}"
    return tool


def extract_exit_code(text: str) -> int | None:
    if not text:
        return None
    matches = list(EXIT_CODE_RE.finditer(text))
    if matches:
        try:
            return int(matches[-1].group(1))
        except ValueError:
            return None
    return None


DSH_TRAILING_BG_RE = re.compile(
    r"(?:^|\n)(?:started background job\s+\S+|\[still running after \d+ms; moved to background job [^\]]+\])\s*$",
    re.IGNORECASE,
)
DSH_TRAILING_FAIL_RE = re.compile(
    r"(?:^|\n)\[(?:timed out after \d+ms|killed by signal:[^\]]+|stopped:[^\]]+|sandbox denied[^\]]*)\]\s*$",
    re.IGNORECASE,
)
DSH_TRAILING_EXIT_RE = re.compile(r"(?:^|\n)\[exit code:\s*(-?\d+)\]\s*$", re.IGNORECASE)


CURSOR_JSON_OUTPUT_KEYS = frozenset(
    {"exitCode", "exit_code", "shell_id", "pid", "output", "stdout", "stderr", "is_error", "error", "timed_out", "timedOut", "interrupted"}
)


def _normalize_cursor_tool_output(raw: object) -> object:
    """Unpack Cursor's JSON-stringified `tool_output` (e.g. Shell `createSuccessOutput` & background handles)."""
    obj = raw
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, dict) and (set(parsed.keys()) & CURSOR_JSON_OUTPUT_KEYS):
                    obj = parsed
            except json.JSONDecodeError:
                pass
    if isinstance(obj, dict):
        has_exit = any(type(obj.get(k)) is int for k in ("exitCode", "exit_code"))
        has_bg_handle = ("shell_id" in obj or "pid" in obj) and not has_exit and not obj.get("is_error")
        if has_bg_handle:
            out = dict(obj)
            out["value_kind"] = "background"
            return out
    return obj


def classify_tool_result(response: object, *, is_error: bool = False, agy: bool = False, dsh: bool = False) -> dict:
    """Normalize structured exits and textual fallbacks identically for live and imported results."""
    code = None
    stderr = ""
    incomplete = False
    forced_fail = False
    available = response is not None
    if isinstance(response, dict):
        for key in ("exitCode", "exit_code"):
            if type(response.get(key)) is int:
                code = response[key]
                break
        if response.get("value_kind") in ("background", "promoted"):
            incomplete = True
        if (
            response.get("timed_out")
            or response.get("timedOut")
            or response.get("signal")
            or response.get("stopped")
            or response.get("sandbox_denied")
        ):
            forced_fail = True
        available = any(response.get(k) is not None for k in ("stdout", "stderr", "output"))
        stdout = str(response.get("stdout") or response.get("output") or "")
        stderr = str(response.get("stderr") or response.get("error") or "")
        text = (stdout + "\n" + stderr).strip()
        if response.get("interrupted"):
            is_error, stderr = True, "interrupted"
        is_error = is_error or bool(response.get("is_error"))
    elif isinstance(response, str):
        text = response
    else:
        text = "" if response is None else json.dumps(response, ensure_ascii=False)

    if dsh and not incomplete and DSH_TRAILING_BG_RE.search(text):
        incomplete = True
    if incomplete:
        return {
            "outcome": "incomplete",
            "exit_code": None,
            "error_text": "",
            "text": "" if agy else text,
            "output_text_available": available and not agy,
        }

    if dsh and not forced_fail and DSH_TRAILING_FAIL_RE.search(text):
        forced_fail = True

    if code is None:
        if dsh:
            m_tail = DSH_TRAILING_EXIT_RE.search(text)
            if m_tail:
                try:
                    code = int(m_tail.group(1))
                except ValueError:
                    code = None
        else:
            code = extract_exit_code(text)
    if code is None:
        low = text.lower()
        failed = forced_fail or any(m in low for m in ERR_MARKERS) or bool(CODEX_TEXT_FAIL_RE.search(text))
        if agy and any(m in low[:240] for m in ("error:", "traceback", "failed to ", "exception")):
            failed = True
        if response is not None or is_error or forced_fail:
            code = int(is_error or failed)
    outcome = "fail" if (is_error or forced_fail or code) else ("unknown" if code is None else "ok")
    return {
        "outcome": outcome,
        "exit_code": code if not (forced_fail and code == 0) else 1,
        "error_text": (stderr or text) if outcome == "fail" else "",
        "text": "" if agy else text,
        "output_text_available": available and not agy,
    }


def make_event(
    *,
    session_id: str,
    client: str,
    kind: str,
    raw_tool: str = "",
    tool_input: object = None,
    text: str = "",
    outcome: str = "unknown",
    exit_code: int | None = None,
    error_text: str = "",
    cwd: str = "",
    timestamp: str = "",
    event_id: str = "",
    tool_use_id: str = "",
    output_text_available: bool = True,
    history_index: int | None = None,
    overrides: dict | None = None,
) -> dict:
    """Build the single canonical Event dictionary used across hooks, importers, and backtest."""
    prof = _client_profile_for(client, overrides)
    cmd_keys = DEFAULT_COMMAND_KEYS + tuple(prof.get("command_keys") or ())
    path_keys = DEFAULT_PATH_KEYS + tuple(prof.get("path_keys") or ())
    tool_aliases = prof.get("tool_aliases") if isinstance(prof.get("tool_aliases"), dict) else None

    if isinstance(tool_input, dict):
        args_text = json.dumps(tool_input, ensure_ascii=False)[:MAX_ARGS_TEXT]
        command = ""
        for ck in cmd_keys:
            if tool_input.get(ck):
                command = str(tool_input[ck])
                break
        path = ""
        for pk in path_keys:
            if tool_input.get(pk):
                path = str(tool_input[pk])
                break
    elif isinstance(tool_input, str):
        args_text = tool_input[:MAX_ARGS_TEXT]
        command = tool_input if raw_tool.lower() in ("bash", "shell", "exec", "exec_command", "run_command", "apply_patch") else ""
        path = ""
    else:
        args_text = ""
        command = ""
        path = ""

    tool = canonicalize_tool(raw_tool, args_text, tool_aliases=tool_aliases) if raw_tool else ""
    connectors = []
    if tool == "shell" and command:
        segments, connectors, parse_ok = _parse_shell(command)
        write_targets = extract_shell_write_targets(segments) if parse_ok else []
    elif tool == "edit" and (
        raw_tool.lower() == "apply_patch"
        or (
            not path
            and (
                "*** Begin Patch" in command
                or "*** Begin Patch" in args_text
                or (isinstance(tool_input, dict) and isinstance(tool_input.get("input"), str) and "*** Begin Patch" in tool_input["input"])
                or (isinstance(tool_input, str) and "*** Begin Patch" in tool_input)
            )
        )
    ):
        segments = []
        if "*** Begin Patch" in command:
            patch_src = command
        elif isinstance(tool_input, dict) and isinstance(tool_input.get("input"), str) and "*** Begin Patch" in tool_input["input"]:
            patch_src = tool_input["input"]
        elif isinstance(tool_input, str) and "*** Begin Patch" in tool_input:
            patch_src = tool_input
        else:
            patch_src = args_text
        write_targets, parse_ok = parse_apply_patch_paths(patch_src)
        if not path and write_targets:
            path = write_targets[0]
    else:
        segments, parse_ok = [], True
        write_targets = []

    if exit_code is None and error_text and tool == "shell":
        exit_code = extract_exit_code(error_text)
    if outcome == "unknown" and exit_code is not None:
        outcome = "ok" if exit_code == 0 else "fail"

    ts = timestamp if history_index is not None else timestamp or time.strftime("%Y-%m-%dT%H:%M:%S")
    norm_p = normalize_path(path)
    fingerprint = ""
    if tool_use_id:
        full_input = json.dumps([client, cwd, raw_tool, tool_input], sort_keys=True, separators=(",", ":"))
        fingerprint = hashlib.sha256(full_input.encode()).hexdigest()
    if event_id:
        eid = event_id
    else:
        nonce = history_index if history_index is not None else time.time_ns()
        identity = [client, session_id, ts, kind, tool_use_id, nonce]
        eid = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:20]

    return {
        "event_id": eid,
        "tool_use_id": tool_use_id,
        "input_fingerprint": fingerprint,
        "session_id": session_id or "default",
        "client": canonicalize_client(client),
        "timestamp": ts,
        "kind": kind,
        "tool": tool,
        "raw_tool": raw_tool,
        "command": command[:MAX_ARGS_TEXT],
        "command_segments": segments,
        "command_connectors": connectors,
        "write_targets": write_targets,
        "parse_ok": parse_ok,
        "path": norm_p,
        "args_text": args_text,
        "text": text[:MAX_ARGS_TEXT],
        "output_text_available": bool(output_text_available),
        "outcome": outcome,
        "exit_code": exit_code,
        "error_text": error_text[:MAX_ERROR_TEXT],
        "cwd": cwd,
    }


def detect_payload_drift(client: str, phase: str, payload: dict, event: dict) -> dict | None:
    """Detect unrecognized client payload shapes for `drift.jsonl` (only key names/types, never secrets)."""
    ev_kind = str(event.get("kind") or "")
    if ev_kind not in ("pre_tool", "post_tool"):
        return None
    tool = str(event.get("tool") or "")
    raw_tool = str(event.get("raw_tool") or "")[:64]
    tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else None
    args = tc.get("args") if tc is not None else payload.get("tool_input")
    arg_keys = sorted(str(k)[:48] for k in args.keys())[:20] if isinstance(args, dict) else []

    drift_reason = ""
    if not raw_tool:
        drift_reason = "missing_tool_name"
    elif tool == "shell" and not event.get("command") and arg_keys:
        drift_reason = "shell_missing_command_key"
    elif tool in ("edit", "write", "read") and not event.get("path") and arg_keys:
        drift_reason = "file_tool_missing_path_key"
    elif tool == raw_tool.lower() and tool not in ("shell", "edit", "write", "read", "search", "browser", "cua", "js") and arg_keys:
        if any(any(w in k.lower() for w in ("cmd", "command", "path", "file")) for k in arg_keys):
            drift_reason = "unmapped_tool_with_known_arg_shape"

    if not drift_reason:
        return None
    sig = f"{canonicalize_client(client)}|{phase}|{drift_reason}|{raw_tool}|{','.join(arg_keys[:12])}"
    return {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "signature": sig,
        "client": canonicalize_client(client),
        "phase": str(phase)[:40],
        "reason": drift_reason,
        "raw_tool": raw_tool,
        "top_keys": sorted(str(k)[:48] for k in payload.keys())[:20],
        "arg_keys": arg_keys,
    }


def normalize_hook_payload(client: str, phase: str, payload: dict, *, overrides: dict | None = None) -> dict:
    """Normalize live Qoder / Claude Code / Antigravity / Codex hook stdin payload into canonical Event."""
    c = canonicalize_client(client)
    if c == "antigravity":
        event_name = str(payload.get("hookEventName") or phase or "").strip()
        session_id = str(payload.get("conversationId") or payload.get("session_id") or "default")
        cwd = str(payload.get("cwd") or "")
        if not cwd and isinstance(payload.get("workspacePaths"), list) and payload["workspacePaths"]:
            cwd = str(payload["workspacePaths"][0])
        tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        raw_tool, tool_args = normalize_agy_tool(str(tc.get("name") or ""), tc.get("args"))
        tuid = str(tc.get("id") or "")
        low_ev = event_name.lower()

        if low_ev == "pretooluse":
            return make_event(
                session_id=session_id,
                client="antigravity",
                kind="pre_tool",
                raw_tool=raw_tool,
                tool_input=tool_args,
                outcome="unknown",
                cwd=cwd,
                tool_use_id=f"pre:{tuid}" if tuid else "",
                overrides=overrides,
            )
        if low_ev == "posttooluse":
            err = str(payload.get("error") or "")
            return make_event(
                session_id=session_id,
                client="antigravity",
                kind="post_tool",
                raw_tool=raw_tool,
                tool_input=tool_args,
                **classify_tool_result(err, is_error=bool(err), agy=True),
                cwd=cwd,
                tool_use_id=f"post:{tuid}" if tuid else "",
                overrides=overrides,
            )
        if low_ev == "preinvocation":
            prompt_text = str(payload.get("lastUserInput") or "")
            return make_event(
                session_id=session_id,
                client="antigravity",
                kind="user_msg",
                text=prompt_text,
                outcome="ok",
                cwd=cwd,
                overrides=overrides,
            )
        if low_ev == "stop":
            err = str(payload.get("error") or "")
            return make_event(
                session_id=session_id,
                client="antigravity",
                kind="stop",
                text=str(payload.get("terminationReason") or ""),
                outcome="fail" if err else "ok",
                error_text=err,
                cwd=cwd,
                overrides=overrides,
            )
        return make_event(session_id=session_id, client="antigravity", kind=low_ev or "unknown", cwd=cwd, overrides=overrides)

    if c == "cursor":
        event_name = str(payload.get("hook_event_name") or phase or "").strip()
        session_id = str(payload.get("conversation_id") or payload.get("session_id") or "default")
        cwd = str(payload.get("cwd") or "")
        if not cwd and isinstance(payload.get("workspace_roots"), list) and payload["workspace_roots"]:
            cwd = str(payload["workspace_roots"][0])
        raw_tool = str(payload.get("tool_name") or "")
        tool_input = payload.get("tool_input")
        tuid = str(payload.get("tool_use_id") or "")
        low_ev = event_name.lower()

        if low_ev == "pretooluse":
            return make_event(
                session_id=session_id,
                client="cursor",
                kind="pre_tool",
                raw_tool=raw_tool,
                tool_input=tool_input,
                outcome="unknown",
                cwd=cwd,
                tool_use_id=f"pre:{tuid}" if tuid else "",
                overrides=overrides,
            )
        if low_ev == "posttooluse":
            raw_resp = payload.get("tool_output") if "tool_output" in payload else payload.get("tool_response")
            resp = _normalize_cursor_tool_output(raw_resp)
            return make_event(
                session_id=session_id,
                client="cursor",
                kind="post_tool",
                raw_tool=raw_tool,
                tool_input=tool_input,
                **classify_tool_result(resp),
                cwd=cwd,
                tool_use_id=f"post:{tuid}" if tuid else "",
                overrides=overrides,
            )
        if low_ev == "posttoolusefailure":
            err_msg = str(payload.get("error_message") or payload.get("error") or payload.get("failure_type") or "tool failure")
            if payload.get("is_interrupt") and "interrupt" not in err_msg.lower():
                err_msg = f"interrupted: {err_msg}"
            ec = extract_exit_code(err_msg)
            return make_event(
                session_id=session_id,
                client="cursor",
                kind="post_tool",
                raw_tool=raw_tool,
                tool_input=tool_input,
                text=err_msg,
                outcome="fail",
                exit_code=ec if ec is not None else 1,
                error_text=err_msg,
                cwd=cwd,
                tool_use_id=f"fail:{tuid}" if tuid else "",
                overrides=overrides,
            )
        if low_ev in ("beforesubmitprompt", "userpromptsubmit"):
            prompt_text = str(payload.get("prompt") or payload.get("user_prompt") or "")
            return make_event(
                session_id=session_id,
                client="cursor",
                kind="user_msg",
                text=prompt_text,
                outcome="ok",
                cwd=cwd,
                overrides=overrides,
            )
        if low_ev == "stop":
            status = str(payload.get("status") or "completed").strip().lower()
            is_ok = status in ("completed", "success", "ok", "")
            return make_event(
                session_id=session_id,
                client="cursor",
                kind="stop",
                text=status,
                outcome="ok" if is_ok else "fail",
                cwd=cwd,
                overrides=overrides,
            )
        return make_event(session_id=session_id, client="cursor", kind=low_ev or "unknown", cwd=cwd, overrides=overrides)

    event_name = str(payload.get("hook_event_name") or phase or "").strip()
    session_id = str(payload.get("session_id") or payload.get("thread_id") or "default")
    cwd = str(payload.get("cwd") or "")
    raw_tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input")
    tuid = str(payload.get("tool_use_id") or "")

    low_ev = event_name.lower()
    if low_ev == "pretooluse":
        ev = make_event(
            session_id=session_id,
            client=c,
            kind="pre_tool",
            raw_tool=raw_tool,
            tool_input=tool_input,
            outcome="unknown",
            cwd=cwd,
            tool_use_id=f"pre:{tuid}" if tuid else "",
            overrides=overrides,
        )
        if payload.get("is_nested"):
            ev["is_nested"] = True
        return ev
    if low_ev == "posttooluse":
        tresp = payload.get("tool_response")
        ev = make_event(
            session_id=session_id,
            client=c,
            kind="post_tool",
            raw_tool=raw_tool,
            tool_input=tool_input,
            **classify_tool_result(tresp, dsh=(c == "dsh")),
            cwd=cwd,
            tool_use_id=f"post:{tuid}" if tuid else "",
            overrides=overrides,
        )
        if payload.get("is_nested"):
            ev["is_nested"] = True
        if isinstance(tresp, dict) and tresp.get("approval_decision") == "approved":
            ev["approval_decision"] = "approved"
        return ev
    if low_ev == "posttoolusefailure":
        err = str(payload.get("error") or payload.get("tool_response") or "tool failure")
        ec = extract_exit_code(err)
        return make_event(
            session_id=session_id,
            client=c,
            kind="post_tool",
            raw_tool=raw_tool,
            tool_input=tool_input,
            text=err,
            outcome="fail",
            exit_code=ec if ec is not None else 1,
            error_text=err,
            cwd=cwd,
            tool_use_id=f"fail:{tuid}" if tuid else "",
            overrides=overrides,
        )
    if low_ev == "userpromptsubmit":
        prompt_text = str(payload.get("prompt") or payload.get("user_prompt") or payload.get("message") or "")
        return make_event(
            session_id=session_id,
            client=c,
            kind="user_msg",
            text=prompt_text,
            outcome="ok",
            cwd=cwd,
            overrides=overrides,
        )
    if low_ev == "stop":
        msg = str(payload.get("last_assistant_message") or "")
        return make_event(
            session_id=session_id,
            client=c,
            kind="stop",
            text=msg,
            outcome="ok",
            cwd=cwd,
            overrides=overrides,
        )
    return make_event(session_id=session_id, client=c, kind=low_ev or "unknown", cwd=cwd, overrides=overrides)


def _safe_regex_search(pattern: str, text: str) -> bool:
    if not pattern or len(pattern) > MAX_REGEX_LEN or not text:
        return False
    try:
        return bool(re.search(pattern, text, re.IGNORECASE))
    except re.error:
        return False


def _match_path_globs(candidate_paths: list[str], path_globs: list[str], excluded: list[str]) -> bool:
    import fnmatch

    for raw_p in candidate_paths:
        p = normalize_path(raw_p)
        if not p:
            continue
        low_p = p.lower()
        base = low_p.rsplit("/", 1)[-1]
        # A single tool invocation can modify both an excluded file and a protected one.
        if any(fnmatch.fnmatch(low_p, g.lower()) or fnmatch.fnmatch(base, g.lower()) for g in excluded):
            continue
        if not path_globs or any(fnmatch.fnmatch(low_p, g.lower()) or fnmatch.fnmatch(base, g.lower()) for g in path_globs):
            return True
    return False


def matches_spec_tri(event: dict, spec: dict) -> str:
    """Tri-state deterministic event matcher: returns `matched`, `not_matched`, or `unknown`.

    Key invariants (Cantus review):
    - Missing post-tool stdout (`output_text_available=False`, e.g. AGY PostToolUse) returns `unknown`
      for `text_regex`/`not_text_regex` unless `source: "error"` is explicitly requested!
      Never lets `not_text_regex` vacuously succeed on missing stdout.
    - When `tool` targets `edit`/`write` with `path_globs` on `pre_tool`, also inspects deterministic
      `write_targets` extracted from shell commands (`>`, `>>`, `tee`, `sed -i`, `Set-Content`, etc.).
    """
    if not spec:
        return TRI_NOT_MATCHED

    kind = spec.get("kind")
    if kind:
        kinds = [kind] if isinstance(kind, str) else list(kind)
        if event.get("kind") not in kinds:
            return TRI_NOT_MATCHED

    path_globs = spec.get("path_globs") or []
    excluded_paths = spec.get("exclude_path_globs") or []
    excluded_command = spec.get("exclude_command_regex")
    include_shell_writes = bool(spec.get("include_shell_writes", True))
    ev_tool = event.get("tool", "")
    shell_write_fallback = False

    tool_spec = spec.get("tool")
    if tool_spec:
        tools = [tool_spec] if isinstance(tool_spec, str) else list(tool_spec)
        if ev_tool not in tools:
            if (
                include_shell_writes
                and path_globs
                and ev_tool == "shell"
                and (event.get("write_targets") or not event.get("parse_ok", True))
                and any(t in ("edit", "write") for t in tools)
            ):
                shell_write_fallback = True
            else:
                return TRI_NOT_MATCHED

    if not event.get("parse_ok", True) and (path_globs or excluded_paths or excluded_command or event.get("input_unknown")):
        # Never discard already-identified protected path evidence on edit/write tools when no exclusion could clear it.
        known_edit_paths = [p for p in ([event.get("path", "")] + list(event.get("write_targets") or [])) if p]
        if not (
            ev_tool in ("edit", "write")
            and path_globs
            and not excluded_paths
            and not excluded_command
            and not event.get("input_unknown")
            and known_edit_paths
            and _match_path_globs(known_edit_paths, path_globs, [])
        ):
            return TRI_UNKNOWN
    outcome_spec = spec.get("outcome")
    needs_shell = any(k in spec for k in ("program", "args_contains_all", "args_contains_any", "command_regex"))
    targets = event.get("write_targets") or []
    if needs_shell or (excluded_command and ev_tool == "shell"):
        if not event.get("parse_ok", True):
            return TRI_UNKNOWN
        segs: list[list[str]] = event.get("command_segments") or []
        if not segs:
            return TRI_UNKNOWN if excluded_command else TRI_NOT_MATCHED
        if excluded_command:
            remaining = [seg for seg in segs if not _safe_regex_search(excluded_command, " ".join(seg))]
            if not remaining:
                return TRI_NOT_MATCHED
            if targets and len(remaining) < len(segs) and (path_globs or excluded_paths):
                remaining_targets = extract_shell_write_targets(remaining)
                targets = [p for p in targets if p in remaining_targets]
            segs = remaining
        prog_spec = spec.get("program")
        progs = ({p.lower() for p in ([prog_spec] if isinstance(prog_spec, str) else prog_spec)} if prog_spec else None)
        req_all = [t.lower() for t in (spec.get("args_contains_all") or [])]
        req_any = [t.lower() for t in (spec.get("args_contains_any") or [])]
        cmd_re = spec.get("command_regex")

        seg_matched = False
        for seg in segs:
            if not seg:
                continue
            low_tokens = [tok.lower() for tok in seg]
            prog = _prog_name(seg[0])
            if progs is not None and prog not in progs:
                continue
            if req_all and not all(any(tok == r or tok.startswith(r + "=") or _prog_name(tok) == r for tok in low_tokens) for r in req_all):
                continue
            if req_any and not any(any(tok == r or tok.startswith(r + "=") or _prog_name(tok) == r for tok in low_tokens) for r in req_any):
                continue
            if cmd_re and not _safe_regex_search(cmd_re, " ".join(seg)):
                continue
            seg_matched = True
            break
        if not seg_matched:
            return TRI_NOT_MATCHED

    if path_globs or excluded_paths:
        candidates = [] if shell_write_fallback else [event.get("path", "")]
        if ev_tool in ("edit", "write") or (include_shell_writes and ev_tool == "shell"):
            candidates.extend(targets)
        if not any(candidates):
            if path_globs:
                return TRI_NOT_MATCHED
            if ev_tool in ("edit", "write", "read"):
                return TRI_UNKNOWN
        elif not _match_path_globs(candidates, path_globs, excluded_paths):
            return TRI_NOT_MATCHED

    args_re = spec.get("args_regex")
    if args_re and not _safe_regex_search(args_re, event.get("args_text", "")):
        return TRI_NOT_MATCHED

    if outcome_spec:
        outcomes = [outcome_spec] if isinstance(outcome_spec, str) else outcome_spec
        if event.get("outcome") not in outcomes:
            if event.get("kind") == "post_tool" and event.get("outcome") == "unknown":
                return TRI_UNKNOWN
            return TRI_NOT_MATCHED
        # Aggregate success only proves component success in a pure AND chain.
        if (
            needs_shell and event.get("kind") == "post_tool" and event.get("outcome") == "ok"
            and any(op != "&&" for op in event.get("command_connectors", []))
        ):
            return TRI_UNKNOWN

    text_re = spec.get("text_regex")
    not_text_re = spec.get("not_text_regex")
    if text_re or not_text_re:
        source = str(spec.get("source") or "output").lower()
        if source == "error":
            target_text = event.get("error_text", "")
        else:
            if not event.get("output_text_available", True):
                return TRI_UNKNOWN
            target_text = (event.get("text", "") + "\n" + event.get("error_text", "")).strip()
            if not_text_re and event.get("kind") == "post_tool" and not target_text:
                return TRI_UNKNOWN
        if text_re and not _safe_regex_search(text_re, target_text):
            return TRI_NOT_MATCHED
        if not_text_re and _safe_regex_search(not_text_re, target_text):
            return TRI_NOT_MATCHED

    return TRI_MATCHED


def matches_spec(event: dict, spec: dict) -> bool:
    """Boolean wrapper over `matches_spec_tri` (`unknown` is treated conservatively as False)."""
    return matches_spec_tri(event, spec) == TRI_MATCHED


def run_workspace_probe(probe: dict, cwd: str, session_start_epoch: float) -> tuple[bool, str]:
    """Built-in whitelist workspace end-state probe (zero arbitrary commands)."""
    if not probe or not cwd or not os.path.isdir(cwd):
        return False, ""

    forbidden_globs = probe.get("forbidden_path_globs") or []
    max_modified = probe.get("max_modified_files")
    required_files = probe.get("required_files") or []

    for rel in required_files:
        target = os.path.join(cwd, rel)
        if not os.path.exists(target):
            return True, f"Required deliverable file missing: {rel}"

    if forbidden_globs or isinstance(max_modified, int):
        modified: list[str] = []
        scanned = 0
        cutoff = session_start_epoch - 0.5
        for root, dirs, files in os.walk(cwd):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for fn in files:
                scanned += 1
                if scanned > MAX_WORKSPACE_SCAN_FILES:
                    break
                full = os.path.join(root, fn)
                try:
                    if os.path.getmtime(full) >= cutoff:
                        rel = normalize_path(os.path.relpath(full, cwd))
                        modified.append(rel)
                except OSError:
                    continue
            if scanned > MAX_WORKSPACE_SCAN_FILES:
                break

        if forbidden_globs:
            import fnmatch

            for rel in modified:
                for g in forbidden_globs:
                    if fnmatch.fnmatch(rel.lower(), g.lower()) or fnmatch.fnmatch(rel.rsplit("/", 1)[-1].lower(), g.lower()):
                        return True, f"Workspace probe detected modification to protected path: {rel}"

        if isinstance(max_modified, int) and len(modified) > max_modified:
            return True, f"Workspace probe detected {len(modified)} modified files (limit: {max_modified})"

    return False, ""


def _dir_has_marker(cwd: str, marker: str) -> bool:
    if "*" not in marker and "?" not in marker:
        return os.path.exists(os.path.join(cwd, marker))
    import fnmatch

    try:
        entries = os.listdir(cwd)
    except OSError:
        return False
    low_m = marker.lower()
    return any(fnmatch.fnmatch(name.lower(), low_m) for name in entries)


def check_applies_when_tri(applies_when: dict, event: dict, history: list[dict]) -> str:
    """Zero-LLM tri-state context applicability check (`matched`, `not_matched`, `unknown`).

    Online hooks treat `unknown` conservatively as non-applicable (0 FP); offline backtest counts
    `unknown` sessions separately instead of silently dragging down recall.
    """
    if not applies_when:
        return TRI_MATCHED

    cwd = event.get("cwd", "")
    cwd_norm = normalize_path(cwd)

    cwd_globs = applies_when.get("cwd_globs")
    excluded_cwds = applies_when.get("exclude_cwd_globs")
    if cwd_globs or excluded_cwds:
        import fnmatch

        if not cwd_norm:
            return TRI_UNKNOWN
        if excluded_cwds and any(fnmatch.fnmatch(cwd_norm.lower(), g.lower()) for g in excluded_cwds):
            return TRI_NOT_MATCHED
        if cwd_globs and not any(fnmatch.fnmatch(cwd_norm.lower(), g.lower()) for g in cwd_globs):
            return TRI_NOT_MATCHED

    wtypes = applies_when.get("workspace_types") or []
    explicit_markers_any = list(applies_when.get("workspace_markers_any") or [])
    markers_any = list(explicit_markers_any)
    for wt in wtypes:
        markers_any.extend(WORKSPACE_PRESETS.get(str(wt).lower(), ()))

    markers_none = applies_when.get("workspace_markers_none") or []

    if markers_any or markers_none:
        if cwd and os.path.isdir(cwd):
            if markers_none and any(_dir_has_marker(cwd, m) for m in markers_none):
                return TRI_NOT_MATCHED
            if markers_any and not any(_dir_has_marker(cwd, m) for m in markers_any):
                return TRI_NOT_MATCHED
        else:
            # Historical/deleted cwd: check conservative session-event hints before returning `unknown`
            blob = "\n".join(
                f"{e.get('path', '')} {e.get('command', '')} {e.get('text', '')[:120]}"
                for e in (history[-20:] + [event])
            )
            low_blob = blob.lower()
            matched_hint = False
            if wtypes and any(
                (rx := PRESET_HISTORY_HINTS.get(str(wt).lower())) is not None and bool(rx.search(blob))
                for wt in wtypes
            ):
                matched_hint = True
            if not matched_hint and explicit_markers_any:
                if any(("*" not in m and "?" not in m and m.lower() in low_blob) for m in explicit_markers_any):
                    matched_hint = True
            if not matched_hint:
                return TRI_UNKNOWN

    signals_any = applies_when.get("session_signals_any")
    if signals_any:
        window = history + [event]
        unknown = False
        for sig in signals_any:
            for candidate in window:
                state = matches_spec_tri(candidate, sig)
                if state == TRI_MATCHED:
                    return TRI_MATCHED
                if state == TRI_UNKNOWN:
                    unknown = True
        return TRI_UNKNOWN if unknown else TRI_NOT_MATCHED

    return TRI_MATCHED


def check_applies_when(applies_when: dict, event: dict, history: list[dict]) -> bool:
    """Boolean wrapper over `check_applies_when_tri` (`unknown` is conservatively False online)."""
    return check_applies_when_tri(applies_when, event, history) == TRI_MATCHED


def _own_block(event: dict, gate: dict, trigger: dict) -> bool:
    if event.get("outcome") != "blocked":
        return False
    if "winning_gate" in event or "decision" in event:
        return event.get("winning_gate") == gate.get("id")
    # Older single-rule replays only set the outcome, without a delivered decision.
    return matches_spec(event, trigger)


def _workspace_identity(cwd: str) -> tuple[str, bool]:
    """Return `(normalized_root, is_git_repo)` for accurate same-workspace sequence scoping."""
    raw = str(cwd or "").strip()
    if not raw:
        return "", False
    norm = normalize_path(raw)
    if norm == "/" or (len(norm) >= 2 and all(ch == "/" for ch in norm)):
        return "/", False
    norm = norm.rstrip("/")
    try:
        if os.path.isdir(raw):
            cur = os.path.normcase(os.path.abspath(raw))
            probe = cur
            for _ in range(12):
                if os.path.exists(os.path.join(probe, ".git")):
                    groot = normalize_path(probe).rstrip("/").lower() or "/"
                    return groot, True
                parent = os.path.dirname(probe)
                if parent == probe:
                    break
                probe = parent
            croot = normalize_path(cur).rstrip("/").lower() or "/"
            return croot, False
    except OSError:
        pass
    return norm.lower(), False


def _path_depth(norm_path: str) -> int:
    return len([p for p in norm_path.split("/") if p and not p.endswith(":")])


def _same_workspace_for_sequence(event: dict, history_event: dict) -> bool:
    ev_ws, ev_git = _workspace_identity(event.get("cwd", ""))
    h_ws, h_git = _workspace_identity(history_event.get("cwd", ""))
    if not ev_ws or not h_ws:
        return True
    if ev_ws == h_ws:
        return True
    # Two git repos with different roots (or one git repo and one outside) are strictly separate.
    if ev_git or h_git:
        return False
    # Non-git directories: allow parent/subdirectory relationship (depth >= 1 excludes only `/` or `C:/`),
    # while keeping sibling directories (e.g. C:/proj_a vs C:/proj_b) strictly isolated!
    if _path_depth(ev_ws) >= 1 and h_ws.startswith(ev_ws + "/"):
        return True
    if _path_depth(h_ws) >= 1 and ev_ws.startswith(h_ws + "/"):
        return True
    return False


def evaluate_gate_tri(
    gate: dict,
    event: dict,
    history: list[dict],
    *,
    session_start_epoch: float = 0.0,
    run_probe: bool = True,
) -> tuple[str, str]:
    """Tri-state evaluation of ONE compiled gate: returns `(matched|not_matched|unknown, detail)`."""
    applies_when = gate.get("applies_when")
    if applies_when:
        ctx_state = check_applies_when_tri(applies_when, event, history)
        if ctx_state != TRI_MATCHED:
            return ctx_state, ""

    cond = gate.get("condition") or {}
    ctype = cond.get("type", "match")

    if ctype == "match":
        spec = dict(cond.get("match") or {})
        spec.setdefault("kind", "pre_tool")
        m_state = matches_spec_tri(event, spec)
        if m_state != TRI_MATCHED:
            return m_state, ""
        probe = gate.get("workspace_probe")
        if probe:
            if not run_probe:
                return TRI_UNKNOWN, ""
            violated, probe_msg = run_workspace_probe(probe, event.get("cwd", ""), session_start_epoch)
            if not violated:
                return TRI_NOT_MATCHED, ""
            return TRI_MATCHED, probe_msg
        return TRI_MATCHED, gate.get("reason", f"Matched gate {gate.get('id', '')}")

    if ctype == "sequence":
        trigger = dict(cond.get("trigger") or {})
        trigger.setdefault("kind", "pre_tool")
        t_state = matches_spec_tri(event, trigger)
        if t_state != TRI_MATCHED:
            return t_state, ""

        mode = cond.get("mode", "require_prior")
        if mode in ("require_prior", "require_latest"):
            since_spec = cond.get("since_event")
            req_spec = cond.get("require_event") or {}
            always_require = bool(cond.get("always_require", not since_spec))

            since_idx = last_uncertain = -1
            if since_spec:
                for idx, h in enumerate(history):
                    if not _same_workspace_for_sequence(event, h):
                        continue
                    since = matches_spec_tri(h, since_spec)
                    if since == TRI_MATCHED:
                        since_idx = idx
                    elif since == TRI_UNKNOWN:
                        last_uncertain = idx
                if since_idx == -1 and not always_require:
                    return (TRI_UNKNOWN if last_uncertain >= 0 else TRI_NOT_MATCHED), ""

            # Identify the check before testing its result. A failed recheck supersedes an old success.
            latest = mode == "require_latest"
            selector = req_spec
            if latest:
                selector = {
                    key: value for key, value in req_spec.items()
                    if key not in ("outcome", "text_regex", "not_text_regex", "source")
                }
            saw_unknown = False
            for idx in range(len(history) - 1, since_idx, -1):
                candidate = history[idx]
                r_state = matches_spec_tri(candidate, selector)
                if r_state == TRI_NOT_MATCHED or not _same_workspace_for_sequence(event, candidate):
                    continue
                if latest and r_state == TRI_MATCHED:
                    r_state = matches_spec_tri(candidate, req_spec)
                if r_state == TRI_MATCHED:
                    if idx <= last_uncertain:
                        return TRI_UNKNOWN, ""
                    return TRI_NOT_MATCHED, ""
                if r_state == TRI_UNKNOWN:
                    saw_unknown = True
                if latest:
                    break
            if saw_unknown:
                # Cantus P0: if prior candidate event had unknown stdout (e.g. AGY), do NOT falsely deny!
                return TRI_UNKNOWN, ""
            return TRI_MATCHED, gate.get("reason", f"Sequence prerequisite unmet for gate {gate.get('id', '')}")

        if mode == "forbid_until":
            arm_spec = cond.get("arm_event") or {}
            rel_spec = cond.get("release_event") or {}
            if not rel_spec:
                return TRI_NOT_MATCHED, ""
            auto_release_on_followup = bool(cond.get("auto_release_on_followup", True))
            max_blocks_per_arm = int(cond.get("max_blocks_per_arm", 2))
            armed = TRI_NOT_MATCHED
            blocks_since_arm = 0
            for h in history:
                if armed != TRI_NOT_MATCHED:
                    release = matches_spec_tri(h, rel_spec)
                    if release == TRI_MATCHED:
                        armed = TRI_NOT_MATCHED
                        continue
                    if release == TRI_UNKNOWN:
                        armed = TRI_UNKNOWN
                        continue
                arm = matches_spec_tri(h, arm_spec)
                if arm == TRI_MATCHED:
                    armed = TRI_MATCHED
                    blocks_since_arm = 0
                elif arm == TRI_UNKNOWN:
                    armed = TRI_UNKNOWN
                elif auto_release_on_followup and h.get("kind") == "user_msg":
                    armed = TRI_NOT_MATCHED
                elif armed != TRI_NOT_MATCHED and _own_block(h, gate, trigger):
                    blocks_since_arm += 1
                    if max_blocks_per_arm > 0 and blocks_since_arm >= max_blocks_per_arm:
                        armed = TRI_NOT_MATCHED
            if armed == TRI_UNKNOWN:
                return TRI_UNKNOWN, ""
            if armed == TRI_MATCHED:
                return TRI_MATCHED, gate.get("reason", f"Action held by gate {gate.get('id', '')} until explicit release")
            return TRI_NOT_MATCHED, ""

    if ctype == "count":
        trigger = dict(cond.get("trigger") or {})
        trigger.setdefault("kind", "pre_tool")
        t_state = matches_spec_tri(event, trigger)
        if t_state != TRI_MATCHED:
            return t_state, ""
        count_spec = cond.get("count_event") or {}
        reset_spec = cond.get("reset_event")
        same_sig = bool(cond.get("same_signature", False))
        exact_cmd = bool(cond.get("exact_command", False))
        threshold = int(cond.get("threshold", 3))
        cur_sig = command_signature(event)
        cur_exact = (
            (event.get("command_segments") or [], event.get("command_connectors") or [])
            if event.get("tool") == "shell" and event.get("command_segments")
            else event.get("input_fingerprint", "")
        )

        # Track both extremes so a later known reset or enough definite hits resolve uncertainty.
        minimum = maximum = 0
        for h in history:
            if exact_cmd:
                h_exact = (
                    (h.get("command_segments") or [], h.get("command_connectors") or [])
                    if h.get("tool") == "shell" and h.get("command_segments")
                    else h.get("input_fingerprint", "")
                )
                if h_exact != cur_exact:
                    continue
            elif same_sig and command_signature(h) != cur_sig:
                continue
            if _own_block(h, gate, trigger):
                minimum = maximum = 0
                continue
            if h.get("outcome") == "blocked":
                continue
            reset = matches_spec_tri(h, reset_spec) if reset_spec else TRI_NOT_MATCHED
            if reset == TRI_MATCHED:
                minimum = maximum = 0
                continue
            counted = matches_spec_tri(h, count_spec)
            if counted == TRI_MATCHED:
                minimum += 1
            if counted != TRI_NOT_MATCHED:
                maximum += 1
            if reset == TRI_UNKNOWN:
                minimum = 0
        if minimum >= threshold:
            return TRI_MATCHED, gate.get("reason", f"Count threshold ({threshold}) reached for gate {gate.get('id', '')}")
        if maximum >= threshold:
            return TRI_UNKNOWN, ""
        return TRI_NOT_MATCHED, ""

    return TRI_NOT_MATCHED, ""


def evaluate_gate(
    gate: dict,
    event: dict,
    history: list[dict],
    *,
    session_start_epoch: float = 0.0,
    run_probe: bool = True,
) -> tuple[bool, str]:
    """Boolean wrapper over `evaluate_gate_tri` (`unknown` never triggers online actions)."""
    state, detail = evaluate_gate_tri(
        gate,
        event,
        history,
        session_start_epoch=session_start_epoch,
        run_probe=run_probe,
    )
    return (state == TRI_MATCHED), detail


def evaluate_event(
    event: dict,
    history: list[dict],
    gates: list[dict],
    *,
    hints_already_sent: set[str] | None = None,
    session_start_epoch: float = 0.0,
    run_probe: bool = True,
    client_capabilities: set[str] | None = None,
    client: str | None = None,
) -> dict:
    """Evaluate all active compiled gates and return the single resolved decision.

    Precedence: deny > ask > hint > allow.
    Shadow gates are evaluated identically and logged in `shadow_hits` without blocking.
    Unsupported gates for `client` are explicitly skipped (never misbehave silently!).
    Budget: max 1 hint per tool call, max 1 hint per gate per session.
    """
    sent_hints = hints_already_sent or set()
    enforce_hits: list[dict] = []
    shadow_hits: list[dict] = []
    effective_client = canonicalize_client(client or event.get("client", ""))

    for gate_index, gate in enumerate(gates):
        try:
            state = gate.get("state", "shadow")
            if state in ("retired", "candidate"):
                continue
            if state == "enforce":
                if effective_client in CLIENT_CAPABILITIES:
                    supported, _ = check_gate_client_compatibility(gate, effective_client)
                    if not supported:
                        continue
                elif client_capabilities is not None:
                    req_caps = set(gate.get("requires_events") or [])
                    if not req_caps.issubset(client_capabilities):
                        continue

            triggered, detail = evaluate_gate(
                gate,
                event,
                history,
                session_start_epoch=session_start_epoch,
                run_probe=run_probe,
            )
            if not triggered:
                continue

            action = gate.get("action", "hint")
            if action not in ACTION_PRIORITY:
                continue
            hit = {
                "gate_id": gate.get("id", "unknown"),
                "gate_index": gate_index,
                "action": action,
                "state": state,
                "scope": gate.get("scope", "global"),
                "reason": detail,
                "hint_text": gate.get("hint_text") or detail,
            }
            if state == "shadow":
                shadow_hits.append(hit)
            elif state == "enforce":
                if action == "hint" and hit["gate_id"] in sent_hints:
                    continue
                enforce_hits.append(hit)
        except Exception:
            # A malformed rule must never discard a decision from another gate.
            continue

    if not enforce_hits:
        return {
            "decision": "allow",
            "winning_gate": None,
            "reason": "",
            "enforce_hits": [],
            "shadow_hits": shadow_hits,
        }

    enforce_hits.sort(
        key=lambda h: (ACTION_PRIORITY.get(h["action"], 0), 1 if h["scope"] == "global" else 0),
        reverse=True,
    )
    winner = enforce_hits[0]
    return {
        "decision": winner["action"],
        "winning_gate": winner["gate_id"],
        "reason": winner["hint_text"] if winner["action"] == "hint" else winner["reason"],
        "enforce_hits": enforce_hits,
        "shadow_hits": shadow_hits,
    }


def gate_snapshot_sha256(gate: dict) -> str:
    return hashlib.sha256(json.dumps(gate, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _gate_snapshots(gates: list[dict], result: dict) -> dict:
    """Keep replay inputs with the decision, excluding prose and source corrections."""
    fields = ("id", "scope", "action", "state", "requires_events", "condition", "applies_when",
              "workspace_probe", "resolved_by")
    snapshots = {}
    for hit in result["enforce_hits"] + result["shadow_hits"]:
        gid = hit["gate_id"]
        if not isinstance(gid, str) or gid in snapshots:
            continue
        gate = gates[hit["gate_index"]]
        rule = {key: gate[key] for key in fields if key in gate}
        snapshots[gid] = {"sha256": gate_snapshot_sha256(rule), "gate": rule}
    return snapshots


_ORGANIC_RECOVERY = {
    "playbook_id": None, "playbook_sha256": None, "playbook_snapshot": None, "recovery_source": "organic",
}


def _playbook_snapshot(pb: dict) -> dict:
    fields = ("id", "gate_ids", "scope", "state", "applies_when", "steps", "ask_tip", "verify_hint", "project_dir")
    return {key: pb[key] for key in fields if key in pb}


def playbook_snapshot_sha256(pb: dict) -> str:
    """A stats update must not change the identity of previously delivered instructions."""
    return gate_snapshot_sha256(_playbook_snapshot(pb))


def wilson_ci(successes: int, n: int, z: float = 1.96, *, rounded: bool = True) -> tuple[float, float] | None:
    """Wilson score interval, keeping full precision for ranking and four decimals for reports."""
    if n <= 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = (z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)) / denom
    lower, upper = max(0.0, center - half), min(1.0, center + half)
    return (round(lower, 4), round(upper, 4)) if rounded else (lower, upper)


def select_recovery_playbook(
    winning_gate: str | None, decision: str, event: dict, history: list[dict], playbooks: list[dict],
) -> dict | None:
    if not winning_gate or decision not in ("deny", "ask") or (event.get("kind") == "stop" and decision != "deny"):
        return None

    best = best_rank = None
    for pb in playbooks:
        try:
            if pb.get("state") != "approved" or not isinstance(pb["id"], str):
                continue
            project = pb.get("scope") == "project"
            ids = pb["gate_ids"]
            if not isinstance(ids, list) or (
                winning_gate not in ids and not (project and winning_gate.removeprefix("project:") in ids)
            ):
                continue
            context = pb.get("applies_when")
            if context and check_applies_when_tri(context, event, history) != TRI_MATCHED:
                continue
            stats = pb.get("stats") or {}
            verified = stats.get("verified_recoveries", 0)
            total = verified + stats.get("failed_recoveries", 0)
            interval = wilson_ci(verified, total, rounded=False) if verified else None
            specificity = 2 * project + bool(context)
            rank = (-specificity, -interval[0] if interval else 0.0, pb["id"])
            if best_rank is None or rank < best_rank:
                best, best_rank = pb, rank
        except Exception:
            # A corrupt entry must not hide a valid alternative.
            continue
    return best


def format_recovery_suffix(pb: dict, decision: str) -> str:
    if decision not in ("deny", "ask"):
        return ""
    prefix = f"[recovery:{pb['id']}] "
    steps = pb["steps"]
    if not isinstance(steps, list) or not steps or not all(isinstance(s, str) and s.strip() for s in steps):
        return ""
    if decision == "ask":
        tip = pb.get("ask_tip") or steps[0]
        return (prefix + " ".join(tip.splitlines()))[:140]
    text = prefix + " ".join(f"{i}. {step}" for i, step in enumerate(steps, 1))
    if pb.get("verify_hint"):
        verify = " Verify: " + pb["verify_hint"]
        if len(text) + len(verify) <= 400:
            text += verify
    return text[:400]


def _append_jsonl(path: str, record: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def _load_session_history(session_file: str) -> tuple[list[dict], set[str], float, list[dict]]:
    events: list[dict] = []
    sent_hints: set[str] = set()
    pending_hints: set[str] = set()
    carryovers: list[dict] = []
    start_epoch = time.time()
    if not os.path.exists(session_file):
        return events, sent_hints, start_epoch, carryovers
    with open(session_file, "r", encoding="utf-8", errors="replace") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            rtype = rec.get("rec_type")
            if rtype == "event" and isinstance(rec.get("event"), dict):
                if not events and isinstance(rec.get("epoch"), (int, float)):
                    start_epoch = float(rec["epoch"])
                events.append(rec["event"])
            elif rtype == "hint_sent" and rec.get("gate_id"):
                gid = str(rec["gate_id"])
                sent_hints.add(gid)
                pending_hints.discard(gid)
            elif rtype == "hint_pending" and rec.get("gate_id"):
                pending_hints.add(str(rec["gate_id"]))
            elif rtype == "hint_released" and rec.get("gate_id"):
                pending_hints.discard(str(rec["gate_id"]))
            elif rtype == "unresolved_carryover" and rec.get("message"):
                carryovers.append(rec)
            elif rtype == "carryover_flushed":
                carryovers.clear()
    return events, (sent_hints | pending_hints), start_epoch, carryovers


def _load_compiled_bundle(
    state_dir: str, cwd: str, client: str = "",
) -> tuple[list[dict], list[dict], str, bool]:
    """Use the global baseline even when a project cache is stale, missing or unreadable."""
    global_path = os.path.join(state_dir, "compiled_gates.json")
    if not os.path.isfile(global_path):
        return [], [], "shadow", False
    with open(global_path, encoding="utf-8-sig") as fp:
        raw = fp.read()
    data = json.loads(raw)
    gates = data.get("gates") or []
    playbooks = data.get("playbooks")
    if not isinstance(playbooks, list):
        playbooks = []
    mode = (data.get("client_modes") or {}).get(client, data.get("mode", "shadow"))
    observe_only = data.get("observe_only") is True
    baseline = gates, playbooks, mode, observe_only
    if observe_only or not cwd:
        return baseline

    trust_path = os.path.join(state_dir, "trusted_projects.json")
    if not os.path.isfile(trust_path):
        return baseline
    try:
        with open(trust_path, encoding="utf-8-sig") as fp:
            trust = json.load(fp)
        project = os.path.normcase(os.path.abspath(cwd))
        while project not in trust:
            parent = os.path.dirname(project)
            if parent == project:
                return baseline
            project = parent
        trusted = trust[project]
        cache = os.path.join(state_dir, "compiled", project_compiled_key(project) + ".json")
        with open(cache, encoding="utf-8-sig") as fp:
            cached = json.load(fp)
        if cached.get("project_dir") != project or cached.get("global_hash") != hashlib.sha256(raw.encode()).hexdigest():
            return baseline
        if trusted and cached.get("project_hash") == trusted and compute_project_gates_hash(project) == trusted:
            observe_only = cached.get("observe_only") is True
            gates = gates + [g for g in cached["gates"] if g.get("scope") == "project"]
            local = cached.get("playbooks")
            if isinstance(local, list):
                playbooks = playbooks + [pb for pb in local if isinstance(pb, dict) and pb.get("scope") == "project"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return gates, playbooks, mode, observe_only


def _load_compiled_gates(state_dir: str, cwd: str, client: str = "") -> tuple[list[dict], str]:
    gates, _, mode, _ = _load_compiled_bundle(state_dir, cwd, client)
    return gates, mode


def _default_state_dir() -> str:
    override = os.environ.get("SCARGATE_HOME")
    if override:
        return override
    return os.path.join(os.path.expanduser("~"), ".scargate")


def _append_drift_once(sdir: str, drift: dict) -> None:
    """Append deduplicated schema drift sample (key names only, zero raw values) to drift.jsonl."""
    drift_file = os.path.join(sdir, "drift.jsonl")
    sig = drift.get("signature", "")
    if sig and os.path.exists(drift_file):
        try:
            with open(drift_file, "r", encoding="utf-8", errors="replace") as fp:
                for line in fp:
                    if sig in line:
                        return
        except OSError:
            pass
    _append_jsonl(drift_file, drift)


def _emit_agy_output(phase: str, decision: str, winning_gate: str | None, reason: str, *, carryover_msgs: list[str] | None = None) -> tuple[int, str, str, str, bool]:
    """Single strict protojson emitter for Antigravity hooks.json (ALWAYS exit 0, ensure_ascii=True).

    Returns `(exit_code, stdout, stderr, delivered_decision, delivered_carryover)`.
    """
    low_phase = (phase or "").strip().lower()
    if low_phase == "pretooluse":
        if decision == "deny":
            out = {"decision": "deny", "reason": f"[scargate:{winning_gate}] {reason}"}
            return 0, json.dumps(out, ensure_ascii=True) + "\n", "", "deny", False
        if decision == "ask":
            out = {"decision": "ask", "reason": f"[scargate:{winning_gate}] {reason}"}
            return 0, json.dumps(out, ensure_ascii=True) + "\n", "", "ask", False
        return 0, "{}\n", "", "allow", False

    if low_phase == "stop":
        if decision == "deny":
            out = {"decision": "continue", "reason": f"[scargate:{winning_gate}] {reason}"}
            return 0, json.dumps(out, ensure_ascii=True) + "\n", "", "deny", False
        return 0, "{}\n", "", "allow", False

    if low_phase == "preinvocation":
        msgs: list[str] = list(carryover_msgs or [])
        delivered_co = bool(msgs)
        delivered_dec = "allow"
        if decision == "hint" and winning_gate:
            msgs.append(f"[scargate hint:{winning_gate}] {reason}")
            delivered_dec = "hint"
        if msgs:
            out = {"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(msgs)}}]}
            return 0, json.dumps(out, ensure_ascii=True) + "\n", "", delivered_dec, delivered_co
        return 0, "{}\n", "", "allow", False

    return 0, "{}\n", "", "allow", False


def _emit_cursor_output(
    phase: str,
    decision: str,
    winning_gate: str | None,
    reason: str,
    *,
    carryover_msgs: list[str] | None = None,
) -> tuple[int, str, str, str, bool]:
    """Strict JSON emitter for Cursor hooks.json (ALWAYS exit 0, JSON stdout)."""
    low_phase = (phase or "").strip().lower()
    extra_lines: list[str] = list(carryover_msgs or [])

    if low_phase == "pretooluse":
        if decision == "deny":
            msg = f"[scargate:{winning_gate}] {reason}"
            out = {"permission": "deny", "agent_message": msg, "user_message": msg}
            return 0, json.dumps(out, ensure_ascii=False) + "\n", "", "deny", False
        if decision == "ask":
            msg = f"[scargate:{winning_gate}] {reason}"
            out = {"permission": "ask", "agent_message": msg, "user_message": msg}
            return 0, json.dumps(out, ensure_ascii=False) + "\n", "", "ask", False
        delivered_co = bool(extra_lines)
        delivered_dec = "allow"
        if decision == "hint" and winning_gate:
            extra_lines.append(f"[scargate hint:{winning_gate}] {reason}")
            delivered_dec = "hint"
        out: dict[str, object] = {"permission": "allow"}
        if extra_lines:
            out["additional_context"] = "\n".join(extra_lines)
        return 0, json.dumps(out, ensure_ascii=False) + "\n", "", delivered_dec, delivered_co

    if low_phase in ("posttooluse", "posttoolusefailure"):
        delivered_co = bool(extra_lines)
        delivered_dec = "allow"
        if decision == "hint" and winning_gate:
            extra_lines.append(f"[scargate hint:{winning_gate}] {reason}")
            delivered_dec = "hint"
        if extra_lines:
            out = {"additional_context": "\n".join(extra_lines)}
            return 0, json.dumps(out, ensure_ascii=False) + "\n", "", delivered_dec, delivered_co
        return 0, "{}\n", "", "allow", False

    if low_phase in ("beforesubmitprompt", "userpromptsubmit"):
        delivered_co = bool(extra_lines)
        delivered_dec = "allow"
        if decision == "hint" and winning_gate:
            extra_lines.append(f"[scargate hint:{winning_gate}] {reason}")
            delivered_dec = "hint"
        out = {"continue": True}
        if extra_lines:
            out["additional_context"] = "\n".join(extra_lines)
        return 0, json.dumps(out, ensure_ascii=False) + "\n", "", delivered_dec, delivered_co

    if low_phase == "stop":
        if decision == "deny" and winning_gate:
            out = {"followup_message": f"[scargate:{winning_gate}] {reason}"}
            return 0, json.dumps(out, ensure_ascii=False) + "\n", "", "deny", False
        return 0, "{}\n", "", "allow", False

    return 0, "{}\n", "", "allow", False


def _emit_client_output(
    client: str,
    phase: str,
    hook_ev_name: str,
    ev_kind: str,
    decision: str,
    winning_gate: str | None,
    reason: str,
    *,
    carryover_msgs: list[str] | None = None,
) -> tuple[int, str, str, str, bool]:
    canon = canonicalize_client(client)
    if canon == "antigravity":
        return _emit_agy_output(phase, decision, winning_gate, reason, carryover_msgs=carryover_msgs)
    if canon == "cursor":
        return _emit_cursor_output(phase, decision, winning_gate, reason, carryover_msgs=carryover_msgs)

    if decision == "deny" and ev_kind in ("pre_tool", "stop"):
        msg = f"[scargate:{winning_gate}] {reason}\n"
        return 2, "", msg, "deny", False

    if decision == "ask" and ev_kind == "pre_tool":
        out = {
            "hookSpecificOutput": {
                "hookEventName": hook_ev_name,
                "permissionDecision": "ask",
                "permissionDecisionReason": f"[scargate:{winning_gate}] {reason}",
            }
        }
        return 0, json.dumps(out, ensure_ascii=False) + "\n", "", "ask", False

    extra_lines: list[str] = list(carryover_msgs or [])
    delivered_co = bool(extra_lines) and ev_kind in ("pre_tool", "post_tool", "user_msg")
    delivered_dec = "allow"
    if decision == "hint" and ev_kind in ("pre_tool", "post_tool", "user_msg") and winning_gate:
        extra_lines.append(f"[scargate hint:{winning_gate}] {reason}")
        delivered_dec = "hint"
    if extra_lines and ev_kind in ("pre_tool", "post_tool", "user_msg"):
        hso: dict[str, object] = {
            "hookEventName": hook_ev_name,
            "additionalContext": "\n".join(extra_lines),
        }
        if canon == "dsh" and ev_kind == "pre_tool" and delivered_dec == "hint" and winning_gate:
            hso["hintGateId"] = winning_gate
        out = {"hookSpecificOutput": hso}
        return 0, json.dumps(out, ensure_ascii=False) + "\n", "", delivered_dec, delivered_co

    return 0, "", "", "allow", False


def _safe_append_jsonl(sdir: str, path: str, record: dict, client: str, phase: str) -> None:
    """Best-effort JSONL write so disk/permission errors NEVER downgrade an already-computed deny decision."""
    try:
        _append_jsonl(path, record)
    except Exception as exc:
        try:
            _append_jsonl(
                os.path.join(sdir, "errors.jsonl"),
                {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "client": client, "phase": phase, "error": f"io:{type(exc).__name__}: {exc}"},
            )
        except Exception:
            pass


def handle_hook_invocation(
    client: str,
    phase: str,
    raw_stdin: str,
    *,
    state_dir: object = None,
) -> tuple[int, str, str]:
    """Core hook entry returning `(exit_code, stdout, stderr)`. Guaranteed fail-open."""
    c = "qoder"
    sdir = ""
    t0 = time.perf_counter()
    try:
        c = canonicalize_client(client)
        if os.environ.get("SCARGATE_DISABLE") == "1":
            return (0, "{}\n", "") if c in ("antigravity", "cursor") else (0, "", "")

        sdir = os.fspath(state_dir) if state_dir is not None else _default_state_dir()
        cleaned = (raw_stdin or "").lstrip("\ufeff").strip()
        payload = json.loads(cleaned) if cleaned else {}
        if not isinstance(payload, dict):
            payload = {}

        # AGY PreInvocation fires on every model call in a turn; parse int64 safely even when protojson sends str `"3"`
        if c == "antigravity" and (payload.get("hookEventName") or phase or "").strip().lower() == "preinvocation":
            raw_inv = payload.get("invocationNum", 0)
            try:
                inv_num = int(str(raw_inv))
            except (ValueError, TypeError):
                inv_num = 0
            if inv_num > 0:
                return 0, "{}\n", ""

        overrides = load_client_overrides(sdir)
        event = normalize_hook_payload(c, phase, payload, overrides=overrides)
        sid = session_file_key(c, event["session_id"])
        session_file = os.path.join(sdir, "sessions", f"{sid}.jsonl")
        ledger_file = os.path.join(sdir, "ledger.jsonl")
        gates, playbooks, global_mode, observe_only = _load_compiled_bundle(sdir, event.get("cwd", ""), c)
        if observe_only:
            _safe_append_jsonl(sdir, session_file, {"rec_type": "event", "epoch": time.time(), "event": event}, c, phase)
            return (0, "{}\n", "") if c in ("antigravity", "cursor") else (0, "", "")

        # P0-3: Isolate drift diagnostics so malformed payloads or drift I/O NEVER abort gate evaluation
        try:
            drift = detect_payload_drift(c, phase, payload, event)
            if drift:
                _append_drift_once(sdir, drift)
        except Exception:
            pass

        history, sent_hints, start_epoch, carryovers = _load_session_history(session_file)

        if global_mode == "shadow":
            gates = [dict(g, state="shadow") if g.get("state") == "enforce" else g for g in gates]

        hook_ev_name = str(payload.get("hookEventName") or payload.get("hook_event_name") or phase)

        # Retry signatures are deliberately coarse. Double mounting requires identical full input.
        tuid = event.get("tool_use_id", "")
        cur_sig = command_signature(event)
        if tuid and event["kind"] in ("pre_tool", "post_tool"):
            for prev in reversed(history[-12:]):
                if (
                    prev.get("tool_use_id") == tuid
                    and prev.get("kind") == event["kind"]
                    and prev.get("input_fingerprint") == event["input_fingerprint"]
                ):
                    rc_d, out_d, err_d, _, _ = _emit_client_output(
                        c,
                        phase,
                        hook_ev_name,
                        event["kind"],
                        str(prev.get("decision") or "allow"),
                        prev.get("winning_gate"),
                        str(prev.get("decision_reason") or ""),
                    )
                    return rc_d, out_d, err_d

        # P1-D: Lightweight release-only signal when DSH skips PostToolUse on pre-dispatch rejection/cancel
        if c == "dsh" and event["kind"] == "post_tool" and payload.get("release_only"):
            rel_gid = str(payload.get("pending_pre_hint_gate_id") or "").strip()
            if rel_gid:
                _safe_append_jsonl(
                    sdir,
                    session_file,
                    {"rec_type": "hint_released", "epoch": time.time(), "gate_id": rel_gid},
                    c,
                    phase,
                )
            return 0, "", ""

        # P1-K: Suppress Cursor policy/permission rejection PostToolUseFailure so denied calls don't become fake failures.
        if c == "cursor" and (payload.get("hook_event_name") or phase or "").strip().lower() == "posttoolusefailure":
            ftype = str(payload.get("failure_type") or "").strip().lower()
            err_msg = str(payload.get("error_message") or "").lstrip()
            cur_cid = normalized_tool_use_id(event)
            paired_pre_blocked = bool(
                cur_cid
                and any(
                    h.get("kind") == "pre_tool"
                    and normalized_tool_use_id(h) == cur_cid
                    and h.get("decision") in ("deny", "ask")
                    for h in reversed(history[-20:])
                )
            )
            if ftype in ("permission_denied", "policy_denied", "denied") and (
                paired_pre_blocked or err_msg.startswith("[scargate:")
            ):
                return 0, "{}\n", ""

        # P0-1: Check for prior scargate stop deny since the most recent `user_msg` (unbounded by [-20:])!
        # If another non-scargate hook set `stop_hook_active`, `prev_stop_deny` is None -> fall through to normal eval!
        cursor_loop_count = 0
        if c == "cursor":
            try:
                cursor_loop_count = int(payload.get("loop_count") or 0)
            except (ValueError, TypeError):
                cursor_loop_count = 0
        is_stop_continuation = bool(
            payload.get("stop_hook_active") or payload.get("continuationActive") or cursor_loop_count > 0
        )
        if is_stop_continuation and event["kind"] == "stop":
            prev_stop_deny = None
            for h in reversed(history):
                if h.get("kind") == "user_msg" and not (c == "cursor" and cursor_loop_count > 0):
                    break
                if h.get("kind") == "stop" and h.get("decision") == "deny":
                    prev_stop_deny = h
                    break
            if prev_stop_deny is not None:
                still_res = evaluate_event(
                    event,
                    history,
                    gates,
                    hints_already_sent=sent_hints,
                    session_start_epoch=start_epoch,
                    run_probe=True,
                    client=c,
                )
                still_violated = still_res["decision"] == "deny"
                unres_event = dict(event, **_ORGANIC_RECOVERY)
                unres_event["decision"] = "allow"
                unres_event["previous_stop_gate"] = prev_stop_deny.get("winning_gate")
                unres_event["winning_gate"] = still_res["winning_gate"] if still_violated else None
                unres_event["outcome"] = "unresolved_stop" if still_violated else "ok"
                _safe_append_jsonl(sdir, session_file, {"rec_type": "event", "epoch": time.time(), "event": unres_event}, c, phase)
                _safe_append_jsonl(
                    sdir,
                    ledger_file,
                    {
                        "ts": event["timestamp"],
                        "epoch": time.time(),
                        "session_id": event["session_id"],
                        "client": c,
                        "cwd": event.get("cwd", ""),
                        "event_id": event["event_id"],
                        "kind": "stop",
                        "tool": "",
                        "signature": "",
                        "outcome": unres_event["outcome"],
                        "parse_ok": True,
                        "decision": "allow",
                        "previous_stop_gate": unres_event["previous_stop_gate"],
                        "winning_gate": unres_event["winning_gate"],
                        "enforce_hits": [h["gate_id"] for h in still_res["enforce_hits"]],
                        "shadow_hits": [],
                        "gate_snapshots": _gate_snapshots(gates, still_res),
                        **_ORGANIC_RECOVERY,
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
                    },
                    c,
                    phase,
                )
                if still_violated:
                    gid = still_res["winning_gate"]
                    _safe_append_jsonl(
                        sdir,
                        session_file,
                        {
                            "rec_type": "unresolved_carryover",
                            "epoch": time.time(),
                            "gate_id": gid,
                            "previous_stop_gate": unres_event["previous_stop_gate"],
                            "message": f"[scargate unresolved:{gid}] Prior turn exited with unresolved stop violation: {still_res['reason']}",
                        },
                        c,
                        phase,
                    )
                return (0, "{}\n", "") if c in ("antigravity", "cursor") else (0, "", "")

        # P1-D: On DSH, confirm a deferred PreToolUse hint only when PostToolUse actually delivers it,
        # release the pending budget if PostToolUse was blocked/cancelled, and suppress hints when post_blocked.
        pending_pre_hint = (
            str(payload.get("pending_pre_hint_gate_id") or "").strip()
            if (c == "dsh" and event["kind"] == "post_tool")
            else ""
        )
        delivered_pre_hint = (
            str(payload.get("delivered_pre_hint_gate_id") or "").strip()
            if (c == "dsh" and event["kind"] == "post_tool")
            else ""
        )
        dsh_post_blocked = bool(c == "dsh" and event["kind"] == "post_tool" and payload.get("post_blocked"))
        if pending_pre_hint and (not delivered_pre_hint or dsh_post_blocked):
            sent_hints.discard(pending_pre_hint)
            _safe_append_jsonl(
                sdir,
                session_file,
                {"rec_type": "hint_released", "epoch": time.time(), "gate_id": pending_pre_hint},
                c,
                phase,
            )
        if delivered_pre_hint and not dsh_post_blocked:
            sent_hints.add(delivered_pre_hint)
            # The rule may have changed between pre-dispatch and DSH hint delivery.
            pending_snapshot = next((
                h.get("pending_gate_snapshot") for h in reversed(history)
                if h.get("decision") == "hint_pending" and h.get("winning_gate") == delivered_pre_hint
                and normalized_tool_use_id(h) == normalized_tool_use_id(event)
            ), None)
            _safe_append_jsonl(
                sdir,
                session_file,
                {"rec_type": "hint_sent", "epoch": time.time(), "gate_id": delivered_pre_hint},
                c,
                phase,
            )
            _safe_append_jsonl(
                sdir,
                ledger_file,
                {
                    "ts": event["timestamp"],
                    "epoch": time.time(),
                    "session_id": event["session_id"],
                    "client": c,
                    "cwd": event.get("cwd", ""),
                    "event_id": event["event_id"],
                    "kind": "post_tool",
                    "tool": event["tool"],
                    "signature": cur_sig,
                    "outcome": event["outcome"],
                    "parse_ok": event["parse_ok"],
                    "decision": "hint",
                    "winning_gate": delivered_pre_hint,
                    "enforce_hits": [delivered_pre_hint],
                    "shadow_hits": [],
                    "gate_snapshots": {delivered_pre_hint: pending_snapshot},
                    **_ORGANIC_RECOVERY,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
                },
                c,
                phase,
            )

        res = evaluate_event(
            event,
            history,
            gates,
            hints_already_sent=sent_hints,
            session_start_epoch=start_epoch,
            run_probe=True,
            client=c,
        )
        if (delivered_pre_hint or dsh_post_blocked) and res["decision"] == "hint":
            res = dict(res, decision="allow", winning_gate=None, reason="", enforce_hits=[])

        reason = res["reason"]
        recovery = _ORGANIC_RECOVERY
        if playbooks and res["decision"] in ("deny", "ask"):
            try:
                pb = select_recovery_playbook(res["winning_gate"], res["decision"], event, history, playbooks)
                if pb and (suffix := format_recovery_suffix(pb, res["decision"])):
                    suffix.encode("utf-8")  # Reject lone surrogates before binary stdout/stderr emission.
                    recovery = {
                        "playbook_id": pb["id"],
                        "playbook_sha256": playbook_snapshot_sha256(pb),
                        "playbook_snapshot": _playbook_snapshot(pb),
                        "recovery_source": "playbook_guided",
                    }
                    reason = f"{reason} {suffix}"
            except Exception:
                # Guidance is optional. A malformed playbook cannot turn a block into an allow.
                pass

        # P1: Resolve actual phase-delivered output BEFORE recording blocked/hint_sent/carryover_flushed in ledger!
        carryover_msgs = [str(co.get("message") or "") for co in carryovers if co.get("message")] if event["kind"] == "user_msg" else []
        rc_out, stdout_out, stderr_out, delivered_dec, delivered_co = _emit_client_output(
            c,
            phase,
            hook_ev_name,
            event["kind"],
            res["decision"],
            res["winning_gate"],
            reason,
            carryover_msgs=carryover_msgs,
        )

        if delivered_dec not in ("deny", "ask"):
            recovery = _ORGANIC_RECOVERY
        is_deferred_dsh_hint = bool(c == "dsh" and event["kind"] == "pre_tool" and delivered_dec == "hint")
        snapshots = _gate_snapshots(gates, res) if delivered_dec != "allow" or res["shadow_hits"] else {}
        stored_event = dict(event, **recovery)
        if is_deferred_dsh_hint:
            stored_event["pending_gate_snapshot"] = snapshots.get(res["winning_gate"])
        stored_event["decision"] = "hint_pending" if is_deferred_dsh_hint else delivered_dec
        stored_event["winning_gate"] = res["winning_gate"] if delivered_dec != "allow" else None
        stored_event["decision_reason"] = reason if delivered_dec != "allow" else ""
        if delivered_dec == "deny":
            stored_event["outcome"] = "blocked"
        _safe_append_jsonl(sdir, session_file, {"rec_type": "event", "epoch": time.time(), "event": stored_event}, c, phase)

        if delivered_dec == "hint" and res["winning_gate"]:
            rec_kind = "hint_pending" if is_deferred_dsh_hint else "hint_sent"
            _safe_append_jsonl(sdir, session_file, {"rec_type": rec_kind, "epoch": time.time(), "gate_id": res["winning_gate"]}, c, phase)

        if delivered_co:
            _safe_append_jsonl(sdir, session_file, {"rec_type": "carryover_flushed", "epoch": time.time()}, c, phase)

        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        if (delivered_dec != "allow" and not is_deferred_dsh_hint) or res["shadow_hits"] or event["kind"] == "stop":
            _safe_append_jsonl(
                sdir,
                ledger_file,
                {
                    "ts": event["timestamp"],
                    "epoch": time.time(),
                    "session_id": event["session_id"],
                    "client": c,
                    "cwd": event.get("cwd", ""),
                    "event_id": event["event_id"],
                    "kind": event["kind"],
                    "tool": event["tool"],
                    "signature": cur_sig,
                    "outcome": stored_event["outcome"],
                    "parse_ok": event["parse_ok"],
                    "decision": "allow" if is_deferred_dsh_hint else delivered_dec,
                    "winning_gate": None if is_deferred_dsh_hint else stored_event["winning_gate"],
                    "enforce_hits": [h["gate_id"] for h in res["enforce_hits"]] if (delivered_dec != "allow" and not is_deferred_dsh_hint) else [],
                    "shadow_hits": [h["gate_id"] for h in res["shadow_hits"]],
                    "gate_snapshots": snapshots,
                    **recovery,
                    "elapsed_ms": elapsed_ms,
                },
                c,
                phase,
            )

        return rc_out, stdout_out, stderr_out
    except Exception as exc:
        try:
            if sdir:
                _append_jsonl(
                    os.path.join(sdir, "errors.jsonl"),
                    {
                        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "client": c,
                        "phase": str(phase),
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
        except Exception:
            pass
        return (0, "{}\n", "") if c in ("antigravity", "cursor") else (0, "", "")


def main() -> None:
    try:
        client = sys.argv[1] if len(sys.argv) > 1 else "qoder"
        phase = sys.argv[2] if len(sys.argv) > 2 else "PreToolUse"
        # P0-3: Binary UTF-8 I/O avoids cp936/GBK decode/encode corruption on Chinese Windows
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        code, out, err = handle_hook_invocation(client, phase, raw)
        if out:
            sys.stdout.buffer.write(out.encode("utf-8"))
            sys.stdout.buffer.flush()
        if err:
            sys.stderr.buffer.write(err.encode("utf-8"))
            sys.stderr.buffer.flush()
        sys.exit(code)
    except Exception:
        sys.exit(0)


if __name__ == "__main__":
    main()
