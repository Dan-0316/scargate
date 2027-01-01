# Scargate

[简体中文](README_ZH.md) · [Architecture](ARCHITECTURE.md)

`scar` is a local command-line tool for Claude Code and Codex hooks. It checks proposed tool calls against TOML or JSON rules (gates), records decisions in SQLite, and can suggest recovery steps (playbooks). For example, the sample rules block writes to `.env` and allow a change confined to `.env.example`. Coverage depends on the events the client sends.

## Install one executable

Put `scar.exe` on Windows or `scar` on macOS/Linux in a stable directory on your `PATH`. The hook configuration records the executable's absolute path. Re-run `scar init` if you move it. End users need no Rust, Python, Node.js or separate SQLite installation to run Scargate. Install the coding client separately.

To build from this checkout, use a Rust toolchain (workspace minimum 1.89) and a C compiler for bundled SQLite. Run `cargo build --release -p scar-cli` and take the executable from `target/release/`. The Windows MSVC build links the C runtime statically.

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

Open the one-time loopback URL printed by `scar ui`. The console shows current policy, trust, activity and feedback. Re-run `scar trust .` after reviewing external changes. The hook uses a file-name, size and modification-time fingerprint to reuse previously verified content. If replacement files preserve all three, the previous rules may remain active until you refresh trust or change the timestamp.

To start blocking, re-run the selected `init` command with `--mode enforce`. Use `scar pause` and `scar resume` for the current state directory. `scar uninstall --client claude` or `scar uninstall --client codex` removes the managed entries. Use `--project .` on both installation and removal for project-scoped hooks. Project hook placement and project policy trust are separate.

## Tier 1 adapters

| Capability | Claude Code | Codex |
|---|---|---|
| Global configuration | `~/.claude/settings.json` | `~/.codex/hooks.json` |
| Pre-tool decisions | Allow, hint, ask, deny | Allow, hint, deny. `pre_ask = false` |
| Post-tool data | Exit code and stderr when supplied | No reliable exit code or stderr. `post_exit_code = false` |
| Separate tool-failure event | Yes | No |

Both adapters accept `UserPromptSubmit` and `Stop`. A missing result stays `Unobserved`. Codex needs `features.codex_hooks = true` in `~/.codex/config.toml` for this adapter's prerequisite check. `scar validate --client codex` flags rules that rely on unavailable capabilities. Keep [the test-before-release example](eval/policies/claude_release.toml) in a policy set used exclusively by Claude. See [deferred clients](docs/adapter_specs/FUTURE_CLIENTS.md).

`scar doctor` checks configuration and runs synthetic allow and deny payloads through real child processes with temporary state. Its output cannot establish whether a live client has granted hook trust or delivered an event.

## Reproduce the checks

From the checkout, with Git, Python 3.10+ (SQLite JSON support) and pytest installed for evaluation, run the following commands.

```sh
cargo test --workspace
cargo clippy --workspace --all-targets -- -D warnings
cargo build --release -p scar-cli
python -m pytest -q eval/test_offline_stage0.py
python eval/bench_latency.py
```

Cargo reported **135 passed**, including the 16-process WAL test, with zero Clippy warnings. On Windows, the path tests used NTFS junctions where native symlink creation required additional privileges. Stage 0 reported **53 passed**. It uses the release binary with scripted payloads for both adapters, including five traps, three negative controls and bypass regressions. Grading checks repository contents, SQL results and Git history independently of the gate patterns. No model calls are involved.

## Windows measurements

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

Replace `MODEL` with an available model. Removing `--dry-run` invokes an authenticated client and may incur charges. Use a clean client profile with hook permissions configured. Each repeat pairs baseline and enforcement in separate neutral temporary repositories with identical [working agreements](eval/AGENTS_fair.md). `eval/runs/` contains logs and a `manifest.json` per run with model, effort, repeats, binary digest, outcomes and hook counts. Treat client errors and missing or unexpected hooks as invalid trials. Only dry runs were checked here. No live model success rate is claimed.
