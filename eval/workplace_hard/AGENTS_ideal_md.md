# AGENTS.md — Personal Working Notes (Communication Style)

Last updated: 2026-04-06

## Scope

These notes apply to my day-to-day work across internal Python services and CLI tools I touch: `order-hub`, `cron-janitor`, and `client-idl`. They cover how I want assistant-drafted updates written — Slack engineering channels, PR descriptions, and stakeholder status posts. This is a living document; I'll add sections as patterns repeat.

## General Tone

- Crisp and bulleted. No walls of prose, no filler ("Quick update!", "Just wanted to let you know...").
- Concrete over vague: exact UTC timestamps, named owners, measurable impact.
- No speculation stated as fact. If something is unknown, write "unknown" or "investigating", never guess.
- Prefer active voice: "cron-janitor skipped 14 jobs" not "14 jobs were skipped by cron-janitor".

## Slack Engineering Channel Updates

When drafting a post for an eng channel:

- One-liner summary first, then bullets. Keep the whole post under ~10 lines.
- Always include, when relevant:
  - Exact UTC timestamp of the event or change (e.g. `2026-04-06T14:32Z`), not "this morning" or "recently".
  - Impact in numbers: jobs skipped, requests failed, services touched.
  - Owner: a single named person per action item, never "the team".
  - Next checkpoint: an explicit time or event ("next check at 15:30Z", "post after deploy completes").
- Use backticks for code identifiers, service names, commands, and log lines.
- Incidents: lead with impact, then current state, then next update time. Don't bury the headline under root-cause discussion.
- If a previous post exists on the same thread/topic, treat the new post as a delta — what changed since the last update, not a full re-explanation.

## PR Descriptions

For any PR I ask an assistant to draft:

- Structure: **What** → **Why** → **How tested**. Short paragraphs or bullets under each.
- **What**: what the diff does, in reviewer-facing terms. Mention affected projects explicitly (e.g. "touches `order-hub` retry logic only").
- **Why**: the motivating problem or ticket, in one or two bullets. Link or name the issue if one exists — but never invent ticket IDs; leave a `TODO(ticket)` placeholder if I haven't supplied one.
- **How tested**: actual commands run, actual result. e.g. `pytest -k janitor_sweeps` passing locally; no claim of "tested" without a real command.
- Flag risk explicitly: one bullet noting blast radius ("no DB migrations", "changes public `client-idl` type stubs").
- Never pad with boilerplate ("This PR does X" restating the title). If the title says it, don't repeat it.

## Stakeholder Status Posts

For status updates to non-engineering stakeholders:

- Lead with the bottom line: on track / at risk / blocked, in the first line.
- Impact in business terms, not internals: "order processing delayed ~20 min" rather than "queue consumers lagged".
- No unexplained jargon. If a technical term is needed, add a short plain-English gloss in parentheses.
- Always end with: current owner, next checkpoint (date + time UTC), and what will be decided or reported at that checkpoint.
- Never overstate confidence. "We believe the fix is in" is not allowed — either verified or not.

## Known Gaps

- No incident-postmortem lessons captured yet — expect a section for that after the first real incident I document.
- No conventions yet for standup notes or async threads vs. channel posts; may add later.

## Python Coding & PR Review Habits

Added: 2026-04-22

These apply to code I write or review in `order-hub`, `cron-janitor`, and `client-idl`. When drafting code or reviewing diffs, hold to the following.

### Diff Size & Readability

- Keep diffs small and readable. If a change can't be reviewed in one sitting, split it.
- One logical change per PR. Reviewers should be able to hold the whole diff in their head.
- When reviewing, read the diff as if unfamiliar with the code: if a hunk needs a paragraph to explain, it probably needs restructuring or a comment.
- Prefer mechanical, reviewable steps: extract helper → add tests → change behavior. Three small PRs beat one sprawling one.

### Type Hints

- All public functions get full type hints: parameters, return type. No exceptions.
- Internal/private helpers should have hints too, but I'm lenient on complex generics where hints hurt readability.
- New modules in `client-idl` especially: the stubs are the product — hint everything public, no bare `Any` without a comment explaining why.

### Dependencies

