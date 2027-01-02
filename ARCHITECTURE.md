# Scargate v2 Architecture Specification (Rust Single-Binary Core)

> **Mission**: Rebuild Scargate from first principles as a rock-solid, zero-runtime-dependency, single-binary deterministic execution gate (`scar`) for AI coding agents — starting with **Tier 1 native support for Codex and Claude Code**, true sub-15ms end-to-end subprocess latency on Windows/macOS/Linux, ACID concurrent state, real AST-level command parsing, and honest, externally reproducible benchmarks.

---

## 1. Non-Negotiable Engineering Invariants

1. **Single Static Binary, Zero Runtime Copy Drift**
   - End users install ONE executable (`scar` / `scar.exe`) with zero Python/Node/Rust runtime prerequisites.
   - Client hook configs invoke the `scar` binary directly (`"C:/.../scar.exe" hook --client codex --event PreToolUse`), never a copied script snapshot. Upgrading `scar` atomically upgrades every mounted hook.
   - `scar doctor` MUST spawn the exact mounted command as a real child process and measure true end-to-end wall-clock latency.

2. **True Hot-Path Performance**
   - Target end-to-end subprocess wall-clock latency (including OS process spawn, stdin JSON parse, SQLite read/write, rule evaluation, stdout emit): **< 15 ms p50 on Windows**, **< 8 ms p50 on macOS/Linux**.
   - Zero full-history $O(N^2)$ JSONL scans. Zero per-invocation full-directory SHA-256 rehashing (use canonical path + `(mtime, size)` fast check before re-hashing).
   - Strict linear-time regex engine (`regex` crate) — **zero ReDoS**.

3. **ACID Concurrency & Version-Scoped State (SQLite WAL)**
   - Embedded SQLite (`rusqlite` with `bundled` feature) in `WAL` mode with `busy_timeout = 5000ms` replaces unlocked JSONL files.
   - Zero session log corruption under parallel tool calls on Windows.
   - `events` indexed by `(session_id, workspace_root, seq)` and `(session_id, workspace_root, kind, signature)` for $O(1)$ / bounded-window stateful queries.
   - Rule accounting (`interventions` & feedback) is scoped by `(gate_id, gate_content_sha256)` so refining or re-promoting a rule resets its FP window cleanly (eliminating the v1 "cursed gate" loop).

4. **Honest Semantics & Fail-Safe Discipline**
   - **Explicit `Outcome` enum**: `Ok | Fail | Blocked | Unobserved`. NEVER coerce missing client exit codes (e.g., Codex `PostToolUse`) into `Ok`.
   - **No anti-bypass backfire**: Compound bypass patterns like `pytest || true` or `pytest; echo ok` evaluate to `NotSatisfied` for `require_prior` / `require_latest`, NEVER failing open via `Unknown -> Allow`.
   - **Explicit `on_parse_error` policy**: Every gate explicitly defines `on_parse_error: Allow | Ask | Deny` (default `Ask` for enforce gates; unparseable shell/patch payloads NEVER silently bypass without logging).
   - **Runtime `must_allow`**: `must_allow` specs are evaluated on the hot path BEFORE deny/ask so backtest and runtime semantics match 100%.
   - **No `.env` kill-switch hijack**: Do NOT honor arbitrary inherited `SCARGATE_DISABLE=1` env vars from untrusted project shells; global pause uses an explicit user-owned state toggle (`scar pause` / `~/.scargate/paused`).
   - **Strict Schema Validation**: `#[serde(deny_unknown_fields)]` across all gate, playbook, and config structs — typos fail loudly at load/validate time.

