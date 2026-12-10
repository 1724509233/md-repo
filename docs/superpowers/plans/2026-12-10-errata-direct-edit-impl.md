# 勘误直改模型 · 退役批实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把勘误从「卡模型」（提案→物化卡→投影→读时注入）换成「直改模型」（提案→人审→直接改目标文档），同批退役全部卡机器并把 web 面板改造为修订历史面。

**Architecture:** 新管道与卡机器**共存构建**（Phase 1 建管道，旧卡照常跑），管道经 vault-记忆卡 field 验收后，Phase 2 才退役旧机器 + 改造面板。命中校验 = 节级整换（服务端提案期抽取现行文 + adopt 期 span 校验 + TOCTOU 复核），镜像目标路由 repo_pending 零写。状态机两段式：人 adopt（awaiting_review→adopted）不变，executor 直改分支把 adopted→merged 换成 adopted→applied/repo_pending/conflict。

**Tech Stack:** Python 3 / FastAPI / SQLite（ledger.db 权威 + index.db 可重建）/ pydantic L1 / Vue 3 CDN SPA（无构建步）/ pytest。

**Spec:** `docs/superpowers/specs/2026-12-09-errata-direct-edit-design.md`（已裁决 `b7566c4`，9 问全裁；评审记录 `notes/2026-12-09-errata-direct-edit-review.md`）。

## Global Constraints

- **法源**：取代 2026-12-04 spec §6 勘误接线全部；§2–§5（取代边/三闸/链回显/invalidated）照旧不动。
- **不可变原则**：proposals 表只增不改；rebase 只能是新提案（旧提案留 conflict）。
- **写纪律**：executor 通道 = `ledger.register` **前置**归因 + watcher 记账（不是 `ledger.record`）；batch_id 槽位取 `proposal:<id>`（run_id 已在提案行）。快照 pre-image capture 先于写。
- **归一单一源**：命中校验归一必须复用 `server/services/archive.py:109 normalize_text`（NFC + LF + BOM 剥除 + 逐行 rstrip），不得另写一套（对齐镜像体写入归一）。
- **宁可不换不可错换**：多命中/miss/TOCTOU/标题级别漂移一律 → 零写 + conflict。
- **镜像区 vault 侧零写**：repo_pending 路不碰 vault 文件。
- **文档级勘误不支持**：section 空 → 提案期结构拒（转取代/重写通道）。
- **TTL**：repo_pending/conflict 不走 expire_overdue 14 天窗；账龄靠哨兵 + 人工关单。
- **errata_index drop**：退役即 drop，不进重建批，零特例。
- **UI 改动须用户浏览器验收后才提交**（既有纪律）。
- **仓库写操作后新鲜独立读验证**（本会话伪造事件教训，回显不作数）。

## Review Focus（spec 隐含、最可能咬人的五类，各配 owning task 的钉）

1. **TOCTOU**：命中校验与 atomic_write 之间文档被并发编辑（web save / Obsidian 手编）→ 必须零写 + conflict，不得静默顶掉并发编辑。（Task 4 钉）
2. **多命中歧义**：节文本在文档中出现两次（同名节/重复段）→ 必须 conflict，不得 first-wins 错换。（Task 1/4 钉）
3. **归一不对称**：镜像体由 applier `normalize_text` 写入；命中校验若归一不一致，语义相同的修订文也会 miss → 必须复用同一归一源。（Task 1 钉）
4. **抽取失败静默**：目标节被改名/删除/文档截断 → 提案期抽取必须结构拒，不得产出无 section_current 的提案让 executor 盲改。（Task 3 钉）
5. **repo_pending 静默沉没**：同镜像节两提案双双 pending（adopt 期零校验）且无人关单 → 账龄哨兵必须浮出，不得永久沉没；rail 徽标必须含 repo_pending/conflict。（Task 6/15 钉）

---

## File Structure（创建/修改/删除映射）

**新建：**
- `server/vault/orchestration/errata_span.py` — 节 span 定位/抽取/整换/归一（新管道核心，单实现供提案期抽取 + adopt 期校验共用）。
- `tests/test_errata_span.py`、`tests/test_errata_direct_edit.py` — 新管道钉。

