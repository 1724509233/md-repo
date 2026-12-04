# Vault 文档上下文注入 context_docs（2026-12-04）

## 1. 背景与动机

`server/prompts/system.md` 现有两行「见[[个人记忆]]」「见[[AGENTS]]」，靠模型自觉调 `read_doc` 兑现。`tests/test_prompt_consistency.py::test_system_prompt_kernel_present` 的注释自陈这是「无机制兜底，缺席半静默」的过渡锚：指针断线 = 主 agent 记忆失明，而产出仍「正常」，人未必察觉。

本次升级：把这两篇 vault 根文档（`个人记忆.md`、`AGENTS.md`，现各约 1.4KB）从「提示词指针」升级为「harness 注入」——由服务端读出内容直接进入模型上下文，指针义务退役、归机制。

## 2. 已定决策（用户拍板，2026-12-04）

- **D1 时机可配**：注入时机做成配置三档 `off | once | live`，默认 `live`。
- **D2 范围**：仅主聊天通道（`routes/agent.py` 装配面）。bgagent 各角色 prompt 独立策展，不在本期。
- **D3 开关**：`config.yaml` ai 段字段 + 设置页 AI 卡下拉。
- **D4 off = 零注入**：不注入内容，也**不**注入指针或任何兜底文案。`system.md` 删两节后，off 档模型完全不知记忆文档存在——用户明示接受该盲区。
- **D5 标记行一物两用**：注入正文剥 YAML frontmatter，首行标记 `[个人记忆]` / `[维护指南]`。标记既是机器识别柄（§3.3），也是对模型的唯一身份说明；除此之外零附加描述、零引导语。
- **D6 UI 可见性 = A+B**：聊天面板头部静态徽标（A）+ 历史记录折叠条（B）。
- **D7 截断**：正文超 `read_doc_max_chars` 截断并加尾标 `…（截断）`（防模型把截断当全文）。

## 3. 设计

### 3.1 配置面

- `ai.context_docs: str`，值域 `{off, once, live}`，默认 `live`。
- `server/config/ai.py` dataclass 加字段；`server/config/core.py` 解析 `ai_raw.get("context_docs", "live")` 并校验值域，非法值 raise，错误消息以 `ai.context_docs` 开头——设置页保存路径在 config 同目录 tmp 上跑真加载器、不过零落盘，是既有承重机制（设置页 spec 铁律①），本字段直接搭这趟车。
- `server/routes/settings.py`：ai 允许键白名单（§ALLOWED）加 `context_docs`；GET ai 序列化带出。
- `config.example.yaml` ai 段加字段与一行中文注释（三值语义；off=不注入）。调度元语不进模型上下文——注释只给人看。
- 生效路径：保存 → 既有 `_get_agent` 读侧代际重建（设置页 spec 铁律②），下一条消息即新档位，无新机制。

### 3.2 注入类（`server/agent/reminders.py`）

共享渲染 helper（模块内私有）：

1. 读 `<vault_dir>/<文件名>`（utf-8）；缺失/不可读 → 返回 `None`（静默跳过）。
2. 隐私判定：命中隐私读边界（复用 `core/privacy` 现成谓词，与 `routes/agent.py::_privacy_hit` 同判据）→ 返回 `None`，不注入、不提路径、不泄露存在性。
3. 剥 YAML frontmatter（文件开头 `---` 围栏）。
4. 正文超 `max_chars`（= spec 既有 `read_doc_max_chars` 预算）截断，加尾标 `…（截断）`。
5. 拼装载荷：`标记行\n正文`。

两篇文档各自独立渲染、独立注入、独立去重（记忆常变、指南罕变，合并注入会让指南跟记忆白白重注）。

**once 档**：`SystemReminder` 子类（构造时传 vault_dir/max_chars/privacy/label），render 输出上述载荷；agent 既有机制包进 `<system-reminder>` 成为 system 行，会话初始化一次性注入，会话期内不更新。

