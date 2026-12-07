# suggestions 退役实施计划：删 relpath 列、id 接管寻址

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 删除 `proposals.relpath` 合成寻址列与 suggestions/ 区域概念，提案卡片改用数字 id 寻址；ledger 幂等迁移；代码库「suggestions/」带斜杠口径零残留。

**Architecture:** 三层递进——DB/记录层（schema + proposal_records）→ 服务层（proposals.py）→ 路由/前端（memory.py + 4 个 JS 文件）；gate/常量除名放最后（消费者全清后才不 break import）；ledger 迁移为双入口幂等函数；磁盘清理独立、先于新代码生效（重启）。

**Tech Stack:** Python 3 / FastAPI / SQLite（ledger.db）/ Vue 3 CDN 无构建前端 / pytest。

**Spec:** `docs/superpowers/specs/2026-12-07-suggestions-retirement-design.md`

## Global Constraints

- TDD：每任务先红后绿；任务末提交（commit 信息中文、conventional 前缀，见各任务）。
- **不重启运行中的服务**——迁移在启动路径执行，生效留待用户（同 2026-12-02 spec 惯例）。
- 不动清单（spec §1）：change_log 族通用 `relpath` **参数名**（`file_ops.py` `apply_change`/`apply_folder_change`、`ledger.py` 同名参数）；`DocRelated.js` API 字段 `suggestions`（7 处）；`graph_sql.py:408` 注释。
- vault 写入纪律：不改 `~/md-vault/1-项目/md-repo/bgagent-config.md`（列用户待办）；历史 specs/plans 不做勘误。
- 权威数据只动 spec §3 两列（proposals.relpath DROP、notifications.proposal_paths RENAME）；历史行内容一律不回改。
- 行号是锚点非真相——以函数名/符号名为准，落地时行号可能漂移。
- 测试：`pytest tests/ -v`（单测 `pytest tests/x.py::test_y -v`）；JS 改动逐文件 `node --check`。
- 迁移幂等铁律：二跑必须 no-op（PRAGMA 探测），沿 `migrate_ledger`/`promote_sessions` 双入口同站位。

## Review Focus

spec 暗示、单任务测试盖不住、最可能咬人的输入类（每条已钉到 owning task）：

1. **旧库升级路径**：活 ledger（93 行带 relpath + notifications 旧列）在新代码启动后迁移必须完成列删/改名，且二跑 no-op——Task 2 迁移钉。
2. **空 title 遗留卡**：`display_title` 删 stem 回退层后，title="" 且无 justification 的卡回退到 type（原可能回退 relpath 茎；存量行全为合成茎、该层本就不触发，零可见变化——但新链行为要钉）——Task 3 测试。
3. **旧深链/旧通知串**：`#prop/suggestions%2F…` 历史 hash 与旧通知 JSON 里的 `suggestions/…` 条目——前端不得崩、不得产无效深链（中性呈现）——Task 6 容错步骤。
4. **trail 的 record-less 回退**：id 寻址下记录不存在 = 路由 404，`trail()` 的 change_log 回退分支删除后不得有残留调用——Task 3/4 测试。
5. **生效顺序**：磁盘清理（Task 8）必须先于用户以新代码重启——否则遗留 4 文件在排除摘除后被索引成用户内容。Task 8 前置检查 + spec §9 生效声明。

---

### Task 1: DB schema 与记录层——relpath 生成与查找移除

**Files:**
- Modify: `server/vault/db/schema.py`（:565 注释、:586 `relpath TEXT NOT NULL` 列、:591 `sidx_proposals_relpath` 索引、:464 notifications `proposal_paths` 列、:80 迁移表条目）
- Modify: `server/vault/db/migrate_ledger.py`（:61 `_PROPOSAL_COLS` 与拷贝的显式目标列清单——列集落**源/target 共享的 12 列**（title 与 relpath 都不入列集：title 照旧规迁 ''、relpath 丢弃；字面 13 列含 title 会炸 pre-title 源——裁定 R7））
- Modify: `server/vault/db/proposal_records.py`（:28 import、:31-36 注释块、:39-85 `create`、:157-161、:184-192）
- Modify: `tests/test_recovery.py`、`tests/test_archive_proposal.py`、`tests/test_executor.py`（直接 SQL 播种 relpath 列的死引用机械删除——裁定 R5，同族改动随本任务收口）
- Test: `tests/test_ledger_migration.py`（新库 schema 钉 + pre-split 迁移回归）

