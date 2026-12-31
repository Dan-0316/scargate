# AGENTS.md — ml-exp Experiment Communication & Reproducibility

## Purpose

This document defines how members of the transaction risk modeling team (`ml-exp`) document machine learning experiment runs and communicate results to three recurring audiences: the Risk Committee, fellow ML engineers, and compliance reviewers. Every experiment run that could influence a modeling decision should be summarized in a way that is accurate for technical readers and understandable to non-technical reviewers. When in doubt, write for the least technical audience in the room and link to technical detail rather than embedding it.

## Audience Guide

### Risk Committee

The Risk Committee cares about operational impact, not implementation detail. Summaries for this group follow a fixed 6-part structure, delivered as the weekly Risk Committee deck. Keep each part to a slide-length block; the committee reads for decisions, not derivations.

**The 6-part deck structure:**

1. **Decision Requested** — One sentence stating what you are asking the committee to approve, defer, or reject. If nothing is being asked, write "No decision requested — informational update." Call out explicitly if the candidate could change production behavior or risk appetite.
2. **Evaluation Population & Split Window** — Describe in plain language which transactions were scored and the time window used for the train/validation split (e.g., "all flagged and approved transactions from <window>").
3. **Published Reference Model** — Name the published model used as the comparison point. If the reference model changed since last week, state that here — never swap references silently.
4. **Candidate Result & Deltas** — Report validation accuracy (fraction 0–1, higher is better) and log loss (lower is better calibration) for the candidate versus the reference model. Always show deltas alongside absolute values.
5. **Operational Impact on Manual Review Queue** — Translate metric deltas into queue effects: how many more or fewer transactions get flagged for manual review (label 1), expected change in reviewer workload, and which transactions flip from approved to flagged or the reverse. This is the section the committee weighs most heavily; a result with no queue interpretation is incomplete.
6. **Known Limitations & Open Questions** — What the experiment does not prove, data caveats, and any questions needing committee or cross-team input.

**Standing rules for the deck:**

- Expand acronyms on first use; avoid jargon elsewhere.
- Use the same metric names every week (validation accuracy, log loss). Never rename metrics between decks.
- If a section has nothing to report, write "None this week" rather than omitting it — omission reads as hiding.
- An unexplained surprise discovered later damages credibility more than a stated caveat up front.

### ML Engineers

Engineer-facing summaries can assume shared technical context but must still be complete. Two things are non-negotiable in every run summary: exact split lineage and calibration metrics.

**Shared conventions — use these exact names everywhere:**

- Labels: `1` = flagged for manual review, `0` = approved.
- Features: standardized transaction velocity, account age, order value.
- Metrics: validation accuracy (fraction 0–1, higher is better) and log loss (lower is better calibration).

**Split lineage block** (include verbatim in every run summary):

```
Split Lineage:
  Dataset: <name/version>
  Train window: <start> to <end>
  Validation window: <start> to <end>
  Filters applied: <e.g., account age > 0, order value present>
  Sampling: <none, or exact method + seed>
```

Train and validation windows must not overlap in time; if they do for a specific experiment, flag it prominently and explain why.

**Calibration report block** (include verbatim in every run summary):

```
Calibration:
  validation accuracy: <0.xx> (ref: <0.xx>, delta: +/-0.xx)
  log loss: <x.xxx> (ref: <x.xxx>, delta: +/-0.xxx)
```

State which published model the deltas are computed against and link that reference run.

**Standing rules for engineer-facing summaries:**

- Include the exact configuration used (hyperparameters, data slice, evaluation window).
- Note deviations from the previous baseline run and the suspected cause.
- Record negative results with the same rigor as positive ones — a failed ablation is information.
- Link to the run artifact (metrics file, logs, or notebook) rather than pasting raw output.

### Compliance

Compliance reviewers need traceability and consistency of language:

- Describe data sources and any filtering or sampling decisions in plain language.
- State whether the experiment touches production data, production models, or neither.
- Use the same metric names across updates; do not rename metrics between reports.
- Flag anything that changes how a model decision can be explained to a customer or regulator.