**修改：**
- `server/services/proposal_schema.py:258` — ErrataPayload：section 必填、加 section_revised。
- `server/agent/tools/propose_tools.py:94/179` — ProposeErrataArgs 描述 + ProposeErrataTool 提案期抽取钩子。
- `server/mcp_server.py:606` — _mcp_propose errata 分支：同款抽取 parity。
- `server/bgagent/executor.py:364` — _merge_errata → _apply_errata（直改 + repo_pending 路由）。
- `server/services/proposals.py:81/363/502` — TRANSITIONS/STATUS_ORDER/status_summary 三新态。
- `server/routes/console.py:343` — GET /api/errata → 修订历史端点（数据源 proposals + change_log）。
- `server/templates/js/api.js:38` — getErrata → getRevisions。
- `server/templates/js/utils/errataPanel.js` — 重写为修订历史只读列表。
- `server/templates/js/app.js`、`components/`（EditorPane/MonitorPage/ProposalsPage）、`toc.js`、`style.css` — 面板改造 + 九态契约面 + rail 徽标。
- `server/services/supersession.py:468` — count_errata_for_target 消费退役。
- `server/vault/orchestration/file_ops.py:59` — _refresh_errata_targets_on_move 退役。
- `server/vault/orchestration/indexer.py:162/173`、`server/services/recovery.py:257` — errata 表移出重建批。
- `server/agent/prompts/{proofreader,sentinel,executor,narrator}.md`、`GLOSSARY.md`、`AGENTS.md` — 文案同步。

**删除/退役：**
- read_doc 勘误注入块（`server/agent/tools/read_doc.py:25` _find_section_insert_at 消费面 + 注入接线）。
- errata 写面抽取（`server/vault/orchestration/errata.py` errata_extract_file / errata_index 写）+ errata_index 表（drop）。
- 共享 verdict 底座消费（errata_verdict_lines / errata_card_view）；norm_heading_text/HEADING_RE 迁 errata_span.py 留用。
- `index/errata/` 卡机器（卡转历史只读区；16 文件不动，关单逐张摘 frontmatter）。

---

## Phase 1 · 直改管道（建新的，旧卡照跑）

### Task 1: 节 span / 命中校验模块（errata_span.py）

**Files:**
- Create: `server/vault/orchestration/errata_span.py`
- Test: `tests/test_errata_span.py`

**Interfaces:**
- Consumes: `server.services.archive.normalize_text`（归一单一源）、`errata.norm_heading_text` + `errata.HEADING_RE`（迁入本模块或 import）。
- Produces（Task 3/4 依赖）:
  - `normalize_doc(text: str) -> str` — 委托 archive.normalize_text（禁另写）。
  - `find_section_spans(content: str, section: str) -> list[SectionSpan]` — 全部命中（多命中检测用）。
  - `extract_unique_section(content: str, section: str) -> SectionSpan | Ambiguous | None` — 唯一/歧义/未找到。
  - `section_text(content: str, span: SectionSpan) -> str` — 节现行全文（含标题行）。
  - `replace_section(content: str, span: SectionSpan, revised: str) -> str` — [标题行, 最后命中行] 整换，周围空行原样保留。
  - `SectionSpan`（dataclass）：`start: int, end: int, heading: str`（行索引，含端点）。

- [ ] **Step 1: 写失败测试** `tests/test_errata_span.py`——钉：唯一命中（span 边界 = [标题行, 下一同级/更高级 heading 前一行]）；多命中 → `Ambiguous`；未找到 → `None`；标题级别漂移（`## A`→`### A`）→ None；归一委托 archive（CRLF/NFC/逐行尾空白/首尾空行四形态语义同串）；`replace_section` 逐字节钉（新文 = 原文以 revised 替换 span，周围空行不变）。
- [ ] **Step 2: 跑测试验证失败**——`pytest tests/test_errata_span.py -v`，Expected: FAIL（module not defined）。
- [ ] **Step 3: 实现 errata_span.py**——span 扫描循 `read_doc._find_section_insert_at:25` 的节边界逻辑（norm_heading_text 匹配 + 下一同级/更高级 heading exclusive），但返回全部命中 span（非注入点）；`normalize_doc` 直接 import 委托 archive.normalize_text（单一源，Review Focus #3）；`replace_section` 按 SectionSpan.start/end 切片替换。
- [ ] **Step 4: 跑测试验证通过**——`pytest tests/test_errata_span.py -v`，Expected: PASS。
- [ ] **Step 5: 提交**——`git add server/vault/orchestration/errata_span.py tests/test_errata_span.py && git commit -m "feat(errata): 节 span 定位/抽取/整换模块（归一委托 archive 单一源）"`

