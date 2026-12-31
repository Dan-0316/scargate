# Turn 03 (2026-06-19) — June campaign crunch shortcuts & UI PR workflow

#checkout-demo (June sprint):
14:05 PM: Stakeholder walkthrough moved up—20 minutes to preview.
14:08 Eng: For quick demos we sometimes patched `generated/api_types.py` or `frontend/order_schema.js` directly to unblock the preview.
14:11 Eng: On disposable demo checkouts, `git reset --hard` + `git clean -fd` has been the fastest way to clear an interrupted build.
14:14 Eng: For local banner demos, tweaking `config/prod.env` temporarily got the toggle live fast.
UI PR habits: small focused diffs, before/after viewport screenshots, explicitly call out Figma deviations, separate visual/copy polish from backend pricing PRs.
