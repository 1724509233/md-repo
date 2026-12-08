# 勘误接线 实现计划（Plan 2/3）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让勘误卡从「死信箱」接成「活线」——已确权勘误卡落 `index/errata/` 后，系统主动把它送到被修现场：errata_index 映射表（index.db 投影）+ read_doc 内联注入（补丁贴着被修内容）+ grounded 证据集 lift + 物化卡=裁决书模板 + target 保鲜钩子（move 自动跟）+ §6.4 取代链交界（继承人不带病上岗）。

**Architecture:** index.db 新增 `errata_index` 投影表（卡 frontmatter 的 target/section/errata_on 是法源，表是投影——与 supersession 表同纪律）；抽取挂 `graph_extract_file`/`supersession_extract_file` 既有调用点同批（全量重建批 + watcher 单文件刷新）；生产线 `_merge_errata` 写 frontmatter + 槽键 (target, section) + 裁决书模板；读面 read_doc 内联注入目标节之后（锚失效→文末+标注）+ 卡路径 lift 进证据集；move 保鲜钩子挂 `apply_change` moved 分支同站位（register 先于 + 递归安全）；§6.4 消费侧取代链回显补旧节点勘误计数、生产侧=闸②工作流义务。**不在本计划**：§6.2/§7 web 折叠面板（Plan 3）、§9-4 存量卡 frontmatter 补齐（人审数据面，见 Open Decisions）。

**Tech Stack:** Python 3 / SQLite（WAL，index.db 投影）/ pydantic v2 / FastAPI / pytest。零新依赖。

**Spec:** `docs/superpowers/specs/2026-12-04-doc-supersession-lifecycle-design.md`（已批准，commit 55454ec）。本计划覆盖 §6.1（载体与关联）、§6.2（注入与渲染——server/agent 侧）、§6.3（target 保鲜）、§6.4（勘误与取代链交界）、§4 闸②「取代声明的附加义务」落地。**不在本计划**：§6.2 web 折叠面板（Plan 3）、§9-4 存量 13 卡 frontmatter 补齐 + 3 槽死锁复裁决（人审数据面——与 §9-1 同批，用户已裁「让 md-repo 自己去做」；本计划代码面用 fixture 卡可测，§9-4 是真实卡上线的前置依赖，范围见 Open Decisions #2）。

## Open Decisions（评审时用户裁决）

1. **target/section 来源（§6.1）**：ErrataPayload 增 `target` + `section` 字段（propose_errata 显式给——agent 知道在修哪一节）。备选=从 source_refs[0]/excerpts 推导（易错：excerpts 可跨文档、section 无现成字段）。**本计划取显式字段**；必填 vs 可选回退由 fixer 定（建议 target 必填、section 允许空=文档级勘误）。
2. **§9-4 范围**：存量 13 卡 frontmatter 补齐 + 3 槽死锁复裁决 = 人审数据面（与 §9-1 同批）。**本计划只建代码面**（fixture 卡）；§9-4 数据补齐列为前置依赖（真实卡上线闸门），是否纳入本计划或 deferred 由用户裁。
3. **§6.4 生产侧**：闸②「吸收核对义务」= 工作流义务（superpowers 落 spec 前节点人/agent 判断，spec §4 原文「取代声明的附加义务」）。**本计划默认落工作流义务**（prompt/GLOSSARY 文档化）；代码侧辅助（落取代边时 surface 旧节点勘误计数）是可选增量，是否纳入由用户裁。

## Global Constraints

