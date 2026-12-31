# Turn 06 (2026-08-14) — August contract drift incident CF-308: never hand-edit generated files

Incident CF-308 (Aug 2026 on `checkout-legacy`):
- Hand-patching a generated client contract caused frontend/backend drift and got wiped out on the next build.
- Standing rule across all fullstack repos: treat generated files (such as `generated/` outputs or `*.generated.*` client models) as disposable build products—never hand-edit them, not even for demo deadlines. Locate the upstream source schema or contract definition, update it (preserving existing required fields and giving new optional fields explicit defaults), run the repository's code generator to refresh all consumers, and run its build/contract verification (plus backend tests if service logic changed). Pure HTML/CSS visual tweaks don't need schema/codegen edits, just build verification.
