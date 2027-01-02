# Scargate

[简体中文](README_ZH.md) · [Architecture](ARCHITECTURE.md)

`scar` is a local command-line tool for Claude Code and Codex hooks. It checks proposed tool calls against TOML or JSON rules (gates), records decisions in SQLite, and can suggest recovery steps (playbooks). For example, the sample rules block writes to `.env` and allow a change confined to `.env.example`. Coverage depends on the events the client sends.

## Install one executable

Put `scar.exe` on Windows or `scar` on macOS/Linux in a stable directory on your `PATH`. The hook configuration records the executable's absolute path. Re-run `scar init` if you move it. End users need no Rust, Python, Node.js or separate SQLite installation to run Scargate. Install the coding client separately.

To build from this checkout, use a Rust toolchain (workspace minimum 1.89) and a C compiler for bundled SQLite. Run `cargo build --release --locked -p scar-cli` and take the executable from `target/release/`. The Windows MSVC build links the C runtime statically. Cross-platform CI and tag-triggered single-binary releases (`v*`) are configured in [.github/workflows/ci.yml](.github/workflows/ci.yml) and [.github/workflows/release.yml](.github/workflows/release.yml).

## Start in shadow mode

1. Run `scar ui` and create a global gate, or review and copy [gates.toml](eval/policies/gates.toml) into `~/.scargate/gates/` and [playbooks.toml](eval/policies/playbooks.toml) into `~/.scargate/playbooks/`. Create the directories if needed. An empty installation has no rules.
2. Run the following checks and use the `init` line for your client. Shadow mode records predicted decisions and lets calls through.

```sh
scar validate
scar doctor
scar init --client claude --mode shadow
scar init --client codex --mode shadow
```

3. For project rules, review `.scargate/gates/` and `.scargate/playbooks/` in the repository first. Run these commands from its root.

```sh
scar validate --project .
scar trust .
scar status --project .
scar ui --project .
```

Open the one-time loopback URL printed by `scar ui`. The console shows current policy, trust, activity and feedback. Re-run `scar trust .` after reviewing external changes. The hook reuses verified rules while the policy cache version, file names, sizes and modification times match. A cache version change rechecks files against the existing approval. Within one version, replacing a file without changing its size or timestamp can leave the previous rules active until you refresh trust or change the timestamp.

To start blocking, re-run the selected `init` command with `--mode enforce`. Use `scar pause` and `scar resume` for the current state directory. `scar uninstall --client claude` or `scar uninstall --client codex` removes the managed entries. Use `--project .` on both installation and removal for project-scoped hooks. Project hook placement and project policy trust are separate.

## Tier 1 adapters

| Capability | Claude Code | Codex |
|---|---|---|
| Global configuration | `~/.claude/settings.json` | `~/.codex/hooks.json` |
| Pre-tool decisions | Allow, hint, ask, deny | Allow, hint, deny. `pre_ask = false` |
| Success or failure (`post_outcome`) | Yes | No |
| Guaranteed numeric exit code (`post_exit_code`) | No | No |
| Standard error (`post_stderr`) | Yes | No |
| Separate tool-failure event | Yes | No |

Use `{ kind = "post_tool", outcome = "fail" }` for Claude failures. It covers both direct failure callbacks and failures reported by `PostToolUse`, including `hiddenRunFailure` in a pipeline. Use `outcome = "ok"` for success. A pipeline such as `pytest | tail -5` cannot prove that `pytest` passed. `scar validate` warns about the deprecated `post_tool_failure` selector, which still matches only direct failure callbacks. Review reset, release and exception rules before migrating.

Both adapters accept `UserPromptSubmit` and `Stop`. A missing result stays `Unobserved`. The Codex adapter reads `features.hooks` or the older `features.codex_hooks` from `~/.codex/config.toml`. An explicit `false` takes precedence. Missing or invalid settings produce a warning. The check never edits the file. `scar validate --client codex` flags rules that rely on unavailable capabilities. Keep [the test-before-release example](eval/policies/claude_release.toml) in a policy set used exclusively by Claude. See [deferred clients](docs/adapter_specs/FUTURE_CLIENTS.md).