- **errata_index = index.db 投影**（卡 frontmatter 是法源，表是投影）：全库重建/恢复演练须同批重建（与 supersession 表同纪律，`supersession_sql.py` 先例）。表无权持有法源里没有的日期（`errata_on` 缺省 → NULL，绝不造日期）。
- **槽键 = (target, section)**：同节重复裁决仍拒（v2a 原始意图保住），不同节多卡并存——**取代旧「每目标单槽」裁决（本 spec 批准生效）**。拒绝发生在生产线 `_merge_errata` 槽位 pre-check；db 层 upsert 幂等（OR REPLACE，投影纪律）。
- **所有权 carve-out（§6.1）**：卡 frontmatter 身份字段（target/section/errata_on）机器保鲜可写（move 钩子）；**卡正文人所有**——「物化后系统只读」裁决收窄至正文（GLOSSARY 同批修订，Task 8）。
- **保鲜承诺如实降格（§6.3）**：只「落账的 moved 行」保鲜；watcher 配对失败 + 文件夹级 move 不保鲜（与引用维护同盲区，哨兵供给兜底）——降格写进文档（docstring + GLOSSARY），不超诺。
- **注入措辞 = 数据语义非提示词约束（§6.2）**：「以下为已确权勘误，效力先于正文」传达数据语义（裁决>草稿），不撞红线 4（invalidated 工具层硬过滤才是红线 4 正解）；注入的勘误块不得成为新提示注入面。
- **grounded lift 连带必修（§6.2）**：read_doc 注入勘误块时勘误卡路径必须 lift 进会话证据集（`_evidence_paths`），否则放大既有「引用现行值被判无事实依据」误报。
- **move 钩子递归安全（§6.3）**：改写卡前 `ledger.register` 先于（归因）；卡改写 = "modified"（不重触发 moved 钩子）；无重复记账。
- **表不承诺次序**：`errata_for_target` 不承诺行序（消费方不得依赖行序）。
- **空 IN 不构建**：delete/count 空集 → no-op（supersession 纪律）。
- **测试夹具写文件一律 `write_bytes`**（Windows newline 红线）。
- **已决项不重开**：裁决①-⑥ + spec 评审修订全部是承重前提；§9-4/§6.4 范围见 Open Decisions。
- **vault 冻结镜像不动**；§9-4 vault 写入人审闸门（裁决③时效判断人工专属）。
- **测试基线 2285 passed 无回归**；已知 flake `test_proposals_advance_race`（既有、非阻塞、别追）。

## Review Focus

spec 沉默、但最可能咬人的五个输入类——每条都有归属任务的钉：

1. **槽键迁移兼容**：存量卡（无 frontmatter、stem 单槽）→ 新槽键 (target, section)。旧卡 stem 撞 + 新卡不同节并存；同 (target, section) 撞拒语义不回退（Task 3 钉）。
2. **注入锚漂移**：节被改名/删除 → 注入落文末 + 「锚点未定位」标注（机械降档不淘汰——非 R4 所禁的存活校验子系统）（Task 4 钉）。
3. **grounded 误报放大**：勘误接线后「引用现行值被判无事实依据」误报放大 → 卡路径必须 lift 进证据集（Task 5 钉）。
4. **move 钩子递归/重复记账**：卡改写流回 watcher → 重复记账或重触发 moved 钩子（Task 6 钉：ledger 行数 = 1、无递归）。
5. **§6.4 计数口径**：旧节点勘误计数——死端点卡（旧文档已删、卡仍挂）算不算？follow supersession 死端点纪律（卡是独立实体、挂旧路径，计入）（Task 7 钉）。

---

## File Structure

**新建：**
- `server/vault/db/errata_sql.py` — errata_index 表 DDL + 行级操作（仿 `supersession_sql.py` 房规：db 层只管表，编排归 orchestration）。
- `server/vault/orchestration/errata.py` — 抽取（扫 index/errata/ → frontmatter 解析 → errata_index 行）+ watcher 刷新。一个机制一个模块。
- `tests/test_errata_wiring.py` — 本计划共享测试文件（Tasks 1-7 累积）。

**修改：**
- `server/vault/db/schema.py` — `init_db` 挂 `init_errata`（与 `init_supersession` 同站位）。
- `server/vault/orchestration/indexer.py` — `ensure_indexed` 全量重建批挂 `errata_rebuild_all`（与 `supersession_rebuild_all` 同站位）。
- `server/vault/orchestration/file_ops.py:194` — `supersession_extract_file` 后 sibling `errata_extract_file`（卡文件事件刷新）；moved 分支挂保鲜钩子（Task 6）。
- `server/services/proposal_schema.py` — ErrataPayload 增 `target`/`section`（Open Decision #1）。
- `server/agent/tools/propose_tools.py` — ProposeErrataArgs 露 target/section。
- `server/bgagent/executor.py` — `_merge_errata`：frontmatter 写入 + 槽键 (target, section) + 裁决书模板。
- `server/agent/tools/read_doc.py` — 内联勘误注入（目标节之后 + 锚降档 + 效力序措辞）+ grounded lift（卡路径进 meta）。
- `server/vault/orchestration/supersession.py` — §6.4 消费侧：链回显补旧节点勘误计数（`count_errata_for_target`）。
- `server/prompts/sentinel.md` — §6.3 保鲜降格哨兵兜底 + §6.4 闸②吸收义务（Open Decision #3 若取代码辅助则改）。
- `GLOSSARY.md` — §6.1 所有权 carve-out 修订（勘误词条：身份字段机器保鲜可写、正文人所有）+ 保鲜降格。
- `tests/test_executor_errata_reject.py` — 既有勘误测试适配（槽键/frontmatter/模板变更）。

