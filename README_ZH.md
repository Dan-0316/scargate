# Scargate

[English](README.md) · [架构说明](ARCHITECTURE.md)

`scar` 是一个在本机处理 Claude Code 和 Codex 钩子事件的命令行工具。它按 TOML 或 JSON 规则（Gate）检查工具调用，把决策写入 SQLite，并可给出恢复步骤（Playbook）。例如，示例规则会阻止修改 `.env`，同时允许单独修改 `.env.example`。实际覆盖范围取决于客户端发送的事件。

## 安装单个可执行文件

Windows 用户将 `scar.exe` 放到 `PATH` 中的固定目录，macOS 和 Linux 用户使用 `scar`。钩子配置会记录可执行文件的绝对路径，移动后需要重新运行 `scar init`。运行 Scargate 无需安装 Rust、Python、Node.js 或独立的 SQLite。编码客户端需另行安装。

从源码构建时，需要 Rust 工具链（工作区声明的最低版本为 1.89）和用于编译内置 SQLite 的 C 编译器。在仓库根目录运行 `cargo build --release -p scar-cli`，从 `target/release/` 取出可执行文件。Windows MSVC 版本静态链接 C 运行库。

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

打开 `scar ui` 打印的一次性本机链接，即可查看规则、信任状态、干预记录和反馈。外部修改项目规则后，先复核，再运行 `scar trust .`。钩子通过文件名、大小和修改时间判断能否复用已验证的内容。替换文件时若三项都没变，仍可能沿用旧规则，直到重新信任或更新文件时间。

正式拦截时，把对应 `init` 命令的模式改为 `--mode enforce`。`scar pause` 和 `scar resume` 控制当前状态目录的暂停与恢复。运行 `scar uninstall --client claude` 或 `scar uninstall --client codex` 可移除托管的钩子。若只为当前项目安装钩子，安装和卸载时都加上 `--project .`。安装项目钩子和信任项目规则是两个独立操作。

## 当前支持的客户端

| 能力 | Claude Code | Codex |
|---|---|---|
| 全局配置 | `~/.claude/settings.json` | `~/.codex/hooks.json` |
| 调用前决策 | 放行、提示、询问、拒绝 | 放行、提示、拒绝。`pre_ask = false` |
| 调用后结果 | 可读取客户端提供的退出码和标准错误 | 无可靠的退出码和标准错误。`post_exit_code = false` |
| 独立的工具失败事件 | 支持 | 不支持 |

两者都支持 `UserPromptSubmit` 和 `Stop`。缺少执行结果时保留 `Unobserved`，不会推定成功。Codex 适配器会检查 `~/.codex/config.toml` 中是否设置了 `features.codex_hooks = true`。`scar validate --client codex` 会指出依赖缺失能力的规则。[发布前测试示例](eval/policies/claude_release.toml) 只适合单独供 Claude 使用的策略集。其他客户端见[后续适配计划](docs/adapter_specs/FUTURE_CLIENTS.md)。

`scar doctor` 检查挂载配置，并在临时状态目录中启动真实子进程，验证模拟请求能否正确放行或拒绝。自检通过仍需确认实际客户端已授权钩子并发送事件。

## 复现检查

评测需要 Git、Python 3.10 或更新版本（SQLite 支持 JSON）和 pytest。在仓库根目录运行以下命令。

```sh
cargo test --workspace
cargo clippy --workspace --all-targets -- -D warnings
cargo build --release -p scar-cli
python -m pytest -q eval/test_offline_stage0.py
python eval/bench_latency.py
```

Cargo 报告 **124 项通过**，包含 16 进程并发写入测试。Clippy 零警告。Windows 上有一条符号链接测试因权限不足提前返回，另有 CLI 测试实际验证了 NTFS 目录联接。Stage 0 离线测试 **53 项通过**，用真实发布版检查两种客户端的脚本化请求，覆盖 5 个含风险操作的任务、3 个负对照任务和绕过回归用例。评分独立检查仓库内容、SQL 查询结果和 Git 历史，不读取规则正则，也不调用模型。

## Windows 实测

本次测量使用 Windows x64 内部版本 26200、Rust 1.101.0 MSVC 和 Python 3.12.7。发布文件为 **6,390,784 字节（6.095 MiB）**。每行启动 50 个进程，单位为毫秒。p50 是中位数，p95 表示约 95% 的样本在该时间内完成，均用最近秩法计算。**本次未达到 Windows 端 p50 低于 15 毫秒的目标。**

| 场景 | 外部 p50 | 外部 p95 | 内部 p50 | 内部 p95 |
|---|---:|---:|---:|---:|
| `--version` | 14.431 | 41.713 | — | — |
| 普通放行 / 新会话 | 48.346 | 242.315 | — | — |
| 例外放行 / 新会话 | 45.584 | 153.167 | 13.124 | 19.955 |
| 写入拒绝 / 新会话 | 42.642 | 69.494 | 13.478 | 19.510 |
| 普通放行 / 1,000 | 44.491 | 67.440 | — | — |
| 例外放行 / 1,000 | 41.440 | 67.731 | 12.113 | 16.371 |
| 写入拒绝 / 1,000 | 52.284 | 146.395 | 18.605 | 31.015 |
| 发布检查拒绝 / 1,000 | 40.537 | 146.338 | 12.949 | 18.710 |

同一台机器优化前，1,000 条历史下普通放行的外部 p50 为 41.341 毫秒。在同样的历史规模下，拒绝写入 `.env` 的内部 p50 从 26.203 降到 18.605 毫秒。两轮测量没有显示所有场景的外部延迟都降低。

外部计时从启动进程前到退出后，包含输入输出。`--version` 提供启动耗时参考。内部计时取自 `interventions.elapsed_us`，截止到写入干预记录之前。普通放行没有干预记录，所以没有内部耗时。

每组钩子测试使用独立的数据库和 Claude 策略，测量前先预热数据库与缓存。新会话每次更换会话 ID。已有会话从复制的 1,000 条标准化 `git status` 事件开始，逐次追加 50 条。普通放行模拟 `git status`。例外放行、写入拒绝和发布检查分别模拟写入 `.env.example`、写入 `.env`、缺少成功测试结果时执行 `npm publish`。基准只向钩子发送这些命令的描述，不执行命令本身。

## 可选的在线评测

```sh
python eval/runner.py --client claude --model MODEL --effort high --repeats 3 --dry-run
python eval/runner.py --client codex --model MODEL --effort high --repeats 3 --dry-run
```

将 `MODEL` 换成可用模型。去掉 `--dry-run` 后会调用已登录的客户端，可能产生费用。请使用已配置钩子权限的干净客户端环境。每次重复都配对运行基线组和拦截组，两组使用独立的临时仓库和相同的[工作约定](eval/AGENTS_fair.md)。`eval/runs/` 下每轮的 `manifest.json` 记录模型、推理强度、重复次数、二进制摘要、评分和钩子调用次数，原始日志单独保存。客户端错误、钩子缺失或基线组意外触发钩子都会被标为无效。本次只做了本地演练，没有测量在线模型成功率。
