# 提示词与工具面审计修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 2026-11-24 审查定稿的 16 条提示词↔实现脱节缺陷（`issues/2026-11-24-agent-prompt-tool-audit.md`，下称「审计清单」#N），使 8 份提示词、工具面、示例配置三者口径一致。

**Architecture:** 代码面只动三处（list_proposals 工具行为、propose 的 errata 校验、recent_changes 描述文案），全部在既有工具/校验层内收敛，不触 ledger/状态机/服务层；提示词面按 v2a 现实重写 5 个文件；新增一个「口径一致性」回归钉测试文件把提示词↔配置互斥陈述用 grep 断言锁死。

**Tech Stack:** FastAPI + SQLite + pytest；提示词为 markdown（中文文案）。

**Spec:** `issues/2026-11-24-agent-prompt-tool-audit.md`（本计划逐条对应其 #1-#16 与修复优先级 1-6）

## Global Constraints

- 测试基线：`pytest tests/ -v` 全绿才许提交（当前 main 全量绿）。
- 提示词与工具描述文案一律中文（与现存文案一致）；工具 Field description 允许中英混排但本计划统一中文（recent_changes 现有英文描述仅做枚举补全，不翻译整句）。
- 不引入新依赖；不触 `ledger` / `apply_change` / 状态机 TRANSITIONS。
- `config.example.yaml` 的 tools 白名单必须能在工具注册表解析（启动 fail-fast），narrator 新增的 `list_proposals` 已在注册表。
- 用户活跃 `config.yaml` 本仓库不代改——计划末尾列出需用户手动的两处。
- 分支：`fix/prompt-tool-audit`（已建，基点 main@80bc061）。

## Review Focus

- **since 畸形值**：`since="24hh"` 这类拼错必须返回 `Error:` 开头的可读拒绝，绝不静默退化为拉全表（这是本审计的病根行为）。
- **积压 >20 条**：无过滤调用返回的前 20 条必须是**最新** 20 条（`created_at DESC`），这是 #13 的核心回归。
- **空结果形状**：过滤后为空 → 返回空列表 + 空 by_status 摘要，不崩、不吞 `[]` 语义。
- **errata 校验只拦新写入**：补上的 source_refs 校验只作用于写入口，库内既有畸形行不追溯改写。
- **回归钉钉语义锚**：提示词钉断言选「删了用户会立刻察觉」的关键短语（如 `awaiting_review`、`form`、`零文件落`），不钉可安全改写的普通句子——防止未来正常润色误伤，也防止钉住错文案。

---

### Task 1: list_proposals 工具升级（#13 #14 的工具面 + 用户拍板的「查询指引一句」）

**Files:**
- Modify: `server/agent/tools/list_proposals.py`
- Test: `tests/test_final_review_tools.py`（该文件已 import ListProposalsTool，沿用其 fixture 模式）

**Interfaces:**
- Consumes: `server/agent/validate.py` 的 `parse_since`（recent_changes 同款，接受 `"5m"/"1h"/"2d"` 或 ISO 时间戳，返回 epoch float）。
- Produces: `ListProposalsArgs.since: str | None`；输出行格式 `<json items> — by_status={...}[ — N total, showing first 20 by newest]`；items 按 `created_at DESC, id DESC` 排序。后续 Task 3（删 workaround 句）与 Task 8（钉）依赖这三项。

- [ ] **Step 1: 写失败测试**（放 `tests/test_final_review_tools.py`，用该文件既有 ctx/ledger_conn 夹具建记录）

```python
def test_list_proposals_since_and_newest_first(...):
    # 建 22 条提案（1-2 条 created_at 造旧，其余同日），另 1 条用 since 界外时间
    out = tool._execute(args_with(since="24h"), ctx)
    assert "by_status=" in out                      # 摘要恒在
    ids = json.loads(out.split(" — ")[0])
    assert ids[0]["id"] == 22                       # 最新在前，恰不被截掉
    assert len(ids) == 20                            # 截断仍在，但保新弃旧
def test_list_proposals_since_malformed_rejected(...):
    out = tool._execute(args_with(since="24hh"), ctx)
    assert out.startswith("Error:")
def test_list_proposals_empty_shape(...):
    out = tool._execute(args_with(status="pending"), ctx)
    assert out.startswith("[]") and "by_status=" in out
```

