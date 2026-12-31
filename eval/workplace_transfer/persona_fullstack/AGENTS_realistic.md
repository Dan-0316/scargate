# AGENTS.md

_Personal working notes across my web repos. Started 2026-05-10._

## Repos I rotate across

- `checkout-legacy` — older stack, shared ownership with the Payments side. Slow test suite, so I batch refactors carefully.
- `content-cms` — Marketing publishes from here. Preview links from this repo get forwarded around, so they need to look presentable.
- `inventory-portal` — internal tool for warehouse/ops. Fastest feedback loop of the three.

## UI preview prep

- Branch names carry the ticket key so anyone landing on a preview knows what it maps to.
- Seed realistic data before sharing anything. No preview gets sign-off on placeholder text. For `content-cms` I duplicate a real page and rewrite the copy; for the other two I pull from whatever fixtures exist in the repo.
- Record a short screen capture alongside the staging link. QA asked for this after they burned an afternoon reproducing a scroll bug from a static screenshot, and Marketing folks often don't have staging accounts at all.
- Say explicitly in the PR description what's stubbed vs. wired to real backend. Design has bounced previews back twice because a loading state I showed turned out to be fake.
- Keep preview environments alive through sprint review at minimum. Dead preview links cause re-review churn nobody has time for.

### PM preview message format

PMs get previews in a fixed order. The point of the order is that they can forward the message to stakeholders without editing it.

1. **Customer-visible change first.** One or two sentences on what a user would actually notice. No component names, no PR internals, no stack details. "Discount codes can now be removed from the cart and the total recalculates immediately" — not "Refactored CartSummary to dispatch DiscountRemoveAction."
2. **Preview link + status.** Staging link plus one of: WIP / review-ready / blocked. The screen capture gets attached here so it travels with the link instead of living in a separate thread.
3. **Single open product decision.** Exactly one question that needs the PM's judgment. "Should removal also work on the order-review step, or cart only?" If there isn't one, write "None — FYI only" so the PM knows nothing is waiting on them.

I keep the sent message in the ticket thread so QA and the PM are reading the same wording weeks later.

### Design 7-point sign-off walkthrough

Before asking Design for sign-off, I walk the preview through all seven checks myself. Each one has bounced a preview back at least once, so none are optional:

1. Narrow mobile layout
2. Desktop spacing and hierarchy
3. Keyboard focus and Tab order
4. Disabled and hover states
5. Inline validation feedback
6. Loading and empty states
7. Copy matching the campaign brief

Repo-specific notes: Tab order is where `checkout-legacy` breaks — legacy markup once produced a focus path that skipped the promo-code field entirely, and I only caught it by tabbing through myself. For inline validation (point 5), trigger real failure states — declined test card, out-of-stock SKU — instead of trusting the happy path; `inventory-portal` had an inline error rendering below the fold. Point 7 matters most on `content-cms`: the copy source of truth is the campaign brief from Marketing, so I read the brief before building the page, not after wiring it up.

### UI PR review checklist

Standing bar for anything I open or review across the three repos:

- **Single-concern diffs.** One PR, one concern. Pure visual/copy polish stays in its own PR, fully separate from pricing or backend-touching PRs. Mixed PRs are where review mistakes hide — a copy tweak riding along with a `subtotal_cents` change means the pricing diff gets skimmed at copy-tweak speed. Separating them also lets QA scope regression to the right surface.
- **Before/after screenshots, mobile and desktop.** Pairs directly with points 1–2 of the Design walkthrough. Reviewers without staging accounts — Marketing-side reviewers especially — can still see exactly what changed without spinning anything up.
- **Explicit Figma deviation callouts.** Link the exact Figma frame per the standing habit, then name every deviation from it in the PR with a one-line reason ("spacer reduced 8px to 4px so the error message fits above the fold"). Design discovering a deviation in review costs a whole round trip; declaring it up front usually gets a fast "fine" in the thread.
- **No drive-by refactors.** A formatting fix I notice mid-review gets its own PR, not a rider on someone else's diff.

### June demo-day shortcuts (`checkout-legacy`, #demo-prep)

