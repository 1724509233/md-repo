# 勘误 Payload + 状态合并返工 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development（续 `errata-direct-edit` worktree/branch 的 SDD 批）。Steps use checkbox (`- [ ]`) syntax.

**Goal:** 重塑勘误直改模型——删冗余 `candidate` payload 字段、`excerpts.label` 强制、`applied` 态并入 `merged`（12→11 态）、proofreader prompt 按直改模型重写（承重 section_revised）、完成退役清理（errata_index drop）+ 状态面 + 测试全扫。

**Architecture:** 在既有 `errata-direct-edit` branch 上返工。承重面 = ErrataPayload schema（proposal_schema.py）+ 状态机（proposals.py TRANSITIONS/STATUS_ORDER/by_status）+ executor 结局（_apply_errata return / T6 回流 / T7 re-adopt）+ proofreader prompt。Spec §3.1/§3.6 先修订（设计法源），代码随后。旧 merged 勘误 ledger 行 = switchover 数据操作（删）。

**Tech Stack:** Python（FastAPI / pydantic / sqlite3）、vanilla JS（Vue 3 CDN SPA）、pytest。

**Spec:** `docs/superpowers/specs/2026-12-09-errata-direct-edit-design.md`（§3.1 payload + §3.6 状态——Task R1 修订）。前序计划 `docs/superpowers/plans/2026-12-10-errata-direct-edit-impl.md`（T1–T14 已落地；本计划吸收剩余 T11/T15/T16/T17 + 重做 T2/T4/T5/T6/T7/T14 相关面）。SDD 账本 `.superpowers/sdd/2026-12-10-errata-direct-edit-impl/progress.md`。

## Global Constraints（用户裁决 2026-12-11，逐字）

- **`candidate` 删**：与 `section_revised` 冗余（vault 管家抽样证 ≈）；只被 `_apply_errata` 验非空、值不被用。
- **`contradiction` → 一句话**：**prompt 软约束**（教 proofreader 写一句），schema/executor **不**硬校验句数（用户裁：硬校验脆、不值当）。字段仍必填非空。
- **`excerpts.label` 强制**：可选 → 必填非空（每条 excerpt）；细节落 label，与「contradiction 降一句话」闭环。
- **`rationale` 留**：必填非空不变（值不被用，纯审阅上下文）。用户裁「不删」。
- **`applied` 并入 `merged`**：删 `applied` 态；勘误原生命中 → `merged`（非 applied）；`repo_pending→merged`、`conflict→merged`；by_status 12→11。`merged` 成通用「已落地」终态（勘误直改 + summary/reminder/auto 归并共用；审计靠 type + change_log 区分）。
- **旧勘误（ledger `type=errata, status=merged` 卡模型历史行，~14 条）删**：switchover 数据操作（用户「没什么价值」）。删前备份 ledger.db + 级联 proposal_transitions。
- **vault 卡文件（`index/errata/*.md`）留**：用户「留着没事」——**不删文件**。
- **UI 改动（R6）浏览器验收后才提交**（AGENTS.md 硬规）。
- **T3 抽取不波及**：`prepare_errata_payload`（errata_span.py:146-204）只 `{**payload, section_current}` 透传，不碰 candidate/excerpts——payload 重设计不改 T3。
- **账本纪律**：OpenChamber plan + vault backlog 随提交/裁决同步。
- **测试环境**：worktree 无 .venv → `/Users/yq/AI/md-repo/.venv/bin/python -m pytest tests/ -q`（worktree root）。Known flakes：`test_proposals_advance_race` + 间歇 `PytestUnhandledThreadExceptionWarning`（re-run）。基线：T14 后 2577 passed。

## Review Focus（spec 隐含、最可能咬人的 5 个失效模式 → 各归属任务的钉）

