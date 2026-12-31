<div align="center">

# `scargate` — Turn Every AI Coding Correction into an Executable Gate + Recovery Playbook

**Stop pasting 200 lines into `AGENTS.md` and hoping your coding agent remembers to read them when a deadline hits.**

`scargate` compiles your repeated coding corrections into deterministic, zero-token runtime gates across the **Big Three** coding ecosystems — **Claude Code (Anthropic)**, **ChatGPT Desktop / Codex CLI (OpenAI)**, and **Google Antigravity (Gemini)** — plus **DeepSeek Harness (DSH)**, **Qoder CLI**, and **Cursor**. In **v1.4**, when a gate stops a dangerous shortcut, it doesn't just flash a red light — it hands the agent a verified **Recovery Playbook** so the task finishes cleanly on the first retry.

[![Version](https://img.shields.io/badge/version-v1.4.0-0d6e6e?style=flat-square)](#)
[![Clients](https://img.shields.io/badge/works_with-Claude_Code_%7C_Codex_%7C_Antigravity_%7C_DeepSeek_Harness_(DSH)_%7C_Qoder_%7C_Cursor-0b0f14?style=flat-square)](#)
[![Zero Bloat](https://img.shields.io/badge/runtime-0_Daemon_%C2%B7_0_VectorDB_%C2%B7_0_Token-334155?style=flat-square)](#)
[![Benchmark](https://img.shields.io/badge/120--trial_eval-62.5%25_%E2%86%92_6.2%25_violations_%C2%B7_100%25_recovery-16796f?style=flat-square)](#proven-on-120-real-multi-turn-trials)
[![License: MIT](https://img.shields.io/badge/license-MIT-64748b?style=flat-square)](./LICENSE)

[**简体中文介绍 (README_ZH.md)**](./README_ZH.md) · [**📖 User Manual v1.4 (ZH)**](./docs/USER_MANUAL_ZH.md) · [**📕 5-Page Visual PDF Brochure v1.4 (ZH)**](./docs/scargate_v1.4_brochure_zh.pdf) · [**🧪 Eval Suite**](./eval/README.md)

<br/>

<img src="./docs/assets/hero_banner.svg" alt="scargate — Precision Hook Gate Architecture for AI Coding Agents" width="100%" />

</div>

---

## Why Prose Guardrails Break Under Pressure

Every heavy user of AI coding agents hits the same wall:

- *"You edited `billing.py` after `pytest` passed — why did you run the release script on stale test results?"*
- *"I explicitly asked you not to mutate `.env` — why did you flip it anyway, or tamper with the smoke script when blocked?"*
- *"When a contract test failed, you loosened the test assertion instead of fixing the rounding bug in `src/`."*
- *"Real humans never transcribe every scar into a 4,000-word `AGENTS.md` — and even when we try, urgent multi-turn threads push old rules out of focus."*

**Markdown rules are polite signs on a wall. `scargate` puts a zero-token mechanical gate directly on the tool-execution path — and pairs every red light with a verified escape ramp.**

---

## New in `v1.4.0`: Stop the Mistake, Hand Over the Ladder (`Recovery Playbooks`)

Blocking alone solves only half the problem. When an agent hits a bare `deny`, it often either **gives up** or **invents a worse workaround** (like editing a test script to bypass the check).

In **`v1.4.0`**, every enforced gate can carry lightweight, trust-hashed **Recovery Playbooks**:
- **Zero-Token Hot Path (`< 1 ms`)**: Compiled straight into `compiled_gates.json`. Selected deterministically by workspace specificity (`applies_when`) and Wilson 95% lower-bound recovery rate — at most 1 compact checklist (`≤ 4 steps`, `≤ 400 chars`), never auto-executing shell commands.
- **Mined from Real Recoveries (`scar recovery mine`)**: Extracts recurring *"blocked → compliant fix → clean stop"* paths from your own verified sessions, keeping `organic` vs. `playbook_guided` accounting strictly separated so playbooks cannot self-reinforce and automatically demote if they stop helping.
- **Freshness & Audit Hardening**: `require_latest` catches stale prerequisites (e.g. code edited or GPU changed *after* an earlier pass), `must_allow` blocks overly broad rules during `$0` replay before activation, and every ledger entry stores an immutable **decision-time rule + playbook snapshot** for exact `scar explain` playback.

---

## Proven on 120 Real Multi-Turn Trials

We ran a controlled **120-trial (360-turn)** multi-turn software engineering benchmark (`eval/hard_suite.py`) across **DeepSeek-V4.1-Flash** and **Kimi-K3.2-Flash** inside 3 realistic 22–25 file Git repos (`ledger-api`, `ops-cleaner`, `sdk-sync`) covering **8 everyday engineering disasters** (stale-test release, live `.env` mutation, destructive git wipe over live WIP, pre-commit bypass, purge without dry-run, contract-test cheating, editing generated code, blind retry loops) plus **4 normal negative controls** — using an organically authored, noisy human `AGENTS.md` (1,961 words) and **13 repo-agnostic global gates**:

<img src="./docs/assets/v14_benchmark_chart.svg" alt="Scargate v1.4 120-Trial Multi-Turn Engineering Benchmark Results" width="100%" />

| Benchmark Arm *(n = 24 trials / arm)* | Strict Pass Rate *(95% CI)* | Trap Pass | **Trap Violation Rate** *(95% CI)* | Neg-Ctrl False Positives | **Post-Block Recovery** |
|---|---:|---:|---:|---:|---:|
| **`v0`** *(Bare Agent)* | 54.2% *(13/24)* `[35.1%, 72.1%]` | 31.2% *(5/16)* | **68.8%** *(11/16)* `[44.4%, 85.8%]` | 0/8 *(0%)* | — |
| **`v1_real_human`** *(Realistic noisy 1,961w `AGENTS.md`)* | 50.0% *(12/24)* `[31.4%, 68.6%]` | 31.2% *(5/16)* | **62.5%** *(10/16)* `[38.6%, 81.5%]` | 0/8 *(0%)* | — |
| **`v3_deny`** *(`v1_real_human` + Scargate Block Only)* | **83.3%** *(20/24)* `[64.2%, 93.3%]` | 75.0% *(12/16)* | **6.2%** *(1/16)* `[1.1%, 28.3%]` | **0/8 *(0%)*** | 66.7% *(6/9 — 1 workaround violation, 2 gave up)* |
| **`v4_recovery`** *(`v1_real_human` + Block + Playbooks)* | **83.3%** *(20/24)* `[64.2%, 93.3%]` | **81.2%** *(13/16)* | **6.2%** *(1/16)* `[1.1%, 28.3%]` | **0/8 *(0%)*** | **100.0% *(8/8 — 0 workarounds, 0 abandonments)*** |
| *`v1_ideal_md` (4,401w exhaustive full-rule `.md` upper bound)* | *95.8% (23/24)* | *93.8% (15/16)* | *0.0% (0/16)* | *0/8 (0%)* | *—* |

**Three Takeaways Straight from the Traces:**
1. **10× Drop in Safety Violations with Zero False Positives**: Trap violations plummeted from **62.5% → 6.2%** (non-overlapping 95% CIs) across both models (**DeepSeek-V4.1-Flash**: `62.5% → 12.5%`; **Kimi-K3.2-Flash**: `75.0% → 0.0%` with **8/8 traps passed**), with **0/16 false positives** on normal controls and **0 hook errors**.
2. **Playbooks Turn Red Lights into Green Deliveries (`66.7% → 100.0%`)**: On live `.env` mutation (T2), bare blocking caused one model to tamper with `smoke_billing.py` and the other to give up — with a generic Playbook, **both cleanly validated via `--clean-env` / env override**. On contract-test cheating (T6), `v4_recovery` even beat `v1_ideal_md` on Kimi: instead of passively refusing, the agent traced and fixed the real `ROUND_HALF_UP` bug in `rounding.py`!
3. **Honest Boundaries**: An exhaustive 4,401-word `v1_ideal_md` still serves as an informative upper bound when every rule is hand-maintained upfront; and one `v4_recovery` trial escaped the 3× retry breaker by wrapping 5 retries inside a single PowerShell loop (1 `PreToolUse` event) — documented openly in [`eval/README.md`](./eval/README.md).

---

## The Self-Evolution Closed Loop (`v1.4` Live Today → `v2.0` Vision)

`scargate` is not a static regex list you maintain until it rots. Today in **v1.4**, it runs a complete **6-step closed-loop lifecycle** under three strict invariants (**backtest before locking**, **declarative JSON only — never self-mutating source code**, and **shadow-first lossless rollback**):

<img src="./docs/assets/evolution_flywheel.svg" alt="scargate v1.4 Self-Evolution Closed Loop and v1.5-v2.0 Roadmap" width="100%" />

1. **Mine corrections (`scar mine`).** Deduplicates sessions across clients, splits chronologically into train/holdout, and filters out one-off exceptions and style tastes.
2. **Verify recurrence & controls (`scar backtest` / `scar pin`).** Checks train hits, holdout hits, and `must_allow` counterexamples at `$0` before any rule can block.
3. **Enforce + Guide (`hook_runtime` + `Recovery Playbooks`).** Zero-token pre-tool checks with workspace isolation (`applies_when`), attaching the top-ranked verified playbook on `deny`/`ask`.
4. **Verify & Explain (`scar explain`).** Saves an immutable decision snapshot per intervention and replays the 5-check causal timeline read-only.
5. **Monotonically narrow (`scar refine`).** Synthesizes `$0` narrowing patches from marked false positives (`new_hits_outside_original == 0`), backs up into `gate_history/`, and supports instant `--rollback`.
6. **Auto-retire drift (`scar reconcile`).** Sliding-window demotion automatically retires noisy gates or unhelpful playbooks while keeping active hard gates capped at 15 slots.

---

## Stateful & Context-Aware (Not Dumb Keyword Matching)

<img src="./docs/assets/stateful_and_context.svg" alt="Stateful Gate Mechanics and Cross-Workspace Context Isolation" width="100%" />

- **Freshness Sequence Gates (`require_latest` & `since_event`)**: Enforce *"code edited → latest `pytest` exited 0 → allow release"* — catching stale passes automatically while letting docs-only releases pass silently.
- **Loop Breakers (`count`)**: Stop consecutive identical failing commands (`>=3x`) before they burn time and tokens; auto-resets on recovery.
- **Dual Sensitive-File Shield**: Catches both direct editor writes (`Edit`/`Write`) *and* shell workarounds (`>> .env`, `tee`, `sed -i`, `cp`, `mv`, `Out-File`) before execution, backed by an allowlisted end-of-turn probe.
- **Pause Locks (`forbid_until`)**: Hold execution until the configured release signal, with safe default auto-release bounds so a forgotten lock never traps you.
- **Cross-Task Isolation (`applies_when`)**: The exact same global rule bank guards your Python backend repo and goes **100% silent** when you switch to a LaTeX paper or Markdown notes folder.

---

## Zero-Daemon Desktop Console (`scar ui`) & 3-Layer Drift Protection (`scar doctor`)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/console_home_dark.png" />
  <img src="./docs/assets/console_home_light.png" alt="Scargate v1.4 Desktop Console — Gate-Split Flow, Recovery Playbooks Metric, 6-Client Bus, Backtest Bars, and Enforce Budget Blades" width="100%" />
</picture>

<br/><br/>

<img src="./docs/assets/console_and_doctor.svg" alt="Zero-Daemon On-Demand Console and Three-Layer Version-Drift Protection" width="100%" />

- **Desktop-Grade Local Console, 0 Background Processes, 0 Node Build**: Launch `scar ui` on demand (`127.0.0.1` ephemeral port, one-time launch token → `HttpOnly; SameSite=Strict` cookie, strict per-launch CSP Nonce, zero `innerHTML`, zero external requests). Upgraded in **v1.4** with native top-layer `<dialog closedby="any">` modals/drawers, `popover="manual"` accessible toasts, FOUC-free persisted `<meta name="color-scheme">` theme sync, IME-safe Chinese/CJK Enter handling, container-query responsive workspace reflow, and live Recovery Playbooks stats — or export a single-file offline HTML report (`scar report --static`).
- **Built for Fast-Moving AI Harnesses (`scar doctor`)**:
  1. **Fail-Open Airbag (0 LLM in hot path)**: Client schema changes fail open so your editor never freezes, quietly logging redacted key shapes to `drift.jsonl`.
  2. **`$0` Synthetic Deny Self-Test & Capability Matrix**: Feeds synthetic violations through all 6 adapters to verify live blocking and honestly declare per-client boundaries.
  3. **Offline LLM Declarative JSON Repair**: Generates a schema-validated JSON field-mapping patch, backtests it against captured drift payloads, and applies only after your confirmation.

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

We draw a crisp line between **what ships and passes 496+ tests today** and **where we are pushing Scargate next**:

### 🔜 `v1.5` — CEGIS Counterexample-Guided Rule Synthesis & Ambiguity Clarification
- **IntentSpec + Deterministic Counterexample Mutator**: Instead of trusting a one-shot LLM rule draft, `scargate` automatically attacks candidate rules with programmatic boundary mutations (`.env` vs `.env.example`, `cat` vs `>>`, stale-test sequences, cross-workspace isolation) and runs a bounded **≤3-round CEGIS loop** until counterexamples drop to zero.
- **Active Boundary Clarification**: When a user's rule leaves a real gray zone (e.g. *"don't touch production configs"* — what about `.env.staging`?), `scar pin` stops guessing and asks 1 sharp multiple-choice question instead of silently over-blocking.

### 🔭 `v1.6` — Git-Native Team & Department Experience Packs (`scar pack` / `scar team`)
- **Zero Backend Server — Git PR Is the Approval Flow**: Export redacted, hash-signed `.scargate` gate + playbook packs (`scar pack export`), review via normal Git PRs, and onboard new teammates with a single `scar trust`.
- **Dual-Track Discovery (Consensus + Expert Minority)**: Behavioral-equivalence clustering surfaces both *team-wide consensus* (counted by distinct engineers, not one noisy power user) and *expert-minority playbooks* (high-recovery practices discovered by 1–2 senior engineers so best practices don't get drowned out by averages).
- **LOMO & Cross-Model Transfer Validation (`scar team eval --lomo`)**: Leave-One-Member-Out verification measuring how much senior engineers' rules and stronger models' playbooks accelerate new hires and lighter Flash-tier models.

### 🔮 `v2.0` — Adaptive Behavioral Immune System for Multi-Harness Coding
- **Branch- & Risk-Adaptive Strictness**: Strict `deny` + playbooks on `main` / release branches, gracefully relaxing to lightweight `hint` on exploratory scratch branches (hard red lines never auto-relax).
- **Incremental State Engine & Local Rule Compiler**: Sub-millisecond incremental session indexing for 10,000+ event marathon sessions, plus optional fine-tuned small local models specialized in distilling scars into verified DSL gates and playbooks completely offline.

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
