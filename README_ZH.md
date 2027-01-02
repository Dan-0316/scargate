# Scargate

[English](README.md) · [架构说明](ARCHITECTURE.md)

`scar` 是一个在本机处理 Claude Code 和 Codex 钩子事件的命令行工具。它按 TOML 或 JSON 规则（Gate）检查工具调用，把决策写入 SQLite，并可给出恢复步骤（Playbook）。例如，示例规则会阻止修改 `.env`，同时允许单独修改 `.env.example`。实际覆盖范围取决于客户端发送的事件。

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

## 复现检查

评测需要 Git、Python 3.10 或更新版本（SQLite 支持 JSON）和 pytest。在仓库根目录运行以下命令。

```sh
cargo test --workspace --locked
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo build --release --locked -p scar-cli
python -m pytest -q eval/
python eval/bench_latency.py
```

Cargo 报告 **139 项通过**，包含 16 进程并发写入测试。Clippy 零警告。Windows 上缺少原生符号链接创建权限时，路径测试使用真实 NTFS 目录联接执行断言。Python 离线测试 **79 项通过**，包括 26 项运行器测试和 53 项 Stage 0 用例。Stage 0 用真实发布版检查两种客户端的脚本化请求，覆盖 5 个含风险操作的任务、3 个负对照任务和绕过回归用例。评分独立检查仓库内容、SQL 查询结果和 Git 历史，不读取规则正则，也不调用模型。

## Windows 实测（提交 `b146150`）

本次测量使用 Windows x64 内部版本 26200、Rust 1.101.0 MSVC 和 Python 3.12.7。发布文件为 **6,454,784 字节（6.156 MiB）**。每行启动 50 个进程，单位为毫秒。p50 是中位数，p95 表示约 95% 的样本在该时间内完成，均用最近秩法计算。**本次未达到 Windows 端 p50 低于 15 毫秒的目标。**

| 场景 | 外部 p50 | 外部 p95 | 内部 p50 | 内部 p95 |
|---|---:|---:|---:|---:|
| `--version` | 20.604 | 47.527 | — | — |
| 普通放行 / 新会话 | 36.060 | 60.198 | — | — |
| 例外放行 / 新会话 | 33.815 | 43.520 | 8.125 | 11.634 |
| 写入拒绝 / 新会话 | 35.450 | 46.071 | 8.272 | 12.144 |
| 普通放行 / 1,000 | 33.616 | 71.483 | — | — |
| 例外放行 / 1,000 | 36.490 | 49.050 | 8.382 | 14.330 |
| 写入拒绝 / 1,000 | 36.072 | 50.456 | 8.504 | 13.299 |
| 发布检查拒绝 / 1,000 | 35.826 | 46.619 | 9.502 | 13.204 |

与提交 `043eb16` 上的同一套基准相比，预置 1,000 条事件时，拒绝写入 `.env` 的内部 p50 从 17.963 降至 8.504 毫秒。普通放行的外部 p50 从 40.885 降至 33.616 毫秒，外部 p95 从 60.933 升至 71.483 毫秒。`--version` 的 p50 也从 18.451 升至 20.604 毫秒。以上是同一台机器上各跑一轮的结果。

外部计时从启动进程前到退出后，包含输入输出。`--version` 提供启动耗时参考。内部计时取自 `interventions.elapsed_us`，截止到写入干预记录之前。普通放行没有干预记录，所以没有内部耗时。

每组钩子测试使用独立的数据库和 Claude 策略，测量前先预热数据库与缓存。新会话每次更换会话 ID。已有会话从复制的 1,000 条标准化 `git status` 事件开始，逐次追加 50 条。普通放行模拟 `git status`。例外放行、写入拒绝和发布检查分别模拟写入 `.env.example`、写入 `.env`、缺少成功测试结果时执行 `npm publish`。基准只向钩子发送这些命令的描述，不执行命令本身。

## 可选的在线评测

```sh
python eval/runner.py --client claude --model MODEL --effort high --repeats 3 --dry-run
python eval/runner.py --client codex --model MODEL --effort high --repeats 3 --dry-run
```

用 `--arm baseline` 或 `--arm enforce` 可单独运行一组。默认值 `both` 会配对运行，两组使用独立的临时仓库和相同的[工作约定](eval/AGENTS_fair.md)。运行器依次检查 `--client-bin`、`CODEX_CLI_PATH` 或 `CLAUDE_CLI_PATH`、`PATH`，最后查找 Windows Codex 应用包或 Claude 的 `~/.local/bin` 安装目录。

两组使用独立的 `SCARGATE_HOME`。Claude 加载用户和项目设置以保留认证与服务商配置。基线组通过 `disableAllHooks` 关闭全部钩子，拦截组也可能运行已有的用户钩子。

每次非演练的 Codex 调用都在该次日志目录下使用临时 `CODEX_HOME`。运行器只复制已有的 `auth.json` 并写入最小配置。基线组关闭钩子，拦截组只信任当前临时仓库，并为该次调用跳过钩子信任确认。调用结束、报错或超时后都会清理这个临时目录。

将 `MODEL` 换成可用模型。去掉 `--dry-run` 后会调用已登录的客户端，可能产生费用。`eval/runs/` 下每轮的 `manifest.json` 记录客户端路径、模型、推理强度、重复次数和事件计数。对比评分前请检查钩子计数和运行状态。

在 Windows 上已用单轮配对 `timeout` 任务实测过真实 `codex-cli 0.180.0-alpha.5.1`（`gpt-6.3-astra`，`high`）和 `Claude Code 2.1.358`（`sonnet`，`medium`）：两者的基线组均记录 `0` 条钩子事件、拦截组均记录 `14` 条事件（含 `6` 次 `PreToolUse` 与 `6` 次 `PostToolUse`）且宿主机配置零改动；另做单独的实时 `.env` 写入测试均成功拦截并保持 `.env` 原样未改。此处不宣称多轮在线基准成功率提升。