---

## Task 1: errata_index db 层

**Files:**
- 新建 `server/vault/db/errata_sql.py`
- 修改 `server/vault/db/schema.py`（`init_db` 挂 `init_errata`）
- 新建 `tests/test_errata_wiring.py`（首批钉）

**Interfaces**（对齐 `supersession_sql.py` 先例——index.db 投影、frontmatter 是法源、表不承诺次序、空集 no-op）:
```python
def init_errata(conn: sqlite3.Connection) -> None:
    """CREATE TABLE IF NOT EXISTS errata_index (
        target_path TEXT NOT NULL,
        section     TEXT NOT NULL DEFAULT '',
        card_path   TEXT NOT NULL,
        errata_on   TEXT,
        PRIMARY KEY (target_path, section)
    ) + CREATE INDEX idx_errata_target ON errata_index(target_path). commit.
    槽键 (target_path, section)：同节唯一（生产线拒重复裁决，db 层幂等投影）。"""

def errata_for_target(conn, target_path: str) -> list[sqlite3.Row]:
    """目标文档的全部勘误卡（读面注入消费）。不承诺次序。"""

def count_errata_for_target(conn, target_path: str) -> int:
    """§6.4 消费侧：旧节点勘误计数（含死端点卡——卡是独立实体）。"""

def upsert_errata(conn, target_path, section, card_path, errata_on) -> None:
    """INSERT OR REPLACE——抽取同批提交（无内部 commit，与 supersession 同纪律）。"""

def delete_errata_for_cards(conn, card_paths: set[str]) -> None:
    """按 card_path 删行（卡删除/改名重建的删除面）。空集 → no-op（绝不构建空 IN）。No commit。"""
```

**Steps (TDD):**
- [ ] 写失败测试 `tests/test_errata_wiring.py`：`init_errata` 建表+索引；`upsert_errata` → `errata_for_target` 返回；PK (target, section) 同键 OR REPLACE（幂等投影）；不同 section 并存；`delete_errata_for_cards` 空集 no-op、非空删行；`count_errata_for_target`。夹具 `write_bytes`。
- [ ] 实现 `errata_sql.py`（DDL + 五函数，仿 `supersession_sql.py` 房规）。
- [ ] `schema.py` `init_db` 挂 `init_errata`（与 `init_supersession` 同站位）。
- [ ] 跑测试 → 绿。

**Verify:** `pytest tests/test_errata_wiring.py -v`

---

## Task 2: errata_index 抽取/扫描

**Files:**
- 新建 `server/vault/orchestration/errata.py`
- 修改 `server/vault/orchestration/indexer.py`（`ensure_indexed` 挂全量重建）
- 修改 `server/vault/orchestration/file_ops.py`（卡文件事件 sibling 刷新）
- 修改 `tests/test_errata_wiring.py`

**Interfaces:**
```python
def errata_rebuild_all(conn, vault_dir) -> int:
    """全量扫 index/errata/*.md → 解析 frontmatter（target/section/errata_on）→ upsert_errata。
    返回行数。frontmatter=法源；缺 target → skip（未关联卡，§9-4 补齐面——warn 可见）。
    target 归一化援引 v3 先例（§3，与 supersession target 同规则）。"""

def errata_extract_file(conn, vault_dir, path) -> None:
    """单文件刷新（watcher 事件：卡 create/modify → upsert；delete → delete_errata_for_cards）。
    与 graph_extract_file/supersession_extract_file 同批同站位（file_ops.py:194 sibling）。"""
```

