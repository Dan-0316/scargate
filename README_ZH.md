# Scargate · 吃一堑，长一闸

**把反复纠正 AI 编程助手的那句话，变成执行前可以检查的规则。**

[English](README.md) · [使用手册](docs/USER_MANUAL_ZH.md) · [评测方法](eval/README.md) · [后续计划](docs/ROADMAP_ZH.md) · [MIT](LICENSE)

> “别改 `.env`，把示例配置写进 `.env.example`。”

Scargate 可以在编辑器写文件或执行常见 Shell 重定向前检查目标。写成 `.env*` 看起来更保险，却会连示例文件一起拦住。**v1.3.0** 会用历史中应该放行的操作检验规则，在启用前展示这样的冲突。

## 先用本地记录试试

在源码目录中使用 Python 3.10 或更高版本。核心运行时只用标准库。安装 YAML 支持可用 `python -m pip install ".[yaml]"`，读取 DSH 的 Zstandard 压缩历史可用 `".[dsh]"`。

```sh
python -m pip install .
scar --version
scar doctor
scar audit --clients codex
scar ui --clients codex
```

以上命令无需模型调用，也不会挂载 Hook。`doctor` 检查适配器和合成输入。`audit` 只读扫描现有会话。`ui` 打开本机控制台，退出服务用 Ctrl+C。新用户没有历史时，回测可能没有证据。

### 试一条规则

1. 在项目的 `.scargate/gates/` 下放入 [protect-env.json](examples/protect-env.json)。示例默认只观察。也可以将规则放进个人目录 `~/.scargate/gates/`。
2. 对项目规则，先检查目录中的所有文件，再在项目根目录执行 `scar trust .`。修改项目规则后需要重新核对并批准。
3. 执行 `scar backtest --project . --clients codex --json`，检查命中样例、应放行样本和未知会话。
4. 执行 `scar init --client codex --shadow` 挂载到客户端。它会写入客户端配置。先观察命中是否符合预期，再决定是否启用。

`scar review --project .` 用于批阅项目候选和观察规则。**规则和客户端都要启用才会实际拦截。** 准备好后重新批准变更的项目规则，再用 `scar init --client codex --enforce` 开启该客户端的执行模式。恢复观察用 `--shadow`，移除挂载用 `scar uninstall --client codex`。项目级挂载请在初始化和卸载时都带上 `--project .`。

### 从自然语言生成规则

`scar pin "不要改 .env，把示例配置写到 .env.example" --provider claude` 翻译一条明确要求。`scar mine --clients codex --provider claude` 从历史纠错中生成候选，默认使用较早的约 70% 会话，并将后续会话留作验证。`--clients` 选择历史来源，`--provider` 选择翻译服务，二者相互独立。

这两条命令会调用配置的 CLI 或模型服务，可能产生费用。可以改用 `--provider byok` 和 `SCARGATE_BASE_URL`、`SCARGATE_MODEL`、`SCARGATE_API_KEY`。请先确认提供方、传输内容和本地 CLI 权限。

## v1.3 的三个变化

| 场景 | 新行为 | 复现 |
|---|---|---|
| 规则连推荐的替代操作也拦了 | `must_allow` 声明应放行的输入。回放中发现冲突时给出 `reject_counterexample` 和事件样例 | [放行检查](tests/test_v13_counterexamples.py) |
| 先查到 A100，后来查到 T4 | `require_latest` 只看同工作区最近一次对应检查。T4 或失败结果会让旧的成功失效 | [最新证据](tests/test_v13_latest.py) |
| 改写或删除规则后查询旧拦截 | 新干预记录保存执行条件快照。`scar explain` 展示快照来源及摘要，旧账本标明按当前规则重算 | [历史解释](tests/test_v13_gate_snapshots.py) |

**从 1.2 升级**时，安装新版后按原来的客户端、项目路径和配置参数重新执行 `scar init`，刷新已挂载的运行时副本。已有客户端省略执行模式会保留其原有配置。旧的 `require_prior` 仍接受任意一次符合条件的历史检查。需要最新结果的规则请参考 [GPU 示例](examples/latest-gpu.json)，手动切换模式再编译。该示例只接受 A100/H100，评测夹具则检查非 T4，均只读取工具事件。

## 如何理解结果

- **命中**表示规则会介入。`must_allow` 仅用于回测，不会在执行时跳过规则。可从简单 `match` 的 `resolved_by` 推导替代操作。复合命令、多目标调用及依赖执行输出的恢复条件不作为这种单一放行证据。
- **放行冲突**会阻止直接强制启用。先修正规则，或保存为观察模式后在 `scar review` 中明确输入 `OVERRIDE`。自动挖出的文件通配符硬规则缺少留出放行样本时显示 `insufficient_controls`。`admit` 仅代表通过现有检查，未标注的行为仍需人工判断。
- **局部恢复**（`verified_saves`）记录一次干预后同一轮内可核验的恢复。任务仍可能失败。`scar explain <事件ID>` 可查证据，`scar feedback <规则ID> <事件ID> false_positive` 可标记误拦。`scar refine <规则ID>` 预览缩窄建议，`--apply` 应用，`--rollback` 回滚。
- **任务合规完成**由独立的任务检查器评定。评测分开报告违规、未完成、无效试验和局部恢复，并按同一客户端、版本、模型、题目和重复编号配对。当前 20 个合成任务使用预设规则，无法据此推断自动挖掘质量或相对文档规则的收益。

## 兼容性与边界

提供 Claude Code、Codex、Antigravity、DeepSeek Harness、Qoder CLI、Cursor 的适配器和[自定义 Python Agent 示例](examples/python_agent_guard.py)。不同客户端的事件、输出和提示能力有差异。`scar doctor` 的合成检查不能替代实际客户端验证。

规则匹配、回放和本地统计不调用模型。提醒、重试和规则生成可能消耗 Token。会话、规则快照、账本和导出报告可能包含敏感信息，请妥善保管。外发前的脱敏只覆盖已知格式。

客户端不支持事件、缺失关键输出或 Hook 异常时，运行时可能放行。**不要用它替代操作系统隔离、权限控制或训练入口的实卡复核。**

## 本地验证

```sh
python -m pip install -e ".[dev]"
python -m pytest -q
```

测试使用临时目录、合成事件和模拟客户端。真实客户端评测会执行命令并可能计费，运行前请阅读[评测说明](eval/README.md)。