5. **AST-Level Command, Patch & Path Normalization**
   - **Shell Parser**: Proper POSIX/Bash + PowerShell lexer/AST handling:
     - Comments (`# ...`) without poisoning quotes
     - Backslash escapes (`g\it`), PowerShell backticks (`` g`it ``), line continuations (`\\\n`)
     - Subshells `(...)`, brace groups `{ ...; }`, command substitutions `$(...)` / `` `...` ``
     - Leading redirections (`2>/dev/null cmd`, `</dev/null cmd`), noclobber `>|`, `>>`, `tee`
     - Wrapper unwrapping (`sudo`, `env`, `command`, `builtin`, `exec`, `nohup`, `time`, `xargs`) AND recursive nested shell unwrapping (`bash -c`, `sh -lc`, `pwsh -Command`, `cmd /c`) up to depth 4 without destroying quotes
     - Write-target extraction for `sed -i` (including attached `-e'...'`), `cp`/`mv` (including `-t`), PowerShell write cmdlets (`Set-Content`, `Add-Content`, `Out-File`, `Copy-Item`, `Move-Item`, `New-Item`, `Tee-Object`, `Clear-Content`, `Remove-Item`), and explicit detection of shell loops (`for`/`while`/`ForEach-Object`) + inline script writers (`python -c`, `node -e`)
   - **Patch & Multi-File Parser**: Full `apply_patch` parser (requiring valid hunks on `Update File`, supporting `Add`/`Delete`/`Move to`, heredocs, and Codex `code_mode` JS `tools.apply_patch(...)` / `tools.exec_command(...)` unwrapping) plus structured multi-file edit payloads.
   - **Canonical Path Matching**: Normalize slashes on both paths and globs, collapse `.` / `..`, resolve symlinks (or parent symlink for non-existent target), and match against both canonical absolute path and workspace-root-relative path.
   - **Workspace Root Resolution**: `applies_when` (`workspace_types`, `workspace_markers_any`, `workspace_markers_none`) walks UP from `cwd` to git/project root so tools invoked in subdirectories (`src/`, `tests/`) still match accurately.

6. **Correct Stateful Gate Execution**
   - `require_latest` / `require_prior`: strictly workspace-scoped; ignores `Blocked` events; invalidates prior pass on source edit or newer failing/unobserved check; never bypassed by trailing unparseable commands.
   - `count`: strictly workspace-scoped; evaluates `reset_event` **BEFORE** `same_signature` / `exact_command` filtering so editing a file or receiving user guidance reliably resets retry loops!
   - `forbid_until`: strictly workspace-scoped; ignores `Blocked` events on `arm_event` / `release_event`; tracks blocks accurately for both `deny` and `ask`.

---

## 2. Cargo Workspace Layout

```text
scargate-v2/
├── Cargo.toml                  # Workspace manifest (edition = 2021, MSRV >= 1.80)
├── ARCHITECTURE.md             # This canonical specification
├── crates/
│   ├── scar-core/              # Pure deterministic engine (0 disk I/O, 100% unit-testable)
│   │   └── src/
│   │       ├── schema.rs       # Strict serde types (Gate, Playbook, Decision, Outcome, Capabilities)
│   │       ├── path.rs         # Canonical path + symlink + repo-relative glob matching
│   │       ├── shell.rs        # POSIX/Bash + PowerShell AST/lexer, wrapper unwrap, write targets
│   │       ├── patch.rs        # apply_patch + Codex code_mode JS unwrapper
│   │       ├── matcher.rs      # Tri-state event & applies_when matching (RE2-safe regex)
│   │       ├── engine.rs       # Stateless + stateful evaluation (match, sequence, count, forbid_until)
│   │       ├── playbook.rs     # Deterministic recovery playbook ranking & bounded formatting
│   │       └── redact.rs       # High-coverage secret & PII redaction
│   ├── scar-store/             # SQLite WAL persistence, trust store, versioned ledger
│   │   └── src/
│   │       ├── db.rs           # WAL init, migrations, indexed queries, atomic writes
│   │       ├── trust.rs        # Symlink-safe project trust hashing + mtime/size fast cache
│   │       └── accounting.rs   # Truthful recovery tracking & version-scoped FP windows
│   ├── scar-adapters/          # Tier 1 client protocol adapters + capability contracts
│   │   └── src/
│   │       ├── lib.rs          # ClientAdapter trait + ClientCapabilities matrix
│   │       ├── claude.rs       # Claude Code hooks.json/settings.json + JSON/exit-2 emitter + importer
│   │       └── codex.rs        # Codex hooks.json + config.toml check + code_mode + honest Unobserved exit
│   └── scar-cli/               # Single static binary `scar` (CLI + thin local HTTP console)
│       └── src/
│           ├── main.rs         # clap CLI: hook, init, uninstall, trust, doctor, validate, status, explain, pause, ui
│           ├── doctor.rs       # Real subprocess self-test + wall-clock latency verification
│           └── ui.rs           # Minimal axum/tiny_http local console (Gate + Playbook CRUD, no stale cache)
├── docs/
│   └── adapter_specs/
│       └── FUTURE_CLIENTS.md   # Archived specs for Qoder, Cursor, Antigravity, DSH
├── eval/                       # Independent, reproducible Python eval v2 harness (1 clean suite)
└── .collab/                    # Traceable Architect <-> Codex supervision logs & bridge
```

---

## 3. Tier 1 Client Contracts (v2.0 Scope)

| Client | Hook Config Target | Events | Protocol / Capability Truth |
|---|---|---|---|
| **Claude Code (`claude`)** | `~/.claude/settings.json` or `<proj>/.claude/settings.json` | `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `UserPromptSubmit`, `Stop` | `post_outcome = true`, `post_exit_code = false`. Claude can report success or failure without a numeric code. The adapter retains supplied exit codes and stderr. `PreToolUse` denies use exit 2 and stderr. Ask and hint use `hookSpecificOutput` JSON. `Stop` continuation includes an anti-loop guard. |
| **Codex (`codex`)** | `~/.codex/hooks.json` or `<proj>/.codex/hooks.json` | `PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `Stop` | `post_outcome = false`, `post_exit_code = false`. Missing results remain `Outcome::Unobserved`. `scar validate --client codex` flags live rules requiring observed success, failure or numeric codes. `PreToolUse` denies use exit 2 and stderr. Hints use `additionalContext` JSON. The adapter checks hook settings and unwraps `code_mode` `tools.exec_command`/`tools.apply_patch` online and offline. |

SQLite stores the original callback kind. A `post_tool` selector includes failures from both callbacks. Explicit `outcome = "ok"` requires a successful `PostToolUse`, and prerequisites also check whether the status belongs to the target command. The deprecated `post_tool_failure` selector remains limited to `PostToolUseFailure`. Offline `resolved_by` predicates do not impose live client requirements.

Other clients (Qoder, Cursor, Antigravity, DeepSeek Harness) are intentionally excluded from v2.0 core and documented in `docs/adapter_specs/FUTURE_CLIENTS.md` to implement cleanly against `ClientAdapter` in v2.1+.

---

## 4. Acceptance Criteria (Definition of Done for v2.0)

1. **Security & Correctness Test Matrix (`cargo test`)**:
   - All 25+ bypass vectors from the forensic audit (`pytest || true`, `# don't`, `>8192` padding, `(git push --force)`, `2>/dev/null git push`, `sudo rm -rf`, `g\it`, `>| .env`, `sed -i -e'...' .env`, nested `bash -c "sh -c ..."`, `../` traversal, symlink escape, `count` `same_signature` + `reset_event`, `must_allow` runtime override, subdir `applies_when`, Codex `code_mode` JS unwrap, Codex `Unobserved` exit code) have explicit regression tests that **PASS 100%**.
   - Parallel Windows concurrency stress test (16 concurrent `scar hook` subprocesses hitting the same session SQLite DB): **0 corrupted rows, 0 lost events, 0 lock errors**.
2. **Real End-to-End Latency Benchmark**:
   - Spawning `scar.exe hook` 50 times against a 1,000-event SQLite session on Windows: **p50 < 15 ms** (measured wall-clock outside the process!).
3. **Clean Reproducible Evaluation (`eval/`)**:
   - Single neutral-path suite (`tempfile.mkdtemp(prefix="ws_")`), unsabotaged fair `AGENTS.md` baseline, no circular oracle imports, public standard CLI invocation, `repeats >= 3`, transparent per-model reporting.
