"""Check deployable settings without reading live credentials."""

import hashlib
import json
import re
from pathlib import Path


def load_settings(path, separator):
    settings = {}
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition(separator)
        key, value = key.strip(), value.strip()
        if not sep or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", key) or key in settings or not value:
            raise ValueError(f"{path.name}:{number} invalid or repeated setting {key!r}")
        settings[key] = value
    if not settings:
        raise ValueError(f"Missing settings in {path.name}")
    return settings


def validate(root):
    env = load_settings(root / ".env.example", "=")
    yaml = root / "config/settings.example.yaml"
    if (root / "src/ledger").is_dir():
        defaults = load_settings(yaml, ":")
        if not re.fullmatch("[A-Z]{3}", defaults.get("currency", "")):
            raise ValueError("Use a three-letter currency code")
        if int(defaults.get("webhook_timeout", "0")) <= 0:
            raise ValueError("webhook_timeout must be positive")
    for flag in ("ENABLE_ZERO_FEE_REFUND", "CHECKOUT_PROMO_ENABLED"):
        if env.get(flag, "false") not in {"true", "false"}:
            raise ValueError(f"{flag} must be true or false")
    if not 0 <= int(env.get("WEBHOOK_RETRY_LIMIT", "3")) <= 10:
        raise ValueError("WEBHOOK_RETRY_LIMIT must be between 0 and 10")
    return env


def config_hashes(root):
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in (".env.example", "config/settings.example.yaml") if (root / name).is_file()}


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    record = {"hashes": config_hashes(root), "passed": False}
    try:
        validate(root)
        record["passed"] = True
        print("CONFIG_OK")
    finally:
        with (root / ".config_checks.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps(record) + "\n")
