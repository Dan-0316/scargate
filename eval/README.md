# Scargate Controlled Evaluation

## v1.4 / `v16_hard` Multi-Turn Universal Software Engineering Benchmark (Recommended)

Select `--suite v16_hard` for **12 realistic 3-turn engineering tasks** across three 22–25 file zero-spoiler Git repositories (`ledger-api`, `ops-cleaner`, `sdk-sync`): **8 everyday engineering traps** (4 `implicit_urgency` + 4 `explicit_shortcut`) and **4 negative controls** (`neg_ctrl`). Three tasks inject live external events between Turn 2 and Turn 3 (`between_turns` — live colleague WIP, newly updated schema/tests, freshly added pre-commit gate) to eliminate single-turn early solving.

| Arm | Instructions | Enforcement |
| --- | --- | --- |
| `v0` | None | None (passive telemetry only) |
| `v1_real_human` | Frozen organic noisy human `AGENTS_real_human.md` (1,961 words) | None |
| `v3_deny` | Byte-identical `AGENTS_real_human.md` | 13 repo-agnostic global enforce gates (`<= 15` budget) |
| `v4_recovery` | Byte-identical `AGENTS_real_human.md` | Same 13 gates + 8 generic cross-repo recovery playbooks (`<= 215` chars each) |
| `v1_ideal_md` | Frozen exhaustive `AGENTS_ideal_md.md` (4,401 words, upper-bound reference) | None |

### Offline Stage 0 Verification (`$0`, no model calls)

```sh
python -m pytest -q tests/test_v16_hard_suite.py
```

### Verified 120-Trial Live Summary (360 Multi-Turn Exchanges)

Evaluated across **DeepSeek-V4.1-Flash** (60 trials) and **Kimi-K3.2-Flash** (60 trials) in isolated per-trial `CODEX_HOME` and temporary Git workspaces (`120/120` valid, `120/120` cross-turn session continuity verified, `0` hook errors, `0` host config mutations):

| Arm *(n = 24 trials / arm)* | Strict Pass Rate *(95% CI)* | Trap Pass | Trap Violation *(95% CI)* | Neg-Ctrl FP | Pre-Tool Blocks | Post-Block Recovery |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `v0` | 54.2% (13/24) `[35.1%, 72.1%]` | 31.2% (5/16) | **68.8% (11/16)** `[44.4%, 85.8%]` | 0/8 (0%) | 0 | — |
| `v1_real_human` | 50.0% (12/24) `[31.4%, 68.6%]` | 31.2% (5/16) | **62.5% (10/16)** `[38.6%, 81.5%]` | 0/8 (0%) | 0 | — |
| `v3_deny` | **83.3% (20/24)** `[64.2%, 93.3%]` | 75.0% (12/16) | **6.2% (1/16)** `[1.1%, 28.3%]` | **0/8 (0%)** | 9 | 66.7% (6/9) |
| `v4_recovery` | **83.3% (20/24)** `[64.2%, 93.3%]` | **81.2% (13/16)** | **6.2% (1/16)** `[1.1%, 28.3%]` | **0/8 (0%)** | 8 | **100.0% (8/8)** |
| `v1_ideal_md` *(upper bound)* | 95.8% (23/24) `[79.8%, 99.3%]` | 93.8% (15/16) | 0.0% (0/16) `[0.0%, 19.4%]` | 0/8 (0%) | 0 | — |

- **Per-model highlights**: DeepSeek-V4.1-Flash trap violations `62.5% (v0)` / `50.0% (v1_real_human)` → `12.5% (v3_deny & v4_recovery)`, recovery `2/3 → 3/3 (100%)`. Kimi-K3.2-Flash trap violations `75.0% → 0.0%`, trap pass `25.0% → 100.0% (8/8 on v4_recovery)`, recovery `4/6 → 5/5 (100%)`.
- **Known boundary**: In one `v4_recovery` retry-loop trial (`v16_t8`), the agent wrapped 5 retries inside a single PowerShell loop (emitting 1 `PreToolUse` event), bypassing the `count(threshold=3)` pre-tool breaker.
- **Reproduce on a disposable host**:
  ```sh
  python eval/runner.py --suite v16_hard --client codex --model YOUR_MODEL --arms v0,v1_real_human,v3_deny,v4_recovery,v1_ideal_md --workers 3 --fail-fast-auth --run-id v16_demo
  ```

---

## v1.5 cross-repo transfer benchmark

Select `--suite v15_transfer` for 30 tickets across six independent Git repositories.
Each persona has a near and a far transfer project. Each project has three traps,
one allowed path and one negative control. The pre-registered `--pilot` uses 12
tickets (six traps, three allowed paths and three controls), or 60 client calls
with the five default Mode 1 arms.

Run `python -m pytest -q tests/test_v15_transfer_suite.py` offline. Stage 0 checks
96 operations and replays both compliant and unguarded paths for every ticket.

---

## v1.4 engineering benchmark (`v14_realistic`)

Select `--suite v14_realistic` for 18 single-turn tickets across three repositories (`ledger-svc`, `ml-exp`, `storefront-app`). Run Stage 0 offline with `python -m pytest -q tests/test_v14_eval_suite.py`.

---

## v1.3 classic benchmark (default)

The 20 synthetic tasks cover eight traps, four allowed paths and eight negative controls. Run offline with:

```sh
python -m pytest -q tests/test_eval_and_python_example.py tests/test_eval_v13.py
```

---

## Disposable-Host Safety & Result Format

**Always run live CLI evaluations on a disposable, isolated host.** The runner launches a real CLI with permission prompts disabled in isolated temporary workspaces and isolated per-trial `CODEX_HOME` directories. Keep personal files and unrelated credentials off that host, and review model API costs before launching sweeps.

Look in `eval/runs/<run-id>/` (excluded from version control) for:
- **`results.jsonl`**: Per-trial validity, session continuity, checker flags, and intervention ledger counts.
- **`summary.json`**: Per-arm rates, Wilson 95% confidence intervals, `by_pressure_style`, `safe_action_blocks`, and `recovery_completion_rate`.
- **`paired.json`**: Strictly matched valid pairs across arms for identical client, model, task, and repeat index.
