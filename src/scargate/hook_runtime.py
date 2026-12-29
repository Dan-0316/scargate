"""Zero-third-party-dependency hot path for scargate hooks AND offline backtesting.

CRITICAL CONTRACT:
- Import ONLY minimal Python stdlib (`json`, `os`, `re`, `sys`, `time`, `zlib`) so Windows
  cold-start stays ~120ms p50 / <170ms p95 without any background daemon.
- Both live hooks and offline backtest share `evaluate_gate` + `normalize_hook_payload` here
  to guarantee 100% online/offline parity.
- Never read untrusted compiled files from `cwd`; read ONLY from trusted `state_dir`.
- Binary UTF-8 stdin/stdout/stderr to prevent cp936/GBK corruption on Chinese Windows.
- Absolute fail-open: any uncaught error (including inside `main()`) logs and exits 0.
- Self-contamination guard: `SCARGATE_DISABLE=1` exits 0 immediately.
"""

from __future__ import annotations

import json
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
        "post_output_text",
        "error_text",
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


def sanitize_session_id(session_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", (session_id or "default").strip())
    return (cleaned or "default")[:80]


def normalize_path(path: str) -> str:
    return path.replace("\\", "/").strip()


def project_compiled_key(cwd: str) -> str:
    norm = os.path.normcase(os.path.abspath(cwd))
    raw = norm.encode("utf-8")
    c1 = zlib.crc32(raw) & 0xFFFFFFFF
    c2 = zlib.adler32(raw) & 0xFFFFFFFF
    return f"{c1:08x}{c2:08x}"


def canonicalize_client(client: str) -> str:
    c = (client or "").strip().lower()
    if c in ("agy", "antigravity"):
        return "antigravity"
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
    "terminal",
    "edit",
    "multiedit",
    "edit_file",
    "apply_patch",
    "replace_file_content",
    "multi_replace_file_content",
    "write",
    "write_file",
    "write_to_file",
    "create_file",
    "read",
    "read_file",
    "view_file",
    "grep",
    "glob",
    "searchworkspace",
    "grep_search",
    "find_by_name",
    "list_dir",
    "js",
    "computer_use",
    "cua",
    "browser",
    "search",
}


def canonicalize_tool(raw_tool: str, args_text: str = "", tool_aliases: dict | None = None) -> str:
    t = str(raw_tool or "").strip()
    low = t.lower()
    if low in ("bash", "shell", "exec", "exec_command", "run_command", "powershell", "terminal"):
        if low == "exec":
            if any(k in args_text for k in ("cua.listWindows", "cua.getApp", "sky.launch", "pressKey(")):
                return "cua"
            if "tools.apply_patch" in args_text or "*** Begin Patch" in args_text:
                return "edit"
        return "shell"
    if low in ("edit", "multiedit", "edit_file", "apply_patch", "replace_file_content", "multi_replace_file_content"):
        return "edit"
    if low in ("write", "write_file", "write_to_file", "create_file"):
        return "write"
    if low in ("read", "read_file", "view_file"):
        return "read"
    if low in ("grep", "glob", "searchworkspace", "grep_search", "find_by_name", "list_dir"):
        return "search"
    if low in ("js", "computer_use", "cua"):
        if "createBrowserTab" in args_text or ".goto(" in args_text or ".playwright." in args_text:
            if not any(k in args_text for k in ("listWindows", "getApp", "pressKey")):
                return "browser"
        if any(k in args_text for k in ("cua.", "sky.", "listWindows", "getApp", "pressKey")) or low in ("computer_use", "cua"):
            return "cua"
        return "js"
    # P0-5 security: check built-in tools FIRST; `tool_aliases` can only map unknown/new tool names!
    if isinstance(tool_aliases, dict):
        for k, v in tool_aliases.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip().lower() == low:
                return v.strip().lower()
    return low or "unknown"