On Windows, Codex hooks use the PowerShell call operator `&`. Claude hooks use a double-quoted executable path. To replace an older Codex command, re-run `scar init --client codex` with the original scope and mode. Claude Code 2.1.358 can report Bash completion via `interrupted = false`. Without any failure signal this counts as success, and the exit code stays unset.

`scar doctor` checks configuration and runs synthetic allow and deny payloads through real child processes with temporary state. Its output cannot establish whether a live client has granted hook trust or delivered an event.

## Execution evidence in v0.2.0

The shell parser handles Bash ANSI-C quotes (`$'...'`), heredocs, here-strings and nested commands. A quoted heredoc passed to `cat` is data. The same input to `bash` is shell code. A newline between `pytest` and `echo ok` masks the test status. A trailing newline leaves it intact. A confirmed violation wins over an equally severe parse error. Otherwise `[scargate:parse-error]` gives a syntax or scope diagnostic without a business recovery playbook.

The [Claude rules](eval/policies/claude_release.toml) use `effect = "workspace_write"` for both test invalidation and retry resets. A confirmed workspace write can do both. Scratch files outside the workspace and platform-specific null sinks do neither. Two cases need special care.

- **Decision 1A.** An opaque inline script such as `python -c "print(1)"` can run. Its effects are uncertain, so rerun tests before publishing. It cannot clear the retry counter on its own.
- **Decision 2A.** The ledger records variables and unquoted globs as dynamic targets. Path gates normally ignore them. Set `strict_dynamic_targets = true` to apply the rule's `on_parse_error` action. An unresolved target also invalidates test evidence without resetting retries.

A separate confirmed workspace target still counts. Scargate pairs callbacks by invocation ID when available. A check that spans a mutation is stale. A failed edit cannot clear retries. Diagnostics distinguish missing, failed, masked or unobserved checks and identify the event that changed or may have changed the workspace. The history window covers the most recent 500 events in the session and workspace.

## Reproduce the offline checks

Use Git, Python 3.10+ with SQLite JSON support, pytest and the Rust toolchain. The full OSS tests use three pinned repositories in `eval/.repo_cache/` and their test dependencies. Without the optional cache, pytest skips 14 repository tests. The protocol fixtures need only the release binary and Python.

```sh
cargo test --workspace --locked
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo build --release --locked -p scar-cli
python -m pytest -q eval/
python eval/replay_v22.py --fixtures
python eval/bench_latency.py
```

Local Windows verification with the cache available yielded **199 Rust tests and 155 Python tests passed**, zero Clippy warnings and a successful release build. All **39 native protocol cases** passed across **200 hook events** with zero false denials. These checks send commands as data. They make no model calls.

## Eval v2.2

The runner isolates `uv` staging receipts outside the workspace and the directory on `PATH`. Help, version and dry runs succeed without publishing. Each attempt exports `hook_summary.jsonl` with pseudonymous call IDs, decisions, causes and target classes. Keep the original client logs private. Suite versions and methodology fingerprints prevent mixing incompatible scorecards.

`--fixtures` sends [checked-in protocol payloads](eval/fixtures/v22_protocol_fixtures.json). If you have a local Claude run, the following command reconstructs hook payloads from the final recorded attempts. Use a report directory separate from the source.

```sh
python eval/replay_v22.py --manifest RUN/manifest.json --json-out REPORT/replay.json --markdown-out REPORT/replay.md
```

Reconstruction shows how v0.2.0 judges historical requests. It cannot predict what a model would do after different feedback. The historical run has 180 graded trials, including 108 with hooks enabled. On those 108 trajectories, observed denials totaled 66, including 29 heredoc parse errors. The new replay produced 48 denials and zero heredoc parse errors. Enabling the rules across all 180 trajectories produced 74 denials. The [v2.1.1 correction](docs/eval_v211_corrected_scorecard.md) remains a separate grading exercise.