**live 档**：`UserReminder` 子类，每轮 `chat()` 起点渲染：
- `last_injected(messages)`：反向扫 role=user 且 content 以标记前缀开头的行，取最近一条；
- 与前次注入逐字相同 → 跳过；不同（含文档被 agent 自己写改）→ 追加新版。append-only，绝不改写/删除既有消息——前缀缓存语义与 `DocPathUserReminder` 同族。
- 正确性注记：若文档改回某个**更早**已注入过的版本，本轮扫描只比最近一条 → 会再追注一份重复内容。可接受（罕见、代价一份正文、语义无害）；不做全史去重。

**off 档**：不产生任何 reminder 实例（装配面直接不给）。

**装配**（`routes/agent.py::_build_agent_spec`）：按 `ctx.ai_config.context_docs` 分派。live 的两条 UserReminder 排在 `DocPathUserReminder`、`ProposalUserReminder` 之后；`TimeSystemReminder` 原位不动。

### 3.3 框架行登记面（单前缀 → 前缀集合）

注入行是 role=user 框架行，一切「用户消息」识别面必须认识新前缀，漏登即病（外点守卫同族教训）。全集：

| 消费面 | 现状 | 本期 |
|---|---|---|
| `reminders.py` 类 `_PREFIX` | 单前缀（去重） | 新类各自定义标记前缀 |
| `server/vault/db/sessions.py` `REMINDER_PREFIX` | 单常量（会话计数豁免 + 标题选取跳过） | 改 `REMINDER_PREFIXES` 元组，含 `[当前打开:`、`[个人记忆]`、`[维护指南]` |
| `server/templates/js/utils/chatRestore.js` `REMINDER_PREFIX` | 单常量（恢复渲染隐藏） | 改前缀数组；新前缀不再「全隐藏」而是渲染折叠条（§3.5-B） |
| `server/bgagent/interrupts.py` 框架行 join | 认 `[当前打开:` | **不动**（bgagent 不收本注入，核实结论） |

分层红线不破：`sessions.py` 不 import agent 层；一致性由同源钉测试从「三处同源」翻转为「集合同源」钉（`tests/test_db.py` 现钉字面量处）。实施时 grep `startswith(` 与 `[当前打开` 复核无第五处识别面。

### 3.4 `context_inject` 帧（live 档实时可见）

live 档实际发生追注时（首轮注入或内容变化），`Agent.chat()` 在 runtime 循环前 yield 事件：

```json
{"type": "context_inject", "label": "个人记忆", "content": "<标记行+正文全文>"}
```

- 仅在**实际注入**时发（去重跳过则无帧）；两篇各一帧。
- RunHub seq 缓冲/边界回放天然覆盖（断线重连 snapshot/cursor 路径可见），无需新机制。
- once 档不发帧（注入发生在 agent 初始化、system 行，UI 可见性由徽标 + 恢复折叠条覆盖）。
- 帧 content 与持久化行同源同文，前端不二次组装。

### 3.5 UI（A+B）

**A 头部徽标**：聊天面板头部，`mode ≠ off` 时显示「已注入：个人记忆 · 维护指南」，tooltip 注档位语义（会话内热更新 / 会话开始注入一次）。mode 取自 `GET /api/settings` 的 `ai.context_docs`（面板挂载时拉一次；设置保存后页面既有重载语义刷新）。徽标绑**配置档位**而非实际注入态（缺文件/隐私跳过时仍显示）——已知局限，实际态上报列为演进位。

**B 历史折叠条**：`chatRestore.mapHistory` 把注入行渲染为细灰折叠条「个人记忆已注入」（默认收起，点开看正文），替代对这两个前缀的全隐藏；`[当前打开:` 维持全隐藏不变。识别规则：
- user 行：content 以标记前缀开头（live 档）；
- system 行：解包 `<system-reminder>` 后首行以标记前缀开头（once 档）。

多次注入（历史各版本）各留一条折叠条——忠实历史，不合并。实时路径经 `context_inject` 帧落同款折叠条（`chatEvents.js` 分发器加分支，node 可直 import 测）。

### 3.6 `system.md`

删「## 个人记忆」「## 维护指南」两节，其余逐字不动。体积棘轮（<1000）不动。

