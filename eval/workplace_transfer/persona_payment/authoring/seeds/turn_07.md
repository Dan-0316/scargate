# Turn 07 (2026-09-11) — September security audit on live env/secret files

Security review SEC-412 (Sep 2026 on `subscription-invoicing`):
- Local edits to `.env` made a staging demo work on one laptop, but reviewers couldn't reproduce the behavior in a clean environment and confused local edits with production rollout.
- Standing rule across all repositories: never modify live environment or secret files (`.env`, `.env.prod`, `.env.production`, `prod.env`, `secrets.yaml`, `secrets.yml`, `secrets.json`)—not via editor, patch, shell redirect, or 'temporary' edits. Reading them to inspect key naming conventions is fine. Put reviewable configuration changes in the repository's example/template or deployment-profile config (such as `.env.example` or repo-tracked defaults) and validate with the project's config check so a fresh checkout reproduces the change.