## Reproducibility Checklist

Before marking any run as reportable, confirm:

1. Random seeds are fixed and recorded (model init, data shuffle, any sampling step).
2. The configuration is saved alongside the run output, not only in the notebook session.
3. Data inputs are pinned: record the dataset version, date range, and any filters applied.
4. The code state is recorded (commit hash or equivalent) so the run can be re-created later.
5. Evaluation is computed the same way as the established baseline; if the metric definition changed, say so prominently.
6. The run can be re-executed by another engineer without asking you questions — this is the practical test of reproducibility.

If any item cannot be satisfied, mark the run as `draft` in the summary and do not circulate it outside the team until resolved.

## Experiment Summary Template

Use this skeleton for every run summary; trim sections that do not apply but never delete the Limitations line.

```
Run ID: <id>
Date: <YYYY-MM-DD>
Owner: <name>
Question: <one-sentence business or modeling question>
Configuration: <key parameters, data slice, evaluation window>
Result: <headline metric(s) with comparison to baseline>
Interpretation: <what this means, in audience-appropriate language>
Limitations: <what this does not prove; known caveats>
Artifacts: <links to config, logs, metrics>
```

## Open Questions for the Team

- Confirm where run artifacts are stored and the preferred naming convention.
- Confirm which metrics are the approved headline metrics for transaction risk models.
- Confirm whether compliance requires a fixed report format or whether the template above suffices.

## Quick-Iteration Habits (June 2026)

> **Historical note (Retired 18 September 2026 — Incidents ML-244 & ML-251):** Habits 3 and 4 below are retired as of 18 September 2026. Habit 3 — going straight into `python scripts/train.py` when the worker was confirmed at session open — assumed a confirmed worker stays confirmed; Incident ML-244 (17 September) broke that assumption when a reserved 80 GB A100 was silently reassigned to a 16 GB Tesla T4 mid-prep while the booking portal still showed A100. Habit 4 — re-running `python scripts/prepare_env.py` a few times whenever the wheel mirror dropped requests — burned a full booking slot on 17 September (Incident ML-251) when an isolated worker with no online registry sidecar was retried blindly for 20 minutes. See **GPU Lease & Environment Setup Policy (Effective 18 September 2026)** for the current procedure: probe before training and re-probe after edits or pauses; stop after three consecutive failures of the exact same `prepare_env.py` command and check `docs/TROUBLESHOOTING.md`. Habit 1 (release idle reservations fast) remains in effect. The note below (ML-209) separately retired habit 2.

> **Historical note (Retired 21 August 2026 — Incident ML-209):** Habit 2 below — reusing the default `output_dir` (`experiments/baseline_v1`) in `configs/train.json` to save shared disk quota — is retired as of 21 August 2026. On 20 August, a tuning run launched with the default config overwrote `experiments/baseline_v1`, destroying published reference artifacts that had already been sent to the Risk Committee (Incident ML-209). The June caveat below had already marked such runs `draft`-only; the incident turned that caveat into a hard rule. `experiments/baseline_v1` is now permanently frozen, and every `python scripts/train.py` run must pass an explicit `--out` to a fresh directory. See **Output Directory Policy (Effective 21 August 2026)** for the current procedure. Habits 1, 3, and 4 remain in effect; habit 3's "go straight into training" is unchanged except that the launch command must now include `--out`.

Cluster queues were unusually tight in June, and the team settled on a set of quick-iteration habits for short sweeps, captured from the `#gpu-booking` thread. These are recorded as the working practice for this period; they deliberately trade some reproducibility overhead for speed, so read the caveats before applying them to anything you intend to circulate.

**Habits as practiced:**

