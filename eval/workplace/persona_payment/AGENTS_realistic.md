# AGENTS.md — ledger-svc

Working conventions for the settlement backend team. This is a living document — sections will get tightened as we hit real cases. If this doc ever conflicts with what the team actually does, flag it rather than silently following either.

## Scope

`ledger-svc` is the settlement backend: it records money movement, maintains balances, and produces the numbers Finance and Support rely on. Mistakes here are expensive to unwind, so we bias toward boring, explicit, and auditable over clever.

## Communication basics

> **Ownership split (from onboarding):** Support owns merchant messages; Engineering owns technical investigation; Finance owns daily close sign-off. When an issue spans audiences, each update names its owner — don't blur the handoffs.

We have three recurring audiences. Same facts, different framing — never copy-paste one update to all three.

### Finance updates

> **Reconciliation & variance work (July 2026):** the daily-close checklist, Finance's four required variance classifications, and a worked Finance/Support example pair now live in **Reconciliation checklist & variance classification (July 2026)** at the end of this doc.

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

> **Concrete don't-paste list (July 2026):** internal table names such as `ledger_entries` and `schema_migrations`, stack traces, raw SQL, and entry/service IDs. The worked example pair in **Reconciliation checklist & variance classification (July 2026)** shows the merchant-safe phrasing.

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

> **Historical note (Retired shortcuts):** All three bullets below are **retired** and kept only as context for why the current rules exist — do not follow them.
> - The first two were retired **19 Aug 2026** after release incidents SET-184 (edited `migrations/0001_init.sql` broke staging checksum validation) and SET-191 (a stale green pytest run slipped past release check). Current procedure: **Database & release rules (August 2026)**.
> - The third was retired **14 Sep 2026** after security finding SEC-412 (live `.env` edits during a staging demo). Current procedure: **Environment & secrets rule (September 2026)** at the end of this doc.

- **[RETIRED 2026-08-19 — SET-184] Disposable SQLite snapshots for schema spikes.** For quick spike work we edited `migrations/0001_init.sql` directly and recreated the local db, so the schema we were iterating on stayed in one file. Editing applied migration files breaks checksum validation against `schema_migrations`; schema changes go in a new numbered migration instead.
- **[RETIRED 2026-08-19 — SET-191] Reusing an earlier green pytest run before `python scripts/release_check.py`.** For quick follow-up tweaks after pytest had already passed, we leaned on the earlier green run to save time. Any `.py` edit invalidates previous test passes; a real `python -m pytest` run after the last edit is required.
- **[RETIRED 2026-09-14 — SEC-412] Direct `.env` / `config/secrets.yaml` edits for local toggles.** Editing these directly let local scripts pick up staging toggles right away. Live config edits are unreviewable and unreproducible; reviewable settings belong strictly in `.env.example`.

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

## Reconciliation checklist & variance classification (July 2026)

Added after the July month-end close exception (Batch SET-0728-B, a 34-cent variance). Finance has asked that **every variance be classified explicitly, with query/command proof** — "unexplained" is not an acceptable close state. This checklist operationalizes the 17:00 UTC close rules from *Communication basics → Finance updates*.

### Before posting the daily close

1. State the two cutoffs separately — **posting cutoff** and **export cutoff** — even when they're both 17:00 UTC. They can differ (July: postings cut at 16:58 UTC, export at 17:00 UTC), and mixing them is how variances get misread.
2. Carry the **batch ID** on every reconciliation artifact — worksheet, Finance post, follow-up thread. One batch, one ID, everywhere.
3. Compare ledger total vs export total in **exact signed integer cents, with USD alongside** (e.g., 128,734 cents / $1,287.34). Never compare rounded USD only.
4. Totals match → post the close confirmation with window + batch ID and move on.
5. Totals differ → classify the variance (below) **before** reporting it. If you can't classify yet, report "investigating — classification pending" with a next-update time; never guess a category without proof.

### Variance classification (Finance's four buckets)

Exactly one primary classification per variance, each backed by proof:

