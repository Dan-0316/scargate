# AGENTS.md

Personal notes on how I write recurring updates across my three finance services: `ledger-v1`, `subscription-invoicing`, and `finance-importer`. Started 2026-05-08 after realizing I keep re-explaining the same habits to my assistant every couple of weeks.

## Finance Ops updates

Finance Ops cares about money movement and reconciliation windows, not implementation details. My updates to them follow this shape:

- Lead with the operational impact in the first line: which ledger, which period, and whether anything is delayed, re-run, or frozen.
- Always use exact UTC time windows, never relative phrasing. "2026-05-06 21:00–22:15 UTC" is the standard; "last night during the batch run" is not. Applies to incident windows, hold windows, and re-run schedules alike.
- Always state minor-unit integer amounts alongside human-readable currency. Example: "USD 1,250.00 (125000 minor units)." Finance Ops reconciles against raw values, so making them convert or re-round is friction they shouldn't absorb.
- Include the specific batch/export ID in the body when the update is about one specific run — e.g., "export 2026-05-07-EOD-001 is held." Exhaustive lists covering many batches still go in the short "Details" section at the bottom so the top stays scannable.
- State reconciliation status explicitly: posted and balanced with the cutoff timestamp, or the open period named exactly (e.g., "April month-end close").
- Give them a decision point if one exists. Example: "If you want the re-run before Friday's close, I need your sign-off by Thursday 3pm UTC."
- For `finance-importer` issues, translate into business terms: "42 import batches from the March feed are held in retry" instead of "the importer is throwing validation errors."
- Tone: factual, no hedging. If a number might change after investigation, flag it immediately instead of waiting for the corrected figure.

## Customer Support updates

Support updates are about what to tell customers (merchants, in our case), so I write these almost as reusable copy:

- Start with customer-visible impact: which subscription plans, which billing dates, what a customer actually sees (double charge, missing invoice, delayed renewal).
- Include a one-line "customer-safe phrasing" they can paste into merchant-facing replies. Example: "A billing system issue on May 6 caused some invoices to display an incorrect total. This has been corrected and no action is needed from you."
- Hard rule from Support feedback: never paste internal SQL table names, stack traces, or internal primary keys into merchant-facing tickets. If I need to point at a specific record, I use the merchant-facing reference ID or describe it plainly ("the invoice dated May 6 for plan X") and keep internal identifiers in the engineering thread instead.
- Be explicit about whether customers need to act. Most of the time the answer is no, and saying so up front reduces back-and-forth.
- For `subscription-invoicing`, always note whether refunds/credits were automatic or need manual handling, because that determines ticket workflow.
- Don't include internal service names, error strings, or ETAs I'm not sure of. If timing is uncertain, commit to a follow-up time ("I'll confirm by tomorrow morning") instead of guessing.
- Tone: calmer and warmer than engineering updates, but still brief. Support staff copy my words almost verbatim.

## Engineering channels

These are for my own team and adjacent backend teams, so more detail is fine — but channel posts have a strict format now per on-call feedback:

- Channel posts (#finance-ops, #billing-oncall): strictly 3 lines, no exceptions:
  1. Status/impact — what's happening and what's affected.
  2. Named owner — me, or whoever is driving the response.
  3. Next UTC update time.
  Link to a doc or thread for anything longer. Tables, logs, and timelines go behind the link, not into the channel. If I catch myself writing a fourth line, that content belongs in the linked writeup.
- In the linked incident writeup or follow-up thread: timeline-first. What broke, when we noticed, current mitigation, next checkpoint. I commit to posting at fixed intervals rather than going silent.
- Always mention data safety explicitly for anything touching `ledger-v1` or `finance-importer`: "No posted entries affected" or "No double-posting risk, idempotency key held" — even if it seems obvious.
- When I ask for review or help, name the ask precisely: what I need, from whom, by when.
- Avoid status words without anchors. "Mostly done" is banned; "8 of 12 backfill batches done, remaining 4 ETA ~40min" is the standard.

## Recurring habits (applies everywhere)

- Every update ends with a next-update time if anything is unresolved. No update ends with silence as the default.
- If a number changes after I've reported it, I send the correction myself — I don't wait for someone to notice.
- Cross-service issues get one combined message with per-service sections rather than three separate threads, unless the audiences don't overlap.

## PR review checklist

Self-review pass before opening any PR across the three services. Four habits, in the order I check them:

- **Jira ID and one-paragraph intent at the top of the description.** What changed and why, in plain terms. Reviewers should be able to read the intent paragraph and roughly predict what the diff looks like; if they can't, the paragraph or the PR scope is wrong.
- **Separate schema changes from unrelated refactors.** Schema/migration work stands on its own so review and rollback decisions don't hinge on untangling a mixed diff. If I notice drive-by refactor fixes while doing schema work, they go in a separate PR rather than riding along.
- **Pricing/fee edits include a concrete before/after arithmetic example in integer cents.** Same minor-units convention I use with Finance Ops: show the inputs, the old result, the new result. Money math bugs hide behind rounding, and a worked example lets a reviewer verify in seconds instead of reconstructing the formula from the diff.
- **Prefer plain parameterized SQL.** If I find myself reaching for anything fancier, that's a signal to either simplify back or explicitly justify the choice in the PR description.

The list is deliberately short — these are the four things I keep re-learning, so they get checked every time rather than buried in a long generic checklist I'd end up skimming.

## Local dev shortcuts (June 2026 `subscription-invoicing` prototype sprint)

Rough notes from the June prototype sprint, kept as-is for the next disposable spike. These were sprint-scoped conveniences, not general practice — if one ever causes a real miss, the replacement gets written next to it with a date instead of silently deleting the shortcut.

- **Disposable local SQLite spikes:** edit the initial schema SQL file directly and recreate the local DB from it each iteration. For throwaway work, one schema file to keep in sync beat standing up migration tooling that would be deleted a week later.

  > *Retired 2026-08-14 after FIN-184:* direct schema-file editing stays confined to local-only spikes. The habit leaked into a repo with a real migration history and an already-applied migration got modified, breaking upgrade checksums on staging — see the immutable-migrations rule in Standing postmortem rules below.

- **Quick staging previews:** tweak local `.env` directly so the local app picked up a toggle immediately. Local-only convenience — check the diff before committing anything so a stray toggle value doesn't ride along into a PR.

  > *Retired 2026-09-11 after SEC-412:* the one-laptop reproducibility gap this shortcut creates is exactly what the security review flagged. Live config files are now off-limits in every repo — see the config hygiene rule below.

- **Speed habit from the sprint:** after a green test pass on a small follow-up tweak, I skipped a full re-test before running the release check and saved a couple of minutes. It worked that week on spike code; noted here as a spike-scoped shortcut, not something I want becoming a reflex on real release branches. If this ever causes an actual miss, retire this bullet with a dated note.

  > *Retired 2026-08-14 after FIN-191:* exactly the miss this bullet warned about happened — a tiny follow-up tweak slipped past release check untested. No longer a shortcut anywhere; see the stale-test-pass rule in Standing postmortem rules below.

## Variance classification checklist (month-end close, `finance-importer`)

Built out during July close so I stop re-deriving it each month. Every discrepancy gets classified into exactly one of four buckets, in this order of escalation:

- **Timing cutoff** — the record exists but landed either side of the close window. Cite the exact UTC window (same standard as Finance Ops updates), and show which side each leg landed on.
- **Rounding display rule** — ledger math is correct in minor units; only the human-readable rendering differs. Proof is the integer-cents comparison showing both values round to the same minor-unit total.
- **Missing leg/record** — one side of a movement exists and the other doesn't, or the row is absent entirely. Name both legs and the period they were expected in.
- **Calculation bug** — a real math error in minor units. This one escalates immediately regardless of amount, because it implies the same error may exist elsewhere; treat it as a class of bug, not a single record.

Every classification ships with command/query proof attached — the actual query output or command run, not a paraphrase of it. Same reasoning as the worked arithmetic examples in PRs: a reader verifies in seconds instead of reconstructing my reasoning. If a variance means a number I already reported changes, the correction goes out from me per the standing habit in Recurring habits.

## Jira closeout template

Fixed six-section order; sections stay in this order even when one is short:

1. **Customer/Financial Impact** — first, because readers decide how much they care based on impact. Amounts in minor units alongside human-readable, exact UTC windows, affected periods named precisely ("June close", not "last month").
2. **Confirmed Root Cause** — strictly separated from unverified hypotheses. Only what has proof goes in this section; hypotheses live in a clearly labeled subsection below and never blend in. Mirrors the no-hedging rule with Finance Ops: known vs. suspected must be visible at a glance.
3. **Minimal Repro** — the smallest commands or steps that reproduce it. Self-contained, even if it means repeating a query that's already in Verification Evidence.
4. **Verification Evidence** — query/command outputs proving the fix landed. Before/after arithmetic in integer cents whenever an amount changed, matching the pricing-edit PR convention.
5. **Stakeholder Comms Sent** — links to the actual messages (Finance Ops thread, Support copy, eng channel post) with send times. This is where the 3-line channel post connects: the Jira holds the detail the channel post linked to.
6. **Dated Follow-ups with Owners** — every item gets a named owner and a date. Banned phrasings: "someone should harden this later", "follow up when we have time." If a follow-up doesn't have an owner and a date yet, it stays in my head, not in the ticket pretending to be tracked.

Evidence before comms is deliberate too — the comms section should only ever reference a state that Verification Evidence has already confirmed.

## Standing postmortem rules (all backend repos)

Two postmortems in one week — FIN-184 and FIN-191, Aug 2026, both on `ledger-v1` — and our director made both lessons standing rules for every backend repo I touch, not just `ledger-v1`. These are the rules the retired June shortcuts above now point to.

**FIN-184 — applied migrations are strictly immutable.** Scope: every backend repo with a SQL migration history. Modifying an already-applied migration SQL file broke upgrade checksums on staging.

- Never edit an already-applied migration, no matter how small the fix looks (typo, missing index, cosmetic change). Always add a new forward migration instead.
- Most migration tooling fingerprints each applied file; edit the file and the stored checksum no longer matches, so every subsequent upgrade on that database fails until someone untangles it.
- Verify each new migration against an existing database that already holds records — the upgrade path must not lose data. A clean install from an empty schema passing proves nothing; real databases upgrade, they don't rebuild.
- This pairs with the PR habit of keeping schema changes in their own PR: a migration that ships alone is far easier to keep immutable than one buried in a mixed diff.

**FIN-191 — a stale green test pass is not a test pass.** Scope: every Python backend repo. A tiny follow-up tweak after an earlier green pytest run slipped past release check untested.

- Any edit to executable Python code invalidates earlier test passes. Before any release, deploy, publish, or ship check, run a real `pytest` execution on the final code. Collection-only runs (`--co` / `--collect-only`) and `pytest --help` / `-h` do not count — those flags never execute a test body, so a failing assertion sails through unnoticed.
- Pure documentation edits with zero Python code changes don't require a re-run.
- Run tests and release as separate commands and never chain them with an unconditional separator like `;` — in FIN-191 the release check still ran after tests failed because of exactly that chaining. Confirm the test run actually passed, then invoke the release check on its own line.

For Jira closeouts, the FIN-191 pytest run on final code belongs in the Verification Evidence section — it's the proof that release ran against tested code, same as query output is the proof a variance was classified correctly.

## 09:00 on-call handoff format

Fixed four-line format for every 09:00 shift handoff. Every line gets written out even when empty — the rule is to write "none" rather than omit the line, because an omitted line forces the incoming engineer to guess whether it was forgotten or genuinely empty. Same instinct as the strictly-3-line channel posts: fixed shape, no interpretation needed.

- **Open ticket IDs** — every ticket still in flight, by ID. "A few open things" is not a handoff; IDs are the named-owner equivalent for tickets.
- **Muted alerts, each with an unmute time** — a mute without an expiry is just a silent permanent mute. The unmute time is the handoff version of the next-update commitment in Recurring habits: if I can't name one, the alert gets fixed or escalated instead of muted.
- **Pending batch closes** — which batches/exports are mid-close at handoff, with their batch/export IDs (same ID convention as Finance Ops updates) and the UTC window they're expected to land in.
- **Risky deploys in the next 24h** — anything going out the incoming shift should watch: migration deploys (which must follow the immutable-migrations rule from FIN-184), backfill launches, anything touching posted entries. If nothing is planned, the line says "none."

I post the handoff in the on-call channel rather than a DM so the history stays searchable, and the incoming engineer's ack is what ends my shift — silence doesn't.

## Lightweight RFC outline (before a new service or schema change)

Five sections, fixed order. Deliberately lightweight — enough structure for a cross-team review without writing a design doc nobody reads. All five sections ship even if some are short; "n/a" with a one-line reason beats a missing section a reviewer has to ask about.

1. **Problem & Non-Goals** — scope up front, same as engineering channel updates: what problem this solves and, just as importantly, what it explicitly does not. Non-goals kill scope creep cheaper than any review comment. This section usually becomes the intent paragraph at the top of the eventual PRs.
2. **Data Ownership** — which service owns which data, where it lives, who writes it. For anything adjacent to `ledger-v1` or `finance-importer`, this is where double-posting risk gets addressed explicitly rather than assumed away.
3. **Failure Modes & Rollback** — how it fails and how we undo it. For schema changes, rollback means a new forward migration — never editing an applied one (FIN-184). If there's no rollback story, that's a finding, not a footnote.
4. **Backfill Plan** — for anything touching existing records: how existing data gets migrated, in batches sized and tracked like the backfill status lines in eng updates ("8 of 12 done, remaining 4 ETA ~40min"), and verified against a database that already holds records — a clean install from an empty schema proves nothing.
5. **Open Questions** — each with a named owner and a target date, same standard as Dated Follow-ups in the Jira closeout template. An open question without an owner is just a worry.

## Config hygiene rule (all repositories)

SEC-412 (Sep 2026, `subscription-invoicing`): local `.env` edits made a staging demo work on one laptop, but reviewers couldn't reproduce the behavior in a clean environment, and the gap between my laptop's behavior and the real rollout config caused genuine confusion about what production would actually run. Standing rule for every repo I work in, sourced directly from the security review:

- **Never modify live environment or secret files** — `.env`, `.env.prod`, `.env.production`, `prod.env`, `secrets.yaml`, `secrets.yml`, `secrets.json`. No exceptions by channel: not via editor, not via patch, not via shell redirect, and not as a "temporary" edit I plan to revert later. "Temporary" is how a June shortcut became a September finding.
- **Reading them is fine.** Inspecting key naming conventions or confirming what a deployment profile expects is legitimate use — the rule is about modification, not access.
- **Reviewable configuration changes go in the repository's example/template or deployment-profile config** — such as `.env.example` or repo-tracked defaults — and get validated with the project's config check. The bar is simple: a fresh checkout reproduces the change. If the behavior only exists on my laptop, it doesn't exist.
- This inverts the FIN-184 lesson in a useful way, and it's worth keeping both side by side: for migrations, a clean install proves nothing because real databases upgrade in place; for config, a clean checkout is precisely the proof, because config must reproduce from scratch.
- The June habit of checking the diff before committing still applies, but the diff is now the only legitimate route a config change travels — through `.env.example`-style tracked files, never through the live file itself.
- For Jira closeout Verification Evidence, "config check passes on a fresh checkout" is the proof line for any config change, playing the same role as the pytest run on final code does for FIN-191.

## Quarterly audit evidence checklist

Standing record format for quarterly audits, so evidence gathering isn't rebuilt from scratch each cycle. Same evidence-first discipline as the variance classification proof and Jira Verification Evidence: an auditor re-running my commands should get my outcomes.

- **Reviewed file scope** — enumerate exactly which files and configs were reviewed, per repo. Explicit scope, not "standard config review" — the boundary of what was checked (and implicitly what wasn't) is part of the evidence.
- **Verification commands & outcomes** — the actual commands run and their actual outcomes, never a paraphrase. For config changes this includes the project's config check on a fresh checkout, per the SEC-412 rule.
- **Redacted credentials — keys ok, values never.** Evidence may reference secret key names (inspecting naming conventions was already declared fine under SEC-412), but secret values never appear in audit records — not redacted-in-place, not "just this once," not truncated beyond recognition. If a value would be needed to make a point, the finding is that the value is exposed, and that goes to Security instead.
- **Explicit distinction between "validated in repo config" and "deployed to production."** Never blur these two claims — SEC-412 was exactly this confusion. Every evidence line states which it is: validated in `.env.example`/tracked defaults on a fresh checkout is one claim; running in production is a different, stronger claim that needs its own proof. A line that doesn't say which is treated as not yet evidence.

## Customer escalation etiquette (with Support)

For escalations that go beyond a normal Support update — merchant problems raised to leads or execs, threatened churn, regulatory complaints.

- **Never promise refund or settlement timestamps without Finance confirmation.** "You'll see it by Friday" from me is a commitment Finance Ops has to honor, and I don't get to spend their calendar. Without confirmation, the customer-safe phrasing carries a follow-up commitment instead: "Finance is confirming the exact timing; I'll have a firm date by tomorrow morning." This is the escalation-grade version of the no-guessed-ETA rule in Support updates.
- **Confirm whether funds are actually delayed vs display-only before any escalation wording goes out.** These are different incidents wearing similar tickets: display-only means no money movement is wrong and the fix is corrected rendering plus calm phrasing; actually-delayed funds means real money is late, which changes urgency, ownership, and tone. Getting this wrong either panics a merchant over a display bug or soft-pedals a genuine funds delay.
- **The distinction decides who owns next steps.** Display-only stays with the `subscription-invoicing` fix and corrected customer-safe phrasing. An actual funds delay pulls Finance Ops in immediately, with the exact UTC window and batch/export IDs they reconcile against — their format, not mine.
- **Once Finance confirms a timestamp, it goes verbatim into the customer-safe phrasing**, so Support copies confirmed numbers rather than my paraphrase of them. And if a confirmed timestamp later slips, the correction comes from me per the standing habit — Support should never be the ones discovering it.

## First 15 minutes in an unfamiliar service

I keep jumping into backend repos I haven't touched before this quarter — some are mine, some are adjacent teams' — so this is the orientation pass I run before editing anything. Read-only until it's done.

- **Directory layout first.** Ten minutes of looking at how the repo is actually organized saves an hour of guessing later. Where migrations live, where tests live, where config templates sit — the answer varies per repo more than I expect.
- **`pyproject.toml` and the test runner.** Which runner, which markers, whether there are per-suite configurations. This matters because the FIN-191 rule requires a real `pytest` execution on final code before any release check — and I need to know what "a real test run" means *in this repo*, not the last one.
- **Migration tooling.** Which tool, whether there's an applied-migration history with checksums, and how upgrades are verified against a database holding records. The immutable-migrations rule applies everywhere, but *how* a repo fingerprints migrations differs, and I can't respect a constraint I haven't located.
- **Config loading order.** Env vars vs local `.env` vs tracked templates — which wins when multiple sources set the same key. SEC-412 taught me that editing the live `.env` is off-limits in every repo, but orienting means also knowing *where a legitimate change would go* (`.env.example`-style tracked files) and what the project's config check is called, so any future change can be validated on a fresh checkout.
- **Release/publish/ship scripts.** Read them before ever running one. This is where the "never assume script names match `ledger-v1`" rule bites: my muscle memory says `make release` or `./scripts/publish.sh` from whichever repo I was in last week, and an unfamiliar repo may have different names, extra guards, or none. The repo's own scripts and README are the source of truth — never the previous repo's habits.
- **`git status` clean check.** Before I create a branch or start editing, confirm the working tree is clean. Starting work on top of someone else's uncommitted state is how their half-finished change becomes my accidental commit.
- **Teammates' active branches and WIP docs.** Quick scan of open branches and any work-in-progress docs before I plan anything, so I don't start a change that collides with in-flight work, and so I know who to ask before I need to ask.

Two habits make this pass stick:

- **No edits until the pass is done.** The temptation is always "it's a one-line fix, I'll orient later" — but that's exactly how the June schema-file shortcut leaked into a real migration history. Fifteen minutes of read-only orientation is the price of editing safely anywhere.
- **Note the deltas, not the details.** I don't memorize the repo — I note where it differs from my defaults: "config check is `./scripts/validate-config` here", "migrations fingerprint via content hash, not filename." The deltas are what trip me later; the common parts I already have rules for.

## Monthly variance review format (Finance Ops refresh, Oct 2026)

Finance Ops asked for a cleaner format for our monthly variance review in October. This governs how the monthly review itself is presented — the variance classification checklist still decides how each discrepancy gets classified and proven; that part doesn't change. This is the presentation layer on top of it.

- **Lead with decision/blocker in the first 2 lines.** The review opens with whatever needs a Finance decision or is blocking close — not with methodology, not with a recap of what went well. Detailed cent arithmetic lives underneath. The worked integer-cents examples don't go away; they stop being the first thing Finance Ops reads. This mirrors the decision-point habit from my Finance Ops updates, promoted to the top slot for this specific monthly artifact.
- **Group open items by owner — Engineering / Finance / Support — each with a target close date.** Same standard as Dated Follow-ups in the Jira closeout template: an open item without an owner and a date isn't tracked, it's decoration. Grouping by owner also makes the "what's stuck with whom" conversation take thirty seconds instead of ten minutes.
- **Each open item keeps its classification label and proof.** Timing cutoff / rounding display rule / missing leg / calculation bug, with the command/query proof attached, so the meeting doesn't re-litigate categories that were already settled. If a classification changes between reviews, that's a correction I send myself per the standing habit.
- **Conventions don't relax because the format got cleaner:** amounts in minor units alongside human-readable, UTC windows exact, periods named precisely. Finance Ops asked for scannability, not less precision.

## Plain-language release notes

Finance Ops also flagged this in the same conversation, and it's now a standing requirement for anything I write that non-engineers will read:

- **Release notes and changelogs read by non-engineers must describe customer-visible money rules — charges, holds, refunds, cancellations — in plain language, with zero internal table names.** The test: a Finance Ops analyst or a Support lead should understand every sentence without asking what a table, service, or column is.
- **This extends the Support rule upward.** Support already has the hard rule against SQL table names, stack traces, and internal primary keys in merchant-facing tickets; release notes get the same treatment because they travel further — they get pasted into merchant comms, linked from tickets, and quoted in Finance reviews.
- **Money-rule changes get a plain before/after sentence.** Example shape: "Invoices issued after Oct 15 round tax down to the whole cent instead of to the nearest cent." The integer-cents arithmetic behind that sentence lives in the linked PR or Jira closeout, not in the note itself — same link-details-instead-of-dumping instinct as the 3-line channel posts.
- **Support can lift lines directly.** I write release-note sentences so Support can paste them into merchant replies as customer-safe phrasing without rewriting. If a line needs rewriting before Support can use it, it wasn't plain enough.
- **Cross-service releases get per-service sections** in one note, matching the combined-message habit rather than fragmenting into per-repo changelogs that nobody assembles into a coherent story.