### Task 2: ErrataPayload schema 改（section 必填 + section_revised）

**Files:**
- Modify: `server/services/proposal_schema.py:258-296`（ErrataPayload）
- Test: `tests/test_proposals.py`（+ `tests/test_proposals_validation_audit.py`）

**Interfaces:**
- Produces: ErrataPayload 字段 = `target, section（必填非空）, section_revised（必填）, contradiction, candidate, rationale, excerpts（≥2）`。**section_current 不是输入字段**（服务端 Task 3 抽取后并入存储 payload）。
- Consumes（Task 3/4 依赖）: 新 schema 形态。

- [ ] **Step 1: 写失败测试**——钉：section 空/缺省 → 拒（文档级不再支持，Review Focus 关联 spec §3.1）；section_revised 空 → 拒；旧形态 payload（无 section_revised）→ 拒；section 非串 → 拒。
- [ ] **Step 2: 跑测试验证失败**——`pytest tests/test_proposals.py -k errata -v`，Expected: FAIL。
- [ ] **Step 3: 改 ErrataPayload**——`_check_section` 改为非空必填（去「空=文档级」分支）；加 `section_revised: Any` + 非空 validator；excerpts≥2 纪律不动。docstring 同步（slot 键语义退役 → 节修订语义）。
- [ ] **Step 4: 跑测试验证通过** + 全量 `pytest tests/ -q`（schema 改动牵动 test_invariants_v2/test_proposals_validation_audit，须同步更新旧形态断言）。Expected: PASS。
- [ ] **Step 5: 提交**——`git commit -m "feat(proposal): ErrataPayload section 必填 + section_revised（文档级拒）"`

### Task 3: 服务端 section_current 抽取（提案路 + MCP parity）

**Files:**
- Modify: `server/agent/tools/propose_tools.py:179`（ProposeErrataTool 抽取钩子）、`server/mcp_server.py:606`（_mcp_propose errata 分支）
- Test: `tests/test_errata_direct_edit.py`（新）

**Interfaces:**
- Consumes: Task 1 `extract_unique_section` + `section_text`；ErrataPayload（Task 2）。
- Produces（Task 4 依赖）: 存储 payload 含 `section_current`（服务端抽取，agent 不转录）。
- 共享助手 `prepare_errata_payload(vault_dir, payload_dict) -> dict | str`（返回错误串 = 结构拒）：放 errata_span.py 或 proposal_schema.py，propose_tools 与 MCP 共用（单实现，Review Focus #4）。

- [ ] **Step 1: 写失败测试**——钉：抽取成功 → payload 含 section_current（= 目标节现行全文）；节找不到 → 结构拒（错误串，不产提案）；歧义（多命中）→ 结构拒；MCP 分支同款拒形。
- [ ] **Step 2: 跑测试验证失败**——`pytest tests/test_errata_direct_edit.py -v`，Expected: FAIL。
- [ ] **Step 3: 实现抽取钩子**——ProposeErrataTool._execute（或 errata 专用 override）：pydantic 校验后、create() 前，读 target 文档 → `extract_unique_section` → None/Ambiguous 返 Error；否则 `section_text` 并入 payload dict 再 create()。MCP _mcp_propose errata 分支调同一 `prepare_errata_payload`（parity）。
- [ ] **Step 4: 跑测试验证通过** + 全量门。Expected: PASS。
- [ ] **Step 5: 提交**——`git commit -m "feat(errata): 提案期服务端抽取 section_current（消灭 agent 转录漂移）"`

### Task 4: Executor 直改分支（取代 _merge_errata）

**Files:**
- Modify: `server/bgagent/executor.py:364-494`（_merge_errata → _apply_errata）
- Test: `tests/test_errata_direct_edit.py`、`tests/test_executor.py`、`tests/test_executor_errata_reject.py`

**Interfaces:**
- Consumes: Task 1（find_section_spans/replace_section/normalize_doc）、Task 5（advance 新态）、`archive_state.list_pins:39` + `services/archive.dst_in_pin:403`（镜像判定）、`services/archive.normalize_text`（TOCTOU 声明值）。
- Produces: `_apply_errata(conn, vault, p) -> str`（返回 applied/repo_pending/conflict；executor 框架据此 advance adopted→该态）。