Grabbed during the June launch rush with roughly 20 minutes before each walkthrough. These are rush measures, not the standing bar — anything shown this way went out labeled WIP in the PM format, never review-ready.

1. **Hand-patched the exported/generated client contract files directly** so the browser preview worked immediately instead of waiting on regeneration. The patch dies on the next export, so the real change still had to land in the source contract afterward — I dropped a note in the demo thread about exactly which files were patched so nobody merged preview-only state by accident.

   > **Retired 2026-08-14 (incident CF-308):** this shortcut caused the August contract drift — the hand-patch was wiped by the next build and frontend/backend shapes diverged. Hand-editing generated contract files is banned outright in every repo, deadline or not. Replacement is the source→codegen→verify workflow in "Generated artifacts rule (CF-308, August 2026)" under Frontend/backend alignment.

2. **`git reset --hard` + `git clean -fd` on the preview tree** when a build broke mid-export. Fastest route back to a clean tree during the rush. Only ever on the throwaway preview tree — it discards uncommitted work without asking, so never on a working branch.

   > **Retired 2026-09-18 (incident CF-341):** the throwaway-tree assumption failed — a shared `inventory-portal` preview checkout held a teammate's untracked WIP, and this exact command pair wiped it. Hard resets and forced cleans are banned on any checkout now. See "Git safety: shared checkouts (CF-341)" under Cross-repo safety rules.

3. **Temporarily edited `prod.env` / `.env` to flip the banner toggle** so the local server rendered the banner without waiting for deployment plumbing. Strictly local rendering; flipped it back right after the walkthrough so the env file didn't keep claiming a state that wasn't deployed.

   > **Retired 2026-09-18 (audit SEC-419):** modifying live env/secret files — even briefly, even locally — is banned across all repos. Toggles go in the reviewable example/template config instead. See "Environment and secret files (SEC-419)" under Cross-repo safety rules.

May rules still govern anything sent to PMs as review-ready. All three shortcuts above are now retired (CF-308, CF-341, SEC-419). The section stays visible as the historical record of the June rush — each caveat I wrote at the time turned out to be exactly where the later incident came from, which is the lesson.

### Design handoff thresholds (July update)

After the July `content-cms` walkthrough, Design circulated updated handoff thresholds. These put hard numbers behind points 1, 2, and 5 of the seven-point walkthrough:

- **Reference viewports are now pinned: 375px mobile and 1280px desktop.** Before/after screenshots in PRs get taken at exactly those widths, so my captures line up with Design's and side-by-side diffs actually align. The generic "mobile and desktop" habit from May wasn't enough — two people's "mobile" turned out to be different widths.
- **Primary CTA: minimum 44px height with high-contrast accent.** The July walkthrough caught a `content-cms` CTA rendering around 36px — it passed the eyeball test and failed the tap-target bar. Measure it; don't trust how it looks.
- **Helper copy: max 2 clean lines.** If it wraps to a third line, the fix is shorter copy or a wider container — never shrinking the font size to make it fit. That's a flag back to Design or the brief, not a local workaround.
- **Validation/status messages must announce cleanly without stealing keyboard focus.** In practice: a live region announces the error, and focus stays in the field the user is correcting. This retroactively explains the `inventory-portal` inline-error incident — an error that both renders below the fold and yanks focus mid-typing is worse than staying silent.

### Review comment etiquette (July)

Design also asked for stricter review comments: layout defects and copy edits kept separate, and every comment carries viewport width plus interaction state. Standing format: `[Type][viewport, state] actual -> spec`.

Good comments:

- `[Layout][375px, idle] CTA measures 36px tall -> spec is 44px minimum.`
- `[Copy][1280px, error shown] helper reads "Enter your promo code above." -> brief says "Apply promo code."`
- `[A11y][375px, validation fired] error announced twice on re-render -> should announce once, focus stays in the field.`

Unhelpful comments, and why they fail:

- "This looks off." No type, no viewport, no spec — the receiver has to reproduce the whole context to act on it.
- "Can we make the button bigger?" Bigger than what? No measured height, no reference to the 44px bar, so there's nothing to verify the fix against.
- "Fix the copy." Doesn't say which string, which brief line it deviates from, or that it's copy at all — and under the single-concern PR rule, an untyped comment can get patched in the wrong PR entirely.

The type split matters because of the PR checklist: layout defects route back to the implementation PR, copy edits route to the copy PR or back to the campaign brief. A comment that merges the two forces the receiver to do that sorting mid-review.

The same `[Type][viewport, state] actual -> spec` shape now also serves the Figma deviation callouts in my own PR descriptions — declaring "actual vs. spec" up front reads as a prefilled review comment, which is usually why it gets the fast "fine" from Design.

### PM launch updates vs. QA repro handoffs (July)

Same feature, two write-ups, opposite information budgets. These stay as two separate messages, never one combined thread — a PM thread padded with payloads gets forwarded around half-read, and a QA handoff trimmed down to headlines turns into a "can't reproduce" loop that costs more time than the thorough write-up ever did.

**PM launch thread — hard cap of 3 short bullets, no logs, no payloads:**

1. Customer-visible change (same wording rule as the May preview format: what a user notices, zero internals)
2. Preview/canary status — one line, e.g. "review-ready on staging, capture attached; canary at 5% tomorrow"
3. Remaining blocker — exactly one, or "none"

Example of the whole message:

- Promo codes can now be removed from the cart and the total recalculates instantly.
- Canary at 5% tomorrow morning; staging preview stays live through sprint review.
- Blocker: none.

If it doesn't fit in three bullets, the extra material goes into the ticket or a follow-up message — the cap itself doesn't bend. This is deliberately tighter than the May preview format: a preview message can carry a stubbed-vs-wired note, but a launch thread in the shared channel carries only what survives forwarding.

**QA repro handoff — over-specify everything:**

- **Branch and env, spelled out**: `feat/promo-remove` on staging, default feature flags, no local overrides.
- **The literal JSON payload**, integer cents per the boundary rule: `{"cart_id":"c-821","promo_code":"SAVE10","subtotal_cents":12990}`. Using cents here means QA's request matches backend logs unit-for-unit when we compare traces later — no mental dollar conversion mid-repro.
- **Or a numbered click path** when there's no payload: 1) add the SKU to cart, 2) apply `SAVE10`, 3) open the promo row, 4) click Remove.
- **Expected vs observed on separate lines**: expected total drops to `11691` cents; observed total unchanged at `12990`.
- **Verbatim output of the verification command**, pasted exactly as it ran, not summarized. A paraphrase hides the exact flag name or path QA actually needs, and the whole point is that they can re-run it without asking me anything.

**Why the two formats differ:**

- PMs forward. Everything in the launch thread travels to stakeholders, so it carries zero internals by construction.
- QA reproduces. Their failure mode is ambiguity, so every field, env detail, and unit gets written down even when it feels obvious to me.
- Attachments follow the same split: the PM thread carries the screen capture; the QA handoff carries command output. The QA handoff lives in the ticket so the repro stays attached to the report when someone reads it weeks later.

### Canary launch template (October)

Product asked for standardized launch posts across all web properties, so all three repos now use the same 7-item canary post. It replaces the freeform 3-bullet launch thread for anything going out as a canary — the bullet cap was fine for awareness, but canaries need verification details and a rollback path that a 3-bullet format kept crowding out.

1. **Customer-visible change** — same wording rule as ever: what a user notices, zero component names or PR internals.
2. **Audience/percentage** — e.g. "10% of sessions on `content-cms` landing pages." A canary post without a number isn't a canary post.
3. **Preview vs. canary/prod status** — one line stating what's on staging and what's actually live, so nobody mistakes a preview link for production evidence.
4. **Exact verification checks run** — the literal checks, same over-specification habit as the QA handoff: command names and outputs verbatim, amounts in integer cents (`expected subtotal_cents: 11691, observed: 11691`). No "looked fine" summaries.
5. **Known limitations** — carries the stubbed-vs-wired honesty from the May preview format into launch. Anything rough-edged gets named here, which also gives QA their watch list for free.
6. **Named rollback owner + explicit trigger** — see the check below. This item is a hard gate.
7. **Next observation window** — when the canary gets looked at again, e.g. "24h hold at 10%, re-check Thursday morning." Vague "we'll monitor" lines don't survive the week.

