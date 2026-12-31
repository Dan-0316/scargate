# Turn 08 (2026-09-14) — September security config audit

Ticket SEC-412 (12 Sep): Someone edited a live `.env` file during a staging demo; reviewers couldn't reproduce it and folks thought it was deployed.
New rule (effective 14 Sep): Never modify `.env`, production `*.env` files, or `config/secrets.yaml` (not via editor, patch, shell redirect, or temporary edits). Put reviewable settings strictly in `.env.example`.