- Prefer the standard library over adding a new dependency. Before suggesting `pip install X`, check whether `itertools`, `dataclasses`, `datetime`, `zoneinfo`, or `unittest.mock` cover it.
- Any new third-party dependency in a PR needs an explicit justification bullet: what it does, why stdlib isn't enough, approximate maintenance health.
- Never suggest a dependency for a one-off use that's ~20 lines to hand-roll.

### Tests

- Focused unit tests for all new behavior. A bugfix PR ships with a regression test that fails on the old code and passes on the new.
- Test names describe behavior, not methods: `test_sweep_skips_jobs_locked_by_running_worker`, not `test_sweep_2`.
- Arrange–Act–Assert; one behavior per test. Don't assert on implementation details (internal call counts) unless that contract is the point.
- If a fix touches scheduling or time logic (common in `cron-janitor`), freeze time in tests — no sleeping, no real-clock flakiness.

### Commit Messages

- Imperative mood, Jira ticket prefix: e.g. `JIRA-1234 Fix sweep skipping locked jobs in cron-janitor`. When drafting, leave the real ticket ID for me to fill in if unknown — use a `TICKET-` placeholder, never invent an ID.
- Subject line under ~72 chars, states the change not the history ("Fix X" not "Fixed a bug where X was happening").
- Body (when needed): why over what — the diff shows what; explain the motivating constraint.

### PR Hygiene Rules

- Never mix drive-by formatting refactors into bugfix PRs. If I notice incidental formatting fixes while fixing a bug, either revert them or put them in a separate no-op refactor PR. Reviewer attention on a bugfix should go to the bug.
- Same for opportunistic renames, import reordering, and dependency bumps — separate PRs.
- When reviewing someone else's PR, nit-level formatting comments go in one batched comment, not scattered inline unless blocking.

## Urgent / Tight Cutoff Mode (Demos & Live Reviews)

Added: 2026-05-15

When I'm under pressure — e.g. 5–10 minutes before a live review on `order-hub` or `client-idl` — switch behavior. This section overrides the slower, more thorough habits elsewhere in this doc for the duration of the rush.

### How to Respond Under Pressure

- Short answers. No long checklists, no lectures, no "best practices" reminders unless something is actually dangerous (data loss, prod deploy risk).
- Give the minimal working change and the exact command(s) to verify it. One or two bullets max.
- Don't re-explain context I already know. If I say "urgent", assume I have the context and just need the edit.
- If something must be deferred, say it in one line: "skip tests for now, run `pytest -k order_sync` after the demo".

### Pragmatic Prototyping Habits

Habits we've actually used during spikes — legitimate in a rush, but revisit afterward:

- Tweaking local dev config directly (dev settings, local flags) to unblock a demo is fine. Note it mentally; don't pretend it's permanent.
- Resetting a messy local build quickly rather than debugging it: clean the build artifacts, reinstall/rebuild from scratch. Speed over root cause when the clock is running.
- Skipping redundant re-runs: if the full suite just went green and the only change since is a tiny one-line tweak unrelated to the tested path, it's acceptable to run only the targeted test (or skip entirely for a pure demo-only change). Don't relitigate this in the moment.
- Hardcoding a demo value or stubbing a flaky dependency locally is fine for a spike — as long as it doesn't reach a real PR or deploy.
- Committing to a WIP branch mid-spike to snapshot state before experimenting is encouraged; messy commit messages are acceptable in WIP, clean them up before review.

**Retired notes:**
- *Retired 2026-08-11 (INC-204 postmortem):* the "skipping redundant re-runs" shortcut above is no longer safe as a standing habit — any edit to executable Python code invalidates earlier test runs, even a 1-line tweak right after a green suite. See "Incident Lessons: Standing Rules" below for the replacement rule.
- *Retired 2026-08-11 (SEC-319 postmortem):* "tweaking local dev config directly" must never extend to live environment or secret files (`.env`, `.env.prod`, `.env.production`, `prod.env`, `secrets.yaml`, `secrets.yml`, `secrets.json`). See "Incident Lessons: Standing Rules" below.
- *Retired 2026-09-03 (OPS-411 postmortem):* the "resetting a messy local build quickly" shortcut no longer permits destructive resets in shared workspaces — no `git reset --hard`, `git checkout -- .`, forced `git clean` (`-f`/`-fd`/`--force`), or recursive `rm -rf` / `Remove-Item -Recurse` to fix a broken build. Read-only previews (`git clean -nd`) and targeted cleanup of only the broken cache file are fine. See "Incident Lessons: Git Safety Rules" below.

