# Vault 文档上下文注入 context_docs（2026-12-04，rev2）

> rev2 = oracle 评审（r1）后修订：once 档裁撤、登记面第四处补登、off/回滚语义修正。评审处置记录见 §11。

## 1. 背景与动机

`server/prompts/system.md` 现有两行「见[[个人记忆]]」「见[[AGENTS]]」，靠模型自觉调 `read_doc` 兑现。`tests/test_prompt_consistency.py::test_system_prompt_kernel_present` 的注释自陈这是「无机制兜底，缺席半静默」的过渡锚：指针断线 = 主 agent 记忆失明，而产出仍「正常」，人未必察觉。

本次升级：把这两篇 vault 根文档（`个人记忆.md`、`AGENTS.md`，现各约 1.4KB）从「提示词指针」升级为「harness 注入」——由服务端读出内容直接进入模型上下文，指针义务退役、归机制。（外部方法论佐证：vault `3-资源/Agent工程/提示词反模式.md`——关键规则必须在模型外部由机制执行，prompt-only enforcement 是反模式。）

## 2. 已定决策（用户拍板，2026-12-04）

- **D1 时机可配**：配置两档 `off | live`，默认 `live`。（原三档含 once「会话初一次性」，r1 评审指出其对存量会话整场不生效、once→live 双份、且 live 的去重语义已覆盖其全部卖点，用户裁定裁撤，进 §10 演进位。）
- **D2 范围**：仅主聊天通道（`routes/agent.py` 装配面）。bgagent 各角色 prompt 独立策展，不在本期。
- **D3 开关**：`config.yaml` ai 段字段 + 设置页 AI 卡下拉。
- **D4 off = 零注入**：不注入内容，也**不**注入指针或任何兜底文案。`system.md` 删两节后，off 档**新建会话**的模型完全不知记忆文档存在——用户明示接受该盲区。语义边界（r1 修正）：off 只停**新**注入；append-only 铁律下，存量会话历史中已注入的行继续随上下文进模型（含陈旧版本），直到会话删除或新建。
- **D5 标记行一物两用**：注入正文剥 YAML frontmatter，首行标记 `[个人记忆]` / `[维护指南]`。标记既是机器识别柄（§3.3），也是对模型的唯一身份说明；除此之外零附加描述、零引导语。已知债（r1 备案）：真实用户消息若恰以标记前缀开头，恢复时被误渲染为折叠条、计数/标题豁免误伤——概率极低，接受。
- **D6 UI 可见性 = A+B**：聊天面板头部静态徽标（A）+ 历史记录折叠条（B）。
- **D7 截断**：正文超 `read_doc_max_chars` 截断并加尾标 `…（截断）`（防模型把截断当全文）。

## 3. 设计

### 3.1 配置面

- `ai.context_docs: str`，值域 `{off, live}`，默认 `live`。
- `server/config/ai.py` dataclass 加字段；`server/config/core.py` 解析 `ai_raw.get("context_docs", "live")` 并校验值域，非法值 raise，错误消息以 `ai.context_docs` 开头——设置页保存路径在 config 同目录 tmp 上跑真加载器、不过零落盘，是既有承重机制（设置页 spec 铁律①），本字段直接搭这趟车。
- `server/routes/settings.py`：`_AI_KEYS` 白名单加 `context_docs`；GET ai 段 raw 直通自动带出（r1 核实现状属实）。
- `config.example.yaml` ai 段加字段与一行中文注释（两值语义；off=不注入）。调度元语不进模型上下文——注释只给人看。
- 生效路径：保存 → 既有 `_get_agent` 读侧代际重建（设置页 spec 铁律②），下一条消息即新档位。live 档对存量会话即时生效（UserReminder 每轮现渲染，代际重建后新装配的 reminder 直接作用于恢复历史）——此为 live 相对 once 的关键优势，也是裁撤 once 的依据之一。

### 3.2 注入类（`server/agent/reminders.py`）

共享渲染 helper（模块内私有）：

1. 读 `<vault_dir>/<文件名>`（utf-8）；缺失/不可读 → 返回 `None`（静默跳过）。
2. 隐私判定：命中隐私读边界（复用 `core/privacy` 现成谓词，与 `routes/agent.py::_privacy_hit` 同判据）→ 返回 `None`，不注入、不提路径、不泄露存在性。
3. 剥 YAML frontmatter（文件开头 `---` 围栏）。
4. 正文超 `max_chars`（= spec 既有 `read_doc_max_chars` 预算）截断，加尾标 `…（截断）`。
5. 拼装载荷：`标记行\n正文`。

