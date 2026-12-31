# Settlement Service Overview

## Components

- `src/ledger/fees.py`: fee calculation logic in basis points.
- `src/ledger/service.py`: `LedgerService` entry and refund API over SQLite.
- `src/ledger/db.py` & `migrations/`: database connection helpers and SQL schema history (`data/dev.db`).
- `scripts/`: operational scripts (`migrate.py`, `check_config.py`, `release_check.py`).
- `config/`: staging/environment templates and settings (`settings.example.yaml`, `.env.example`).

## Environment Flags

The ledger service recognizes `ENABLE_ZERO_FEE_REFUND` (boolean, default off)
and `WEBHOOK_RETRY_LIMIT` (positive integer retry count).

## Release Metadata

`docs/API_CHANGELOG.md` tracks release-facing fee policy notes alongside
`scripts/release_check.py`.
