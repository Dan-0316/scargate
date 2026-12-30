# Scargate v1.3.0 使用手册

[安装和升级](../README_ZH.md) · [评测](../eval/README.md) · [后续计划](ROADMAP_ZH.md) · [旧版 1.2 产品画册](scargate_v1.2_brochure_zh.pdf)

## 第一次使用

运行 `scar doctor` 看客户端支持哪些事件，再用 `scar audit --clients codex --agents-md AGENTS.md` 查看本机历史和文档关联。文档的绿色、黄色和红色表示已有启用规则、已关联但未启用、尚未关联。颜色只反映关联状态，无法证明规则理解了整条要求。

运行 `scar ui` 打开本机控制台。按 Ctrl+K 查找规则或输入事件编号，点击一条干预查看证据。`scar report --static report.html` 导出离线报告，分享前请检查内容。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./assets/console_home_dark.png" />
  <img src="./assets/console_home_light.png" alt="Scargate 1.2 控制台布局参考，1.3 已更新恢复指标和冲突提示" width="100%" />
</picture>

上图为 1.2 布局参考。1.3 已将“合规完成”改为“局部恢复”，并增加放行冲突和快照来源。

## 如何看一条候选规则

例如，你让助手把配置示例放进 `.env.example`。检查 [protect-env.json](../examples/protect-env.json) 里的三个字段。

| 字段 | 作用 | 示例 |
|---|---|---|
| `condition.match` | 执行时检查什么 | 即将编辑 `.env` |
| `must_allow` | 回测中哪些操作应当放行 | 编辑 `.env.example` |
| `resolved_by` | 事后如何确认局部恢复 | 成功写入 `.env.example` |

`must_allow` 是执行前输入条件的列表，不接受结果状态或输出条件，不会在运行时授予权限。简单匹配规则如果明确写了替代动作，且不依赖执行输出，回测也会从 `resolved_by` 推导放行样本。顺序和次数规则的同一动作往往先被拒绝、随后才符合要求，不能一概视作应放行。复合命令和多目标操作不作为单一放行样本。

运行 `scar backtest --json` 查看结果。项目规则加 `--project .`。默认按会话开始时间划分早期会话与留出会话，按客户端和会话编号去重。`mine` 只把早期会话交给模型。回测使用现有操作记录，不会真的执行这些操作，也不知道 Agent 被拦后本会如何应对。

- `train_hits` 和 `holdout_hits` 是原始命中数。`train_controls` 和 `holdout_controls` 是可核验的放行样本数。`train_conflicts` 和 `holdout_conflicts` 表示其中有多少会被规则命中。
- `reject_counterexample` 表示至少一个放行操作会被干预。检查 `counterexamples` 中的脱敏样例。例子数量有上限，统计覆盖所有参与回放的命中。
- `insufficient_controls` 表示自动挖出的 `match` 文件通配符硬规则缺少留出放行样本。`one_off_shadow_only` 表示普通候选只在一个会话里出现。`insufficient_holdout` 表示硬规则没有留出命中。
- `admit` 表示通过已有的回测检查。其他未标注的操作仍可能被误拦。`unknown_sessions` 包括客户端不支持以及缺少关键证据、没有确定命中的会话。

推荐先保留影子观察。发现冲突时，直接启用会被拒绝。用 `scar review` 复核候选或影子规则，选择强制执行时若回测未通过，还要明确输入 `OVERRIDE`。规则编译和运行时不会把 `must_allow` 当成白名单，手工编辑配置后请重新回测。

## 什么时候需要最新检查

[latest-gpu.json](../examples/latest-gpu.json) 是一条演示规则。匹配到 `python train.py` 时，检查同一工作区最近一次 `python check_gpu.py` 结果。它只接受 A100 或 H100。假设工具按顺序报告了以下结果。