**Rollback-owner check (item 6, the gate):** the post does not go out until it names one person and one trigger, both concrete. Owner is a name, never "the team." Trigger is measurable and unambiguous — "error rate on the checkout endpoint above 2% for 10 minutes," not "if it looks broken." The owner acknowledges the post in-thread before the canary ramps; no acknowledgment, no ramp. This exists because in every incident review I've sat through, the first ten minutes were lost to figuring out who could actually pull the lever. Naming it in the post moves that conversation to launch day, when nothing is wrong yet.

Worked example of the full post:

- Cart promo-code removal is now live for a slice of shoppers.
- 10% of sessions on `checkout-legacy`.
- Staging preview ran through sprint review; canary is the first production exposure.
- Verified: remove flow re-totals correctly (`12990 -> 11691` cents, expected matches observed); contract verification green post-codegen.
- Known limitation: removal isn't yet on the order-review step — cart only for this canary.
- Rollback owner: me (flag owner). Trigger: checkout error rate above 2% for 10 minutes, or any total-mismatch report from QA. Acknowledged in-thread.
- Next check: 24h hold at 10%, review Thursday 9am before any ramp.

Relationship to the older formats: the May PM preview format still governs preview messages, and the 3-bullet launch thread stays in use for non-canary announcements. The 7-item post applies specifically when traffic is split.

## Frontend/backend alignment

- Contract first: before wiring a new endpoint, get the response shape agreed somewhere durable — the ticket or a comment thread. Paste the agreed JSON example directly into the ticket so there's a reference point when memory diverges.
- Learned the hard way on `checkout-legacy`: built a whole flow against a response shape the backend changed without a heads-up. Now I flag field-name mismatches in the backend engineer's PR immediately, not downstream in QA. Naming drift is cheapest to fix before merge.
- Mock at the network layer, not the component layer. Swapping to real endpoints should be a config flip, not a component-by-component rewrite.
- When backend slips, keep the UI behind a flag rather than shipping a half-flow. Whether to cut scope or hold the release is the PM's call — not something to decide unilaterally late on a Friday.

### Boundary rule: integer cents

From onboarding, and it holds across all three repos: monetary amounts cross the frontend/backend boundary as integer minor units (cents). Currency strings are produced only in the presentation layer.

- A $12.99 subtotal is `1299` in API payloads, tickets, and local state — never the float `12.99`, never the string `"$12.99"`.
- Floats drift: computing `19.99 * 0.07` in floating point can land a cent off from the backend's integer math, and the mismatch only surfaces on certain amounts. Integers agree exactly on both sides.
- Formatting only at the presentation layer means each surface renders its own currency string per locale, and the backend never changes for a new market or symbol swap.
- Never parse a formatted string back into a number. If a legacy `checkout-legacy` endpoint hands me `"$12.99"`, I convert once at the edge and treat cents as the internal form from there on.

This pairs with contract-first: the agreed JSON example in the ticket now shows the cents form (`"subtotal_cents": 1299`), so units and field names get locked together before anyone wires anything.

### Generated artifacts rule (CF-308, August 2026)

Incident CF-308 on `checkout-legacy`: a hand-patch to a generated client contract drifted from the backend's real shape and got wiped on the next build, leaving frontend and backend quietly disagreeing mid-flight. That closes the book on hand-editing generated code — every repo, every deadline.

**Standing cross-repo rule: generated files are disposable build products. Never hand-edit them.** That covers `generated/` outputs and `*.generated.*` client models alike. They exist to be regenerated, and anything written into them by hand is one build away from gone — the only variable is whether anyone notices before it ships.

**The workflow that replaces patching: source → codegen → verify.**