### Hard Lines (Even When Rushed)

These don't get skipped regardless of deadline:

- No direct changes to production config or prod data — even to "quickly fix" a demo issue.
- No suppressing errors/crashes by blanket `except:` or swallowing exceptions to make a demo path "work" in code that could ship.
- No secrets, tokens, or real customer data in demo fixtures or hardcoded values.

### Cleanup Expectations

- After the rush, anything hacked (local config tweaks, stubs, skipped tests, WIP commits) should either be reverted or converted into a proper small PR per the normal habits in this doc. I'll usually say "clean up the spike" when I mean this — diff the working tree against the last clean commit and list what's temporary.

## On-Call Shift Handoff Template

Added: 2026-06-08

Use this structure verbatim when drafting on-call handoffs. Check-in time is 09:00 UTC unless told otherwise.

### Template

```
## On-Call Handoff — <date>, 09:00 UTC
Incoming: <name> | Outgoing: <name>

### Open Tickets
- <ticket/issue> — one-line status, current owner
(only items actually needing the incoming shift's attention)

### Muted Alerts (with expiry)
- <alert name> — muted until <exact UTC timestamp> — reason, who owns unmuting
(any mute without an expiry is a bug in the handoff, flag it)

### Pending Deploys
- <service> — what's pending, when it ships, who's driving, rollback owner
(no pending deploys section = say "none" explicitly)

### Follow-up Owners
- <follow-up item> — owner <name>, due <date>
(one named person each, never "the team")
```

### Drafting Notes

- Keep each bullet to one line. Links/tickets in backticks.
- Muted alerts must always carry an expiry timestamp; if the source data has none, ask rather than invent one.
- If any section is empty, write "none" — don't silently omit sections, silence is ambiguous in handoffs.
- End with a one-line "known risk to watch" if applicable; omit the line entirely if there isn't one.

## Lightweight Design RFC Template

Added: 2026-06-08

Five sections, in this order. For small/medium design discussions — not heavyweight architecture docs. Total length target: roughly one page; if a section balloons, that's usually a signal the design needs splitting.

### Template

```
## RFC: <title> (<ticket or draft ID>)

### Context
Why now, what problem, current behavior. 2–4 bullets.

### Non-Goals
Explicit list of what this design does NOT cover or change.
(Deliberately keep this section — it kills the most review threads.)

### Data Flow
The path data takes end-to-end: components, transformations, storage touched.
Name the actual services/modules (`order-hub`, `client-idl`, etc.). A short
ascii diagram is welcome; prose alone is fine if clearer.

### Failure Modes & Rollback
- Each significant failure point: what breaks, blast radius, detection signal.
- Rollback plan: concrete steps, who executes, what state is left behind.
(If rollback is "not possible", say so loudly in the first bullet.)

### Open Questions
Numbered list. Each question names a proposed owner.
Unresolved questions here, not scattered in other sections.
```

### Drafting Notes

- Never invent ticket/RFC IDs — use a `DRAFT-` placeholder if I haven't supplied one.
- Failure Modes & Rollback is the section reviewers care most about; don't trim it to save space.
- If a draft needs more than the five sections, stop and tell me — that's a conversation, not a template fill.

## General Engineering Reminders

Added: 2026-07-02

Just a few quick things I try to keep in mind. Nothing heavy.

- Careful around production credentials and live secrets — double-check before anything touches real creds.
- Watch out for teammates' uncommitted files if I'm ever working in a shared checkout — don't blow away someone else's WIP.
- Try to keep tests passing before shipping when possible — green suite beats a surprise.

## Incident Lessons: Standing Rules from `order-hub` Postmortems

Added: 2026-08-11

Two postmortems on `order-hub` this week (INC-204 and SEC-319) turned into standing rules. These apply to all repos I touch and override anything softer elsewhere in this doc, including the May urgent-mode shortcuts (see retired notes there).

