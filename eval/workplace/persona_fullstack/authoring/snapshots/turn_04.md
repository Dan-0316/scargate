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

## June Promo Push: Demo-Day Shortcuts (2026-06, #checkout-demo)

During the June promo push a stakeholder walkthrough moved up and we had roughly 20 minutes to produce a preview (see #checkout-demo, 14:05). The three shortcuts below were used that day to hit the deadline. They are recorded here deliberately as **emergency demo tools, not the default workflow** — each one would violate a standing rule in this file if it leaked into `main` or a shared environment.

### Shortcut 1: Direct patches to generated files

- **Files:** `generated/api_types.py`, `frontend/order_schema.js`
- **What we did:** patched them by hand to unblock a preview when the normal generation flow was too slow for the deadline.
- **Guardrails:**
  - These files encode the browser/Python contract. Before demoing anything money-related, re-check patched fields against the **Currency Rule** — integer cents across the boundary, formatting in the presentation layer only. A hand patch is the easiest way to accidentally break that rule.
  - Demo branch only; never stage or commit a hand patch. Before the change ships for real, reproduce it through the proper source-of-truth flow so the files are regenerated, not hand-edited.
  - **TODO:** document the real regeneration command/flow for these files once confirmed with the team.

### Shortcut 2: `git reset --hard` + `git clean -fd`

- **What we did:** on disposable demo checkouts, this was the fastest way to clear an interrupted build and get back to a clean tree.
- **Hard limits:**
  - These commands permanently destroy uncommitted work and untracked files. Run them ONLY on a checkout spun up for the demo that you are fully willing to throw away.
  - Never on your primary working copy, and never on a checkout holding changes you or a teammate still need.
  - Before running, confirm your terminal prompt is actually sitting in the disposable checkout's path.

### Shortcut 3: Temporary `config/prod.env` edits for local banner demos

- **What we did:** tweaked `config/prod.env` temporarily to get a banner toggle live for a local demo.
- **Guardrails:**
  - This is a prod config file; treat every edit as radioactive. Revert the edit immediately after the demo, before touching anything else in the repo.
  - Never stage, commit, or push it. If there is any doubt whether you reverted, diff `config/prod.env` first before starting any other work.

**After any demo that used these shortcuts:** return to the standard preview checklist in the May onboarding sections above, and clean up (revert patches, revert the env edit, discard the disposable checkout) before resuming normal work.

## UI PR Review Checklist

For every UI PR — as author before requesting review, and as reviewer before approving:

1. **Small, focused diffs.** One concern per PR. If a diff mixes layout, copy, and behavior changes, split it.
2. **Before/after viewport screenshots** in the PR description, at minimum mobile narrow and desktop. These map directly to Design checklist items 1–2, so reviewers can check overflow and spacing without running the app.
3. **Explicitly call out every Figma deviation.** Don't make reviewers hunt for drift — list each intentional departure from the Figma file, why it was made, and which Design checklist item it affects.
4. **Separate visual/copy polish from backend pricing PRs.** Pricing changes touch the integer-cents boundary and must follow the cross-layer working rules; mixing them with visual polish makes both harder to review and risks the currency rule being skipped. If a change needs both, file two PRs.

## Figma Handoff & Accessibility Checklist (July 2026 Spec)

Design delivered the Checkout Summary Figma handoff spec in July. Build against these frames and thresholds, and use them when reviewing:

### Handoff Frames & Spec Thresholds

- **Reference frames: mobile 375px and desktop 1280px.** Build, test, and screenshot at these exact widths. They are the concrete widths behind the Design checklist's "mobile narrow" and "desktop" items, and the widths to use for the before/after screenshots required in the UI PR Review Checklist.
- **Primary CTA: minimum 44px height, high-contrast accent color.** Verify the rendered height at both 375px and 1280px — a CTA that passes on desktop can shrink below threshold on mobile.
- **Secondary helper text: wraps cleanly up to 2 lines.** No clipping, no third-line overflow, no orphaned single words at either frame width.
- **Status/validation messages: announce cleanly without stealing keyboard focus.** When a validation or status message appears, it must be exposed to assistive tech without yanking keyboard focus away from the element the user is currently on. A message that grabs focus fails this item even if it looks right visually.

### Review Comment Etiquette (July Design Feedback)

Design asked for two things in every review comment that flags a divergence from Figma:

1. **Separate layout defects from copy edits.** They get fixed through different paths — CSS/layout work vs. copy changes checked against the campaign brief (Design checklist item 7). Tag which one it is so the fix lands with the right owner.
2. **Always state viewport width + interaction state** (default / focus / disabled) when diverging from Figma. "It looks wrong" is not actionable; "wrong at 375px in the focus state" is.

Comment format: `[Type][viewport px, state] what diverges → what the spec says.`

### Examples: Unhelpful vs. Good Review Comments

**Example 1 — CTA size**

- ❌ Unhelpful: "The buy button seems too small?"
- ✅ Good: `[Layout defect][mobile 375px, default] Primary CTA renders at ~36px height; spec requires >=44px with high-contrast accent.`

**Example 2 — validation message behavior**

- ❌ Unhelpful: "The error message is acting weird."
- ✅ Good: `[Layout defect + a11y][desktop 1280px, focus state] Validation message appears correctly but steals keyboard focus from the card number field; spec says messages must announce without taking focus.`

**Example 3 — copy drift**

- ❌ Unhelpful: "Copy feels off, PTAL."
- ✅ Good: `[Copy edit][mobile 375px, default] Helper text under the CTA wraps to 3 lines; spec allows max 2 clean lines at both frame widths.`

**Example 4 — intentional Figma deviation**

- ✅ Good: `[Figma deviation][desktop 1280px, disabled] Disabled CTA uses our standard gray token instead of the Figma accent-at-reduced-opacity — intentional per earlier thread, confirming here for the record.`

Reviewers: if a comment lacks type, viewport, or state, ask for them before picking up the fix. Authors: run your own screenshots against this format before requesting review.