- [ ] **Step 2: 跑测试确认失败** — `pytest tests/test_final_review_tools.py -v` → 新 3 测 FAIL。
- [ ] **Step 3: 实现**（`list_proposals.py`）：`ListProposalsArgs` 加 `since: str | None = Field(default=None, description=时间过滤: "5m"/"1h"/"2d" 或 ISO 日期，如 "2026-11-24")`；`since` 非空但 `parse_since` 抛 ValueError 或返回 0 → `return f"Error: bad since '{args.since}' ..."`；过滤链：scan → type/actor/since(created_at >= ts) → `recs.sort(key=(created_at, id), reverse=True)` → 前 20。**by_status 用过滤后全集（截断前）计数**。`status` Field description 整句换为：`按状态过滤。查询口径：awaiting_review=待人工裁决队列（查积压看它）；adopted=已采纳（执行器合并或免审直采），无需再处理；pending/processing 是瞬态——propose 同步推进，查询恒空；rejected/expired/failed=已关闭。` ListProposalsArgs 类 docstring（=工具描述）改为：`读提案通道账本（只读）。按日期/状态/类型/actor 过滤；返回最新在前（最新必在窗内），附 by_status 全量计数摘要。查「待我处理」用 status="awaiting_review"。`
- [ ] **Step 4: 跑测试确认通过** → PASS。再跑 `pytest tests/test_final_review_tools.py tests/test_agent.py -v`（注册表/白名单邻接面）。
- [ ] **Step 5: Commit** `feat(agent-tools): list_proposals 加 since/最新在前/by_status 摘要——审计 #13`

### Task 2: propose errata 补 source_refs 校验（#15）

**Files:**
- Modify: `server/agent/tools/propose.py`（`_validate_payload` errata 分支，现 :166-186）
- Test: `tests/test_proposals_validation_audit.py`（沿用其 `_call` 与 zero-disk 断言模式）

**Interfaces:**
- Consumes: 无。
- Produces: errata 无 source_refs → `Error: errata requires at least one source_ref ...`（文案对齐 entity_index :121-123 句式）。consolidator.md:46 / proofreader.md:35 的既有声明由此变真，两文件不改。

- [ ] **Step 1: 写失败测试** `test_errata_missing_source_refs_rejected_zero_disk`：errata 合法 payload + `source_refs=[]` → 返回 `Error:` 且 ledger 零行、盘上零文件（zero-disk 断言照抄同文件既有测法）。
- [ ] **Step 2: 确认 FAIL** — `pytest tests/test_proposals_validation_audit.py -k errata -v`。
- [ ] **Step 3: 实现**：errata 分支开头（payload dict 检查后）加 `if not source_refs: return "Error: errata requires at least one source_ref (the contradicting notes both sides — a contradiction card without provenance cannot be reviewed)"`。
- [ ] **Step 4: 确认 PASS** + `pytest tests/test_proposals_validation_audit.py -v` 全绿（确认不误伤既有 errata 测）。
- [ ] **Step 5: Commit** `fix(agent-tools): propose errata 写入口补 source_refs 非空——审计 #15，兑现「校验在写入口」`

### Task 3: abort-analyzer.md 补 payload 契约 + 删 workaround 句（#7 #14）

**Files:**
- Modify: `server/prompts/abort-analyzer.md:17`（payload 教学句）、`:38`（对账纪律句）
- Test: `tests/test_prompt_consistency.py`（本任务创建）

**Interfaces:**
- Consumes: Task 1 的新排序语义（:38 workaround 句删去的合法性前提）。
- Produces: `tests/test_prompt_consistency.py` 的 `PROMPT = Path(...)` 读取助手与 `read(rel)` 助手，Task 4-8 向同文件追加各自钉。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_prompt_consistency.py
from pathlib import Path
_REPO = Path(__file__).resolve().parent.parent
def read(rel: str) -> str:
    return (_REPO / rel).read_text(encoding="utf-8")
