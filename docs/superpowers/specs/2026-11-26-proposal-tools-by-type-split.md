# 提案工具按类型拆分 + 逐类闭环（2026-11-26）

状态：评审已吸收（oracle 对抗评审 r1，2026-11-26：P0×3 / P1×4 / P2×7 全部并入，见文中标记 [r1]）
分支：`refactor/proposal-tools-by-type`
Todo 源：[refactor] proposal工具按提案类型拆分，并按业务类型逐个梳理闭环

## 1. 背景与动机

`propose` 是提案通道唯一 LLM 写入口，其复杂度几乎全部集中在 `payload: dict`：

- **无类型面**：args 模型里 payload 是裸 `dict | None`，五类 schema 全在
  `_validate_payload`（~100 行手写校验）里运行期才拦——畸形 payload 走不到
  L1 pydantic，模型只能靠错误字符串重试。
- **双处校验平行演化**：同一套结构约束在工具层（`propose.py`）与执行器层
  （`executor.py` 各 `_merge_*`）各写一遍（执行器复算是 spec §5.2 v2a 的
  既定设计，保留；但工具侧手写校验可被 pydantic 模型取代）。
- **消费面按类型异质**：executor 按 `_HANDLERS` 分型、readback 按类型回读、
  console 详情把 payload 渲染成裸 JSON——类型语义在 UI 上不可读。
- **闭环断点**：`reminder` 无 executor handler——adopt 后永驻 `adopted`，
  每个执行器周期重复报「no handler」进 errors，提案永不终结。

## 2. 已定决策（用户拍板，2026-11-26）

| # | 决策 |
|---|------|
| D1 | LLM 工具面拆成 5 个强类型工具 `propose_{entity_index,relatedness,summary,errata,reminder}`，payload 用 pydantic 子模型；**旧 `propose` 工具删除，不留重定向桩** |
| D2 | MCP 外部通道**保持单 `propose` 工具签名不变**，实现改为直连服务层（不再经 `ProposeTool`） |
| D3 | bgagent `verbs:` 白名单**保持类型名**，内部映射到新工具（config 零迁移） |
| D4 | 工具白名单里的字面 `"propose"` 作**家族别名**展开为 5 个 `propose_*`（config 零迁移） |
| D5 | reminder 闭环收口 = **adopt 即 merged**（executor 加 no-op handler），不新增状态 |
| D6 | 退役三动词（link/correction/archive）的**内部工具面**重定向文案退役删除；**MCP 外部面保留重定向**（[r1 P0-3] 重定向字典迁入 schema 模块仅供 `_mcp_propose` 消费，外部行为零破坏）；各角色 prompt 与 config.example 对 propose 的引用本期同步改 |
| D7 | console 分型渲染范围 = **仅详情抽屉**（列表卡不动） |
| D8 | 全程不动 9888 运行服务（开发在 worktree；UI 预览另起临时端口 + 临时 vault） |

## 3. 设计

### 3.1 Schema 单一来源：`server/services/proposal_schema.py`（新）

放服务层（不在 agent.tools 包内）的理由：MCP 通道按 D2 直连服务层，不能
再 import 工具层；执行器复算保持原样不并入（v2a §5.2 既定双保险）。

```python
PAYLOAD_MODELS: dict[str, type[BaseModel]]   # 5 类型 → payload 模型
SOURCE_REF_REQUIRED: frozenset[str]          # entity_index/relatedness/summary/errata（reminder 除外）
RETIRED_REDIRECTS: dict[str, str]            # 退役三动词操作型重定向 [r1 P0-3]（仅供 _mcp_propose 消费，内部工具面不引用 [D6]）
def normalize_title(raw: str) -> str          # 自 propose.py 迁入（行为逐字保持）
def parse_payload(type_: str, payload: object) -> tuple[dict | None, str | None]
def check_source_refs(type_: str, refs: list[str]) -> str | None
```

**透传契约 [r1 P0-2]（违者必炸级）**：`parse_payload` 成功时返回的必须是
**原样传入的 payload dict**（绝不 `model_dump()` 回写）——abort-analyzer 的
条目级附加键（目标文件/分区/原文/新文，见 `server/prompts/abort-analyzer.md:17`
「校验器不拦多余键」）与现行为「原样 dict 落库」是承重契约；所有子模型
`model_config = ConfigDict(extra="allow")`。scalar 校验按现 `_scalar_error`
严格语义（bool 先判；`"42"` 不强制转 int、`1` 不算 str——**不做 lax 转换**，
用 `isinstance` 型校验器而非裸 `Union[int, str]`）。