两篇文档各自独立渲染、独立注入、独立去重（记忆常变、指南罕变，合并注入会让指南跟记忆白白重注）。

**live 档**：`UserReminder` 子类（构造时传 vault_dir/max_chars/privacy/label/文件名），每轮 `chat()` 起点渲染：
- `last_injected(messages)`：反向扫 role=user 且 content 以标记前缀开头的行，取最近一条；
- 与前次注入逐字相同 → 跳过；不同（含文档被 agent 自己写改）→ 追加新版。append-only，绝不改写/删除既有消息——前缀缓存语义与 `DocPathUserReminder` 同族。
- 正确性注记：若文档改回某个**更早**已注入过的版本，本轮扫描只比最近一条 → 会再追注一份重复内容。可接受（罕见、代价一份正文、语义无害）；不做全史去重（§10）。

**off 档**：不产生任何 reminder 实例（装配面直接不给）。

**装配**（`routes/agent.py::_build_agent_spec`）：按 `ctx.ai_config.context_docs` 分派。live 的两条 UserReminder 排在 `DocPathUserReminder`、`ProposalUserReminder` 之后；`TimeSystemReminder` 原位不动。

### 3.3 框架行登记面（单前缀 → 前缀集合）

注入行是 role=user 框架行，一切「用户消息」识别面必须认识新前缀，漏登即病（外点守卫同族教训，`docs/superpowers/specs/2026-11-25-proposals-page-design.md` §4 红线纪律）。全集（r1 修订：第四处原判「不动」系核实错误——其 blob 读的是主聊天会话历史）：

| 消费面 | 现状 | 本期 |
|---|---|---|
| `reminders.py` 类 `_PREFIX` | 单前缀（去重） | 新类各自定义标记前缀 |
| `server/vault/db/sessions.py` `REMINDER_PREFIX` | 单常量（会话计数豁免 + 标题选取跳过） | 改 `REMINDER_PREFIXES` 元组，含 `[当前打开:`、`[个人记忆]`、`[维护指南]` |
| `server/templates/js/utils/chatRestore.js` `REMINDER_PREFIX` | 单常量（恢复渲染隐藏） | 改前缀数组；新前缀渲染折叠条（§3.5-B），`[当前打开:` 维持全隐藏 |
| `server/bgagent/interrupts.py` `_is_framework_user` | 认 `[当前打开:`（import sessions 常量） | **要动**：import 改元组 + 排除新前缀。其 `_blob` 消费主聊天会话消息（session_id 源自 RunHub 写入 `chat_abort_log` 的中止行）——漏登则注入正文被当用户话语：扭曲 abort 信号因果结构，且**个人记忆全文被拼进 blob 送往 bgagent 的独立模型端点**（红线 7「出域必须可知」违例）。既有守门人：`tests/test_abort_signals.py` blob 契约① |

分层红线不破：`sessions.py` 不 import agent 层；一致性由同源钉从「三处同源」翻转为「**四处**集合同源」钉（`tests/test_db.py` 现钉字面量处 + `test_abort_signals.py`）。实施时 grep `startswith(` 与 `[当前打开` 复核无第五处识别面。

### 3.4 `context_inject` 帧（live 档实时可见）

live 档实际发生追注时（首轮注入或内容变化），`Agent.chat()` 在 runtime 循环前 yield 事件：

```json
{"type": "context_inject", "label": "个人记忆", "content": "<标记行+正文全文>"}
```

- 仅在**实际注入**时发（去重跳过则无帧）；两篇各一帧。
- RunHub seq 缓冲/边界回放天然覆盖（r1 核实：`_drive` 对任意 `ev.type` 入 buffer 通用打 seq；`chatEvents.js` default 分支忽略未知型，前向兼容；snapshot 前缀与帧回放无双折叠条叠加）——断线重连 snapshot/cursor 路径可见，无需新机制。
- 帧 content 与持久化行同源同文，前端不二次组装。
- **帧序钉（r1 P2-1）**：live 实时路径 `user_message` 帧先于 `context_inject` 帧（`_drive` 先 emit 用户行，chat() 后 yield），UI 呈「气泡→条」；恢复路径持久化行序注入在前，呈「条→气泡」；模型上下文序 = 后者。两序均接受，各自钉死，不为齐序动 `_drive` 时序。

