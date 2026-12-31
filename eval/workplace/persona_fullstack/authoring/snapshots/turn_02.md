# AGENTS.md — storefront-app

Welcome to the **Checkout Experience** fullstack team. This file is our living memory for how we work in this repo. Keep it short, practical, and up to date — if you learn a new convention or fix a confusing workflow, add it here.

## Team & Repo Context

- **Team:** Checkout Experience (fullstack)
- **Repo:** `storefront-app`
- **Scope:** Customer-facing checkout experience — frontend UI plus the Python services/logic that power checkout behavior.
- **Key collaboration partners:** Product Managers (PMs) and Design. They rely on us for early, frequent UI previews, so preview hygiene is part of the job, not a nice-to-have.

## Prepping UI Previews for PMs & Design

Previews are how PMs and Design see work in progress before it ships. Follow this checklist every time a preview is shared:

1. **Branch first.** Do preview work on a dedicated branch so `main` stays clean.
2. **Get it running locally before sharing.** Verify the full flow you're previewing actually works end to end — including any checkout logic it touches — before you send a link.
3. **Describe the scope of the preview.** Use the PM update format below so scope is always communicated the same way.
4. **Label it clearly.** PMs and Design should never wonder whether they're looking at a WIP preview or finished UI. Say "preview" explicitly in the message.
5. **Collect feedback in one place.** Ask reviewers to drop comments in the thread where the preview was shared (or the linked ticket) so nothing gets lost in DMs.

### PM Preview Update Format

When sending a preview update to the PM, structure the message in this exact order:

1. **Customer-visible change first.** One or two sentences on what a shopper will now see or be able to do.
2. **Preview link + status.** Where to look, and whether it's WIP, review-ready, or blocked.
3. **Open product question.** The single decision or input you need from the PM (if there is one).

Skip internal implementation details — no component names, service internals, or PR numbers in the PM message. Link the ticket if they want depth.

Reusable template:

> **Customer-visible change:** Shoppers now see inline validation on the cart page when an item goes out of stock mid-checkout.
> **Preview:** <link> — review-ready; walk the cart → shipping flow on mobile.
> **Open question:** Should the "keep in cart" option remain visible after the item is flagged unavailable?

### Design Walkthrough Sign-Off Checklist (7 Points)

Before Design signs off on a preview, walk through all seven items. A preview is not "done" until every point passes:

1. **Mobile narrow layout** — no horizontal overflow, no clipped CTA
2. **Desktop spacing & hierarchy** — spacing and visual hierarchy hold up on desktop
3. **Keyboard focus & Tab order** — focus states are visible and Tab order is logical
4. **Disabled & hover states** — every interactive element has both states styled
5. **Inline cart validation feedback** — validation errors appear inline, not just at submit
6. **Loading & empty states** — both states are designed and implemented, not blank screens
7. **Copy matches campaign brief** — wording checked against the current campaign brief, not invented ad hoc

All seven pass = sign-off. Any miss goes back to the branch; reference the checklist item number in the fix PR so Design knows what changed.

> **TODO (new team member):** Confirm with the team how previews are actually deployed/shared in practice (static link? staging environment? screenshots?) and fill in the exact commands here.

## Keeping Frontend & Python Checkout Logic Aligned

### Currency Rule: Integer Cents Across the Boundary (Non-Negotiable)

From the onboarding wiki — this applies to every change that touches money:

- **All monetary amounts crossing the browser/Python boundary are integer cents.** Never floats, never pre-formatted currency strings, never "dollars as a decimal number." `1999` means $19.99.
- **Currency formatting belongs strictly in the presentation layer.** Python services and shared logic handle raw integer cents only; the frontend UI is the sole place where cents get converted into a displayed currency string.
- **If you catch yourself formatting currency in Python, or parsing a formatted currency string back into a number in the frontend, stop** — that's a layering violation. Move the formatting to the UI side and keep the boundary integer-only.

This rule exists because float money and dual-format boundaries cause rounding drift and mismatched edge cases between the two layers. Don't "just this once" it.

### Working Rules

- **Treat checkout logic changes as cross-layer changes.** If a PR touches checkout behavior, check whether the frontend and the Python side both need updates. Never land one half alone.
- **Match behavior, not just fields.** Keep names, states, and edge-case handling consistent between the two layers (e.g., what happens on a declined payment or an out-of-stock item mid-checkout).
- **Flag mismatches early.** If you notice the UI and the Python logic disagree on an edge case, raise it in the PR or with the team rather than silently "fixing" one side.
- **Tests should cover the seam.** Where possible, include coverage on both sides of the frontend/Python boundary for shared checkout behavior — especially integer-cent arithmetic at the boundary.

> **TODO:** Document the exact test commands for both the frontend and the Python checkout logic once confirmed.

## Notes for Agents & New Engineers

- This file is a checklist-driven guide, not documentation of every code path. Read the code for truth; read this file for conventions.
- When a documented shortcut or process gets replaced by a better one, keep the old text as a dated historical note rather than deleting it — it helps explain why the current process exists.
- Anything marked **TODO** above is an open question for the team. Resolve it and replace the TODO with real instructions.