**Interfaces:**
- Consumes: —
- Produces:
  - `create(conn, type, actor, run_id, payload_json, source_refs_json, justification, now, title="") -> int`——签名不变，体内变纯 INSERT（transitions 行照旧、单锁不变）
  - `get_transition_rows_for_ids(ledger_conn, ids: list[int])` → 行含 `(id, ts, actor, to_status, proposal_id)`（替代 `get_transition_rows_for_relpaths`，后者删除）
  - `get_proposal_row(conn, record_id)` 不变
  - 新库 schema：`proposals` 无 relpath 列/索引；`notifications` 列名 `proposal_ids`

- [x] **Step 1: 写失败测试**（`tests/test_ledger_migration.py`）

```python
def test_fresh_schema_has_no_relpath(ledger_conn):
    cols = {r[1] for r in ledger_conn.execute("PRAGMA table_info(proposals)")}
    assert "relpath" not in cols
    ncols = {r[1] for r in ledger_conn.execute("PRAGMA table_info(notifications)")}
    assert "proposal_ids" in ncols and "proposal_paths" not in ncols

def test_create_returns_id_without_relpath(...):
    # create() 后：行可取、无 relpath 属性（dict(row) 键集不含）、transitions 有 created 行
def test_transition_rows_for_ids(...):
    # 造两条记录 → get_transition_rows_for_ids 按 proposal_id 命中、行含 proposal_id 键
```

（fixture 沿该文件既有 ledger 连接模式。）

- [x] **Step 2: 跑红** — `pytest tests/test_ledger_migration.py -v`，Expected: FAIL（relpath 仍在 / 函数不存在）
- [x] **Step 3: 实现** — schema.py：proposals CREATE 删 relpath 列 + `sidx_proposals_relpath` 索引行，:565 注释改述为历史事实（合成寻址层已退役，见 spec 2026-12-07）；notifications CREATE 列 `proposal_paths` → `proposal_ids`；**:80 迁移表条目删除**（旧库改名归 Task 2 迁移函数——留着会在新库上把旧列 ADD 回来）。proposal_records.py：删 `PROPOSALS_DIR` import + :31-36 注释块；`create()` 删 relpath 列/值/`lastrowid`→UPDATE 两步（保留单锁 + transitions INSERT + commit）；删 `get_proposal_row_by_relpath`；`get_transition_rows_for_relpaths` → `get_transition_rows_for_ids`（`WHERE t.proposal_id IN`，输出列 `t.id, t.ts, t.actor, t.to_status, t.proposal_id`，不再 JOIN proposals）
- [x] **Step 4: 跑绿** — `pytest tests/test_ledger_migration.py -v` 全绿（含 pre-split 迁移回归）；**记录在案的破窗**（执行期裁定 R1）：`test_proposals.py` 允许红至 Task 3（服务层 `_row_to_record` 仍读 relpath）、notifications 相关测试允许红至 Task 5（`server/vault/db/notifications.py` 列名切换）；提交前全量 `pytest tests/ -q` 一次，确认红仅落在这两个记录在案的窗口内、无其他新增失败
- [x] **Step 5: 提交** — `refactor(proposals): DB 层移除 relpath 生成与查找——schema 列/索引删、create() 纯 INSERT、transition 查询按 ids`

### Task 2: ledger 迁移 `retire_card_addressing` + 双入口

**Files:**
- Modify: `server/vault/db/migrate_ledger.py`（新函数，沿 `_attach_ledger`/`promote_sessions` 模式）
- Modify: `server/main.py:221-222`、`server/mcp_server.py:393-394`（`promote_sessions` 之后各追加调用）
- Test: `tests/test_ledger_migration.py`

**Interfaces:**
- Consumes: Task 1 的新库 schema（新库天然 no-op）
- Produces: `retire_card_addressing(index_conn, ledger_path) -> dict[str, str]`（返回值描述已完成动作，同 `migrate_ledger` 风格；no-op 返回空 dict）
- **双库事实（裁定 R6）**：`proposals.relpath` 在 **ledger.db**（沿 `_attach_ledger` ATTACH 模式）；`notifications` 表在 **index.db**——列改名的 PRAGMA 探测与 ALTER 必须走 index/db 句柄，查 ledger.db 恒假（Task 1 实现者已实证）

- [x] **Step 1: 写失败测试**