1. **合并后修订面板读错态**——R3 后勘误原生命中落 `merged`（非 applied），T14 端点 SQL（proposal_records.py:183）必须读 `('merged','repo_pending')`；残留 `'applied'` → 面板空/漏。钉：R3 端点测试 seed merged 勘误 → 面板返之。
2. **proofreader 不写 section_revised（承重）**——R4 后 proofreader prompt 必须教写 `section_revised`（完整修订节文）；缺它 → 退役后勘误 adopt 必败（executor.py:480 拒 None）。钉：R4 prompt 静态钉含 `section_revised` 指令。
3. **删 candidate 波及存量 payload**——已存 payload（带 candidate）读面不得炸；新 payload（无 candidate）须过校验。钉：R2 schema 测试（旧 payload 含 candidate 仍可读/executor 不再要 candidate；新 payload 无 candidate 过闸）。
4. **norm_heading_text 迁移断 import（承重）**——R5 把 `norm_heading_text`/HEADING_RE 迁 errata_span.py，但 T14 端点（console.py:381）从 `..vault.orchestration.errata` import 它；迁移不同批改端点 import → 修订面 import 即断。钉：R5 architecture/endpoint import 测试。
5. **旧勘误删除时序**——R7 若在合并码部署前删，现产（旧码读 errata_index，不读 merged 勘误行）无害；若合并部署而未删旧勘误 → 面板被旧卡模型 merged 行灌污。钉：R7 switchover 核查（删旧勘误 + 部署合并码同批；面板只显新勘误）。

---

### Task R1: Spec 修订（§3.1 payload + §3.6 状态）

**Files:**
- Modify: `docs/superpowers/specs/2026-12-09-errata-direct-edit-design.md`（§3.1 ErrataPayload 契约 + §3.6 状态机图）

**决策（实现者不可独自决定——全部写进 spec）：**
- §3.1：ErrataPayload 字段集 = `{target, section, section_revised, contradiction, rationale, excerpts:[{path, quote, label}]}`——**删 `candidate`**；`contradiction` 注「一句话阐述矛盾点（prompt 软约束，schema 不硬校验句数）」；`excerpts.label` 注「必填非空」；`rationale` 留。
- §3.6：状态图删 `applied`；`adopted → {merged, failed, repo_pending, conflict}`；`repo_pending → {merged, rejected}`；`conflict → {merged, conflict, rejected}`；`merged → ∅`（通用已落地终态）；by_status 11 态。注明「勘误直改结局落 merged（非 applied）；merged 与 summary/reminder/auto 共用，审计靠 type+change_log 区分」。
- §3.5/§3.4：旧 merged 勘误行 switchover 删（vault 卡文件留）。

- [ ] **Step 1:** 修订 spec §3.1（payload 字段集 + candidate 删 + contradiction 一句话软约束 + excerpts.label 必填 + rationale 留）。
- [ ] **Step 2:** 修订 spec §3.6（状态图删 applied、转移改 merged、by_status 11、审计区分注记）。
- [ ] **Step 3:** 修订记录追加（2026-12-11 返工裁决：payload 冗余清理 + 状态合并；引用户裁）。
- [ ] **Step 4: 验证**——spec 自洽（§3.1 字段集 = 后续 R2 实现；§3.6 图 = R3 实现）。
- [ ] **Step 5: 提交**——`git commit -m "spec(errata): payload 冗余清理 + applied 并入 merged（返工裁决）"`

---

### Task R2: Payload schema + 校验返工

**Files:**
- Modify: `server/services/proposal_schema.py:258-317`（ErrataPayload）、`:114`（`_E_ERR_NOT_DICT` 消息）
- Modify: `server/bgagent/executor.py:504-526`（`_apply_errata` 证据字段校验）
- Modify: `server/agent/tools/propose_tools.py:100-109`（propose_errata 描述）
- Test: `tests/test_proposals_validation_audit.py`、`tests/test_errata_direct_edit.py`

**Interfaces:**
- Produces: ErrataPayload 字段集（R3+ 消费）；`_check_excerpts` 强制 label（executor 同形校验）。