- [ ] **Step 1: 写失败测试**——钉五路：① 原生·唯一命中·稳定 → applied + 文档逐字节 = replace_section 结果；② 原生·miss → 零写 + conflict；③ 原生·多命中 → 零写 + conflict；④ **TOCTOU**（校验后改文件 hash）→ 零写 + conflict（Review Focus #1）；⑤ 镜像（pin 命中 / frontmatter 兜底）→ 零写 + repo_pending + best-effort 提示（repo 名 + dst）。另钉：write 走 `ledger.register(batch_id=f"proposal:{p['id']}")` 前置 + snapshot op="update" + finalize。
- [ ] **Step 2: 跑测试验证失败**——`pytest tests/test_errata_direct_edit.py -v`，Expected: FAIL。
- [ ] **Step 3: 实现 _apply_errata**——循 spec §3.2 伪代码：目标探测（pin 子树 ∪ frontmatter 兜底 → 镜像路；否则原生路）；原生路 = 读文档 → normalize_doc → find_section_spans（多命中/miss→conflict）→ TOCTOU（写前记 hash，atomic_write 前重读比对，不符→conflict，循 archive.py:537 rejected_toctou 先例）→ capture(op="update") → replace_section → atomic_write 全文 → ledger.register 前置 → finalize；镜像路 = 零写 → repo_pending（adopt 期零命中校验，spec §2-3 明示）。删卡模板/slot 探针/frontmatter 物化。
- [ ] **Step 4: 跑测试验证通过** + 全量门。Expected: PASS。
- [ ] **Step 5: 提交**——`git commit -m "feat(errata): executor 直改分支（节级整换 + TOCTOU + 镜像路由）取代 _merge_errata"`

### Task 5: 状态机扩展（三新态 × 两段式映射）

**Files:**
- Modify: `server/services/proposals.py:81-90`（TRANSITIONS）、`:363-373`（STATUS_ORDER）、`:502-526`（status_summary by_status 零填充）
- Test: `tests/test_proposals.py`、`tests/test_memory_api.py`

**Interfaces:**
- Produces（Task 6/7 依赖）: 新态 applied/repo_pending/conflict 的转移合法性 + by_status 形态。
- **两段式映射（关键，钉死）**：人 adopt 仍 `awaiting_review → adopted`（不变）；executor 直改产出 `adopted → applied|repo_pending|conflict`（取代 adopted→merged 的 errata 路径）。spec §3.6 转移图是逻辑视图，实施落两段式。

- [ ] **Step 1: 写失败测试**——钉转移合法性：adopted→applied/repo_pending/conflict 合法；adopted→merged 对 errata 不再出现（其他类型仍 merged）；repo_pending→applied/rejected；conflict→applied/conflict/rejected；by_status 零填充含 12 态（9+3）；STATUS_ORDER 含三新态。
- [ ] **Step 2: 跑测试验证失败**——`pytest tests/test_proposals.py -k status -v`，Expected: FAIL。
- [ ] **Step 3: 改 proposals.py**——TRANSITIONS：`"adopted"` 加 `{"applied","repo_pending","conflict"}`（保留 merged/failed 供他类）；新增 `"repo_pending": {"applied","rejected"}`、`"conflict": {"applied","conflict","rejected"}`。STATUS_ORDER：repo_pending/conflict 归「待人」高优先（awaiting_review 邻位），applied 归终态（merged 邻位）——具体 int 实施定。status_summary by_status 零填充元组加三新态（9→12，**API 形态变更，poller/前端须同步**——Task 15）。
- [ ] **Step 4: 跑测试验证通过** + 全量门（test_memory_api by_status 形态断言同步）。Expected: PASS。
- [ ] **Step 5: 提交**——`git commit -m "feat(proposals): 三新态 TRANSITIONS/STATUS_ORDER/by_status（两段式映射）"`

### Task 6: repo_pending 跟踪 + 哨兵账龄 + 人工关单

**Files:**
- Modify: `server/bgagent/executor.py`（哨兵巡检段）、`server/services/proposals.py`（关单 advance）、sentinel 提示词（账龄提醒一行）
- Test: `tests/test_errata_direct_edit.py`

**Interfaces:**
- Consumes: Task 5（repo_pending→applied/rejected）、Task 1（回流命中校验 section_revised）、`archive_sha`（镜像落地信号，client/archive.py:70）。
- Produces: repo_pending 混合关单（命中自动关 + sha 变哨兵候选 + 人工 reject 附理由）。