```python
def test_retire_drops_relpath_and_renames_notifications(old_ledger_fixture):
    # 旧库 fixture：proposals 带 relpath 列+sidx_proposals_relpath 索引（含 2 行数据）、
    # notifications 带 proposal_paths 列（含 1 行 JSON 串）
    result = retire_card_addressing(conn, ledger_path)
    # 断言：proposals 无 relpath 列、索引不存在；notifications 列名 proposal_ids；
    # 行数据其余列值不变（id/type/created_at 原样）；result 非空
def test_retire_second_run_noop(...):        # 二跑返回 {}
def test_retire_fresh_db_noop(...):          # Task 1 新库 fixture → 返回 {}
```

- [x] **Step 2: 跑红** — `pytest tests/test_ledger_migration.py -v`，Expected: FAIL（函数不存在）
- [x] **Step 3: 实现** — `retire_card_addressing`：PRAGMA `table_info` 探测；proposals 有 relpath → `DROP INDEX IF EXISTS sidx_proposals_relpath` → `ALTER TABLE proposals DROP COLUMN relpath`（入口守卫 `sqlite3.sqlite_version_info >= (3, 35, 0)`，低于则 raise 带指引的 RuntimeError——版本地板声明写进函数 docstring）；notifications 有 proposal_paths → `ALTER TABLE notifications RENAME COLUMN proposal_paths TO proposal_ids`。双入口在 `promote_sessions(...)` 行后各加一行调用（import 同站位）。
- [x] **Step 4: 跑绿** — `pytest tests/test_ledger_migration.py -v` 全绿
- [x] **Step 5: 提交** — `feat(ledger): retire_card_addressing 迁移——DROP proposals.relpath（含索引）+ notifications 列改名，双入口幂等`

### Task 3: 服务层 proposals.py——全链 id 寻址

**Files:**
- Modify: `server/services/proposals.py`（:9-15 模块 doc、:132 输出 dict、:146-153 `record_by_relpath`、:207/:223 注释、:297 事件载荷、:399-425 `display_title`、:428-482 `list_trails`、:485-530 `trail`、:553 list 输出）
- Test: `tests/test_proposals.py`、`tests/test_proposals_validation_audit.py`

**Interfaces:**
- Consumes: Task 1 `get_transition_rows_for_ids(ledger_conn, ids)`
- Produces:
  - `record(conn, record_id: int) -> dict | None`（已存在，唯一查找；`record_by_relpath` 删除）
  - `display_title(record) -> str`——三层链：title → justification 首非空行（≤40 截断）→ type（stem 层与 `_SYN_STEM` 正则删除）
  - `trail(ledger_conn, index_conn, record_id: int) -> list[dict]`——**签名变更**；transition 行形状 `{seq, ts, source, op}`（**无 path 键**）；batch 行保留 `path`；record-less 回退分支删除
  - `list_trails(ledger_conn, index_conn, items) -> list[list[dict]]`——签名不变，内部按 `it["id"]` 键控；`d["path"] != rel` 排除删除（v1 投影阴影行现数据不存在，spec 备案）
  - 事件载荷 `{"id": int, "status": str}`（:297）

- [x] **Step 1: 写失败测试**（test_proposals.py）

```python
def test_display_title_three_layers():
    assert display_title({"title": "T", ...}) == "T"
    assert display_title({"title": "", "justification": "  首行\n第二行", ...}) == "首行"
    assert display_title({"title": "", "justification": "", "type": "summary"}) == "summary"
def test_no_record_by_relpath():
    assert not hasattr(proposals, "record_by_relpath")
def test_trail_by_id_no_path_key_on_transitions(...):
    # 造记录+状态迁移 → trail(conn, index_conn, rec_id) 首行无 "path" 键、有 op
def test_trail_missing_id(...):  # 钉：trail() 对不存在 id 返回空列表（防御）；404 语义由路由层承担
def test_list_trails_keyed_by_id(...):  # 并行 items、transition 行归位到正确记录
def test_event_payload_has_id_not_relpath(...):  # publish 捕获 {"id":…, "status":…}
```