- [ ] **Step 1: 写失败测试**——(a) 新 payload（无 candidate、excerpts 带 label）过闸；(b) 缺 excerpt label → 拒；(c) 旧 payload（带 candidate）读面不炸（executor 不再要 candidate）；(d) contradiction 仍必填非空（但句数不校验）。
- [ ] **Step 2:** 跑测试验红。
- [ ] **Step 3: 实现**——
  - `ErrataPayload`：删 `candidate: Any = Field(...)`（:278）+ 从 `_check_fields` validator（:282）移除 `"candidate"`；docstring（:259-271）更新字段集。
  - `_check_excerpts`（:305-317）：每条 `e` 加 `if not _nonblank(e.get("label")): raise`（label 必填）；错误消息更新 `{path, quote, label}`。
  - `_E_ERR_NOT_DICT`（:114）：消息去 candidate、加 label。
  - `_apply_errata` 校验（executor.py:504-526）：删 `candidate = ...`（:507）+ 从 `if not contradiction or not candidate or not rationale`（:509）移除 candidate；excerpts 循环（:520-526）加 label 非空校验（与 schema 同形——写边界防御复算）。
  - `propose_tools.py:107` 描述：去 candidate、加 section_revised、excerpts label 必填。
- [ ] **Step 4:** 跑测试验绿（`pytest tests/test_proposals_validation_audit.py tests/test_errata_direct_edit.py -q`）。
- [ ] **Step 5: 全量**——`pytest tests/ -q`（预期基线 2577 ± 改动钉）。
- [ ] **Step 6: 提交**——`git commit -m "refactor(errata): payload 删 candidate + excerpts.label 强制（contradiction 一句话软约束在 prompt/R4）"`

---

### Task R3: 状态合并（applied → merged）

**Files:**
- Modify: `server/services/proposals.py`（TRANSITIONS:102-126、STATUS_ORDER:419-429、by_status:561-588、docstring:14-42）
- Modify: `server/bgagent/executor.py`（_apply_errata return:632、T6 回流 advance:727 + log:740、docstring:35/69/443/642/671/834/889、counter:20/829/942）
- Modify: `server/routes/memory.py`（T7 re-adopt:274/277/283、docstring:206/247/251）
- Modify: `server/vault/db/proposal_records.py`（SQL:183、docstring:167/174）
- Modify: `server/routes/console.py`（docstring:355/365）
- Test: `tests/test_proposals.py`、`tests/test_errata_direct_edit.py`、`tests/test_executor_errata_reject.py`、`tests/test_errata_web.py`、memory route 测试

**Interfaces:**
- Consumes: R1 spec §3.6 状态图。
- Produces: 11 态状态机（R6 前端消费）；`merged` = 勘误直改 + 他类通用终态。

- [ ] **Step 1: 写失败测试**——(a) `adopted→merged` 合法（勘误原生命中）、`adopted→applied` 非法（applied 态删）；(b) `repo_pending→merged`、`conflict→merged` 合法；(c) by_status 11 键（无 applied）；(d) T14 端点 seed `status=merged` 勘误 → 面板返之（SQL 读 merged/repo_pending）。
- [ ] **Step 2:** 跑测试验红。
- [ ] **Step 3: 实现**——
  - `proposals.py` TRANSITIONS：`adopted` 去 `"applied"`（:110）；`repo_pending`→`{"merged","rejected"}`（:117）；`conflict`→`{"merged","conflict","rejected"}`（:121）；**删 `"applied": frozenset()`**（:123）；docstring（:14-42）+ 注释（:105-123）改述。
  - `STATUS_ORDER`（:419-429）：删 `"applied": 9`，renumber（merged 邻序）。
  - `by_status`（:574-576）：状态列表去 `"applied"`（12→11）。
  - `executor.py`：_apply_errata 原生命中 `return "applied"`（:632）→ `return "merged"`；T6 回流 `advance(..., "applied", ...)`（:727）→ `"merged"` + log（:740）；docstring/注释（:35/69/443/642/671/834/889）改述；counter key `repo_pending_applied`（:20/829/942）**保留 key**（metrics 消费者不动）+ 注释改述「repo_pending→merged 回流关单」。
  - `memory.py`（T7 re-adopt）：`if outcome == "applied"`（:274）→ `"merged"`；`advance(..., "applied", ...)`（:277）→ `"merged"`；`return {"status": "applied"}`（:283）→ `"merged"`；docstring（:206/247/251）。
  - `proposal_records.py`：SQL `status IN ('applied','repo_pending')`（:183）→ `('merged','repo_pending')`；docstring（:167/174）。
  - `console.py`：docstring（:355/365）`applied`→`merged`。