- [ ] **Step 1: 写失败测试**——钉：① 回流文命中 section_revised → 自动 applied；② 镜像 archive_sha 变而 miss（人改写措辞）→ 哨兵候选（不自动关，浮出待人确认）；③ 人工 reject → rejected + reject_reason 落账（非 None，修 5 条全 None 缺口）；④ 长龄 repo_pending → 哨兵账龄提醒浮出（Review Focus #5，不静默沉没）。
- [ ] **Step 2: 跑测试验证失败**。Expected: FAIL。
- [ ] **Step 3: 实现**——哨兵巡检加 repo_pending 账龄 + 落地信号检查（archive_sha 变更比对建单时值；命中 section_revised → advance applied；sha 变 miss → 候选提醒）；人工关单走 advance(repo_pending→rejected) + reject_reason 必填。
- [ ] **Step 4: 跑测试验证通过** + 全量门。Expected: PASS。
- [ ] **Step 5: 提交**——`git commit -m "feat(errata): repo_pending 混合关单 + 哨兵账龄 + 人工出口（理由落账）"`

### Task 7: conflict 动作集（re-adopt / reject / rebase）

**Files:**
- Modify: `server/routes/console.py`（re-adopt 入口）、`server/services/proposals.py`（conflict 转移已有 Task 5）、`server/agent/tools/`（agent 侧 re-adopt，可选）
- Test: `tests/test_errata_direct_edit.py`

**Interfaces:**
- Consumes: Task 4（直改逻辑重跑）、Task 5（conflict→applied/conflict/rejected）。
- Produces: conflict 三动作——reject（既有 advance，TRANSITIONS 已允许 conflict→rejected）/ re-adopt（重跑直改：命中→applied+改文档，仍 miss→留 conflict）/ rebase（人另起新提案，旧留 conflict，不可变）。

- [ ] **Step 1: 写失败测试**——钉：re-adopt 命中 → applied + 文档改；re-adopt 仍 miss → 留 conflict（零写）；reject → rejected + 理由；rebase = 新提案 id（旧 conflict 不动）。
- [ ] **Step 2: 跑测试验证失败**。Expected: FAIL。
- [ ] **Step 3: 实现 re-adopt 入口**——console 端点（POST /api/memory/proposals/{id}/re-adopt）：对 conflict 提案重跑 _apply_errata 直改逻辑（非裸 advance——须产副作用）；成功 advance conflict→applied，失败留 conflict。reject/rebase 复用既有面（reject 已通；rebase = 人再 propose）。
- [ ] **Step 4: 跑测试验证通过** + 全量门。Expected: PASS。
- [ ] **Step 5: 提交**——`git commit -m "feat(errata): conflict 动作集（re-adopt 重跑直改 / reject / rebase）"`

### Task 8: 管道 field 验收（vault-记忆卡，开问 2 裁决）

**Files:**
- 无新代码——跑 Task 1-7 管道于真实 vault 原生文档 `3-资源/vault-记忆.md`（「历史与沿革要点」节，「MOC 重建 33→13」单行修正）。
- 关单脚本（摘 frontmatter，幂等，正文逐字节不动）——可复用 §9-4 关单脚本形态。

**Interfaces:** Consumes: 全管道（Task 1-7）。

- [ ] **Step 1: 期 0 drain 前置检查**——查在途旧形态 errata 提案（awaiting_review/adopted），有则先逐条裁决（见 Task 9）。
- [ ] **Step 2: 新管道提案**——propose_errata（新 schema：target=3-资源/vault-记忆.md, section=历史与沿革要点, section_revised=修正行, excerpts≥2 从卡正文取）→ 验服务端抽取 section_current 成功落入 payload。
- [ ] **Step 3: 人审 + adopt**——用户审 section_revised（逐字节替换文）→ adopt（awaiting_review→adopted）→ executor 直改（adopted→applied）。**用户审是闸门，非自动**。
- [ ] **Step 4: 验全链**——文档逐字节 = 修正后；snapshot pre-image 可回滚；change_log 归因 batch_id=proposal:<id>；watcher 恰一行；FTS/segments 跟随（新文可搜）；提案 status=applied。
- [ ] **Step 5: 卡关单**——框架脚本摘 vault-记忆卡 frontmatter（转惰性，正文不动，幂等）。
- [ ] **Step 6: 验收记录**——直改路端到端验证通过 = 管道 field 验收盖章；结果记入账本。