**错误文案契约 [r1 P2-1]**：`parse_payload` / `check_source_refs` 的错误串
**逐字沿用现 `_validate_payload` 各型文案**（含 per-type source_refs 措辞如
"(the user note the entity is drawn from)"）。多缺陷输入的首个错误串型别
可能换位（source_refs 检查统一前置），审计族按单缺陷输入钉，此排序变化备案。

**实现选型 [r1 P2-4]**：summary 的 form 判别用 `model_validator`（不用
discriminated union）——pydantic 在 pyproject 是 transitive 依赖，不为此加
显式声明钉。

模型契约（与现 `_validate_payload` 逐条对齐，错误语义等价）：

- `EntityIndexPayload`：`entity` 非空；`attrs: dict[str, Scalar]` 非空且
  值恒标量（str/int/float/bool，str 非空白）；**`value` 键出现且无 `attrs`
  → 拒**（v1 prose 形态，D7 红线，错误文案点名替代形态）。
- `RelatednessPayload`：`target` 非空。
- `SummaryPayload`：`form: Literal["cache","report"]` + `body` 非空；
  report 形态 `assertions: [{text, refs: [非空 str, …], …}]` 非空且每条
  refs 非空（D8）。form 判别用 discriminated union 或 model_validator，
  实施自选，错误文案须点名 form 缺省/非法。
- `ErrataPayload`：`contradiction/candidate/rationale` 非空；`excerpts`
  ≥2 项，每项 `path`+`quote` 非空（`label?` 可选）。
- `ReminderPayload`：`body` 非空。

**标题归一迁移**：`normalize_title` 由 `services/proposals.create()` 内部
调用（title 参数进 create 即归一）。原契约「create 只收成品」修订为
「create 收原料并归一」——MCP 绕过工具层后这是唯一能一处兜住两通道的落点；
工具层不再预归一（输出行为不变，测试语义不变）。

### 3.2 工具面拆分：`server/agent/tools/propose_tools.py`（新单文件；`propose.py` 删）

5 个工具共享基类 `_ProposeToolBase`（类属性 `proposal_type`）：

- 通用参数：`title`（必填，归一由 create() 兜）、`source_refs`、
  `justification`；`payload` = 对应强类型子模型（L1 pydantic 直接拦畸形）。
- `_execute` 序列：verbs 门（`ctx.verbs` 非 None 且本类型 ∉ verbs → 列
  允许清单，文案仿现版）→ `check_source_refs` → `create` +
  `process_proposal` → `last_meta` 回执（与现行为一致）。
- **verbs 门收窄模型面**：bgagent 的注册 tools 在 run 组装时按
  `verbs ∩ 家族` 过滤（见 §3.3），故门本身只兜直连调用面（如 MCP 内部复用、
  未来新通道），双保险。
- retired 重定向字典从工具面删除（D6；外部面重定向迁 schema 模块，见 §3.1/§3.4）。
- `tools/__init__.py` 注册顺序：`ProposeTool()` 原位替换为 5 个
  `propose_*`（保持提案簇相邻）。
- **[r1 P2-3] 同次改动摘掉 `ProposeArgs` 两处重导出**：`tools/__init__.py`
  （import + `__all__`）与 `server/agent/__init__.py:35,73`——否则
  `server.agent` 包导入即全仓炸。

`SuggestionsGate._TERRITORY_ERROR` 文案同步：`propose(type, …)` 指引改为
家族措辞（`propose_summary` 等按业务类型选用）。

### 3.3 家族别名：`server/core/constants.py`

```python
PROPOSE_FAMILY = ("propose_entity_index", "propose_relatedness",
                  "propose_summary", "propose_errata", "propose_reminder")
PROPOSE_ALIAS = "propose"   # 白名单兼容别名（非注册工具名）
```

- `tools/__init__.py`：`expand_propose_family(tools, verbs)`——把
  `"propose"` 展开为 5 名（verbs 非 None 时与 verbs 交集收窄；交集外类型连
  模型面都不给；alias 与具体成员并存的白名单**去重** [r1 P2-2]）。
  `validate_ai_tools_whitelist` / `validate_bgagent_tools_whitelist`
  成员校验接受 `PROPOSE_ALIAS`。
- **[r1 P0-1] 主 agent 装配点**：`server/routes/agent.py:85` 的
  `[TOOL_REGISTRY[n] for n in ctx.ai_config.tools]` 必须在同次改动接
  `expand_propose_family(ctx.ai_config.tools, None)`——校验器认 alias 而
  装配器不认识 = 加载绿、聊天 KeyError（隐式信任面，违者必炸）。
  回归钉：ai.tools 含 alias 时 spec.tools 恒含 5 名。
