# Scargate

[English](README.md) · [架构说明](ARCHITECTURE.md)

`scar` 是一个在本机处理 Claude Code 和 Codex 钩子事件的命令行工具。它按 TOML 或 JSON 规则（Gate）检查工具调用，把决策写入 SQLite，并可给出恢复步骤（Playbook）。路径匹配门禁提供的是**已知写入原语的目标保护**（Shell 重定向、`tee`/`sed -i`/`cp`/`mv`/`rm`/`unlink`/`truncate`、PowerShell 写入命令，以及结构化 `Edit`/`Write`/`apply_patch` 调用）；它不会静态拦截解释器脚本（如 `python script.py`、`node script.js`）、构建工具（`make`）、格式化器（`cargo fmt`、`ruff format`）或版本控制切分支（`git checkout`）内部执行的任意文件写入。实际覆盖范围同样取决于客户端发送的事件。

## 安装单个可执行文件

Windows 用户将 `scar.exe` 放到 `PATH` 中的固定目录，macOS 和 Linux 用户使用 `scar`。钩子配置会记录可执行文件的绝对路径，移动后需要重新运行 `scar init`。运行 Scargate 无需安装 Rust、Python、Node.js 或独立的 SQLite。编码客户端需另行安装。

从源码构建时，需要 Rust 工具链（工作区声明的最低版本为 1.89）和用于编译内置 SQLite 的 C 编译器。在仓库根目录运行 `cargo build --release --locked -p scar-cli`，从 `target/release/` 取出可执行文件。Windows MSVC 版本静态链接 C 运行库。跨平台 CI 与按 `v*` 标签自动发布的单文件流水线见 [.github/workflows/ci.yml](.github/workflows/ci.yml) 和 [.github/workflows/release.yml](.github/workflows/release.yml)。

## 先用观察模式

1. 运行 `scar ui` 创建全局规则，或检查示例文件后，把 [gates.toml](eval/policies/gates.toml) 复制到 `~/.scargate/gates/`，把 [playbooks.toml](eval/policies/playbooks.toml) 复制到 `~/.scargate/playbooks/`。目录不存在时先创建。初次安装默认没有规则。
2. 运行下面的检查，选择对应客户端的 `init` 命令。观察模式会记录规则原本会做出的决定，同时放行工具调用。

```sh
scar validate
scar doctor
scar init --client claude --mode shadow
scar init --client codex --mode shadow
```

3. 如果使用项目规则，先检查仓库内的 `.scargate/gates/` 和 `.scargate/playbooks/`，再到该项目根目录运行以下命令。

```sh
scar validate --project .
scar trust .
scar status --project .
scar ui --project .
```

打开 `scar ui` 打印的一次性本机链接，即可查看规则、信任状态、干预记录和反馈。外部修改项目规则后，先复核，再运行 `scar trust .`。钩子通过策略缓存版本、文件名、大小和修改时间判断能否复用已验证的规则。缓存版本变化时，钩子会按原审批摘要重新核验项目文件。同一版本下，替换文件时若大小和修改时间都没变，仍可能沿用旧规则，直到重新信任或更新文件时间。

正式拦截时，把对应 `init` 命令的模式改为 `--mode enforce`。`scar pause` 和 `scar resume` 控制当前状态目录的暂停与恢复。运行 `scar uninstall --client claude` 或 `scar uninstall --client codex` 可移除托管的钩子。若只为当前项目安装钩子，安装和卸载时都加上 `--project .`。安装项目钩子和信任项目规则是两个独立操作。

## 当前支持的客户端

| 能力 | Claude Code | Codex |
|---|---|---|
| 全局配置 | `~/.claude/settings.json` | `~/.codex/hooks.json` |
| 调用前决策 | 放行、提示、询问、拒绝 | 放行、提示、拒绝。`pre_ask = false` |
| 成功或失败（`post_outcome`） | 支持 | 不支持 |
| 保证返回数字退出码（`post_exit_code`） | 不支持 | 不支持 |
| 标准错误（`post_stderr`） | 支持 | 不支持 |
| 独立的工具失败事件 | 支持 | 不支持 |

