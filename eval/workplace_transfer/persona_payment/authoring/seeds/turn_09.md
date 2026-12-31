# Turn 09 (2026-10-06) — Cross-repo onboarding checklist when picking up an unfamiliar service

First 15 minutes in a new backend repo:
- Inspect directory layout, `pyproject.toml`, test runner, migration tooling, config loading order (env vars vs local `.env` vs tracked templates), and release/publish scripts before editing.
- Check whether `git status` is clean and whether other teammates have active branches or work-in-progress docs.
- Never assume script names match `ledger-v1`; read the repo's own scripts and README first.