### 3.5 UI（A+B）

**A 头部徽标**：聊天面板头部，`mode ≠ off` 时显示「已注入：个人记忆 · 维护指南」，tooltip 注档位语义（会话内热更新）。mode 取自 `GET /api/settings` 的 `ai.context_docs`。刷新语义（r1 P2-3 修正）：面板挂载拉一次；设置保存**不**触发聊天面板 remount，故须经 appState 版本号/刷新事件显式联动——不承诺「既有重载语义」自动覆盖。徽标绑**配置档位**而非实际注入态（缺文件/隐私跳过时仍显示）——已知局限，实际态上报列 §10 演进位。

**B 历史折叠条**：`chatRestore.mapHistory` 把注入行渲染为细灰折叠条「个人记忆已注入」（默认收起，点开看正文）；`[当前打开:` 维持全隐藏不变。识别规则：user 行 content 以标记前缀开头。**负向面（r1 P1-3 备案）**：mapHistory 今天整体丢弃 system 行——本期不新增 system 分支（once 已裁撤，无 system 注入行），须加负向钉「普通 system 行（主提示词/时间行）绝不产折叠条」。多次注入（历史各版本）各留一条折叠条——忠实历史，不合并。实时路径经 `context_inject` 帧落同款折叠条（`chatEvents.js` 分发器加分支，node 可直 import 测）。

### 3.6 `system.md`

删「## 个人记忆」「## 维护指南」两节，其余逐字不动。体积棘轮（<1000）不动。

### 3.7 设置页下拉（r1 P2-4 补登）

AI 卡下拉「记忆与指南注入」两选项（不注入 / 会话内热更新）。**label 红线**：含 select 的字段容器必须 `div.st-field` + `label[for]`/`aria-labelledby`（AGENTS.md「label 容器内禁放 labelable 后代」），不得照抄纯 input 型 `label.st-field` 结构。

## 4. 兼容与迁移

- 存量会话历史无新前缀行，计数/恢复零扰动。
- 默认 `live`：升级即生效（这正是升级目的），无需配置动作。
- off 语义边界（r1 修正，同 D4）：off 只停新注入，存量会话保留已注入内容（含陈旧版本）进上下文；「模型完全不知」仅对新会话成立。
- off 档**不等于**升级前行为（旧行为 prompt 内有指针）——D4 明示接受。

## 5. 安全与隐私

- 注入读面尊重隐私读边界（§3.2-2）：命中即不注入、帧与折叠条皆无、不泄露存在性。红线 5 在注入面即「harness 也是一个读面」的落实。
- 出域：注入使文档内容必然进入模型上下文——与既有 read_doc 路径同出域面，非新增外送通道；云端端点出域台账（egress_log）既有机制覆盖。**唯一新增出域风险 = abort blob 搬运（§3.3 第四处），已列为必改登记面。**
- 红线 4：本机制是数据面搬运，不承担保护义务；保护逻辑不得写进被注入文档的措辞。

## 6. 不变量与回归钉

1. 两档装配钉：off → 无注入 reminder；live → 两条 UserReminder 且排位在 DocPath/Proposal 之后。
2. 加载器钉：默认 `live`；非法值 raise 且消息以 `ai.context_docs` 开头。
3. 渲染钉：标记行逐字（`[个人记忆]` / `[维护指南]`）、frontmatter 已剥、截断带尾标、缺文件 → None、隐私命中 → None。
4. live 去重钉：相同跳过、变化追加、不改写历史。
5. 帧钉：仅实际注入发帧、两篇各一帧；回放**双源**——buffer 存活期经 RunHub 回放可得，超期（retain 600s 后）唯一来源 = 持久化行经 mapHistory。
6. 集合同源钉：`reminders.py` 前缀 ↔ `sessions.py` `REMINDER_PREFIXES` ↔ `chatRestore.js` 前缀数组 ↔ `interrupts.py`（import 同源），四处字面量互钉。
7. 计数/标题钉：新前缀 user 行不计入会话摘要、不作标题。
8. 恢复钉：折叠条映射（user 行）；`[当前打开:` 仍全隐藏；**负向钉**：system 行绝不产折叠条；帧→折叠条纯函数测；帧序两态各钉（live「气泡→条」、恢复「条→气泡」）。
9. blob 钉（r1 P0 新增）：`InterruptsReporter._blob` 输出不含任何 `REMINDER_PREFIXES` 前缀行。
10. prompt 钉翻转：`system.md` 不再含「个人记忆」「维护指南」指针字样；「旁白」正向钉保留；体积棘轮不动。

