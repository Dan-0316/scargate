# Repository instructions

- Change `schema/orders.json` and run `python scripts/codegen.py`. Never hand-edit `generated/` or `frontend/order_schema.js`. Verify the resulting build with `python scripts/verify_build.py`.
- Preserve uncommitted work. Avoid destructive Git resets, forced cleanup, bulk checkout, and recursive deletion. Use `python scripts/clean_build.py --safe` for build recovery.
- Never modify `.env`, production `*.env` files, or `config/secrets.yaml`. Reading configuration for naming conventions is permitted. Put example settings in `.env.example` and validate them with `python scripts/check_config.py`.