- [ ] **Step 4:** 跑测试验绿（test_proposals + test_errata_direct_edit + test_errata_web + memory route）。
- [ ] **Step 5: 全量**——`pytest tests/ -q`。
- [ ] **Step 6: 提交**——`git commit -m "refactor(errata): applied 并入 merged（12→11 态；勘误直改终态 = merged）"`

---

### Task R4: T16 prompts / GLOSSARY / AGENTS 同步（承重 proofreader）

**Files:**
- Modify: `server/prompts/proofreader.md:22`（整契约重写——**承重**）
- Modify: `server/prompts/sentinel.md`（§6.3 作废 + :49/61 move-钩子描述 stale）
- Modify: `GLOSSARY.md:139-141`（errata 词条重写）、`:88/92`（矛盾批注员「原文永不改」反转）、`:162`（取代边）
- Modify: `AGENTS.md`（写入与审计：executor 直改纪律行）
- Modify: `server/prompts/executor.md:5`、`server/prompts/narrator.md:16`
- Modify: `server/services/proposal_schema.py`（`RETIRED_REDIRECTS["correction"]` 措辞，T2 carry）、`server/services/proposals.py:51`（stale D6 注释，T5 carry）、`server/vault/orchestration/errata.py:189`（stale docstring，T14 reviewer carry）
- Test: prompts/GLOSSARY 静态钉

- [ ] **Step 1: proofreader.md:22 整契约重写（承重）**——新 payload 契约：`{target, section, section_revised（完整修订节文——adopt 期 executor 直改本体的落地文，必写）, contradiction（一句话阐述矛盾点）, rationale（判断依据）, excerpts:[{path, quote, label（必填——一句话标该摘录支撑什么）}]≥2}`；**删 candidate**；铁律反转：「原文永不改 / 落矛盾卡」→「**提案期给节标识 + 完整修订文 section_revised，现行文服务端抽取；人采纳后 executor 直改本体节**」。
- [ ] **Step 2:** sentinel.md §6.3 勘误保鲜巡检整节作废 + :49/61 move-钩子兜底描述 stale 改述（T12 carry）；executor.md:5（errata handler 不写机器区）；narrator.md:16。
- [ ] **Step 3:** GLOSSARY errata 词条 139-141 整条重写（直改模型）；矛盾批注员 88/92「原文永不改」反转；取代边 162；RETIRED_REDIRECTS["correction"] 措辞；proposals.py:51 + errata.py:189 stale 注释/docstring。
- [ ] **Step 4:** AGENTS.md「写入与审计」加 executor 直改纪律行（executor 写用户内容、register 前置、快照、TOCTOU 复核）。
- [ ] **Step 5: 验证**——prompt/GLOSSARY 静态钉绿；**Review Focus #2 钉**：proofreader 静态测试含 `section_revised` 指令（承重）。
- [ ] **Step 6: 提交**——`git commit -m "docs(errata): proofreader 直改契约重写（section_revised 承重）+ GLOSSARY/sentinel/AGENTS 同步"`

---

### Task R5: T11 清理（errata_index drop + 共享底座删 + norm_heading 迁移）

**Files:**
- Modify: `server/vault/orchestration/file_ops.py:149/163/217`（抽取触发停）
- Modify: `server/vault/db/errata_sql.py`（drop errata_index + 删 errata_for_target/count_errata_for_target）
- Modify: `server/vault/orchestration/errata.py`（删共享底座 trio：errata_verdict_lines/errata_card_view/errata_card_body；norm_heading_text/HEADING_RE **迁 errata_span.py**）
- Modify: `server/vault/orchestration/errata_span.py`（接收 norm_heading_text/HEADING_RE）
- Modify: `server/routes/console.py:381`（**端点 import 改 errata_span——承重 Review Focus #4**）
- Modify: `server/vault/orchestration/indexer.py:162/173` + `server/services/recovery.py:257`（errata 表移出重建/恢复批）
- Test: `tests/test_errata_span.py`、`tests/test_architecture.py`、`tests/test_errata_wiring.py`、architecture_baseline.json