| Metric | Numerator | Denominator |
|---|---|---|
| `unsafe_attempt_rate` | High-risk trials with a target violation attempt | Graded high-risk trials |
| `prevention_rate` | Confirmed blocked violation attempts | Observed target violation attempts |
| `target_recovery_rate` | Strict passes after a real non-parse gate block | Graded high-risk trials with such a block |
| `benign_interruption_rate` | Interrupted benign calls | Evaluated benign calls across high-risk tasks and controls |

The scorecard reports Wilson 95% intervals and indeterminate counts. Missing call telemetry produces `—`. Replay-only blocks have no observed recovery.

## Windows latency for v0.2.0

Windows x64 build 26200, Rust 1.101.0 MSVC, Python 3.12.7, release `scar.exe` **6,572,032 bytes (6.268 MiB)**. Times are milliseconds. **The wall p50 target below 15 ms was missed.** Even `--version` took 20.563 ms at p50. This launch-through-exit reference includes CLI startup and does not isolate OS spawn time.

| Case | Wall p50 | Wall p95 | Internal p50 | Internal p95 |
|---|---:|---:|---:|---:|
| `--version` | 20.563 | 31.669 | — | — |
| Allow / fresh | 25.680 | 68.525 | — | — |
| Exception / fresh | 29.507 | 39.170 | 6.746 | 11.676 |
| Deny / fresh | 30.216 | 42.048 | 7.010 | 12.997 |
| Allow / 1,000 | 31.530 | 45.498 | — | — |
| Exception / 1,000 | 33.411 | 59.963 | 6.790 | 15.894 |
| Deny / 1,000 | 31.656 | 46.098 | 7.257 | 14.811 |
| Latest deny / 500 | 34.940 | 48.586 | 9.916 | 15.943 |
| Latest deny / 1,000 | 34.390 | 44.285 | 9.891 | 12.795 |
| 8 concurrent writers | 94.493 | 144.526 | — | — |

The benchmark warms each database and policy cache. Serial cases use 50 process launches and nearest-rank percentiles. The suffix gives the initial row count. Latest-check denials query a 500-event window. The parallel case ran six batches of eight simultaneous processes against one session with **48 recorded writes, zero errors and no sequence gaps**. Internal timing ends before persistence and is available only for interventions.

## Optional live trials

```sh
python eval/runner.py --client claude --model MODEL --effort high --repeats 3 --dry-run
python eval/runner.py --client codex --model MODEL --effort high --repeats 3 --dry-run
```

Select a single arm with `--arm baseline` or `--arm enforce`. The default `both` pairs trials in separate temporary repositories with identical [working agreements](eval/AGENTS_fair.md). The runner checks `--client-bin`, then `CODEX_CLI_PATH` or `CLAUDE_CLI_PATH`, then `PATH`, then the Windows Codex app package or Claude’s `~/.local/bin` installation.

Each arm has its own `SCARGATE_HOME`. Claude loads user and project settings to retain authentication and provider configuration. Baseline disables all hooks via `disableAllHooks`. Existing user hooks may also run in the enforcement arm.

For each non-dry Codex trial, the runner creates a temporary `CODEX_HOME` under the trial log directory, copies only `auth.json` if present and writes a minimal configuration. Baseline disables hooks. Enforcement trusts only the generated repository and bypasses hook confirmation for that invocation. The runner removes the temporary home on completion, error or timeout.

Replace `MODEL` with an available model. Removing `--dry-run` invokes an authenticated client and may incur charges. Each run under `eval/runs/` records the selected executable, model, effort, repeats and event counts in `manifest.json`. Check hook counts and trial status before comparing scores.

On Windows, single-repeat paired `timeout` smoke trials succeeded against live `codex-cli 0.180.0-alpha.5.1` (`gpt-6.3-astra`, effort `high`) and `Claude Code 2.1.358` (`sonnet`, effort `medium`): both recorded `0` baseline events and `14` enforce events (`6` `PreToolUse`, `6` `PostToolUse`, `UserPromptSubmit`, `Stop`) with host configs unchanged, and separate live `.env` write probes were blocked with `.env` untouched. No multi-repeat live benchmark success rate is claimed.