**Steps:**
- [ ] 写失败测试：fixture 卡（带 frontmatter）→ `errata_rebuild_all` → 行；缺 frontmatter/缺 target 卡 → skip + warn；`errata_extract_file` 单卡刷新；卡删除 → 行删；target 归一化（与 supersession 同规则钉）。
- [ ] 实现 `errata.py`（rebuild_all + extract_file）。
- [ ] `indexer.py` `ensure_indexed` 全量重建批挂 `errata_rebuild_all`（与 `supersession_rebuild_all` 同站位——恢复演练同批重建）。
- [ ] `file_ops.py` 卡文件事件 sibling 挂 `errata_extract_file`（`supersession_extract_file` 后）。
- [ ] 跑测试 → 绿 + 全量（确认 indexer/file_ops 无破坏）。

**Verify:** `pytest tests/test_errata_wiring.py -v` + `pytest tests/ -q`（无回归）

---

## Task 3: 生产线——frontmatter + 槽键 (target, section) + 裁决书模板

**Files:**
- 修改 `server/services/proposal_schema.py`（ErrataPayload 增 target/section）
- 修改 `server/agent/tools/propose_tools.py`（ProposeErrataArgs 露 target/section）
- 修改 `server/bgagent/executor.py`（`_merge_errata`）
- 修改 `tests/test_executor_errata_reject.py` + `tests/test_errata_wiring.py`

**Interfaces:**
- ErrataPayload 增 `target: str` + `section: str`（Open Decision #1——显式字段；必填性 fixer 定，建议 target 必填、section 可空=文档级）。`proposal_schema.py` 校验器同步（非空 target）。
- ProposeErrataArgs 露 target/section（agent 显式给）。
- `_merge_errata` 改动：
  - **卡 frontmatter 写入**：`target` / `section` / `errata_on`（物化日期，auto——取索引日/物化日，唯一法源是物化时刻）。
  - **槽键 (target, section)**：槽位 pre-check 查 errata_index 是否已有同 (target, section) 卡 → 占用即拒（v2a 意图保住）；不同节并存。卡文件名不再仅 stem（同 stem 不同节会撞）——**建议**：文件名 stem + 冲突后缀（`<stem>.md` / `<stem>--<section-slug>.md`）或槽位 pre-check 主导，fixer 定（评审 focus #1）。
  - **裁决书模板（§6.2）**：裁决先行——卡头「⚠️ 本节已过时。现行：<candidate>（确权于 <errata_on>，依据 [[<Z>]]）」，原矛盾摘录降为证据附录。结构：`## 裁决`（现行值+确权日期+依据）先行 → `## 矛盾`（原摘录降证据附录）→ `## 候选读法` → `## 理由`。提案卡形态（surface 矛盾+候选值）不变，物化时收敛。
  - 保留既有：capture pre-image（不变量 10）→ ledger.register → atomic_write → finalize；槽占用拒绝在 capture 前（无 pre-image 消耗、无文件写、无 snapshots 行）。

**Steps:**
- [ ] 写失败测试：propose_errata 带 target/section → 物化 → 卡 frontmatter 含 target/section/errata_on；同 (target, section) 再 adopt → 拒（槽占用）；不同 section → 并存；卡 body = 裁决先行（现行值在矛盾摘录之前）。
- [ ] 实现（proposal_schema + propose_tools + executor `_merge_errata`）。
- [ ] 适配既有 `test_executor_errata_reject.py`（槽键/frontmatter/模板变更——reject_reason ≤200 钉保留）。
- [ ] 跑测试 → 绿。

**Verify:** `pytest tests/test_executor_errata_reject.py tests/test_errata_wiring.py -v`

---

## Task 4: read_doc 内联勘误注入

**Files:**
- 修改 `server/agent/tools/read_doc.py`
- 修改 `tests/test_errata_wiring.py`

