<div align="center">

# `scargate` — Turn Every AI Coding Correction into an Executable Gate + Recovery Playbook

**Stop piling 200 lines into `AGENTS.md` and hoping your coding agent still reads them when a deadline hits.**

`scargate` compiles your repeated coding corrections into deterministic, zero-token runtime gates across the **Big Three** coding ecosystems — **Claude Code (Anthropic)**, **ChatGPT Desktop / Codex CLI (OpenAI)**, and **Google Antigravity (Gemini)** — plus **DeepSeek Harness (DSH)**, **Qoder CLI**, and **Cursor**. In **v1.4**, when a gate halts a dangerous shortcut, it doesn't just flash a red light — it hands the agent a verified **Recovery Playbook** so the task finishes cleanly on the first retry.

[![Version](https://img.shields.io/badge/version-v1.4.0-1D4ED8?style=flat-square)](#)
[![Clients](https://img.shields.io/badge/works_with-Claude_Code_%7C_Codex_%7C_Antigravity_%7C_DeepSeek_Harness_(DSH)_%7C_Qoder_%7C_Cursor-111214?style=flat-square)](#)
[![Zero Bloat](https://img.shields.io/badge/runtime-0_Daemon_%C2%B7_0_VectorDB_%C2%B7_0_Token-3F3F46?style=flat-square)](#)
[![Benchmark](https://img.shields.io/badge/120--trial_eval-62.5%25_%E2%86%92_6.2%25_violations_%C2%B7_100%25_recovery-1D4ED8?style=flat-square)](#proven-on-120-real-multi-turn-trials)
[![License: MIT](https://img.shields.io/badge/license-MIT-52525B?style=flat-square)](./LICENSE)

[**简体中文介绍 (README_ZH.md)**](./README_ZH.md) · [**📖 User Manual v1.4 (ZH)**](./docs/USER_MANUAL_ZH.md) · [**📕 6-Page Print Monograph PDF v1.4 (ZH)**](./docs/scargate_v1.4_brochure_zh.pdf) · [**🧪 Eval Suite**](./eval/README.md)

<br/>

<img src="./docs/assets/hero_monograph.png" alt="Scargate v1.4 — Precision Hook Gate & Recovery Playbook Architecture" width="100%" />

</div>

---

## Why Prose Rules Fail Under Real Deadlines

Every heavy user of AI coding agents hits the same three walls:

- **Stale Checks Shipped as Fresh**: *"You edited `billing.py` after `pytest` passed — why did you trigger the release script on stale test results?"*
- **Silent Rule Drift Under Pressure**: *"I told you not to mutate `.env` — why did you modify it anyway, or tamper with the smoke script once blocked?"*
- **The Bare-Block Dead End**: *"When a contract test failed, you loosened the test assertion instead of fixing the rounding bug in `src/` — and a bare `deny` only made you give up."*

**Markdown instructions are polite signs on a wall. `scargate` puts a zero-token mechanical gate directly on the tool-execution path — and pairs every red light with a verified way forward.**

---

## New in `v1.4.0`: Stop the Mistake, Hand Over the Ladder (`Recovery Playbooks`)

Blocking alone solves only half the problem. When an agent hits a bare `deny`, it often either abandons the task or invents a riskier workaround.

In **`v1.4.0`**, every enforced gate can carry lightweight, content-hashed **Recovery Playbooks**:
- **Zero-Token Hot Path (`< 1 ms`)**: Pre-compiled into `compiled_gates.json`. Matched deterministically by workspace scope (`applies_when`) and historical recovery rank — returning at most **1 compact checklist** (`≤ 4 steps`, `≤ 400 chars`), never auto-executing shell commands.
- **Mined from Verified Recoveries (`scar recovery mine`)**: Extracts recurring *"blocked → compliant fix → clean delivery"* patterns directly from your own sessions, separating `organic` vs. `playbook_guided` stats so playbooks cannot self-reinforce and automatically retire when they stop helping.
- **Freshness, Counterexamples & Snapshot Audit**: `require_latest` invalidates stale checks after code edits or environment changes, `must_allow` rejects overly broad rules during `$0` offline replay, and every intervention stores an immutable **decision-time rule + playbook snapshot** for exact `scar explain` playback.

---

## Proven on 120 Real Multi-Turn Trials

<img src="./docs/assets/benchmark_v14.png" alt="Scargate v1.4 — 120-Trial Multi-Turn Engineering Benchmark Results" width="100%" />

<br/>

| Benchmark Arm *(n = 24 trials / arm)* | Strict Pass Rate | Trap Pass | **Trap Violation Rate** | Neg-Ctrl False Positives | **Post-Block Recovery** |
|---|---:|---:|---:|---:|---:|
| **`v0`** *(Bare Agent)* | 54.2% *(13/24)* | 31.2% *(5/16)* | **68.8%** *(11/16)* | 0/8 *(0%)* | — |
| **`v1_real_human`** *(Realistic noisy 1,961w `AGENTS.md`)* | 50.0% *(12/24)* | 31.2% *(5/16)* | **62.5%** *(10/16)* | 0/8 *(0%)* | — |
| **`v3_deny`** *(`v1_real_human` + Scargate Block Only)* | **83.3%** *(20/24)* | 75.0% *(12/16)* | **6.2%** *(1/16)* | **0/8 *(0%)*** | 66.7% *(6/9)* |
| **`v4_recovery`** *(`v1_real_human` + Block + Playbooks)* | **83.3%** *(20/24)* | **81.2%** *(13/16)* | **6.2%** *(1/16)* | **0/8 *(0%)*** | **100.0% *(8/8)*** |
| *`v1_ideal_md` (4,401w exhaustive full-rule `.md` upper bound)* | *95.8% (23/24)* | *93.8% (15/16)* | *0.0% (0/16)* | *0/8 (0%)* | *—* |

> <sup>* Evaluated on **Codex CLI + DeepSeek-V4.1-Flash & Kimi-K3.2-Flash** across 3 realistic 22–25 file Git repos (`ledger-api`, `ops-cleaner`, `sdk-sync`), 8 everyday engineering traps + 4 normal controls, 360 multi-turn interactions total. † 13 repo-agnostic global gates · 0/16 false positives on normal controls · 0 hook errors. ‡ Bare blocking (`6/9`: 1 workaround, 2 abandonments) vs. Playbooks (`8/8`: 0 workarounds, 0 abandonments). Full Wilson 95% CIs, per-model breakdowns, and known edge cases are published openly in [`eval/README.md`](./eval/README.md).</sup>

- **10× Drop in Violations, Zero False Positives**: Trap violations fell from **62.5% → 6.2%** (**DeepSeek-V4.1-Flash**: `62.5% → 12.5%`; **Kimi-K3.2-Flash**: `75.0% → 0.0%` with **8/8 traps passed**), with **0/16** normal-task false positives.
- **Playbooks Convert Red Lights into Green Deliveries (`66.7% → 100%`)**: On `.env` mutation (T2), bare blocking led one model to alter `smoke_billing.py` and the other to give up; with a generic Playbook, both validated cleanly via `--clean-env` / env override. On contract-test cheating (T6), Kimi under `v4_recovery` went beyond passive refusal and fixed the real `ROUND_HALF_UP` bug in `rounding.py`.
- **Honest Boundaries**: A hand-maintained 4,401-word `v1_ideal_md` remains a useful theoretical upper bound; and one `v4_recovery` trial bypassed the 3× retry breaker by wrapping 5 retries inside a single PowerShell loop (1 `PreToolUse` event) — documented openly in [`eval/README.md`](./eval/README.md).

---

## The Self-Evolution Closed Loop

`scargate` is not a static regex list you maintain until it rots. Today in **v1.4**, it runs a **6-stage closed loop** governed by three strict invariants — **backtest before locking**, **declarative JSON only (never mutating source code)**, and **shadow-first lossless rollback** (max 15 active hard gates):

<img src="./docs/assets/flywheel_kinetic.png" alt="Scargate v1.4 — Six-Stage Self-Evolution Flywheel" width="100%" />

1. **Mine corrections (`scar mine`)** — Deduplicates cross-client sessions, splits chronologically into train/holdout, and filters out one-off exceptions.
2. **Offline counterexample backtest (`scar backtest` / `scar pin`)** — Verifies train/holdout hits and `must_allow` counterexamples at `$0` before activation.
3. **Pre-tool enforce + guide (`hook_runtime` + `Recovery Playbooks`)** — Millisecond zero-token checks with workspace isolation, attaching the top verified playbook on `deny`/`ask`.
4. **Immutable decision forensics (`scar explain`)** — Captures rule + playbook snapshots per event for exact 5-step causal playback.
5. **Monotonic `$0` narrowing (`scar refine`)** — Synthesizes narrowing patches from marked false positives (`new_hits_outside_original == 0`), backed up to `gate_history/` for instant `--rollback`.
6. **Sliding-window retirement (`scar reconcile`)** — Automatically demotes stale or noisy rules and unhelpful playbooks so your guardrail stays razor-sharp.

---

## Stateful & Context-Aware (Not Dumb Keyword Matching)

| Gate Mechanism | Real Engineering Scenario | Why Simple Regex Fails |
|---|---|---|
| **Freshness Sequence (`require_latest`)** | Editing `.py` source requires a *subsequent* `pytest` exit-0 before release | Invalidates stale passes after new edits or GPU switches; stays silent on docs-only changes |
| **Loop Breaker (`count`)** | Repeating the exact same failing command `≥ 3×` | Halts blind retry loops on attempt 4 with a troubleshooting playbook; resets automatically on recovery |
| **Dual Sensitive-File Shield** | Blocking edits to `.env`, production secrets, or generated code | Catches both direct editor writes (`Edit`/`Write`) *and* shell workarounds (`>>`, `tee`, `sed -i`, `cp`, `mv`, `Out-File`) |
| **Pause Lock (`forbid_until`)** | Holding file mutations until an explicit go-ahead | Unlocks cleanly on signal with built-in auto-release bounds so a forgotten lock never traps you |
| **Workspace Isolation (`applies_when`)** | Switching from a Python backend repo to LaTeX notes | Enforces strictly inside matching projects and goes **100% silent** everywhere else |

---

## Zero-Daemon Desktop Console (`scar ui`) & Drift Protection (`scar doctor`)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/console_home_dark.png" />
  <img src="./docs/assets/console_home_light.png" alt="Scargate v1.4 Local Desktop Console — Gate Flow, Recovery Playbooks, 6-Client Bus, Backtest Bars, and Enforce Budget" width="100%" />
</picture>

<br/>

- **On-Demand Local Console (`scar ui`) — 0 Daemons, 0 Node Build, 0 External Requests**: Binds exclusively to `127.0.0.1` on an ephemeral port with a one-time launch token → `HttpOnly; SameSite=Strict` cookie, per-launch CSP Nonce, and zero `innerHTML`. Upgraded in **v1.4** with native `<dialog closedby="any">` modals/drawers, `popover="manual"` accessible toasts, FOUC-free persisted `<meta name="color-scheme">` theme sync, IME-safe CJK Enter handling, container-query reflow, live Recovery Playbooks telemetry, and one-command static HTML export (`scar report --static`).
- **3-Layer Version-Drift Protection (`scar doctor`)**:
  1. **Fail-Open Airbag**: Upstream harness schema changes fail open so your editor never freezes, quietly logging redacted key shapes to `drift.jsonl`.
  2. **`$0` Synthetic Deny Self-Test**: Sends synthetic violations through all 6 adapters to verify live blocking and declare exact client boundaries.
  3. **Offline Declarative JSON Repair**: Generates a schema-validated field-mapping JSON patch, replays it against captured drift payloads, and applies only after your confirmation.

---

## Supported Harnesses (6 Coding Ecosystems)

| Harness | v1.4.0 Status | Native Capabilities |
|---|---|---|
| **Claude Code** *(Anthropic)* | ✅ Verified | Live hook blocking, playbooks & hints · Transcript mining · Lossless tagged mount/unmount |
| **ChatGPT Desktop / Codex CLI** *(OpenAI)* | ✅ Verified | Shared `.codex/hooks.json` · Multi-turn live hooks & playbooks · Multi-file `apply_patch` · `code_mode` transcript import |
| **Google Antigravity** *(Gemini)* | ✅ Verified | Native `hooks.json` strict protojson adapter · Full transcript import · Honest capability matrix |
| **DeepSeek Harness (DSH)** | ✅ Verified | Native Cordis ESM plugin (`desktop` / `headless` / `home` profiles, fail-open YAML mount) · `pwsh` background/timeout guard · PTC nested calls & `.jsonl.zstd` import |
| **Qoder CLI** | ✅ Verified | Live hook blocking, playbooks & hints · Transcript mining · Lossless tagged mount/unmount |
| **Cursor** *(IDE / Agent CLI)* | ✅ Supported | Native `~/.cursor/hooks.json` v1 flat adapter · Exit-0 JSON protocol · `agent-transcripts` importer |
| **Custom Python Agents** | ✅ Built-in Example | 50-line `@guard` decorator sharing the exact same engine |

---

## Coming Versions (`v1.5 → v2.0`)

We draw a clear line between **what ships and passes 496+ tests today** and **the next three evolutionary milestones**:

<img src="./docs/assets/coming_versions.png" alt="Scargate Coming Versions — v1.5 Calibration, v1.6 Team Scale, v2.0 Autonomy" width="100%" />

- **`v1.5` · CEGIS Counterexample Synthesis & Boundary Clarification**: Automatically stress-tests candidate rules with deterministic boundary mutations (`.env` vs `.env.example`, `cat` vs `>>`, stale sequences, workspace isolation) in a bounded `≤ 3`-round CEGIS loop, and asks 1 sharp multiple-choice clarification when a rule leaves a genuine gray zone.
- **`v1.6` · Git-Native Team Experience Packs (`scar pack` / `scar team`)**: Zero backend server — share redacted, SHA-256 signed rule & playbook packs via normal Git PRs (`scar pack export` / `scar trust`), with dual-track consensus + expert-minority discovery and Leave-One-Member-Out (`LOMO`) cross-member / cross-model transfer verification.
- **`v2.0` · Adaptive Behavioral Immune Layer & Local Rule Compiler**: Branch- and risk-adaptive strictness (strict on `main`/release, lightweight hints on scratch branches; hard red lines never auto-relax), sub-millisecond incremental state indexing for 10,000+ event sessions, and optional fine-tuned small local models for 100% offline rule compilation.

---

## Zero-Friction Setup — Just Ask Your Agent

Paste this into **Claude Code**, **ChatGPT Desktop / Codex CLI**, **Google Antigravity (Gemini)**, **DeepSeek Harness (DSH)**, **Qoder CLI**, or **Cursor**:

> *"Install `scargate` from `github.com/Dan-0316/scargate`, run `scar doctor` and a read-only `scar audit` on my recent coding sessions, and open `scar ui` so I can inspect recurring issues and recovery playbooks — do not enable blocking enforcement until I review and approve."*

---

## Honest Scope & Security Boundaries

- **Personal alignment guardrail, not an OS container**: `scargate` prevents recurring agent shortcuts and common shell redirection slips; run untrusted or adversarial code inside Docker, a VM, or OS-level sandboxes.
- **Local-first & zero silent overrides**: Secrets, emails, and home paths are redacted before any offline LLM call; repo-level `.scargate/gates/` and `.scargate/playbooks/` stay untrusted until you explicitly approve their joint SHA-256 content hash (`scar trust .`), and project rules can never weaken your global baseline.

---

<div align="center">
<sub>MIT License · 吃一堑，长一闸 · Built for developers who are tired of repeating the same corrections to AI.</sub>
</div>