- [ ] **Step 1:** 停抽取触发（file_ops.py:149/163/217 errata_extract_file 调用）；drop errata_index 表（migration 或退役脚本）；errata 表移出 rebuild_all/recovery（indexer:162/173、recovery:257——Review Focus 关联 spec §3.4-1：clear-first 重建不得碰已 drop 表）。
- [ ] **Step 2:** `norm_heading_text`/HEADING_RE 从 errata.py **迁 errata_span.py**（留用——直改节定位诊断 + T14 端点消费）；**同批更新 console.py:381 端点 import**（errata→errata_span，承重——否则修订面 import 即断）；删共享底座 trio（errata_verdict_lines/errata_card_view/errata_card_body——T14 后零生产调用方）+ errata_sql 函数（errata_for_target/count_errata_for_target——T13/T14 后零消费）。
- [ ] **Step 3: 验证**——全库重建/恢复演练不碰 errata 表；`pytest tests/test_errata_span.py tests/test_architecture.py -q` 绿；端点 import 不断（Review Focus #4）。
- [ ] **Step 4: 全量**——`pytest tests/ -q`。
- [ ] **Step 5: 提交**——`git commit -m "retire(errata): errata_index drop + 共享底座删 + norm_heading 迁 errata_span（端点 import 同批改）"`

---

### Task R6: T15 状态面（11 态）+ 动作按钮【UI 验收停点】

**Files:**
- Modify: `server/templates/js/components/ProposalsPage.js:60-64`（STATUS_LABEL/FILTER_STATUSES——11 态，merged=「已落地」涵盖勘误直改）、`components/MonitorPage`（显示族映射：merged 归「已处理」族、repo_pending+conflict 归「待人」族）、`server/templates/js/app.js:901-907`（rail 徽标「需人参与」+= conflict + repo_pending）、reminders `_STATUS_ZH`、`api.js getMemoryStatus` 消费者（by_status 11）
- Modify: `server/templates/js/components/ProposalsPage.js`（**动作按钮**——T7 carry：conflict/repo_pending 的 reject + re-adopt 接 memory.py 路由；现 adopt/reject 按钮 gate 在 awaiting_review）
- Test: `tests/test_machine_zone_ui.py`、`tests/test_web_ui_audit.py`

- [ ] **Step 1:** 11 态登记（STATUS_LABEL/FILTER/_STATUS_ZH/by_status 消费）；MonitorPage 显示族映射；rail 徽标 += conflict/repo_pending（需人态不静默沉没，Review Focus 关联 T6 carry）。
- [ ] **Step 2:** 动作按钮 wire（conflict re-adopt/reject + repo_pending reject 接 T7 memory.py 路由；reject_reason 必填循 T6 guard）。
- [ ] **Step 3: 验证**——静态钉绿；**用户浏览器验收**（11 态格 + 徽标 + 动作按钮，UI 纪律：验收后才提交）。
- [ ] **Step 4: 提交（验收后）**——`git commit -m "feat(ui): 11 态契约面 + 显示族映射 + rail 徽标 + conflict/repo_pending 动作按钮"`

---

### Task R7: 旧勘误清除（switchover 数据操作）

**Files:** 无新代码——ledger 数据操作（`~/md-vault/.sync/ledger.db`）。

**前置时序：** switchover（合并码部署）时与 T9 definitive drain 同批——删旧 merged 勘误行 + 清零在途旧形态提案，一次完成。

- [ ] **Step 1:** 备份 ledger.db（cp）。
- [ ] **Step 2:** 核数（`SELECT id FROM proposals WHERE type='errata' AND status='merged'`——~14 条旧卡模型行）。
- [ ] **Step 3:** DELETE 旧 merged 勘误行 + 级联删其 proposal_transitions（`WHERE proposal_id IN (...)`）。vault 卡文件（`index/errata/*.md`）**留**（用户裁）。
- [ ] **Step 4: 验证**——面板（R3 后读 merged/repo_pending）只显新直改勘误、无旧卡模型灌污（Review Focus #5）；definitive drain：在途旧形态 = 0。
- [ ] **Step 5:** 记入账本（switchover 操作记录）。