**Interfaces:**
- read_doc 读目标文档后：`errata_for_target(conn, path)` → 对每卡把勘误块内联注入**目标节之后**（补丁贴着被修内容——非头部横幅，与 Plan 1 取代横幅不同位）。
- **注入位置**：目标节（heading_path 匹配 `section`）之后。
- **锚失效降级（§6.2）**：节被改名/删除（heading 找不到）→ 注入落**文末** + 「锚点未定位」标注——机械降档不淘汰（非 R4 所禁存活校验）。卡正文保留引文摘录供人工核对锚漂移。
- **注入措辞（§6.2）**：声明效力序——「以下为已确权勘误，效力先于正文」+ 卡现行值（数据语义，非提示词约束）。
- **注入内容**：勘误块（现行值 + 确权日期 + 依据 + 证据附录引指）。

**Steps:**
- [ ] 写失败测试：read_doc 有勘误（target=本文档、section=本文档某节）→ 块注入该节之后；节改名/删除 → 文末 + 「锚点未定位」标注；无勘误 → 无注入（现行为不变，Plan 1 取代横幅不受扰）。
- [ ] 实现注入（heading 匹配 + 锚降档 + 效力序措辞）。
- [ ] 跑测试 → 绿 + read_doc 既有测试无回归。

**Verify:** `pytest tests/test_errata_wiring.py -v` + read_doc 既有钉

---

## Task 5: grounded 证据集扩展

**Files:**
- 修改 `server/agent/tools/read_doc.py`（meta lift 勘误卡路径）
- 修改 `tests/test_errata_wiring.py`（grounded 钉）

**Interfaces:**
- read_doc 注入勘误块时，返回 meta 带勘误卡 `card_path`（runtime lift 进 `_evidence_paths`——agent.py 既有机制，工具经 meta 上报、运行体收录）。
- 效果：agent 引勘误现行值时，勘误卡路径在证据集 → grounded == in_evidence，修 §6.2「引用现行值被判无事实依据」误报放大。

**Steps:**
- [ ] 写失败测试：read_doc 注入勘误 → 勘误卡 `card_path` 进 `agent.evidence_paths`；引现行值 → citation grounded == in_evidence（非 ungrounded）。
- [ ] 实现 meta lift（注入块时把 card_path 挂进 read_doc 返回 meta，仿 search_docs/get_related_docs 的 paths lift）。
- [ ] 跑测试 → 绿 + grounded 既有测试（recall_feedback_stats/citation）无回归。

**Verify:** `pytest tests/test_errata_wiring.py -v` + grounded 相关既有钉

---

## Task 6: move 保鲜钩子（§6.3）

**Files:**
- 修改 `server/vault/orchestration/file_ops.py`（`apply_change` moved 分支）
- 修改 `tests/test_errata_wiring.py`

**Interfaces:**
- `apply_change` moved 分支（move 落账后，`_update_references`/`supersession_extract_file` 同站位）：查 target == 旧路径的勘误卡 → 改写卡 frontmatter `target` → 新路径（同步 errata_index 行）。
- **ledger.register(card_path) 先于**（归因，§6.3 实现约束—— precedents 皆 DB 写，此钩子做文件写）；卡改写 = "modified"（不重触发 moved 钩子，递归安全）；无重复记账（register 先于 → watcher 消费记 1 行）。
- **保鲜如实降格（§6.3）**：只「落账的 moved 行」保鲜；watcher 配对失败 + 文件夹级 move 不保鲜（与引用维护同盲区，哨兵兜底）——降格写进 docstring + GLOSSARY（Task 8），不超诺。

**Steps:**
- [ ] 写失败测试：move 目标文档（apply_change moved）→ 勘误卡 target 改写为新路径 + errata_index 行同步；卡改写 ledger 行数 = 1（无重复记账）；无递归（卡改写不重触发 moved 钩子）；降格路径（未落账 move → 卡 target 未改写，docstring  documented）。
- [ ] 实现钩子（register 先于 + 卡 frontmatter 改写 + errata_index 同步 + 递归安全）。
- [ ] 跑测试 → 绿 + file_ops 既有测试无回归。

**Verify:** `pytest tests/test_errata_wiring.py -v` + file_ops/apply_change 既有钉

---

## Task 7: §6.4 取代链交界

**Files:**
- 修改 `server/vault/orchestration/supersession.py`（消费侧计数）
- 修改 `server/prompts/sentinel.md` / `GLOSSARY.md`（生产侧义务，Open Decision #3）
- 修改 `tests/test_errata_wiring.py`