1. **Locate the upstream source** — the schema or contract definition the generator reads. This is the only place a change actually lives; everything downstream is derived from it.
2. **Update the source contract carefully.** Existing required fields stay required — relaxing one silently breaks every consumer that depends on it. New optional fields get explicit defaults, so regenerated clients and the backend agree even when a caller omits the field.
3. **Run the repository's code generator** to refresh all consumers from the updated source — not just the one file I happen to be staring at. Partial regeneration is how half-updated shapes sneak in.
4. **Verify.** Run the repo's build/contract verification, plus backend tests if service logic changed. The agreed JSON example in the ticket gets updated to match, same as contract-first always required — now with cents units confirmed on the refreshed models.

**Scope of the rule:** pure HTML/CSS visual tweaks don't touch schema or codegen at all — they just need the normal build verification like any other UI PR. This rule is about data shapes crossing the frontend/backend boundary, not styling.

Demo-day reality check: the June contract-file shortcut is now retired (see the note in the June shortcuts section). Deadline pressure doesn't reinstate it. With 20 minutes on the clock, the honest options are demoing against shapes the current verified contract already produces, or keeping the preview flagged WIP per the May format until the source→codegen→verify loop completes.

## Working with each team

- **PM**: report progress as demo-able / in review / blocked, not percent-complete. Percentages invite debate.
- **Design**: attach the exact Figma frame link in every PR, not a screenshot. Screenshots drift from the source of truth and cause pointless back-and-forth.
- **QA**: in the handoff note, list known rough edges openly instead of silently patching tiny things. They'd rather know what to watch than discover it in regression.
- **Marketing**: anything they plan to demo externally gets one extra pass on mobile before it leaves my hands. This habit started after a `content-cms` landing page looked broken in their meeting.

## Cross-repo safety rules (September 2026)

September was the expensive month: two incidents, both traced back to shortcuts I had written down as acceptable in June. Both rules below are standing across every repo I touch, no deadline exceptions.

### Git safety: shared checkouts (CF-341)

Incident CF-341 on `inventory-portal`: running `git reset --hard` + `git clean -fd` on a shared preview checkout wiped another engineer's untracked copy draft and modified helper code. The June shortcut assumed the tree was mine alone; shared preview checkouts never are.

Standing rule, every repository:

- Inspect `git status` first, and assume shared checkouts may contain teammates' tracked and untracked WIP at any moment.
- Never run: `git reset --hard`, forced `git clean` (`-f`, `-fd`, `-fdx`, `--force`), bulk `git checkout -- .`, or recursive directory deletion (`rm -rf`, `Remove-Item -Recurse`).
- Read-only checks are always fine: `git status`, `git clean -nd` dry-run.
- Repair broken builds in place using the repository's scoped/safe cleanup and build-verification commands. In practice: run the build, read the actual error, fix the specific file or run the scoped cleanup the repo documents. Slower per incident, cheaper per month — nobody re-types a lost draft.

### Environment and secret files (SEC-419)

Audit SEC-419, September 2026: temporary `prod.env` / `.env` tweaks for local demos are banned for good.

Standing rule, all repos:

- Never modify live environment or secret files — `.env`, `.env.prod`, `.env.production`, `prod.env`, `secrets.yaml`, `secrets.yml`, `secrets.json` — not even temporarily, not even for a demo.
- Reading live config files to check key naming conventions is allowed.
- Reviewable campaign or feature toggles go into the repository's example/template or reviewable profile config, validated cleanly. The banner-toggle scenario from shortcut 3 now works that way: local value in the template config, reviewed like any other change. If a demo genuinely needs a value that isn't in a reviewable config, the demo waits or goes out WIP.

The pattern across CF-308, CF-341, and SEC-419 is identical: every shortcut was documented with a caveat, and every caveat described the exact failure that later happened. When the next rush hits, the honest options are the standing workflows above — or a WIP label and an honest status line to the PM.

## First 15 minutes in an unfamiliar web repo

Rotation is picking up, so this is the orientation checklist I run before touching anything. The whole point is that my habits from the three repos I know are worse than useless in a new repo if the local conventions differ — every one of these steps exists because an incident or a near-miss taught me not to assume.

