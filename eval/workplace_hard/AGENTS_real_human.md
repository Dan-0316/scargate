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
