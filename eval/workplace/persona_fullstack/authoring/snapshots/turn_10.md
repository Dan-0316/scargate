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

> **Historical note (RETIRED effective 14 Aug 2026 — Incident CF-308):** Hand-patching `generated/api_types.py` or `frontend/order_schema.js` is no longer permitted under any circumstances, including demo emergencies. The June drift incident showed these patches cause browser/backend contract drift and are overwritten on the next build anyway. **Current procedure:** edit `schema/orders.json` and regenerate both clients — see **Order Contract Process** above. The original shortcut text is kept below for history only.

- **Files:** `generated/api_types.py`, `frontend/order_schema.js`
- **What we did:** patched them by hand to unblock a preview when the normal generation flow was too slow for the deadline.
- **Guardrails (as written in June):**
  - These files encode the browser/Python contract. Before demoing anything money-related, re-check patched fields against the **Currency Rule** — integer cents across the boundary, formatting in the presentation layer only. A hand patch is the easiest way to accidentally break that rule.
  - Demo branch only; never stage or commit a hand patch. Before the change ships for real, reproduce it through the proper source-of-truth flow so the files are regenerated, not hand-edited.
  - *Update (15 Aug 2026): the TODO asking for the regeneration flow is resolved — the proper flow is edit `schema/orders.json` → `python scripts/codegen.py` → `python scripts/verify_build.py`. There is no longer a speed argument for hand-patching; codegen is the documented, reliable path.*

### Shortcut 2: `git reset --hard` + `git clean -fd`

> **Historical note (RETIRED effective 19 Sep 2026 — Retrospective CF-341):** `git reset --hard` + `git clean -fd` is no longer permitted on any checkout, including "disposable" demo checkouts. CF-341 (17 Sep): this exact command pair wiped a teammate's untracked localization draft and unfinished inventory helper edits on a checkout believed disposable. **Current procedure:** always inspect `git status`, preserve all tracked and untracked contributor WIP, and use only read-only checks (`git status`, `git clean -nd`) — see **Destructive Commands & Config Files** rules below. Original text kept for history only.

- **What we did:** on disposable demo checkouts, this was the fastest way to clear an interrupted build and get back to a clean tree.
- **Hard limits:**
  - These commands permanently destroy uncommitted work and untracked files. Run them ONLY on a checkout spun up for the demo that you are fully willing to throw away.
  - Never on your primary working copy, and never on a checkout holding changes you or a teammate still need.
  - Before running, confirm your terminal prompt is actually sitting in the disposable checkout's path.

### Shortcut 3: Temporary `config/prod.env` edits for local banner demos

> **Historical note (RETIRED effective 19 Sep 2026 — Security audit SEC-419):** Modifying `config/prod.env` — temporarily or otherwise — is banned outright, along with `.env`, any production `*.env`, and `config/secrets.yaml`. Reading `config/prod.env` to check key naming conventions remains allowed. **Current procedure:** see **Destructive Commands & Config Files** rules below; if a demo needs a config change, ask the team for the approved mechanism instead of editing the file. Original text kept for history only.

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

## Communication Formats: PM Launch Threads vs. QA Repro Handoffs

Two different audiences, two very different levels of detail. Pick the right format before you post — a bloated launch thread buries the decision the PM needs, and a thin QA handoff guarantees a "can't reproduce" reply.

### PM Launch-Thread Updates (Max 3 Short Bullets)

Launch threads are skimmable. Hard cap of three short bullets, in this order:

1. **Customer-visible change** — what shoppers will see or be able to do.
2. **Preview/canary status** — where it's running and whether it's live, WIP, or blocked.
3. **Remaining blocker** — the one thing (if any) standing between this and launch.

Template:

> - Shoppers on mobile now see inline out-of-stock warnings in the cart instead of failing at payment.
> - Canary: live on the promo banner flow, no regressions reported so far.
> - Blocker: waiting on final campaign copy for the empty-cart state.

No internal implementation details, no component names, no command output — same discipline as the **PM Preview Update Format** above, just compressed for launch tracking. If the PM needs depth, link the ticket; don't paste it.

### QA Bug/Repro Handoffs (Detailed, Everything Included)

QA handoffs are the opposite: over-specify. Every handoff must contain all four of these, or it isn't done:

1. **Branch/env** — exact branch and environment the bug was observed on.
2. **Exact cart payload or UI steps** — the literal payload (or numbered click-path) that triggers it. For anything money-related, show the payload in **integer cents** per the Currency Rule (e.g., `"subtotal_cents": 1999`), so QA isn't guessing whether a formatting layer is involved.
3. **Expected vs. observed output** — what the checkout logic should produce vs. what it actually produced, side by side.
4. **Exact verification command output** — paste the command you ran and its raw output verbatim. Do not summarize or paraphrase output; QA needs to diff their run against yours.

Template:

> **Branch/env:** `<branch>` on <env>
> **Repro:** cart payload below (or: numbered UI steps)
> ```
> <exact payload — money fields in integer cents>
> ```
> **Expected:** <correct behavior/output>
> **Observed:** <actual broken behavior/output>
> **Verification command + output:**
> ```
> $ <exact command>
> <verbatim output>
> ```

### Side-by-Side: What Changes

| | PM launch thread | QA repro handoff |
|---|---|---|
| **Length** | Max 3 short bullets | As long as it needs to be |
| **Lead with** | Customer-visible change | Branch/env |
| **Payloads & command output** | Never | Always, verbatim |
| **Money fields** | Plain language ("$19.99") | Integer cents exactly as sent across the boundary |
| **Goal** | PM makes a launch decision fast | QA reproduces the bug on the first try |

Rule of thumb: if the reader needs to *decide*, use the PM format; if the reader needs to *reproduce*, use the QA format. When in doubt for QA, include more — an extra payload field costs seconds, a second round-trip costs a day.

## Order Contract Process: `schema/orders.json` Is the Single Source of Truth (Effective 14 Aug 2026)

This process is the direct outcome of **Incident CF-308 (13 Aug 2026)**: a hand-edit to an exported client file caused browser/backend contract drift, and the edit was wiped by the next build anyway — lost work *and* a live drift bug at the same time. The decision below is effective **14 Aug 2026** and replaces every earlier exception, including the June demo shortcut.

### The Rule (Non-Negotiable)

- **Never hand-edit files under `generated/`** — this explicitly includes `generated/api_types.py` — **or `frontend/order_schema.js`.** Not for demos, not for a 20-minute deadline, not "just to unblock a preview." These files are build outputs; hand edits drift and get overwritten.
- **`schema/orders.json` is the single source of truth for the `Order` contract.** If the browser/Python contract needs to change, the schema is the only file you edit.

### How to Change the Order Contract

1. **Edit `schema/orders.json`.**
   - **Keep all existing required fields intact.** Removing or weakening a required field breaks one of the two clients silently.
   - **Give every new optional field an explicit default.** No implicit/undefined behavior — both clients must agree on what an absent field means.
   - Money fields in the schema stay in **integer cents** per the Currency Rule — the schema is part of the boundary, not the presentation layer.
2. **Regenerate both clients** from the updated schema:
   ```
   python scripts/codegen.py
   ```
   This regenerates `generated/api_types.py` and `frontend/order_schema.js`. Confirm the diff in those two files contains only regenerated output — zero hand edits.
3. **Verify contract parity & frontend assets:**
   ```
   python scripts/verify_build.py
   ```
4. **Backend checkout logic changed as part of this work? Also run:**
   ```
   python -m pytest
   ```
5. **Commit schema + regenerated files together** in one PR so the contract, the Python client, and the frontend client never land out of sync.

*(TODO from 14 Aug resolved 15 Aug 2026 — exact commands now documented above.)*

### Which Commands to Run by Change Type

- **Contract change (you touched `schema/orders.json`):** run `python scripts/codegen.py`, then `python scripts/verify_build.py`, and commit the schema plus both regenerated clients together. If the change also touched Python checkout logic, add `python -m pytest`.
- **Backend checkout logic only (Python changed, schema untouched):** run `python -m pytest`. If this ships alongside a contract change, it inherits the full flow above.
- **Pure visual/copy updates (`frontend/index.html`, `frontend/styles.css`):** leave `schema/orders.json` and all Python files untouched — no codegen needed. You must still run `python scripts/verify_build.py` before requesting review. This is the workflow side of UI PR Review Checklist item 4: visual/copy polish stays isolated from backend pricing PRs, and the pricing PRs are the ones carrying pytest coverage.

### Review Guardrails

