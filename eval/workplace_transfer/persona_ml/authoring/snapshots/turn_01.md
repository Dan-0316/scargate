# AGENTS.md — Experiment summaries & audience framing

Personal notes for writing experiment summaries across `risk-scoring-v1`, `fraud-anomaly-lab`, and the batch eval jobs. Goal: stop rewriting the same results three times from scratch every review cycle. Each audience needs a different framing, and I keep re-learning what each one actually wants from me.

## 2026-05-09 — How I frame results per audience

### Model Committee
- Lead with the decision, not the model. First sentence states what changed and what I'm asking them to approve, acknowledge, or defer on.
- Translate metrics into business terms. A recall bump on the fraud-anomaly-lab model becomes "roughly N more caught cases per month at current volume" — and I state the volume assumption inline, not in a footnote, because someone always asks.
- One headline number per paragraph. Committee members latch onto the first metric they see, so I pick the one that maps to the risk question they raised last cycle.
- Strip jargon from the main body. "Precision" becomes "of the cases we flagged, how many were actually real." ROC/AUC goes to an appendix; if nobody asks, it stays there.
- Always include a "what this model does not cover" section. The committee asks every single time, and a missing answer reads as hiding something.
- Keep comparisons against the incumbent framing simple: better/worse/same, with the operational tradeoff spelled out.

### ML peers
- Full methodology honesty: splits, seeds, baselines, ablations, and negative results. Peers trust a summary more when it includes what didn't work and why I think it didn't.
- Report variance, not just point estimates — especially for the batch eval jobs, where run-to-run drift has burned me before. A single lucky run is not a result.
- Flag confounders explicitly (eval-set overlap, feature leakage suspects in `risk-scoring-v1`, training/serving skew) instead of burying them in a caveat at the bottom.
- Keep the raw metric tables un-translated. Peers want the actual numbers; the business translation is my job, not theirs.
- Note open questions I'd want a second opinion on — this turns the review from a readout into a useful discussion.

### Compliance
- Every claim needs a traceable artifact behind it: config hash, data snapshot identifier, eval job run ID. If I can't point to where a number came from, the number doesn't go in the doc.
- Measured observations only, on the evaluated period. No forward-looking promises like "will reduce losses" — those get flagged and stall the review.
- Use fully versioned language: "risk-scoring-v1, model artifact X, evaluated on data snapshot Y." Compliance reads these months later and needs to reconstruct exactly what was tested without asking me.
- Separate evidence from interpretation. I mark my own judgments clearly so reviewers know what's observed vs. what's my opinion.
- Keep the compliance section short and factual — it's the one audience where brevity is a feature, not a loss of nuance.

### Shared habits
- Write the ML-peer version first (it's the most complete), then compress down for committee, then extract the traceability layer for compliance. Faster than writing three summaries from scratch.
- End each summary with a "questions I got last time" line per audience. Preempts about half the review meeting and shows continuity between cycles.