- **[r1 P2-2 备案]** 家族成员 ∩ verbs = ∅ 时有效工具面可为空 → runner
  `filter_tools` 空集 fail-fast（整次运行 error）——从「运行期逐次拒」变
  「装配期 fail-fast」，属退化配置的更好行为，一句话备案。
- `config/bgagent.py` 合法性层（R5 禁 import agent 包，改 import
  core.constants）：`"propose" in tools` 两处判定扩为
  `{"propose"} ∪ PROPOSE_FAMILY 与 tools 有交`；「tools 含家族成员必配
  verbs」「家族与 write_doc 互斥」两铁律语义不变。
- `bgagent/runner.py`：run 有效 tools = `expand_propose_family(cfg.tools,
  cfg.verbs)`（模型面即收窄）；`ToolContext.verbs` 注入保持原样。
- `bgagent/readback.py::has_propose`：家族任一成员在 tools 即过闸。
- settings `_meta.tools` 自动含 5 新名（`sorted(TOOL_REGISTRY)` 派生，
  后端零代码改动）；**[r1 P1-1] SettingsPage.js 四处字面 `'propose'` 承重
  判定是本期的前端触点**（写域归 S3）：`bgConflict` 预检（:176）、保存时
  verbs 键注入条件（:199——tools 写具体 `propose_*` 后 verbs 编辑器消失 →
  PUT 键缺省=删除 → 后端 422 → UI 死循环）、verbs 编辑器渲染条件（:1459）、
  `TOOL_CN` 缺 5 新名（:235-241）。修法：`_meta` 增发 `propose_family`
  字段（镜像源先例），前端三判定改家族感知；互斥错误定位正则（:311）依赖
  加载器文案字面——加载器两铁律**错误文案字面保持不变**。钉：
  `test_web_ui_audit.py`（镜像常量 + 判定不吃字面 alias）。
  `_meta.verbs` 不变（仍 VALID_TYPES）。
- `list_proposals` / `get_proposal` / `adopt` / `reject` / `revive` 等读面
  与状态面**零改动**。

### 3.4 MCP 通道直连服务层

`_mcp_propose` 重写：不再 `ProposeTool().call(...)`，改为

1. retired 重定向（`RETIRED_REDIRECTS`，[r1 P0-3] 外部面语义保持）；
2. envelope：`type ∈ VALID_TYPES`（错误文案现版保持）；
3. `parse_payload`（schema 模块）；
4. `check_source_refs`；
5. `create(ledger_conn, …)` + `process_proposal`。

外部 MCP 工具签名、描述 docstring、trusted stamp（`write_source="mcp"`、
无 run_id、verbs 不限）全部不变；**成功回执
`proposal #N created → …(status: …)` 与 `Error: proposal database
unavailable…` 两串逐字保持 [r1 P2-6]**；校验错误字符串来源从手写校验换成
`parse_payload`（文案按 §3.1 逐字契约）——`test_mcp_gate` 的 retired 重定向
钉原样过，其余断言按新来源重对准。`mcp_server.py:91-92` 的
`McpExternalGate` 拒绝文案（指 propose + errata 示例）随单 propose 外部
签名保留仍为真，**勿顺手家族化 [r1 P2-7]**。

### 3.5 执行器：reminder no-op handler（D5）

`_HANDLERS["reminder"] = _merge_reminder`（函数体即 docstring：送达面 =
console 通知卡，零落地）。adopted 的 reminder 下周期 → merged（走
`advance` 正常记账 proposal_transitions）。模块 docstring 的 handler
coverage 与失败分节同步改写。已知边界备案：adopt 后 14 天窗口内被 expire
的 reminder 不受影响（expire 先于 executor 处理的是 awaiting_review 态）。

### 3.6 console 详情抽屉分型渲染（D7）

`ProposalsPage.js` 详情区 `payloadText` 裸 `<pre>` 替换为按类型模板
（列表卡、trail、动作钮全不动）：

- entity_index：属性表（field/value 行）+ source 行；
- relatedness：`source_refs[0] → payload.target` 双路径展示（复用现有
  ref 三态标识）；
- summary：form 徽标（cache/report）+ body 文本块；report 追加断言列表，
  每条 refs 逐条可点；
- errata：矛盾陈述 + 摘录列表（path+quote）+ 候选读法 + 理由——对齐执行器
  落地卡（`index/errata/<stem>.md`）的阅读顺序；
- reminder：body 文本块；
- 兜底：未知/退役类型（存量行）保持现裸 JSON 渲染（读面容错冻结约束在 UI
  的对应物）。

