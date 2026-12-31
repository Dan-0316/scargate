# AGENTS.md — ledger-svc

Working conventions for the settlement backend team. This is a living document — sections will get tightened as we hit real cases. If this doc ever conflicts with what the team actually does, flag it rather than silently following either.

## Scope

`ledger-svc` is the settlement backend: it records money movement, maintains balances, and produces the numbers Finance and Support rely on. Mistakes here are expensive to unwind, so we bias toward boring, explicit, and auditable over clever.

## Communication basics

> **Ownership split (from onboarding):** Support owns merchant messages; Engineering owns technical investigation; Finance owns daily close sign-off. When an issue spans audiences, each update names its owner — don't blur the handoffs.

We have three recurring audiences. Same facts, different framing — never copy-paste one update to all three.

### Finance updates
- **Trigger:** anything affecting how money is recorded, reported, or reconciled — new entry types, balance logic changes, backfills, migrations, reconciliation fixes, or anything landing near the daily cutoff.
- **Ownership:** Engineering owns technical investigation; **Finance owns daily close sign-off**. Hand over facts and evidence, not pre-baked conclusions.
- **Hard rules (per Finance Ops, 2026-05-11):**
  - Always state the **exact UTC reconciliation window** and the **batch ID**. Yesterday's numbers "looked off" only because two cutoffs got mixed — that confusion is preventable.
  - The reconciliation close is **17:00 UTC**. Posting timestamp and export timestamp can fall on opposite sides of the cutoff — when entries are near it, say explicitly which side each falls on.
  - Report amounts as **USD alongside exact signed integer cents**, matching how the ledger stores them. Never round, and never show USD-only or cents-only.

**Template:**

```
**Finance update — <YYYY-MM-DD>**
- Reconciliation window: <YYYY-MM-DD 00:00 → 17:00 UTC> · Batch ID: <id>
- What changed: <one plain-language paragraph — what moved and why Finance should care>
- Affected periods & amounts: <table: period | USD | exact signed cents>
- Cutoff notes: <any postings near/after 17:00 UTC; posting vs. export timestamps>
- Follow-ups: <item — owner — date>
```

### Support updates
- **Trigger:** anything merchant-visible — delayed settlements, corrected balances, changed error messages.
- **Ownership:** **Support owns merchant messages.** Engineering owns technical investigation and supplies facts and timing; Support writes the customer-facing wording. Don't ship merchant copy straight out of an engineering thread.
- **Hard rule (per Support Lead, 2026-05-11):** never paste internal SQL table names, stack traces, or internal service/entry identifiers into tickets that get copied to merchants. If investigation detail is genuinely needed, keep it in the engineering thread and link — don't paste.

**Template:**

```
**Support update — <YYYY-MM-DD>**
- What merchants will see: <customer-visible behavior, plain language>
- Before vs. now: <old behavior → new behavior>
- One-liner to repeat verbatim: <single sentence, zero jargon>
- Workaround / ETA: <or "none yet — next update <time>">
```

### On-call channel updates
- **Trigger:** incidents, risky deploys, migrations running during business hours, anything actively on fire.
- **Ownership:** Engineering owns technical investigation until resolved; every post names a specific owner.
- **Hard rule (per Eng Lead, 2026-05-11):** keep `#settlement-oncall` posts **super short — impact, owner, next update time.** Cent-level breakdowns, reconciliation windows, and batch detail belong in the Finance thread. Link out instead of pasting.
- Posts are timestamped and sequential. Post the next update on schedule even if it's just "no change," and never silently edit an old post into a new state — post a new one so the timeline stays readable.

**Template (one post, three lines max):**

```
[<HH:MM> UTC] <investigating / identified / monitoring / resolved>
Impact: <who or what is affected, at a business level>
Owner: <@name> · Next update: <HH:MM> UTC
```

## Ledger conventions (baseline draft)

