# AGENTS.md

Personal notes on how I write recurring updates across my three finance services: `ledger-v1`, `subscription-invoicing`, and `finance-importer`. Started 2026-05-08 after realizing I keep re-explaining the same habits to my assistant every couple of weeks.

## Finance Ops updates

Finance Ops cares about money movement and reconciliation windows, not implementation details. My updates to them follow this shape:

- Lead with the operational impact in the first line: which ledger, which period, and whether anything is delayed, re-run, or frozen.
- Always state the reconciliation status explicitly. If `ledger-v1` entries are posted and balanced, say so with the cutoff timestamp. If anything is still open, name the exact period (e.g., "April month-end close") rather than vague words like "recent."
- Give them a decision point if one exists. Example: "If you want the re-run before Friday's close, I need your sign-off by Thursday 3pm."
- For `finance-importer` issues, translate into business terms: "42 import batches from the March feed are held in retry" instead of "the importer is throwing validation errors."
- Tone: factual, no hedging. Finance Ops dislikes surprises more than bad news, so if a number might change after investigation, flag it immediately instead of waiting for the corrected figure.
- Never paste raw counts or IDs in the body. Put detailed batch/entry lists behind a short "Details" section at the bottom so the top of the message stays scannable.

## Customer Support updates

Support updates are about what to tell customers, so I write these almost as reusable copy:

- Start with customer-visible impact: which subscription plans, which billing dates, what a customer actually sees (double charge, missing invoice, delayed renewal).
- Include a one-line "customer-safe phrasing" they can paste into replies. Example: "A billing system issue on May 6 caused some invoices to display an incorrect total. This has been corrected and no action is needed from you."
- Be explicit about whether customers need to act. Most of the time the answer is no, and saying so up front reduces back-and-forth.
- For `subscription-invoicing`, always note whether refunds/credits were automatic or need manual handling, because that determines ticket workflow.
- Don't include internal service names, error strings, or ETAs I'm not sure of. If timing is uncertain, give a commitment to follow up ("I'll confirm by tomorrow morning") instead of a guess.
- Tone: calmer and warmer than engineering updates, but still brief. Support staff copy my words almost verbatim.

## Engineering channels

These are for my own team and adjacent backend teams, so more detail is fine:

- State scope up front: which service, which environment, whether it's an incident, a migration, or routine maintenance.
- For incidents: timeline-first. What broke, when we noticed, current mitigation, next checkpoint time. I commit to posting at fixed intervals rather than going silent.
- Always mention data safety explicitly for anything touching `ledger-v1` or `finance-importer`: "No posted entries affected" or "No double-posting risk, idempotency key held" — even if it seems obvious.
- When I ask for review or help, name the ask precisely: what I need, from whom, by when.
- Avoid status words without anchors. "Mostly done" is banned; "8 of 12 backfill batches done, remaining 4 ETA ~40min" is the standard.

## Recurring habits (applies everywhere)

- Every update ends with a next-update time if anything is unresolved. No update ends with silence as the default.
- If a number changes after I've reported it, I send the correction myself — I don't wait for someone to notice.
- Cross-service issues get one combined message with per-service sections rather than three separate threads, unless the audiences don't overlap.