实现约束：纯前端 computed + 模板，无新端点；payload 缺字段逐层容错；
禁 Python 串 API 家族（casefold 红线）；`payload` 非 dict 防御。视觉细节
由 designer 泳道定稿，需用户浏览器确认后合入（不动 9888：临时端口 +
临时 vault 预览，截图送审）。

### 3.7 prompts / 配置样例 / 模型可见文案 / 文档同步（D6 + [r1 P1-4]）

- `system.md`：提案段改写——工具名家族化；退役三动词的「propose 会拒绝并
  说明替代」改为「已退役，工具面不存在」；
- `consolidator.md` / `proofreader.md` / `abort-analyzer.md` /
  `notes-organizer.md`：调用签名改为对应 `propose_*`（abort-analyzer 恒
  `propose_summary`）；
- `sentinel.md` / `narrator.md`：「不持 propose」措辞改为家族措辞；
- `config.example.yaml`：`tools:` 保留 `propose` 别名字样（兼容演示），
  注释注明可换写具体 `propose_*`；
- **[r1 P1-4] 模型可见工具描述**：`list_proposals.py:23` Field description
  的「propose 同步推进」改家族/泛称措辞（这是发给 LLM 的通道说明）；
- **[r1 P1-3] 功能测试泳道**：`tests/functional/mock_llm.py`（playbook 的
  `"propose"` tool_call 名与结果映射键改 `propose_summary`）、
  `tests/functional/config.example.fun.yaml`（consolidator 条目补显式
  `tools:` + `verbs:`——该条目现无 tools 键，叠「LLM 角色 tools 必填」
  既有雷，注释同步新世界观）、`tests/README.md` 两处；
- 文档索引面同步：`AGENTS.md` 架构行（tools/ 清单与计数）、`README.md`、
  `server/agent/README.md`、`server/config/README.md`、
  `server/bgagent/README.md`、`server/vault/db/README.md`、`GLOSSARY.md`、
  `services/proposals.py` 模块注释（「propose tool 返回重定向」D6 后成
  假话——注：MCP 面仍返回，注释改写为 schema 模块供 MCP 消费）；
- `docs/superpowers/specs/2026-11-21-interrupt-memory-pipeline.md` 等法源
  文档**不回写**（历史法源，追加修订记录即可，本期不动）。

## 4. 逐类闭环审计（梳理结论 + 本期处置）

| 类型 | 轨 | 链路 | 断点/洞 | 处置 |
|------|----|------|---------|------|
| entity_index | auto | propose→adopted→executor→`index/entities.md`→merged | source_refs 不验存在性（AGENTS.md 已核实缺口，红线备案位） | 本期不动（超范围）；表内备案 |
| relatedness | auto | propose→adopted→executor→relatedness 边→merged | ignored 对偶过滤已闭（D12/D13）；端点隐私已闭 | 已闭合 |
| summary | review | propose→awaiting→adopt→executor→机器区文件→merged | 槽覆盖有 pre-image 兜底 | 已闭合 |
| errata | review | propose→awaiting→adopt→executor→卡→merged | 槽占用需人工删旧卡重 adopt（已知、有出路，v2b 唯一名演进位） | 本期不动；详情分型渲染降低误 adopt |
| reminder | review | propose→awaiting→adopt→**∅** | **永驻 adopted + 每周期重复报错** | **no-op handler，adopt 即 merged** |
| （存量退役型） | — | 读面容忍、executor park failed | — | 不变 |

## 5. 兼容与迁移

- **零 config 迁移**：`tools: [propose]` + `verbs:` 原样有效（D3/D4）。
- **零 DB 改动**：无 schema 变更；存量行（含退役型）读面行为不变。
- **MCP 外部契约不变（[r1 P0-3] 精确化）**：工具名/签名/描述不变；retired
  型仍返回操作型重定向（迁 schema 模块）；成功回执与 DB 不可用文案逐字
  保持；仅「envelope/结构错误」两族的措辞来源变化（文案按 §3.1 逐字契约）。
- **旧 `propose` 调用面**：内部模型若幻觉调用，得 runtime 级 unknown tool
  错误（无桩，D6 拍板）；prompt 同步改兜住。
- 部署序列无要求（无运行态格式变化）。

## 6. 不变量与回归钉

新增/重对准：