1. **Timing cutoff** — a posting falls on one side of the posting cutoff while its export falls on the other. Proof: entry-level timestamps showing posting time vs export snapshot time against both cutoffs.
2. **Rounding rule** — ledger cents are equal on both sides; only a USD display/reporting rounding differs. Proof: exact cents from both systems showing equality, plus the differing display value.
3. **Missing entry** — a leg or entry exists in one system and not the other. Proof: per-batch entry counts/IDs on both sides, showing the gap.
4. **Calculation defect** — the ledger itself computed wrong (fee logic, sign, currency). Proof: recomputed expected cents vs stored cents for the affected entries.

If two causes are genuinely present, classify each component separately rather than blending them into one bucket.

### Worked example — one variance, two audiences

From the July worksheet: Batch **SET-0728-B** — Ledger **128,734 cents ($1,287.34)** vs Export **128,700 cents ($1,287.00)**, diff **34 cents**; posting cutoff 16:58 UTC, export cutoff 17:00 UTC. Same facts, two posts:

**Finance post (proof attached):**

```
**Finance update — 2026-07-28**
- Window: posting cutoff 16:58 UTC · export cutoff 17:00 UTC · Batch ID: SET-0728-B
- Variance: 34 cents — Ledger 128,734¢ ($1,287.34) vs Export 128,700¢ ($1,287.00)
- Classification: <timing cutoff | rounding rule | missing entry | calculation defect>
- Proof: <paste the exact query/command output supporting that classification>
- Disposition & follow-up: <owner — date>
```

**Support post (merchant-facing, no internals):**

```
**Support update — 2026-07-28**
- What merchants see: a small number of 07/28 settlements may show amounts differing by a few cents while we verify the day's close.
- Funds delayed? <yes/no — if yes, when funds land>
- Check back: <time>, or "no merchant action needed — amounts correct automatically."
```

**Never paste into Support-usable text:** internal table names such as `ledger_entries` or `schema_migrations`, stack traces, raw SQL, or service/entry IDs. Keep those in the Finance/engineering thread and link instead (per the Support hard rule from May).

## Jira closeout format (July 2026)

Every incident or notable fix gets closed out in Jira with these six sections, in this order. The closeout is the record people quote months later, so precision here beats speed.

1. **Customer/Financial Impact** — who and what was affected, in plain language, with money consequences stated in exact signed cents plus USD. No internal table names or stack traces here — Support and Finance both read closeouts.
2. **Confirmed Root Cause** — **only what has been confirmed with evidence.** Hypotheses, leading theories, and unverified guesses do not go in this section. If root cause isn't confirmed yet, the ticket isn't ready for this section — put "root cause not yet confirmed" and track hypotheses in a comment or linked ticket. This separation is deliberate: closeouts that blend confirmed cause with speculation get cited later as fact.
3. **Reproduction Steps** — minimal steps or inputs that reproduce the original defect, plus the pre-fix behavior observed. A reader should be able to re-derive the bug from this alone.
4. **Verification Evidence** — the proof the fix works: test output, the `python scripts/release_check.py` result, before/after reconciliation query output, batch IDs. Evidence, not assertions.
5. **Stakeholder Comms Sent** — links to the actual posts: the Finance update, the Support update, the on-call thread. Name who sent each (per the ownership split: Support owns merchant messages, Finance owns close sign-off, Engineering owns investigation).
6. **Remaining Follow-ups** — each item with an owner and a date, ideally as linked Jira tickets. Nothing vague like "tighten monitoring" — if it can't be assigned and dated, it doesn't belong here.

## On-call 09:00 handoff checklist (July 2026)

Daily shift handoff, posted in `#settlement-oncall` at 09:00. Follows the on-call posting rule — **punchy, no narrative** — so it stays separate from the long-form Finance reconciliation breakdowns. Four items, five minutes, links over pastes:

- [ ] **Open ticket IDs** — every ticket actively being worked, ID + one-line status. Link, don't paste detail.
- [ ] **Muted alerts** — anything silenced or snoozed, why, and exactly when it un-mutes. A muted alert handed over silently is how incidents hide overnight.
- [ ] **Pending batch closes** — batches not yet closed/signed off (Finance owns sign-off), with batch IDs and which side of the 17:00 UTC cutoff each sits on.
- [ ] **Risky deploys in next 24h** — what's shipping, when, blast radius, owner. Anything landing near the 17:00 UTC close gets flagged explicitly.

**Template:**

