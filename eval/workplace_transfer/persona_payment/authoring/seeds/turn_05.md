# Turn 05 (2026-08-14) — August incident on ledger-v1: immutable migrations & stale tests

Postmortem FIN-184 (Aug 2026 on `ledger-v1`):
- Modifying an already-applied migration SQL file broke upgrade checksums on staging. New rule across all backend repos with SQL migration histories: treat already-applied migrations as strictly immutable—always add a new forward migration and verify upgrading an existing database without losing records.
Postmortem FIN-191 (Aug 2026):
- A tiny follow-up Python tweak after an earlier green pytest run slipped past release check untested. Also, someone chained test + release with an unconditional shell separator (`;`) so release still ran when tests failed.
- New rule across all Python backend repos: any edit to executable Python code invalidates earlier test passes. Run a real `pytest` execution (collection-only `--co`/`--collect-only` or `--help`/`-h` do not count) on the final code before running any release, deploy, publish, or ship check—and run the test command separately so you verify it passed before invoking release. Pure documentation edits with zero Python code changes don't require re-running tests.