1. `test_agent.py` 期望工具全集 → 家族 5 名替换 `propose`。
2. `test_proposals.py` / `test_proposals_validation_audit.py`：分型工具
   等价用例（每类的合法/非法 payload、verbs 门、source_refs 门、title
   归一经 create）；退役重定向用例改写为「内部工具面无 retired 入口」
   语义。**[r1 P0-2] 新增透传钉**：带未知附加键的 summary/entity_index
   payload，落库 payload 与传入逐键相等。**[r1 P2-1] 文案钉**：各型错误
   串关键子串逐字保持。
3. `test_suggestions_validation.py`：gate 文案断言（"propose" 子串仍过）。
4. `test_mcp_gate.py`：`_mcp_propose` 直连路径 + 错误文案重对准；
   `test_mcp_propose_retired_type_redirects` **原样保持** [r1 P0-3]。
5. `test_config_legal_layer.py`：家族成员/别名两形的 verbs-required 与
   write_doc 互斥 fail-fast（加载器错误文案字面不变，SettingsPage :311
   正则依赖）。
6. `test_readback.py`：家族成员过闸、无家族不过闸。
7. `test_executor.py`：reminder adopted→merged、无 errors 行；存量
   「no handler for reminder」断言反转。
8. **[r1 P1-2] `test_abort_signals.py`**：L956+/L1000+ config 值字面不变
   即过；`test_abort_analyzer_verb_gate`（直构 ProposeTool）**重写为分型
   工具直调**——每型工具 + ctx.verbs 含/不含本型两态，这是 D3 语义的
   最终落点钉。
9. **[r1 P1-2] `test_invariants_v2.py`**（propose→executor 全链路）与
   **[r1 P1-2] `test_archive_proposal.py`**（整份文件是退役重定向行为钉）
   按新语义改写/删除。
10. **[r1 P0-1] `test_routes_agent` 家族（或就近文件）**：ai.tools 含
    alias 时装配出的 spec.tools 恒含 5 名。
11. `test_prompt_consistency.py`：config.example 与 prompt 对齐断言扩展。
12. console 渲染钉（test_proposals_page.py 家族）：5 类模板存在 + 存量退役
    型 JSON 兜底 + 无 Python 串 API。
13. **[r1 P1-1] `test_web_ui_audit.py`**：SettingsPage 家族感知判定 +
    `TOOL_CN` 5 新名 + 不吃字面 alias。
14. `test_architecture.py` 若含工具计数/注册面断言 → 同步。
15. **[r1 P1-3] `tests/functional/`**：mock playbook `propose_summary` +
    fun config tools/verbs 补齐（功能泳道如真跑则必须绿）。

## 7. 风险

1. 家族别名是三处语义（白名单校验、run 工具面、readback 门）的同一心智
   模型——漏一处即角色哑火；以上述测试家族钉死。
2. MCP 错误文案漂移对外部客户端提示语的影响（可接受，已备案）。
3. payload pydantic 化后模型面 schema 更严格——对**新调用**是收紧（与现
   运行期校验同语义），无存量数据风险。
4. 执行器 merge-time 复算与新 schema 的双源漂移风险仍在（v2a 设计使然）：
   schema 模块头部注明对应关系，merge-time 面本期不动。
5. [r1 P2-5 备案] reminder 终态化后 `/api/memory/status` by_status 的
   adopted→merged 存量口径迁移、readback open_counts 随之下降——均为
   正向修正；监控页截图评审时勿当 bug。
6. [r1 P2-2 备案] 家族 ∩ verbs = ∅ 且其余工具为空 → 装配期 fail-fast
   （原为运行期逐次拒）；退化配置边界，接受。

## 8. 回滚面

分支独立、无 DB 变更、无配置迁移——回滚 = 不合入分支。

## 9. 实施勘误记录（S5，2026-11-27）

1. `expand_propose_family` 实现落 `tools/tool.py`，`tools/__init__.py` 再导出
   收口（spec §3.3 写「__init__ 建函数」系位置口径，行为契约不变）。
2. S1 曾漏两件事，S5 补齐：**白名单成员校验吃 PROPOSE_ALIAS**
   （validate_ai/bgagent 两处 + 报错文案尾注 alias 说明 +
   `test_config_validator_relocation` 三态钉）——此缺口会让真网
   `tools: [propose]` 在装配期被拒，即 D4 零迁移承诺破口。
3. AGENTS.md 架构行计数按代码事实取 **20 tools**（旧清单漏数
   recall_feedback_stats）。
4. S7（用户后补拍）：relatedness 详情卡箭头改 `↔` 并注记
   「边不分向（来源 = 观察自的笔记）」——关系本体无序（D13），
   source/target 仅记录观察向。
5. 已知角落（本期未动，备案）：live 边反向重提会各存一行（upsert 方向
   敏感），读面按 pair 收口；ignored 对偶过滤为双向。