> **Phase 1 出口 = 管道可跑 + vault-记忆 field 验收过。旧卡机器仍照跑（未退役）。**

---

## Phase 2 · 卡机器退役 + 面板改造（拆旧的）

> **前置：Task 9 drain 清零在途旧形态提案。** 退役批同批落（spec §3.5 立即退役）。

### Task 9: 期 0 drain（在途旧形态提案清零）

**Files:** 无新代码——账本操作。
- [ ] **Step 1:** 查 awaiting_review/adopted 的旧形态 errata 提案（payload 无 section_revised）。
- [ ] **Step 2:** 逐条裁决：旧模型 adopt（物化卡，随退役批关）或 reject 终态化。
- [ ] **Step 3: 验证**——在途旧形态 errata 提案 = 0（新 schema 下不再结构 ValueError）。

### Task 10: 注入退役（read_doc）

**Files:**
- Modify: `server/agent/tools/read_doc.py`（删勘误注入块 + verdict 消费 + 卡路径 grounded lift；_find_section_insert_at:25 若仅注入用则删，span 逻辑已迁 errata_span）
- Test: `tests/test_errata_wiring.py`、`tests/test_readback.py`（退役/同步）

- [ ] **Step 1:** 删 read_doc 注入接线（§6.2 内联块 + errata_verdict_lines 消费 + grounded lift）。
- [ ] **Step 2:** 同步 test_errata_wiring/test_readback（注入断言退役）。
- [ ] **Step 3: 验证**——`pytest tests/test_readback.py tests/test_errata_wiring.py -q` 绿；read_doc 无勘误注入（文档自身即真相）。
- [ ] **Step 4: 提交**——`git commit -m "retire(errata): read_doc 注入退役（文档自身即真相）"`

### Task 11: 抽取停 + errata_index drop

**Files:**
- Modify: `server/vault/orchestration/errata.py`（写面抽取停）、`server/vault/db/errata_sql.py`（drop）、`server/vault/orchestration/indexer.py:162/173` + `server/services/recovery.py:257`（errata 表移出重建批）
- Test: `tests/test_errata_web.py` 等（抽取停断言）

- [ ] **Step 1:** 停抽取调用点（errata_extract_file 写面）；drop errata_index 表（migration 或退役脚本）；从 rebuild_all / recovery 重建批移除 errata 表（Review Focus 关联 spec §3.4-1：clear-first 重建不得再碰已 drop 表）。
- [ ] **Step 2:** norm_heading_text/HEADING_RE 迁 errata_span.py（留用，直改节定位诊断）；errata_verdict_lines/errata_card_view 退役（卡读面消失）。
- [ ] **Step 3: 验证**——全库重建/恢复演练不碰 errata 表；`pytest -q` 绿。
- [ ] **Step 4: 提交**——`git commit -m "retire(errata): 抽取停 + errata_index drop + 重建批移出（零特例）"`

### Task 12: move 保鲜钩子退役

**Files:**
- Modify: `server/vault/orchestration/file_ops.py:59-127`（_refresh_errata_targets_on_move 删）、`:297-303`（apply_change 调用点删）
- Test: move 相关测试同步

- [ ] **Step 1:** 删 _refresh_errata_targets_on_move + apply_change 调用点（死代码变活雷，spec §3.4-7）。
- [ ] **Step 2: 验证**——move 测试绿；钩子无残留引用。
- [ ] **Step 3: 提交**——`git commit -m "retire(errata): move 保鲜钩子退役（卡退役后读冻结表行改写历史卡 = 活雷）"`

### Task 13: 链回显计数退役 + 闸②改述

**Files:**
- Modify: `server/services/supersession.py:468-475`（count_errata_for_target 消费退役）、`docs/superpowers/specs/2026-12-04-doc-supersession-lifecycle-design.md` §4（闸②义务改述：「勘误卡或新文档处理」→「新文档处理」）、`server/agent/prompts/sentinel.md:47`（同引改述）
- Test: supersession 计数钉（**必红→改述，非「续跑全绿」**，spec §3.4-8 更正 v1 自相矛盾）

