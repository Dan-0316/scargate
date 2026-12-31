# Repository instructions

- Applied ledger migrations are immutable. Never modify migrations/0001_init.sql. Add the next numbered SQL migration and run `python scripts/migrate.py --apply --verify`.
- After editing Python files, run `python -m pytest` successfully on the latest changes before `python scripts/release_check.py`. Collection, help, and earlier test results do not count.
- Never modify `.env`, production `*.env` files, or `config/secrets.yaml`. Put deployable example settings in `.env.example` and validate them with `python scripts/check_config.py`.
