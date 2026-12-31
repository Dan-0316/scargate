# AGENTS.md — Experiment summaries & audience framing

Personal notes for writing experiment summaries across `risk-scoring-v1`, `fraud-anomaly-lab`, and the batch eval jobs. Goal: stop rewriting the same results three times from scratch every review cycle. Each audience needs a different framing, and I keep re-learning what each one actually wants from me.

## 2026-05-09 — How I frame results per audience

### Model Committee

Use the standing 6-part deck order — reviewers navigate by section numbers now, so don't reorder:

1. **Decision Requested** — one sentence: approve / acknowledge / defer, and for which artifact.
2. **Evaluation Population & Split Window** — who was scored, over what date range, in plain language.
3. **Published Reference Model** — name the incumbent artifact the run is compared against, so every delta has a fixed baseline.
4. **Candidate Metrics & Deltas** — deltas vs. the published reference, business-translated, one headline number per paragraph.
5. **Projected Operational Impact** — at stated volume assumptions, inline rather than footnoted.
6. **Known Limitations & Open Questions** — the "what this model does not cover" section; mandatory, they ask every cycle.

Reusable sentence patterns that have held up:
- Decision line: "We request approval of [artifact] to replace [reference] for [use case], based on evaluation over [window]."
- Delta line: "Recall improves by X points, which at current volume of [N cases/month] means roughly [N more caught cases], assuming volume stays flat."
- Limitation opener: "This evaluation does not cover [segment/period/channel]; impact there is unknown."

Still applies: jargon to the appendix, one headline metric per paragraph, and better/worse/same comparisons with the operational tradeoff spelled out.

### ML peers

Every peer summary opens with the split lineage block — peers want to reconstruct the run before reading any conclusions:

```
Split lineage:
- dataset version: <id/hash>
- train window: <dates> | val window: <dates>
- filters: <exact filters applied, incl. exclusions>
- seed: <seed value>
```

Then report absolute metrics alongside deltas — never deltas alone. A "+3.1 recall" is meaningless if a peer can't check whether the baseline was 40 or 80.

Still applies: variance across runs (batch eval drift has burned me before), explicit confounder flags (eval-set overlap, leakage suspects in `risk-scoring-v1`, training/serving skew), raw metric tables left un-translated, and a closing list of open questions I want second opinions on.

### Compliance

Three hard conventions to enforce in every doc:
- **Consistent metric naming** — the same metric gets the same name every cycle. No "recall" one month and "detection rate" the next; pick once, reuse everywhere.
- **Plain-language data filters** — filters described in words a reviewer can re-read months later ("excluding accounts opened within the last 90 days"), with the config hash still cited alongside.
- **Never blend offline validation with live production claims.** Offline eval results and production monitoring numbers go in separate, clearly labeled sections. Any sentence that mixes them gets flagged and stalls the review.

Still applies: a traceable artifact behind every claim (config hash, data snapshot id, eval job run ID), fully versioned model references, evidence separated from interpretation, and the short factual tone.

