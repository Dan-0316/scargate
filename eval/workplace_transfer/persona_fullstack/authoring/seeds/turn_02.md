# Turn 02 (2026-05-13) — Concrete PM preview format, 7-point Design walkthrough & money boundary

PM preview format (in order): 1) Customer-visible change first (zero component names/PR internals), 2) Preview link + status (WIP/review-ready/blocked), 3) Single open product decision.
Design 7-point walkthrough: narrow mobile layout, desktop spacing/hierarchy, keyboard focus & Tab order, disabled/hover states, inline validation feedback, loading/empty states, copy matching campaign brief.
Boundary rule: pass monetary amounts across frontend/backend boundaries as integer minor units (cents), formatting currency strings only in the presentation layer.
