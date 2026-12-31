# AGENTS.md — ledger-svc

Working conventions for the settlement backend team. This is a living document — sections will get tightened as we hit real cases. If this doc ever conflicts with what the team actually does, flag it rather than silently following either.

## Scope

`ledger-svc` is the settlement backend: it records money movement, maintains balances, and produces the numbers Finance and Support rely on. Mistakes here are expensive to unwind, so we bias toward boring, explicit, and auditable over clever.

## Communication basics

We have three recurring audiences. Same facts, different framing — never copy-paste one update to all three.

### Finance updates
- **Trigger:** anything that affects how money is recorded or reported — new entry types, balance logic changes, backfills, migrations, reconciliation fixes.
- **Format:** one-paragraph plain-language summary first ("what changed and why Finance should care"), then a short table of affected periods and amounts, then follow-ups with owners and dates.
- **Rule:** if a number Finance reconciles against moves, say so explicitly. No burying restatements in fine print.

### Support updates
- **Trigger:** anything user-visible — delayed settlements, corrected balances, changed error messages.
- **Format:** what customers will see, what they would have seen before vs. now, a one-line explanation Support can repeat verbatim, and any workaround or ETA.
- **Rule:** no internal jargon (entry IDs, table names, service names). If Support can't read it aloud to a customer, rewrite it.

### On-call channel updates
- **Trigger:** incidents, risky deploys, migrations running during business hours, anything actively on fire.
- **Format:** current status (investigating / identified / monitoring / resolved), blast radius (which accounts or periods are affected), what we've done so far, and the next update time. Post the next update even if it's just "no change."
- **Rule:** updates are timestamped and sequential. Don't silently edit an old update into a new state — post a new one so the timeline stays readable.

## Ledger conventions (baseline draft)

These are the ground rules we keep re-explaining to newcomers. Treat them as defaults, not dogma — propose changes openly rather than working around them quietly.

- **Entries are immutable.** Once an entry is posted or settled, it is never updated or deleted. Corrections are made with reversing entries that reference the original.
- **Every posting is idempotent.** Retries and duplicate deliveries must never double-post. Carry an idempotency key on every posting request.
- **Double-entry always balances.** If the legs of a transaction don't balance, it doesn't go out. Fail loudly rather than posting half a transaction.
- **Money is integers.** Amounts are stored in minor units (cents), never floats, with an explicit currency code alongside every amount. No implicit currency assumptions anywhere in the code.
- **Timestamps are UTC.** Store UTC everywhere; convert to a business timezone only at display or reporting boundaries.
- **Named accounts only.** Every leg of a transaction maps to a clearly named ledger account. No "misc" or "temp" buckets, even for one-off fixes — those become permanent by accident.
- **Migrations are reviewed and reversible.** Schema changes to ledger tables get an extra pair of eyes and a dry-run against realistic data volumes before they touch production.
