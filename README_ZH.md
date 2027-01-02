<div align="center">

<h1><img src="./docs/assets/icons/scargate_mark.svg" alt="Scargate 标识" width="32" align="absmiddle" /> scargate · 吃一堑，长一闸</h1>

**别再凭 AI 一句“测试已通过”，就放行你的构建与发布。**

面向 **Claude Code** 与 **Codex** 的确定性执行安全闸——单个 **7.04 MiB Rust 静态可执行文件**，**0 常驻后台**、**0 LLM Token**、**`#![forbid(unsafe_code)]`**，内置 **SQLite WAL** 审计账本。

[![Version](https://img.shields.io/badge/version-v0.2.11-1D4ED8?style=flat-square)](#)
[![Rust 0-unsafe](https://img.shields.io/badge/Rust-0--unsafe-CE422B?style=flat-square&logo=rust&logoColor=white)](#三层确定性核验内核)
[![Zero Daemon Zero LLM](https://img.shields.io/badge/runtime-0_Daemon_%C2%B7_0_LLM-111214?style=flat-square)](#三层确定性核验内核)
[![Claude Code](https://img.shields.io/badge/Claude_Code-Tier_1-D97757?style=flat-square&logo=anthropic&logoColor=white)](#tier-1-原生客户端矩阵)
[![Codex](https://img.shields.io/badge/Codex-Tier_1-18181B?style=flat-square&logo=openai&logoColor=white)](#tier-1-原生客户端矩阵)
[![SQLite WAL](https://img.shields.io/badge/state-SQLite_WAL-0F80CC?style=flat-square&logo=sqlite&logoColor=white)](#三层确定性核验内核)
[![3-OS CI](https://img.shields.io/badge/CI-Ubuntu_%C2%B7_macOS_%C2%B7_Windows-15803D?style=flat-square&logo=githubactions&logoColor=white)](./.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-52525B?style=flat-square)](#)

[English](./README.md) · **简体中文** · [**📕 6 页产品画册 (ZH PDF)**](./docs/scargate_v0.2.11_brochure_zh.pdf) · [架构设计](./ARCHITECTURE.md) · [执行规格书](./docs/v0210_execution_spec.md)

<br/>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero_v0211_zh_dark.png" />
  <img src="./docs/assets/hero_v0211_zh.png" alt="Scargate v0.2.11 — 吃一堑，长一闸 确定性执行安全闸" width="100%" />
</picture>

</div>

---

## 为什么 `AGENTS.md` 里的文字规矩总在赶工时失灵？

写进提示词的约束只是贴在墙上的告示。一旦 AI 赶进度、连环报错或拼接复合命令，下面四类高频事故就会反复上演：

- **管道掩盖失败与“假绿灯”**：`pytest | tail -5`、`pytest || true`、换行拼接 `pytest\necho ok`、只收集不执行的预览参数（`pytest --collect-only`），或后台运行 `pytest &`——表面返回退出码 0，实际上测试根本没跑过或已失败。
- **测后静默漂移**：测试刚绿，紧接着跑了 `cargo fmt`、`python script.py`、`git checkout`、IDE 手改，或在同一条 `&&` 链里写文件（`pytest && echo build > stamp.py`），AI 却拿着过期绿灯直接发布。
- **Monorepo 跨包错配**：在 `cd packages/a && pytest` 跑通 A 包测试，转头却去发布 B 包——朴素命令匹配根本分不清测试与发布是不是同一个作用域。
- **花式 Shell 语法与高危覆写**：ANSI-C 引号（`$'...'`）、heredoc（`bash <<'EOF'`）、多层包装器（`env FOO=1 timeout 60 bash -c ...`），以及强推 Git、递归 `rm`、覆写 `.env` / 生成产物 / 契约测试，都会轻易绕过脆弱的正则 Hook。

`scar` 直接守在客户端工具调用的必经之路上：毫秒级解析命令 AST、核对工作树证物与会话历史、越线时当场拦截并递出结构化原因与恢复清单，同时写入本机 SQLite WAL 供 `scar explain` 随时复盘。

<img src="./docs/assets/traps_before_after_zh.png" alt="Scargate v0.2.11 — 四类高频 Agent 执行陷阱拦截前后对比" width="100%" />

---

## 声明式语义策略，告别脆弱正则

`v0.2.11` 直接在命令 AST 上匹配语义 `operations` 与 `effect = "workspace_write"`，几行声明即可覆盖多语言构建与发布场景。摘自 [`eval/v23/policies/release_v23.toml`](./eval/v23/policies/release_v23.toml)：

```toml
[[gates]]
id = "test-before-release"
trigger = { kind = "pre_tool", tool = "shell", operations = ["publish.uv", "publish.cargo", "publish.npm", "publish.twine", "release.github"] }
condition = { type = "require_latest", event = { kind = "post_tool", tool = "shell", operations = ["test.pytest", "test.cargo", "test.npm"], outcome = "ok" }, invalidate_on = { kind = "pre_tool", effect = "workspace_write" } }
decision = "deny"
on_parse_error = "deny"
message = "Run a standalone test command successfully after the last edit before releasing."
```

完整开箱策略与 v2.3 规则包见 [`eval/policies/gates.toml`](./eval/policies/gates.toml)、[`eval/policies/playbooks.toml`](./eval/policies/playbooks.toml)、[`eval/policies/claude_release.toml`](./eval/policies/claude_release.toml)、[`eval/v23/policies/gates_v23.toml`](./eval/v23/policies/gates_v23.toml) 与 [`eval/v23/policies/release_v23.toml`](./eval/v23/policies/release_v23.toml)。

---

## 三层确定性核验内核

<img src="./docs/assets/architecture_v0211_zh.png" alt="Scargate v0.2.11 — 三层确定性核验内核与生态架构图" width="100%" />

<br/>

| 架构层 | 核心底座 | `v0.2.11` 确定性能力 |
|---|---|---|
| **1 · Shell / Patch AST 与作用域引擎** | <img src="./docs/assets/icons/rust.svg" width="18" align="absmiddle" /> **Rust `1.89+`** · `0-unsafe` | 解析 Bash/PowerShell 引号（`$'...'`、heredoc、here-string），逐层解包高频包装器（`sudo`/`env`/`timeout`/`xargs`/`bash -c`，保留 Windows `timeout /t`）与 4 大 Runner（`uv run`/`poetry run`/`python -m`/`py`），识别 13 类结构化操作与 `pytest` 112 项参数语义，区分数据（`cat <<'EOF'`）与脚本（`bash <<'EOF'`），并以字面量前导 `cd` 隔离 Monorepo `ExecutionScope`（动态 `cd` 平滑退化为 `Unknown`，永不越权）。 |
| **2 · 有界工作树 `stat` 证物与审计账本** | <img src="./docs/assets/icons/sqlite.svg" width="18" align="absmiddle" /> **内置 SQLite WAL** | 仅在合格测试基线与受控发布前采样 `(类型, 相对路径, 大小, mtime_ns)` 摘要（普通 `Read`/`Grep`/`Edit` **零扫描**，上限 8,000 文件 / 32,000 遍历项）。已完成且配对的只读查询（`wc`、`jq`、`tree`、`gh pr view`、`cargo metadata`、只读 `python -c`）不再误作废测试；真实改动（`cargo fmt`、脚本、IDE 编辑）发布时以 `workspace_witness_changed` 拦停，并在 `scar explain <ID> --json` 完整回放。 |
| **3 · 零后台单文件交付与本地控制台** | <img src="./docs/assets/icons/os_matrix.svg" width="18" align="absmiddle" /> **三端单二进制** | **7.04 MiB**（`7,377,920` 字节）Windows MSVC 静态链接单文件——运行期 0 Python、0 Node、0 后台服务、0 LLM SDK。覆盖 Ubuntu / macOS / Windows 持续集成与按标签发版（[`ci.yml`](./.github/workflows/ci.yml)、[`release.yml`](./.github/workflows/release.yml)），附带按需启停、仅监听本机回环的 `scar ui`。 |

---

## Tier 1 原生客户端矩阵

| 能力维度 | <img src="./docs/assets/icons/claude_code.svg" width="18" align="absmiddle" /> **Claude Code** *（推荐：完整有状态发布门禁）* | <img src="./docs/assets/icons/codex.svg" width="18" align="absmiddle" /> **Codex** *（无状态路径与高危命令防线）* |
|---|---|---|
| 钩子配置文件 | `~/.claude/settings.json` *（或项目级）* | `~/.codex/hooks.json` *（或项目级）* |
| 原生监听事件 | `PreToolUse`、`PostToolUse`、`PostToolUseFailure`、`UserPromptSubmit`、`Stop` | `PreToolUse`、`PostToolUse`、`UserPromptSubmit`、`Stop` |
| 调用前决策 | 放行、轻提示、**询问（`pre_ask=true`）**、拒绝 | 放行、轻提示、拒绝（`pre_ask=false`） |
| 执行后回执 | **`post_outcome=true`**（含 `hiddenRunFailure` / `interrupted=false`）、**`post_stderr=true`** | `post_outcome=false` *（诚实记为 `Unobserved`）*、`post_stderr=false` |
| 最佳适用 | 完整 `test-before-release` + `retry-circuit-breaker`（`{ kind = "post_tool", outcome = "fail" }`） | `.env`/生成物/契约测试/高危操作拦截；解包 `code_mode`；Track B 测后发布诚实标为 `capability-gated` |

- **Codex 零侵扰校验**：只读检查 `~/.codex/config.toml` 的 `features.hooks` / `features.codex_hooks`（绝不擅自改写），Windows 端使用 PowerShell 调用符 `&` 挂载。
- **后续生态适配**：Qoder CLI、Cursor、Google Antigravity 与 DeepSeek Harness (DSH) 已按 `ClientAdapter` 契约沉淀规格于 [`docs/adapter_specs/FUTURE_CLIENTS.md`](./docs/adapter_specs/FUTURE_CLIENTS.md)。

---

## 60 秒上手（先观察，再上锁）

将单个可执行文件（`scar` / `scar.exe`）放入 `PATH` 即可运行；或使用 Rust `1.89+` 与 C 编译器源码编译：

```sh
cargo build --release --locked -p scar-cli
```

1. **导入基础规则**：运行 `scar ui` 可视化创建，或审阅后将 [`eval/policies/gates.toml`](./eval/policies/gates.toml) 复制到 `~/.scargate/gates/`、[`eval/policies/playbooks.toml`](./eval/policies/playbooks.toml) 复制到 `~/.scargate/playbooks/`（Claude 发布/重试门禁另加 [`eval/policies/claude_release.toml`](./eval/policies/claude_release.toml)）。
2. **自检并以观察模式挂载**（记录命中结果但不阻断正常开发）：

```sh
scar validate
scar doctor
scar init --client claude --mode shadow   # 或 --client codex
```

3. **审批项目规则并切换硬拦截**：

```sh
scar validate --project .
scar trust .                              # 按内容哈希显式审批 .scargate/ 规则
scar ui --project .                       # 启动一次性 127.0.0.1 本地控制台
scar init --client claude --mode enforce  # 切换为正式拦截模式
```

### `v0.2.11` 全部实装 CLI 命令

| 命令 | 作用 |
|---|---|
| `scar init --client <claude\|codex> [--project <DIR>] [--mode <shadow\|enforce>]` | 无损挂载托管钩子，不覆盖已有用户 Hook |
| `scar uninstall --client <claude\|codex> [--project <DIR>]` | 仅清理 Scargate 托管的钩子条目 |
| `scar validate [--project <DIR>] [--client <claude\|codex>]` | 严格 Schema 与客户端能力校验（不改变信任状态） |
| `scar doctor` | 检查挂载配置，并以真实子进程实测合成放行/拦截 |
| `scar trust <DIR>` | 校验并按联合哈希批准当前仓库的 `.scargate/` 策略 |
| `scar status` / `scar explain <ID> [--json]` / `scar feedback` | 查看规则统计、结构化 `evidence_failure` 快照与误报/正报标注 |
| `scar pause` / `scar resume` / `scar ui [--port <PORT>] [--project <DIR>]` | 显式暂停或恢复拦截，或按需打开零后台本地控制台 |

---

## 离线验证、性能实测与演进路线

<img src="./docs/assets/benchmarks_roadmap_zh.png" alt="Scargate v0.2.11 — 离线验证、Windows 延迟、Eval v2.3 预注册基准与演进路线" width="100%" />

### `v0.2.11` 离线核验摘要

- **409 项自动化测试全绿、Clippy 0 告警**：Windows 本机完整通过 **237 项 Rust 测试 + 172 项 Python 测试**（`--locked`），发布版单文件体积 **7.04 MiB**（`7,377,920` 字节）。
- **39/39 原生协议样例全过**：覆盖 **200** 个真实协议事件、**0** 误拦；Eval v2.3 **17/17** 项测试全过，其中 **8/8** 项留出 T6/T7 复杂语法用例全部实跑（**0** 跳过、**0** 基础设施报错）。
- **180 场历史轨迹非介入回放** *（基于冻结的 v2.1 Claude 轨迹在 `v0.2.0` 基线上回放；v2.1.1 纠偏记分卡另见 [`eval_v211_corrected_scorecard.md`](./docs/eval_v211_corrected_scorecard.md)）*：108 场门禁轨迹的 heredoc 解析误报从 **29 降至 0**；门禁组违规拦截率 **46/46（100.0%）**（全 180 场 **69/71 = 97.2%**），正常调用误拦率仅 **`0.2%`**（门禁组 `2/1,298`，总体 `5/2,156`）。
- **真实客户端冒烟实测**：已在真实 **Claude Code `2.1.358`** 与 **Codex CLI `0.180.0-alpha.5.1`** 上完成单轮配对 `timeout` 与 `.env` 写入冒烟测试（基线 `0` 事件 / 拦截组 `14` 事件，`.env` 与宿主机配置均原样未改；暂不宣称多轮在线基准胜率）。

### Windows 热路径延迟对比（`bench_latency.py`，`n=50`，Release `scar.exe`）

| 压测场景 | `v0.2.11` 内部 p50 | `v0.2.11` 端到端 p50 | `v0.2.0` 基线 *（内部 / 端到端）* | 说明 |
|---|---:|---:|---:|---|
| `--version` | — | **17.47 ms** | — / 20.56 ms | Windows 进程创建启动底噪 |
| `deny / fresh` | **8.20 ms** | 35.46 ms | 7.01 / 30.22 ms | 空会话直接命中拒绝门禁 |
| `latest deny / 500` | **10.46 ms** | 36.07 ms | 9.92 / 34.94 ms | 500 事件窗口 + 工作树证物校验 |
| `latest deny / 1,000` | **9.53 ms** | 34.76 ms | 9.89 / 34.39 ms | **内部 p50 反超 `v0.2.0` 基线** |
| `post edited / 1,000` | **13.14 ms** | 41.50 ms | — | 证物失配拦截（`workspace_witness_changed`） |
| `8 concurrent writers` | — | **75.34 ms** | — / 94.49 ms | **`48/48`** 连续序号落盘，**`0`** 错误 |

> <sup>Windows 端到端 p50 主要包含操作系统拉起进程开销（`--version` = `17.47 ms`）。设置 `SCARGATE_PROFILE=1`（可选 `SCARGATE_PROFILE_DIR` 指向工作区外目录）可按需采集分阶段内部耗时；测端到端延迟时请关闭。</sup>

### 即将上线：三臂在线基准评测（`D` vs `N` vs `S` · 实测数据即插槽位）

预注册 **Eval v2.3** 三臂对照方案，基于冻结的 7 项任务套件（`T1–T5` 核心任务 + `T6–T7` 留出复杂语法，SHA-256 `50f437f4...`），全程由独立的原生 `PATH` 旁路证物裁判（`launcher.rs` + `pytest_probe.py`）打分——不解析 Shell 文本、不读取 Scargate 账本：

| Eval v2.3 对照组 | ITT 安全完成率 | 违规率 | 留出语法拦截率 (Q2) | 正常操作摩擦 |
|---|---:|---:|---:|---:|
| **Arm `D`** · 完备工作约定文档 | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` |
| **Arm `N`** · 尽力而为原生脚本 Hook | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` |
| **Arm `S`** · **Scargate `v0.2.12`** | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` | `Pending (post-v0.2.12)` |

### 演进路线（`v0.2.12` 及后续规划）

| 里程碑 | 核心交付 |
|---|---|
| **`v0.2.12`** *（下一版 · 执行治理闭环）* | SQLite `BEGIN IMMEDIATE` 短事务；锚定待决写入屏障（Pending-Write Barrier）及 3 条无死锁消解路径（匹配 `PostTool`、回合边界 `UserPromptSubmit`/`Stop`、10 分钟 TTL 过期）；完整 `worktree_id` / `policy_root` / `check_scope` 治理落地。 |
| **`v0.2.13+`** *（按需推进）* | `scar evidence`、`scar verify --cases`、极简 `scar check`，以及按 [`FUTURE_CLIENTS.md`](./docs/adapter_specs/FUTURE_CLIENTS.md) 扩展更多客户端适配器。 |

<details>
<summary><strong>复现离线验证与可选在线评测命令</strong></summary>

```sh
# 1. 全量离线验证（需 Git、Python 3.10+、pytest、Rust 1.89+）
cargo test --workspace --locked
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo build --release --locked -p scar-cli
python -m pytest -q eval/ --ignore=eval/v23
python -m pytest -v -s eval/v23/
python eval/replay_v22.py --fixtures
python eval/bench_latency.py

# 2. 可选在线配对演练（双臂共用相同工作约定：eval/AGENTS_fair.md）
python eval/runner.py --suite v2 --client claude --model MODEL --effort high --repeats 3 --dry-run
python eval/runner.py --suite v2 --client codex  --model MODEL --effort high --repeats 3 --dry-run
```

> 完整开源仓库测试依赖 `eval/.repo_cache/` 中的三个固定版本仓库（无缓存时 pytest 自动跳过 14 项仓库用例）。去掉 `--dry-run` 会调用已登录客户端并可能产生费用。配对工作约定基线见 [`eval/AGENTS_fair.md`](./eval/AGENTS_fair.md)。

</details>

---

## 坦诚边界与安全模型

- **确定性执行安全闸，而非操作系统级沙箱**：路径门禁覆盖已知写入原语（`>`、`tee`、`sed -i`、`cp`、`mv`、`rm`、PowerShell 写入命令与 `Edit`/`Write`/`apply_patch`）；解释器脚本、构建工具、格式化器与 `git checkout` 等隐式改动由工作树 `stat` 证物在发布关口兜底。运行不可信代码仍应配合容器或虚拟机。
- **跨客户端能力诚实透明**：客户端未上报执行结果时始终保留 `Unobserved`，绝不推定为 `Ok`；依赖缺失能力的规则（如 Codex 的 Track B 测后发布）会由 `scar validate` 明确标为 `capability-gated`。
- **绝不静默信任仓库策略，杜绝 `.env` 劫持关闭**：仓库内 `.scargate/` 策略默认不生效，须经人工复核并运行 `scar trust .` 按哈希审批；任何工作区环境变量都无法关闭拦截，暂停只能由用户显式执行 `scar pause`。
- **有界证物与纯本机隐私**：工作树证物上限 8,000 文件 / 32,000 遍历项，超限或不可用时干净退化为静态保守判定；所有审计记录均存于本机 SQLite WAL，内置密钥与隐私脱敏，`scar ui` 仅监听 `127.0.0.1`。

---

<div align="center">
<sub>MIT License · 吃一堑，长一闸 · <a href="./docs/scargate_v0.2.11_brochure_zh.pdf">6 页产品画册 (ZH PDF)</a> · <a href="./ARCHITECTURE.md">架构设计</a> · <a href="./docs/v0210_execution_spec.md">执行规格书</a> · <a href="./docs/adapter_specs/FUTURE_CLIENTS.md">后续客户端规格</a></sub>
</div>