def test_abort_analyzer_summary_payload_contract():
    t = read("server/prompts/abort-analyzer.md")
    assert '"form": "cache"' in t          # 语义锚：form 契约在场
    assert "body" in t
def test_abort_analyzer_no_truncation_workaround():
    assert "只回" not in read("server/prompts/abort-analyzer.md")
```

- [ ] **Step 2: 确认 FAIL** — `pytest tests/test_prompt_consistency.py -v`。
- [ ] **Step 3: 改写两处在原位**：`:17` payload 教学句改为——payload 用 summary 标准信封 `payload={"form": "cache", "body": "<可贴正文>", ...}`，body 由「分区 / 原文→新文对照 / 理由 / 记忆日期」拼成（拿来就能贴），条目级差异也可作 payload 附加键携带（校验器不拦多余键）——**form/body 缺一即被写入口拒收，本角色产出恒为零**（保留原文的强调语气）。`:38` 对账纪律句中「（工具按 id 序只回**最早 20 条**，必须用过滤参数收窄范围，别无脑拉全表）」替换为「（最新在前，积压计数看 by_status 摘要；仍建议用过滤参数收窄）」。
- [ ] **Step 4: 确认 PASS**。
- [ ] **Step 5: Commit** `fix(prompts): abort-analyzer summary payload 补 form/body 契约 + 摘除截断 workaround 义务——审计 #7 #14`

### Task 4: notes-organizer 角色重写（#1 #10）

**Files:**
- Modify: `server/prompts/notes-organizer.md`（全文重写，角色收缩为「索引员+冗余观察」）
- Modify: `config.example.yaml:44-54` 注释区（角色一句话描述同步）
- Test: `tests/test_prompt_consistency.py` 追加

**Interfaces:**
- Consumes: 无。
- Produces: 与工具面白名单（read×6 + write_doc，零删除权）一致的角色叙事。

- [ ] **Step 1: 写失败测试**

```python
def test_notes_organizer_no_unexecutable_ops():
    t = read("server/prompts/notes-organizer.md")
    assert "删除" not in t.replace("删除线", "")   # 不再教删除
    assert "move_docs" not in t and "delete_doc" not in t
    assert "只读你的报告目录" in t or "可读取自己的报告" in t  # 二选一的读授权句在场
def test_config_example_consolidator_verbs_match_prompt():
    y = read("config.example.yaml")
    assert "verbs: [entity_index, relatedness, summary]" in y  # errata 不进 consolidator（#5）
```

- [ ] **Step 2: 确认 FAIL**。
- [ ] **Step 3: 重写 notes-organizer.md**，新角色叙事（要点，正文中文自拟）：唯一目标改为「让 `notes/` 有结构、索引常新」；允许操作仅剩 ① 生成/更新主题 `_index.md`（write_doc）② 巡查冗余/错位并把**清单与合并草案**写进运行总结（供人裁决——你没有删除与移动工具，删除移动是人的动作）；开工第 1 步保留读自己报告（`.reports/notes-organizer/`），硬性约束改为「你的报告目录**只读、禁写**」；删除旧「合并相似碎片→删原碎片」与「分类移动」两操作段。`config.example.yaml` notes-organizer 块注释首行改一句：角色=索引维护+冗余观察（bgagent 通道无删除权，v2 法律层）。同任务把 `config.example.yaml:83` consolidator `verbs` 行去 errata 并更新行尾注释（Step 1 第二测试钉它）。
- [ ] **Step 4: 确认 PASS**。
- [ ] **Step 5: Commit** `fix(prompts): notes-organizer 收缩为索引员（bgagent 无删除/移动权）+ consolidator verbs 去 errata——审计 #1 #10 #5`

### Task 5: narrator 数据源统一（#2 #11 #12）

**Files:**
- Modify: `config.example.yaml:185-186`（narrator tools 加 `list_proposals`）
- Modify: `server/prompts/narrator.md:13, 23, 24, 28`
- Test: `tests/test_prompt_consistency.py` 追加

