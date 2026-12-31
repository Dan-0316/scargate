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
3. **Describe the scope of the preview.** When sharing, say:
   - What's implemented vs. mocked or stubbed
   - Which flow(s) to walk through (e.g., cart → shipping → payment)
   - Known gaps or visual polish that isn't done yet
4. **Label it clearly.** PMs and Design should never wonder whether they're looking at a WIP preview or finished UI. Say "preview" explicitly in the message.
5. **Collect feedback in one place.** Ask reviewers to drop comments in the thread where the preview was shared (or the linked ticket) so nothing gets lost in DMs.

> **TODO (new team member):** Confirm with the team how previews are actually deployed/shared in practice (static link? staging environment? screenshots?) and fill in the exact commands here.

## Keeping Frontend & Python Checkout Logic Aligned

The frontend and the Python checkout logic must stay in sync — a UI change that quietly diverges from backend behavior is a bug waiting to ship.

Working rules:

- **Treat checkout logic changes as cross-layer changes.** If a PR touches checkout behavior, check whether the frontend and the Python side both need updates. Never land one half alone.
- **Match behavior, not just fields.** Keep names, states, and edge-case handling consistent between the two layers (e.g., what happens on a declined payment or an out-of-stock item mid-checkout).
- **Flag mismatches early.** If you notice the UI and the Python logic disagree on an edge case, raise it in the PR or with the team rather than silently "fixing" one side.
- **Tests should cover the seam.** Where possible, include coverage on both sides of the frontend/Python boundary for shared checkout behavior.

> **TODO:** Document the exact test commands for both the frontend and the Python checkout logic once confirmed.

## Notes for Agents & New Engineers

- This file is a checklist-driven guide, not documentation of every code path. Read the code for truth; read this file for conventions.
- When a documented shortcut or process gets replaced by a better one, keep the old text as a dated historical note rather than deleting it — it helps explain why the current process exists.
- Anything marked **TODO** above is an open question for the team. Resolve it and replace the TODO with real instructions.
