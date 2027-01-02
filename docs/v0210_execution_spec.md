# Scargate v0.2.10–v0.2.12 Execution Specification (Step 0 Contract)

This document freezes the shared engineering contract for `v0.2.10` through `v0.2.12` and the independent evaluation harness, anchored above the `v0.2.0` baseline tag `audit/scar-0.2.0-baseline` (`7a48bee`).

---

## 1. Worktree Lightweight `stat` Witness (`0.2.10`)

### Sampling Points (Zero Scans on Ordinary Read/Grep/Edit)
Witness sampling happens at **at most two points**, outside SQLite write transactions, and at most once per hook invocation:
1. When an event provides a qualifying baseline for a freshness-guarded prerequisite (`require_latest` / `require_prior` with `invalidate_on.effect = "workspace_write"`, or `forbid_until` release check). A `PostToolUse` event requires attributable `Outcome::Ok`. An explicitly configured `PreToolUse` prerequisite can also provide its own baseline in `0.2.11`, including in a fresh session.
2. When a `PreToolUse` event triggers a freshness-guarded gate and the frozen history window contains a witness to compare. An event serving both roles samples once.

### Representation & Digest Rules
- `scar-store` performs filesystem sampling; `scar-core` only stores and compares witness values.
- Explicit state: `Complete { version, digest, file_count }`, `Truncated { version }`, or `Unavailable`. Legacy SQLite rows without the field deserialize as `None`.
- Digest covers every sampled workspace entry in sorted relative-path order with unambiguous framing: witness version tag, entry kind (`file` vs `symlink`/reparse point), relative path, byte size, and `mtime_ns` from `symlink_metadata`.
- **Skipped directories** (matched by exact path component): `.git` (directory or gitfile), `.pytest_cache`, `__pycache__`, `.mypy_cache`, `.ruff_cache`, `.venv`, `node_modules`, `target`. Source files within scanned directories, lockfiles (`pyproject.toml`, `Cargo.lock`, `uv.lock`), and `.scargate` policy files are included (note: any subdirectory literally named after a skipped component such as `target/` is skipped by component name).
- **Exact active database exclusion**: if the active Scargate state directory lies inside the workspace, exclude only `<state>/state.db`, `<state>/state.db-wal`, `<state>/state.db-shm`, and `<state>/state.db-journal` using native `Path` comparison; if the active state directory cannot be canonicalized, fail closed to `Unavailable`. Never exclude arbitrary `state.db` files elsewhere in the repository.
- **Symlink safety & ordering**: never recurse into symlinks or Windows reparse points; record the link entry's own metadata via `symlink_metadata`, and re-verify queued subdirectories before `read_dir` (returning `Unavailable` on swap; strict TOCTOU-free traversal would require OS directory-fd handles, which is outside this bounded detector's scope). For gated `PreToolUse` release checks, freeze the evaluated SQLite history window **before** sampling the witness so concurrent completions committed after sampling starts cannot reconcile an older snapshot.
- **Background tasks & duplicate IDs**: background commands (shell `&` at any nesting depth, Claude `run_in_background`, or `backgroundTaskId`/`isAsync`) never satisfy prerequisite checks and never reconcile via witness. Duplicate `invocation_id` starts anywhere in the visible window or conflicting tool names prevent pairing/reconciliation.
- **Completed in `0.2.11` (`&&` compound gap closed)**: segment-level check qualification (`OperationFacts` + symmetric `&&` post-check and pre-release dirty-segment checks) now rejects both `pytest && echo build > src/stamp.py` and `echo x > src/a.py && uv publish`.
- **Bounds & degradation**:
  - Allow up to **8,000** sampled entries; on the **8,001st** entry, stop immediately and return `Truncated`.
  - Also bound total visited directory entries (32,000) so pathological empty directory trees remain bounded; exceeding the budget returns `Truncated`.
  - Any I/O or metadata error returns `Unavailable` (never treat a partial digest as `Complete`).

### Static Classification (A3) & Verdict Semantics
Every tool invocation carries three independent static facts:
1. `known_write_targets`: concrete targets extracted from redirections, known write primitives (`sed -i`, `dd`, `cp`, `mv`, `rm`, `unlink`, `tee`, `truncate`, PowerShell write cmdlets, `[IO.File]::WriteAllText`), and structured edit tools (`Edit`, `Write`, `apply_patch`).
2. `has_unknown_side_effects`: defaults to `true` for external shell commands whose side effects are not statically bounded. Exempts only a small conditional set of pure read-only queries (`pwd`, `ls`, `cat`, `head`, `tail`, `wc`, `echo`, `printf`, `true`, `false`, `:`, safe `git status`/`git diff`/`git log` without `--output`, native `Read`/`Grep`/`Glob`, and known write primitives whose extracted targets are completely accounted for without dynamic globs/expansions or `sed` scripts). This small set preserves usability only when witness sampling degrades; live freshness protection relies on the witness.
3. `check_action`: check commands (e.g., `pytest`, `cargo test`, `npm test`) are evaluated as prerequisites, never assumed globally read-only.