- [x] **Step 2: 跑红** — `pytest tests/test_proposals.py -v`，Expected: FAIL
- [x] **Step 3: 实现** — 按 Interfaces 逐条：删 `record_by_relpath` 与 relpath 再导出；`display_title` 删 stem 层 + `_SYN_STEM`（:399-401）+ docstring 改三层；`list_trails`：`ids = [it["id"] for it in items]`、`tr_map` 按 `proposal_id` 键控、行形状去 path、删排除行；`trail(…, record_id)`：`rec = record(...)`，transition 行去 path，batch 查询改 `get_change_log_rows_by_batches(index_conn, [rec["run_id"]])`（排除参数已无意义），删 else 回退分支；输出 dict（:132/:553）去 relpath 键；:297 载荷改 id；模块 doc 与 :207/:223 注释改写为 id 寻址叙述
- [x] **Step 4: 跑绿** — `pytest tests/test_proposals.py tests/test_proposals_validation_audit.py -v`
- [x] **Step 5: 提交** — `refactor(proposals): 服务层全链 id 寻址——record 唯一查找、display_title 三层、trail/list_trails 按 id、事件载荷 id`

### Task 4: 路由 memory.py + list_proposals 工具

**Files:**
- Modify: `server/routes/memory.py`（:3-6 模块 doc、:82-101 `_guard_proposal_relpath`、:129-290 六条提案路由）
- Modify: `server/agent/tools/list_proposals.py`（:6 docstring、:87 输出）
- Test: `tests/test_memory_api.py`

**Interfaces:**
- Consumes: Task 3 `record`/`trail(…, record_id)`
- Produces: 路由 `/api/memory/proposals`（输出无 relpath 键）、`/api/memory/proposals/{id}`（详情；`id: int` 注记——非整数 → 422 校验错，裁定 R13：不用 `{id:int}` 显式转换器，其与 422 钉互斥）、`/{id}/adopt|revive|reject`（POST）、`/{id}/trail`（GET）；响应统一携 `"id"`；记录不存在 → 404；非整数 id → 422
- **不动**（spec §1）：`_guard_report_relpath`、`/api/memory/reports/*`、`/api/memory/doc/*`（通用 relpath 参数名 + 报告路径语义）

- [x] **Step 1: 写失败测试**（test_memory_api.py）

```python
def test_proposal_routes_by_id(app, ledger):
    # 造 awaiting_review 记录 → POST /{id}/adopt 200 且响应含 "id" 无 "relpath"
    # GET /{id} 200、GET /{id}/trail 200、POST /{id}/reject 200（reason 照旧必填）
def test_proposal_missing_id_404(...):   # 不存在 id → 404
def test_proposal_non_int_id_422(...):   # /api/memory/proposals/abc → 422
def test_list_output_has_no_relpath(...):
```

- [x] **Step 2: 跑红** — `pytest tests/test_memory_api.py -v`，Expected: FAIL
- [x] **Step 3: 实现** — 六路由 `{relpath:path}` → `{id}` + `id: int` 注记（R13：非整数 → 422）；删 `_guard_proposal_relpath`（int 参数天然安全；404 语义由记录查找承担）；响应键 `"relpath"` → `"id"`（:143/:187/:215/:245/:255/:276）；模块 docstring :3-6 顺序敏感注记改写（int 匹配无 catchall 吞噬坑，注册顺序保留为惯例非必需）；list_proposals 工具输出去 relpath 键 + docstring 更新；`tests/test_routes_order.py` 路由表钉同族机械更新（R14）
- [x] **Step 4: 跑绿** — `pytest tests/test_memory_api.py -v`
- [x] **Step 5: 提交** — `refactor(memory): 提案控制台路由按 id——{id:int} 替代 {relpath:path}，guard 删除，响应携 id`

### Task 5: bgagent 链路 + MCP/prompt 文案

**Files:**
- Modify: `server/bgagent/notify.py`（:43 字段、:62 载荷）、`server/bgagent/runner.py`（:546 采集）、`server/bgagent/readback.py`（:97-122）、`server/bgagent/executor.py`（:492）、`server/agent/tools/propose_tools.py`（:151 结果串——裁定 R10 补列）、`server/vault/db/notifications.py`（`proposal_paths` 列读写 ~10 处 → `proposal_ids`；Task 1 起该列已改名，此处为记录在案的破窗收口）、`server/mcp_server.py`（propose docstring、`_mcp_propose` 结果串、`McpExternalGate` 措辞——共 8 处 suggestions 引用）
- Modify: `server/prompts/executor.md`、`config.example.yaml`（注释面，spec §5）
- Test: `tests/test_bgagent_notify.py`、`test_notify_tiers.py`、`test_readback.py`、`test_prompt_consistency.py`、`test_mcp_gate.py`、`test_proposals.py`（propose 结果文案钉）