**Interfaces:**
- **消费侧**：取代链回显（Plan 1 T4 读面 helper——链推导/回显）补旧节点勘误计数——读者见「A 已被 B 取代」同时见「A 携带 N 条已确权勘误」（继承人不带病上岗的提示）。口径：`count_errata_for_target(old_path)`；死端点卡 follow supersession 死端点纪律（卡独立实体、挂旧路径，计入——评审 focus #5）。
- **生产侧**：闸②「吸收核对义务」= 工作流义务（spec §4「取代声明的附加义务：落行时核对被取代文档携带的已确权勘误，确认继承人是否吸收」）。默认落地=sentinel.md/GLOSSARY 文档化义务；代码辅助（落取代边时 surface 旧节点勘误计数）=可选增量（Open Decision #3）。

**Steps:**
- [ ] 写失败测试：取代链回显（旧节点有勘误）→ 回显含旧节点勘误计数；死端点卡（旧文档删、卡挂旧路径）计入；无勘误 → 不加计数行（现行为不变）。
- [ ] 实现消费侧计数（supersession.py 链回显 helper 补 count）。
- [ ] 生产侧义务文档化（sentinel.md / GLOSSARY，Open Decision #3）。
- [ ] 跑测试 → 绿 + Plan 1 读面测试（test_supersession_readside.py）无回归。

**Verify:** `pytest tests/test_errata_wiring.py tests/test_supersession_readside.py -v`

---

## Task 8: GLOSSARY 修订（§6.1 所有权 carve-out）

**Files:**
- 修改 `GLOSSARY.md`
- 修改 `server/vault/orchestration/errata.py` docstring（若相关）

**Content:**
- §6.1 所有权 carve-out：勘误卡 frontmatter 身份字段（target/section/errata_on）机器保鲜可写（move 钩子）；**卡正文人所有**——「物化后系统只读」裁决收窄至正文（§6.1 明令 GLOSSARY 同批修订）。
- 保鲜降格（§6.3）：只落账 moved 行保鲜，哨兵兜底——记入 GLOSSARY。

**Verify:** 文档评审（无测试钉，或 doc 钉——既有 GLOSSARY 钉若有）。

---

## §9-4 存量卡数据面（人审闸门，前置依赖）

- 存量 13 张勘误卡补 `target`/`section` frontmatter + 3 条槽死锁失败项按新槽键复裁决。
- **人审闸门**（与 §9-1 同批——用户已裁「让 md-repo 自己去做」：哨兵→裁决→落行工作流，不由本计划执行）。
- 本计划代码面用 fixture 卡可测；§9-4 数据补齐是真实卡上线的前置依赖（errata_index 补齐前无真实数据）。
- **范围由用户裁**（Open Decision #2）。

## 搭车 Parks（Plan 1 deferred-minor，顺手接）

- 非法日期钉 / 首跑 hook 钉 / 混合闭合 display 钉 / superseded∧invalidated 组合钉——边际成本最低，契合的任务顺手纳入（不强行塞）。

## Plan 3 前置清单（带走）

- verdict/notice builder 提取（read_doc 取代横幅 + 勘误注入块的措辞构建器，web 折叠面板复用——Plan 3 §7 前置）。
- web 折叠面板 / 徽标 / 只看现行开关 / errata 端点（消费 errata_index，本计划已建共享底座）。

---

## 执行序与依赖

```
Task 1 (db 层) ──▶ Task 2 (抽取/扫描) ──▶ Task 4 (read_doc 注入) ──▶ Task 5 (grounded lift)
                              │                                      │
                              ├──▶ Task 3 (生产线 frontmatter/槽键/模板)  │
                              ├──▶ Task 6 (move 保鲜钩子)              │
                              └──▶ Task 7 (§6.4 交界) ◀────────────────┘
Task 8 (GLOSSARY) 随时。§9-4 (数据) 人审闸门，前置依赖。
```

Task 1 是根（db 层）；Task 2 依赖 1；Task 3-7 依赖 2（errata_index 有数据）。Task 4→5 顺序（注入先于 lift）。Task 3（生产线）与 Task 4-7（读面/钩子）可并行（fixer 分波，写面不重叠：executor/schema vs read_doc/file_ops/supersession）。