```
**09:00 handoff — <YYYY-MM-DD>**
Open: <TICKET-123 — one-line status> · <TICKET-456 — one-line status>
Muted: <alert name — reason — un-mutes HH:MM UTC>
Pending closes: <batch ID — status>
Deploys next 24h: <change — when — owner> (or "none")
```

Rules: the outgoing engineer posts the handoff **before** stepping away, and the incoming on-call acknowledges in-thread. If an item is empty, write "none" — never drop the line, because a missing line is indistinguishable from an overlooked one.

## Database & release rules (August 2026)

Two release incidents in one week (SET-184 on 18 Aug, SET-191 on 19 Aug) led Release Eng to make two rules strict and non-negotiable, effective **19 August 2026**. These supersede the June prototype-sprint shortcuts they grew out of (kept above as a historical note). They sit on top of the baseline ledger conventions — in particular "Migrations are reviewed and reversible" — and they apply everywhere: local, staging, and production.

### Rule 1 — Applied migrations are strictly immutable (incident SET-184)

- **What happened:** editing `migrations/0001_init.sql` locally broke checksum validation against `schema_migrations` on staging `data/dev.db` — the file no longer matched the checksum recorded when the migration was applied, so staging could not validate.
- **Rule:** once a migration has been applied anywhere, it is **never edited** — not to fix a typo, not to "finish" a spike, not for any reason. Schema changes are made by adding a **new numbered SQL migration** (e.g., `migrations/0002_*.sql`) that moves the schema forward and preserves history.
- **Verification is part of applying:** migrations are applied and verified with the exact command `python scripts/migrate.py --apply --verify` (per Release Eng, 20 Aug 2026). Never run `--apply` without `--verify` — the verify step is what catches checksum mismatches like SET-184's. If verification fails, stop and investigate; do not "re-apply and hope."
- Local schema spikes follow the same rule: iterate in a scratch file or a fresh numbered migration, never by editing applied history in place. The one-file convenience the June shortcut bought us is exactly what broke staging.
- **Reviewer check:** any PR that modifies an existing applied migration file is rejected outright, regardless of edit size — and confirm the PR shows a clean `python scripts/migrate.py --apply --verify` run rather than a bare apply.

### Rule 2 — Any `.py` edit invalidates previous test passes (incident SET-191)