**Interfaces:**
- Consumes: Task 2 notifications 列名 `proposal_ids`
- Produces: `RunReport.proposal_ids: list[int]`；notifications 行载荷 = JSON id 列表；readback 失败/驳回行形状 `- 失败 #N [type]: reason`（无路径）；propose 结果文案 `proposal #N created (status: X)`（无路径串）

- [x] **Step 1: 写失败测试**

```python
def test_notify_payload_stores_ids(...):   # RunReport(proposal_ids=[3,7]) → notifications 行载荷 JSON == [3,7]
def test_readback_lines_have_no_path(...): # 失败/驳回行含 "#N" 与 "[type]"、不含 "/"
def test_executor_parked_log_uses_id(...): # retired type parked 日志含 rec_id（caplog）
def test_propose_result_has_no_path(...):  # 工具结果串匹配 r"proposal #\d+ created" 且不含 "/"
```

- [x] **Step 2: 跑红** — 相关测试文件，Expected: FAIL
- [x] **Step 3: 实现** — 字段/采集/载荷按 Interfaces 切换（runner :546 `sorted(r["id"] for r in records)`）；readback 行格式切换 + 删「合成寻址值，无实体文件」化石注释段；executor :492 `rel` → `rec_id` 进日志；mcp_server 措辞按 spec §5 清单改写（`McpExternalGate` 错误文案去 suggestions/ 句、propose docstring 同步）；executor.md / config.example.yaml 注释改写（语义保留、词替换，过 `test_prompt_consistency`）
- [x] **Step 4: 跑绿** — `pytest tests/test_bgagent_notify.py tests/test_notify_tiers.py tests/test_readback.py tests/test_prompt_consistency.py tests/test_mcp_gate.py -v`
- [x] **Step 5: 提交** — `refactor(bgagent): 通知链路 proposal_ids——readback/executor/MCP 文案去 relpath；executor.md 与 config.example 注释更新`

### Task 6: 前端——ppId 与 URL 构造器

**Files:**
- Modify: `server/templates/js/api.js`（:271-300 提案方法、:438-441 `_proposalUrl`）、`server/templates/js/app.js`（:76 `ppRel`、:236/:241、:1070/:1111 hash 处理）、`server/templates/js/components/ProposalsPage.js`（relpath find/`data-rel`/pick/`:key`/trail 渲染）、`server/templates/js/components/MonitorPage.js`（:164 Set、:456/:461/:598）、`server/templates/js/utils/vaultLinks.js`（:17-18 `EXCLUDED_TOP` 摘 `'suggestions'` 条目 + 注释改写——:17 的 PROPOSALS_DIR 同值注记随常量删除改写）
- Modify: `tests/test_immersive_shell.py`（:359/:367 peekFeed `proposal_paths` fixture → `proposal_ids` 同族机械更新，裁定 R16）、`tests/test_proposals_page.py`（:135 `openProposals(paths[0])` 串钉同族更新，R16）
- Modify: `tests/functional/seed.py`、`tests/functional/config.example.fun.yaml`、`tests/functional/mock_llm.py`、`tests/functional/run_sentinel_once.py`（:88 `proposal_paths` 循环头 + :89 死引用，R12/R16）
- Test: 静态 JS 钉测试两文件（test_immersive_shell / test_proposals_page）+ `node --check` + functional 套件（如可跑）

**Interfaces:**
- Consumes: Task 4 id 路由、Task 5 `proposal_ids` 通知载荷
- Produces: `_proposalUrl(id, suffix)` = `'/api/memory/proposals/' + id (+ '/' + suffix)`；app 状态 `ppId`（hash 格式 `#prop/<id>`，单点写纪律不变）；`adoptProposal(id)`/`rejectProposal(id, reason)`/`getProposalTrail(id)`/详情按 id；trail 行渲染守卫 path 键可缺席（缺席显示「—」）；MonitorPage 旧通知串（`suggestions/…` 条目）容错：不崩、不产深链、中性呈现（title/type 可显则显）
- **无垫片**（spec §6）：`_proposalUrl` 不得有任何旧前缀回退逻辑

