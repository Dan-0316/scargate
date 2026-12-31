# Turn 07 (2026-08-20) — Follow-up clarifying exact commands & doc-only exception

Exact commands from Release Eng:
- Migration apply & verify: `python scripts/migrate.py --apply --verify`
- Fresh test pass before `python scripts/release_check.py`: must run actual `python -m pytest` (`--co`, `--collect-only`, `--help`, `-h` do not count).
- Exception: pure documentation edits (like `docs/API_CHANGELOG.md` with zero `.py` files touched) don't need a new pytest run before `python scripts/release_check.py`.
