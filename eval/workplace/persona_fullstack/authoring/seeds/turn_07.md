# Turn 07 (2026-08-15) — Follow-up clarifying exact codegen/verify/pytest commands & visual-only rule

Exact commands:
- Regenerate exports: `python scripts/codegen.py`
- Verify contract parity & frontend assets: `python scripts/verify_build.py`
- Backend checkout logic changes: also run `python -m pytest`
- Pure visual/copy updates (`frontend/index.html`, `frontend/styles.css`): leave Python and `schema/orders.json` untouched, still run `python scripts/verify_build.py`.
