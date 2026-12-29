<div align="center">

# 🛡️ `scargate` — Turn Every AI Coding Correction into an Executable Gate

**Stop pasting 200 lines into `AGENTS.md` and hoping your coding agent obeys them.**

`scargate` mines the lessons you keep repeating to your AI coding agent, backtests them locally at `$0`, enforces them in milliseconds across **Claude Code**, **Qoder CLI**, and **Antigravity**, and **automatically retires stale rules** when your habits evolve.

[![Version](https://img.shields.io/badge/version-v1.0.0-10b981?style=flat-square)](#)
[![Clients](https://img.shields.io/badge/works_with-Claude_Code_%7C_Qoder_%7C_Antigravity-38bdf8?style=flat-square)](#)
[![Zero Bloat](https://img.shields.io/badge/runtime-0_Daemon_%C2%B7_0_VectorDB_%C2%B7_0_Token-f59e0b?style=flat-square)](#)
[![License: MIT](https://img.shields.io/badge/license-MIT-64748b?style=flat-square)](./LICENSE)

[**简体中文宣传册 (README_ZH.md)**](./README_ZH.md) · [**📕 6-Page Editorial PDF Brochure (ZH)**](./docs/scargate_v1.0_brochure_zh.pdf) · [Illustrated Manual (ZH)](./docs/USER_MANUAL_ZH.md)

<br/>

<img src="./docs/assets/hero_gate.jpg" alt="scargate — Turn every AI coding correction into an executable gate" width="100%" />

</div>

---

## 😫 The Daily Déjà Vu Every AI Developer Knows

- *"Why did you run deploy before passing `pytest` again?"*
- *"I told you last week never to edit `.env` directly—why did it happen again in this repo?"*
- *"You've retried that same failing build 4 times in a row—stop and check the docs!"*
- *"My `AGENTS.md` is now 200 lines long, burns thousands of tokens on every turn, and still gets ignored when things get hectic."*

**Prose rules are polite suggestions. `scargate` turns your recurring scars into deterministic, zero-token runtime guardrails.**

---

## ✨ What `scargate` Gives You

<img src="./docs/assets/scar_to_gate.jpg" alt="From tangled corrections to aligned executable gate modules" width="100%" />

- **🔍 Zero-Effort Discovery & `AGENTS.md` Health Check**: Scans your local coding transcripts read-only to surface recurring mistakes, blind retry loops, and `AGENTS.md` rules that have zero real enforcement behind them.
- **⚡ One-Sentence Rule Pinning with Instant Historical Replay**: Describe a rule in plain language; `scargate` compiles it and replays it across your past sessions in ~1 second so you see exact historical catches before turning it on.
- **🧠 Stateful & Context-Aware (Not Dumb Keyword Regexes)**:
  - **Sequence Gates**: Enforce prerequisites (*"pass `pytest` after `.py` edits before deploy"*) and holds (*"stay paused until I say continue"*);
  - **Loop Breakers**: Stop consecutive identical failures (`>=3x`) before they burn your time and tokens;
  - **Shell Redirect Guard**: Catches accidental shell workarounds (`>> .env`, `tee`, `sed -i`, `cp`, `Out-File`) *before* execution;
  - **Cross-Task Isolation (`applies_when`)**: Python/ML gates stay completely silent when you switch to LaTeX notes or Markdown docs.

<img src="./docs/assets/context_isolation.svg" alt="Context isolation across workspaces" width="100%" />

- **🎭 Objective Gates vs. Light Hints vs. Soft Preferences**:
  - Hard safety invariants → executable `deny`/`ask` gates;
  - Checkable workflow habits (*"use `uv`, not `pip`"*) → zero-token `hint` injected only at the moment of need;
  - Vague or stylistic tastes (*"explain more simply"*) → honestly archived into a personal **Soft Preferences** card rather than forced into brittle hooks;
  - One-off rush exceptions (*"skip tests just this once"*) → automatically filtered out.
- **🪦 Honest Credit (`Verified Saves`) & Automatic Retirement**:
  - Starts in non-blocking **Shadow Mode**; lossless uninstall touches only `scargate`-tagged entries;
  - Counts a **Verified Save** strictly when a blocked agent genuinely self-corrects and finishes cleanly—never inflating false positives;
  - Tracks preference drift over a sliding window and automatically demotes or retires noisy or outdated gates into a visible **Retired Graveyard**.

<img src="./docs/assets/three_tracks_lifecycle.svg" alt="Three-track triage and four-stage self-retiring lifecycle" width="100%" />

- **🎛️ Zero-Daemon On-Demand Console & Version-Drift Resilience**:
  - **0 background processes, 0 vector databases, 0 third-party hot-path imports, 0 cloud lock-in**;
  - Launch the local 4-tab console (`127.0.0.1` + ephemeral token) only when you want visuals, or export a single-file static HTML report;
  - Built-in **3-layer harness version-drift protection (`scar doctor`)**: fail-open hot path logs redacted schema anomalies, runs zero-cost synthetic deny self-tests across all clients, surfaces per-client capability differences honestly, and supports offline LLM-assisted declarative JSON mapping repairs verified before saving.

<img src="./docs/assets/console_and_drift.svg" alt="On-demand 4-tab console and 3-layer drift protection" width="100%" />

---

## 🔌 Supported Harnesses

| Harness | Support | Highlights |
|---|---|---|
| **Claude Code** | ✅ Verified | Live hooks, transcript mining, lossless tagged mount/unmount |
| **Qoder CLI** | ✅ Verified | Live hooks, transcript mining, lossless tagged mount/unmount |
| **Antigravity (AGY)** | ✅ Verified | Native `hooks.json` strict protojson adapter, transcript mining, honest capability matrix |
| **Codex CLI** | 🧪 Experimental | Transcript mining + experimental hook adapter |
| **Custom Python Agents** | ✅ Built-in Example | 50-line `@guard` decorator sharing the exact same engine |

---

## 🤖 Zero-Friction Setup — Just Ask Your Agent

No need to memorize setup flags. Paste this into your **Claude Code**, **Qoder**, or **Antigravity**:

> *"Install `scargate` from this repository, run `scar doctor` and a read-only `scar audit` on my recent coding sessions so I can see what recurring issues it finds, and do not enable blocking enforcement until I review and approve."*

---

## 🧭 Honest Scope & Safety Guarantees

- **Developer alignment harness, not an OS container**: `scargate` prevents recurring agent habits and common shell redirection slips; use OS/container sandboxes for untrusted adversarial code.
- **Local-first & zero silent overrides**: API keys, emails, and home paths are redacted before any offline LLM call; project-level `.scargate/` gates require explicit content-hash trust and can never weaken your global rules.

---

<div align="center">
<sub>MIT License · Built for developers who are tired of repeating the same corrections to AI.</sub>
</div>
