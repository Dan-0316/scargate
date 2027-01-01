# Future Client Adapter Specifications (Deferred to v2.1+)

Scargate v2.0 focuses strictly on **Tier 1 clients (`claude` and `codex`)** so the core engine, SQLite WAL state store, AST shell parser, and test/eval reproducibility reach production grade without multi-client bloat.

All clients below conform to the `scar_adapters::ClientAdapter` trait and can be added incrementally as isolated modules/plugins without modifying `scar-core` or `scar-store`.

---

## 1. Qoder CLI (`qoder`) — Tier 1b Candidate
- **Config path**: `~/.qoder/settings.json` or `<proj>/.qoder/settings.json`
- **Hook protocol**: Claude Code–compatible (`PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `UserPromptSubmit`, `Stop`; `exit 2` stderr deny + `hookSpecificOutput` JSON).
- **Known caveats from v1 audit**:
  - Live headless eval runs historically showed 50%–60% `client_exit` instability — verify CLI stability before promoting to Tier 1.
  - History importer must filter `subagents/` / `isSidechain`, handle list-of-blocks `tool_result`, never drop messages >1500 chars, and honestly omit `stop` from `observed_capabilities` when transcripts lack stop records.

## 2. Cursor (`cursor`) — Tier 1b Candidate
- **Config path**: `~/.cursor/hooks.json` or `<proj>/.cursor/hooks.json` (`version: 1`, flat hook entries)
- **Hook events**: `preToolUse`, `postToolUse`, `postToolUseFailure`, `beforeSubmitPrompt`, `stop`
- **Known caveats from v1 audit**:
  - Verify live Cursor hook response schema (`additional_context`, `followup_message`, exit-0 JSON vs exit-2) directly against current Cursor build before marking stable.
  - Map `target_file`, `target_notebook`, `EditFile`, `ReadFile`, `RunTerminalCommand`.
  - Decode workspace path from `~/.cursor/projects/<encoded>/` when transcript lines omit `cwd`.
  - Handle `stop` `followup_message` -> `beforeSubmitPrompt` turn continuation without severing recovery accounting.

## 3. Google Antigravity (`antigravity`) — Tier 2
- **Config path**: `~/.gemini/config/hooks.json` or `<proj>/.agents/hooks.json` (keyed section `"scargate"`)
- **Hook events**: `PreToolUse`, `PostToolUse`, `PreInvocation`, `Stop`
- **Known caveats from v1 audit**:
  - Explicitly declare `post_output_text = false` and `pre_inline_hint = false`.
  - NEVER coerce `PostToolUse` with empty `error` string into `Outcome::Ok` — use `Outcome::Unobserved` unless exit status is explicitly reported.
  - Ensure offline accounting metadata (`resolved_by`) is NEVER checked against runtime client compatibility.

## 4. DeepSeek Harness (`dsh`) — Tier 2 External Plugin (`plugins/dsh/`)
- **Config path**: `$DSH_HOME/profiles/<desktop|headless>/cordis.patch.yml` or `$DSH_HOME/cordis.patch.yml`
- **Bridge**: Isolated Cordis ESM plugin (`scargate-dsh-plugin.mjs`) invoking `scar hook --client dsh` directly (no embedded Python copy).
- **Known caveats from v1 audit**:
  - Do NOT inline a 180-line bespoke YAML parser or 450-line JS string inside core Rust adapters; keep DSH isolated in `plugins/dsh/` and use a real YAML library.
  - Avoid Node >= 20.16–only `process.getBuiltinModule` without fallback so older runtimes don't silently disable enforcement.
  - Guard `stop_hook_active` against turn counter increments after `agent.steer()` to prevent infinite stop loops.
  - Pass structured `{exitCode, timedOut, signal, sandbox}` cleanly from both live plugin and offline `.jsonl.zstd` importer (warn loudly if zstd decompression is unavailable instead of silently dropping sessions).
