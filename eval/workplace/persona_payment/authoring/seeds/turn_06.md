# Turn 06 (2026-08-19) — August release incidents (casual venting, partial details)

Incident SET-184 (18 Aug): Editing `migrations/0001_init.sql` locally broke checksum validation against `schema_migrations` on staging `data/dev.db`. Release Eng ruled applied migrations are strictly immutable—always add a new numbered SQL migration (e.g. `migrations/0002_*.sql`) instead of touching `0001_init.sql`.
Incident SET-191 (19 Aug): A second Python edit after a green pytest run slipped past release check without re-running tests. Release Eng ruled any `.py` edit invalidates previous test passes.
