# Scargate

**Turn repeated corrections into local checks for AI coding agents.**

[简体中文](README_ZH.md) · [User guide (ZH)](docs/USER_MANUAL_ZH.md) · [Evaluation](eval/README.md) · [Roadmap (ZH)](docs/ROADMAP_ZH.md) · [MIT](LICENSE)

> “Leave `.env` alone. Put sample settings in `.env.example`.”

A gate matching `.env*` would catch the mistake **and block the fix**. Scargate v1.3.0 replays examples of both operations before you enable a gate. You can inspect what it would block, run it in shadow mode, then review what happened after a real intervention.

## Start with a local audit

From this checkout, use Python 3.10 or later. The hook runtime uses the standard library. Optional extras include `.[yaml]` for YAML rules and `.[dsh]` for compressed DSH transcripts.

```sh
python -m pip install .
scar --version
scar doctor
scar audit --clients codex
scar ui --clients codex
```

These commands do not mount hooks or require a model. `doctor` runs synthetic adapter checks. `audit` reads local history. `ui` starts a loopback console until you stop the server with Ctrl+C. With no transcripts, there may be no evidence to replay.

## Try one gate

1. Put [protect-env.json](examples/protect-env.json) in `.scargate/gates/` inside a project. It starts in shadow mode. Personal gates live in `~/.scargate/gates/`.
2. Inspect **all** project rules, then run `scar trust .` at the project root. Review and renew trust whenever those rules change.
3. Run `scar backtest --project . --clients codex --json`. Inspect the examples, control counts and unknown sessions.
4. Run `scar init --client codex --shadow` to install the client hook. This writes client configuration. Observe actual hits before enabling enforcement.

Use `scar review --project .` to review project candidates and shadow gates. Both the gate and the client must be enabled for blocking. After re-approving any changed project rules, use `scar init --client codex --enforce` when ready. Return to observation with `--shadow` or remove this hook with `scar uninstall --client codex`. For a project-local hook, use the same `--project .` on installation and removal.

### Optional rule generation

`scar pin "Keep .env unchanged. Edit .env.example instead." --provider claude` translates a specific instruction. `scar mine --clients codex --provider claude` extracts candidate rules from corrections. By default the earlier 70% of sessions supply examples and the rest are held out. `--clients` selects history sources and `--provider` selects the translator.

These commands can incur model charges. For an OpenAI-compatible provider, use `--provider byok` with `SCARGATE_BASE_URL`, `SCARGATE_MODEL` and `SCARGATE_API_KEY`. Check the provider, outgoing content and local CLI permissions before use.

## What's new in v1.3

| Failure | Behavior | Regression |
|---|---|---|
| A gate also blocks the suggested fix | Replay checks `must_allow` inputs and reports `reject_counterexample` with example events | [Controls](tests/test_v13_counterexamples.py) |
| An A100 check is followed by a T4 result | `require_latest` checks the latest matching result in the same workspace. T4 or a failed recheck invalidates the earlier success | [Freshness](tests/test_v13_latest.py) |
| A gate changes after an intervention | New decisions include a snapshot of the executable fields. `scar explain` identifies its source and digest. Legacy rows are explicitly recomputed with the current rule | [Snapshots](tests/test_v13_gate_snapshots.py) |

**Upgrading from 1.2** — Reinstall the package and repeat `scar init` with each mounted client's original project, profile and configuration options to refresh the runtime copy. Omitting the mode preserves a previously configured client mode. Existing `require_prior` rules still accept any qualifying prior check. To require the latest result, change the sequence mode and recompile as shown in the [GPU example](examples/latest-gpu.json). The example accepts only A100/H100. The evaluation fixture checks for a non-T4 result. Both rely on reported tool events.

## Reading the evidence

- **Hit** means the rule would intervene. `must_allow` is a replay assertion only. It never grants an execution exception. Simple `match` gates can also use a concrete `resolved_by` input as a control. Compound commands, multi-target calls and output-dependent recoveries cannot establish such a single safe input.
- **Control conflict** prevents direct enforcement. Fix the rule or save it in shadow mode and explicitly override the warning in `scar review`. A mined blocking file wildcard without holdout controls gets `insufficient_controls`. An `admit` verdict only covers the checks performed. Unlabelled behavior still needs review.
- **Verified Save** counts one evidenced recovery within a turn. The overall task can still fail. Inspect `scar explain <event_id>`, mark mistakes with `scar feedback <gate_id> <event_id> false_positive`, then preview `scar refine <gate_id>`. Add `--apply` to apply a proposal or `--rollback` to restore the previous file.
- **Compliant completion** requires a separate task checker. The [evaluation protocol](eval/README.md) separates violations, incomplete work, invalid attempts and recoveries. It pairs comparable trials by client, version, model, task and repeat. The 20 synthetic tasks use preset rules. They do not establish mining accuracy or superiority over prose instructions.

## Scope and limits

Adapters cover Claude Code, Codex, Antigravity, DeepSeek Harness, Qoder CLI and Cursor. There is also a [custom Python agent example](examples/python_agent_guard.py). Tool phases, available output and hint delivery vary by client. Test actual client behavior before relying on a rule.

Matching, replay and local accounting make no model calls. Hints, retries and rule generation can consume tokens. Treat session logs, snapshots, ledgers and exported reports as sensitive. Redaction covers known patterns only.

The hook can fail open on missing evidence, unsupported events or runtime errors. Use OS isolation, permission controls and independent checks at the point of execution for critical operations.

## Development

```sh
python -m pip install -e ".[dev]"
python -m pytest -q
```

The test suite uses temporary workspaces, synthetic events and simulated clients. Live experiments run real commands and can incur charges. Read the [evaluation guide](eval/README.md) first.