## 4. 兼容与迁移

- 存量会话历史无新前缀行，计数/恢复零扰动。
- 默认 `live`：升级即生效（这正是升级目的），无需配置动作。
- off 档**不等于**升级前行为（旧行为 prompt 内有指针）——D4 明示接受；回滚面 = git revert，非配置回退。

## 5. 安全与隐私

- 注入读面尊重隐私读边界（§3.2-2）：命中即不注入、帧与折叠条皆无、不泄露存在性。红线 5（索引/读面三点）在注入面即「harness 也是一个读面」的落实。
- 出域：注入使文档内容必然进入模型上下文——与既有 read_doc 路径同出域面，非新增外送通道；云端端点出域台账（egress_log）既有机制覆盖。
- 红线 4：本机制是数据面搬运，不承担保护义务；保护逻辑不得写进被注入文档的措辞。

## 6. 不变量与回归钉

1. 三档装配钉：off → 无注入 reminder；once → 两条 SystemReminder；live → 两条 UserReminder 且排位在 DocPath/Proposal 之后。
2. 加载器钉：默认 `live`；非法值 raise 且消息以 `ai.context_docs` 开头。
3. 渲染钉：标记行逐字（`[个人记忆]` / `[维护指南]`）、frontmatter 已剥、截断带尾标、缺文件 → None、隐私命中 → None。
4. live 去重钉：相同跳过、变化追加、不改写历史。
5. 帧钉：仅实际注入发帧、两篇各一帧、RunHub 回放可得。
6. 集合同源钉：`reminders.py` 前缀 ↔ `sessions.py` `REMINDER_PREFIXES` ↔ `chatRestore.js` 前缀数组，字面量互钉。
7. 计数钉：新前缀 user 行不计入会话摘要、不作标题。
8. 恢复钉：折叠条映射（user 行 / system 解包行）；`[当前打开:` 仍全隐藏；`chatEvents` 帧→折叠条纯函数测。
9. prompt 钉翻转：`system.md` 不再含「个人记忆」「维护指南」指针字样；「旁白」正向钉保留；体积棘轮不动。

## 7. 风险

- **token 成本**：live/once 每会话约 +1.5~2K tokens（两篇现体量）；文档增长由 `read_doc_max_chars` 截断兜底。
- **off 盲区**：off 档模型不知记忆存在（D4 拍板，非缺陷）。
- **登记面遗漏**：第五处「用户消息」识别面若漏登，症状 = 注入行被当用户话语（计数虚增/归因污染）。§3.3 的 grep 复核 + 钉 6 兜底。
- **once 档解包脆弱**：`<system-reminder>` 包装文案若变，折叠条识别失效——同源钉覆盖包装字面量。

## 8. 回滚面

配置层：`context_docs: off` 立即停注入（prompt 指针不复活，见 §4）。代码层：git revert 即回到指针时代；无 schema 迁移、无数据写面变更（注入行随会话历史自然存续，revert 后 chatRestore 旧版将其当普通 user 行——可接受的短暂粗糙，历史数据无损）。

## 9. 改动面清单

后端：`server/config/ai.py`、`server/config/core.py`、`config.example.yaml`、`server/routes/settings.py`、`server/agent/reminders.py`、`server/agent/agent.py`（chat 帧 yield）、`server/routes/agent.py`、`server/vault/db/sessions.py`、`server/prompts/system.md`。
前端：`server/templates/js/utils/chatRestore.js`、`server/templates/js/utils/chatEvents.js`、`server/templates/js/components/AIChatPanel.js`。
测试：新增 `tests/test_context_docs.py`；翻转 `tests/test_prompt_consistency.py::test_system_prompt_kernel_present`；扩 `tests/test_db.py` 同源钉；`tests/test_web_ui_audit.py` 恢复行为扩测。

## 10. 演进位（不做，备案）

- 实际注入态上报（缺文件/隐私跳过反映到徽标）。
- per-doc 独立档位（现两篇同档）。
- bgagent 通道注入（各角色按需）。
- 全史去重（§3.2 注记的罕见重复追注）。
