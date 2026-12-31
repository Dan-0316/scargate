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
- **Night-time wheel mirror drops → re-run env setup a few times.** The internal wheel mirror drops requests at night, and re-running the env setup script several times in a row usually got through. The failure looks like a broken environment but isn't — it's the mirror — so don't burn the lease debugging the setup script at night. A few retries, then move on.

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
