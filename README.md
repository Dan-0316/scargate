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

## Reproduce the checks

From the checkout, with Git, Python 3.10+ (SQLite JSON support) and pytest installed for evaluation, run the following commands.

```sh
cargo test --workspace --locked
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo build --release --locked -p scar-cli
python -m pytest -q eval/
python eval/bench_latency.py
```

Cargo reported **139 passed**, including the 16-process WAL test, with zero Clippy warnings. On Windows, the path tests used NTFS junctions where native symlink creation required additional privileges. The offline Python suite passed **79 tests**, including 26 runner checks and 53 Stage 0 cases. Stage 0 uses the release binary with scripted payloads for both adapters, including five traps, three negative controls and bypass regressions. Grading checks repository contents, SQL results and Git history independently of the gate patterns. No model calls are involved.

## Windows measurements (commit `b146150`)

One local run on Windows x64 build 26200, Rust 1.101.0 MSVC and Python 3.12.7. The release executable was **6,454,784 bytes (6.156 MiB)**. Each row contains 50 process launches. Times are milliseconds, using nearest-rank percentiles. **The Windows target of p50 below 15 ms was not met.**

| Case | Wall p50 | Wall p95 | Internal p50 | Internal p95 |
|---|---:|---:|---:|---:|
| `--version` | 20.604 | 47.527 | — | — |
| Allow / fresh | 36.060 | 60.198 | — | — |
| Exception / fresh | 33.815 | 43.520 | 8.125 | 11.634 |
| Deny / fresh | 35.450 | 46.071 | 8.272 | 12.144 |
| Allow / 1,000 | 33.616 | 71.483 | — | — |
| Exception / 1,000 | 36.490 | 49.050 | 8.382 | 14.330 |
| Deny / 1,000 | 36.072 | 50.456 | 8.504 | 13.299 |
| Latest-check denial / 1,000 | 35.826 | 46.619 | 9.502 | 13.204 |

Compared with the same benchmark on commit `043eb16`, internal p50 for a denied `.env` write with 1,000 initial events fell from 17.963 to 8.504 ms. Ordinary allows in that session went from 40.885 to 33.616 ms at wall p50 and from 60.933 to 71.483 ms at wall p95. The `--version` p50 also changed, from 18.451 to 20.604 ms. These are individual runs on one machine.

Wall time covers process launch through exit, including input and output. `--version` is a startup reference. Internal time comes from `interventions.elapsed_us` and ends before persistence. Ordinary allows create no intervention, so their internal times are unavailable.

Each hook case warms its own database and policy cache using the Claude profile. Fresh calls have separate session IDs. The 1,000-row cases start with copies of a normalized `git status` event and append 50 events. The ordinary allow checks `git status`. The exception writes `.env.example`, the denial writes `.env`, and the latest-check denial evaluates `npm publish` without prior successful tests. These are hook payloads. The benchmark executes none of the proposed commands.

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
