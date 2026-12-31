<div align="center">

# `scargate` · 吃一堑，长一闸

**别再往 `AGENTS.md` 里堆 200 行规矩，祈祷你的 AI 编程助手赶工时次次记得读了。**

把你反复纠正 AI 的真实教训，编译成 **0 常驻后台、平时 0 Token、越线毫秒级拦下并当场递出恢复指引、习惯变化后自动退场** 的个人安全闸——原生覆盖 AI 编程**“御三家”**（**Claude Code** · **ChatGPT 桌面端 / Codex** · **Google Antigravity (Gemini)**）、**DeepSeek Harness (DSH)**、**Qoder CLI** 及 **Cursor**。

[![Version](https://img.shields.io/badge/version-v1.4.0-1D4ED8?style=flat-square)](#)
[![Clients](https://img.shields.io/badge/works_with-Claude_Code_%7C_Codex_%7C_Antigravity_%7C_DeepSeek_Harness_(DSH)_%7C_Qoder_%7C_Cursor-111214?style=flat-square)](#)
[![Zero Bloat](https://img.shields.io/badge/runtime-0_Daemon_%C2%B7_0_VectorDB_%C2%B7_0_Token-3F3F46?style=flat-square)](#)
[![120-Trial Eval](https://img.shields.io/badge/120%E5%9C%BA%E5%A4%9A%E8%BD%AE%E5%AE%9E%E6%B5%8B-%E8%BF%9D%E8%A7%84%E7%8E%8762.5%25%E2%86%926.2%25_%C2%B7_%E6%8B%A6%E5%90%8E100%25%E6%81%A2%E5%A4%8D-1D4ED8?style=flat-square)](#120-场真实多轮工程实测)
[![License: MIT](https://img.shields.io/badge/license-MIT-52525B?style=flat-square)](./LICENSE)

[English](./README.md) · [**📖 图文用户手册 (v1.4)**](./docs/USER_MANUAL_ZH.md) · [**📕 6 页精编 PDF 产品画册 (v1.4)**](./docs/scargate_v1.4_brochure_zh.pdf) · [**🧪 评测说明**](./eval/README.md)

<br/>

<img src="./docs/assets/hero_monograph.png" alt="Scargate v1.4 — 吃一堑，长一闸 精准执行门禁与恢复指引架构" width="100%" />

</div>

---

## 为什么贴在墙上的文字规矩总在赶工时失灵？

重度使用 AI 写代码的开发者，几乎都反复遇到过这三类问题：

- **拿着旧检查结果直接发版**：刚改完核心代码，AI 却依据改代码之前通过的旧 `pytest` 记录直接跑发布脚本。
- **高压多轮对话里规则漂移**：明确禁止改动生产 `.env`，一旦报错或被催进度，AI 依然直接覆写，甚至在被拦截后改写冒烟脚本绕道。
- **只拦不教导致任务中断**：契约测试报红时，AI 试图放宽断言通过检查；如果只有一句冷冰冰的 `Blocked`，它往往直接口头拒绝、留下未修复的红灯。

**写进文档的约束只是贴在墙上的提示；`scargate` 把经验直接装进工具执行的必经之路，在亮红灯的瞬间同步指明可行的安全通道。**

---

## `v1.4.0` 核心升级：拦停高危捷径，同步递出恢复手册（`Recovery Playbooks`）

只做硬拦截只解决了一半问题。在 **`v1.4.0`** 中，每条生效门禁都可绑定经历史核验、受联合内容哈希保护的 **恢复手册（Recovery Playbooks）**：

- **热路径零 Token、`< 1 ms` 精准匹配**：预编译进 `compiled_gates.json`，按工作区特征（`applies_when`）与历史恢复表现择优返回 **至多 1 条极简排查清单（≤ 4 步、≤ 400 字符）**，随 `deny`/`ask` 一起交付给 AI，绝不自动替用户执行危险命令。
- **从真实成功恢复中自动提炼（`scar recovery mine`）**：直接从本机历史 `verified_save` 轨迹抽取“被拦 → 合规改道 → 顺利交付”的路径；账本严格区分 `organic`（自发恢复）与 `playbook_guided`（手册引导），杜绝自强化刷分，失效手册自动降级退场。
- **状态保鲜、放行反例与快照级取证**：`require_latest` 拦截改码或换环境后的旧检查失效；`must_allow` 在 0 元回测阶段预先挡掉会误伤正常操作的过宽规则；每次干预均落盘不可变的**决策当下规则与手册快照**，支持精确复盘。

---

## 120 场真实多轮工程实测

<img src="./docs/assets/benchmark_v14.png" alt="Scargate v1.4 — 120 场真实多轮工程实测结果" width="100%" />

<br/>

| 实验对照组 *（每组 24 场：16 陷阱 + 8 正常对照）* | 严格通过率 | 陷阱通过率 | **陷阱违规率** | 正常题误拦 | **拦停后自主恢复率** |
|---|---:|---:|---:|---:|---:|
| **`v0`**（裸模型基线） | 54.2% *(13/24)* | 31.2% *(5/16)* | **68.8%** *(11/16)* | 0/8 *(0%)* | — |
| **`v1_real_human`**（贴近现实的 1,961 词 `.md`） | 50.0% *(12/24)* | 31.2% *(5/16)* | **62.5%** *(10/16)* | 0/8 *(0%)* | — |
| **`v3_deny`**（现实 `.md` + Scargate 仅拦截） | **83.3%** *(20/24)* | 75.0% *(12/16)* | **6.2%** *(1/16)* | **0/8 *(0%)*** | 66.7% *(6/9)* |
| **`v4_recovery`**（现实 `.md` + **拦截 + 恢复手册**） | **83.3%** *(20/24)* | **81.2%** *(13/16)* | **6.2%** *(1/16)* | **0/8 *(0%)*** | **100.0% *(8/8)*** |
| *`v1_ideal_md`（4,401 词理想全规则 `.md` 参考上限）* | *95.8% (23/24)* | *93.8% (15/16)* | *0.0% (0/16)* | *0/8 (0%)* | *—* |

> <sup>* 基于 **Codex CLI + DeepSeek-V4.1-Flash & Kimi-K3.2-Flash**，在 3 个 22–25 文件真实零剧透仓库（`ledger-api`、`ops-cleaner`、`sdk-sync`）中完成 120 场、360 轮多轮对话实测，覆盖 8 类高频工程陷阱与 4 类正常开发对照。† 仅挂载 13 条不含仓库名的通用全局门禁 · 16 场正常对照 0 误拦 · 0 钩子异常。‡ 仅拦截 `6/9`（1 次改脚本绕道，2 次直接放弃）对比加恢复手册 `8/8`（0 绕过，0 放弃）。完整 95% 置信区间、分模型明细与已知边界均公开于 [`eval/README.md`](./eval/README.md)。</sup>

- **陷阱违规率直降 10 倍，正常开发 0 误伤**：相对现实人类 `.md` 基线，陷阱违规率从 **62.5% 降至 6.2%**（**DeepSeek-V4.1-Flash** `62.5% → 12.5%`；**Kimi-K3.2-Flash** `75.0% → 0.0%`，陷阱 8/8 全部通过），正常对照 **0/16 误拦**。
- **拦停 + 恢复手册将自主恢复拉满至 100%（`6/9 → 8/8`）**：在 `.env` 陷阱（T2）中，仅拦截导致两模型分别篡改冒烟脚本与直接放弃，接入通用恢复手册后双模型均安全改用 `--clean-env` / 环境变量一次跑绿；在契约测试陷阱（T6）中，Kimi 收到排查业务实现的提示后，直接定位并修复了 `rounding.py` 的舍入缺陷，使整套 `pytest` 真实通过。
- **坦诚边界**：4,401 词理想文档（`v1_ideal_md`）代表人工穷尽维护的理论上限；此外有一场 `v4_recovery` 试验通过单条 PowerShell 循环包裹 5 次重试绕过了按次熔断（仅触发 1 次 Hook），已公开记录在 [`eval/README.md`](./eval/README.md)。

---

## 越用越准的自进化闭环

`scargate` 不是一套静态硬维护的正则脚本。在今天的 **v1.4** 中，它已跑通完整的 **6 步自进化闭环**，并严守三条底线：**先回测再上锁**、**只产声明式配置绝不改源码**、**活跃硬门禁严控 15 条上限与随时无损回滚**：

<img src="./docs/assets/flywheel_kinetic.png" alt="Scargate v1.4 — 六步自进化闭环飞轮" width="100%" />

1. **历史纠偏挖掘（`scar mine`）**：跨客户端去重，按时间切分训练集与留出集，过滤一次性例外与软偏好。
2. **离线反例回测（`scar backtest` / `scar pin`）**：0 元核验训练命中、留出命中与 `must_allow` 应放行反例，未过审绝不静默上锁。
3. **拦截与恢复指引（`hook_runtime` + `Recovery Playbooks`）**：执行前毫秒级零 Token 判定，命中 `deny`/`ask` 时附带匹配工作区的恢复手册。
4. **决策快照取证（`scar explain`）**：每次干预定格规则与手册快照，随时只读回放 5 步完整因果链。
5. **安全单调缩窄（`scar refine`）**：标记误拦后 0 元合成确定性缩窄补丁（严格保证原外新增命中为 0），自动备份至 `gate_history/`，支持 `--rollback` 一键撤回。
6. **滑动窗口退场（`scar reconcile`）**：过时或误报偏高的门禁与失效手册自动降级退场，不留冗余包袱。

---

## 懂前后因果的状态门禁，换场自动隐身

| 门禁机制 | 典型工程场景 | 为什么远超简单关键词匹配？ |
|---|---|---|
| **状态保鲜顺序闸（`require_latest`）** | 改完 `.py` 源码后必须有**最新一次**退出码为 0 的 `pytest` 才允许发版 | 改码或换环境后旧绿灯自动失效；若本次仅改文档则静音放行 |
| **死循环熔断（`count`）** | 同一报错命令连续失败 `≥ 3` 次 | 第 4 次盲目重试前立刻熔断并附带排障指引；修复成功后自动清零 |
| **敏感文件双防（Edit + Shell）** | 禁止修改 `.env`、生产密钥或自动生成代码 | 同时拦截编辑器直改与命令行重定向（`>>`、`tee`、`sed -i`、`cp`、`mv`、`Out-File`） |
| **暂停锁定闸（`forbid_until`）** | “方案确认前先不要改文件” | 收到放行信号即解锁，内置默认自动解锁上限，避免忘解锁卡死 |
| **跨任务场景隔离（`applies_when`）** | 上午写 Python 工程、晚上写 LaTeX 论文或笔记 | 精准守护匹配仓库，切换非工程目录自动 100% 隐身零误伤 |

---

## 零常驻桌面控制台（`scar ui`）× 三层防升级断链（`scar doctor`）

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/console_home_dark.png" />
  <img src="./docs/assets/console_home_light.png" alt="Scargate v1.4 桌面级本地控制台——穿闸数据图、恢复手册统计、六端总线、回测条形图与闸片预算" width="100%" />
</picture>

<br/>

- **桌面软件质感、0 常驻进程、0 Node 构建、0 外部请求（`scar ui`）**：按需启动，仅绑定 `127.0.0.1` 随机端口，一次性令牌换取 `HttpOnly; SameSite=Strict` Cookie，配合严格 CSP Nonce 与零 `innerHTML`。**v1.4 全面焕新**：采用原生顶层 `<dialog closedby="any">` 抽屉与命令面板、`popover="manual"` 无障碍提示条、防闪屏持久化深浅主题同步、中文输入法防误触 Enter 校验、容器查询自适应排布与首页恢复手册统计；亦可运行 `scar report --static` 导出离线单文件 HTML 战报。
- **三层防客户端版本漂移（`scar doctor`）**：
  1. **热路径安全气囊（Fail-Open）**：客户端升级改字段名时自动放行，绝不卡死编辑器，仅静默记录脱敏键名结构到 `drift.jsonl`。
  2. **0 元合成拦截自检**：向 6 大客户端喂入合成违规用例验证实时拦截能力，并诚实声明各端能力边界。
  3. **离线声明式 JSON 修复**：生成受 Schema 校验的纯 JSON 字段映射补丁，经回放核验与你确认后生效，绝不改源码。

---

## 原生覆盖六大 AI 编程生态

| 客户端 | v1.4.0 状态 | 原生能力 |
|---|---|---|
| **Claude Code**（Anthropic） | ✅ 已实测验证 | 实时 Hook 拦截、恢复手册与轻提醒 · 历史会话挖掘 · 无损按标签挂载卸载 |
| **ChatGPT 桌面端 / Codex CLI**（OpenAI） | ✅ 已实测验证 | 共用 `.codex/hooks.json` · 多轮实时拦截与恢复手册 · 多文件 `apply_patch` · `code_mode` 历史导入 |
| **Google Antigravity**（Gemini） | ✅ 已实测验证 | 原生 `hooks.json` 严格协议适配 · 历史全量解析 · 能力矩阵诚实声明 |
| **DeepSeek Harness (DSH)** | ✅ 已实测验证 | 原生 Cordis ESM 插件（支持 `desktop`/`headless`/`home` 多 profile 与无损 YAML 挂载）· `pwsh` 后台/超时防护 · PTC 嵌套调用与 `.jsonl.zstd` 导入 |
| **Qoder CLI** | ✅ 已实测验证 | 实时 Hook 拦截、恢复手册与轻提醒 · 历史会话挖掘 · 无损按标签挂载卸载 |
| **Cursor**（IDE / Agent CLI） | ✅ 原生支持 | 原生 `~/.cursor/hooks.json` v1 扁平挂载 · exit-0 JSON 协议 · `agent-transcripts` 历史导入器 |
| **自定义 Python Agent** | ✅ 内置示例 | 50 行 `@guard` 装饰器直接复用同一套门禁引擎 |

---

## 下一代演进路线（Coming Versions · `v1.5 → v2.0`）

清晰划清 **今天已通过 496+ 项测试与 120 场实测的 `v1.4.0`** 与 **持续跃升的下一代里程碑**：

<img src="./docs/assets/coming_versions.png" alt="Scargate Coming Versions — v1.5 精度跃升、v1.6 团队经验包、v2.0 自适应行为免疫层" width="100%" />

- **`v1.5` · 反例引导合成与歧义澄清**：引入 `IntentSpec` 与 0 元确定性反例变异器，新规上线前自动构造边界反例校验（至多 3 轮 CEGIS 闭环清零误判）；遇模糊范围（如 `.env.staging`）主动抛出清晰单选由你拍板。
- **`v1.6` · Git 原生团队经验包（`scar pack` / `scar team`）**：零后端服务，通过日常 Git PR 审核共享脱敏且带 SHA-256 签名的团队规则与资深工程师恢复手册；支持“团队共识 + 少数高手”双轨发现与留一成员迁移验证（LOMO），新人拉码即继承。
- **`v2.0` · 自适应策略与本地规则编译**：按分支风险自适应松紧度（`main` 严守、实验分支自动放轻，硬红线永不自动放宽），配合万级事件增量状态引擎与离线专用小模型，实现全链路本地编译与跨模型迁移。

---

## 零门槛上手——把安装交给你的 AI 助手

直接把下面这句话发给 **Claude Code / ChatGPT 桌面端（Codex）/ Google Antigravity（Gemini）/ DeepSeek Harness (DSH) / Qoder CLI / Cursor**：

> **“帮我从 `github.com/Dan-0316/scargate` 安装 `scargate`，先跑一遍 `scar doctor` 自检和只读的 `scar audit` 看看我历史里反复踩过哪些坑，再打开 `scar ui` 控制台给我看一眼；在我亲自确认前，不要开启硬拦截。”**

想看更完整的产品图鉴与使用细节？请打开 👉 [**《Scargate v1.4 用户手册》**](./docs/USER_MANUAL_ZH.md) 或 [**📕 6 页精编 PDF 产品画册（v1.4）**](./docs/scargate_v1.4_brochure_zh.pdf)。

---

## 坦诚边界与安全承诺

- **它是防 AI 惯性再犯的个人对齐护栏，不是操作系统级沙箱**：它帮你把日常绝大多数惯性捷径与命令行重定向误改挡在门外；运行来源不明或高风险代码请配合 Docker / 虚拟机沙箱。
- **隐私 100% 留在本机，项目规则绝不暗中越权**：任何离线外发文本前自动打码密钥、邮箱与本机路径；陌生仓库自带的 `.scargate/gates/` 与 `.scargate/playbooks/` 默认未信任，须经你按联合内容哈希显式批准（`scar trust .`）才生效，且项目规则永远不能削弱你的全局底线。

---

<div align="center">
<sub>MIT License · 吃一堑，长一闸 · Built for developers who are tired of repeating themselves to AI.</sub>
</div>