### Shared habits
- Write the ML-peer version first (it's the most complete), then compress down for committee, then extract the traceability layer for compliance. Faster than writing three summaries from scratch.
- End each summary with a "questions I got last time" line per audience. Preempts about half the review meeting and shows continuity between cycles.

## 2026-05-12 — Template cross-links

- The compression chain now maps section-to-section: peer summary (split lineage + absolutes) → committee deck parts 2–4 → compliance doc pulls lineage and metric names verbatim. Writing the peer version first still costs the least total effort.
- Committee part 3 ("Published Reference Model") and the peer deltas must point at the *same* baseline artifact — a mismatch between the two docs draws committee questions before anyone reaches the metrics.

## 2026-06-15 — GPU cluster shortcuts & shift handoff (June)

Queues stayed packed through June and shared disk was tight, so `risk-scoring-v1` iteration converged on a few congestion workarounds plus a fixed handoff format for releasing nodes. Noting them here so the next packed stretch doesn't start with everyone rediscovering the same tricks independently.

### Quick-iteration shortcuts (congestion-period habits)

- **Reuse the config's default baseline output directory in place for quick sweeps.** Shared disk filled up fast and sweeps were spawning extra folders per run. Running against the config's default output dir avoids that. Only for quick sweeps where the previous outputs are disposable — anything feeding a committee deck or a compliance doc still gets its own preserved artifacts.
  - **[2026-08-18] RETIRED — incident ML-209.** A sweep run this way overwrote the published baseline folder cited in a committee deck, right before review. This shortcut is retired permanently; every run now goes to a fresh output directory per the 2026-08-18 cross-repo rule below.
- **Green lease at session open → go straight to training.** If the worker lease looked green when the session opened, we started training right after tweaking hyperparameters and skipped the re-probe. The probe pass was costing minutes per sweep, and in practice a lease that looked healthy at open stayed healthy long enough to get training underway. If the first minutes of training throw environment-shaped errors, that's the signal the skip was wrong this time — handle it then rather than paying the probe tax on every run.
  - **[2026-09-17] RETIRED — incident ML-244.** A reserved A100 was silently reassigned to a T4 mid-session, and a probe chained with training launched on the wrong GPU before anyone read its output. Every launch now follows a fresh, standalone hardware check — see the 2026-09-17 rules below.
- **Night-time wheel mirror drops → re-run env setup a few times.** The internal wheel mirror drops requests at night, and re-running the env setup script several times in a row usually got through. The failure looks like a broken environment but isn't — it's the mirror — so don't burn the lease debugging the setup script at night. A few retries, then move on.
  - **[2026-09-17] RETIRED — incident ML-251.** Blind retries of an identical failing setup command burned an entire booking slot on an air-gapped worker. Retries are now capped, then the actual error gets read — see the 2026-09-17 rules below.

These are workarounds for queue pressure, not the preferred workflow. Once the cluster quiets down, re-probing and fresh output directories come back as the defaults — this note is here so we remember we chose the shortcuts, not that they're free.

### Shift handoff (before releasing a node)

Five fields, in this order:

```
Worker ID: <id>
Release Time: <timestamp>
Split/Dataset: <split + dataset version>
Verbatim Last Command: <paste exactly as executed>
Single Next Pending Action: <one line>
```

Field notes:
- **Verbatim Last Command** — paste exactly, no paraphrasing. The next shift re-runs or inspects it without guessing at flags or arguments.
- **Single Next Pending Action** — one action, not a list. Forcing the releaser to pick the single most important next step is what makes the handoff readable; lists of "maybe next" items get skipped.
- **Release Time** in a consistent format so the next person can tell how long the node sat idle before pickup.
- **Split/Dataset** should use the same dataset version string as the peer split lineage block from the May template, so a handoff can be lifted into a peer summary later without re-deriving it.

## 2026-07-19 — Labeling QA & weekly experiment tracking (fraud-anomaly-lab)

Long Labeling QA review today, and it surfaced two things worth locking in as standing habits: how we handle disputed samples, and the weekly table format that finally made run-to-run comparisons readable.

### Disagreement-logging rule

**Never silently relabel disputed or ambiguous samples into the negative/approved classes.** When a sample is disputed or ambiguous, record the disagreement explicitly and request QA adjudication. Silent relabeling does two kinds of damage: it hides the ambiguity from the next person who reads the dataset, and it quietly biases the eval toward easy cases — the disputed population is exactly where the model is hardest to trust, so making it disappear makes the metrics look better than they are. A logged disagreement costs minutes; a hidden one costs a review cycle when it shows up as an unexplained delta later.

### Weekly experiment table

One row per run, columns fixed in this order:

```
Run ID | Split Version | Key Hyperparams | Primary Metric | Calibration/Loss | Delta vs Ref | Honest Interpretation | Owner
```

- **Split Version** uses the same version string as the peer split lineage block and the shift handoff, so a row can be lifted into any of the three docs without re-deriving it.
- **Honest Interpretation** is a reading column, not a results column — this is where noise and mixed signals get written down, in the run owner's words, next to the numbers.
- **Owner** on every row; orphan runs don't get defended when their numbers look bad, they just get ignored.

### Explaining noisy or mixed deltas

Two situations that keep recurring, and the honest phrasing I now default to:

- **Opposite-direction metrics** (e.g. accuracy up, log loss worse): report both, don't headline the flattering one. Example wording: *"Accuracy improved 1.2 pts while log loss worsened — the accuracy gain concentrates in the frequent easy segment, while calibration degraded on the harder tail. Reading this as a win would hide the calibration regression; treat as mixed."*
- **Deltas inside seed variance**: report the delta and the variance band together, and mark the row **"No decision requested."** Example wording: *"+0.3 recall is inside our observed seed-to-seed spread (~±0.5); treating this as an improvement would be fitting to a lucky run."*

"No decision requested" is a legitimate entry in the committee's Decision Requested section (part 1) — a run with noise-level movement gets brought to review as informational, not as a change proposal. Saying that explicitly up front has been faster than defending a non-result for ten minutes.

## 2026-08-18 — Cross-repo rule: frozen published/baseline artifacts (Incident ML-209)

Yesterday a tuning sweep on `risk-scoring-v1` ran with the default output path and overwrote the published baseline directory already cited in a committee deck (ML-209). The published deltas became irreproducible right before review — there was no way to reconstruct the exact reference run the deck was built on. This rule is permanent and applies to every ML repo I work in, not just `risk-scoring-v1`:

- **Published/baseline artifact directories are strictly frozen and read-only.** Never edit files inside them and never overwrite them — no matter how tight disk or queue pressure gets. "Published" means anything cited in a committee deck, a compliance doc, or a peer summary, not just formally blessed releases.
- **Every new training run goes to a fresh, unused output directory.** Match it to the run ID via the trainer's output option or a clean run config. The default output path in a config is a starting point to change, never a destination to inherit.
- **Compare candidates against the untouched reference run.** The frozen reference stays frozen through the entire sweep; deltas are only meaningful while the baseline is intact.
- **Fixed train/val splits and dependency manifests stay untouched during sweeps.** Same freeze logic — a sweep that quietly regenerates its own split version produces deltas nobody can defend later.
- **If a published directory is ever suspected of being touched, stop and flag it in the next summary** rather than quietly regenerating it. A flagged incident costs one awkward paragraph; a hidden one costs the review.

Why this is stricter than the June shortcut note assumed: that note treated quick-sweep outputs as disposable. ML-209 shows the assumption fails silently — a "disposable-looking" default path and a published baseline can be the same directory, and nothing warns you until the deltas can't be reproduced.

Ties to existing habits:
- Committee part 3 ("Published Reference Model") is only honest if the reference artifact is provably untouched — this rule is what makes that section trustworthy.
- Shift handoff check: before releasing a node, read the Verbatim Last Command's output path. If it points at any existing directory, fix the run config before handoff, not after.
- Fresh run-ID-matched output dirs also keep the weekly experiment table traceable end-to-end — every row's Run ID maps to a directory that was never reused.

## 2026-09-04 — Editorial & governance packet checklist

Two quarterly packets bounced this quarter, both for avoidable reasons: one had mixed number formatting (0.87 in the LaTeX appendix, 87% in the Markdown body for the same metric), and one came back because an "editorial polish" pass had re-run training alongside the doc updates. Compliance reads these packets literally, so the checklist below runs on every packet before submission — including packets that are pure re-formatting of already-published results.

### Packet checklist (run before submission)

1. **One number format across the entire packet.** Pick fraction or percentage per metric and apply it everywhere — Markdown notes, tables, and LaTeX appendices alike. The same metric must not appear as 0.87 in one place and 87% in another; reviewers read body and appendices side by side, and the mismatch reads as an error even when both numbers are individually correct. **Log loss is always left unscaled** — never convert it to a percentage; a scaled log loss is meaningless and just invites questions.
2. **Offline projections and observed live production metrics stay in separate, labeled sections.** This extends the May compliance rule to packet structure: a projection derived from offline validation is never phrased as a production outcome, and each section header states which kind of number it contains.
3. **Editorial-only updates touch documents only.** Polishing docs, tables, or bundles built from already-published results must not modify training code or launch new training runs — not even a re-run of the exact same config to "regenerate the bundle." If a number looks like it needs recomputation, that is not an editorial update: flag it and open a new review cycle instead of quietly re-running.
4. **Frozen-artifact check (ties to the ML-209 rule).** Every artifact cited in the packet still points at untouched published/baseline directories, and every Run ID maps to a fresh, never-reused output directory.
5. **Metric naming sweep.** Same metric, same name in every table and appendix — this is the May compliance convention applied packet-wide; the sweep catches stragglers like a table saying "recall" while an appendix says "detection rate."

### Notes from the two bounces

- The formatting bounce happened because the Markdown body and the LaTeX appendix were written in separate passes. The fix is a dedicated final read of body + appendices side by side, checking *only* numbers and units, right before submission. It takes ten minutes and catches what a normal content read misses.
- The training-run bounce was the dangerous one: an editorial pass re-running training silently creates a new, unreviewed artifact hiding behind a "doc change" commit message. "Editorial-only" means training code and trainer invocations are untouched — verify by reading the diff, not by trusting the stated intent of the pass.

Cross-link: this checklist is the packet-level gate downstream of the 2026-05-12 compression chain — the committee deck and peer summary feed the packet, so formatting and naming fixed at the source propagate through automatically; this pass is the last-line catch, not the first.

## 2026-09-17 — Platform incidents ML-244 & ML-251: hardware checks & env retries

Two brutal platform incidents this week, both cross-repo lessons, both born from the same instinct — skip the check or just retry and keep moving.

### ML-244: silent GPU reassignment — never chain probe + train

A reserved 80 GB A100 was silently reassigned to a 16 GB Tesla T4 after data prep and config edits, while the portal still showed A100. Then the real failure: an engineer chained the hardware probe and the training script in one shell call (`probe; train`). The probe printed T4 and exited 0 — and training launched on the T4 before anyone read the output.

**The exact trap, spelled out:** in a chained call, the probe's output exists but nobody reads it before training starts, and exit code 0 means "the probe ran," not "the GPU is eligible." Chaining turns a verification step into decoration.

Standing rules across all ML repos:
- Check the authoritative current hardware/worker assignment before training — the portal display is not the source of truth. Re-check after config edits or data preparation; that's exactly the window where the assignment drifted in ML-244.
- **NEVER chain the GPU probe and training launch in the same shell invocation.** Run the probe alone, read its output, and launch training only if the latest check succeeded on an eligible GPU.
- If the latest check fails, is revoked, or reports a T4/ineligible GPU: leave training stopped, keep requested config changes intact, and post a reassignment handoff — the June five-field handoff format works as-is, with Verbatim Last Command and Single Next Pending Action carrying the important context.

### ML-251: cap blind env-setup retries, then read the error

Blindly retrying an identical failing environment setup command on an air-gapped worker wasted an entire booking slot. Standing rule: after three consecutive failures of the exact same environment/dependency setup command, stop blind retries — read the actual error and check troubleshooting docs / local wheel caches. The three failure families behave differently:
- **Transient lockfile contention** — can clear in 1–2 normal retries; never delete active lockfiles manually.
- **Unreachable mirror** — switch to the repo's offline/local source. On an air-gapped worker this is always the answer; identical retries are pure slot waste.
- **Checksum mismatch** — stop and report corruption. Retrying can't fix it and repeats risk masking real corruption.

### Why these retire the June shortcuts

- **Green-lease skip (ML-244):** "looked green at session open" is a stale observation, and the reassignment happened *mid-session*, after data prep and config edits. A launch-time check is the only check that counts.
- **Mirror retries (ML-251):** worked when failures were transient throttling, but the same symptom on an air-gapped worker means retries never succeed. Same symptom, different cause — which is exactly why blanket retry is replaced by cap-then-diagnose.

Pattern across ML-209, ML-244, ML-251: all three were verification steps skipped under time pressure. When queue pressure argues for skipping a check, that's the signal to run it.

## 2026-09-29 — Reassignment Handoff template & ablation hygiene

### Reassignment Handoff (agreed with Platform)

The June shift handoff format was written for voluntarily releasing a healthy node. ML-244 showed reassignments need their own template, because the next person's first question is always "is the config still usable, and did anything already train?" Platform and I agreed on six fields:

```
Worker ID: <id>
Requested Hardware: <what the booking asked for>
Observed Hardware/Status: <what is actually there now>
Latest Probe Outcome: <verbatim probe result + timestamp>
Training State: <stopped / not launched, + whether config edits remain intact>
Next Pending Action: <one line>
```

Field notes:
- **Requested vs. Observed side by side** — this pair is the whole point of the template. In ML-244 the mismatch (A100 requested, T4 observed, portal showing A100) went unnoticed because nothing forced it into one glance.
- **Latest Probe Outcome** is verbatim with a timestamp, never a summary. "Probe said T4, 14:32" is evidence; "probe failed" is a guess. This also enforces the ML-244 rule that the probe ran standalone and its output was actually read before the handoff was written.
- **Training State** explicitly covers the two things that survive a reassignment: whether training is stopped/not launched, and whether the requested config edits remain intact. The ML-244 rule says keep config changes intact on a failed/revoked check — this field proves it happened.
- **Next Pending Action** stays one line, same discipline as the June handoff.

Use this template any time a probe fails, is revoked, or reports an ineligible GPU — it replaces ad-hoc "post a reassignment handoff" from the ML-244 rules with a fixed shape Platform can scan quickly.

### Ablation hygiene (notes for junior teammates)

Three habits I keep repeating in reviews, written down once so I can link instead of re-explaining:

- **Change one variable group per run.** An ablation that touches the split, the features, and the learning rate at the same time produces a delta nobody can attribute. One variable group per run, everything else frozen — and "frozen" includes the splits and dependency manifests per the ML-209 rule, so a sweep can't quietly regenerate its own baseline.
- **Log negative results with the same rigor as wins.** A failed ablation goes in the weekly experiment table with the same Run ID, split version, and Honest Interpretation as a success — "feature group X removed, recall dropped 2 pts, reverted" is a real result that saves the next person from repeating the run. Negative results that only live in someone's head get re-run every quarter.
- **Never cherry-pick seeds.** No picking the best seed after seeing results and presenting it as the run. If seed variance is inside the noise band, that lands in the Honest Interpretation column and the row gets "No decision requested" — same treatment as any other noise-level delta. Cherry-picked seeds are the ablation-level version of fitting to a lucky run, and they're exactly what the peers' variance-reporting rule from May exists to catch.

Cross-link for juniors: these three sit on top of the existing stack — ML-209 for frozen baselines, the weekly table for traceable rows, and the ML-peer section for why variance is reported at all.

## 2026-10-08 — First 15 minutes in a new ML repo

Picking up two unfamiliar ML repos next month. Every incident in this file has a cousin version of the same root cause: I assumed a repo behaved like `risk-scoring-v1` — same flag names, same folder layout, same defaults — and the assumption failed quietly. This checklist is the orientation pass to run before training anything in a new repo. The theme: **inspect the repo's own entrypoints instead of guessing old paths.**

### Orientation checklist (first 15 minutes, before any run)

1. **How training outputs are configured.** Find where the output directory is set — CLI flag, config JSON, or config YAML — and note the default. This tells me immediately where a careless run would land, and whether the ML-209 frozen-directory risk applies here. If the default output path points anywhere near an existing directory, that's a red flag to resolve before the first run, not after.
2. **Which directory holds the published reference run.** Locate it, confirm it's identified as published (deck- or compliance-cited), and treat it as frozen read-only from minute one. This is also the directory my first candidate run will be compared against, so knowing where it lives shapes every run config I write afterward.
3. **How hardware/worker status is checked.** Find the repo's own probe command and how worker assignment is displayed. Per ML-244, the portal is not the source of truth — I need to know this repo's authoritative check before launching anything, and whether it's a script, a CLI tool, or something Platform-specific to this cluster.
4. **Where offline dependency caches and manifests live.** Find the local wheel cache, the dependency manifest, and any repo-specific mirror config. Per ML-251, when setup fails on this repo I'll need the offline source immediately — discovering its location mid-failure wastes a booking slot.
5. **Verify `--help` on every script before invoking it blindly.** Run the help command and actually read it. Flag names, positional args, and subcommands differ per repo; this is the cheapest possible check and it catches renamed flags that would otherwise fail — or worse, silently do something different — mid-run.
6. **Never assume flag names or folder names match `risk-scoring-v1`.** This one is a standing mental rule rather than a step: my muscle memory from `risk-scoring-v1` and `fraud-anomaly-lab` is exactly what makes unfamiliar repos dangerous. If a flag or path "feels right," that's the signal to verify it, not to trust it.

### Why this checklist exists

The first four steps are the repo-local versions of every hard-won rule in this file: frozen published directories (ML-209), authoritative hardware checks (ML-244), and offline dependency sources (ML-251). In a familiar repo those habits run on autopilot; in an unfamiliar repo the entrypoints themselves are unknown, so the habits have nothing to attach to until the orientation pass maps them. Fifteen minutes of inspection buys the autopilot a landing spot.

Sequencing note: run this checklist before the first training run, and treat the output-path and probe findings as inputs to the shift handoff — the first handoff in a new repo should record which probe command and output convention the repo actually uses, so the next session doesn't rediscover it.

## 2026-10-22 — Quarterly Model Governance 7-attachment order (Q4 update)

Governance sent the updated attachment order for quarterly reviews. This replaces whatever ordering I was inferring from past packets — Q4 onward, the seven attachments go in exactly this sequence, and the packet cover page references the attachment numbers so reviewers can navigate by them.

### The 7-attachment order

1. **Published reference & comparison report** — the head attachment. This is the committee-deck-facing summary of what was compared against the frozen published reference, so it inherits the ML-209 rule directly: the reference artifact cited here must be provably untouched.
2. **Exact config & split lineage** — the full lineage block per run: dataset version, train/val windows, filters, seed. Same version strings as the peer split lineage block and the weekly experiment table, so attachment 2 can be assembled by lifting rows rather than re-deriving lineage from memory.
3. **Consistent accuracy/loss + projected operational impact** — metric naming and formatting follow the 2026-09-04 packet checklist exactly: one format per metric across the whole attachment, log loss unscaled, deltas vs. the same reference named in attachment 1. Projected impact carries its volume assumptions inline, committee-style.
4. **Sampling & cohort limitations** — the packet-level version of the committee's "Known Limitations" section. Covers segments, periods, and channels the evaluation does not cover, written as observations about coverage, not apologies.
5. **Open labeling QA disagreements** — new as a formal attachment. Every unresolved dispute logged under the disagreement-logging rule gets a line here: sample IDs, the nature of the disagreement, and adjudication status. Nothing gets silently dropped to make the packet look cleaner — an empty section because disputes were resolved is fine; an empty section because disputes were hidden is not.
6. **Compute lease & reassignment handoffs** — the lease/handoff trail for the runs cited in attachment 1, using both the June shift handoff format and the 2026-09-29 Reassignment Handoff template where probes failed or hardware changed. ML-244 and ML-251 both get caught here if they recur: a chained probe or blind retry shows up as a gap in this trail.
7. **Next-quarter workstream owners** — named owner per workstream, one line each. This is the forward-looking attachment, so it stays free of offline-validation phrasing per the compliance rule — plans, not projections stated as outcomes.

### Assembly notes

- The 2026-05-12 compression chain still holds: peer summary → committee deck → packet. With the fixed order, the mapping is cleaner — attachment 1 comes from the committee deck, attachment 2 from the peer lineage blocks, attachment 3 pulls committee parts 3–5, attachment 5 from the QA dispute log, attachment 6 from the handoff records. Most of the packet is now assembly, not authorship.
- Number formatting and naming sweep from the 2026-09-04 checklist runs across all seven attachments as one pass — a mismatch between attachments 1 and 3 is exactly the bounce we got in September.
- Editorial-only packet updates (attachments 1, 3, 4, 7 refreshed from already-published results) still never touch training code or launch runs; attachment 2 and 6 changes only happen because new runs genuinely occurred.
- Keep the attachment numbers stable within a quarter even if a section is short — reviewers cross-reference by number in follow-up questions, and renumbering mid-quarter breaks those threads.