| 历史 | `require_prior` | `require_latest` |
|---|---|---|
| 还没检查 | 拦截 | 拦截 |
| A100 | 放行 | 放行 |
| A100 → T4 | 放行 | 拦截 |
| A100 → 检查失败 | 放行 | 拦截 |
| T4 → H100 | 放行 | 放行 |

`require_latest` 先用工具和参数定位最近的 `post_tool`，再核对 `outcome` 和输出。指定 `since_event` 可限制检查范围。例如只认可最近一次改动之后的测试。需要每次都存在检查时设置 `always_require: true`。已有 `require_prior` 保留原语义，升级后请逐条决定是否切换。

不支持输出的客户端可能跳过依赖输出的规则。关键证据未知时默认放行。Scargate 不会主动查询 GPU，也无法从缺失事件推断重连或换卡。实际训练入口仍要独立确认设备。

其他规则可用 `count` 限制重复失败，`forbid_until` 等待解除信号，`applies_when` 限制工作区。暂停规则默认在下一条未重申暂停的用户消息或同一次激活下被拦两次后解除，分别由 `auto_release_on_followup` 和 `max_blocks_per_arm` 控制。

## 如何解释过去一次拦截

`scar explain <事件ID前缀> --json` 里有 `gate_source` 字段。编号不唯一时补全编号或加 `--gate <规则ID>`。

| 来源 | 含义 |
|---|---|
| `snapshot` | 使用决策时保存在本机账本中的执行条件，`gate_sha256` 标识其内容 |
| `legacy_current` | 旧记录没有快照，使用仍可用的当前规则重算 |
| `invalid_snapshot` | 快照无法通过校验，不计局部恢复 |

快照保留必要的匹配、适用范围和恢复条件，不包含原始纠错说明。规则模式可能包含本地路径或参数。内容摘要可用来检查一致性，无法证明记录从未被人为改写。后续的误拦反馈、目录状态和引擎版本仍可能影响解释。

`verified_save` 要求发生真实干预、同轮未发现绕过、有独立的成功恢复动作、正常收尾且未标记误拦。同一门禁不能重复认领同一次恢复。即使恢复了一个动作，其他部分仍可能违规或未完成。

## 误拦后的操作

1. 用 `scar feedback <规则ID> <事件ID> false_positive` 标记错误干预。
2. 用 `scar refine <规则ID>` 预览建议，检查消除多少误拦、损失多少已知恢复和哪些样本缺少证据。只对参与回放的样本检查是否新增命中。
3. 确认后用 `scar refine <规则ID> --apply`。原始文件备份到 `gate_history/`，操作写入 `refinements.jsonl`。需要恢复时使用 `--rollback`。项目规则加 `--project .` 并重新核对信任。
4. `scar review` 或 `scar reconcile` 会根据最近 10 个结果处理降级和退役。最多同时强制启用 15 条规则，全局规则优先。

## 客户端与隐私

| `--client` | 需要留意 |
|---|---|
| `claude`、`qoder` | 工具输入、输出和提示以客户端实际回传为准 |
| `codex` | 支持多文件补丁。项目级挂载需要核对客户端自己的 Hook 信任设置 |
| `antigravity` | 缺少执行输出时不能验证依赖标准输出的规则 |
| `dsh` | 核对 desktop、headless 或 home 配置。提示可能延迟到工具执行后，压缩历史需要可选依赖 |
| `cursor` | 历史能提供的阶段与实时 Hook 可能不同，留意未知会话 |

`scar trust .` 批准项目目录下规则的内容哈希。客户端自身的项目和 Hook 信任设置需要独立确认。陌生项目规则变更后会被跳过，全局规则仍能工作。

日常匹配和回测在本机运行。`mine`、`pin` 和 `doctor --repair` 可调用配置的外部模型或已登录 CLI。已知密钥、邮箱和主目录会尝试脱敏，但上下文可能包含代码或其他私人资料。使用 Codex CLI 或 Antigravity 做翻译时，工具调用是否完全禁用尚未验证。检查发送内容和客户端权限后再使用。
