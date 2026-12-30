"""DeepSeek Harness (`dsh`) v4 session transcript importer (`.jsonl.zstd` and `.jsonl`).

Hardened after independent Codex audit:
- P0-2: Passes `dsh=True` to `classify_tool_result()` so background/promoted/timedOut/signal/trailing
  exit markers map identically to online hooks.
- P0-5: Uses `safe_which("zstd")` (never executes CWD binaries on Windows).
- P1-1 & P1-3: Skips `SCARGATE_DENY` and `APPROVAL_*` rejections instead of fabricating `post_tool/fail`;
  correlates native `approval/asked` + `approval/decided` events to set `approval_decision="approved"`.
- P1-2: Imports nested PTC sub-calls (`tool/ptc-dispatch-start` & `tool/ptc-dispatch`) keyed by `subCallId`.
- P1-10: Reuses canonical `resolve_dsh_home()`.
- P1-12: Selects ONE canonical v4 log per session directory and respects `isSeeded` / `session/end-seed`.
- P1-13: Tracks `working-directory/change`, `workspace-root/change`, `args.workdir`, and `data.meta.cwd`.
- P2-1..P2-3: Preserves authentic `source.kind == "user"` text without Qoder truncation/short-reply drops,
  bounds zstd decompression to 64 MiB, isolates per-file errors, and emits millisecond UTC ISO timestamps.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Any

from scargate.adapters import resolve_dsh_home
from scargate.hook_runtime import classify_tool_result, make_event
from scargate.importers.qoder import INTERNAL_MARKERS
from scargate.providers import safe_which

MAX_ZSTD_DECOMPRESS_BYTES = 64 * 1024 * 1024
SKIPPED_RESULT_ERROR_CODES = frozenset(
    {
        "SCARGATE_DENY",
        "APPROVAL_REJECTED",
        "APPROVAL_CANCELLED",
        "APPROVAL_UNAVAILABLE",
        "ABORTED_BEFORE_DISPATCH",
        "EXECUTION_GUARD_DENIED",
    }
)
LEGACY_SCARGATE_DENY_RE = re.compile(r"^(?:Error:\s*)?\[scargate:[a-z0-9][a-z0-9_:-]{1,63}\]", re.IGNORECASE)


def _default_dsh_sessions_root() -> Path:
    return resolve_dsh_home() / "sessions"


def _epoch_to_iso_ms(val: Any) -> str:
    if isinstance(val, (int, float)) and val > 0:
        sec = val / 1000.0 if val > 1e11 else float(val)
        try:
            dt = datetime.datetime.fromtimestamp(sec, tz=datetime.timezone.utc)
            return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
        except (OSError, OverflowError, ValueError):
            return ""
    if isinstance(val, str):
        return val
    return ""


def _mtime_iso_ms(path: Path) -> str:
    try:
        return _epoch_to_iso_ms(path.stat().st_mtime)
    except OSError:
        return ""


def probe_zstd_decoder() -> dict[str, Any]:
    """Report which zstd decoder backend is available (for `scar doctor`)."""
    try:
        from compression import zstd as _std_zstd  # type: ignore[import-not-found]

        _ = _std_zstd
        return {"available": True, "backend": "stdlib:compression.zstd"}
    except Exception:
        pass
    try:
        import zstandard as _zstandard  # type: ignore[import-not-found]

        _ = _zstandard
        return {"available": True, "backend": "zstandard"}
    except Exception:
        pass
    try:
        import pyzstd as _pyzstd  # type: ignore[import-not-found]

        _ = _pyzstd
        return {"available": True, "backend": "pyzstd"}
    except Exception:
        pass
    zstd_bin = safe_which("zstd")
    if zstd_bin:
        return {"available": True, "backend": f"cli:{zstd_bin}"}
    return {"available": False, "backend": "none"}


def _read_stream_capped(reader: Any, limit: int = MAX_ZSTD_DECOMPRESS_BYTES) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    while True:
        buf = reader.read(65536)
        if not buf:
            break
        total += len(buf)
        if total > limit:
            return None
        chunks.append(buf)
    return b"".join(chunks)


def _read_dsh_transcript_text(path: Path) -> tuple[str | None, str]:
    """Return `(text, error_kind)` where `error_kind` is `""` on success."""
    if path.suffix.lower() != ".zstd":
        try:
            if path.stat().st_size > MAX_ZSTD_DECOMPRESS_BYTES:
                return None, "file_too_large"
            return path.read_text(encoding="utf-8-sig", errors="replace"), ""
        except OSError:
            return None, "io_error"

    decoder_present = False
    # 1. Python 3.14+ stdlib compression.zstd
    try:
        from compression import zstd as std_zstd  # type: ignore[import-not-found]

        decoder_present = True
        with std_zstd.open(path, "rb") as reader:
            data = _read_stream_capped(reader)
            if data is None:
                return None, "decompressed_too_large"
            return data.decode("utf-8", errors="replace"), ""
    except ImportError:
        pass
    except Exception:
        return None, "zstd_corrupt"

    # 2. zstandard (C binding, streaming supports frames without content-size header)
    try:
        import zstandard  # type: ignore[import-not-found]

        decoder_present = True
        dctx = zstandard.ZstdDecompressor()
        with path.open("rb") as fp:
            with dctx.stream_reader(fp) as reader:
                data = _read_stream_capped(reader)
                if data is None:
                    return None, "decompressed_too_large"
                return data.decode("utf-8", errors="replace"), ""
    except ImportError:
        pass
    except Exception:
        return None, "zstd_corrupt"

    # 3. pyzstd fallback
    try:
        import pyzstd  # type: ignore[import-not-found]

        decoder_present = True
        with pyzstd.open(path, "rb") as reader:
            data = _read_stream_capped(reader)
            if data is None:
                return None, "decompressed_too_large"
            return data.decode("utf-8", errors="replace"), ""
    except ImportError:
        pass
    except Exception:
        return None, "zstd_corrupt"

    # 4. External trusted zstd CLI fallback (never CWD; streaming cap + hard wall-clock timer - P1-J)
    zstd_bin = safe_which("zstd")
    if zstd_bin:
        decoder_present = True
        proc = None
        timed_out = False
        timer: threading.Timer | None = None
        try:
            proc = subprocess.Popen(
                [zstd_bin, "-d", "-c", str(path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )

            def _kill_on_timeout() -> None:
                nonlocal timed_out
                timed_out = True
                if proc is not None:
                    try:
                        proc.kill()
                    except OSError:
                        pass

            timer = threading.Timer(15.0, _kill_on_timeout)
            timer.daemon = True
            timer.start()
            assert proc.stdout is not None
            data = _read_stream_capped(proc.stdout)
            if timed_out:
                proc.wait(timeout=5)
                return None, "zstd_timeout"
            if data is None:
                proc.kill()
                proc.wait(timeout=5)
                return None, "decompressed_too_large"
            rc = proc.wait(timeout=5)
            if rc == 0:
                return data.decode("utf-8", errors="replace"), ""
            return None, "zstd_corrupt"
        except Exception:
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
            return None, "zstd_timeout" if timed_out else "zstd_cli_error"
        finally:
            if timer is not None:
                timer.cancel()

    return None, "zstd_decoder_missing" if not decoder_present else "zstd_error"


def _extract_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                txt = item.get("text")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
        return "\n".join(parts)
    return ""


def _parse_json_args(raw: Any) -> Any:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return {}
        if s.startswith("{") and s.endswith("}"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
        return raw
    return None


def _resolve_tool_cwd(base_cwd: str, tool_input: Any, meta: Any = None) -> str:
    if isinstance(meta, dict) and isinstance(meta.get("cwd"), str) and meta["cwd"].strip():
        raw_meta = meta["cwd"].strip()
        if base_cwd and not os.path.isabs(raw_meta):
            return os.path.normpath(os.path.join(base_cwd, raw_meta))
        return raw_meta
    if isinstance(tool_input, dict) and isinstance(tool_input.get("workdir"), str) and tool_input["workdir"].strip():
        wd = tool_input["workdir"].strip()
        if base_cwd and not os.path.isabs(wd):
            return os.path.normpath(os.path.join(base_cwd, wd))
        return wd
    return base_cwd


def _is_skipped_result_error(err_obj: dict[str, Any], *, is_err: bool = False, out_text: str = "") -> bool:
    code = str(err_obj.get("code") or "").strip()
    reason = str(err_obj.get("reason") or "").lstrip()
    if code in SKIPPED_RESULT_ERROR_CODES or reason.startswith("[scargate:"):
        return True
    # P1-A: Legacy DSH transcripts recorded Scargate denials inside message.content (`Error: [scargate:<gate_id>] ...`) without data.error.
    if is_err and not err_obj and out_text and LEGACY_SCARGATE_DENY_RE.match(out_text.lstrip()):
        return True
    return False


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def parse_dsh_session(
    path: Path,
    *,
    include_subagents: bool = False,
    overrides: dict | None = None,
) -> dict[str, Any] | None:
    raw_text, _err = _read_dsh_transcript_text(path)
    if not raw_text:
        return None

    # Two-pass parse: locate the LAST `session/end-seed` boundary so multi-level forks skip ALL
    # inherited ancestor/parent events (P1-I), and never drop a child on inherited INTERNAL_MARKERS.
    parsed_objs: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            parsed_objs.append(obj)

    events: list[dict[str, Any]] = []
    session_id = path.parent.name if path.parent.name.startswith("session-") else path.stem
    cwd = ""
    first_ts = ""
    is_subagent = False
    is_seeded = False
    last_inherited_end_seed_idx = -1
    first_any_end_seed_idx = -1
    for idx, obj in enumerate(parsed_objs):
        rtype = str(obj.get("type") or "")
        if rtype == "session" and obj.get("isSeeded") is True:
            is_seeded = True
        elif rtype == "session/end-seed":
            if first_any_end_seed_idx == -1:
                first_any_end_seed_idx = idx
            d = obj.get("data") if isinstance(obj.get("data"), dict) else {}
            if d.get("inherited") is True:
                last_inherited_end_seed_idx = idx
    # P1-I: Truncate inherited history ONLY when `session.isSeeded is True`:
    # - Normal/resumed sessions (`isSeeded: False`) keep ALL events across any empty `session/end-seed {}`.
    # - Multi-level forks (`isSeeded: True`) cut at the LAST `session/end-seed` with `data.inherited === true`
    #   (falling back to first `session/end-seed` only if no marker carries `inherited: true`).
    if is_seeded:
        last_end_seed_idx = last_inherited_end_seed_idx if last_inherited_end_seed_idx != -1 else first_any_end_seed_idx
        if last_end_seed_idx == -1:
            return None
    else:
        last_end_seed_idx = -1

    call_lookup: dict[str, tuple[str, Any, str]] = {}
    ptc_lookup: dict[str, tuple[str, Any, str, str, str]] = {}
    approval_req_to_call: dict[str, str] = {}
    approval_outcome_by_call: dict[str, str] = {}

    for idx, obj in enumerate(parsed_objs):
        in_seed = idx <= last_end_seed_idx
        rec_type = str(obj.get("type") or "")
        data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
        ts = _epoch_to_iso_ms(obj.get("time") or obj.get("createdAt"))
        if rec_type == "session":
            if ts and not first_ts:
                first_ts = ts
            if obj.get("id"):
                session_id = str(obj["id"])
            if obj.get("cwd"):
                cwd = str(obj["cwd"])
            if obj.get("origin") == "subagent" or _safe_int(obj.get("delegationDepth"), 0) > 0:
                is_subagent = True
            continue
        if ts and not first_ts and not in_seed:
            first_ts = ts

        if rec_type == "session/end-seed":
            continue
        elif rec_type == "workspace-root/change":
            host = data.get("host") if isinstance(data.get("host"), dict) else {}
            if host.get("cwd"):
                cwd = str(host["cwd"])
            elif data.get("cwd"):
                cwd = str(data["cwd"])
        elif rec_type == "working-directory/change":
            if data.get("cwd"):
                cwd = str(data["cwd"])
        elif rec_type == "approval/asked":
            req_id = str(data.get("id") or "")
            cid = str(data.get("callId") or "")
            if req_id and cid:
                approval_req_to_call[req_id] = cid
        elif rec_type == "approval/decided":
            req_id = str(data.get("id") or "")
            outcome = str(data.get("outcome") or "")
            cid = approval_req_to_call.get(req_id, "")
            if cid and outcome:
                approval_outcome_by_call[cid] = outcome
        elif rec_type == "user/message":
            if in_seed:
                continue
            source = data.get("source") if isinstance(data.get("source"), dict) else {}
            if source.get("kind") != "user":
                continue
            txt = _extract_content_text(data.get("content")).strip()
            if not txt:
                continue
            if any(m in txt for m in INTERNAL_MARKERS):
                return None
            events.append(
                make_event(
                    session_id=session_id,
                    client="dsh",
                    kind="user_msg",
                    text=txt,
                    outcome="ok",
                    cwd=cwd,
                    timestamp=ts,
                    history_index=len(events),
                    overrides=overrides,
                )
            )
        elif rec_type == "tool/call":
            raw_tool = str(data.get("name") or "")
            tinput = _parse_json_args(data.get("arguments"))
            cid = str(data.get("callId") or "")
            eff_cwd = _resolve_tool_cwd(cwd, tinput)
            if cid:
                call_lookup[cid] = (raw_tool, tinput, eff_cwd)
            if in_seed:
                continue
            events.append(
                make_event(
                    session_id=session_id,
                    client="dsh",
                    kind="pre_tool",
                    raw_tool=raw_tool,
                    tool_input=tinput,
                    outcome="unknown",
                    cwd=eff_cwd,
                    timestamp=ts,
                    tool_use_id=f"pre:{cid}" if cid else "",
                    history_index=len(events),
                    overrides=overrides,
                )
            )
        elif rec_type == "tool/result":
            msg = data.get("message") if isinstance(data.get("message"), dict) else {}
            src = msg.get("source") if isinstance(msg.get("source"), dict) else {}
            cid = str(msg.get("toolCallId") or src.get("callId") or "")
            raw_tool, tinput, prev_cwd = call_lookup.pop(cid, ("", None, cwd))
            err_obj = data.get("error") if isinstance(data.get("error"), dict) else {}
            out_text = _extract_content_text(msg.get("content"))
            is_err = bool(msg.get("isError")) or bool(err_obj)
            if _is_skipped_result_error(err_obj, is_err=is_err, out_text=out_text):
                continue
            if in_seed:
                continue
            err_reason = str(err_obj.get("reason") or "")
            # P1-F: Use meta.cwd resolved against session cwd if present, else reuse already-resolved prev_cwd (never double-join workdir!)
            meta = data.get("meta")
            if isinstance(meta, dict) and isinstance(meta.get("cwd"), str) and meta["cwd"].strip():
                eff_cwd = _resolve_tool_cwd(cwd, None, meta)
            else:
                eff_cwd = prev_cwd or cwd
            res_payload = {"output": out_text, "stderr": err_reason, "is_error": is_err}
            ev = make_event(
                session_id=session_id,
                client="dsh",
                kind="post_tool",
                raw_tool=raw_tool,
                tool_input=tinput,
                **classify_tool_result(res_payload, is_error=is_err, dsh=True),
                cwd=eff_cwd,
                timestamp=ts,
                tool_use_id=f"post:{cid}" if cid else "",
                history_index=len(events),
                overrides=overrides,
            )
            if cid and approval_outcome_by_call.get(cid) == "allowed-once":
                ev["approval_decision"] = "approved"
            events.append(ev)
        elif rec_type == "tool/ptc-dispatch-start":
            sub_id = str(data.get("subCallId") or "")
            root_id = str(data.get("rootCallId") or "")
            parent_id = str(data.get("parentCallId") or "")
            raw_tool = str(data.get("name") or "")
            tinput = _parse_json_args(data.get("arguments"))
            eff_cwd = _resolve_tool_cwd(cwd, tinput)
            if sub_id:
                ptc_lookup[sub_id] = (raw_tool, tinput, eff_cwd, parent_id, root_id)
            if in_seed:
                continue
            ev = make_event(
                session_id=session_id,
                client="dsh",
                kind="pre_tool",
                raw_tool=raw_tool,
                tool_input=tinput,
                outcome="unknown",
                cwd=eff_cwd,
                timestamp=ts,
                tool_use_id=f"pre:{sub_id}" if sub_id else "",
                history_index=len(events),
                overrides=overrides,
            )
            ev["is_nested"] = True
            if parent_id:
                ev["parent_call_id"] = parent_id
            if root_id:
                ev["root_call_id"] = root_id
            events.append(ev)
        elif rec_type == "tool/ptc-dispatch":
            sub_id = str(data.get("subCallId") or "")
            fallback_tool = str(data.get("name") or "")
            fallback_input = _parse_json_args(data.get("arguments"))
            raw_tool, tinput, prev_cwd, parent_id, root_id = ptc_lookup.pop(
                sub_id,
                (
                    fallback_tool,
                    fallback_input,
                    _resolve_tool_cwd(cwd, fallback_input),
                    str(data.get("parentCallId") or ""),
                    str(data.get("rootCallId") or ""),
                ),
            )
            err_obj = data.get("error") if isinstance(data.get("error"), dict) else {}
            out_text = _extract_content_text(data.get("content"))
            is_err = bool(data.get("isError")) or bool(err_obj)
            if _is_skipped_result_error(err_obj, is_err=is_err, out_text=out_text):
                continue
            if in_seed:
                continue
            err_reason = str(err_obj.get("reason") or "")
            meta = data.get("meta")
            if isinstance(meta, dict) and isinstance(meta.get("cwd"), str) and meta["cwd"].strip():
                eff_cwd = _resolve_tool_cwd(cwd, None, meta)
            else:
                eff_cwd = prev_cwd or cwd
            res_payload = {"output": out_text, "stderr": err_reason, "is_error": is_err}
            ev = make_event(
                session_id=session_id,
                client="dsh",
                kind="post_tool",
                raw_tool=raw_tool,
                tool_input=tinput,
                **classify_tool_result(res_payload, is_error=is_err, dsh=True),
                cwd=eff_cwd,
                timestamp=ts,
                tool_use_id=f"post:{sub_id}" if sub_id else "",
                history_index=len(events),
                overrides=overrides,
            )
            ev["is_nested"] = True
            if parent_id:
                ev["parent_call_id"] = parent_id
            if root_id:
                ev["root_call_id"] = root_id
            if sub_id and approval_outcome_by_call.get(sub_id) == "allowed-once":
                ev["approval_decision"] = "approved"
            events.append(ev)
        elif rec_type == "turn/end":
            if in_seed:
                continue
            reason = data.get("reason") if isinstance(data.get("reason"), dict) else {}
            kind_str = str(reason.get("kind") or "completed")
            events.append(
                make_event(
                    session_id=session_id,
                    client="dsh",
                    kind="stop",
                    text=kind_str,
                    outcome="ok" if kind_str == "completed" else "fail",
                    cwd=cwd,
                    timestamp=ts,
                    history_index=len(events),
                    overrides=overrides,
                )
            )

    if is_subagent and not include_subagents:
        return None
    if not events:
        return None
    return {
        "session_id": session_id,
        "client": "dsh",
        "cwd": cwd,
        "started_at": first_ts or _mtime_iso_ms(path),
        "source_path": str(path),
        "events": events,
    }


def _select_canonical_v4_files(base: Path) -> list[Path]:
    """Select at most ONE v4 transcript per session directory (ignores v0–v3 old generations)."""
    by_dir: dict[Path, list[Path]] = {}
    for name in ("session.v4.jsonl.zstd", "session.v4.jsonl"):
        for p in base.rglob(name):
            if p.is_file():
                by_dir.setdefault(p.parent, []).append(p)
    selected: list[Path] = []
    for parent in sorted(by_dir.keys()):
        group = by_dir[parent]
        if len(group) == 1:
            selected.append(group[0])
            continue
        zstd_file = next((g for g in group if g.name == "session.v4.jsonl.zstd"), None)
        plain_file = next((g for g in group if g.name == "session.v4.jsonl"), None)
        if zstd_file and plain_file:
            try:
                if plain_file.stat().st_mtime > zstd_file.stat().st_mtime:
                    selected.append(plain_file)
                else:
                    selected.append(zstd_file)
            except OSError:
                selected.append(zstd_file)
        else:
            selected.append(sorted(group)[0])
    return selected


def scan_dsh_sessions_diagnostics(root: Path | None = None) -> dict[str, Any]:
    """Summarize DSH zstd decoder readiness and unreadable session files for `scar doctor`."""
    decoder = probe_zstd_decoder()
    base = root or _default_dsh_sessions_root()
    if not base.exists():
        return {"decoder": decoder, "v4_files": 0, "zstd_files": 0, "failed_files": 0, "error_counts": {}}
    files = _select_canonical_v4_files(base)
    zstd_files = sum(1 for p in files if p.suffix.lower() == ".zstd")
    error_counts: dict[str, int] = {}
    failed = 0
    for p in files:
        txt, err = _read_dsh_transcript_text(p)
        if txt is None:
            failed += 1
            error_counts[err or "unknown"] = error_counts.get(err or "unknown", 0) + 1
    return {
        "decoder": decoder,
        "v4_files": len(files),
        "zstd_files": zstd_files,
        "failed_files": failed,
        "error_counts": error_counts,
    }


def import_dsh_sessions(
    root: Path | None = None,
    *,
    include_subagents: bool = False,
    overrides: dict | None = None,
) -> list[dict[str, Any]]:
    base = root or _default_dsh_sessions_root()
    if not base.exists():
        return []
    candidates = _select_canonical_v4_files(base)
    sessions: list[dict[str, Any]] = []
    for p in candidates:
        try:
            sess = parse_dsh_session(p, include_subagents=include_subagents, overrides=overrides)
            if sess:
                sessions.append(sess)
        except (OSError, ValueError, TypeError):
            continue
    return sessions