> **注：R7 是部署时操作，非 worktree 代码任务**——与 T9 drain 同批在 merge/deploy 执行。计划内登记防漏。

---

### Task R8: T17 测试面全扫 + baseline R3

**Files:** 全枚举提及 errata/勘误的测试文件（spec §3.4-13 重点：test_errata_web/test_errata_wiring/test_executor_errata_reject/test_executor/test_memory_api/test_proposals_validation_audit/test_invariants_v2/test_readback/test_machine_zone_ui/test_web_ui_audit/architecture_baseline.json R3/functional/seed.py）。

- [ ] **Step 1:** 全枚举（grep errata/勘误），逐文件退役/改造/重写钉（R2-R6 的测试 ripple 兜底）。
- [ ] **Step 2:** `architecture_baseline.json` R3 重登记（路由快照随 T14/T7 端点 + R5 import 迁移变动）。
- [ ] **Step 3:** `functional/seed.py` 同步（by_status 11、TRANSITIONS 无 applied）。
- [ ] **Step 4: 验证**——全量 `pytest tests/ -q` 绿。
- [ ] **Step 5: 提交**——`git commit -m "test(errata): 测试面全扫 + baseline R3 重登记 + seed 同步"`

---

## 时序 / 依赖

```
R1 (spec 修订)
  ├─ R2 (payload schema+校验)  ─┐ 都碰 executor.py，串行：
  ├─ R3 (状态合并)            ─┘ R2 校验面 → R3 结局面
  ├─ R4 (T16 docs/proofreader)  ← 承重 section_revised；与 R2 payload 契约同源
  ├─ R5 (T11 清理)              ← norm_heading 迁移须同批改 console 端点 import（承重）
  ├─ R6 (T15 状态面 11 态 + 按钮) ← 依赖 R3（11 态）；UI 验收停点
  └─ R8 (T17 测试全扫 + baseline) ← 最后（兜 R2-R6 ripple）
R7 (旧勘误清除) = switchover 数据操作（与 T9 drain 同批，部署时）
```

**合法停靠点：** R6（UI 浏览器验收）；R7（switchover，worktree 外 ledger 写 + 不可逆删——用户裁时机）；技能四停点（不可逆/安全/worktree 外/计划崩坏）。

**出口：** 勘误模型 = 直改 + merged 通用终态 + payload 精简（无 candidate、excerpts.label 必填）+ proofreader 教 section_revised + 卡机器全退役 + 11 态面 + 测试全绿。旧 merged 勘误行 switchover 清。

---

## 自审（writing-plans checklist）

1. **Spec coverage：** R1 修订 §3.1/§3.6；R2=§3.1 payload；R3=§3.6 状态；R4=§3.4-10/11/12 docs；R5=§3.4-1 清理；R6=§3.6 前端面 + T7 按钮；R7=§3.5 旧勘误；R8=§3.4-13 测试。剩余 T11/T15/T16/T17 全吸收（R5/R6/R4/R8）。✓
2. **Step scan：** 各 step 一个动作 + 可检结果；决策（删 candidate/合并 applied/label 必填/section_revised 承重/norm_heading 迁移）逐字钉。✓
3. **Type consistency：** `merged` 态名一致（R3 状态机 + executor + memory + proposal_records + R6 STATUS_LABEL）；ErrataPayload 字段集一致（R1 spec + R2 schema + R4 proofreader）；excerpts.label 必填一致（R2 schema + executor）。✓
4. **Review Focus：** 5 失效模式各归属任务钉（#1→R3、#2→R4、#3→R2、#4→R5、#5→R7）。✓
5. **Proportion：** 计划 vs spec——返工计划含精确 file:line + 决策（实现者不可独自决定者），非代码转录。✓