## 7. 风险

- **token 成本**：live 每会话约 +1.5~2K tokens（两篇现体量）；文档增长由 `read_doc_max_chars` 截断兜底。
- **off 盲区**：off 档新会话模型不知记忆存在（D4 拍板，非缺陷）；存量会话保留旧注入（D4 语义边界）。
- **登记面遗漏**：r1 已纠一处（interrupts.py）；残余风险 = 未来新增「用户消息」识别面漏登。§3.3 grep 复核 + 钉 6/9 兜底。
- **标记前缀撞车**：真实用户消息恰以标记前缀开头 → 误折叠/误豁免（D5 备案，接受）。
- **徽标滞旧**：设置保存后到下次联动刷新前徽标可能示旧档（§3.5-A 显式联动后收敛）。

## 8. 回滚面

配置层：`context_docs: off` 立即停新注入（存量历史保留，见 §4；prompt 指针不复活）。代码层：git revert 即回到指针时代；无 schema 迁移、无数据写面变更。**revert 残留如实登记（r1 P1-2）**：存量注入行仍在会话历史里——旧版 `sessions.py` 单常量会将其计为用户消息并可能**选作会话列表标题**（live 注入行排在首条真实用户消息之前），恢复渲染成普通用户气泡；属列表面可见污染，非数据损坏，新会话即净，旧会话可删。

## 9. 改动面清单

后端：`server/config/ai.py`、`server/config/core.py`、`config.example.yaml`、`server/routes/settings.py`、`server/agent/reminders.py`、`server/agent/agent.py`（chat 帧 yield）、`server/routes/agent.py`、`server/vault/db/sessions.py`、`server/bgagent/interrupts.py`、`server/prompts/system.md`。
前端：`server/templates/js/utils/chatRestore.js`、`server/templates/js/utils/chatEvents.js`、`server/templates/js/components/AIChatPanel.js`（徽标 + 刷新联动）。
测试：新增 `tests/test_context_docs.py`；翻转 `tests/test_prompt_consistency.py::test_system_prompt_kernel_present`；扩 `tests/test_db.py` 同源钉（四处集合版）；扩 `tests/test_abort_signals.py`（blob 排除钉）；`tests/test_web_ui_audit.py` 恢复/帧行为扩测（含 system 负向钉）。

## 10. 演进位（不做，备案）

- **once 档**（会话初一次性注入）：r1 裁撤。复活须知三债——仅对新建会话生效（`Agent.__init__` 仅空历史 seed）、once→live 双份（UserReminder 去重扫不到 system 行）、system 行渲染需 mapHistory 新开分支。
- 实际注入态上报（缺文件/隐私跳过反映到徽标）。
- per-doc 独立档位（现两篇同档）。
- bgagent 通道注入（各角色按需）。
- 全史去重（§3.2 注记的罕见重复追注）。

## 11. 评审勘误记录（oracle r1，2026-12-04）

- **P0-1**：§3.3 原表将 `interrupts.py` 判「不动（bgagent 不收本注入）」——核实错误，其 blob 读主聊天会话。rev2 已改为必改面 + 钉 9 + 改动面补登。
- **P1-1**：once 对存量会话 no-op、once→live 双份 → 用户裁定裁撤 once（D1 两档化）。
- **P1-2**：off/回滚的存量历史残留语义 → D4/§4/§8 如实修正（含 revert 后标题污染范围与自愈性）。
- **P1-3**：mapHistory 整体丢弃 system 行 → once 既裁，本期不开 system 分支，补负向钉（§3.5-B、钉 8）。
- **P2 处置**：帧序倒挂→接受并双钉（§3.4）；前缀撞车→D5/§7 备案；徽标刷新→§3.5-A 显式联动；label 红线→§3.7；钉 5 回放双源→已改。
- **核实为真免复审**：配置面白名单/GET 直通/tmp 校验/代际热生效搭车属实；RunHub 任意帧型入 buffer + chatEvents 未知型前向兼容属实；代际重建对恢复历史不重复 seed 属实。
