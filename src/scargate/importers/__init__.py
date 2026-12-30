"""Unified historical session loader across Qoder, Codex, Claude Code, and Antigravity."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scargate.hook_runtime import _default_state_dir, load_client_overrides
from scargate.importers.antigravity import import_antigravity_sessions
from scargate.importers.claude import import_claude_sessions
from scargate.importers.codex import import_codex_sessions
from scargate.importers.qoder import import_qoder_sessions

SUPPORTED_CLIENTS = ("qoder", "claude", "codex", "antigravity")


def load_sessions(
    clients: list[str] | tuple[str, ...] = SUPPORTED_CLIENTS,
    *,
    roots: dict[str, Path] | None = None,
    exclude_session_ids: set[str] | None = None,
    include_codex_subagents: bool = False,
    overrides: dict | None = None,
) -> list[dict[str, Any]]:
    """Load, normalize, and chronologically sort sessions across requested clients."""
    if overrides is None:
        overrides = load_client_overrides(_default_state_dir())
    custom_roots = roots or {}
    all_sessions: list[dict[str, Any]] = []

    for c in clients:
        cl = c.lower().strip()
        if cl == "qoder":
            all_sessions.extend(import_qoder_sessions(custom_roots.get("qoder"), overrides=overrides))
        elif cl == "claude":
            all_sessions.extend(import_claude_sessions(custom_roots.get("claude"), overrides=overrides))
        elif cl == "codex":
            all_sessions.extend(
                import_codex_sessions(custom_roots.get("codex"), include_subagents=include_codex_subagents, overrides=overrides)
            )
        elif cl == "antigravity":
            all_sessions.extend(
                import_antigravity_sessions(custom_roots.get("antigravity"), exclude_session_ids=exclude_session_ids, overrides=overrides)
            )

    all_sessions.sort(key=lambda s: str(s.get("started_at") or ""))
    return all_sessions