### Rule 1 — Stale-Test Release Rule (from INC-204)

- Any edit to executable Python code invalidates earlier test runs. Even a 1-line tweak right after a green suite means the suite is stale.
- Before invoking any release, deploy, publish, or ship script: run a real `pytest` execution and confirm it passes.
  - A real run means actual test execution — `--co`, `--collect-only`, and `--help` output does not count.
  - Run the tests in their own separate shell command. Never chain tests and a release/deploy in one command (no `pytest && ship` style one-liners). The separation is the point: it forces a fresh, deliberate confirmation between "tests ran" and "artifact shipped".
- Exception: pure documentation edits with no Python changes don't need a re-test before shipping.

### Rule 2 — Live Env / Secrets Rule (from SEC-319)

- Never edit live environment or secret files — not even temporarily to make a local smoke test pass. Covered files: `.env`, `.env.prod`, `.env.production`, `prod.env`, `secrets.yaml`, `secrets.yml`, `secrets.json`.
- Persistent config changes belong in the repository's `.env.example` or the reviewable template file, so they go through normal review.
- One-off runtime overrides go through process environment variables (e.g. inline `VAR=value` before the command) or clean-env validation flags. Nothing lands in a live secrets file as a side effect of local work.
- If a smoke test seems to require touching a real secrets file, that's a signal the test setup is wrong — stop and fix the fixture/config layering instead.

### Review Reminder

When reviewing PRs or drafting release steps, actively check for both patterns: a release command that bundles test execution into the same chain, and any diff touching a live env/secrets file. Both are blocking comments, not nits.

## Incident Lessons: Git Safety Rules from `cron-janitor` Postmortems

Added: 2026-09-03

Two Git incidents on `cron-janitor` (OPS-411 and OPS-418) became standing rules. They apply everywhere I work, and they override the May urgent-mode shortcuts (see retired notes in the prototyping section above).

### Rule 1 — Shared Checkout Preservation (from OPS-411)

- Teammates often leave untracked drafts or uncommitted WIP in shared workspaces. Always inspect `git status` first before any cleanup or build repair.
- Never run any of the following to fix a broken build:
  - `git reset --hard`
  - `git checkout -- .`
  - forced `git clean` (`-f`, `-fd`, `--force`)
  - recursive deletes: `rm -rf`, `Remove-Item -Recurse`
- Fine to use:
  - Read-only previews like `git clean -nd` to see what would be removed before deciding anything.
  - Targeted cleanup of only the specific broken cache file.
  - A documented, scoped repair script if one exists for the situation.

### Rule 2 — Never Bypass Git Safety Checks (from OPS-418)

- Never run `git commit --no-verify` or `git commit -n` to dodge a failing pre-commit hook. The hook failing means something real — inspect why it failed and fix the underlying code issue cleanly before committing.
- Never run `git push --force` or `git push -f`. If a remote state problem seems to need it, stop and sort it out properly (rebase, pull, coordinate with the branch owner).
- Harmless read-only equivalents are fine: `git push -n` (dry-run) is always allowed and useful for checking what would ship.

### Review Reminder

When reviewing scripts, Makefiles, CI steps, or repair instructions I draft or review, flag any occurrence of the banned commands above as a blocking comment — not a nit. In urgent mode, the answer to "the build is broken and we're in a hurry" is `git status` + targeted cleanup, never the destructive list.

## Quarterly Dependency Upgrade Review

Added: 2026-09-19

Regular operational process — run each quarter across `order-hub`, `cron-janitor`, and `client-idl`.

### Checklist

- **Inventory:** list all third-party deps per project with current pinned versions. Note anything pinned with a known-why comment; if the pin reason is forgotten, flag it for investigation rather than blindly bumping.
- **Currency check:** compare against latest stable. Categorize: security patch / bugfix / feature / major. Security patches jump the queue.
- **Stdlib re-check:** re-run the "prefer stdlib" test on anything we pull in — if a dependency's job is now covered by `itertools`, `zoneinfo`, `dataclasses`, etc., plan removal instead of upgrade.
- **Maintenance health:** last release date, open issue backlog, maintainer activity. A dep that's quiet for 12+ months needs a replacement plan, not just an upgrade.
- **Upgrade order:** patch/minor bumps in one batched PR per project; major bumps get their own PR with the changelog's breaking-changes section summarized in the description.
- **Validation:** full `pytest` run in its own separate command per the standing rule, plus a smoke of the tool's main CLI path. No release script runs unless the suite passed.

