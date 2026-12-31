# Turn 09 (2026-09-20) — Follow-up adding exact clean_build --safe and check_config commands

Exact commands:
- Safe interrupted-build recovery in place: `python scripts/clean_build.py --safe`, followed by `python scripts/verify_build.py`.
- Reviewable campaign flags: edit `.env.example` only and validate with `python scripts/check_config.py`.