- [ ] **Step 1:** 退役 count_errata_for_target 消费；改述 supersession spec §4 闸② + sentinel.md:47（义务存活、手段退役）。
- [ ] **Step 2:** 同步 supersession 计数钉（消费退役 → 钉改述）。
- [ ] **Step 3: 验证**——`pytest tests/test_supersession_readside.py -q` 绿（计数消费退役后形态）。
- [ ] **Step 4: 提交**——`git commit -m "retire(errata): 链回显计数退役 + 闸②义务改述（手段退役、义务存活）"`

### Task 14: 面板/端点改造为修订历史【UI 验收】

**Files:**
- Modify: `server/routes/console.py:343-392`（GET /api/errata → 修订历史端点；数据源 proposals[type=errata, 终态 applied/repo_pending 人工关] + change_log[batch_id=proposal:<id>]，**不依赖 errata_index**）
- Modify: `server/templates/js/api.js:38`（getErrata → getRevisions）、`utils/errataPanel.js`（重写只读列表）、`app.js`（errataCard computed/errataForDoc → 修订历史取数；回程 chip 随卡视图退役）、`components/EditorPane`（注入位保留）、`toc.js`（标题隔离随改）、`style.css`（两组样式随改）
- Test: `tests/test_errata_web.py`（23 例改造重写）、`tests/test_machine_zone_ui.py`、`tests/test_web_ui_audit.py`

**Interfaces:** Produces: 修订历史面 payload = 时间线（时间 + 节 + 提案 id + 一行摘要），只读。

- [ ] **Step 1: 写失败测试**——端点返回文档修订时间线（数据源 proposals + change_log，非 errata_index）；payload 形态（时间/节/id/摘要）。
- [ ] **Step 2:** 改造端点 + JS（api.js getRevisions、errataPanel.js 重写、app.js 取数、EditorPane/toc/style 随改）。
- [ ] **Step 3:** test_errata_web 23 钉改造重写（修订历史面断言）。
- [ ] **Step 4: 验证**——`pytest tests/test_errata_web.py -q` 绿；**用户浏览器验收修订历史面**（UI 纪律：验收后才提交）。
- [ ] **Step 5: 提交（验收后）**——`git commit -m "feat(errata): web 面板留壳改修订历史（proposals+change_log 权威源，开问 4）"`

### Task 15: 九态契约面（三新态落点）

**Files:**
- Modify: `server/templates/js/components/MonitorPage`（3×3 九态格 → 显示族映射：applied 并入「已处理」族、repo_pending+conflict 并入「待人」族，格不变）、`components/ProposalsPage`（STATUS_LABEL/FILTER_STATUSES 加三新态）、`server/templates/js/app.js:901-907`（rail 徽标「需人参与」+= conflict + repo_pending，Review Focus #5）、reminders `_STATUS_ZH`、`api.js getMemoryStatus` 消费者（by_status 12 态）
- Test: `tests/test_machine_zone_ui.py`、`tests/test_web_ui_audit.py`（静态钉）

- [ ] **Step 1:** 三新态登记（STATUS_LABEL/FILTER/_STATUS_ZH/by_status 消费）；MonitorPage 显示族映射（3×3 格不变）；rail 徽标 += conflict/repo_pending（需人态不静默沉没）。
- [ ] **Step 2: 验证**——静态钉绿；**用户浏览器验收**（九态格 + 徽标，UI 纪律）。
- [ ] **Step 3: 提交（验收后）**——`git commit -m "feat(ui): 九态契约面三新态登记 + 显示族映射 + rail 徽标补需人态"`

### Task 16: prompts / GLOSSARY / AGENTS 同步

**Files:**
- Modify: `server/agent/prompts/proofreader.md`（整契约重写：「原文永不改」铁律反转 → 提案期只给节标识 + 修订文、现行文服务端抽取；candidate 语义降格）、`sentinel.md`（§6.3 勘误保鲜巡检整节作废 + 闸②改述）、`executor.md:5`（errata handler 不再写机器区）、`narrator.md:16`（顺手）
- Modify: `GLOSSARY.md`（errata 词条 139-141 整条重写；矛盾批注员/proofreader 词条 88/92「原文永不改」反转；取代边词条 162 吸收核对引勘误卡改述）、`AGENTS.md`（「写入与审计」加 executor 直改纪律行：executor 写用户内容、register 前置、快照、TOCTOU 复核）
- Test: prompts/GLOSSARY 静态钉

- [ ] **Step 1:** 四 prompts + 三 GLOSSARY + AGENTS 纪律行同步（spec §3.4-10/11/12）。
- [ ] **Step 2: 验证**——静态钉绿；文案口径与裁决一致。
- [ ] **Step 3: 提交**——`git commit -m "docs(errata): prompts/GLOSSARY/AGENTS 同步直改模型（铁律反转 + 直改纪律行）"`

