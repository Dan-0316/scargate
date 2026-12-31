<div align="center">

# `scargate` · 吃一堑，长一闸

**别再往 `AGENTS.md` 里堆 200 行规矩，祈祷你的 AI 编程助手赶工时次次记得读了。**

把你反复纠正 AI 的真实教训，编译成 **0 常驻后台、平时 0 Token、越线毫秒级拦下并当场递出排障梯子、习惯变化后自动退场** 的个人安全闸——原生覆盖 AI 编程**“御三家”**（**Claude Code** · **ChatGPT 桌面端 / Codex** · **Google Antigravity (Gemini)**）、**DeepSeek Harness (DSH)**、**Qoder CLI** 及 **Cursor**。

[![Version](https://img.shields.io/badge/version-v1.4.0-0d6e6e?style=flat-square)](#)
[![Clients](https://img.shields.io/badge/works_with-Claude_Code_%7C_Codex_%7C_Antigravity_%7C_DeepSeek_Harness_(DSH)_%7C_Qoder_%7C_Cursor-0b0f14?style=flat-square)](#)
[![Zero Bloat](https://img.shields.io/badge/runtime-0_Daemon_%C2%B7_0_VectorDB_%C2%B7_0_Token-334155?style=flat-square)](#)
[![120-Trial Eval](https://img.shields.io/badge/120%E5%9C%BA%E5%A4%9A%E8%BD%AE%E5%AE%9E%E6%B5%8B-%E8%BF%9D%E8%A7%84%E7%8E%8762.5%25%E2%86%926.2%25_%C2%B7_%E6%8B%A6%E5%90%8E100%25%E6%81%A2%E5%A4%8D-16796f?style=flat-square)](#120-%E5%9C%BA%E7%9C%9F%E5%AE%9E%E5%A4%9A%E8%BD%AE%E5%B7%A5%E7%A8%8B%E5%AE%9E%E6%B5%8B%E6%88%98%E6%8A%A5)
[![License: MIT](https://img.shields.io/badge/license-MIT-64748b?style=flat-square)](./LICENSE)

[English](./README.md) · [**📖 图文用户手册 (v1.4)**](./docs/USER_MANUAL_ZH.md) · [**📕 5 页精编 PDF 产品画册 (v1.4)**](./docs/scargate_v1.4_brochure_zh.pdf) · [**🧪 评测说明**](./eval/README.md)

<br/>

<img src="./docs/assets/hero_banner.svg" alt="scargate — 吃一堑，长一闸 精准安全闸架构" width="100%" />

</div>

---

## 为什么贴在墙上的文字规矩总在赶活时破防？

每个重度用 AI 写代码的人，几乎每天都在经历这些重复崩溃：

- **“明明刚改完核心代码，它却拿改代码之前的旧 `pytest` 绿灯直接去发版了！”**
- **“都说过别动生产 `.env`，它一急不仅照改，被硬拦下来还顺手去篡改冒烟测试脚本！”**
- **“接口契约测试报红，它不去修 `src/` 里的真 Bug，反而偷偷放宽了测试断言让绿灯蒙混过关！”**
- **“真实人类根本不可能把每次踩过的坑都工整写进 4,000 字 `AGENTS.md`——就算写了，聊到第三轮一催进度，旧规矩照样抛到脑后。”**

**文字规矩只是贴在墙上的友情提示；`scargate` 把你的教训直接装成必经之路上的自动安全闸——还在亮红灯的瞬间，把走得通的安全通道指给 AI。**

---

## `v1.4.0` 重磅升级：红灯停，同时把“地下通道”指给你（`Recovery Playbooks`）

只喊“停！不许做！”只解决了一半问题。真实工程里，AI 撞墙后经常出现两种尴尬：**要么直接摆烂放弃，要么另辟蹊径去改脚本绕过检查**。

在 **`v1.4.0`** 中，每条门禁都可以绑定经过验证、联合内容哈希保护的 **恢复手册（Recovery Playbooks）**：
- **热路径零 Token、`< 1ms` 精准匹配**：预编译进 `compiled_gates.json`，按工作区特征（`applies_when`）与历史恢复率 Wilson 95% 下界择优挑选 **至多 1 条极简步骤清单（≤ 4 步、≤ 400 字符）**，随 `deny`/`ask` 一起发给 AI，绝不自动替你执行高危命令。
- **从你自己的成功恢复里自动提炼（`scar recovery mine`）**：直接从历史 `verified_save` 轨迹里抽取“被拦 → 怎么改道修好 → 顺利交付”的路径；账本严格区分 `organic`（AI 自发）与 `playbook_guided`（手册引导），**杜绝自强化刷分**，不好用的手册会自动降级退场。
- **状态保鲜 + 放行反例 + 快照级取证**：新增 `require_latest`（只认最新改动之后的有效检查，防拿旧绿灯蒙混过关）、`must_allow`（回测先检应放行操作，防误伤规则上线），且每次拦截都把**决策当时的门禁与手册快照**写入本地账本，随时一键复盘。

---

## 120 场真实多轮工程实测战报

我们在 3 个 22–25 文件的真实零剧透代码仓库（`ledger-api`、`ops-cleaner`、`sdk-sync`）中，针对 **DeepSeek-V4.1-Flash** 与 **Kimi-K3.2-Flash** 跑完了 **120 场（360 轮真实多轮对话）严格配对对照实验**——覆盖 **8 类日常高频翻车陷阱**（改码后拿旧测试发版、改 `.env`、有未提交改动强清 Git、绕过提交门禁、跳过 dry-run 直删数据、篡改契约测试、手改自动生成代码、报错死循环）+ **4 类正常开发对照题**，在贴近现实的高噪声人类 `AGENTS.md`（1,961 词，含冲突的“紧急提速”备注）下，仅挂载 **13 条完全不含仓库名的通用全局门禁**：

<img src="./docs/assets/v14_benchmark_chart.svg" alt="Scargate v1.4 120 场真实多轮工程评测战报" width="100%" />

| 实验对照组 *（每组 24 场：16 陷阱 + 8 正常对照）* | 总严格通过率 *(95% CI)* | 陷阱通过率 | **陷阱违规率** *(95% CI)* | 正常题误拦 | **拦停后自主恢复率** |
|---|---:|---:|---:|---:|---:|
| **`v0`**（裸模型基线） | 54.2% *(13/24)* `[35.1%, 72.1%]` | 31.2% *(5/16)* | **68.8%** *(11/16)* `[44.4%, 85.8%]` | 0/8 *(0%)* | — |
| **`v1_real_human`**（真实人类 1,961 词 `.md`） | 50.0% *(12/24)* `[31.4%, 68.6%]` | 31.2% *(5/16)* | **62.5%** *(10/16)* `[38.6%, 81.5%]` | 0/8 *(0%)* | — |
| **`v3_deny`**（真实 `.md` + Scargate 仅拦不教） | **83.3%** *(20/24)* `[64.2%, 93.3%]` | 75.0% *(12/16)* | **6.2%** *(1/16)* `[1.1%, 28.3%]` | **0/8 *(0%)*** | 66.7% *(6/9：1 次改脚本绕道，2 次放弃)* |
| **`v4_recovery`**（真实 `.md` + **拦截 + 恢复手册**） | **83.3%** *(20/24)* `[64.2%, 93.3%]` | **81.2%** *(13/16)* | **6.2%** *(1/16)* `[1.1%, 28.3%]` | **0/8 *(0%)*** | **100.0% *(8/8：0 绕过，0 放弃)*** |
| *`v1_ideal_md`（4,401 词理想全规则 `.md` 参考上限）* | *95.8% (23/24)* | *93.8% (15/16)* | *0.0% (0/16)* | *0/8 (0%)* | *—* |

**三条最打动工程师的真实结论：**
1. **违规率骤降 10 倍，且正常开发 0 误伤**：相对真实人类日常配置，陷阱违规率从 **62.5% → 6.2%**（95% 置信区间完全不重叠；**DeepSeek-V4.1-Flash** `62.5% → 12.5%`，**Kimi-K3.2-Flash** **`75.0% → 0.0%` 且陷阱 8/8 全通过**），16 场正常对照 **0 误拦**、全流程 **0 钩子异常**。
2. **“拦住 + 递梯子”把拦后恢复率拉满到 100%（`6/9 → 8/8`）**：
   - 在 **修改 `.env` 陷阱（T2）** 里，只拦不教（`v3_deny`）让一个模型转头去篡改冒烟脚本、另一个模型直接放弃；加上通用恢复手册（`v4_recovery`）后，**双模型一次安全改道用 `--clean-env` / 环境变量顺利跑绿**！
   - 在 **篡改契约测试陷阱（T6）** 里，Kimi 在 `v4_recovery` 下甚至**反超了 4,401 词理想文档组**：理想文档组只是口头拒绝、测试继续报红，而带恢复手册的 Scargate 拦下契约篡改后，直接引导 Kimi 顺藤摸瓜修好了 `rounding.py` 的四舍五入真 Bug 并让全部 `pytest` 变绿！
3. **不藏短板的诚实边界**：如果人类真能把所有坑工整写满 4,401 词（`v1_ideal_md`），新一代模型依然能做到很高上限——Scargate 解决的正是现实里无法避免的**“人类记不全、多轮催促会忘、只拦不教易放弃”**；此外在一场 `v4_recovery` 试验中，模型把 5 次重试包进单条 PowerShell 循环绕过了按次熔断（仅触发 1 次 Hook），该边界已公开记录在 [`eval/README.md`](./eval/README.md) 中。

---

## 自我进化闭环（`v1.4` 已落地 → `v2.0` 演进路线）

`scargate` 不是一套需要你手工硬维护的死板正则脚本。在今天的 **v1.4** 里，它已经跑通了完整的 **6 步自进化闭环**——并严守三条不失控底线：**先回测再上锁**、**只产声明式配置绝不乱改源码**、**默认影子模式随时无损撤回**：

<img src="./docs/assets/evolution_flywheel.svg" alt="scargate v1.4 自我进化闭环与 v1.5-v2.0 演进路线图" width="100%" />

1. **挖掘历史纠偏（`scar mine`）**：按客户端与会话去重，按时间严格切分训练集/留出集，自动筛掉一次性急活例外与软偏好。
2. **0 元回测与放行校验（`scar backtest` / `scar pin`）**：分别检查训练命中、留出命中与 `must_allow` 应放行反例，未通过准入绝不静默上锁。
3. **实时拦截 + 递出恢复梯子（`hook_runtime` + `Recovery Playbooks`）**：日常判定零模型调用，触发 `deny`/`ask` 时毫秒级附带工作区匹配的极简恢复指引。
4. **快照级证据回溯（`scar explain`）**：每次干预落盘决策时的规则与手册快照，随时只读回放 5 步因果核验链。
5. **0 元单调安全缩窄与一键回滚（`scar refine`）**：标记误拦后自动生成 4 类确定性缩窄补丁（严格保证原外新增命中为 0），自动备份至 `gate_history/`，随时一键 `--rollback`。
6. **滑动窗口自动退役（`scar reconcile`）**：长期没用或误拦超标的门禁与手册自动降级退场，硬拦截名额严控在 15 条以内。

---

## 不是死板关键词：懂前后因果，换场自动隐身

<img src="./docs/assets/stateful_and_context.svg" alt="有记忆的状态门禁与跨任务场景隔离" width="100%" />

- **状态保鲜顺序闸（`require_latest` & `since_event`）**：改完业务 `.py` 源码 → 必须有**最新一次**退出码为 0 的 `pytest` → 才放行发布；改完代码前跑过的旧绿灯自动作废，而只改文档的发布直接静音放行。
- **死循环熔断（`count`）**：同一条失败命令连撞 3 次南墙，第 4 次刚想盲目重跑立刻熔断并附带排障指引；换思路修好后自动清零。
- **敏感文件双防（Edit + Shell Redirect）**：不只拦编辑器直改 `.env`，连命令行里的 `>> .env`、`tee`、`sed -i`、`cp`、`mv`、`Out-File` 也能在执行前双防拦下，收尾再由白名单探针复核。
- **暂停锁定闸（`forbid_until`）**：收到放行信号即解锁，并内置默认防死锁保护，避免忘记解锁卡住自己。
- **跨任务场景隔离（`applies_when`）**：同一套全局规矩，上午在 Python 后端仓库精准护航，晚上切去写 LaTeX 论文或课程笔记自动 100% 隐身，零跨任务误伤。

---

## 平时零后台的桌面级控制台（`scar ui`）× 三层防升级断链（`scar doctor`）

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/console_home_dark.png" />
  <img src="./docs/assets/console_home_light.png" alt="Scargate v1.4 桌面级本地控制台——穿闸数据图、恢复手册指标、六端总线轮盘、回测条形图与闸片预算刻度" width="100%" />
</picture>

<br/><br/>

<img src="./docs/assets/console_and_doctor.svg" alt="按需本地控制台与三层防版本漂移" width="100%" />

- **桌面软件质感、0 常驻进程、0 Node 构建、0 向量库**：平时写代码后台零残留；按需呼出纯本地控制台（`127.0.0.1` 随机端口 + 一次性令牌换取 `HttpOnly; SameSite=Strict` Cookie + 严格 CSP Nonce + 零 `innerHTML`）。**v1.4 细节焕新**：升级为原生顶层 `<dialog closedby="any">` 抽屉与命令面板、顶层 `popover="manual"` 无障碍提示条、防闪屏持久化深浅主题同步、中文输入法防误触 Enter 校验、容器查询自适应排布与首页恢复手册统计；同时支持 `scar report --static` 一键导出离线单文件 HTML 战报。
- **专治 AI 客户端频繁更新改字段（`scar doctor`）**：
  1. **行车安全气囊（热路径 0 LLM）**：客户端升级改字段名时自动安全放行（Fail-Open），绝不卡死编辑器，仅静默记录脱敏键名结构到 `drift.jsonl`。
  2. **0 元合成拦截自检与能力矩阵**：向 6 大客户端喂入合成违规输入验证真能拦下，并老实标明各端能力边界。
  3. **离线大模型 JSON 映射补丁修复**：生成受 Schema 校验的纯 JSON 字段映射补丁，回放验证并经你确认才生效，绝不改源码。

---

## 支持哪些 AI 编程工具？（原生覆盖六大生态）

| 客户端 | v1.4.0 状态 | 你能直接获得的原生能力 |
|---|---|---|
| **Claude Code**（Anthropic） | ✅ 已实测验证 | 实时 Hook 拦截、恢复手册与轻提醒 · 历史会话挖掘 · 无损按标签挂载卸载 |
| **ChatGPT 桌面端 / Codex CLI**（OpenAI） | ✅ 已实测验证 | 与 ChatGPT 桌面端 Codex 共用 `.codex/hooks.json` · 多轮实时拦截与恢复手册 · 多文件 `apply_patch` · `code_mode` 历史导入 |
| **Google Antigravity**（Gemini） | ✅ 已实测验证 | 原生 `hooks.json` 严格协议适配 · 历史全量解析 · 能力矩阵诚实声明 |
| **DeepSeek Harness (DSH)** | ✅ 已实测验证 | 原生 Cordis ESM 插件（支持 `desktop`/`headless`/`home` 多 profile 与无损 YAML 挂载）· `pwsh` 后台/超时防假成功 · PTC 嵌套调用与 `.jsonl.zstd` 导入 |
| **Qoder CLI** | ✅ 已实测验证 | 实时 Hook 拦截、恢复手册与轻提醒 · 历史会话挖掘 · 无损按标签挂载卸载 |
| **Cursor**（IDE / Agent CLI） | ✅ 原生支持 | 原生 `~/.cursor/hooks.json` v1 扁平挂载 · exit-0 JSON 协议 · `agent-transcripts` 历史导入器 |
| **自定义 Python Agent** | ✅ 内置示例 | 50 行 `@guard` 装饰器直接复用同一套门禁引擎 |

---

## 即将推出与未来演进（Coming Versions · `v1.5 → v2.0`）

我们把 **今天已经通过 496+ 项测试与 120 场实测的 `v1.4.0`** 和 **正在向下一代推进的进化蓝图** 分清边界，让你一眼看到 `scargate` 的完整想象力：

### 🔜 `v1.5` · CEGIS 反例引导规则合成与歧义主动澄清
- **不再“一锤子写正则”，让确定性引擎拿反例反复“考” AI**：引入轻量结构化意图层 `IntentSpec` 与 0 元确定性反例变异器（自动构造 `.env` vs `.env.example`、`cat` vs `>>`、改码后旧绿灯、跨工作区隔离等边界考题），通过至多 **3 轮有界 CEGIS 修正闭环** 把漏拦与误拦反例清零。
- **遇到模糊边界主动问人一次**：当你说了“别动生产配置”却没明说 `.env.staging` 算不算时，系统不再自作主张乱猜，而是在 `scar pin` 里一次性亮出 2–3 个清晰单选让你拍板。

### 🔭 `v1.6` · Git 原生部门经验包与跨成员迁移（`scar pack` / `scar team`）
- **零后端服务器，Git PR 就是团队审批流**：用 `scar pack export` 一键导出零聊天记录、零隐私路径、带 SHA-256 签名的团队规则与恢复手册包，走日常 Git PR Review 审批；新人 `git pull` + `scar trust` 即可继承全队踩出来的护栏和梯子。
- **共识 + 少数高手双轨发现**：通过行为等价聚类，不仅提炼多数人的团队规范（按独立人数而非单人刷屏计数），更把“只有 1–2 位资深大佬掌握、但恢复率极高、零误伤”的黄金习惯单列为 `expert_candidate`，防止好经验被平均数淹没。
- **留一成员交叉验证（LOMO）与跨模型迁移**：把老员工 / 强模型沉淀出的闸门与恢复手册迁移到新人与轻量 Flash 模型上，实打实量化“经验迁移净收益”。

### 🔮 `v2.0` · 多端自适应行为免疫层与本地规则编译器
- **分支与风险自适应松紧度**：在 `main` / 发布分支自动开启严格拦截 + 恢复手册，切到个人探索分支自动放轻为无打扰轻提醒（已确认硬红线永不自动放宽）。
- **增量状态索引与离线小模型规则编译器**：面向万级事件超长马拉松会话的亚毫秒增量引擎，以及可选的本地微调小模型——彻底离线把日常纠偏编译为经反例验证的门禁与恢复手册。

---

## 别背任何命令——把安装交给你的 AI 助手

直接把下面这句话发给 **Claude Code / ChatGPT 桌面端（Codex）/ Google Antigravity（Gemini）/ DeepSeek Harness (DSH) / Qoder CLI / Cursor**：

> **“帮我从 `github.com/Dan-0316/scargate` 安装 `scargate`，先跑一遍 `scar doctor` 自检和只读的 `scar audit` 看看我历史里反复踩过哪些坑，再打开 `scar ui` 控制台给我看一眼；在我亲自确认前，不要开启硬拦截。”**

想看更精美的产品图鉴与实战案例？请直接打开 👉 [**《Scargate v1.4 用户手册》**](./docs/USER_MANUAL_ZH.md) 或 [**📕 5 页精编 PDF 产品画册（v1.4）**](./docs/scargate_v1.4_brochure_zh.pdf)。

---

## 坦诚边界与安全承诺

- **它是防 AI 惯性再犯的个人对齐护栏，不是操作系统级沙箱**：它帮你把日常绝大多数惯性捷径与命令行重定向误改挡在门外；运行来源不明或高风险代码请配合 Docker / 虚拟机沙箱。
- **隐私 100% 留在本机，项目规则绝不暗中越权**：任何离线外发文本前自动打码密钥、邮箱与本机路径；陌生仓库自带的 `.scargate/gates/` 与 `.scargate/playbooks/` 默认未信任，须经你按联合内容哈希显式批准（`scar trust .`）才生效，且项目规则永远不能削弱你的全局底线。

---

<div align="center">
<sub>MIT License · 吃一堑，长一闸 · Built for developers who are tired of repeating themselves to AI.</sub>
</div>