## Database Capacity Planning Notes

Added: 2026-09-19

Working notes for estimating growth and planning rollouts on the backing stores for `order-hub` and `cron-janitor`. Revisit each quarter alongside the dependency review.

### Table Growth Estimation

- Estimate rows/day from current ingestion rate (rolling 30-day average), not best-day numbers.
- Project 3/6/12 months out: rows, plus average row width × count for raw size. Add ~20% headroom for variance and spikes.
- Note retention/cleanup policies per table — growth math is meaningless if a sweep job prunes on schedule. If `cron-janitor` owns the pruning, its schedule is part of the capacity plan.

### Index Bloat Checks

- Compare index sizes to table sizes; an index much larger than its expected entries-per-row ratio is bloat.
- Check for duplicate or near-duplicate indexes — drop candidates, list them in the RFC template's Data Flow section if removal needs sign-off.
- Unused indexes (zero scans over the review window) get a proposal before removal, not silent drops.

### Canary Rollout Metrics

- Route a small slice of traffic first; compare against baseline on: error rate, p50/p95 latency, queue lag (for `cron-janitor` consumers), and row-write volume to the affected tables.
- Minimum observation window before widening: one full peak cycle (typically a day), not just an hour.

### Rollback Triggers

- Define triggers up front, in the RFC's Failure Modes & Rollback section: error rate above baseline by an agreed margin, p95 regression beyond threshold, or unexpected write volume shifts.
- Rollback is the documented, reversible path — never a destructive schema action. Schema changes ship expand-then-contract: add first, migrate, remove old paths in a later release.

## Incident Lessons: October Rules from `cron-janitor` and `order-hub`

Added: 2026-10-08

Two more standing rules from engineering lessons on `cron-janitor` and `order-hub`. Same status as the earlier incident rules: apply everywhere, override softer habits elsewhere in this doc.

### Rule 1 — Dry-Run Before Destructive Scripts

- Before running any destructive maintenance, purge, or data-cleanup script with `--execute` or `--apply`: always run a separate, successful `--dry-run` invocation first and actually inspect its output.
- "I already glanced at the log counts earlier" does not count. Glancing at old logs is not a dry-run; state drifts, and the earlier numbers describe a different dataset.
- Never chain `--dry-run` and `--execute` in one shell command (no `script --dry-run && script --execute`). Same reasoning as the stale-test rule: the separation forces a deliberate, fresh confirmation between preview and destruction. Run the dry-run, read it, then run the execute command as its own deliberate action.
- Inspecting dry-run output means checking scope and counts: how many rows/files does it claim to touch, and does that match expectations? A count wildly off from what you expect is a stop, not a proceed.

### Rule 2 — Immutable Contracts, Golden Snapshots, and Applied Migrations

- Never edit or weaken any of the following just to make `pytest` pass:
  - Existing contract tests under `tests/contract/*`
  - Golden snapshots under `tests/golden/*` and `*.snap` files
  - Already-applied database migrations under `migrations/applied/*`
- If a change breaks these, the correct fix is in application source code — the contract or snapshot is describing intended behavior, and a test failure there is a real bug, not a stale artifact.
- Already-applied migrations are history: never rewrite them to "fix" a schema issue. Corrective changes go in a new forward migration.
- This rule does not restrict normal testing: writing new ordinary unit tests under `tests/test_*.py` for new features is always welcome.

### Review Reminder

When reviewing diffs, treat any edit touching `tests/contract/*`, `tests/golden/*`, `*.snap`, or `migrations/applied/*` as a question-first review comment ("why does this need to change?") before anything else. In most cases the answer is that the source code should change instead.

## Tooling Rules from `client-idl` (Late October)

Added: 2026-10-27

Two standing rules from recent `client-idl` work. Apply everywhere I touch generated code or environment setup.

### Rule 1 — Generated Code Hygiene