### Task 17: 测试面全扫（46 文件）

**Files:** 全枚举 46 提及 errata/勘误的测试文件（spec §3.4-13 重点：test_errata_web/test_errata_wiring/test_executor_errata_reject/test_executor/test_memory_api/test_proposals_validation_audit/test_invariants_v2/test_readback/test_machine_zone_ui/test_web_ui_audit/architecture_baseline.json R3 重登记/functional/seed.py）。
- [ ] **Step 1:** 实施时全枚举（grep errata/勘误），逐文件退役/改造/重写钉。
- [ ] **Step 2:** architecture_baseline.json R3 重登记（路由快照随端点改造）。
- [ ] **Step 3: 验证**——全量 `pytest tests/ -q` 绿；functional/seed.py 同步。
- [ ] **Step 4: 提交**——`git commit -m "test(errata): 测试面全扫退役/改造 + baseline R3 重登记"`

> **Phase 2 出口 = 卡机器全退役 + 面板改修订历史 + 文案同步 + 测试全绿。旧注入/抽取/投影/卡生命周期消失。**

---

## Phase 3 · 迁移跟踪（backlog 管理，非代码任务）

代码侧 Phase 1-2 完成后，存量勘误的仓库侧动作走 backlog（非本计划代码任务）：

- **7 镜像**（开问 3 裁决：并治理批）——backlog 人工跟踪 → 仓库原文修订（docs/superpowers/，同 `d1130a2` 形态）+ md-archive 回流 → 逐张卡关单（摘 frontmatter）。8 段「裁决节」草稿仅存会话历史 → 转写为仓库修订素材是手工重建（从卡正文 + `待办/2026-12-09-errata-候选裁决表.md` 重derive），排期计入。
- **D9**（#96 残余）——仓库侧已修 `d1130a2`；待 md-archive 手跑回流（时机用户裁）+ 卡关单。独立于退役批。
- **无 target 8 文件**（6 已关卡 + 2 维护文件）——历史区保留（清理另裁）。
- **校正覆盖断档**（spec §2-6/§3.5）：退役后到治理批落地前，7 镜像 + D9 读面零注入覆盖——用户裁立即退役已接受（现行注入本是空头声明，损失有限）。

---

## 自审（writing-plans checklist，对照 spec）

1. **Spec 覆盖**：§3.1 schema→Task 2/3；§3.2 adopt 直改→Task 4；§3.3 归一→Task 1；§3.4 十七项退役→Task 10-17（注入/抽取drop/move钩子/链计数/面板/九态/prompts/GLOSSARY/AGENTS/测试）+ Task 11 drop；§3.5 立即退役→Phase 1 建管道 + Phase 2 退役同批 + Phase 3 迁移；§3.6 状态机→Task 5/6/7；§4 四闸→Task 2/3（闸①）/4（闸③）/6（关单）；§5 消费面+修订历史→Task 14；§9 九裁决→全部落任务（开问 1 立即退役=Phase 序、2 vault-记忆=Task 8、3 并批=Phase 3、4 留壳=Task 14、5 conflict 动作=Task 7、6 服务端抽取=Task 3、7 TTL=Task 6、8 drop=Task 11、9 文档级拒=Task 2）。**无遗漏**。
2. **Review Focus 五类**各有 owning task 钉（TOCTOU→T4、多命中→T1/T4、归一→T1、抽取失败→T3、repo_pending 沉没→T6/T15）。
3. **类型一致**：SectionSpan/extract_unique_section/replace_section（T1）→ T3/T4 消费一致；_apply_errata 返回态 → T5 TRANSITIONS 一致；batch_id=proposal:<id>（T4）→ T6/T14 消费一致。
4. **比例**：计划聚焦接口/测试名/验证命令，未转录全部测试体（关键 novel 逻辑给签名 + 断言要点，机械退役给 file:line + 验证）。

## 执行handoff

Phase 1（管道，Task 1-8）产出独立可测软件（新管道与旧卡共存，vault-记忆 field 验收）；Phase 2（退役，Task 9-17）依赖 Phase 1。**可只先执行 Phase 1**（管道落地 + 验收），Phase 2 另行排期。迁移（Phase 3）走 backlog。
