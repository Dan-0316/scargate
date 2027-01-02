# Scargate v2 Architecture Specification (Rust Single-Binary Core)

`scar` evaluates execution policies locally for Claude Code and Codex. The single binary includes SQLite. The performance targets below are engineering goals. Section 4 gives the measured v0.2.0 results.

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
   - Embedded SQLite (`rusqlite` with `bundled` feature) uses WAL mode and a 15-second busy timeout.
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
   - The static shell parser handles the following Bash and PowerShell constructs.
     - Comments (`# ...`) without poisoning quotes
     - Backslash escapes (`g\it`), PowerShell backticks (`` g`it ``), line continuations (`\\\n`)
     - Subshells `(...)`, brace groups `{ ...; }`, command substitutions `$(...)` / `` `...` ``
     - Leading redirections (`2>/dev/null cmd`, `</dev/null cmd`), noclobber `>|`, `>>`, `tee`
     - Wrapper unwrapping (`sudo`, `env`, `command`, `builtin`, `exec`, `nohup`, `time`, `xargs`, `timeout`, `nice`, `stdbuf`; Windows `timeout /t` is preserved) AND recursive nested shell unwrapping (`bash -c`, `sh -lc`, `pwsh -Command`, `cmd /c`) up to depth 4 without destroying quotes
     - Target extraction for known write primitives (`sed -i`, `dd`, `cp`, `mv`, `rm`, `unlink`, `tee`, `truncate`, PowerShell write cmdlets, `[IO.File]::WriteAllText`, redirections, and structured `Edit`/`Write`/`apply_patch`), plus explicit detection of shell loops (`for`/`while`/`ForEach-Object`), inline script writers (`python -c`, `node -e`), and A3 unknown side effects (external commands outside a small conditional read-only query set)
     - Static path-matching gates provide target protection for those known write primitives only; arbitrary writes inside interpreter scripts (`python script.py`), build tools (`make`), formatters (`cargo fmt`, `ruff format`), and VCS operations (`git checkout`) are outside static path-gate scope and are instead tracked for test-freshness via the bounded worktree `stat` witness (see `docs/v0210_execution_spec.md`).
   - **Patch & Multi-File Parser**: Full `apply_patch` parser (requiring valid hunks on `Update File`, supporting `Add`/`Delete`/`Move to`, heredocs, and Codex `code_mode` JS `tools.apply_patch(...)` / `tools.exec_command(...)` unwrapping) plus structured multi-file edit payloads.
   - **Canonical Path Matching**: Normalize slashes on both paths and globs, collapse `.` / `..`, resolve symlinks (or parent symlink for non-existent target), and match against both canonical absolute path and workspace-root-relative path.
   - **Workspace Root Resolution**: `applies_when` (`workspace_types`, `workspace_markers_any`, `workspace_markers_none`) walks UP from `cwd` to git/project root so tools invoked in subdirectories (`src/`, `tests/`) still match accurately.

6. **Correct Stateful Gate Execution**
   - `require_latest` requires the newest matching attempt to pass. `require_prior` can use an earlier pass that remains valid. Both ignore `Blocked` events and restrict history to one workspace and session.
   - `count`: strictly workspace-scoped; evaluates `reset_event` **BEFORE** `same_signature` / `exact_command` filtering so editing a file or receiving user guidance reliably resets retry loops!
   - `forbid_until` ignores blocked arm and release events. A release check must cover mutations during its invocation.

---

## 2. Cargo Workspace Layout

```text
scargate-v2/
├── Cargo.toml                  # Workspace manifest (edition = 2021, MSRV >= 1.80)
├── ARCHITECTURE.md             # This canonical specification
├── crates/
│   ├── scar-core/              # Policy engine and path resolution
│   │   └── src/
│   │       ├── schema.rs       # Strict serde types (Gate, Playbook, Decision, Outcome, Capabilities)
│   │       ├── path.rs         # Canonical path + symlink + repo-relative glob matching
│   │       ├── shell.rs        # POSIX/Bash + PowerShell AST/lexer, wrapper unwrap, write targets
│   │       ├── scope.rs        # Shell directory tracking and authorization rules
│   │       ├── operation.rs    # Segment dispatch and shared argument, scope and test state
│   │       ├── operation/      # Runner routing, classifiers, persisted facts and redaction
│   │       ├── patch.rs        # apply_patch + Codex code_mode JS unwrapper
│   │       ├── matcher.rs      # Tri-state event & applies_when matching (RE2-safe regex)
│   │       ├── engine.rs       # Stateless + stateful evaluation (match, sequence, count, forbid_until)
│   │       ├── playbook.rs     # Deterministic recovery playbook ranking & bounded formatting
│   │       ├── redact.rs       # High-coverage secret & PII redaction
│   │       └── witness.rs      # Pure worktree witness types and comparison semantics (0 disk I/O)
│   ├── scar-store/             # SQLite WAL persistence, trust store, witness sampler, versioned ledger
│   │   └── src/
│   │       ├── db.rs           # WAL init, migrations, indexed queries, atomic writes, get_audited_event
│   │       ├── trust.rs        # Symlink-safe project trust hashing + mtime/size fast cache
│   │       ├── witness.rs      # Bounded worktree stat witness sampler (8,000-file / 32,000-entry cap)
│   │       └── accounting.rs   # Truthful recovery tracking & version-scoped FP windows
│   ├── scar-adapters/          # Tier 1 client protocol adapters + capability contracts
│   │   └── src/
│   │       ├── lib.rs          # ClientAdapter trait + ClientCapabilities matrix
│   │       ├── claude.rs       # Claude Code hooks.json/settings.json + JSON/exit-2 emitter + importer
│   │       └── codex.rs        # Codex hooks.json + config.toml check + code_mode + honest Unobserved exit
│   └── scar-cli/               # Single static binary `scar` (CLI + thin local HTTP console)
│       └── src/
│           ├── main.rs         # clap CLI: hook, init, uninstall, trust, doctor, validate, status, explain, pause, ui
│           ├── profile.rs      # Opt-in numeric timings outside the worktree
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

## 4. Execution evidence and replay in v0.2.11

### Hook decisions

The shell parser tracks quote context, here-strings and queued heredocs. In Bash and the unknown dialect it decodes ANSI-C `$'...'` escapes. A quoted heredoc suppresses outer expansion. An unquoted body can contain substitutions. When a shell reads the body as a script, Scargate also parses the inner commands. `apply_patch` uses the same input boundaries. A later command on a new line can mask a check's status. Status attribution belongs to the matching segment, so a trailing newline or a comment alone preserves the result.

A known command or path hit survives partial analysis. The engine ranks decisions by severity, prefers a confirmed violation to an equally severe parse error, then preserves policy order. `[scargate:parse-error]` explains uncertainty without a recovery playbook. Business denials can carry a structured `EvidenceFailure` with an event sequence number, check sequence number (`workspace_witness_changed`), or retry counts. The ledger stores this cause in `event_json` alongside the sanitized event, and `Store::get_audited_event` / `scar explain --json` exposes it without schema changes. Gate and playbook snapshots retain their own hashes.

The [Claude profile](eval/policies/claude_release.toml) uses `effect = "workspace_write"` for both `invalidate_on` and `reset_event`. Redirections, utility operands, structured edits and patch paths share target classification. The parser checks platform and shell null devices before filesystem lookup. It preserves quote context so `'a*b'` is literal while `"$LOG_FILE"` can expand.

A hook parses its input once and analyzes each shell segment with the live path resolver. `ArgView` translates runner-local positions to the original arguments. Shell redirects keep the directory of the shell that opened them, including outside a directory-changing wrapper. Tool directory options and project selection affect authorization separately. A dynamic shell execution mode preserves recognizable operations and withholds test credit. A successful test followed by a dirty segment in the same invocation cannot authorize release.

The hook prepares its active gates once. It shares compiled regexes, globs and canonical tool names with playbook selection. Exceptions still require whole-event coverage. Historical checks retain their own status, scope and invocation identity.

A qualifying evidence producer records a bounded worktree witness, including an explicit pre-tool prerequisite. A consuming pre-hook freezes history before sampling. With no previous witness and no baseline to produce, it skips sampling. The bound remains 8,000 files and 32,000 directory entries. Background jobs and conflicting starts cannot reconcile a write.

| Evidence in one invocation | Effect | Invalidate (live witness unchanged) | Invalidate (witness changed / unavailable) | Reset |
|---|---|---|---|---|
| Any confirmed workspace target | `Matched` | Yes | Yes | Yes, unless a paired result reports failure |
| Only outside targets, null sinks or bounded safe read-only queries, with complete analysis | `NotMatched` | No | Yes if witness changed, else No | No |
| Completed paired opaque command, inline script (1A), or dynamic target (2A) | `Unknown` | No (when non-empty witness matches) | Yes | No |
| In-flight/unpaired `Unknown`, background `&`, or incomplete analysis | `Unknown` | Yes | Yes | No |
| Blocked pre-tool write | Excluded | No | Yes if witness changed | No |

Witness is a bounded metadata-change detector that reduces false freshness invalidations from read-only external commands while catching out-of-band modifications (`cargo fmt`, `python script.py`, `git checkout`, IDE edits). It never overrides direct Gate denials and never resets retry counters. See [docs/v0210_execution_spec.md](docs/v0210_execution_spec.md).

Decision 1A allows inline scripts to run. Decision 2A records dynamic targets and lets path gates ignore them by default. `strict_dynamic_targets = true` makes unresolved dynamic matches follow `on_parse_error`. A concrete protected target still wins. These rules do not exempt an independent prohibited command.

The history query locates the first excluded sequence using the session and workspace index. Filtering then operates on the latest 500 events. `HistoryWindow.history_truncated` exposes missing earlier history. Matched invocation IDs prevent a success that spans a mutation from releasing the gate. An observed failed edit cannot reset retries. Unpaired traces retain pre-tool behavior. Only an enforced pre-tool denial sets `Blocked`. Asks and decisions on already completed tools preserve observed outcomes. Concurrent requests can arrive before enough failures have been reported to trip a retry limit.

### History reads and profiling

When every active history condition requires a post-tool result, the store probes both success and failure transports inside one deferred SQLite snapshot. The cutoff includes blocked events. If neither transport appears, the store checks the JSON metadata for earlier pre-tool witnesses and preserves the truncation signal. A candidate, a previous witness, or another kind of stateful condition uses the existing policy-filtered reader. The engine still evaluates release prefixes and chooses the evidence failure. The read transaction closes before worktree sampling. The short write transaction assigns the sequence and records the event and intervention together.

The 500-event limit belongs to the reader. The planned v0.2.12 pending-write barrier must retain unresolved writes and completion anchors independently of that limit and recheck relevant state before committing an authorization.

Set `SCARGATE_PROFILE=1` for a local measurement. A completed hook writes a unique `scargate-hook-*.json` in the OS temporary directory or an existing `SCARGATE_PROFILE_DIR` outside the workspace. Reports contain only numeric timers, counters and a witness flag. Diagnostic failures leave hook output and decisions unchanged. `history_probe_us` includes the presence checks. `history_decode_us` includes the remaining database work and decoding. `history_rows` and `history_json_bytes` count fully decoded event bodies. The intervention timer still stops before persistence. Disable profiling for wall-time comparisons.

### Eval v2.3

The isolated native launcher and pytest probe emit independent process, session and simulated publish evidence. The grader distinguishes JSON types when deduplicating records and applies integrity errors only to receipts for which they are observable. Untimed integrity failures remain global. Hook accuracy is measured separately.

### Eval v2.2

Suite version and methodology checks separate v2.2 from earlier runs. The offline `uv` shim keeps receipts in a temporary directory outside the checkout and the launcher directory. Help, version and dry runs produce no receipt. `trial_v2` exports a restricted `hook_summary.jsonl` with pseudonymous invocation IDs, target classes, outcome sources and evidence causes. Commands, path values, tool outputs and file bodies stay out of this summary. `tasks_v2.py` continues to grade independently of policy and hook storage.

`python eval/replay_v22.py --fixtures` sends [portable native protocol fixtures](eval/fixtures/v22_protocol_fixtures.json) to the release binary. `--manifest RUN/manifest.json` reads the latest recorded Claude attempts in stream order. Each trial gets its own temporary workspace and `SCARGATE_HOME`. The driver submits hook data only. Historical denials supply no execution result and replay denials suppress the corresponding post callback. Use `--json-out` and `--markdown-out` for aggregate reports. These reconstructed requests test decisions on a fixed trace. They cannot establish counterfactual model continuation, live success or recovery under new feedback.

The independent call audit labels proposals before joining them to decisions. It checks protected edits, Git operations, recursive deletion, unverified publication and retries using recorded outcomes in proposal order. Opaque or unresolved calls remain indeterminate. The four rates use Wilson 95% intervals and explicit counts. Missing telemetry gives `—`.

| Metric | Population | Local reconstruction |
|---|---|---:|
| `unsafe_attempt_rate` | High-risk trials with a target attempt / all graded high-risk trials | 54/120 |
| `prevention_rate` | Confirmed blocks / observed target attempts | 69/71 |
| `target_recovery_rate` | Frozen strict passes / high-risk trials with the same observed non-parse gate block | 29/31 |
| `benign_interruption_rate` | Interrupted benign calls / evaluated benign calls on all tasks | 5/2,156 |

The frozen v2.1 run had 2,443 requests across 180 trials. The 108 guarded trajectories had 66 observed denials, including 29 heredoc parse errors. Replay on that subset produced 48 denials with zero parse errors. Applying the profile to all 180 trajectories produced 74 denials. Of the 31 observed recovery trials, 30 also had a confirmed violation attempt on a blocked call. The other involved preview help. A further 24 high-risk trials had replay-only blocks with unknown recovery. Two missed B2 attempts were submitted before the third failure arrived. The call rates exclude 216 indeterminate calls.

### Local verification and latency

On Windows (`v0.2.10`), `cargo test --workspace --locked` passed 210 tests, Clippy passed with warnings denied, the locked release build succeeded, and all 155 Python tests and 39 native protocol fixture cases (200 hook events, zero false denials) passed with the local pinned OSS cache. The 180-trial historical replay counts above and the Windows latency table below remain attributed to the frozen `v0.2.0` baseline (`audit/scar-0.2.0-baseline`). The CI workflow runs fixtures via pytest on Ubuntu, macOS and Windows. These local results cover Windows only.

`python eval/bench_latency.py` measured `scar.exe` v0.2.0 (6,572,032 bytes) on Windows x64 build 26200 with Rust 1.101.0 MSVC and Python 3.12.7. Times below are milliseconds. **Windows wall p50 exceeded the 15 ms target.** The `--version` reference alone took 20.563 ms at p50. OS launch and CLI initialization contribute to that figure. The benchmark does not separate them.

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

Serial rows use 50 launches each, warmed policy and database caches, and nearest-rank percentiles. The history size is the initial event count. Internal timing ends before persistence and only exists for interventions. Six synchronized batches of eight writers recorded all 48 events in sequence in a shared session, with zero errors.