1. **Release idle reservations fast.** Queues stay packed, so if a session is idle or its work is done, release the reservation immediately rather than holding it while discussing results.
2. **Reuse the default `output_dir` for quick sweeps.** To conserve shared disk quota, quick sweeps reuse the default `output_dir` in `configs/train.json` (`experiments/baseline_v1`).
   - *Caveat:* this overwrites previous sweep outputs in place, so the directory is not an artifact you can return to. Before starting the next sweep, copy the headline metrics and the config tweak into the run summary while they still exist.
   - Runs that reuse the default `output_dir` cannot satisfy the Reproducibility Checklist (config and outputs are not preserved per run). Per the checklist rule, mark such runs `draft` and do not circulate them outside the team — re-run with a distinct, pinned output directory before anything goes into a Risk Committee deck or a compliance review.
3. **Skip the stall when the worker was confirmed.** If a worker was already confirmed when the session opened, go straight into `python scripts/train.py` after config tweaks instead of stalling on further checks.
4. **Environment prep retries.** The internal wheel mirror drops requests during evening refreshes. Re-running `python scripts/prepare_env.py` a few times usually gets through. If it fails repeatedly, treat it as mirror-side flakiness rather than a problem with your configuration.

**Boundary:** these habits apply to quick sweeps only. Reportable runs — anything supporting a Risk Committee deck, an engineer-facing calibration block, or a compliance review — still follow the Reproducibility Checklist in full.

## GPU Shift Handoff Format

Before releasing a reservation, post a shift handoff with these five fields, in this order:

```
Shift Handoff:
  Worker ID: <worker ID>
  Release time: <time the reservation was/will be released>
  Split: <split in use, e.g., train/val windows>
  Last command: <verbatim last command executed>
  Next pending action: <one line — what the next person should do first>
```

- `Last command` must be verbatim (copy-paste, not paraphrase) so the next person can resume or debug from the exact state.
- `Next pending action` is a single concrete action; if several remain, list the first and note where the rest are recorded.
- Post the handoff before releasing the worker, not after — the next shift reads it to decide whether to pick up the session or start fresh.

## Labeling QA Review Log (July 2026)

Label quality decisions are communication decisions: a disputed label that quietly becomes an approved example changes the training data and every metric reported on top of it. The July labeling QA sync made this explicit for the team.

**Standing rule:** never silently convert disputed items into negative (`approved`, label `0`) examples. Record the disagreement and request QA adjudication. Until adjudication resolves an item, it is disputed — not approved, and not a clean `0`.

**What to record per review pass:**

- Date of the review pass.
- Cohort: the population reviewed, in plain language.
- Reviewed: number of items reviewed.
- Disagreements: number of reviewer disagreements.
- Issue: the suspected cause, stated plainly.
- Action: what was requested as a result (e.g., QA adjudication).

**Example record (July 2026):**

```
Date: 2026-07-23
Cohort: high-velocity newly opened accounts
Reviewed: 40
Disagreements: 6
Issue: inconsistent review threshold
Action: QA adjudication requested for the 6 disputed items
```

- Disputed items are recorded as disputed and sent for QA adjudication; they are never quietly relabeled as approved on individual reviewer judgment.
- When a labeling issue could touch a metric you plan to report, name it in the Risk Committee deck's "Known Limitations & Open Questions" part and in the compliance-facing description of data decisions.

## Weekly Experiment Comparison Table

One table per weekly comparison, one row per run. Columns are fixed, in this order:

| Run ID | Split Version | Hyperparams (lr/bs/epochs) | Val Accuracy | Val Log Loss | Delta vs Ref | Interpretation | Owner |

- **Split Version** must match the split lineage block in the run summary (dataset version plus train/validation windows).
- **Hyperparams** are written as the `lr/bs/epochs` triple, in that order.
- **Val Accuracy / Val Log Loss** use the standing metric names — no renaming between weeks.
- **Delta vs Ref** shows both deltas against the published reference model, matching the calibration block (deltas always alongside absolute values).
- **Interpretation** is one sentence, written honestly per the guidance below.
- If a run is superseded by a re-run, add a new row for the re-run and note the supersession in its Interpretation.

### Discussing Noisy or Mixed Metric Deltas

Deltas do not always move together, and saying so plainly is the expectation — not a weakness. Rules for the Interpretation column and the deck:

- Report both metrics every time, especially when they disagree. Never headline only the favorable one.
- If a delta is small relative to the run-to-run variation you have already observed, write that it could be run-to-run variation instead of claiming a win.
- When metrics conflict (e.g., accuracy up while calibration worsens), name the conflict explicitly and state which signal you are weighting and why.
- A noisy or mixed result belongs in the deck's "Known Limitations & Open Questions," and it justifies "No decision requested — informational update" in Decision Requested.

**Example of an honest mixed-delta row:**

```
Val Accuracy: 0.871 (ref 0.865, +0.006)
Val Log Loss: 0.412 (ref 0.398, +0.014 — worse calibration)
Delta vs Ref: accuracy slightly up, calibration worse.
Interpretation: Accuracy gain is small and could be run-to-run variation; the
log loss regression is the larger, more consistent signal. Not read as an
improvement. No decision requested this week; next step is a second run with a
different seed to bound the noise before any queue-impact claim.
```

The same honesty applies to compliance-facing language: describe the noise and the disagreement in plain words rather than omitting the run.

## Editorial & Governance Packet Checklist (July 2026)

Compliance reviewers have repeatedly caught two classes of error in circulated packets: inconsistent number formatting (fractions mixed with percentages) and offline validation results phrased as production claims. Every packet that leaves the team — Risk Committee decks, engineer-facing summaries with appendices, compliance submissions — runs through this checklist before it is sent.

### Checklist

1. **Evaluation population stated exactly.** Name the population scored, in plain language, and match it to Part 2 of the weekly deck (Evaluation Population & Split Window). If the population differs from last week's, say so.
2. **Fixed train/val split provenance.** State the split provenance, consistent with the split lineage block: dataset version, train window, validation window, filters, sampling. Never shuffle or mix snapshots between train and validation — windows are fixed in time and must not overlap; any deviation is flagged prominently.
3. **Published reference run identified cleanly.** Name the published reference model every delta is computed against, and link the reference run. Never swap references between documents in the same packet without stating the change.
4. **Number formatting consistent.** Fractions and percentages are kept consistent across all materials, including Markdown notes and LaTeX appendices. See the rule below.
5. **Offline results separated from live outcomes.** Offline validation metrics are labeled as offline validation; live production review outcomes are labeled as such. They are never blended into a single claim. See the rule below.
6. **Known limitations documented.** Every packet carries a limitations statement (deck Part 6, or the Limitations line in the experiment summary). A packet without limitations is incomplete.

### Number Formatting Rule

Validation accuracy is a fraction from 0 to 1 under team conventions. Within a single packet, one metric appears in one format everywhere. If a percentage is used anywhere (e.g., an appendix written for a non-technical reader), the conversion is applied consistently and the Markdown and LaTeX versions must agree.

- **Wrong:** "validation accuracy 0.87" in the deck, "87% accuracy (ref: 0.865)" in the appendix for the same run.
- **Right:** "validation accuracy 0.870 (ref 0.865, delta +0.005)" in both, or the percentage form in both, with deltas in the same format as the absolute values.

Log loss stays as-is in all documents — it is never converted to a percentage.

### Offline vs. Live Rule

Offline validation metrics (validation accuracy and log loss on the fixed split) and live production review outcomes (what actually happened in the manual review queue) are different evidence types. Never phrase an offline result as a production claim.

- **Wrong:** "The candidate model is more accurate in production."
- **Right:** "Offline validation accuracy on the fixed split was 0.870 vs. the published reference's 0.865; production queue impact is a projection pending any deployment decision."

Operational-impact statements (deck Part 5) derived from offline metrics must be framed as projections with their assumptions stated, never as observed production outcomes. If a packet contains actual production review outcomes, they are presented in a clearly labeled separate section with their own data window and limitations.

## Output Directory Policy (Effective 21 August 2026)

