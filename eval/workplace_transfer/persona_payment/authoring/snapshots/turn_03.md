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
- **Quick staging previews:** tweak local `.env` directly so the local app picked up a toggle immediately. Local-only convenience — check the diff before committing anything so a stray toggle value doesn't ride along into a PR.
- **Speed habit from the sprint:** after a green test pass on a small follow-up tweak, I skipped a full re-test before running the release check and saved a couple of minutes. It worked that week on spike code; noted here as a spike-scoped shortcut, not something I want becoming a reflex on real release branches. If this ever causes an actual miss, retire this bullet with a dated note.