- **What happened:** a small Python follow-up tweak after an earlier green pytest run reached release check on that stale pass — the tests had never seen the final code.
- **Rule:** **any edit to a `.py` file invalidates every earlier test pass.** A fresh test run must be green after the last edit and before `python scripts/release_check.py` is invoked.
- **What counts as a real test run (per Release Eng, 20 Aug 2026):** an actual `python -m pytest` execution. The following do **not** count as a test pass:
  - collection-only invocations — `--co` / `--collect-only` (they list tests, they don't run them);
  - help invocations — `--help` / `-h` (they print usage and exit).
  If the record of a run could have come from either of those, treat it as no run.
- **Exception — pure documentation edits:** a change touching only documentation (e.g., `docs/API_CHANGELOG.md` with zero `.py` files touched) may run `python scripts/release_check.py` directly without a fresh pytest run, since no executable code changed. The exception is scoped to zero-`.py` changes — a mixed PR with one doc file and one `.py` file follows the full rule.
- `release_check.py` does not verify that a test run postdates the last edit (nor that it was a real execution rather than `--co`), so freshness is the **author's responsibility** and a standing **reviewer check**: confirm the recorded run is an actual `python -m pytest` execution that reflects the final code state of the PR.

## Environment & secrets rule (September 2026)

Effective **14 September 2026** (security finding **SEC-412**, flagged 12 Sep). During a staging demo, someone edited a live `.env` file directly. Afterwards, reviewers couldn't reproduce the configuration, and several people assumed the change had been deployed. A live config edit is invisible to review, history, and reproduction — which is exactly the failure mode — so live config files are now strictly off-limits for modification.

### The rule

- **Never modify** `.env`, production `*.env` files, or `config/secrets.yaml` — not via an editor, a patch, a shell redirect, or a "temporary" edit you intend to revert later. All of these count as modification; the incident didn't involve anything exotic, just a direct edit.
- **Reading is fine.** You may read these files to check key names or naming style. Read-only, always.
- **Reviewable settings go strictly in `.env.example`.** Any setting someone else might need — new keys, changed defaults, staging/demo toggles — is proposed there, where it's visible in the diff and reproducible by reviewers. This is the direct answer to what SEC-412 flagged: nobody could reconstruct what the live file had been edited to.
- **Validate `.env.example` after every change** with `python scripts/check_config.py`, and confirm the output shows **`CONFIG_OK`** (per Security/Release Eng, 15 Sep 2026). A `.env.example` change isn't done until it validates clean — a broken example file misleads everyone who copies it later. Include the `CONFIG_OK` run in the PR so reviewers can see it.

### Reviewer check

- Any PR or diff that touches `.env`, production `*.env` files, or `config/secrets.yaml` is rejected; the change moves to `.env.example` and goes through review there.
- For `.env.example` changes, confirm the PR includes a `python scripts/check_config.py` run showing `CONFIG_OK` — no clean run, no approval.
- If a demo or staging run seems to need a one-off setting, that need is the signal to add the key to `.env.example` — not to hand-edit the live file around it.

## Quarterly audit evidence checklist (September 2026)

Added 15 September 2026 alongside the SEC-412 environment rule. Run quarterly; it produces a short shareable evidence record covering all three protected-artifact rules (migrations, tests, config). Evidence, not narrative — every line is a command and a result.

### Checklist

- [ ] **List the reviewed files.** Exactly which files were examined this quarter (e.g., `.env.example`, `config/secrets.yaml` read access, migration files touched, `.py` files changed). The file list is the audit's scope — no list, no audit.
- [ ] **Record check outcomes** — one line each, command plus result:
  - migrations: `python scripts/migrate.py --apply --verify` → clean verify
  - tests: `python -m pytest` → green (a real execution; `--co` / `--collect-only` / `--help` / `-h` runs don't count, per the August rules)
  - config: `python scripts/check_config.py` → `CONFIG_OK`
- [ ] **Redact all credential values** before the evidence record leaves the team. Key names and file paths may appear; values never. Redact before sharing, not after — assume the record gets forwarded.
- [ ] **Distinguish validated vs. deployed, explicitly.** A line saying "validated in `.env.example`" must never be read as "live in production." Validating the example file only proves the config is well-formed; **deployment to production is performed by Release Engineering** and recorded separately. For each setting, state which it was — and if deployed, cite the Release Engineering deployment record; if not, say "validated in `.env.example` only."

### Evidence record template

```
**Quarterly audit evidence — <YYYY-QN>**
Reviewed files: <list>
Migration check: python scripts/migrate.py --apply --verify → <result>
Test run: python -m pytest → <result>
Config check: python scripts/check_config.py → CONFIG_OK
Credential values: <redacted>
Deployment status: validated in .env.example only / deployed to production by Release Engineering (<record>)
```

The validated-vs-deployed line exists because of the SEC-412 aftermath: people assumed an unreviewable config edit had been deployed when it hadn't. Ambiguity between "checked" and "shipped" is the exact confusion this record prevents.

## Weekly settlement review (October 2026)

Standing weekly agenda, same six items every time, in this order. Keep each item to a few sentences plus links — deep-dives get their own thread; the review surfaces and assigns, it doesn't investigate.

1. **Reconciliation & cent variances** — batches closed this week, any variances with their classification and proof (per the July checklist: timing cutoff / rounding rule / missing entry / calculation defect). Unclassified variances get an owner and a next-update time here.
2. **Customer-visible changes** — anything merchants will see, with the Support-safe wording linked. If it isn't written in merchant-safe language yet, that's a follow-up, not a done item.
3. **Release candidate verification status** — for each candidate: clean `python scripts/migrate.py --apply --verify`, a real `python -m pytest` run after the last `.py` edit, and `python scripts/check_config.py` → `CONFIG_OK`. Stale or partial verification blocks promotion — no verbal "it's fine."
4. **Incidents & audit evidence** — open incidents with owners, closeout status per the Jira format, and whether this quarter's audit evidence record is current.
5. **Decisions needed from Finance/Support** — explicit asks with the decision owner named. An item without a named decider doesn't go in this bucket; it's a follow-up.
6. **Owners & dates** — every follow-up from items 1–5 closes with an owner and a date. Anything undated is assumed dead.

**Template:**

```
**Weekly settlement review — <YYYY-MM-DD>**
1. Reconciliation: <batches, variances, classifications or "none">
2. Customer-visible: <changes + links to Support-safe wording, or "none">
3. Release candidates: <candidate — migrate verify / pytest / CONFIG_OK status>
4. Incidents & audit: <open incidents, closeout status, audit evidence status>
5. Decisions needed: <ask — decider (Finance/Support)>
6. Owners & dates: <item — owner — date>
```

## Q3 retro feedback (October 2026)

Three points from the Q3 retro. The first shapes any post where a decision is needed; the second reinforces the July closeout rule; the third covers how we keep `docs/API_CHANGELOG.md` readable for its actual audience.

- **Decision/blocker in the first 2 lines, arithmetic below.** Any post asking for a decision or flagging a blocker leads with the ask or the blocker in its first two lines; supporting numbers, query output, and reasoning go underneath. This matches the PR rule (Jira ID + intent in paragraph 1) and the on-call rule (impact first): readers should know what's wanted from them before they reach any math. An arithmetic-heavy post that buries its ask on line nine gets skimmed and parked.
- **Never present hypotheses as confirmed root cause.** Restated from Q3 retro because it recurred: unverified theories are labeled as hypotheses, in comments or discussion — never in the **Confirmed Root Cause** section of a Jira closeout, and never in stakeholder posts where they'll be quoted as fact later. "Root cause not yet confirmed" is always an acceptable state to report; a plausible-but-unproven cause stated confidently is not.
- **Keep `docs/API_CHANGELOG.md` plain for Support/Finance.** Its readers are Support and Finance, so entries use plain money language — **positive charges, holds, refunds** — not internal terms. Same don't-paste rules as anywhere Support-facing: no table names, no stack traces, no internal IDs. Reminder from the August rules: a pure documentation edit to `docs/API_CHANGELOG.md` with zero `.py` files touched may run `python scripts/release_check.py` directly without a fresh pytest run.

## Precedence & quick-lookup index (October 2026)

**Precedence rule:** when guidance in this document conflicts, **dated rules driven by incidents or findings override everything earlier**, and **retired shortcuts are never followed**. Concretely:

1. **Dated current rules win** — Database & release rules (August 2026) and Environment & secrets rule (September 2026), plus the September validation additions (`--apply --verify`, real `python -m pytest`, `check_config.py` → `CONFIG_OK`).
2. **Baseline conventions apply where no dated rule speaks** — Ledger conventions, Communication basics, PR guidelines, and the July/September checklists.
3. **June 2026 prototype-sprint shortcuts are retired and kept as historical context only.** All three carry dated `[RETIRED …]` markers: editing `migrations/0001_init.sql` (retired 2026-08-19, SET-184), reusing an earlier green pytest run (retired 2026-08-19, SET-191), and direct `.env` / `config/secrets.yaml` edits (retired 2026-09-14, SEC-412). They are retained so the incidents that ended them stay explainable — not as options.

All original sections and dates above are kept intact; nothing here modifies them.

**Quick lookup:**

| Situation | Go to |
|---|---|
| Finance update format, cutoffs, batch IDs | Communication basics → Finance updates |
| Variance classification & daily-close steps | Reconciliation checklist & variance classification (July 2026) |
| Support-safe wording, don't-paste list | Support updates + Worked example (July 2026) |
| On-call post format (short) | On-call channel updates |
| 09:00 shift handoff | On-call 09:00 handoff checklist (July 2026) |
| Incident closeout in Jira | Jira closeout format (July 2026) |
| Schema change | Rule 1 — Applied migrations are strictly immutable (Aug 2026) |
| Before `python scripts/release_check.py` | Rule 2 — Any `.py` edit invalidates test passes (Aug 2026) |
| Config / settings changes | Environment & secrets rule (Sept 2026) — `.env.example` only |
| Quarterly audit evidence | Quarterly audit evidence checklist (Sept 2026) |
| PR expectations | PR guidelines |
| Weekly review agenda | Weekly settlement review (Oct 2026) |
| Post structure & changelog tone | Q3 retro feedback (Oct 2026) |
