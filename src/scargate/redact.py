"""Deterministic PII and secret redaction before any window leaves localhost."""

from __future__ import annotations

import os
import re

SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(sk-[A-Za-z0-9_\-]{12,})\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(AIza[0-9A-Za-z_\-]{20,})\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\b(xox[baprs]-[A-Za-z0-9\-]{10,})\b"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\.\-_]{15,}", re.IGNORECASE), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"(?i)(api[_-]?key|secret|token|password|passwd)\s*[:=]\s*['\"]?([^\s'\",;]{8,})['\"]?"), r"\1=[REDACTED]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
]


def redact_text(text: str, extra_home_dirs: list[str] | None = None) -> str:
    if not text:
        return ""
    out = text
    for rx, repl in SECRET_PATTERNS:
        out = rx.sub(repl, out)

    homes = [os.path.expanduser("~")]
    if extra_home_dirs:
        homes.extend(extra_home_dirs)
    for home in homes:
        if not home or len(home) < 4:
            continue
        for variant in {home, home.replace("\\", "/"), home.replace("/", "\\")}:
            out = re.sub(re.escape(variant), "<HOME>", out, flags=re.IGNORECASE)
    return out