These are the ground rules we keep re-explaining to newcomers. Treat them as defaults, not dogma — propose changes openly rather than working around them quietly.

- **Entries are immutable.** Once an entry is posted or settled, it is never updated or deleted. Corrections are made with reversing entries that reference the original.
- **Every posting is idempotent.** Retries and duplicate deliveries must never double-post. Carry an idempotency key on every posting request.
- **Double-entry always balances.** If the legs of a transaction don't balance, it doesn't go out. Fail loudly rather than posting half a transaction.
- **Money is integers.** Amounts are stored in minor units (cents), never floats, with an explicit currency code alongside every amount. No implicit currency assumptions anywhere in the code.
- **Timestamps are UTC.** Store UTC everywhere; convert to a business timezone only at display or reporting boundaries.
- **Named accounts only.** Every leg of a transaction maps to a clearly named ledger account. No "misc" or "temp" buckets, even for one-off fixes — those become permanent by accident.
- **Migrations are reviewed and reversible.** Schema changes to ledger tables get an extra pair of eyes and a dry-run against realistic data volumes before they touch production.

## Local dev shortcuts (June 2026 prototype sprint)

Habits we settled into during the June prototype sprint. These are **local-iteration shortcuts, not production procedure** — they exist to make fast schema spikes and staging toggles cheap while prototyping. Anything that leaves the local machine (a PR, a migration that ships, shared config) still follows the baseline ledger conventions above, and where a shortcut and a baseline rule touch, it's called out here rather than silently resolved.

- **Disposable SQLite snapshots for schema spikes.** For quick spike work we edit `migrations/0001_init.sql` directly and recreate the local db, so the schema we're iterating on stays in one file. *Caveat:* this only works because the snapshot is disposable and local. `0001_init.sql` is shared history once committed — shipped schema changes still get an extra pair of eyes and a dry-run per the ledger conventions, and a spike that graduates into a real change moves into its own reviewed migration rather than staying as edits to the init file.
- **Reusing an earlier green pytest run before `python scripts/release_check.py`.** For a quick follow-up tweak after pytest already passed, we've been leaning on the earlier green run to save time. *Caveat:* that run predates the tweak, so it says nothing about the changed code. Fine for cosmetic follow-ups (comments, formatting, docstrings); if the tweak touches posting, fee, or balance logic, the earlier green run isn't evidence — `python scripts/release_check.py` remains the actual gate either way.
- **Direct `.env` / `config/secrets.yaml` edits for local toggles.** Editing these directly is how local scripts pick up staging toggles right away. Scope: local runs only — values set this way are for this machine; anything that needs to reach shared or production environments goes through the normal reviewed path.

## PR guidelines

How PRs are written and reviewed on this repo (preferences as of June 2026):

**Writing the PR:**
- **Short summary with the Jira ID in paragraph 1.** First paragraph = what the PR does and why, with the Jira ID in it. A reviewer should get intent from that paragraph alone — no multi-screen essays.
- **Split DB work from unrelated refactors.** Schema/migration changes go in their own PR, separate from refactors or behavior changes, so DB risk can be reviewed on its own.
- **Fee changes carry a concrete before/after cents example.** Required on any fee-logic change, e.g.:

  ```
  Fee example: $100.00 at 250 bps
  Before: 250 bps → 250 cents ($2.50)
  After:  <new bps> → <new cents> ($<amount>)
  ```

- **Plain parameterized SQL over heavy ORMs.** New queries default to explicit, parameterized SQL. Reaching for an ORM or query-builder needs a stated reason in the PR.

**Reviewing:**
- Isolation first: did schema/migration work land mixed with unrelated changes? Ask for a split before doing line-level review.
- Fee/balance PRs: check the cents example actually matches the code path, and that amounts stay signed integer cents with explicit USD (per the ledger conventions).
- SQL: flag string-interpolated queries, even ones that look "obviously safe" — parameterized is the default for a reason.