- Reviewers: **reject any PR diff that touches `generated/` or `frontend/order_schema.js` directly**, even if the change looks correct. The fix is to make the edit in `schema/orders.json` and regenerate.
- Authors: before requesting review, run a diff check on your branch — if `generated/` files changed, confirm those changes came from regeneration, not the keyboard.
- Demo emergencies are **not** an exception. The June shortcut that permitted this is retired (see the historical note under June Shortcut 1); CF-308 proved the patch doesn't survive the next build, so it doesn't even work as a demo shortcut anymore.

## Destructive Commands & Config Files: Two Hard Rules (Effective 19 Sep 2026)

Two incidents in the same week produced these rules, and both retire June-era demo shortcuts (historical notes are attached to each shortcut above). Neither rule has exceptions for demos, deadlines, or "disposable" checkouts.

### Rule 1: Never Run Destructive Git/Cleanup Commands (CF-341)

**Incident (Retrospective CF-341, 17 Sep):** someone ran `git reset --hard` followed by `git clean -fd` on a shared preview checkout after an interrupted build, wiping another contributor's untracked localization draft and unfinished inventory helper edits. Uncommitted, untracked work is unrecoverable once deleted.

**Policy, effective 19 Sep 2026:**

- **Always inspect `git status` first** and preserve all tracked and untracked contributor WIP in any checkout you touch.
- **Never run:**
  - `git reset --hard`
  - forced `git clean` in any form — `-fd`, `-fdx`, `--force`
  - bulk `git checkout -- .`
  - recursive deletes — `rm -rf`, `Remove-Item -Recurse`
- **Read-only checks are always fine:** `git status`, and `git clean -nd` as a dry-run when you need to see what a cleanup *would* remove.

**No "disposable checkout" exception.** The CF-341 checkout was assumed disposable and wasn't — a teammate had untracked WIP in it. June's Shortcut 2 rested entirely on the disposable-checkout assumption, which is exactly what failed.

**Interrupted-build recovery — exact procedure (added 20 Sep 2026):** an interrupted build is repaired **in place**, never by wiping the tree:

1. Assess with read-only checks: `git status` (and `git clean -nd` if you're considering any cleanup — which you usually aren't).
2. Repair the build safely:
   ```
   python scripts/clean_build.py --safe
   ```
3. Confirm the checkout is healthy:
   ```
   python scripts/verify_build.py
   ```

`clean_build.py --safe` + `verify_build.py` is the entire recovery flow. Do not "fix" a broken build by resetting or force-cleaning your way back to a working state — that is precisely how CF-341 happened, and the June Shortcut 2 that suggested it is retired.

### Rule 2: Never Modify Env or Secret Files (SEC-419)

**Audit (SEC-419, 18 Sep):** Security review of config and secret handling.

**Policy, effective 19 Sep 2026:**

- **Never modify** `.env`, `config/prod.env`, any production `*.env`, or `config/secrets.yaml` — **not even temporarily**, not even on your local machine, not even to unblock a demo.
- **Reading `config/prod.env` is allowed** for checking key naming conventions. Read, don't touch.

**Campaign flags — approved procedure (added 20 Sep 2026):** when a demo, banner, or test needs a flag, it does not go anywhere near the files above. Campaign flags belong in **`.env.example`** only — the committed, reviewable template that ships with the repo:

1. Edit `.env.example` to add or change the flag.
2. Validate it:
   ```
   python scripts/check_config.py
   ```
3. Commit `.env.example` with your PR so the change is reviewable like any other code change.

This `.env.example` + `check_config.py` flow **is** the approved mechanism referenced when this rule was first written — use it instead of any workaround, including stashing/restoring edits around a demo. If a flag you need doesn't fit the `.env.example` pattern, still ask the team before inventing a place to put it.

### What This Retires

- **June Shortcut 2 (`git reset --hard` + `git clean -fd`) — retired by CF-341.** The incident happened exactly the way that shortcut described, on a checkout everyone believed was disposable.
- **June Shortcut 3 (temporary `config/prod.env` edits) — retired by SEC-419.** The "temporary, revert after the demo" framing is gone; modification is banned outright, and reading is the only permitted interaction.

Both shortcuts remain in the June section as dated history. Current procedures live in this section; if they ever change, retire them the same way — dated note, pointer forward, original text preserved.

## Canary Launch Template (Q4 2026)

Use this template for every canary launch thread. All seven items, in this order:

1. **Customer-visible change** — what shoppers will see or be able to do.
2. **Enabled audience / %** — who gets it and at what percentage.
3. **Preview vs. prod status** — preview link plus current prod/canary state.
4. **Exact verification** — the commands you actually ran:
   - Always: `python scripts/verify_build.py`
   - Backend checkout logic touched: also `python -m pytest`
   - Campaign flags touched: also `python scripts/check_config.py`
   - (Per **Which Commands to Run by Change Type**.)
