<div align="center">

# `scargate` — Turn Every AI Coding Correction into an Executable Gate

**Stop pasting 200 lines into `AGENTS.md` and hoping your coding agent remembers to read them.**

`scargate` mines the lessons you keep repeating to your AI coding agent, backtests them locally at `$0`, enforces them in milliseconds across **Claude Code**, **Qoder CLI**, and **Antigravity**, and **automatically retires stale rules** when your workflow evolves.

[![Version](https://img.shields.io/badge/version-v1.0.0-0d6e6e?style=flat-square)](#)
[![Clients](https://img.shields.io/badge/works_with-Claude_Code_%7C_Qoder_%7C_Antigravity-0b0f14?style=flat-square)](#)
[![Zero Bloat](https://img.shields.io/badge/runtime-0_Daemon_%C2%B7_0_VectorDB_%C2%B7_0_Token-334155?style=flat-square)](#)
[![License: MIT](https://img.shields.io/badge/license-MIT-64748b?style=flat-square)](./LICENSE)

[**简体中文介绍 (README_ZH.md)**](./README_ZH.md) · [**📕 6-Page Editorial PDF Brochure (ZH)**](./docs/scargate_v1.0_brochure_zh.pdf) · [**📖 Illustrated User Manual (ZH)**](./docs/USER_MANUAL_ZH.md)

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

## The Self-Evolution Closed Loop (`v1.0` Live Today → `v2.0` Vision)

`scargate` is not a static regex pack you hand-maintain until it turns into noise. Today in **v1.0**, it already runs a **5-step closed-loop lifecycle** that mines, backtests, enforces, audits, and self-retires guardrails—under three strict safety principles (**backtest before locking**, **declarative config only—never self-mutating source code**, and **shadow-first lossless rollback**):

<img src="./docs/assets/evolution_flywheel.svg" alt="scargate Self-Evolution Closed Loop and Evolution Roadmap" width="100%" />

1. **Mine Real History (`scar audit` / `scar mine`)**: Scans your local Claude Code, Qoder, Antigravity, and Codex transcripts read-only to surface recurring corrections, rejected actions, and blind retry loops—plus grades your existing `AGENTS.md` with a Red / Yellow / Green coverage matrix.
2. **`$0` Temporal Split Backtest (`scar pin`)**: Describe a rule in one sentence of plain language, or review a mined candidate. `scargate` replays it locally across your past sessions in ~1 second (chronological train/holdout split + `>=2` distinct sessions recurrence filter) so you see exact historical catches and noise *before* enabling anything.
3. **Millisecond Stateful Enforcement (~26–33 ms)**: Silent at `0` context tokens during normal coding; steps in the exact instant a rule is crossed across workspaces.
4. **Honest Credit (`Verified Saves`)**: Recomputed purely from raw logs. A save counts **only** when all 5 conditions hold: *real block + not marked false positive + not bypassed + agent self-corrects and finishes + clean session stop*. False positives are surfaced honestly, never disguised as wins.
5. **Preference-Drift Auto-Retirement**: Active hard gates stay strictly capped (`<=15`). A sliding window monitors recent blocks and ignores—when your stack shifts (e.g., `npm` → `pnpm`) and you repeatedly let an old rule pass, `scargate` automatically demotes and archives it to a visible **Retired Graveyard**.

---

## Stateful & Context-Aware (Not Dumb Keyword Matching)

<img src="./docs/assets/stateful_and_context.svg" alt="Stateful Gate Mechanics and Cross-Workspace Context Isolation" width="100%" />

- **Sequence Gates**: Enforce prerequisites (*edit `.py` → pass `pytest` → allow deploy*), while letting docs-only edits pass silently.
- **Loop Breakers**: Stop consecutive identical failing commands (`>=3x`) before they burn your time and tokens; automatically resets on recovery.
- **Dual Sensitive-File Shield**: Catches both direct editor writes (`Edit`/`Write`) *and* common shell workarounds (`>> .env`, `tee`, `sed -i`, `cp`, `mv`, `Out-File`) before execution, backed by an allowlisted end-of-turn probe.
- **Pause Locks (`forbid_until`)**: When you say *"pause"*, high-risk actions stay locked until you explicitly say *"continue"*.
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

## Zero-Daemon Console & 3-Layer Version-Drift Protection (`scar doctor`)

<img src="./docs/assets/console_and_doctor.svg" alt="Zero-Daemon On-Demand 4-Tab Console and Three-Layer Version-Drift Protection" width="100%" />

- **0 Background Processes, 0 Vector DB, 0 Cloud Lock-In**: No daemon runs while you code. Launch the local 4-tab console (`127.0.0.1` + ephemeral token) on demand and close it cleanly, or export a single-file static HTML report.
- **BYOK or Local CLI Only**: Daily enforcement, backtesting, and health checks cost **$0 and 0 tokens**. Offline mining/pinning plugs into your own OpenAI-compatible API (DeepSeek / Qwen / Ollama / etc.) or reuses your already-logged-in local CLI.
- **Built for Fast-Moving AI Harnesses (`scar doctor`)**:
  1. **Fail-Open Airbag (0 LLM in hot path)**: If a client update renames hook payload fields, `scargate` fails open so your editor never freezes, while silently logging only redacted key-name shapes to `drift.jsonl`.
  2. **`$0` Synthetic Deny Self-Test & Capability Matrix**: Feeds synthetic violations through all supported adapters to prove live blocking works, and honestly declares per-client capability boundaries (no silent degradation).
  3. **Offline LLM Declarative JSON Repair**: Generates a schema-validated JSON field-mapping override, verifies it against captured drift payloads, and applies it only after your confirmation—never editing program source code.

---

## Supported Harnesses

| Harness | v1.0 Status | Native Capabilities |
|---|---|---|
| **Claude Code** | ✅ Verified | Live hook blocking & hints · Transcript mining · Lossless tagged mount/unmount |
| **Qoder CLI** | ✅ Verified | Live hook blocking & hints · Transcript mining · Lossless tagged mount/unmount |
| **Antigravity (AGY)** | ✅ Verified | Native `hooks.json` strict protojson adapter · Full transcript import · Honest capability matrix |
| **Codex CLI** | 🧪 Experimental | Transcript mining + experimental hook adapter |
| **Custom Python Agents** | ✅ Built-in Example | 50-line `@guard` decorator sharing the exact same engine |

---

## Roadmap & Coming Soon

We draw a hard line between **what ships and passes tests today** and **where the self-evolution engine is heading next**:

### ✅ `v1.0` — Live Now
- Cross-client transcript mining (`Claude Code`, `Qoder`, `Antigravity`, `Codex`) & `AGENTS.md` Red/Yellow/Green audit matrix
- `$0` chronological train/holdout backtesting (`>=2` sessions recurrence gate) & 1-sentence `scar pin`
- Stateful engine (`sequence`, `count`, `forbid_until`, shell-redirect guard, `applies_when` cross-task isolation)
- Three-track triage (hard gate / zero-token hint / soft preference card) + strict 5-condition `Verified Saves` + sliding-window auto-retirement graveyard
- Zero-daemon 4-tab local console, static HTML export, and 3-layer `scar doctor` version-drift protection

### 🔜 `v1.2 – v1.5` — Coming Soon
- **Auto-Narrowing Overly Broad Gates**: Inspect real false-positive traces and automatically propose tighter path, command, or `applies_when` patches—complete with before/after historical backtest diffs for one-click human approval.
- **Recovery Skill Synthesis**: Distill recurring *"blocked → how the agent fixed it"* recovery patterns into compact, on-demand micro-playbooks injected alongside a block so agents self-correct on the first retry.
- **First-Class Codex Live Support & Multi-Harness Sync**: Graduate Codex CLI to full verified live-hook parity and keep one personal gate bank cleanly synchronized across all your local coding tools.

### 🔮 `v2.0` — Exploring
- **Signed Gate Packs Registry**: One-click install of content-hash-verified `.scargate` packs tailored to Python backends, ML/GPU hygiene, security baselines, or regulated workflows.
- **Branch-Adaptive Strictness**: Strict `deny` protection on `main` / release branches, automatically relaxing to lightweight `hint` on exploratory scratch branches.
- **Reproducible Multi-Model Benchmark Arena**: Standardized multi-persona replay suite to measure real-world guardrail lift and token savings across frontier and open-weight coding models.

---

## Zero-Friction Setup — Just Ask Your Agent

No need to memorize CLI flags. Paste this directly into **Claude Code**, **Qoder**, or **Antigravity**:

> *"Install `scargate` from `github.com/Dan-0316/scargate`, run `scar doctor` and a read-only `scar audit` on my recent coding sessions, and open the local console so I can inspect what recurring issues it found—do not enable blocking enforcement until I review and approve."*

---

## Honest Scope & Security Boundaries

- **Personal alignment guardrail, not an OS container**: `scargate` stops recurring agent habits and common shell redirection slips; run untrusted or adversarial code inside Docker, a VM, or OS-level sandboxes.
- **Local-first & zero silent overrides**: API keys, emails, and home paths are redacted before any offline LLM call; repo-level `.scargate/` rules stay untrusted until you explicitly approve their content hash, and project rules can never weaken your global baseline.

---

<div align="center">
<sub>MIT License · 吃一堑，长一闸 · Built for developers who are tired of repeating the same corrections to AI.</sub>
</div>
