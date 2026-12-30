<div align="center">

# `scargate` · 吃一堑，长一闸

**别再往 `AGENTS.md` 里堆 200 行规矩，祈祷你的 AI 编程助手次次记得读了。**

把你反复纠正 AI 的真实教训，编译成 **0 常驻后台、平时 0 Token、越线毫秒级拦下、习惯变化后自动退场** 的个人安全闸——原生覆盖 AI 编程**“御三家”**（**Claude Code** · **ChatGPT 桌面端 / Codex** · **Google Antigravity (Gemini)**）、**DeepSeek Harness (DSH)**、**Qoder CLI** 及 **Cursor**。

[![Version](https://img.shields.io/badge/version-v1.2.1-0d6e6e?style=flat-square)](#)
[![Clients](https://img.shields.io/badge/works_with-Claude_Code_%7C_Codex_%7C_Antigravity_%7C_DeepSeek_Harness_(DSH)_%7C_Qoder_%7C_Cursor-0b0f14?style=flat-square)](#)
[![Zero Bloat](https://img.shields.io/badge/runtime-0_Daemon_%C2%B7_0_VectorDB_%C2%B7_0_Token-334155?style=flat-square)](#)
[![License: MIT](https://img.shields.io/badge/license-MIT-64748b?style=flat-square)](./LICENSE)

[English](./README.md) · [**📖 在线图文用户手册 (v1.2.1)**](./docs/USER_MANUAL_ZH.md) · [**📕 6 页编辑风 PDF 产品画册 (v1.2.1)**](./docs/scargate_v1.2_brochure_zh.pdf)

<br/>

<img src="./docs/assets/hero_banner.svg" alt="scargate — 吃一堑，长一闸 精准安全闸架构" width="100%" />

</div>

---

## 为什么贴在墙上的文字规矩总失效？

每个重度用 AI 写代码的人，几乎每天都在经历这些重复崩溃：

- **“改完业务代码没跑通 `pytest`，怎么又直接去跑发布脚本了？”**
- **“上周刚骂过别直接动 `.env` 和密钥配置，换个仓库（或换条命令行重定向）怎么又忘了？”**
- **“同一条报错命令你都连撞 4 次南墙了，能不能停下来先查文档？”**
- **“把 `AGENTS.md` 越写越长到 200 行，每轮白烧几千 Token，一赶急活儿照样破防，切去写论文笔记还会被无关规矩乱管。”**

**文字规矩只是贴在墙上的友情提示；`scargate` 把你的教训直接装成必经之路上的自动安全闸。**

---

## 自我进化闭环（`v1.2` 已落地 → `v2.0` 演进路线）

`scargate` 不是一套需要你手工硬维护的死板正则脚本。在今天的 **v1.2** 里，它已经跑通了完整的 **6 步自进化闭环**——并严守三条不失控底线：**先回测再上锁**、**只产声明式配置绝不乱改源码**、**默认影子模式随时无损撤回**：

<img src="./docs/assets/evolution_flywheel.svg" alt="scargate 自我进化闭环与演进路线图" width="100%" />

1. **挖掘历史纠偏。** `scar mine` 按客户端和会话 ID 去重，再按 UTC 开始时间切分。只有较早的训练集用于生成候选和核对引用。
2. **检验是否复发。** `scar pin` 和 `scar review` 分别显示训练集与留出集命中。普通挖掘规则需跨至少两个会话复发，硬门禁还需命中留出集。未通过准入时，批阅需要二次确认才能强制启用。
3. **本地执行。** 各客户端可分别设为影子或强制模式。实时判定与回测共用匹配器，日常拦截不调用模型。
4. **严格记功与证据回溯（`scar explain`）。** 真正拦截后，必须在同一轮正常结束前有成功恢复证据，期间没有绕过，也未被标记为误拦。任意一次拦截/命中都可以用 `scar explain <event_id>` 或控制台抽屉只读回放完整的 5 步核验链。
5. **0 元单调安全缩窄与一键回滚（`scar refine`）。** 标记确认的误拦后，`scar refine <gate_id>` 自动生成 4 类确定性缩窄候选（排除路径、路径收窄、排除目录/工作区类型、命令/排除正则），严格校验 **新增原外命中为 0** 且保护已有挽救，应用前自动把原规则备份至 `gate_history/`，随时可 `scar refine <gate_id> --rollback` 精确回滚。
6. **自动降级退场。** `scar review` 或 `scar reconcile` 按账本原始顺序评估近期表现。最多启用 15 条门禁，全局规则优先。

---

## 不是死板关键词：记住前后因果，换场自动隐身

<img src="./docs/assets/stateful_and_context.svg" alt="有记忆的状态门禁与跨任务场景隔离" width="100%" />

- **前置顺序闸（Sequence）**：改完 `.py` 源码 → 必须先过 `pytest` → 才放行发布/提交；若本次只改了文档，直接静音放行。
- **死循环熔断（Count）**：同一条失败命令连撞 3 次南墙，第 4 次刚想盲目重跑立刻熔断叫停；一旦换思路修好，计数自动清零。
- **敏感文件双防（Edit + Shell Redirect）**：不只拦编辑器直改 `.env`，连命令行里的 `>> .env`、`tee`、`sed -i`、`cp`、`mv`、`Out-File` 也能在执行前双防拦下，收尾再由白名单探针复核。
- **暂停锁定闸（Forbid Until）** 在收到放行信号后解锁。默认情况下，未重申暂停的后续用户消息也会解锁，每次锁定最多由该规则拦截两次。
- **跨任务场景隔离（`applies_when`）**：同一套全局规矩，上午在 Python 后端仓库精准护航，晚上切去写 LaTeX 论文或课程笔记自动 100% 隐身，零跨任务误伤。

---

## 懂分寸的三轨分流：红线、习惯、口味各归其位

| 你的反馈类型 | 举个例子 | `scargate` 怎么处理 |
|---|---|---|
| **轨道 A · 硬红线** | 禁改 `.env`、没测禁发版、防 3 次报错死循环 | 经历史回测验真后编译成带状态 **`deny` / `ask`** 门禁 |
| **轨道 B · 工程小习惯** | “这个仓库统一用 `uv`，别再裸敲 `pip`” | 编译成 **`hint` 轻提醒**：平时 0 Token，刚要敲 `pip` 那一刻塞 1 行提醒（每会话最多一次） |
| **轨道 C · 软偏好与急活例外** | “用大白话举例” / “这次急着交先跳过测试” | 风格喜好诚实收入 **个人软偏好卡（未强制）**；一次性急活例外自动过滤，绝不当成永久铁律 |

---

## 平时零后台的桌面级控制台（`scar ui`）× 三层防升级断链（`scar doctor`）

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/console_home_dark.png" />
  <img src="./docs/assets/console_home_light.png" alt="Scargate v1.2 桌面级本地控制台——穿闸数据图、四端总线图、回测条形图与闸片预算刻度" width="100%" />
</picture>

<br/><br/>

<img src="./docs/assets/console_and_doctor.svg" alt="按需本地控制台与三层防版本漂移" width="100%" />

- **桌面软件质感、0 常驻进程、0 Node 构建、0 向量库**：平时写代码后台零残留；按需呼出纯本地控制台（仅监听 `127.0.0.1` 随机端口 + 一次性启动令牌换取 `HttpOnly; SameSite=Strict` Cookie + 严格脚本/样式 CSP Nonce + 零 `innerHTML`），也支持一键导出同款视觉的单文件离线 HTML 战报：
  - **总览艺术看板**：深矿蓝数据驱动矢量穿闸图、动态检测纯 SVG 客户端轮盘（仅纳入本机已安装客户端，且仅用户批准强制生效后点亮连接，其余保持灰色）、45° 斜切训练/留出回测双色条形图、15 片精密金属闸片预算刻度；
  - **高效软件工作流**：可折叠 224px 主/子菜单侧栏、全局 `Ctrl+K` 命令与事件 ID 秒查面板、540px 侧滑 **证据时间轴抽屉**（标记误拦后直达缩窄方案）、单方案 **缩窄代码审查**（带备份与回滚命令一键复制）、以及居中式 **立规矩编辑器**（改动输入自动标过期防误存）。
- **算力 100% 归你自己**：日常拦截、回测、证据核验、缩窄与体检全程 **0 Token、纯本地免费运行**；只有离线挖规矩或翻译新规矩时，自由接入你自己的 OpenAI 兼容 API（DeepSeek / 通义 / Ollama 等）或复用本机已登录 CLI，外发前自动打码密钥、邮箱与本机路径。
- **专治 AI 客户端频繁更新改字段（`scar doctor`）**：
  1. **行车安全气囊（热路径 0 LLM）**：客户端升级改字段名时自动安全放行（Fail-Open），绝不卡死编辑器，仅静默记录脱敏后的键名结构到 `drift.jsonl`。
  2. **0 元合成拦截自检与能力矩阵**：向所有客户端喂入合成违规输入验证真能拦下，并老实标明各客户端支持与不支持的能力边界，绝不静默失效。
  3. **本机大模型 JSON 映射补丁修复**：离线按需生成受严格 Schema 校验的纯 JSON 字段映射补丁，先拿异常样本回放自测、经你确认才生效，**绝不让 AI 乱改程序源码**。

---

## 支持哪些 AI 编程工具？（原生覆盖六大生态）

| 客户端 | v1.2.1 状态 | 你能直接获得的原生能力 |
|---|---|---|
| **Claude Code**（Anthropic） | ✅ 完整支持 | 实时 Hook 拦截与轻提醒 · 历史会话挖掘 · 无损按标签挂载卸载 |
| **ChatGPT 桌面端 / Codex CLI**（OpenAI） | ✅ 完整支持 | 已实测 Codex `0.180`（与 ChatGPT 桌面端 Codex 共用 `.codex/hooks.json`）· 实时 Hook 拦截与提醒 · 多文件 `apply_patch` · `code_mode` 历史导入 |
| **Google Antigravity**（Gemini） | ✅ 完整支持 | 原生 `hooks.json` 严格协议适配 · 历史全量解析 · 能力矩阵诚实声明 |
| **DeepSeek Harness (DSH)** | ✅ 完整支持 | 原生 Cordis ESM 插件（支持 `desktop`/`headless`/`home` 多 profile 与无损 YAML 挂载）· 已实机通过 `DS-V4.1Flash-1214` E2E · 后台/超时 `pwsh` 严格防假成功 · PTC 嵌套调用与 v4 `.jsonl.zstd` 导入 |
| **Qoder CLI** | ✅ 完整支持 | 实时 Hook 拦截与轻提醒 · 历史会话挖掘 · 无损按标签挂载卸载 |
| **Cursor**（IDE / Agent CLI） | ✅ 原生接入 | 原生 `~/.cursor/hooks.json` v1 扁平挂载 · exit-0 JSON 协议 · JSON 字符串 `tool_output` / 后台 Shell 防护 · `agent-transcripts` 历史导入器 |
| **自定义 Python Agent** | ✅ 内置示例 | 50 行 `@guard` 装饰器直接复用同一套门禁引擎 |

---

## 演进路线图（Roadmap · Coming Soon）

我们把 **今天已经测通可用的能力** 和 **下一阶段的自进化路线** 划分得清清楚楚，不画空饼、不混淆现状：

### ✅ `v1.2.1` · 已上线（Live Now）
- 跨端历史会话挖掘（覆盖御三家 **Claude Code / ChatGPT 桌面端 Codex / Google Antigravity (Gemini)**、**DeepSeek Harness (DSH)**、**Qoder CLI** 与 **Cursor**）与 `AGENTS.md` 关联体检
- 0 元时间切分历史回测（`≥2` 会话复发门槛）与一句话立规矩（`scar pin`）
- 带状态门禁引擎（顺序闸、死循环熔断、暂停锁定、命令行重定向双防、`applies_when` 场景隔离，以及单调排除原语 `exclude_path_globs` / `exclude_cwd_globs` / `exclude_command_regex`）
- **证据链回溯（`scar explain` & `GET /api/explain`）**：只读 5 步核验依据、事件前缀秒查、409 多候选消歧与脱敏事件时间轴
- **0 元单调安全缩窄与回滚（`scar refine`）**：基于已确认误拦生成 4 类确定性缩窄方案（严格保证原外新增命中为 0），自动备份至 `gate_history/`、`refinements.jsonl` 留档并支持一键 `--rollback`
- **桌面级本地控制台（`scar ui`）与静态 HTML 战报（`report.py`）**：专属 `Scargate` 矢量图标与艺术字、主/子菜单侧栏、数据驱动穿闸图与动态客户端轮盘、`Ctrl+K` 命令面板、证据时间轴抽屉、严格 CSP Nonce + 纯 Cookie 鉴权
- 三轨抗噪分流 + 严格 5 条件 `Verified Saves` + 滑动窗口自动退役 + `scar doctor` 三层防版本漂移

### 🔜 `v1.3 – v1.5` · 即将推出（Coming Soon）
- **Skill 恢复技能沉淀**：把“被拦下后 AI 反复用同一套有效步骤修好”的排障路径，提炼成极简按需微指南，下次拦截时直接附带递给 AI，减少来回摸索轮数。
- **跨端配置同步**：在六个客户端间同步前，预览规则变更和各端的能力差异。

### 🔮 `v2.0` · 探索中（Exploring）
- **团队签名门禁包市场**：按后端工程、ML/GPU 训练卫生、安全合规等场景，一键安装带内容哈希签名的 `.scargate` 规则包。
- **分支自适应松紧度**：在 `main` / 发布分支自动开启严格护航，切到个人实验分支自动降为轻量提醒。
- **多模型回放竞技场**：标准化多角色真实任务回放评测，量化不同模型接入个人护栏后的真实挽救率与 Token 节省。

---

## 别背任何命令——把安装交给你的 AI 助手

可以把下面这句话发给 **Claude Code / ChatGPT 桌面端（Codex）/ Google Antigravity（Gemini）/ DeepSeek Harness (DSH) / Qoder CLI / Cursor**。

> **“帮我从 `github.com/Dan-0316/scargate` 安装 `scargate`，先跑一遍 `scar doctor` 自检和只读的 `scar audit` 看看我历史里反复踩过哪些坑，再打开本地控制台给我看一眼；在我亲自确认前，不要开启硬拦截。”**

想看更详细的图文功能图鉴？请直接打开 👉 [**《scargate v1.2.1 完整用户手册》**](./docs/USER_MANUAL_ZH.md) 或 [**📕 6 页编辑风 PDF 产品画册（v1.2.1）**](./docs/scargate_v1.2_brochure_zh.pdf)。

---

## 坦诚边界与安全承诺

- **它是防 AI 惯性再犯的个人对齐护栏，不是操作系统级沙箱**：它帮你把日常绝大多数惯性失误与命令行重定向误改挡在门外；运行来源不明或高风险代码请配合 Docker / 虚拟机沙箱。
- **隐私 100% 留在本机，项目规则绝不暗中越权**：任何离线外发文本前自动打码 API Key、邮箱与本机路径；陌生仓库自带的 `.scargate/` 规则默认未信任，须经你按内容哈希显式批准才生效，且项目规则永远不能削弱你的全局底线。

---

<div align="center">
<sub>MIT License · 吃一堑，长一闸 · Built for developers who are tired of repeating themselves to AI.</sub>
</div>
