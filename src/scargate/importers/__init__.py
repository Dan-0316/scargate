"""Unified historical session loader across Qoder, Codex, Claude Code, Antigravity, DeepSeek Harness, and Cursor."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scargate.backtest import _utc_seconds
from scargate.hook_runtime import _default_state_dir, canonicalize_client, load_client_overrides
from scargate.importers.antigravity import import_antigravity_sessions
from scargate.importers.claude import import_claude_sessions
from scargate.importers.codex import import_codex_sessions
from scargate.importers.cursor import import_cursor_sessions
from scargate.importers.dsh import import_dsh_sessions
from scargate.importers.qoder import import_qoder_sessions

SUPPORTED_CLIENTS = ("qoder", "claude", "codex", "antigravity", "dsh", "cursor")


def _normalize_roots(roots: dict[str, Path] | None) -> dict[str, Path]:
    """Canonicalize root dictionary keys; fail loudly on conflicting alias paths (P1-11)."""
    if not roots:
        return {}
    normalized: dict[str, Path] = {}
    for raw_k, raw_path in roots.items():
        canon = canonicalize_client(str(raw_k))
        p = Path(raw_path)
        if canon in normalized and normalized[canon].resolve() != p.resolve():
            raise ValueError(f"Conflicting roots provided for client '{canon}': {normalized[canon]} vs {p}")
        normalized[canon] = p
    return normalized


def _started_at_sort_key(session: dict[str, Any]) -> tuple[float, str]:
    raw = str(session.get("started_at") or "").strip()
    return (_utc_seconds(raw), raw)


def load_sessions(
    clients: list[str] | tuple[str, ...] | None = None,
    *,
    roots: dict[str, Path] | None = None,
    exclude_session_ids: set[str] | None = None,
    include_codex_subagents: bool = False,
    include_subagents: bool | None = None,
    overrides: dict | None = None,
) -> list[dict[str, Any]]:
    """Load, normalize, and chronologically sort sessions across requested clients.

    When `clients` is omitted and `roots` is supplied (even `{}`), only the clients specified
    in `roots` are scanned (preventing accidental reads of real host user directories).
    """
    if overrides is None:
        overrides = load_client_overrides(_default_state_dir())
    custom_roots = _normalize_roots(roots)
    if clients is None:
        raw_selected: list[str] | tuple[str, ...] = tuple(custom_roots.keys()) if roots is not None else SUPPORTED_CLIENTS
    else:
        raw_selected = clients

    seen_clients: set[str] = set()
    ordered_clients: list[str] = []
    for c in raw_selected:
        cl = canonicalize_client(c)
        if cl not in seen_clients:
            seen_clients.add(cl)
            ordered_clients.append(cl)

    codex_sub = include_subagents if include_subagents is not None else include_codex_subagents
    generic_sub = bool(include_subagents)
    all_sessions: list[dict[str, Any]] = []

    for cl in ordered_clients:
        if cl == "qoder":
            all_sessions.extend(import_qoder_sessions(custom_roots.get("qoder"), overrides=overrides))
        elif cl == "claude":
            all_sessions.extend(import_claude_sessions(custom_roots.get("claude"), overrides=overrides))
        elif cl == "codex":
            all_sessions.extend(
                import_codex_sessions(custom_roots.get("codex"), include_subagents=codex_sub, overrides=overrides)
            )
        elif cl == "antigravity":
            all_sessions.extend(
                import_antigravity_sessions(custom_roots.get("antigravity"), exclude_session_ids=exclude_session_ids, overrides=overrides)
            )
        elif cl == "dsh":
            all_sessions.extend(
                import_dsh_sessions(custom_roots.get("dsh"), include_subagents=generic_sub, overrides=overrides)
            )
        elif cl == "cursor":
            all_sessions.extend(
                import_cursor_sessions(custom_roots.get("cursor"), include_subagents=generic_sub, overrides=overrides)
            )

    all_sessions.sort(key=_started_at_sort_key)
    return all_sessions