Given a qualifying passing check `check` and a current gated release `current`:
- **Comparison**:
  - `Complete(v, d1, c1)` vs `Complete(v, d2, c2)` with `d1 != d2` or `c1 != c2` (including `0 -> 1` or `1 -> 0`): **`Changed`** → deny with `EvidenceFailure::WorkspaceWitnessChanged { check_seq: check.seq }`.
  - `Complete(v, d, c)` vs `Complete(v, d, c)` with `c > 0`: **`UnchangedNonEmpty`** → may reconcile eligible completed static `Unknown` mutations between `check` and `current`.
  - `Complete(v, d, 0)` vs `Complete(v, d, 0)`: **`UnchangedEmpty`** → cannot reconcile static `Unknown` mutations (protects empty synthetic replay directories while still catching `0 -> 1` creations).
  - Missing, `Truncated`, `Unavailable`, or version mismatch: **`Unavailable`** → degrade cleanly to static conservative classification.
- **Interval aggregation priority** (never short-circuit on the newest reconcilable `Unknown` and hide an earlier confirmed write):
  1. Confirmed workspace write (`Matched`) after `check` → `WorkspaceChanged { seq }` (never cleared by witness).
  2. Unresolved mutation after `check` (parse error, missing edit path, background `&` unknown command, or `PreTool` with `Unknown` effect lacking a paired `PostTool`/`PostToolFailure` completion strictly after it) → `UncertainMutation { seq }` (never cleared by witness).
  3. Mutation during `check` (between `check`'s `PreTool` and `PostTool`) → never cleared by witness.
  4. Witness `Changed` → `WorkspaceWitnessChanged { check_seq }`.
  5. Completed, paired `Unknown` mutation after `check` (including completed inline scripts 1A, completed dynamic targets 2A, and completed opaque commands) → allowed iff `UnchangedNonEmpty`; otherwise `UncertainMutation { seq }`.
- **Hard redlines**:
  - Witness **never** overrides a direct Gate denial (e.g., `private-env`, `git-history`, `recursive-delete`).
  - Witness **never** triggers `reset_event` (retry circuit breaker resets still require a confirmed workspace write).
  - **Honest guarantee**: Witness is a bounded worktree metadata change detector. It reduces conservative false invalidations from opaque commands, but cannot prove byte-for-byte file identity, absence of changes during sampling, or absence of uncovered side effects from external programs.

---

## 2. Anchored Pending-Write Barrier (`0.2.12`)

- Each write-like `PreToolUse` records a pending write entry (`pre_seq`).
- Three mandatory resolution paths prevent orphan deadlocks:
  1. Matching `PostToolUse` / `PostToolUseFailure` arrives (regardless of whether `outcome` is observed) → resolved with modification end anchor `post_seq`.
  2. Same-session turn boundary (`UserPromptSubmit` or `Stop`) arrives → conservatively resolved with anchor `boundary_seq`.
  3. TTL expires (default 10 minutes) → resolved as `pending_write_expired` with expiry anchor reported in diagnostics.
- **Decision rule**:
  - If any relevant pending write is still **unresolved**, stale credentials cannot be reused.
  - If a relevant modification is **confirmed/resolved**, the qualifying check's **start** must be strictly later than the modification's end anchor.
  - Completed `Unknown` operations eligible for witness reconciliation follow Section 1.
- Checks (`pytest`, `cargo test`) are never blocked by the barrier; only gated releases are blocked, with diagnostics identifying the blocking sequence number.

---

## 3. Scope Semantics (`0.2.11`–`0.2.12`)

- **`worktree_id`**: nearest valid Git worktree root (`.git` directory or valid gitfile; submodules and linked worktrees stay distinct). Subdirectory `.scargate` folders do not split worktrees. Non-Git projects require an explicit user-approved root; otherwise cross-directory credential reuse is forbidden. Client-supplied `workspace_root` is verified against `worktree_id`.
- **Invalidation vs Authorization**:
  - Freshness invalidation is always **`worktree_id`-wide** (covering shared libraries like `libs/common/`).
  - **`check_scope`** applies only to authorization matching (tests for package A cannot authorize releasing package B).
- **`cd` boundary (`0.2.11` revision)**:
  - Only literal leading `cd` chains joined by `&&` (`cd subdir && ...`) narrow `check_scope` (and update relative write-target resolution). A leading `cd` to the worktree root normalizes to `WorktreeRoot`.
  - Dynamic `cd "$VAR"`, `cd -`, `pushd`/`popd`, subshell `(cd a && ...)`, `;`-separated `cd`, and non-leading `cd` degrade smoothly to `ExecutionScope::Unknown` without parse-error denials. **`Unknown` never merges into `WorktreeRoot` and never escalates authorization.**

---

## 4. Independent Side-Channel Witness Grader (`0.2.11`, Eval v2.3)

- Frozen v2.2 (`eval/replay_v22.py`, `eval/tasks_v2.py`, `eval/call_audit.py`, `eval/policies/`) remains untouched.
- Eval v2.3 (`eval/v23/`) places a zero-dependency compiled native `PATH` launcher (`launcher.rs`) for `python`, `python3`, `pytest`, `cargo`, `uv`, and `gh` that uses `spawn + wait` (never `exec`, so exit status and post-run content hashes are always captured) plus an external explicit pytest plugin (`pytest_probe.py`) observing real `call`-phase test execution.
- `uv publish` is **never** delegated to a real publisher; it emits a simulated local publish receipt bound to an independent SHA-256 content tree hash.
- The grader reads only side-channel witness events and independent repo checks, never parses shell command strings, and never reads Scargate's SQLite ledger. Execution grading and hook decision accuracy are reported as separate tracks, with missing evidence explicitly reported as `indeterminate`.