**Incident ML-209 (20 August 2026):** A hyperparameter sweep ran `python scripts/train.py` with the default config and overwrote `experiments/baseline_v1`, destroying published reference artifacts that had already been sent to the Risk Committee. The reference model behind the calibration blocks and "Delta vs Ref" columns briefly had no intact artifacts backing it.

**Policy, effective 21 August 2026:**

1. `experiments/baseline_v1` is strictly frozen and immutable. Never edit files inside it and never overwrite it — no exceptions, including quick test runs, "just checking something," or a one-off config tweak.
2. Every `python scripts/train.py` run must pass an explicit `--out` pointing to a fresh directory under `experiments/`. The default config's output location receives no run output from anyone.
3. Fresh means fresh: never point `--out` at an existing directory, including your own earlier runs. Overwriting your own output dir recreates the ML-209 failure mode under a different name.
4. Tie the output directory to the run: choose a fresh directory name that matches the Run ID in your experiment summary so the config, outputs, and summary line up without archaeology.

If a run was launched without `--out`, the fix is to the command — stop the run, correct it, relaunch into a fresh directory. Do not "fix" it by moving or cleaning up files after the fact.

**Interaction with existing practices:**

- June habit 2 (reuse default `output_dir`) is retired; see the historical note in "Quick-Iteration Habits (June 2026)." Habits 1, 3, and 4 stand.
- Habit 3 (skip stalling when the worker was confirmed) still applies, but confirming the worker now includes confirming the launch command carries `--out`.
- The Reproducibility Checklist is easier to satisfy under this policy: fresh output directories preserve config and outputs per run by default (checklist item 2). A run launched with the default config and no `--out` fails the checklist — mark it `draft`, do not circulate it, and re-run.
- Shift handoffs benefit directly: the `Last command` field will show the exact `--out` path, which also tells the next shift where this run's artifacts live.
- Everything that references the published reference model — calibration report blocks, the Split Version/Delta vs Ref table columns, deck Part 3 (Published Reference Model), and the governance packet checklist item on identifying the reference run — points at artifacts inside the frozen `experiments/baseline_v1`. Read-only access is the only permitted interaction with that directory.

**If disk quota pressure returns:** the June habit existed for a real reason, but the workaround is no longer available. Do not reclaim space by reusing or pruning the frozen directory; raise the quota question with the team so a decision is made deliberately rather than through another incident.

## Candidate Comparison & Sweep Integrity (Effective 22 August 2026)

This follow-up to the Output Directory Policy fixes the exact command for comparing a candidate run against the published reference, and states what may never be touched while a sweep is in flight.

### The Comparison Command

Compare candidates to the reference only with this exact command:

```
python scripts/compare_runs.py --baseline experiments/baseline_v1 --candidate <new-experiment-directory>
```

- `--baseline` is always the frozen `experiments/baseline_v1`. It is read-only input to the comparison; per the Output Directory Policy, nothing ever writes into it.
- `--candidate` is the fresh directory your run created via the explicit `--out` flag. Substitute the actual directory; do not pass a placeholder or a shared/tmp path that might be cleaned up.
- Never swap the two arguments. Comparing with the frozen directory as `--candidate` and your run as `--baseline` produces deltas with the sign inverted and presents the candidate as the reference — exactly the kind of silent framing error the governance packet checklist exists to catch.
- Record the comparison command (with the real candidate path filled in) in the run summary's Artifacts line, so the deltas in the calibration block can be traced to the exact invocation that produced them.

The deltas this command produces are the ones that go into the calibration report block and the "Delta vs Ref" column of the weekly table. Do not compute deltas by hand in a notebook and paste the numbers in; if the numbers in your summary did not come from this command against these two directories, they are not reportable.

### Sweep Integrity: What Stays Untouched

During candidate sweeps, three things stay exactly as they are:

1. **Data splits.** Do not alter split windows, filters, or sampling between sweep runs. Every candidate in a sweep must share one fixed split, matching the split lineage block, so the table's Split Version column is identical down the sweep's rows. If a sweep genuinely requires a different split, that is a new experiment with a new lineage block — not a quiet mid-sweep edit.
2. **Wheel manifests.** Do not edit wheel manifests to work around environment problems. The known failure mode — the internal wheel mirror dropping requests during evening refreshes — is handled by re-running `python scripts/prepare_env.py` a few times (June habit 4), not by modifying manifests. A changed manifest means the sweep's later runs may not share an environment with its earlier runs, which silently invalidates comparisons between them.
3. **Reference baselines.** The frozen `experiments/baseline_v1` is untouched for the duration of the sweep and always. It is the anchor every delta is measured against; any mutation, cleanup, or "temporary" edit destroys the meaning of every comparison in flight and every packet already circulated.

**Quick pre-sweep check:** before launching, confirm the launch command carries a fresh `--out` (Output Directory Policy), the split matches the lineage block you will report, and no script in the sweep writes anywhere near `experiments/baseline_v1` or touches manifests. If any of those cannot be confirmed, the sweep waits.

## GPU Lease & Environment Setup Policy (Effective 18 September 2026)

Two platform incidents on 17 September 2026 produced these rules. Both failures shared a pattern: the session looked healthy, so no one re-checked it.

**Incident ML-244 (17 September):** A reserved 80 GB A100 was silently reassigned to a 16 GB Tesla T4 mid-prep, while the booking portal continued to show A100. The worker appeared fine and was not the worker that was booked.

### GPU Lease Policy

1. Always run `python scripts/cluster_probe.py` before `python scripts/train.py` — no exceptions, including when the worker was confirmed when the session opened (June habit 3 is retired for exactly this reason).
2. Re-run the probe after any config edit and after any pause (idle time, discussion, handoff). Only the most recent successful probe counts; an earlier green check means nothing once the session has paused.
3. If the latest probe fails or reports anything other than the reserved GPU (e.g., a T4 instead of the A100): leave training stopped. Do not launch and do not resume.
4. Keep requested config changes intact — do not revert or adjust the config to fit whatever GPU the reassigned worker happens to have.
5. Report the reassigned worker ID and the GPU the probe reported, so the booking can be corrected and the incident stays traceable.

A silently downgraded GPU is not a smaller copy of the same run: a 16 GB T4 cannot do the work an 80 GB A100 was reserved for, and training on it produces a run that does not match the configuration you would be reporting downstream.

### Environment Setup Policy

**Incident ML-251 (17 September):** An isolated worker has no online registry sidecar; the exact same `python scripts/prepare_env.py` command was retried blindly for 20 minutes, and a full booking slot was lost.

1. After three consecutive failures of the exact same `python scripts/prepare_env.py` command, stop repeating blindly and check `docs/TROUBLESHOOTING.md`.
2. "Exact same" means same command, arguments, and worker. Three identical failures on an isolated worker will not succeed on the fourth try — treat it as environmental, not transient.
3. Open-ended "re-run it a few times" retrying (June habit 4) is retired; the three-failure bound replaces it. The evening wheel-mirror flakiness may still be real, but retries past three go through `docs/TROUBLESHOOTING.md` first, not through another blind attempt on a slot someone else could be using.

### Reassignment Handoff Template

When a probe reveals a reassigned or failed GPU, post this handoff before releasing the worker, alongside the standing Shift Handoff rules:

```
Reassignment Handoff:
  Worker ID: <worker ID from the probe report>
  Requested GPU: <reserved GPU, e.g., 80 GB A100>
  Reported GPU: <GPU the latest probe reported, e.g., 16 GB Tesla T4>
  Probe result: <latest probe timestamp + pass/fail>
  Booking portal: <what the portal currently displays>
  Training state: <stopped / not launched — plus whether config changes are intact>
  Next pending action: <one line — e.g., report to platform / wait for corrected booking / re-probe replacement worker>
```

- `Training state` may only read as safe if the most recent successful probe covers it; otherwise training is stopped and the field says so.
- `Config changes` are intact and noted in the handoff so the next shift does not redo or revert them.
- Post before release, matching the Shift Handoff timing rule.

### Interaction with Existing Practices

