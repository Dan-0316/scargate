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