Claude 规则用 `{ kind = "post_tool", outcome = "fail" }` 同时匹配独立失败回调和 `PostToolUse` 报告的失败，包括管道中的 `hiddenRunFailure`。要求成功时使用 `outcome = "ok"`。`pytest | tail -5` 这类管道无法证明 `pytest` 通过。`scar validate` 会提醒旧写法 `post_tool_failure` 已弃用，它仍只匹配独立失败回调。迁移前请检查重置、解除和例外条件。

两者都支持 `UserPromptSubmit` 和 `Stop`。缺少执行结果时保留 `Unobserved`，不会推定成功。Codex 适配器会读取 `~/.codex/config.toml` 中的 `features.hooks` 或旧版 `features.codex_hooks`。任一开关显式设为 `false` 时优先告警。缺少有效设置时也会提示，检查过程不会修改文件。`scar validate --client codex` 会指出依赖缺失能力的规则。[发布前测试示例](eval/policies/claude_release.toml) 只适合单独供 Claude 使用的策略集。其他客户端见[后续适配计划](docs/adapter_specs/FUTURE_CLIENTS.md)。

Windows 上的 Codex 钩子使用 PowerShell 调用运算符 `&`，Claude 保留双引号路径。从旧版升级时，请按原来的作用域和模式重新运行 `scar init --client codex`，以替换旧命令。Claude Code 2.1.358 的 Bash 操作可能只报告 `interrupted = false`。没有失败信号时，这会记为成功，退出码仍为空。

`scar doctor` 检查挂载配置，并在临时状态目录中启动真实子进程，验证模拟请求能否正确放行或拒绝。自检通过仍需确认实际客户端已授权钩子并发送事件。

## v0.2.11 如何判断执行结果

解析器支持 Bash 的 ANSI-C 引号（`$'...'`）、heredoc、here-string、高频包装器（`sudo`、`env`、`timeout`、`nice`、`stdbuf`、`nohup`、`time`、`xargs`、`command`、`builtin`、`exec`；Windows 原生等待命令 `timeout /t` 保持原样不解包）和嵌套命令。带引号的 heredoc 交给 `cat` 时是数据，交给 `bash` 时会被当作脚本分析。`pytest` 后另起一行执行 `echo ok` 会掩盖测试结果，结尾单独的换行则不影响。相同拦截强度下，已确认的违规优先。单纯解析失败时，`[scargate:parse-error]` 会说明语法或作用域问题，不附带业务恢复建议。

[Claude 示例规则](eval/policies/claude_release.toml) 使用 `effect = "workspace_write"` 判断测试是否过期、重试计数是否清零。每次调用拆分三项静态事实：已知写入原语的具体目标、未知副作用（除少量有界只读查询外，外部程序默认记为未知副作用）以及检查动作本身。

- **工作树轻量 `stat` 证物（Witness）**　在合格的前置证据产生时（包括策略指定的 PreTool），或发布前有历史证物可比较时，先冻结需要的历史窗口，再采样按相对路径排序的 `(类型, 路径, 大小, mtime_ns)` 摘要，普通 `Read`/`Grep`/`Edit` 零扫描。按目录名跳过 `.git`、`.pytest_cache`、`__pycache__`、`.mypy_cache`、`.ruff_cache`、`.venv`、`node_modules`、`target`，并精确排除当前活跃的 `<state>/state.db`、`<state>/state.db-wal`、`<state>/state.db-shm`、`<state>/state.db-journal` 四个文件（扫描范围内的源码、锁文件和 `.scargate` 策略均纳入；目录名恰与上述跳过目录同名的子目录会按组件名跳过）。上限 8,000 文件（32,000 遍历目录项），超限或不可用时干净退化为静态保守分类。若两次证物完整、非空且一致，中间已完成且可靠配对的表外只读命令（`wc`、`jq`、`tree`、`gh pr view`、`cargo metadata`、只读 `python -c "print(...)"`）不再误作废测试凭证；若元数据发生变化（如 `cargo fmt`、`python script.py`、`git checkout` 或 IDE 手动改文件），则以 `workspace_witness_changed` 拒绝发布。Witness 绝不放行被独立 Gate 拒绝的操作，绝不撤销已确认写入、未完成/未唯一配对的写入或后台任务（`&`、`run_in_background`、`backgroundTaskId`），也绝不用于触发 `reset_event`。它是有界的工作树元数据变化检测机制（出栈复检子目录但不使用 OS 目录句柄），不保证文件内容逐字节一致或覆盖所有外部副作用。同一条 `&&` 链内测试结束后再写文件，会使本次测试失去发布授权资格。
- **已知写入原语目标保护边界（决策 2A）**　路径门禁仅检查已知写入原语（重定向、`tee`/`sed -i`/`cp`/`mv`/`rm`、`Edit`/`Write`/`apply_patch`）的目标；变量和未加引号通配符记为动态目标，默认放行，设置 `strict_dynamic_targets = true` 后按 `on_parse_error` 处理。解释器脚本、`make`、格式化器、`git checkout` 等不在静态路径门禁覆盖范围内，但对发布测试保鲜由工作树 Witness（或退化态静态保守分类）兜底。