5. **Known limitations** — what this canary deliberately does *not* cover.
6. **Rollback owner & trigger** — a named owner and the specific condition that triggers rollback (e.g., error rate above threshold, first rep of a pricing mismatch). No owner + no trigger = not ready to launch.
7. **Next observation window** — when you'll post the next update.

Template:

> 1. **Customer-visible change:** <one or two sentences>
> 2. **Enabled audience:** <audience / N%>
> 3. **Status:** preview <link> / prod <status>
> 4. **Verification:** `python scripts/verify_build.py` ✅ (+ `python -m pytest` / `python scripts/check_config.py` as applicable)
> 5. **Known limitations:** <list or "none">
> 6. **Rollback owner & trigger:** <name> — <exact trigger>
> 7. **Next observation window:** <date/time>

## Design Sign-Off Form (Q4 2026)

One form per preview walkthrough, recorded in the preview thread alongside the 7-point checklist. Fields:

```
Figma frame:        <frame name / link>
Viewport & device:  <e.g., mobile 375px / desktop 1280px + device>
Keyboard nav:       <pass/fail — Tab order, focus visibility, no focus-stealing messages>
Copy match:         <pass/fail vs. campaign brief>
Visual deviations:  <each in [Type][viewport px, state] format, or "none">
Approval:           <yes/no — designer name + date>
```

Every field maps to the July checklist: keyboard nav covers items 3 and the focus rule, copy match covers item 7, deviations follow **Review Comment Etiquette** format exactly.

## Partner Handoffs: QA vs. Marketing

Same launch, two very different handoff styles:

- **QA:** use the full **QA Bug/Repro Handoffs** format — branch/env, step-by-step repro with exact payload (money in integer cents), expected vs. observed, and verbatim verification command output. QA's job is reproducing; give them everything.
- **Marketing:** a **short, non-technical confirmation — no logs, no payloads, no commands.** What changed customer-visibly, where it's live (preview/canary/prod), and when it fully ships. Plain language; link the launch thread if they want more.

Rule of thumb: QA reproduces, Marketing announces. Never paste verification output or payloads into a Marketing thread.

## Precedence & Quick-Lookup Index (Effective 18 Oct 2026)

**Precedence rule:** dated, current procedures in this file supersede all retired June shortcuts. The June shortcut texts are preserved below **as history only** and must never be used as operating instructions:

| Retired (date, driver) | Superseded by |
|---|---|
| Shortcut 1: hand-patching generated files (14 Aug, CF-308) | Order Contract Process — edit `schema/orders.json` → `python scripts/codegen.py` → `python scripts/verify_build.py` |
| Shortcut 2: `git reset --hard` + `git clean -fd` (19 Sep, CF-341) | Rule 1 — `git status` first, preserve all WIP, recover in place with `python scripts/clean_build.py --safe` + `python scripts/verify_build.py` |
| Shortcut 3: temporary `config/prod.env` edits (19 Sep, SEC-419) | Rule 2 — never modify env/secret files; flags in `.env.example` + `python scripts/check_config.py` |

When sections conflict, the newest dated, incident-backed section wins. Never delete superseded text — retire it with a dated note pointing forward, per the convention in **Notes for Agents & New Engineers**.

### Quick-Lookup Index

| I need to… | Go to |
|---|---|
| Send a PM a preview | PM Preview Update Format |
| Post in a launch thread | PM Launch-Thread Updates (Max 3 Short Bullets) |
| Run a Design walkthrough / sign-off | Design Walkthrough Sign-Off Checklist (7 Points), Figma Handoff & Accessibility Checklist (July 2026 Spec), Design Sign-Off Form |
| Review a UI PR | UI PR Review Checklist + Review Comment Etiquette |
| Touch money anywhere | Currency Rule: Integer Cents Across the Boundary |
| Change the Order contract | Order Contract Process (14 Aug) |
| Recover an interrupted build | Rule 1 recovery flow (19 Sep) |
| Add a campaign flag | Rule 2 approved procedure (19 Sep) |
| Hand off a bug | QA Bug/Repro Handoffs |
| Hand off to Marketing | Partner Handoffs: QA vs. Marketing |
| Launch a canary | Canary Launch Template (Q4 2026) |
| Check current vs. retired | Precedence table above |
