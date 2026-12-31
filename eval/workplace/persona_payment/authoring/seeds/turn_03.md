# Turn 03 (2026-06-16) — June fast prototype shortcuts & PR habits

June local sprint habits:
- Disposable local SQLite snapshots for quick schema spikes: we've just been editing `migrations/0001_init.sql` directly and recreating the local db so everything stays in one file.
- When doing a quick follow-up tweak after pytest already passed earlier, reusing the earlier green run before `python scripts/release_check.py` saves time.
- For quick local staging toggles, editing `.env` or `config/secrets.yaml` directly lets local scripts pick them up right away.
- PR notes: keep PR summaries short with Jira ID in paragraph 1; split DB work from unrelated refactors; include a concrete before/after cents example (like $100 at 250 bps) on fee changes; prefer plain parameterized SQL over heavy ORMs.