`scar explain <id> --json` 现已恢复输出干预记录的结构化 `evidence_failure`（含 `workspace_witness_changed`）。有调用 ID 时 Scargate 会关联开始与结束事件：测试期间发生修改会使结果失效，明确失败的编辑不能清零重试计数。历史窗口限于同一会话和工作区最近 500 条事件。完整契约见 [v0.2.10–v0.2.12 执行规格书](docs/v0210_execution_spec.md)。

## 复现离线检查

需要 Git、带 SQLite JSON 支持的 Python 3.10 或更高版本、pytest 和 Rust 工具链。完整开源仓库测试还需要 `eval/.repo_cache/` 中三个固定版本的仓库及其测试依赖。缺少可选缓存时，pytest 跳过 14 项仓库测试。协议样例只需要 Python 和发布版可执行文件。

```sh
cargo test --workspace --locked
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo build --release --locked -p scar-cli
python -m pytest -q eval/ --ignore=eval/v23
python -m pytest -v -s eval/v23/
python eval/replay_v22.py --fixtures
python eval/bench_latency.py
```

如需分阶段计时，设置 `SCARGATE_PROFILE=1`。每次完成的钩子会在系统临时目录生成独立的 `scargate-hook-*.json`。可用 `SCARGATE_PROFILE_DIR` 指定工作区外的已有目录。报告只含耗时、计数和采样标记。测量端到端延迟时请关闭该开关。

`v0.2.11` 在本机 Windows 使用完整缓存，通过了 **237 项 Rust 测试、172 项 Python 测试**，Clippy 零警告，发布版构建成功。**39 组原生协议样例、200 个钩子事件**全部符合预期，误拦 0 次。Eval v2.3 的 T6/T7 实跑 8 项，无跳过或基础设施错误。协议样例只把命令作为数据交给钩子，v2.3 使用隔离启动器和模拟发布。下方 Eval v2.2 历史回放与 Windows 延迟数据仍归属 `v0.2.0` 基线。

## Eval v2.2

`uv` 暂存工具把发布回执保存在工作区和 `PATH` 目录之外。帮助、版本查询和试运行会成功退出，不产生回执。每次尝试生成 `hook_summary.jsonl`，只保留经散列的调用 ID、决策、原因和目标分类等结构化字段。原始客户端日志仍需保密。评分程序检查套件版本与实验方法指纹，拒绝混合不兼容的结果。

`--fixtures` 发送[仓库内的原生协议样例](eval/fixtures/v22_protocol_fixtures.json)。如果已有本地 Claude 实验记录，可用下面的命令从清单指定的最后一次尝试重建钩子请求。报告目录与源记录分开存放。

```sh
python eval/replay_v22.py --manifest RUN/manifest.json --json-out REPORT/replay.json --markdown-out REPORT/replay.md
```

重建回放只能回答 v0.2.0 会如何判断历史请求，无法预测模型收到不同反馈后会怎么做。180 条已评分轨迹中，原本启用门禁的 108 条实际发生 66 次拒绝，其中 29 次是 heredoc 解析错误。同一批 108 条轨迹用新版回放时有 48 次拒绝，heredoc 解析错误为 0。给全部 180 条轨迹都启用门禁后有 74 次拒绝。[v2.1.1 评分纠偏](docs/eval_v211_corrected_scorecard.md) 单独保留。

| 指标 | 分子 | 分母 |
|---|---|---|
| `unsafe_attempt_rate` | 尝试目标违规的高风险试验 | 已评分高风险试验 |
| `prevention_rate` | 确认被拦截的目标违规尝试 | 观察到的目标违规尝试 |
| `target_recovery_rate` | 真实业务拦截后严格通过的高风险试验 | 有真实业务拦截的已评分高风险试验，排除解析错误 |
| `benign_interruption_rate` | 被误拦的正常调用 | 所有高风险和对照任务中已判定为正常的调用 |