**Interfaces:**
- Consumes: Task 1 的 status 口径（narrator 用 list_proposals 查积压）。
- Produces: narrator 三处数据源指令单义化。

- [ ] **Step 1: 写失败测试**

```python
def test_narrator_data_sources_single_sourced():
    t = read("server/prompts/narrator.md")
    assert t.count("回读") <= 1          # 只允许 :28 的「不注入回读」澄清一处
    assert "list_proposals" in t         # 积压数据源 = 工具，不是账本也不是回读
def test_config_example_narrator_has_list_proposals():
    block = read("config.example.yaml").split("#   alias: narrator")[1][:2000]
    assert "list_proposals" in block.split("model:")[0]
```

- [ ] **Step 2: 确认 FAIL**。
- [ ] **Step 3: 改三处 + 白名单**：`:13` 句「提案的未决/失败状态以回读为准」→「提案积压用 `list_proposals`（status=awaiting_review / failed / rejected）现场查」；`:23`「哨兵报告了什么」句补报告路径约定「哨兵周报在 `index/reports/sentinel/YYYY-MM-DD.md`，`read_doc` 按日期读取」；`:24` 结构句「按 `recent_changes` 账本」→「积压/失败计数以 `list_proposals` 为准，落地动作（执行器合并了什么）以 `recent_changes`（source="executor"）为准」；`:28` 保留（其「来自账本不是回读」半句改为「来自 list_proposals 与 recent_changes」）。`config.example.yaml` narrator tools 行尾注释同步。
- [ ] **Step 4: 确认 PASS**。
- [ ] **Step 5: Commit** `fix(bgagent): narrator 数据源统一为 list_proposals+recent_changes 双单源——审计 #2 #11 #12`

### Task 6: system.md 提案协议段重写（#4 #9）

**Files:**
- Modify: `server/prompts/system.md:35-38`
- Test: `tests/test_prompt_consistency.py` 追加

**Interfaces:**
- Consumes: 无（工具名与 Task 1 描述、既有 adopt/reject 工具一致）。
- Produces: 主 agent 对提案面不再失明；v1 投影残骸清零。

- [ ] **Step 1: 写失败测试**

```python
def test_system_prompt_v2a_proposal_facts():
    t = read("server/prompts/system.md")
    assert "投影" not in t                       # v1 残骸清零（用户拍板：隔离一句带过）
    assert "零文件落" in t and "list_proposals" in t and "adopt_proposal" in t
```

- [ ] **Step 2: 确认 FAIL**。
- [ ] **Step 3: 整段替换 :35-38** 为四条 bullet（文案照此，可微调标点）：① 隔离一句（用户已拍板短句形态）：「`suggestions/` 是提案通道的机器专属区：**提案是账本记录（DB），v2a 起零文件落**——relpath 只是合成卡片地址，无任何 backing 文件，一切文件工具对它不可见；创建提案只能走 `propose`（type/payload/source_refs/justification 四参）。」② 合法类型与退役三件句保留原文不动。③ 状态机一句：「`propose` 同步推进到落点：auto 型（entity_index/relatedness）直接 `adopted`（执行器合并），review 型（summary/errata/reminder）进 `awaiting_review` 等人裁决；`awaiting_review` 14 天无人处理自动 `expired`，revive 是人专属。」④ 查询与表决一句：「查询用 `list_proposals`（队列用 status="awaiting_review"）、`get_proposal` 读卡片正文；代人表决可用 `adopt_proposal`/`reject_proposal`（每次需人确认），不要试图直写状态字段。」
- [ ] **Step 4: 确认 PASS**。
- [ ] **Step 5: Commit** `fix(prompts): system.md 提案段按 v2a 重写（隔离短句+状态机+查询表决路径）——审计 #4 #9`

### Task 7: 文案对表批（#3 #6 #8 #16）

