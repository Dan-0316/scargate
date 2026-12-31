# AGENTS.md — ml-exp Experiment Communication & Reproducibility

## Purpose

This document defines how members of the transaction risk modeling team (`ml-exp`) document machine learning experiment runs and communicate results to three recurring audiences: the Risk Committee, fellow ML engineers, and compliance reviewers. Every experiment run that could influence a modeling decision should be summarized in a way that is accurate for technical readers and understandable to non-technical reviewers. When in doubt, write for the least technical audience in the room and link to technical detail rather than embedding it.

## Audience Guide

### Risk Committee

The Risk Committee cares about model risk, not implementation detail. Summaries for this group should:

- State the business question the experiment answers in one sentence.
- Report headline metrics with directionality explained (e.g., "higher is better" or "fewer false positives at fixed recall").
- Call out any change that could affect production behavior or risk appetite.
- Avoid jargon; expand acronyms on first use.
- Be explicit about limitations and what the experiment does NOT prove.

### ML Engineers

Engineer-facing summaries can assume shared technical context but must still be complete:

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