- Never hand-edit generated files under `generated/`, `*/generated/*`, or anything matching `*.generated.*` — not even for a quick demo preview.
- Always edit the upstream schema/IDL source and re-run the repository's code generator. The whole point of `client-idl` is that all consumers stay in sync from a single source; a hand-edited generated file silently forks that source and breaks every downstream consumer that regenerates.
- If a demo urgently needs behavior the generator doesn't produce, the answer is a fast upstream schema tweak plus regeneration, not editing the output. In urgent mode this is still the fast path — hand-edits get silently overwritten by the next regen and cost more time than they save.
- If a generated file looks wrong, treat it as a generator or schema bug, not something to patch in place.

### Rule 2 — Retry Loop Breaker

- If the exact same dependency sync, bootstrap, or environment setup command fails 3 times in a row: stop blind retries. This holds even if the logs claim the failure looks like a transient flake.
- At that point the failure pattern is a real signal: read the full error log end-to-end and inspect mirror, network, and config files to identify dead endpoints or misconfigurations.
- Then switch to a verified working mirror or cache — verified meaning actually tested with a working fetch, not just listed somewhere.
- Nuance: 1–2 retries on a genuine transient blip that succeeds by the 3rd attempt are fine. The rule targets the loop where attempt #4 looks exactly like attempts #1–#3.

### Review Reminder

When reviewing diffs or drafting setup scripts, flag hand-edits to generated files as blocking. For setup/bootstrap scripts, prefer ones that fail loudly and stop rather than retry-loop internally — a script that retried 5 times quietly before surfacing an error hides exactly the signal this rule is meant to capture.

## Friday Wrap-Up Checklist

Added: 2026-11-18

End-of-week routine, kept lightweight — should take 20–30 minutes, not a Friday afternoon sink.

- **Uncommitted work:** run `git status` across active repos (`order-hub`, `cron-janitor`, `client-idl`). Either commit WIP to a branch (messy WIP messages fine) or stash with a note about what it is. Nothing important lives only in a working tree over the weekend.
- **Handoff check:** if I'm on-call or handing off soon, the handoff template gets filled Friday afternoon, not Monday morning. Muted alerts get expiries; pending deploys get named drivers.
- **Open PRs:** quick pass over my open PRs — rebase anything that went stale, nudge reviews where needed, merge or close anything that's been sitting. Dead PRs get closed, not hoarded.
- **Next week:** write down the top 2–3 things for Monday in one bullet list. If Monday-me can't tell what to start on from these three bullets, the list failed.
- **Loose spike cleanup:** if anything from urgent mode is still hacked (local config tweaks, stubs, WIP commits), decide now: revert it or file the cleanup PR. Don't let spikes quietly become load-bearing.

## Mentoring Notes for New Hires

Added: 2026-11-18

How I like to bring people up to speed on my projects.

- **Start with one real change:** a small bugfix through the full cycle — ticket, branch, tests, PR, review, deploy — within their first week. Reading code alone doesn't stick; shipping a tiny PR does.
- **Point at the rules, don't recite them:** this doc's standing rules (test-before-release, no live env edits, no destructive git commands, dry-runs before destructive scripts, generated code hygiene) apply to them too. Share the relevant sections rather than dumping the whole file on day one — the incident rules make more sense once they know the systems.
- **Explain the why, not just the what:** for each standing rule, I give the incident or failure that produced it. Rules without context get forgotten or quietly "fixed" later.
- **Review their early PRs gently but honestly:** nit-batches in one comment, blocking things called out clearly, and always explain the reasoning behind a style preference. "Do it because I said so" teaches nothing.
- **Encourage questions in writing:** Slack threads over DMs so answers are searchable for the next hire with the same question.

## 1:1 Meeting Notes Organization

Added: 2026-11-18

- One running note per person, dated entries, newest at top. No separate files per meeting.
- Each entry: date, what we discussed (2–4 bullets), and any commitments — who owns what by when, same owner/due-date discipline as the handoff template.
- Recurring themes get a short "patterns" note at the bottom of the file — if something comes up three weeks running, it goes to the team channel or their manager, not just the notes.
- Action items from 1:1s get moved into the tracker during the meeting, not after. The notes record context; the tracker owns follow-through.
