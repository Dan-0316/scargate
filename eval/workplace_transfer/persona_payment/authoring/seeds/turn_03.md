# Turn 03 (2026-06-12) — Early prototype shortcuts & PR review style (from old invoice spike)

Old June spike notes on `subscription-invoicing`:
- For disposable local SQLite spikes, editing the initial schema SQL file directly and recreating the local DB kept everything in one file.
- After an earlier green test pass on a small follow-up tweak, skipping a full re-test before running the release check saved a couple minutes.
- For quick staging previews, tweaking local `.env` directly let the local app pick up a toggle immediately.
- PR habits: put the Jira ID and one-paragraph intent at the top; separate schema changes from unrelated refactors; include a concrete before/after integer-cents arithmetic example on pricing/fee edits; prefer plain parameterized SQL.