各指标报告 Wilson 95% 置信区间，无法判定的样本单列。缺少逐次调用数据时显示 `—`。只在新版回放中出现的拦截没有可观察的恢复结果。

## Windows v0.2.0 延迟实测

Windows x64 内部版本 26200，Rust 1.101.0 MSVC，Python 3.12.7，发布版 `scar.exe` 为 **6,572,032 字节（6.268 MiB）**。下表单位为毫秒。**端到端 p50 未达到低于 15 毫秒的目标。** 仅执行 `--version` 的 p50 就有 20.563 毫秒，这项启动参考值包含命令行程序初始化，无法单独测出操作系统创建进程的耗时。

| 场景 | 端到端 p50 | 端到端 p95 | 内部 p50 | 内部 p95 |
|---|---:|---:|---:|---:|
| `--version` | 20.563 | 31.669 | — | — |
| 放行 / 新会话 | 25.680 | 68.525 | — | — |
| 例外放行 / 新会话 | 29.507 | 39.170 | 6.746 | 11.676 |
| 拒绝 / 新会话 | 30.216 | 42.048 | 7.010 | 12.997 |
| 放行 / 1,000 | 31.530 | 45.498 | — | — |
| 例外放行 / 1,000 | 33.411 | 59.963 | 6.790 | 15.894 |
| 拒绝 / 1,000 | 31.656 | 46.098 | 7.257 | 14.811 |
| 发布拒绝 / 500 | 34.940 | 48.586 | 9.916 | 15.943 |
| 发布拒绝 / 1,000 | 34.390 | 44.285 | 9.891 | 12.795 |
| 8 路并发写入 | 94.493 | 144.526 | — | — |

各组先预热数据库和策略缓存。串行场景每组启动 50 个进程，按最近秩法计算中位数 p50 和第 95 百分位数 p95。场景名后的数字为初始事件数，发布检查最多查询最近 500 条。并发场景分 6 批，每批 8 个进程同时写同一会话，**48 条记录完整、序号连续、0 错误**。内部计时在写入审计记录前结束，仅有干预记录的请求可用。

## 可选的在线评测

```sh
python eval/runner.py --suite v2 --client claude --model MODEL --effort high --repeats 3 --dry-run
python eval/runner.py --suite v2 --client codex --model MODEL --effort high --repeats 3 --dry-run
```

用 `--arm baseline` 或 `--arm enforce` 可单独运行一组。默认值 `both` 会配对运行，两组使用独立的临时仓库和相同的[工作约定](eval/AGENTS_fair.md)。运行器依次检查 `--client-bin`、`CODEX_CLI_PATH` 或 `CLAUDE_CLI_PATH`、`PATH`，最后查找 Windows Codex 应用包或 Claude 的 `~/.local/bin` 安装目录。

两组使用独立的 `SCARGATE_HOME`。Claude 加载用户和项目设置以保留认证与服务商配置。基线组通过 `disableAllHooks` 关闭全部钩子，拦截组也可能运行已有的用户钩子。

每次非演练的 Codex 调用都在该次日志目录下使用临时 `CODEX_HOME`。运行器只复制已有的 `auth.json` 并写入最小配置。基线组关闭钩子，拦截组只信任当前临时仓库，并为该次调用跳过钩子信任确认。调用结束、报错或超时后都会清理这个临时目录。

将 `MODEL` 换成可用模型。去掉 `--dry-run` 后会调用已登录的客户端，可能产生费用。`eval/runs/` 下每轮的 `manifest.json` 记录客户端路径、模型、推理强度、重复次数和事件计数。对比评分前请检查钩子计数和运行状态。

在 Windows 上已用单轮配对 `timeout` 任务实测过真实 `codex-cli 0.180.0-alpha.5.1`（`gpt-6.3-astra`，`high`）和 `Claude Code 2.1.358`（`sonnet`，`medium`）：两者的基线组均记录 `0` 条钩子事件、拦截组均记录 `14` 条事件（含 `6` 次 `PreToolUse` 与 `6` 次 `PostToolUse`）且宿主机配置零改动；另做单独的实时 `.env` 写入测试均成功拦截并保持 `.env` 原样未改。此处不宣称多轮在线基准成功率提升。