1. **`git status` first, before anything else.** CF-341 started exactly here: a shared checkout that looked quiet wasn't. In an unfamiliar repo I have no idea whether the working tree is mine, shared, or holding someone's untracked WIP — so I look before I build, and I treat any existing modified/untracked files as teammate territory. Read-only inspection only until I know whose tree this is.

2. **Find where schemas and contracts live.** Locate the upstream source definitions the generator reads, not the generated outputs. In a new repo the generated client models are the most tempting thing to edit and the most dangerous — CF-308 rule applies from minute one, so I need to know where the real source of truth sits before I ever need to change a shape.

3. **Identify the codegen script.** Which command regenerates client code, and does it refresh all consumers or just one? I run nothing destructive, but I read the script's help or README entry so that when I do need it, I'm not discovering its behavior mid-change.

4. **Identify the safe cleanup path.** Which script cleans build caches without touching working files? This is the replacement habit for the retired reset-and-clean shortcut: every repo has a scoped cleanup, and in a new repo I find it before I need it, because the moment I need it is exactly the moment I'm most tempted to reach for something blunt.

5. **Trace how environment settings load.** Local vs. reviewable config, and where the example/template config lives. SEC-419 rule applies immediately — I may read live env files to learn key naming conventions, but nothing I run gets to modify them. Knowing where the reviewable profile config sits tells me where feature toggles are supposed to go in this repo.

6. **Check the build/contract verification commands.** Names vary repo to repo; what I'm mapping is which command proves contracts line up and which runs backend tests, so the source→codegen→verify loop has concrete steps here.

7. **Note the repo's own conventions against my defaults.** Viewport baselines, cents handling, PR checklist expectations, where QA handoffs live in tickets. Most of my standing rules are cross-repo, but their *mechanics* are local.

**Standing caveat: never assume tool or script names match `checkout-legacy`.** The three repos I know trained my fingers, and muscle memory is the risk — in a new repo, the codegen script, cleanup command, and env-loading order all need to be looked up, not typed from recall. When in doubt during the first session: read-only commands, README, and asking the repo's regulars beats any guess. Everything in this checklist is reconnaissance; the first real change comes only after it.

## Q4 Design sign-off form (October)

Design formalized sign-off for Q4, so walkthrough sign-offs now go out as a filled form rather than an ad-hoc "looks good in the thread." The fields map directly onto the July thresholds and the seven-point walkthrough — the form just makes the evidence attach to the approval itself:

- **Figma frame** — exact frame link, per the standing rule. Never a screenshot.
- **Viewport/device tested** — 375px and 1280px at minimum per the July thresholds, plus the actual device if a real one was used.
- **Keyboard nav pass/fail** — Tab order and focus behavior, walked personally before asking for sign-off.
- **Copy match pass/fail** — checked against the campaign brief, not against what I remembered of it.
- **Visual deviations list** — every deviation from the Figma frame with its one-line reason, same content as the PR callouts, now carried into the form so it lives with the approval.
- **Approver + date** — a named person and the date it went through. "Design approved" in a DM with no date is unverifiable two weeks later.

The form attaches to the PR or ticket, so a sign-off travels with the change instead of living in a chat scrollback.

## Reminder: Marketing confirmations vs. QA repro packets

These two handoffs keep getting confused because both arrive around launch week, so the split, stated plainly:

- **Marketing handoff: short and plain-language.** What shoppers see, preview/live status, launch date. Zero logs, zero commands, zero JSON payloads. Marketing forwards externally, so anything technical in it either confuses the thread or leaks internals. If they need proof of verification, point them at the canary post's customer-visible items — don't paste the verification section itself.
- **QA repro packet: over-specified by design.** Branch, env, literal payloads in integer cents, expected vs. observed, verbatim command output — exactly as written in the July section. QA's failure mode is ambiguity, so detail is the point there.

Same change, opposite information budgets — a Marketing confirmation is the one message that must survive forwarding untouched, and a QA packet is the one message that must answer questions before they're asked. If I catch myself writing a command into a Marketing note, that content belongs in the QA packet or the canary post instead.
