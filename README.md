<div align="center">

# `scargate` — Turn Every AI Coding Correction into an Executable Gate

**Stop pasting 200 lines into `AGENTS.md` and hoping your coding agent remembers to read them.**

`scargate` turns repeated corrections into local rules across the **Big Three** coding ecosystems — **Claude Code (Anthropic)**, **ChatGPT Desktop / Codex CLI (OpenAI)**, and **Google Antigravity (Gemini)** — plus **DeepSeek Harness (DSH)**, **Qoder CLI**, and **Cursor**. Replay your history at `$0`, review candidates and retire noisy rules as your workflow changes.

[![Version](https://img.shields.io/badge/version-v1.2.1-0d6e6e?style=flat-square)](#)
[![Clients](https://img.shields.io/badge/works_with-Claude_Code_%7C_Codex_%7C_Antigravity_%7C_DeepSeek_Harness_(DSH)_%7C_Qoder_%7C_Cursor-0b0f14?style=flat-square)](#)
[![Zero Bloat](https://img.shields.io/badge/runtime-0_Daemon_%C2%B7_0_VectorDB_%C2%B7_0_Token-334155?style=flat-square)](#)
[![License: MIT](https://img.shields.io/badge/license-MIT-64748b?style=flat-square)](./LICENSE)

[**简体中文介绍 (README_ZH.md)**](./README_ZH.md) · [**📖 Illustrated User Manual v1.2.1 (ZH)**](./docs/USER_MANUAL_ZH.md) · [**📕 6-Page PDF Brochure v1.2.1 (ZH)**](./docs/scargate_v1.2_brochure_zh.pdf)

<br/>

<img src="./docs/assets/hero_banner.svg" alt="scargate — Precision Hook Gate Architecture for AI Coding Agents" width="100%" />

</div>

---

## Why Prose Guardrails Fail

Every heavy user of AI coding agents hits the same wall:

- *"I told you last week never to run deploy before `pytest` passes—why did it happen again in this repo?"*
- *"I explicitly wrote 'do not edit `.env`'—and you still slipped through via a shell redirect."*
- *"You retried the exact same failing build 4 times in a row without checking the docs."*
- *"My `AGENTS.md` is now 200 lines long, burns thousands of tokens on every turn, and still gets ignored the moment a session gets hectic."*

**Rules written in Markdown are polite suggestions on a wall. `scargate` compiles your recurring scars into deterministic, zero-token gates right on the execution path.**

---

## The Self-Evolution Closed Loop (`v1.2` Live Today → `v2.0` Vision)

`scargate` is not a static regex pack you hand-maintain until it turns into noise. Today in **v1.2**, it runs a complete **6-step closed-loop lifecycle** that mines, backtests, enforces, explains, monotonically narrows, and auto-retires guardrails—under three strict safety principles (**backtest before locking**, **declarative config only—never self-mutating source code**, and **shadow-first lossless rollback**):

<img src="./docs/assets/evolution_flywheel.svg" alt="scargate Self-Evolution Closed Loop and Evolution Roadmap" width="100%" />

1. **Mine corrections.** `scar mine` groups sessions by client and session ID, sorts by UTC start time and reserves the most recent sessions for evaluation. Only the earlier sessions supply candidate examples and evidence.
2. **Check recurrence.** `scar pin` and `scar review` show training and holdout hits separately. Ordinary mined rules need two distinct sessions, and hard actions need a holdout hit. Review asks for a second confirmation before overriding a poor verdict.
3. **Run local hooks.** Start each client in shadow mode. Enforcement uses the same event matcher as replay and makes no model calls.
4. **Verify & Explain recovery (`scar explain`).** A block counts only when the agent recovers before a clean Stop in the same turn, without a bypass or a false-positive label. Each gate can claim a recovery event once, and `scar explain <event_id>` replays the exact 5-check proof chain read-only.
5. **Monotonically narrow noisy gates (`scar refine`).** When you mark confirmed false positives, `scar refine <gate_id>` synthesizes `$0` deterministic narrowing patches (`exclude_path_globs`, `path_globs`, `exclude_cwd_globs` / `workspace_types`, `program` / `exclude_command_regex`) that prove `new_hits_outside_original == 0`, backs up the exact source file into `gate_history/`, logs to `refinements.jsonl`, and supports instant `--rollback`.
6. **Retire stale rules.** `scar review` and `scar reconcile` apply demotions using recent outcomes in ledger order. Global rules have first claim on the 15 active slots.

---

## Stateful & Context-Aware (Not Dumb Keyword Matching)

<img src="./docs/assets/stateful_and_context.svg" alt="Stateful Gate Mechanics and Cross-Workspace Context Isolation" width="100%" />

- **Sequence Gates**: Enforce prerequisites (*edit `.py` → pass `pytest` → allow deploy*), while letting docs-only edits pass silently.
- **Loop Breakers**: Stop consecutive identical failing commands (`>=3x`) before they burn your time and tokens; automatically resets on recovery.
- **Dual Sensitive-File Shield**: Catches both direct editor writes (`Edit`/`Write`) *and* common shell workarounds (`>> .env`, `tee`, `sed -i`, `cp`, `mv`, `Out-File`) before execution, backed by an allowlisted end-of-turn probe.
- **Pause locks (`forbid_until`)** release on the configured signal. By default a new user message that does not renew the hold also releases it, and each activation allows at most two blocks by that rule.
- **Cross-Task Isolation (`applies_when`)**: The exact same global rule bank stays active in your Python backend repo and goes **100% silent** when you open a LaTeX paper or Markdown notes folder.

---

## Three-Track Triage: Red Lines vs. Habits vs. Taste

Not every *"don't do that"* belongs in a hard block:

| Feedback Type | Concrete Example | How `scargate` Handles It |
|---|---|---|
| **Track A · Hard Red Line** | No direct `.env` edits, require `pytest` before deploy, break `>=3x` failure loops | Compiled into stateful `deny` / `ask` gates after `$0` historical backtesting |
| **Track B · Engineering Habit** | *"Use `uv` instead of bare `pip` in this repo"* | Compiled into a zero-token `hint`: invisible normally, injects 1 quiet line only at the trigger moment (max 1x/session) |
| **Track C · Soft Preference & Exceptions** | *"Explain more simply"* or *"skip tests just this once"* | Style tastes go into an honest **Soft Preferences** card (not enforced); one-off rush exceptions are filtered out so they never harden into permanent rules |

---

## Zero-Daemon Desktop Console (`scar ui`) & 3-Layer Drift Protection (`scar doctor`)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/console_home_dark.png" />
  <img src="./docs/assets/console_home_light.png" alt="Scargate v1.2 Desktop Software Console — Gate-Split Flow, Client Bus, Backtest Bars, and Enforce Budget Blades" width="100%" />
</picture>

<br/><br/>

<img src="./docs/assets/console_and_doctor.svg" alt="Zero-Daemon On-Demand Console and Three-Layer Version-Drift Protection" width="100%" />

- **Desktop-Grade Local Console, 0 Background Processes, 0 Node Build**: No daemon runs while you code. Launch `scar ui` on demand (`127.0.0.1` ephemeral port, one-time launch token exchanged into an `HttpOnly; SameSite=Strict` cookie, strict CSP Nonce for both scripts and styles, zero `innerHTML`, zero external requests) or export a single-file offline HTML report (`scar report`):
  - **Visual Home Showcase**: Data-driven mineral-blue Gate-Split flow diagram, dynamic pure-SVG client wheel (auto-detects installed tools; illuminates connections only when approved for enforcement), 45°-chamfered train/holdout backtest bars, and 15 machined enforce-budget blades.
  - **Fast Software Workflows**: Collapsible left sidebar with nested sub-menus, global `Ctrl+K` command & event lookup palette, 540px slide-over **Evidence Timeline Drawer** (mark false positive → jump straight to `Refine`), single-candidate **Refine Code Review** with copyable rollback command, and a centered **Rule Composer** (`立规矩`) with stale-preview guard.
- **BYOK or Local CLI Only**: Daily enforcement, backtesting, evidence explanation, monotonic refinement, and health checks cost **$0 and 0 tokens**. Offline mining/pinning plugs into your own OpenAI-compatible API (DeepSeek / Qwen / Ollama / etc.) or reuses your already-logged-in local CLI.
- **Built for Fast-Moving AI Harnesses (`scar doctor`)**:
  1. **Fail-Open Airbag (0 LLM in hot path)**: If a client update renames hook payload fields, `scargate` fails open so your editor never freezes, while silently logging only redacted key-name shapes to `drift.jsonl`.
  2. **`$0` Synthetic Deny Self-Test & Capability Matrix**: Feeds synthetic violations through all supported adapters to prove live blocking works, and honestly declares per-client capability boundaries (no silent degradation).
  3. **Offline LLM Declarative JSON Repair**: Generates a schema-validated JSON field-mapping override, verifies it against captured drift payloads, and applies it only after your confirmation—never editing program source code.

---

## Supported Harnesses (6 Coding Ecosystems)

| Harness | v1.2.1 Status | Native Capabilities |
|---|---|---|
| **Claude Code** *(Anthropic)* | ✅ Verified | Live hook blocking & hints · Transcript mining · Lossless tagged mount/unmount |
| **ChatGPT Desktop / Codex CLI** *(OpenAI)* | ✅ Verified | Tested with Codex `0.180` (shares `.codex/hooks.json` with ChatGPT Desktop Codex) · Live hooks & hints · Multi-file `apply_patch` · `code_mode` transcript import |
| **Google Antigravity** *(Gemini)* | ✅ Verified | Native `hooks.json` strict protojson adapter · Full transcript import · Honest capability matrix |
| **DeepSeek Harness (DSH)** | ✅ Verified | Native Cordis ESM plugin (`desktop` / `headless` / `home` profiles, fail-open `!!js` mount) · Live E2E verified (`DS-V4.1Flash-1214`) · `pwsh` background/timeout guard · PTC nested sub-calls & v4 `.jsonl.zstd` import |
| **Qoder CLI** | ✅ Verified | Live hook blocking & hints · Transcript mining · Lossless tagged mount/unmount |
| **Cursor** *(IDE / Agent CLI)* | ✅ Supported | Native `~/.cursor/hooks.json` v1 flat adapter · Exit-0 JSON wire protocol · JSON-stringified `tool_output` & background Shell guard · `agent-transcripts` importer with honest `observed_capabilities` |
| **Custom Python Agents** | ✅ Built-in Example | 50-line `@guard` decorator sharing the exact same engine |

---

## Roadmap & Coming Soon

We draw a hard line between **what ships and passes tests today** and **where the self-evolution engine is heading next**:

### ✅ `v1.2.1` — Live Now
- Cross-client transcript mining across **Claude Code (Anthropic)**, **ChatGPT Desktop / Codex CLI (OpenAI)**, **Google Antigravity (Gemini)**, **DeepSeek Harness (DSH)**, **Qoder CLI**, and **Cursor**, plus `AGENTS.md` audit matrix
- `$0` chronological train/holdout backtesting (`>=2` sessions recurrence gate) & 1-sentence `scar pin`
- Stateful engine (`sequence`, `count`, `forbid_until`, shell-redirect guard, `applies_when` cross-task isolation, plus monotonic exclusions `exclude_path_globs` / `exclude_cwd_globs` / `exclude_command_regex`)
- **Evidence Attribution (`scar explain` & `GET /api/explain`)**: Read-only 5-check proof chain, unique prefix lookup, 409 ambiguity resolution, and redacted event timelines
- **Deterministic Monotonic Narrowing (`scar refine`)**: `$0` false-positive narrowing across 4 safe strategies (`new_hits_outside_original == 0`), exact `gate_history/` backups, `refinements.jsonl` audit log, and instant `--rollback`
- **Desktop Software Console (`scar ui`) & Static HTML Report (`report.py`)**: Zero-daemon, zero-Node, strict CSP Nonce + cookie-only auth, bespoke `Scargate` vector emblem/wordmark, visual home showcase, `Ctrl+K` palette, and slide-over evidence drawer
- Three-track triage + strict 5-condition `Verified Saves` + sliding-window auto-retirement + 3-layer `scar doctor` version-drift protection

### 🔜 `v1.3 – v1.5` — Coming Soon
- **Recovery Skill Synthesis**: Distill recurring *"blocked → how the agent fixed it"* recovery patterns into compact, on-demand micro-playbooks injected alongside a block so agents self-correct on the first retry.
- **Cross-Client Configuration Sync**: Preview rule changes and differences in client capabilities before applying an update across all supported clients.

### 🔮 `v2.0` — Exploring
- **Signed Gate Packs Registry**: One-click install of content-hash-verified `.scargate` packs tailored to Python backends, ML/GPU hygiene, security baselines, or regulated workflows.
- **Branch-Adaptive Strictness**: Strict `deny` protection on `main` / release branches, automatically relaxing to lightweight `hint` on exploratory scratch branches.
- **Reproducible Multi-Model Benchmark Arena**: Standardized multi-persona replay suite to measure real-world guardrail lift and token savings across frontier and open-weight coding models.

---

## Zero-Friction Setup — Just Ask Your Agent

Paste this into **Claude Code**, **ChatGPT Desktop / Codex CLI**, **Google Antigravity (Gemini)**, **DeepSeek Harness (DSH)**, **Qoder CLI**, or **Cursor**.

> *"Install `scargate` from `github.com/Dan-0316/scargate`, run `scar doctor` and a read-only `scar audit` on my recent coding sessions, and open the local console so I can inspect what recurring issues it found—do not enable blocking enforcement until I review and approve."*

---

## Honest Scope & Security Boundaries

- **Personal alignment guardrail, not an OS container**: `scargate` stops recurring agent habits and common shell redirection slips; run untrusted or adversarial code inside Docker, a VM, or OS-level sandboxes.
- **Local-first & zero silent overrides**: API keys, emails, and home paths are redacted before any offline LLM call; repo-level `.scargate/` rules stay untrusted until you explicitly approve their content hash, and project rules can never weaken your global baseline.

---

<div align="center">
<sub>MIT License · 吃一堑，长一闸 · Built for developers who are tired of repeating the same corrections to AI.</sub>
</div>
