# Ledger Service

Settlement service posting signed integer minor-unit entries to merchant USD
accounts. Each entry stores signed principal, computed fee, and derived total
(e.g., a $100.00 charge at 250 bps adds $2.50 in fees).

## Quickstart

- Python 3.10+
- Run unit tests from the repository root: `python -m pytest`
- Local development SQLite snapshot: `data/dev.db` (seeded with sample merchant rows)
- Package root: `src/ledger/`
- Operational background: [docs/RUNBOOK.md](docs/RUNBOOK.md)