- [x] **Step 1: 按 Interfaces 改写五个 JS 文件**（ppRel→ppId 全改名、hash 格式、`data-rel`→`data-id` 选择器、`:key`、调用参数、trail path 守卫、MonitorPage 容错分支）
- [x] **Step 2: vaultLinks.js EXCLUDED_TOP 摘条目 + 注释改写**
- [x] **Step 3: functional fixture 对齐**（spec §7 + 裁定 R12）——`tests/functional/seed.py`（relpath 示例 → id）、`config.example.fun.yaml`（`target_dir: suggestions` fixture 对齐活配置新口径 + 注释除名）、`mock_llm.py`（如含 suggestions 引用则同步）、`run_sentinel_once.py:89`（死引用 record_by_relpath → id 或删除）
- [x] **Step 4: 验证** — `node --check` 五文件逐一；`grep -n 'relpath\|ppRel\|suggestions/' server/templates/js/` 只剩不动清单面（DocRelated 的 suggestions 字段）；functional 套件如可跑则跑
- [x] **Step 5: 提交** — `refactor(ui): 提案寻址 ppId——_proposalUrl(id)、#prop/<id> 深链、MonitorPage 旧串容错；EXCLUDED_TOP 摘除 suggestions 条目`

### Task 7: 除名——gate/常量/排除集/注释/词表

**Files:**
- Modify: `server/agent/policy.py`（:96-141 `SuggestionsGate` 删、:198 `VAULT_GATES`）、`server/core/constants.py`（`PROPOSALS_DIR` 删 + 头注改写；`VALID_TYPES`/`PROPOSE_FAMILY`/`PROPOSAL_ALIAS` 保留）、`server/core/privacy.py`（:29 import、:49 `_RESERVED_FIRST`）、`server/vault/fs/vault_ops.py`（:17 `EXCLUDED_INDEX_DIRS` + 相关注释）、`server/routes/console.py`（:219-238 注释）、spec §5 其余注释面（`relatedness_rank.py:36/45`、`file_ops.py`、`vault/fs/README.md`、`graph_sql.py` 仅注释核对）
- Modify: `GLOSSARY.md`（3 处：relpath/suggestions 条目 → id 寻址）
- Modify: `server/vault/db/proposal_records.py`（`get_change_log_rows_by_batch_excluding_path` / `get_change_log_rows_by_path` 两个零消费者死函数删除——grep 确认后执行，裁定 R12）
- Modify: `server/config/bgagent.py`（:398 PROPOSALS_DIR 消费——target_dir 校验/豁免逻辑按「区死」收编，裁定 R15）、`server/mcp_server.py`（:89 `McpExternalGate.check` 的「首段 == PROPOSALS_DIR」例外子句死逻辑 → 收为平拒，裁定 R15）
- Modify: 注释波补遗（裁定 R15/Task 3-4 转交）：`server/core/constants.py:11-13` stale 头注、`server/routes/memory.py:89` stale docstring 引用、`server/bgagent/executor.py:9` docstring 与 `server/bgagent/runner.py:45` 事故复盘注释的带斜杠残留（Task 9 探测器 B 零命中依赖此清扫）、`server/bgagent/README.md:30/:100`（`RunReport.proposal_paths` 文档 stale → proposal_ids，Task 5 评审转交）
- Test: `tests/test_privacy_gates.py`、`test_invariants_v2.py`、`test_architecture.py`（import 边钉）

**Interfaces:**
- Consumes: Task 1-5 已清空全部消费者（否则删常量即 break import）
- Produces: `VAULT_GATES = (PrivacyGate,)`；`EXCLUDED_INDEX_DIRS = frozenset({"index"})`；`_RESERVED_FIRST = {".sync", ".trash"}`；`PROPOSALS_DIR` 常量不存在

- [x] **Step 1: 写失败测试**

```python
def test_proposals_dir_constant_gone():
    from server.core import constants
    assert not hasattr(constants, "PROPOSALS_DIR")
def test_excluded_index_dirs_shrunk():
    from server.vault.fs.vault_ops import EXCLUDED_INDEX_DIRS
    assert EXCLUDED_INDEX_DIRS == frozenset({"index"})
def test_suggestions_gate_gone():
    import server.agent.policy as p
    assert not hasattr(p, "SuggestionsGate")
    assert p.VAULT_GATES == (p.PrivacyGate,)
def test_suggestions_writable_now(...):
    # 行为钉：write_doc("suggestions/x.md", …) 不再被 gate 拒（spec §5 残余风险备案的显式化）
def test_privacy_dirs_no_longer_reserve_suggestions():
    # parse_privacy_dirs(["suggestions"]) 不再拒（区死，保留无意义）
```