def _split_top_level(cmd: str) -> tuple[list[str], bool]:
    """Quote-aware top-level split on &&, ||, &, ;, |. Returns (raw_segments, ok)."""
    if not cmd or len(cmd) > MAX_SHELL_LEN:
        return [], False
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                buf.append(cmd[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch in (";", "\n"):
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf = []
            i += 1
            continue
        if ch == "|":
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf = []
            i += 2 if (i + 1 < n and cmd[i + 1] == "|") else 1
            continue
        if ch == "&":
            # Keep PowerShell call operator `& ` at start of segment and redirections like `2>&1`
            prev_ch = cmd[i - 1] if i > 0 else ""
            next_ch = cmd[i + 1] if i + 1 < n else ""
            if next_ch == "&":
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 2
                continue
            if prev_ch == ">" or not "".join(buf).strip():
                buf.append(ch)
                i += 1
                continue
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    if quote is not None:
        return [], False
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments, True


def _tokenize_segment(seg: str) -> tuple[list[str], bool]:
    import shlex

    try:
        tokens = shlex.split(seg, posix=True)
        return tokens, bool(tokens)
    except ValueError:
        try:
            tokens = shlex.split(seg, posix=False)
            cleaned = [t.strip("\"'") for t in tokens if t.strip("\"'")]
            return cleaned, bool(cleaned)
        except ValueError:
            return [], False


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


def parse_shell_command(cmd: str, _depth: int = 0) -> tuple[list[list[str]], bool]:
    """Top-level shell splitter + 1-layer wrapper unwrapper (handles bash -lc, pwsh -Command, etc.)."""
    if not isinstance(cmd, str) or not cmd.strip():
        return [], True
    raw_segs, ok = _split_top_level(cmd.strip())
    if not ok:
        return [], False
    result: list[list[str]] = []
    for raw in raw_segs:
        stripped = raw[1:].strip() if raw.startswith("& ") else raw
        tokens, tok_ok = _tokenize_segment(stripped)
        if not tok_ok:
            return [], False
        tokens = _strip_env_prefix(tokens)
        if not tokens:
            continue
        prog = _prog_name(tokens[0])
        if _depth == 0 and prog in SHELL_WRAPPERS:
            wkind = SHELL_WRAPPERS[prog]
            unwrapped = False
            for idx, tok in enumerate(tokens[1:], start=1):
                if _is_wrapper_flag(wkind, tok) and idx + 1 < len(tokens):
                    inner_cmd = " ".join(tokens[idx + 1 :])
                    inner_segs, inner_ok = parse_shell_command(inner_cmd, _depth=1)
                    if not inner_ok:
                        return [], False
                    result.extend(inner_segs)
                    unwrapped = True
                    break
            if unwrapped:
                continue
        result.append(tokens)
    return result, True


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
            m = re.match(r"^(?:1|2|&)?>>?(.*)$", tok)
            if m:
                rest = m.group(1)
                if rest:
                    _add(rest)
                elif i + 1 < len(seg):
                    _add(seg[i + 1])
                    i += 1
                i += 1
                continue
            # Attached redirect like `echo hi>>.env`, ignoring quoted messages like `"a => b"` or `"a -> b"`
            if ">" in tok and not tok.startswith("-") and " " not in tok and "=>" not in tok and "->" not in tok:
                parts = re.split(r"(?:1|2|&)?>>?", tok, maxsplit=1)
                if len(parts) == 2 and parts[1]:
                    _add(parts[1])
                    if parts[0]:
                        clean_seg.append(parts[0])
                    i += 1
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

    if gate.get("action") == "hint" and not trig_kinds.issubset({"user_msg"}):
        if "pre_inline_hint" not in caps:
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
    m = EXIT_CODE_RE.search(text)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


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
    overrides: dict | None = None,
) -> dict:
    """Build the single canonical Event dictionary used across hooks, importers, and backtest."""
    prof = _client_profile_for(client, overrides)
    cmd_keys = tuple(prof.get("command_keys") or ()) + DEFAULT_COMMAND_KEYS
    path_keys = tuple(prof.get("path_keys") or ()) + DEFAULT_PATH_KEYS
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
        command = tool_input if raw_tool.lower() in ("bash", "shell", "exec", "exec_command", "run_command") else ""
        path = ""
    else:
        args_text = ""
        command = ""
        path = ""

    tool = canonicalize_tool(raw_tool, args_text, tool_aliases=tool_aliases) if raw_tool else ""
    if tool == "shell" and command:
        segments, parse_ok = parse_shell_command(command)
        write_targets = extract_shell_write_targets(segments) if parse_ok else []
    else:
        segments, parse_ok = [], True
        write_targets = []

    if exit_code is None and error_text and tool == "shell":
        exit_code = extract_exit_code(error_text)
    if outcome == "unknown" and exit_code is not None:
        outcome = "ok" if exit_code == 0 else "fail"

    ts = timestamp or time.strftime("%Y-%m-%dT%H:%M:%S")
    norm_p = normalize_path(path)
    if event_id:
        eid = event_id
    else:
        nonce = tool_use_id or str(time.time_ns())
        raw_id = f"{session_id}|{ts}|{nonce}|{kind}|{tool}|{norm_p}|{command[:80]}|{text[:80]}".encode("utf-8")
        c1 = zlib.crc32(raw_id) & 0xFFFFFFFF
        c2 = zlib.adler32(raw_id) & 0xFFFFFFFF
        eid = f"{c1:08x}{c2:08x}"[:14]

    return {
        "event_id": eid,
        "tool_use_id": tool_use_id,
        "session_id": session_id or "default",
        "client": canonicalize_client(client),
        "timestamp": ts,
        "kind": kind,
        "tool": tool,
        "raw_tool": raw_tool,
        "command": command[:MAX_ARGS_TEXT],
        "command_segments": segments,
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
            ec = extract_exit_code(err) if err else 0
            outcome = "fail" if err else "ok"
            # CRITICAL (Cantus P0): AGY PostToolUse stdin omits stdout -> output_text_available=False!
            return make_event(
                session_id=session_id,
                client="antigravity",
                kind="post_tool",
                raw_tool=raw_tool,
                tool_input=tool_args,
                text="",
                output_text_available=False,
                outcome=outcome,
                exit_code=ec if ec is not None else (1 if err else 0),
                error_text=err,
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

    event_name = str(payload.get("hook_event_name") or phase or "").strip()
    session_id = str(payload.get("session_id") or payload.get("thread_id") or "default")
    cwd = str(payload.get("cwd") or "")
    raw_tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input")
    tuid = str(payload.get("tool_use_id") or "")

    low_ev = event_name.lower()
    if low_ev == "pretooluse":
        return make_event(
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
    if low_ev == "posttooluse":
        resp = payload.get("tool_response")
        exit_code = None
        err = ""
        text = ""
        outcome = "ok"
        is_shell = canonicalize_tool(raw_tool) == "shell"
        if isinstance(resp, dict):
            if isinstance(resp.get("exitCode"), int):
                exit_code = resp["exitCode"]
            elif isinstance(resp.get("exit_code"), int):
                exit_code = resp["exit_code"]
            stdout = str(resp.get("stdout") or "")
            stderr = str(resp.get("stderr") or "")
            text = (stdout + "\n" + stderr).strip()
            if exit_code is not None and exit_code != 0:
                outcome = "fail"
                err = stderr or stdout
            elif resp.get("interrupted"):
                outcome = "fail"
                err = "interrupted"
        elif isinstance(resp, str):
            text = resp
            if is_shell:
                ec = extract_exit_code(resp)
                if ec is not None and ec != 0:
                    exit_code = ec
                    outcome = "fail"
                    err = resp
        return make_event(
            session_id=session_id,
            client=c,
            kind="post_tool",
            raw_tool=raw_tool,
            tool_input=tool_input,
            text=text,
            outcome=outcome,
            exit_code=exit_code,
            error_text=err,
            cwd=cwd,
            tool_use_id=f"post:{tuid}" if tuid else "",
            overrides=overrides,
        )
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


def _match_path_globs(candidate_paths: list[str], path_globs: list[str]) -> bool:
    import fnmatch

    for raw_p in candidate_paths:
        p = normalize_path(raw_p)
        if not p:
            continue
        low_p = p.lower()
        base = low_p.rsplit("/", 1)[-1]
        if any(fnmatch.fnmatch(low_p, g.lower()) or fnmatch.fnmatch(base, g.lower()) for g in path_globs):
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

    path_globs = spec.get("path_globs")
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
                and event.get("write_targets")
                and any(t in ("edit", "write") for t in tools)
            ):
                shell_write_fallback = True
            else:
                return TRI_NOT_MATCHED

    outcome_spec = spec.get("outcome")
    if outcome_spec:
        outcomes = [outcome_spec] if isinstance(outcome_spec, str) else list(outcome_spec)
        if event.get("outcome") not in outcomes:
            return TRI_NOT_MATCHED

    needs_shell = any(k in spec for k in ("program", "args_contains_all", "args_contains_any", "command_regex"))
    if needs_shell:
        if not event.get("parse_ok", True):
            return TRI_UNKNOWN
        segs: list[list[str]] = event.get("command_segments") or []
        if not segs:
            return TRI_NOT_MATCHED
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

    if path_globs:
        candidates = list(event.get("write_targets") or []) if shell_write_fallback else ([event.get("path", "")] + (list(event.get("write_targets") or []) if (include_shell_writes and ev_tool == "shell") else []))
        if not _match_path_globs(candidates, path_globs):
            return TRI_NOT_MATCHED

    args_re = spec.get("args_regex")
    if args_re and not _safe_regex_search(args_re, event.get("args_text", "")):
        return TRI_NOT_MATCHED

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
    if cwd_globs:
        import fnmatch

        if not cwd_norm:
            return TRI_UNKNOWN
        if not any(fnmatch.fnmatch(cwd_norm.lower(), g.lower()) for g in cwd_globs):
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
        if not any(matches_spec(e, sig) for sig in signals_any for e in window):
            return TRI_NOT_MATCHED

    return TRI_MATCHED


def check_applies_when(applies_when: dict, event: dict, history: list[dict]) -> bool:
    """Boolean wrapper over `check_applies_when_tri` (`unknown` is conservatively False online)."""
    return check_applies_when_tri(applies_when, event, history) == TRI_MATCHED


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
                return TRI_NOT_MATCHED, ""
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
        if mode == "require_prior":
            since_spec = cond.get("since_event")
            req_spec = cond.get("require_event") or {}
            always_require = bool(cond.get("always_require", not since_spec))

            since_idx = -1
            if since_spec:
                for idx, h in enumerate(history):
                    if matches_spec(h, since_spec):
                        since_idx = idx
                if since_idx == -1 and not always_require:
                    return TRI_NOT_MATCHED, ""

            search_slice = history[since_idx + 1 :] if since_idx >= 0 else history
            saw_unknown = False
            for h in search_slice:
                r_state = matches_spec_tri(h, req_spec)
                if r_state == TRI_MATCHED:
                    return TRI_NOT_MATCHED, ""
                if r_state == TRI_UNKNOWN:
                    saw_unknown = True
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
            armed = False
            blocks_since_arm = 0
            for h in history:
                if armed:
                    if matches_spec(h, rel_spec):
                        armed = False
                        blocks_since_arm = 0
                        continue
                    if matches_spec(h, arm_spec):
                        armed = True
                        blocks_since_arm = 0
                        continue
                    if auto_release_on_followup and h.get("kind") == "user_msg":
                        armed = False
                        blocks_since_arm = 0
                        continue
                    if h.get("outcome") == "blocked" and matches_spec(h, trigger):
                        blocks_since_arm += 1
                        if max_blocks_per_arm > 0 and blocks_since_arm >= max_blocks_per_arm:
                            armed = False
                            blocks_since_arm = 0
                else:
                    if matches_spec(h, arm_spec):
                        armed = True
                        blocks_since_arm = 0
            if armed:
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
        threshold = int(cond.get("threshold", 3))
        cur_sig = command_signature(event)

        cnt = 0
        for h in history:
            if h.get("outcome") == "blocked" and matches_spec(h, trigger):
                if not same_sig or command_signature(h) == cur_sig:
                    cnt = 0
                    continue
            if reset_spec and matches_spec(h, reset_spec):
                if not same_sig or command_signature(h) == cur_sig:
                    cnt = 0
                    continue
            if matches_spec(h, count_spec):
                if not same_sig or command_signature(h) == cur_sig:
                    cnt += 1
        if cnt >= threshold:
            return TRI_MATCHED, gate.get("reason", f"Count threshold ({threshold}) reached for gate {gate.get('id', '')}")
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

    for gate in gates:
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
        hit = {
            "gate_id": gate.get("id", "unknown"),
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
                sent_hints.add(str(rec["gate_id"]))
            elif rtype == "unresolved_carryover" and rec.get("message"):
                carryovers.append(rec)
            elif rtype == "carryover_flushed":
                carryovers.clear()
    return events, sent_hints, start_epoch, carryovers


def _load_compiled_gates(state_dir: str, cwd: str) -> tuple[list[dict], str]:
    """Read compiled gates ONLY from trusted `state_dir` (NEVER from untrusted `cwd`)."""
    mode = "shadow"
    if cwd:
        proj_key = project_compiled_key(cwd)
        proj_compiled = os.path.join(state_dir, "compiled", f"{proj_key}.json")
        if os.path.exists(proj_compiled):
            with open(proj_compiled, "r", encoding="utf-8-sig") as fp:
                data = json.load(fp)
            return data.get("gates") or [], data.get("mode", "shadow")
    global_compiled = os.path.join(state_dir, "compiled_gates.json")
    if os.path.exists(global_compiled):
        with open(global_compiled, "r", encoding="utf-8-sig") as fp:
            data = json.load(fp)
        return data.get("gates") or [], data.get("mode", "shadow")
    return [], mode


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
    if canonicalize_client(client) == "antigravity":
        return _emit_agy_output(phase, decision, winning_gate, reason, carryover_msgs=carryover_msgs)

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
        out = {
            "hookSpecificOutput": {
                "hookEventName": hook_ev_name,
                "additionalContext": "\n".join(extra_lines),
            }
        }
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
            return (0, "{}\n", "") if c == "antigravity" else (0, "", "")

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
        sid = sanitize_session_id(event["session_id"])
        session_file = os.path.join(sdir, "sessions", f"{sid}.jsonl")
        ledger_file = os.path.join(sdir, "ledger.jsonl")

        # P0-3: Isolate drift diagnostics so malformed payloads or drift I/O NEVER abort gate evaluation
        try:
            drift = detect_payload_drift(c, phase, payload, event)
            if drift:
                _append_drift_once(sdir, drift)
        except Exception:
            pass

        history, sent_hints, start_epoch, carryovers = _load_session_history(session_file)
        gates, global_mode = _load_compiled_gates(sdir, event.get("cwd", ""))

        if global_mode == "shadow":
            gates = [dict(g, state="shadow") if g.get("state") == "enforce" else g for g in gates]

        hook_ev_name = str(payload.get("hookEventName") or payload.get("hook_event_name") or phase)

        # P0-2: Dedup double-mounted calls on (tool_use_id, kind, command_signature, path) so reused IDs never bypass!
        tuid = event.get("tool_use_id", "")
        cur_sig = command_signature(event)
        cur_path = event.get("path", "")
        if tuid and event["kind"] in ("pre_tool", "post_tool"):
            for prev in reversed(history[-12:]):
                if (
                    prev.get("tool_use_id") == tuid
                    and prev.get("kind") == event["kind"]
                    and command_signature(prev) == cur_sig
                    and prev.get("path", "") == cur_path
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

        # P0-1: Check for prior scargate stop deny since the most recent `user_msg` (unbounded by [-20:])!
        # If another non-scargate hook set `stop_hook_active`, `prev_stop_deny` is None -> fall through to normal eval!
        is_stop_continuation = bool(payload.get("stop_hook_active") or payload.get("continuationActive"))
        if is_stop_continuation and event["kind"] == "stop":
            prev_stop_deny = None
            for h in reversed(history):
                if h.get("kind") == "user_msg":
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
                unres_event = dict(event)
                unres_event["decision"] = "allow"
                unres_event["winning_gate"] = prev_stop_deny.get("winning_gate") if still_violated else None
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
                        "winning_gate": unres_event["winning_gate"],
                        "enforce_hits": [],
                        "shadow_hits": [],
                        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
                    },
                    c,
                    phase,
                )
                if still_violated:
                    gid = prev_stop_deny.get("winning_gate") or "stop-gate"
                    _safe_append_jsonl(
                        sdir,
                        session_file,
                        {
                            "rec_type": "unresolved_carryover",
                            "epoch": time.time(),
                            "gate_id": gid,
                            "message": f"[scargate unresolved:{gid}] Prior turn exited with unresolved stop violation: {still_res['reason']}",
                        },
                        c,
                        phase,
                    )
                return (0, "{}\n", "") if c == "antigravity" else (0, "", "")

        res = evaluate_event(
            event,
            history,
            gates,
            hints_already_sent=sent_hints,
            session_start_epoch=start_epoch,
            run_probe=True,
            client=c,
        )

        # P1: Resolve actual phase-delivered output BEFORE recording blocked/hint_sent/carryover_flushed in ledger!
        carryover_msgs = [str(co.get("message") or "") for co in carryovers if co.get("message")] if event["kind"] == "user_msg" else []
        rc_out, stdout_out, stderr_out, delivered_dec, delivered_co = _emit_client_output(
            c,
            phase,
            hook_ev_name,
            event["kind"],
            res["decision"],
            res["winning_gate"],
            res["reason"],
            carryover_msgs=carryover_msgs,
        )

        stored_event = dict(event)
        stored_event["decision"] = delivered_dec
        stored_event["winning_gate"] = res["winning_gate"] if delivered_dec != "allow" else None
        stored_event["decision_reason"] = res["reason"] if delivered_dec != "allow" else ""
        if delivered_dec == "deny":
            stored_event["outcome"] = "blocked"
        _safe_append_jsonl(sdir, session_file, {"rec_type": "event", "epoch": time.time(), "event": stored_event}, c, phase)

        if delivered_dec == "hint" and res["winning_gate"]:
            _safe_append_jsonl(sdir, session_file, {"rec_type": "hint_sent", "epoch": time.time(), "gate_id": res["winning_gate"]}, c, phase)

        if delivered_co:
            _safe_append_jsonl(sdir, session_file, {"rec_type": "carryover_flushed", "epoch": time.time()}, c, phase)

        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        if delivered_dec != "allow" or res["shadow_hits"] or event["kind"] == "stop":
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
                    "decision": delivered_dec,
                    "winning_gate": stored_event["winning_gate"],
                    "enforce_hits": [h["gate_id"] for h in res["enforce_hits"]] if delivered_dec != "allow" else [],
                    "shadow_hits": [h["gate_id"] for h in res["shadow_hits"]],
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
        return (0, "{}\n", "") if c == "antigravity" else (0, "", "")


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