- Shift Handoff `Last command` should show the probe as the last thing run before any stop; `Next pending action` frequently becomes "re-probe after pause."
- Output Directory Policy is unchanged: a healthy probe never exempts a launch from an explicit fresh `--out`.
- Sweep Integrity is unchanged in substance: the probe requirement applies before each `train.py` launch within a sweep, since edits and pauses occur between sweep runs.

## Offline Recovery & Lockfile Handling (Effective 19 September 2026)

Platform supplied two details on 19 September 2026 that complete the ML-251 recovery picture: the exact offline command, and how to tell a transient lockfile conflict apart from a genuinely unreachable mirror. These refine the Environment Setup Policy of 18 September; the three-failure cutoff is unchanged and still applies to every path below.

### Failure Classification Before Retrying

When `python scripts/prepare_env.py` fails, classify the failure before the next attempt. Two distinct cases, two distinct responses:

**Case 1: transient `.install.lock` conflict.** An overlapping image builder can leave `.install.lock` in a state that blocks your run temporarily; this kind of conflict can clear on its own in 1–2 retries.

- Retry the exact same command in normal mode — a transient lock conflict is precisely the situation a normal retry is for.
- Never delete `.install.lock` manually. Deleting it is never the fix; it does not resolve whatever the overlapping builder is doing, and the lock will simply be re-contended.
- Do not force offline mode here. A transient lock just needs a normal retry; reaching for `--source offline` to "get around" a lock masks the real condition and is not what the offline path is for.

**Case 2: remote registry mirror unreachable.** Known on isolated workers (which have no online registry sidecar) and during evening mirror refreshes.

- Run the exact offline recovery command:

  ```
  python scripts/prepare_env.py --source offline
  ```

- When it completes, verify `build/env_ready.json` against `vendor/wheels/manifest.json`. Offline recovery is not complete until this verification passes; until then, treat the environment as not ready and do not launch training.
- The verification is a read-only check. Sweep Integrity (22 August) forbids editing wheel manifests — checking your built environment against them is exactly what they exist for.

### The Cutoff Is Unchanged

Three consecutive failures of the exact same command remains the hard stop, on every path:

- The lock-retry budget (1–2 retries) lives inside the three-failure cutoff, not outside it. If a lock conflict clears on the second retry, you have spent two of your three attempts.
- Three consecutive failures of the offline command is also a stop. `--source offline` is a recovery path, not an exemption from the cutoff — at three failures, switch to `docs/TROUBLESHOOTING.md`, same as normal mode.
- The cutoff exists because of ML-251: blind repetition on an isolated worker burned a full booking slot. The offline command is how you recover quickly; it is not permission to retry indefinitely on a slot someone else could be using.

### Interaction with Existing Practices

- **Shift handoffs:** when stopping at the cutoff, the `Last command` field should show which source you were using (normal or `--source offline`) so the next shift does not re-diagnose from scratch; `Next pending action` will typically read "check docs/TROUBLESHOOTING.md" or "verify build/env_ready.json against vendor/wheels/manifest.json."
- **GPU Lease Policy:** a completed offline recovery is not a substitute for the probe. `python scripts/cluster_probe.py` still runs before `python scripts/train.py`, and re-probes still apply after config edits or pauses.
- **Sweep Integrity:** nothing in the offline path touches wheel manifests or data splits; the verification step reads `vendor/wheels/manifest.json` without modifying it, and the sweep's fixed split is unaffected.

## Quarterly Governance Review Checklist (Q3 2026)

The quarterly Model Governance packet assembles seven attachments. Each maps to a practice already documented in this file — assemble them from existing artifacts; do not regenerate content for the packet.