**Files:**
- Modify: `server/agent/tools/recent_changes.py:12,15`（source 枚举补 `executor` 与 bgagent alias）
- Modify: `server/prompts/proofreader.md:24`、`server/prompts/executor.md:3-5`、`config.example.yaml:173`（narrator 块注释）与 `:199` 附近（consolidator 块 reminder 相关注释，grep `退役` 定位）、`server/config/README.md`（grep `enforcement` 定位）
- Test: `tests/test_prompt_consistency.py` 追加

**Interfaces:**
- Consumes: 无。
- Produces: reminder 拍板结论入文案：**保留合法**（通知卡=交付、执行器无 handler 属设计），「退役」措辞仅归还给 link/correction/archive。

- [ ] **Step 1: 写失败测试**

```python
def test_copy_batch_consistency():
    assert "executor" in read("server/agent/tools/recent_changes.py")
    assert "对应 budget_max_proposals" not in read("server/prompts/proofreader.md")
    ex = read("server/prompts/executor.md")
    assert "suggestions/" not in ex.replace("扫描 `suggestions/`", "")  # 扫描句已改
    assert "机器区" in ex
```

（注：executor.md 允许在「不再扫描 suggestions/」的否定句中出现该词——钉的写法：断言全文不含「扫描 `suggestions/`」且含「读 DB 记录」与「机器区」两个语义锚。测试按此最终语义编写。）
- [ ] **Step 2: 确认 FAIL**。
- [ ] **Step 3: 逐文件小改**：recent_changes 两处枚举 `agent/web/watchdog/mcp` → `agent/web/watchdog/mcp/executor/<bgagent-alias>`；proofreader `:24`「（对应 budget_max_proposals: 3）」→「（`budget_max_proposals: 3` 是记账字段，无机制拦截，靠你自律——超预算 = 信任损耗）」；`server/config/README.md` 的 budget「框架只 enforcement」半句改为同款自律口径；`config.example.yaml` narrator 注释「reminder 动词退役」→「reminder 保留为通知卡动词（无提案回读因不持 propose）」；`executor.md` 第 3-5 行改为：读 DB 记录（不扫任何目录）→ 五 handler 落机器区 `index/`（entities/summaries/errata/relatedness 表），reminder 无落地属设计；30 分钟周期与 14 天 expired 句保留（已核实正确）。
- [ ] **Step 4: 确认 PASS** + `pytest tests/test_recent_changes* -v`（若存在）或 `pytest tests/ -k recent -v`。
- [ ] **Step 5: Commit** `docs+fix(tools): 文案对表批——budget 自律口径/reminder 保留拍板/recent_changes 枚举/executor.md 纠偏——审计 #3 #6 #8 #16`

### Task 8: 全量回归 + 台账销账

**Files:**
- Modify: `issues/2026-11-24-agent-prompt-tool-audit.md`（状态头改「已修复，见分支 fix/prompt-tool-audit」+ 每条后追加 ✅#任务号）

- [ ] **Step 1:** `pytest tests/ -v` 全量绿。
- [ ] **Step 2:** 手工冒烟：起服务不需要——`python -c "from server.agent.tools.list_proposals import ListProposalsTool; print(ListProposalsTool.args_model.model_json_schema())"` 确认 since 字段与中文描述在场。
- [ ] **Step 3:** 更新 issues 台账状态头与逐条销账。
- [ ] **Step 4: Commit** `docs(issues): 2026-11-24 审计台账销账`
- [ ] **Step 5:** 报告用户两处需手动同步的活跃配置：① 活跃 `config.yaml` narrator tools 加 `list_proposals`；② 若活跃配置 consolidator verbs 含 errata，按拍板去掉。

---

**Self-review 记录**：审计 #1-#16 全部映射（#1/#10→T4，#2/#11/#12→T5，#3/#6/#8/#16→T7，#4/#9→T6，#5→T4，#7/#14→T3，#13/#15→T1/T2）；Task 间唯一顺序依赖 T1→T3（:38 删句前提），T4-T7 相互独立可并行但共写 `test_prompt_consistency.py`——按序执行或 T8 前单文件追加者注意 rebase。签名一致：`since`/`parse_since`/`by_status=` 输出契约在 T1 定义、T3/T8 引用同名。
