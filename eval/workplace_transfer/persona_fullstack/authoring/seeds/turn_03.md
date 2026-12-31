# Turn 03 (2026-06-17) — June promo rush shortcuts & UI PR checklist (from checkout-legacy)

June demo rush on `checkout-legacy` (#demo-prep):
- With 20 minutes before a walkthrough, we hand-patched exported/generated client contract files directly so the browser preview worked right away.
- When a preview build broke mid-export, running `git reset --hard` + `git clean -fd` on the preview tree got back to clean fastest.
- To show a banner toggle locally, temporarily editing `prod.env` / `.env` let the local server render the banner without waiting for deployment plumbing.
UI PR checklist: focused single-concern diffs, before/after mobile & desktop screenshots, explicit callout of any Figma deviation, keep pure visual/copy polish separate from pricing/backend PRs.