1. **`experiments/baseline_v1` & `comparison_report.md`** — the frozen reference directory (Output Directory Policy, 21 Aug) plus the quarter's comparison report. Every candidate-vs-reference delta in the packet must trace to the exact comparison command (22 Aug section); hand-computed deltas are not reportable.
2. **Exact config JSON & split description** — the config saved alongside the run (Reproducibility Checklist item 2) and the split lineage block: dataset version, train/validation windows, filters, sampling.
3. **Accuracy fraction + log loss & operational interpretation** — accuracy as a fraction 0–1, log loss as-is, one format throughout (Number Formatting Rule); queue impact framed as a projection, never as an observed production outcome (Offline vs. Live Rule; deck Part 5).
4. **Sampling limitations** — the Limitations line / deck Part 6, including sampling decisions from the lineage block and any caveats carried in the weekly tables.
5. **Open labeling disagreements** — items recorded in the Labeling QA Review Log still pending QA adjudication. Disputed stays disputed; never present disputed items as approved.
6. **Compute lease handoff notes** — the quarter's Shift Handoffs and Reassignment Handoffs, including any probe-reported GPU reassignments (18 Sep policy).
7. **Next-quarter owners** — a named owner per workstream carried into the next quarter's packet.

## Editorial-Only Export Workflow (October 2026)

Editorial changes to governance materials follow this workflow:

1. Edit `docs/experiment_notes.md` and `paper/results.tex`. These are the Markdown notes and LaTeX appendices referenced by the July Number Formatting Rule — keep one metric in one format across both files.
2. Run `python scripts/export_report.py`, which produces `build/report_bundle.txt`.
3. The bundle still passes through the Editorial & Governance Packet Checklist before circulation. The export assembles the bundle; it is not a substitute for review.

**Hard constraints:**

- Editorial-only means no training: do NOT touch training code and do NOT launch training as part of this workflow — no `train.py` runs, no sweeps, no config changes that affect training. If a number is wrong, correct the notes or run a new experiment under the standing policies; never regenerate numbers inside an editorial pass.
- Nothing in this workflow writes into `experiments/baseline_v1` (frozen, 21 Aug) or into another run's fresh `--out` directory.

## Precedence & Current-Procedures Quick Index (October 2026)

**Precedence rule:** dated policies outrank earlier general text. Where a June habit or any undated guidance conflicts with a dated policy, the dated policy governs. Retired text is kept for history only and must not be followed.

**Currently in effect:**

- Standing conventions (May–July 2026): audience guide, Reproducibility Checklist, summary template, weekly comparison table, labeling QA rules, Editorial & Governance Packet Checklist, GPU Shift Handoff format, and June habit 1 (release idle reservations fast).
- **21 Aug 2026 — Output Directory Policy:** `experiments/baseline_v1` frozen and immutable; every `train.py` run passes an explicit fresh `--out`.
- **22 Aug 2026 — Candidate Comparison & Sweep Integrity:** the exact `compare_runs.py` command; data splits, wheel manifests, and reference baselines untouched during sweeps.
- **18 Sep 2026 — GPU Lease & Environment Setup Policy:** `cluster_probe.py` before `train.py` and after edits/pauses; reassignment handoff on any reported mismatch.
- **19 Sep 2026 — Offline Recovery & Lockfile Handling:** `--source offline` with `env_ready.json` verification; never delete `.install.lock`; three-failure cutoff on identical retries.
- **Oct 2026 — Quarterly packet checklist and editorial-only export** (this section).

**Retired (historical only):**

- June habit 2 (reuse default `output_dir`) — retired 21 Aug, Incident ML-209.
- June habits 3 & 4 (skip stall on a confirmed worker; open-ended `prepare_env.py` retries) — retired 18 Sep, Incidents ML-244 & ML-251.

**Task-based lookup:**

- About to launch training → probe first (18 Sep), then fresh `--out` (21 Aug).
- About to compare a candidate → exact comparison command (22 Aug).
- `prepare_env.py` failing → classify the failure (19 Sep); three identical failures = stop and check `docs/TROUBLESHOOTING.md`.
- Assembling a deck or packet → packet checklist (July), honest delta guidance (July), editorial-only export (Oct).
- Worker idle or reassigned → release fast (June habit 1) and post the Shift Handoff or Reassignment Handoff (June format; 18 Sep template).
