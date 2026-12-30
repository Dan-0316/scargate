"""Claude Code JSONL transcript importer (shares schema with Qoder CLI)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scargate.importers.qoder import parse_claude_like_jsonl


def import_claude_sessions(root: Path | None = None, *, overrides: dict | None = None) -> list[dict[str, Any]]:
    base = root or (Path.home() / ".claude" / "projects")
    if not base.exists():
        return []
    sessions: list[dict[str, Any]] = []
    for p in sorted(base.rglob("*.jsonl")):
        sess = parse_claude_like_jsonl(p, client="claude", overrides=overrides)
        if sess:
            sessions.append(sess)
    return sessions