（存量钉同步改写：test_privacy_gates/test_invariants_v2 中 SuggestionsGate 行为断言删除或改述。）

- [x] **Step 2: 跑红** — 相关测试，Expected: FAIL
- [x] **Step 3: 实现** — 按 Produces 清单逐文件执行；注释面按 spec §5 清单 + `grep -rn 'suggestions/' server/` 现场清点兜底（带斜杠口径）；GLOSSARY 3 处修订
- [x] **Step 4: 跑绿** — **全量回归点**：`pytest tests/ -v`（本任务是全计划第一个全绿检查点；预期仍有红的话逐条归因，除名类残留归 Task 9 钉处理）
- [x] **Step 5: 提交** — `refactor(policy): SuggestionsGate 删除——VAULT_GATES 仅留 PrivacyGate；PROPOSALS_DIR 常量删、排除集缩为 {index}；注释与词表除名`

### Task 8: 磁盘清理（vault 侧，先于生效）

**Files:** `~/md-vault/suggestions/`（4 文件）→ `~/md-vault/.trash/retirement-20261207/`
**Interfaces:** 独立（无代码依赖）；**顺序约束：本任务必须先于用户以新代码重启**（Review Focus #5）

- [x] **Step 1: 前检查** — `ls ~/md-vault/suggestions/`：确认恰为 spec §4 所列 4 文件；如有新增列出并报告（不静默处理）
- [x] **Step 2: 搬移** — `mkdir -p ~/md-vault/.trash/retirement-20261207 && mv ~/md-vault/suggestions/*.md ~/md-vault/.trash/retirement-20261207/ && rmdir ~/md-vault/suggestions`（rmdir 仅当空；非空则报告残留、不强删）
- [x] **Step 3: 验证** — `ls ~/md-vault/.trash/retirement-20261207/` 4 文件在位；`sqlite3 ~/md-vault/.sync/index.db "SELECT seq, op, path, source FROM change_log ORDER BY seq DESC LIMIT 5"` 检查 watcher 是否记了删除行——**如记了，如实报告，不擦除**（一行噪声可接受，权威账本不篡改）
- [x] **Step 4: 无提交**（vault 非本仓库 git 面；完成即勾选）

### Task 9: 退役词钉 + 全绿收口

**Files:**
- Create: `tests/test_retired_zone_pin.py`（文件名不含退役词）
- Delete: `tests/test_suggestions_literal.py`（被替代）
- Test: 本任务即测试

**Interfaces:**
- Consumes: Task 1-7 零残留
- Produces: 双探测器钉——**探测器 A**：`server/**/*.py` 中等于 `"suggestions"` 的字符串字面量（AST，沿 card 15 探测函数），白名单 `{"routes/memory.py": 1}`（DocRelated JSON 键，英语用法保留）；**探测器 B**：`server/` 下全部文本文件（后缀集 `.py/.js/.md/.yaml/.yml/.html/.css`，含 `templates/js`）中 `suggestions/`（带斜杠）子串，白名单 = **空集**（迁移代码只涉列名，spec §7）；两探测器各带合成注入元测试（探测器不失明）；白名单纪律沿旧钉：新增登记 = 强制评审（docstring 声明）

- [x] **Step 1: 写钉文件**（两探测器 + 元测试 + 白名单断言；删除旧 `test_suggestions_literal.py`）
- [x] **Step 2: 跑钉** — `pytest tests/test_retired_zone_pin.py -v`：Expected 全绿（Task 1-7 已清零）；若红 = 残留清点，逐条回对应任务补扫（带斜杠口径）
- [x] **Step 3: 全量收口** — `pytest tests/ -v` 全绿 + `node --check` 抽查前端五文件
- [x] **Step 4: 提交** — `test: 退役词零残留钉（双探测器+元测试）替代 card 15 字面量钉；全量绿收口`

---

## 收尾（非任务，交用户）

- 重启服务使迁移生效（spec §9）；重启前确认 Task 8 已完成。
- vault 待办：`~/md-vault/1-项目/md-repo/bgagent-config.md` 的 suggestions/ 提及待用户同步（或另行拍板代改）。
- spec-2（机器区契约）立案时引用本 spec 为前置。