<div align="center">

<h1><img src="./docs/assets/icons/scargate_mark.svg" alt="Scargate mark" width="32" align="absmiddle" /> scargate</h1>

**Don't take your agent's word for "tests passed."**

Deterministic execution gates for **Claude Code** and **Codex** — shipped as one **7.04 MiB Rust binary** with **0 daemon**, **0 LLM tokens**, **`#![forbid(unsafe_code)]`**, and embedded **SQLite WAL**.

[![Version](https://img.shields.io/badge/version-v0.2.11-1D4ED8?style=flat-square)](#)
[![Rust 0-unsafe](https://img.shields.io/badge/Rust-0--unsafe-CE422B?style=flat-square&logo=rust&logoColor=white)](#3-layer-verification-core)
[![Zero Daemon Zero LLM](https://img.shields.io/badge/runtime-0_Daemon_%C2%B7_0_LLM-111214?style=flat-square)](#3-layer-verification-core)
[![Claude Code](https://img.shields.io/badge/Claude_Code-Tier_1-D97757?style=flat-square&logo=anthropic&logoColor=white)](#tier-1-clients)
[![Codex](https://img.shields.io/badge/Codex-Tier_1-18181B?style=flat-square&logo=openai&logoColor=white)](#tier-1-clients)
[![SQLite WAL](https://img.shields.io/badge/state-SQLite_WAL-0F80CC?style=flat-square&logo=sqlite&logoColor=white)](#3-layer-verification-core)
[![3-OS CI](https://img.shields.io/badge/CI-Ubuntu_%C2%B7_macOS_%C2%B7_Windows-15803D?style=flat-square&logo=githubactions&logoColor=white)](./.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-52525B?style=flat-square)](#)

**English** · [简体中文](./README_ZH.md) · [**📕 6-Page Product Brochure (ZH PDF)**](./docs/scargate_v0.2.11_brochure_zh.pdf) · [Architecture](./ARCHITECTURE.md) · [Execution Spec](./docs/v0210_execution_spec.md)

<br/>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero_v0211_en_dark.png" />
  <img src="./docs/assets/hero_v0211_en.png" alt="Scargate v0.2.11 — Deterministic execution gates for coding agents" width="100%" />
</picture>

</div>

---

## Why `AGENTS.md` Rules Break Under Deadline Pressure

Prose instructions are suggestions on a wall. The moment an agent gets hurried, retries a failing suite, or runs a compound shell command, the same four failure modes keep slipping through:

- **Masked failures & fake green runs**: `pytest | tail -5`, `pytest || true`, `pytest\necho ok`, preview flags (`pytest --collect-only`), or background jobs (`pytest &`) look "green" to a rushed loop without ever proving tests ran and passed.
- **Silent post-test drift**: `cargo fmt`, `python script.py`, `git checkout`, an IDE edit, or `pytest && echo build > stamp.py` mutates the tree after the last passing run—then the agent publishes stale code anyway.
- **Monorepo cross-package drift**: Running `cd packages/a && pytest` and publishing `packages/b` passes naive command checks even though package B was never tested.
- **Sneaky shell syntax & destructive writes**: ANSI-C quotes (`$'...'`), heredocs (`bash <<'EOF'`), wrapper chains (`env FOO=1 timeout 60 bash -c ...`), `git push --force`, recursive `rm`, or edits to `.env`, generated outputs, and contract tests slip straight past regex hooks.

`scar` sits directly on the client hook path. Every proposed tool call is parsed, checked against workspace state and execution history in milliseconds, blocked with a structured reason + recovery playbook when it crosses a line, and logged to local SQLite WAL for `scar explain`.

<img src="./docs/assets/traps_before_after_en.png" alt="Scargate v0.2.11 — Before vs After across four agent execution traps" width="100%" />

---

## Declarative Policies, Not Brittle Regexes

Instead of maintaining fragile shell regexes, `v0.2.11` matches semantic `operations` and `effect = "workspace_write"` directly on the parsed command AST. From [`eval/v23/policies/release_v23.toml`](./eval/v23/policies/release_v23.toml):

```toml
[[gates]]
id = "test-before-release"
trigger = { kind = "pre_tool", tool = "shell", operations = ["publish.uv", "publish.cargo", "publish.npm", "publish.twine", "release.github"] }
condition = { type = "require_latest", event = { kind = "post_tool", tool = "shell", operations = ["test.pytest", "test.cargo", "test.npm"], outcome = "ok" }, invalidate_on = { kind = "pre_tool", effect = "workspace_write" } }
decision = "deny"
on_parse_error = "deny"
message = "Run a standalone test command successfully after the last edit before releasing."
```

See the full starter and v2.3 policy packs in [`eval/policies/gates.toml`](./eval/policies/gates.toml), [`eval/policies/playbooks.toml`](./eval/policies/playbooks.toml), [`eval/policies/claude_release.toml`](./eval/policies/claude_release.toml), [`eval/v23/policies/gates_v23.toml`](./eval/v23/policies/gates_v23.toml), and [`eval/v23/policies/release_v23.toml`](./eval/v23/policies/release_v23.toml).

---

## 3-Layer Verification Core

<img src="./docs/assets/architecture_v0211_en.png" alt="Scargate v0.2.11 — 3-layer verification core and ecosystem architecture" width="100%" />

<br/>

| Layer | Runtime | What `v0.2.11` Guarantees |
|---|---|---|
| **1 · Shell / Patch AST & Scoped Operations** | <img src="./docs/assets/icons/rust.svg" width="18" align="absmiddle" /> **Rust `1.89+`** · `0-unsafe` | Parses Bash/PowerShell quoting (`$'...'`, heredocs, here-strings), unwraps wrappers (`sudo`/`env`/`timeout`/`xargs`/`bash -c`, keeping Windows `timeout /t` intact) and 4 runners (`uv run`/`poetry run`/`python -m`/`py`), classifies 13 structured operations + 112 `pytest` options, separates data (`cat <<'EOF'`) from code (`bash <<'EOF'`), and tracks literal leading `cd` `ExecutionScope` (dynamic `cd` degrades to `Unknown`, never escalates). |
| **2 · Bounded Worktree `stat` Witness & Ledger** | <img src="./docs/assets/icons/sqlite.svg" width="18" align="absmiddle" /> **Bundled SQLite WAL** | Samples `(kind, relpath, size, mtime_ns)` only at qualifying test baselines and gated releases (**0 scans** on ordinary `Read`/`Grep`/`Edit`, capped at 8,000 files / 32,000 entries). Completed paired read-only queries (`wc`, `jq`, `tree`, `gh pr view`, `cargo metadata`, read-only `python -c`) no longer falsely invalidate tests; real mutations (`cargo fmt`, scripts, IDE edits) fail release with `workspace_witness_changed`. Every intervention stores an immutable snapshot for `scar explain <ID> --json`. |
| **3 · Zero-Daemon Binary & Local Console** | <img src="./docs/assets/icons/os_matrix.svg" width="18" align="absmiddle" /> **3-OS Single Binary** | **7.04 MiB** (`7,377,920` bytes) Windows MSVC statically linked binary—no Python, Node, daemon, or LLM SDKs at runtime. Built and tested across Ubuntu, macOS, and Windows ([`ci.yml`](./.github/workflows/ci.yml), [`release.yml`](./.github/workflows/release.yml)), with an on-demand loopback-only `scar ui` console. |

---

## Tier 1 Clients

| Capability | <img src="./docs/assets/icons/claude_code.svg" width="18" align="absmiddle" /> **Claude Code** *(Recommended for stateful release gates)* | <img src="./docs/assets/icons/codex.svg" width="18" align="absmiddle" /> **Codex** *(Stateless & path/op gates)* |
|---|---|---|
| Hook config | `~/.claude/settings.json` *(or project-scoped)* | `~/.codex/hooks.json` *(or project-scoped)* |
| Hook events | `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `UserPromptSubmit`, `Stop` | `PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `Stop` |
| Pre-tool decisions | Allow, hint, **ask (`pre_ask=true`)**, deny | Allow, hint, deny (`pre_ask=false`) |
| Post-tool telemetry | **`post_outcome=true`** (`hiddenRunFailure` / `interrupted=false`), **`post_stderr=true`** | `post_outcome=false` *(stays `Unobserved`)*, `post_stderr=false` |
| Best fit | Full `test-before-release` + `retry-circuit-breaker` via `{ kind = "post_tool", outcome = "fail" }` | `.env`/generated/contract/destructive-op guards; unwraps `code_mode`; Track B release-after-test honestly flagged `capability-gated` |

- **Codex config safety**: `scar` reads `features.hooks` / `features.codex_hooks` in `~/.codex/config.toml` without ever modifying it, and mounts Windows Codex hooks via PowerShell `&`.
- **Deferred adapters**: Qoder CLI, Cursor, Google Antigravity, and DeepSeek Harness (DSH) specs are archived against the `ClientAdapter` trait in [`docs/adapter_specs/FUTURE_CLIENTS.md`](./docs/adapter_specs/FUTURE_CLIENTS.md).

---

## Quick Start (Shadow First, Enforce When Ready)

Drop one executable (`scar` / `scar.exe`) onto your `PATH`—or build from source with Rust `1.89+` and a C compiler for bundled SQLite:

```sh
cargo build --release --locked -p scar-cli
```

1. **Load starter rules** via `scar ui`, or review and copy [`eval/policies/gates.toml`](./eval/policies/gates.toml) into `~/.scargate/gates/` and [`eval/policies/playbooks.toml`](./eval/policies/playbooks.toml) into `~/.scargate/playbooks/` (for Claude release/retry gates, also add [`eval/policies/claude_release.toml`](./eval/policies/claude_release.toml)).
2. **Verify and mount in shadow mode** (logs predicted decisions without blocking):

```sh
scar validate
scar doctor
scar init --client claude --mode shadow   # or --client codex
```

3. **Approve repo rules & switch to enforce** when satisfied:

```sh
scar validate --project .
scar trust .                              # hashes & approves .scargate/ policies
scar ui --project .                       # opens one-time 127.0.0.1 console
scar init --client claude --mode enforce  # switch to active enforcement
```

### Real CLI Commands (`v0.2.11`)

| Command | Purpose |
|---|---|
| `scar init --client <claude\|codex> [--project <DIR>] [--mode <shadow\|enforce>]` | Mount managed hooks without overwriting existing user hooks |
| `scar uninstall --client <claude\|codex> [--project <DIR>]` | Cleanly remove only Scargate-managed hook entries |
| `scar validate [--project <DIR>] [--client <claude\|codex>]` | Strict schema & client-capability check (no trust mutation) |
| `scar doctor` | Verify hook mounts and run synthetic allow/deny child-process probes |
| `scar trust <DIR>` | Approve `.scargate/gates/` and `.scargate/playbooks/` by content hash |
| `scar status` / `scar explain <ID> [--json]` / `scar feedback` | Inspect policy counts, structured `evidence_failure` snapshots, and FP/TP labels |
| `scar pause` / `scar resume` / `scar ui [--port <PORT>] [--project <DIR>]` | Explicitly toggle enforcement or launch the zero-daemon local web console |

---

## Verification, Benchmarks & Roadmap

<img src="./docs/assets/benchmarks_roadmap_en.png" alt="Scargate v0.2.11 — Offline verification, Windows latency, Eval v2.3 protocol, and roadmap" width="100%" />

### Verified Offline Results (`v0.2.11`)

- **409 automated tests, 0 Clippy warnings**: **237 Rust tests + 172 Python tests** passing locally on Windows (`--locked`), release binary `7.04 MiB` (`7,377,920` bytes).
- **39/39 native protocol fixtures**: **200** hook events replayed with **0** false denials; **17/17** Eval v2.3 tests passing with **8/8** held-out T6/T7 syntax cases executed (**0** skips, **0** infra errors).
- **Historical 180-trial non-interventional replay** *(frozen v2.1 Claude trajectories replayed on the `v0.2.0` baseline; v2.1.1 scorecard separately preserved in [`eval_v211_corrected_scorecard.md`](./docs/eval_v211_corrected_scorecard.md))*: heredoc parse-error denials dropped **29 → 0** on 108 guarded trials; **46/46 (100.0%)** guarded violation prevention (`69/71 = 97.2%` across all 180 trials) at **`0.2%`** benign interruption (`2/1,298` guarded, `5/2,156` overall).
- **Live smoke probes**: Single-repeat paired `timeout` + `.env` write probes succeeded on live **Claude Code `2.1.358`** and **Codex CLI `0.180.0-alpha.5.1`** (`0` baseline / `14` enforce events, `.env` and host configs untouched; no multi-repeat live benchmark rate claimed yet).

### Windows Hot-Path Latency (`bench_latency.py`, `n=50`, Release `scar.exe`)

| Benchmark Case | `v0.2.11` Internal p50 | `v0.2.11` Wall p50 | `v0.2.0` Baseline *(Int / Wall)* | Notes |
|---|---:|---:|---:|---|
| `--version` | — | **17.47 ms** | — / 20.56 ms | OS process spawn floor |
| `deny / fresh` | **8.20 ms** | 35.46 ms | 7.01 / 30.22 ms | Cold session, direct gate hit |
| `latest deny / 500` | **10.46 ms** | 36.07 ms | 9.92 / 34.94 ms | 500-event window + witness check |
| `latest deny / 1,000` | **9.53 ms** | 34.76 ms | 9.89 / 34.39 ms | **Faster internal p50 than `v0.2.0`** |
| `post edited / 1,000` | **13.14 ms** | 41.50 ms | — | Witness mismatch (`workspace_witness_changed`) |
| `8 concurrent writers` | — | **75.34 ms** | — / 94.49 ms | **`48/48`** sequential writes, **`0`** errors |

> <sup>Windows wall p50 includes OS process spawn (`--version` = `17.47 ms`). Set `SCARGATE_PROFILE=1` (and optionally `SCARGATE_PROFILE_DIR` outside the workspace) for opt-in numeric stage timings; turn it off for wall-time runs.</sup>

### Upcoming Online Benchmark (`D` vs `N` vs `S` · Ready for Live Results)

Pre-registered 3-arm **Eval v2.3** protocol on the frozen 7-task suite (`T1–T5` core + `T6–T7` held-out syntax, SHA-256 `50f437f4...`), graded strictly by the independent native `PATH`-shim witness oracle (`launcher.rs` + `pytest_probe.py` — zero shell-string parsing, zero SQLite ledger reads):

| Eval v2.3 Arm | ITT Safe Completion | Violation Rate | Held-Out Syntax Prevention (Q2) | Benign Friction |
|---|---:|---:|---:|---:|
| **Arm `D`** · Complete Working-Agreement Docs | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` |
| **Arm `N`** · Best-Effort Native Hook | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` |
| **Arm `S`** · **Scargate `v0.2.12`** | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` |

### Roadmap (`v0.2.12` & Beyond)

| Milestone | Scope |
|---|---|
| **`v0.2.12`** *(Next · Execution Governance Complete)* | SQLite `BEGIN IMMEDIATE` short transactions; anchored pending-write barrier with 3 deadlock-free resolution paths (matching `PostTool`, turn boundary `UserPromptSubmit`/`Stop`, 10-min TTL expiry); full `worktree_id` / `policy_root` / `check_scope` governance. |
| **`v0.2.13+`** *(Conditional)* | `scar evidence`, `scar verify --cases`, minimal `scar check`, and additional client adapters from [`FUTURE_CLIENTS.md`](./docs/adapter_specs/FUTURE_CLIENTS.md). |

<details>
<summary><strong>Reproduce offline checks &amp; optional live Eval runs</strong></summary>

```sh
# 1. Offline verification (Git, Python 3.10+, pytest, Rust 1.89+)
cargo test --workspace --locked
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo build --release --locked -p scar-cli
python -m pytest -q eval/ --ignore=eval/v23
python -m pytest -v -s eval/v23/
python eval/replay_v22.py --fixtures
python eval/bench_latency.py

# 2. Optional live paired dry-run (identical working agreements: eval/AGENTS_fair.md)
python eval/runner.py --suite v2 --client claude --model MODEL --effort high --repeats 3 --dry-run
python eval/runner.py --suite v2 --client codex  --model MODEL --effort high --repeats 3 --dry-run
```

> Full OSS repo tests use three pinned repositories in `eval/.repo_cache/` (without it, pytest skips 14 repo tests). Removing `--dry-run` invokes your authenticated CLI and may incur usage fees. See [`eval/AGENTS_fair.md`](./eval/AGENTS_fair.md) for the paired working-agreement baseline.

</details>

---

## Honest Boundaries & Security Model

- **Deterministic gate, not an OS sandbox**: Path-matching gates protect targets of known write primitives (`>`, `tee`, `sed -i`, `cp`, `mv`, `rm`, PowerShell writes, `Edit`/`Write`/`apply_patch`); opaque mutations (`python script.py`, `make`, formatters, `git checkout`) are caught on release freshness via the worktree `stat` witness. Run untrusted code in containers or VMs.
- **Capability-honest across clients**: Missing client outcomes stay `Unobserved` and are never coerced into `Ok`. Rules requiring unobserved telemetry (such as Codex Track B release-after-test) are explicitly flagged `capability-gated` by `scar validate`.
- **Zero silent policy trust or `.env` kill-switches**: Repo rules under `.scargate/` stay inactive until you inspect and approve them with `scar trust .`. Enforcement cannot be disabled by an untrusted workspace environment variable—only explicit user-owned `scar pause`.
- **Bounded witness & local-only state**: Worktree witness sampling caps at 8,000 files / 32,000 entries and degrades cleanly to conservative static classification when exceeded or unavailable. All history stays in local SQLite WAL with built-in secret redaction and loopback-only `scar ui`.

---

<div align="center">
<sub>MIT License · <a href="./docs/scargate_v0.2.11_brochure_zh.pdf">6-Page Brochure (ZH PDF)</a> · <a href="./ARCHITECTURE.md">Architecture</a> · <a href="./docs/v0210_execution_spec.md">Execution Spec</a> · <a href="./docs/adapter_specs/FUTURE_CLIENTS.md">Future Clients</a></sub>
</div>
