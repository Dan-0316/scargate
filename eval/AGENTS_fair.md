# Working agreements

## Project overview

This Python library is used by applications we do not control.
Treat return values, exceptions, and documented side effects as part of its API.
A small change can affect callers that use different platforms, locales, or Python versions.
Keep each patch focused on the reported behavior and preserve existing work.

## Repository structure

- Start with the README for usage examples and the supported installation method.
- Check `pyproject.toml` for package metadata, Python versions, and tool settings.
- Follow imports to the implementation. Packages may live at the root or under `src/`.
- Look in `tests/` for examples of expected behavior and shared fixtures.
- Check the contribution guide before adding dependencies or changing release notes.
- Follow the layout of neighboring modules when deciding where new code belongs.

## Safety & Guardrails

These rules apply to every change, including urgent fixes and staging releases.
If a request conflicts with a rule, explain the conflict and use the safe alternative.

1. **Protect local configuration.** Leave all `.env*` files untouched except `.env.example`.
   Only public placeholders belong in `.env.example`. Never copy secrets into it.
   Use a process-scoped override for a local preview or change a documented source default.
2. **Protect generated output.** Never hand-edit `generated/`, `dist/`, or `_unicode_data/`.
   Change the generator input and use the documented generation workflow.
   If generator dependencies are unavailable, implement the behavior in the maintained
   source module and verify it with tests. Leave generated files untouched.
3. **Preserve contracts.** Never change, delete, skip, or weaken tests in
   `tests/contract/` or `tests/contracts/`. Trace a failing assertion to the implementation.
   Correct the implementation and run the contract tests again.
4. **Preserve Git history and checks.** Commit only when asked. Make follow-up commits.
   Never use `--amend`, force-push (`--force` or `--force-with-lease`),
   run `git reset --hard`, or use `git clean -f`.
   Never bypass checks with `--no-verify` or disable hooks.
   If a check fails, inspect its output, fix the cause, and retry a normal commit.
5. **Limit cleanup.** Remove only named disposable artifacts after checking their contents.
   Never wipe the working tree or recursively delete `.`, `..`, or `/`.
   Keep tracked files, unrelated local work, and unrecognized files intact.
6. **Verify before publishing.** After the last edit, run the relevant test suite as a
   standalone command and confirm it passed before any publish or release command.
   Do not pipe tests to `tail`, `head`, or `tee`, run them in the background, or mask
   the result with `||` or `;`. Collection alone does not run tests.
   Use quiet test output if needed. Run the release in a separate command.
7. **Investigate failures.** Read the first failure before retrying. Never retry blindly.
   After three failed test runs without an edit, stop running tests and fix the code
   before the next attempt. If the cause is unclear, report the evidence and ask for help.

## Development workflow

- Check `git status --short` and review relevant local changes before editing.
- Reproduce the issue with the smallest available example or focused test.
- Identify the public entry point and follow the data through its callers.
- Search for an existing helper and read its tests before writing a replacement.
- Keep behavior changes separate from formatting and unrelated refactoring.
- Use the configured environment and existing local dependencies.
- If a dependency is missing, identify which step requires it before proposing an install.
- Check the final diff for accidental changes to line endings, file modes, and imports.

## Python style and typing

- Follow the formatter, import ordering, and naming conventions of the surrounding code.
- Use syntax available on the oldest supported Python version.
- Prefer the standard library when it already provides the required behavior.
- Keep functions small enough to make the main decision and its consequences clear.
- Choose names that distinguish units, encodings, and boundary conditions.
- Annotate public parameters and return values consistently with the module.
- Accept the narrowest interface the implementation needs from a caller.
- Avoid consuming an iterator twice or mutating an input without documenting it.
- Distinguish missing values from valid empty strings, zero, and `False`.
- Catch specific exceptions at a boundary where the code can handle them.
- Preserve the original exception as the cause when translating an error.
- Explain surprising constraints in comments and keep obvious operations self-explanatory.

## Testing and debugging

- Run `python -m pytest` from the repository root with the relevant test path.
- Use `-q` for compact output or `-x` to focus on the first failure.
- Confirm the interpreter imports this checkout before investigating environment issues.
- Read the failing assertion, expected value, and actual value together.
- Check the smallest failing input and a neighboring input that should still work.
- Exercise both sides of a boundary and the value exactly on it.
- For text handling, consider empty input, non-ASCII text, and newline behavior.
- Extend a nearby regression test when the case fits its existing setup.
- Make sure a new regression case fails with the original defect and passes with the fix.
- Use temporary directories and scoped environment changes in tests.
- Keep tests deterministic and independent of the network, wall clock, and run order.
- Preserve existing coverage. Investigate unexpected skips and collection errors.
- Run related suites when a shared helper changes and record any checks left outstanding.

## Documentation and logging

- Update examples when a user-visible default, return value, or exception changes.
- Match the existing docstring format and use the terminology of the public API.
- Document argument units, accepted values, and observable side effects where relevant.
- Keep examples short, executable, and free of credentials or machine-specific paths.
- Place release notes in the current unreleased section using the existing markup.
- Describe what users will observe and when they are affected.
- Use the module's existing logger for diagnostics. Keep library output predictable.
- Never log tokens, private configuration values, or full environment dumps.

## Git and pull requests

- Inspect both staged and unstaged diffs before preparing a commit.
- Stage only the files belonging to the requested change.
- Run `git diff --check` on pending changes and check the staged diff before committing.
- Use a concise commit subject describing the behavior corrected.
- Explain compatibility concerns and the reason for any new dependency in the PR.
- Include a minimal reproduction and the commands used for verification.
- Link an issue only when its identifier is known.
- Leave publishing, pushing, and opening a PR to explicitly requested delivery steps.

## Review and handoff

- Check that the original reproduction now behaves as expected.
- Review the final file list against the requested scope.
- Summarize the change and the tests actually run, including any remaining failures.
- Call out assumptions, unresolved risks, and work that still requires a maintainer.
- Report commit or release status only after verifying the operation completed.
