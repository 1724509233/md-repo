# 提案独立页 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把提案从设置弹窗里的 MemoryConsole 子面升格为独立页面（`state.view='proposals'`，`#prop` 深链），含动作悬浮胶囊裁决闭环、整文档来源三层、`proposal_id` 问管家通道。

**Architecture:** 前端新建 `ProposalsPage.js`（队列⇄详情两列工作台 + 屏底胶囊），复用现有 `/api/memory/proposals` 系端点；后端唯一增量 = chat 投递链扩 `proposal_id` 参数（reminder 走 `[当前共审:` 前缀家族，仿 doc_path 的投递预检 + 出队重验）；MemoryConsole 整删、设置页 memory 槽退役。

**Tech Stack:** Python 3.12 / FastAPI / SQLite；Vue 3 CDN SPA（无构建，ES module + `app.component` 注册）；pytest（静态扫模板文本的前端钉 + 端点行为钉）。

**Spec:** `docs/superpowers/specs/2026-11-25-proposals-page-design.md`（设计像预览稿同目录 `-preview.html`，§10 偏差清单以 spec 为准）

## Global Constraints

- **命名纪律（用户拍板）**：一切用户可见文案统一「提案」，不出现「记忆」二字（钮、卡、toast、空态全查）。
- 文案规范：UI 只放判断/行动所需信息；实现 meta（字段名、端点、概念名）不进正文。
- 断点口径统一 `isDesktop = matchMedia(1024)`：`≥1280` 三列；`1024–1279` 来源列浮层；`≤1023` 堆栈（S8）。
- 宽度切换只走 `transform` + 一次性宽度切换，禁宽度逐帧过渡。
- 页面 in-flow 零阴影；全页唯一带影控件 = 动作悬浮胶囊，z-44（新「页内控制带」，AGENTS z 层表补行）。
- 键盘全集只有 `Esc`（关最上层浮层）与 `j/k`（换卡）；a/x/t/f/?/⌥ 一律不实现。
- **IME 红线**：textarea 的 Enter 永远是换行/上屏，页面不挂任何 Enter 提交 handler；Esc 取消带 `isComposing` 守卫。
- 外点守卫纪律：每个浮层 toggle 入口与全部外点监听豁免链同次改动登记（`data-*-toggle`）；新浮层同次登记进 Esc 链（escTarget）。
- 列表拉取用 `api.getMemoryProposals()`（plain fetch，!ok 即 throw）；禁接 ETag-null 语义封装。
- 前端 JS 禁 Python 串 API（casefold/rstrip/lstrip/`in` 词组）。
- 隐私纪律：ref 路径命中隐私区 → 展示/注入均为 `[隐私]` 占位；隐私路径永不带存在性尾标。
- UI 布局任务：pytest 绿 ≠ 完成；须浏览器目检 + 用户拍板后才 commit（AGENTS Frontend UI Workflow 第 3 条）。
- 每任务末尾 commit；测试基线 `pytest tests/ -v` 全绿。

## File Structure

| 动作 | 文件 | 职责 |
|---|---|---|
| Modify | `server/services/proposals.py` | +`display_title(record)` 短标题唯一口径 |
| Modify | `server/routes/memory.py` | list/detail payload +`short_title`；detail +`source_state` |
| Modify | `server/agent/reminders.py` | +`ProposalUserReminder`（`[当前共审:` 前缀家族） |
| Modify | `server/agent/runhub.py` | QueuedMsg.`proposal_id`、`submit` 扩参、`prepare_proposal` 挂点 |
| Modify | `server/agent/agent.py` | chat() 从 ctx["proposal"] 播种 evidence paths |
| Modify | `server/routes/agent.py` | agent_chat 预检（400 互斥/畸形静默/409）、`_prepare_proposal` 闭包、user_reminders 注册 |
| Create | `server/templates/js/utils/typeIcons.js` | `TYPE_ICONS`/`TYPE_ICON_DEFAULT` 自 MemoryConsole 迁出 |
| Create | `server/templates/js/components/ProposalsPage.js` | 提案页全部 UI |
| Modify | `server/templates/js/app.js` | view='proposals' 路由/门/入口、memory 退役、chat 发送透传 |
| Modify | `server/templates/js/components/Home.js` | G4 行改 emit `open-proposals` |
| Modify | `server/templates/js/components/FabMenu.js` | +`proposals` 子钮（badge 迁入），settings 摘 badge |
| Modify | `server/templates/js/components/SettingsPage.js` | memory tab/pane/props 删 |
| Modify | `server/templates/js/components/MonitorPage.js` | TYPE_ICONS import 改址 |
| Delete | `server/templates/js/components/MemoryConsole.js` | 整删 |
| Modify | `server/templates/style.css` | 删 memory-console 分节；+`.pp-` 分节 |
| Modify | `AGENTS.md` | z 层序表补「页内控制带 44」 |
| Create | `tests/test_proposals_page.py` | 前端静态钉家族 |
| Modify | `tests/test_memory_api.py`、`tests/test_agent_stream_routes.py`、`tests/test_privacy_docpath_injection.py`、`tests/test_runhub.py` | 后端行为钉 |
| Modify | `tests/test_immersive_shell.py`、`tests/test_web_ui_audit.py` | 退役面死钉删除/改写 |

## Review Focus

（各行的测试已放进 owning task）

1. 老 `#memory` 深链（书签、旧通知跳转）落点必须是提案页，不能白屏或落回首页 —— Task 3。
2. 驳回理由 textarea：输入法 Enter 组合中不得提交；composing 中 Esc 不得关层（前车之鉴，spec §4）—— Task 5。
3. 浮层（筛选/驳回/来源浮层）打开时 `j/k` 不得换卡；`Esc` 只关最上层 —— Task 5/6。
4. 旧数据 `title` 字段本身就是路径（`source_refs[0]`）→ 卡片标题必须走 `short_title` 回退显示，不得裸出路径 —— Task 1/3。
5. badge 迁移后：设置子钮不得双显 badge；`proposals` 子钮 badge = awaiting_review+failed，0 时不渲染 —— Task 3。

---

> **执行状态（2026-11-26）**：8 任务全部合入 main（分支 openchamber/proposals-page 收口；spec 已标「已实现」含 C1/C2 备案）。提交链：T1→0c92186 · T2→65e6d59(+b0c7d2e) · T3→7768316(+e314c9f) · T4→d2e91fc · T5→3c17623 · T6→fe2686e · T7→90a2867 · T8→4b72093；送审整改 3de7549/15ae53c；后续拍板与跟进 d2effa1/d2d0885/d8b9f23/d975ed4/1b4f1b4/d59f912/5ab6e0e。纯目检类步骤无逐任务留痕者保持未勾。

### Task 1: 短标题唯一口径（后端）

**Files:**
- Modify: `server/services/proposals.py`（`title()` :372 附近加函数）
- Modify: `server/routes/memory.py`（list :89-97、detail :203-230）
- Test: `tests/test_memory_api.py`

**Interfaces:**
- Produces: `proposals.display_title(record: dict) -> str`（relpath 去 `suggestions/` 前缀与 `.md` 后缀；为空回退 `type`）；list item 与 detail payload 新增键 `short_title: str`；**detail payload 另增 `id: int`**（记录数值 id——Task 7 问管家投递吃它；现状 detail 无此键）

- [x] **Step 1: 失败测试**（`tests/test_memory_api.py`，沿用既有 fixture 造一条 `suggestions/同步通道术语勘误.md` 提案）（实际落为 test_short_title_and_id_in_payloads，与 id 断言合并）

```python
def test_short_title_in_payloads(client, ...):
    lst = client.get("/api/memory/proposals").json()["proposals"]
    assert lst[0]["short_title"] == "同步通道术语勘误"
    d = client.get(f"/api/memory/proposals/{lst[0]['relpath']}").json()
    assert d["short_title"] == "同步通道术语勘误"
```

- [x] **Step 2: 跑挂**（`pytest tests/test_memory_api.py -k short_title -v` → KeyError）
- [x] **Step 3: 实现** `display_title`（纯函数，别动既有 `title()`——它有别的消费者），在 list/detail 两处 payload 加 `"short_title": proposals.display_title(p)`（5ab6e0e 后把 display_title 升级为 title 列持久化四级链，测试同步改写为列主优先）
- [x] **Step 4: 跑绿 + 全量 `pytest tests/ -q`**（纯增量，应零破坏）
- [x] **Step 5: Commit** `feat(proposals): short_title 唯一口径进 list/detail payload`（实为 0c92186，message 含「detail 另暴露 id 供问管家投递」）

---

### Task 2: proposal_id 问管家通道（后端全链）

**Files:**
- Modify: `server/agent/reminders.py`（DocPathUserReminder 之后加类）
- Modify: `server/agent/runhub.py`（QueuedMsg :60-67、submit :121-141、_make_msg :249、__init__ :91-117、_drive :390 附近）
- Modify: `server/agent/agent.py`（chat() :87-110 播种段）
- Modify: `server/routes/agent.py`（agent_chat :291-331、_prepare_proposal 新闭包、user_reminders :101、RunHub 装配 :215-231）
- Test: `tests/test_agent_stream_routes.py`、`tests/test_privacy_docpath_injection.py`、`tests/test_runhub.py`

**Interfaces:**
- Consumes: `proposals.record(conn, id)`（返回键含 id/type/actor/status/source_refs/relpath）、`proposals.display_title`、`ctx.ledger_conn`、`_privacy_hit`
- Produces:
  - `runhub.QueuedMsg.proposal_id: Optional[int]`；`RunHub.submit(sid, message, doc_path=None, proposal_id=None)`；ctor 新 kwarg `prepare_proposal: Callable[[Optional[int]], dict]`
  - `_drive`：`kwargs = self._prepare_doc(msg.doc_path) or {}; kwargs.update(self._prepare_proposal(msg.proposal_id) or {})` 后进 `agent.chat(msg.text, **kwargs)`
  - ctx 键 `proposal: dict`，形态 `{"id": int, "type": str, "actor": str, "title": str, "refs": list[str], "status": str, "_evidence": list[str]}`（refs 已按边界表 5/7 装饰：隐私→`[隐私]`；文件缺失→`原路径（已删）`；`_evidence` = 非隐私且存在的干净路径集）
  - `reminders.ProposalUserReminder(UserReminder)`，`_PREFIX = "[当前共审:"`，render 产 `<前缀> #142 · 勘误 · bgagent · 短标题 · refs: a.md, [隐私] · 状态: 待审]`（状态映射：awaiting_review→待审 / adopted→已采纳 / merged→已落地 / rejected→已驳回 / failed→失败 / expired→已过期 / pending·processing→处理中）

- [x] **Step 1: 路由三钉（先挂）** `tests/test_agent_stream_routes.py`：
  - `test_chat_400_when_doc_path_and_proposal_id`：POST 双参 → 400，detail 含 `mutually exclusive`
  - `test_chat_malformed_proposal_id_silently_skipped`：`proposal_id="abc"` → 202 且下游 kwargs 无 `proposal` 键（monkeypatch `runhub.submit` 捕获）
  - `test_chat_precheck_proposal_not_found_409`：不存在的 999 → 409，detail 含 `not found`
  （模板照抄 :163-171 `test_chat_precheck_doc_path_409_preserved` 的 fixture 用法）
- [x] **Step 2: 出队降级钉（先挂）** 同文件，模板 :497-533 `test_dequeue_revalidates_privacy`：`test_dequeue_drops_proposal_when_gone`——submit 后、出队前删提案行（`ledger_conn` 直删），断言 `Agent.chat` kwargs 无 `proposal` 键；另断言正常在库时 kwargs["proposal"]["status"] 是出队时刻的现值（入队后改成 adopted，kwargs 反映 adopted）
- [x] **Step 3: reminder 渲染/去重钉（先挂）** `tests/test_privacy_docpath_injection.py`，模板 `test_agent_chat_notice_deduped_and_updated`：`test_agent_chat_proposal_reminder_rendered_and_deduped`——带 proposal_id 投递两轮，断言 messages 里 `[当前共审:` 行：出现、含 `#<id>`/`状态:`、隐私 ref 渲染 `[隐私]`、缺失 ref 尾标 `（已删）`、第二轮内容未变不重复追加
- [x] **Step 4: runhub seam 单元钉（先挂）** `tests/test_runhub.py`，模板 :172-232：`test_prepare_proposal_runs_at_dequeue`——自建 `prepare_proposal` 假函数计数，出队时恰一次、入队时零次
- [x] **Step 5: 实现 reminders.py `ProposalUserReminder`**（照抄 DocPathUserReminder 骨架：`last_injected` 默认实现即可用——基类已按 `_PREFIX` 扫？基类默认 None，则类内自带与 DocPath 同款 4 行扫描；render 只读 `ctx.get("proposal")`，无则 None）
- [x] **Step 6: 实现 runhub 扩参 + `_drive` merge + agent.py 播种**（chat() 里 `prop = ctx.get("proposal")` → `for p in prop.get("_evidence", []): self._evidence_paths.add(p)`）
- [x] **Step 7: 实现 routes/agent.py**：`agent_chat` 读 `proposal_id = body.get("proposal_id")`；`doc_path and proposal_id` → 400；int 化失败/非正 → `logger.info` + 置 None；record 查无 → 409。`_prepare_proposal(raw)` 闭包（持 `ctx.ledger_conn`/`ctx.vault_dir`/`_privacy_hit`）按 Interfaces 的 ctx 形态组 dict（畸形/查无 → `{}`，出队恒静默）。`_build_agent_spec` user_reminders 列表追加 `ProposalUserReminder()`（DocPath 之后）。RunHub ctor 传 `prepare_proposal=_prepare_proposal`
- [x] **Step 8: 四钉全绿 + 全量 `pytest tests/ -q`**
- [x] **Step 9: Commit** `feat(agent): chat 投递扩 proposal_id——[当前共审: reminder、互斥 400、出队重验（spec §6 边界表）`（实为 65e6d59；b0c7d2e 系 R3 基线行号重登记随附补钉）

---

### Task 3: 提案页骨架 + 路由 + 入口改道（前端 additive）

**Files:**
- Create: `server/templates/js/utils/typeIcons.js`（自 MemoryConsole.js :27-38 原样迁出）
- Create: `server/templates/js/components/ProposalsPage.js`
- Modify: `server/templates/js/app.js`、`server/templates/js/components/Home.js`（G4 :192、emits :17）、`server/templates/js/components/FabMenu.js`（sub-buttons :28、badge title :48-55）、`server/templates/js/components/MonitorPage.js`（:20 import 改址）
- Test: Create `tests/test_proposals_page.py`；Modify `tests/test_immersive_shell.py`（`test_fabmenu_contract_pins` badge 键位）

**Interfaces:**
- Consumes: `api.getMemoryProposals()`（item 键：relpath/type/actor/status/created/short_title/trail_count…）、`api.getMemoryStatus()`（badgeParts 已喂 `state.memoryStatus`，app.js :798-816 现成）、typeIcons
- Produces: `app.component('ProposalsPage')`；app.js `openProposals(relpath) -> void` / `closeProposals()`；`state.view === 'proposals'`；深链 `#prop` 与 `#prop/{encodeURIComponent(relpath)}`；Home emit `'open-proposals'`；FabMenu 子钮 `{ id: 'proposals', badgeKey: 'memory' }`；`utils/typeIcons.js` 导出 `TYPE_ICONS, TYPE_ICON_DEFAULT`

- [x] **Step 1: 静态钉（先挂）** `tests/test_proposals_page.py`（仿 test_web_ui_audit 的模板读取 helper，读 `server/templates/js/**`）：（钉全落，名为 test_view_value_and_routing / test_legacy_memory_hash_retires_to_proposals / test_fab_proposals_entry_and_badge_move 等，与计划名略异）
  - 路由：app.js 含 `state.view === 'proposals'` 门、`'#prop'` 前缀解析（applyInitialHash 与 hashchange 两处都要有）、`openProposals`/`closeProposals` 定义
  - 老深链兼容（Review Focus 1）：`#memory` 分支不再 `openSettingsPage('memory')` 而是 `openProposals()` + `replaceState('#prop')`
  - G4：Home.js `act: () => emit('open-proposals')`，且全文件不再出现 `open-memory`
  - FabMenu（Review Focus 5）：子钮数组含 `id: 'proposals'` 且 `badgeKey: 'memory'`；settings 项无 `badgeKey`
  - 命名纪律：`ProposalsPage.js` 文本不含「记忆」二字
  - typeIcons：MonitorPage import 自 `./utils/typeIcons.js`（注：MemoryConsole 此任务仍存活，其内部自持 TYPE_ICONS 不动）
- [x] **Step 2: 跑挂**（pytest -k proposals_page）
- [x] **Step 3: 实现 utils/typeIcons.js + ProposalsPage.js 骨架**：队列列（卡：状态色点/类型图标/`short_title || 裸 relpath 去缀`回退/相对时间；点卡 → 选中 + 写 `#prop/enc(relpath)`；`j/k` keydown：`e.target` 在 input/textarea 内直接 return、浮层旗标真值时 return——Review Focus 3 的列表侧半；空态文案「暂无提案」）；样式类 `.pp-*` 进 style.css 新分节（in-flow 零阴影）
- [x] **Step 4: 实现 app.js 路由接线**：import + `app.component`；view 值域注释更新；`openProposals/closeProposals`（写/清 `#prop` hash，用 `history.replaceState`，对齐 :218 既有风格）；`applyInitialHash` :621-634 与 `hashchange` :1087-1104 补 `#prop` 分支（含 `#memory` → `openProposals()` 重道）；模板门：Home 门 `state.view !== 'search'` 追加 `&& state.view !== 'proposals'`，doc 列门同款，新增 `<proposals-page v-show="state.view==='proposals'">`；断点 reset（:1032-1048、:1064-1073）保持现状语义（resize 到移动清回 home 可接受，但 hash 同步移除——照 :1040/:1069 行式样）；`escTarget` 调用点 :1153 不动（本页浮层在 Task 5 进链）
- [x] **Step 5: 入口改道**：Home.js G4 行 act 改 emit + emits 列表；FabMenu 子钮数组插 `{ id: 'proposals', ... }`（图标风格同族，label「提案」）badgeKey 迁移；`onFabPick` 加 `proposals → openProposals()` 分支；移动 rail memory 位（app.js :1445-1452）点击改 `openProposals()`（图标/结构暂留，Task 4 统一收拾）；SettingsPage 的 `#memory` 入口暂不改（Task 4 删）
- [x] **Step 6: 钉全绿 + 全量 pytest**（`test_console_shell_mobile_only` 等若因 rail 改道挂：只允许最小断言跟改，死钉留 Task 4）
- [x] **Step 7: 浏览器目检 + 用户拍板**：`python -m server.main config.yaml`，桌面 1440 看 G4/FAB 入页、`#memory` 老链接重道、移动端 390px 入页堆栈雏形；截图给用户（已做；卡面用户目检反馈迭代留痕 e314c9f）
- [x] **Step 8: Commit** `feat(ui): 提案独立页骨架——#prop 路由、G4/FAB/移动 rail 入口改道、typeIcons 迁出`（实为 7768316；e314c9f 为卡面对齐随附提交）

---

### Task 4: MemoryConsole 退役（后端零触）

**Files:**
- Delete: `server/templates/js/components/MemoryConsole.js`
- Modify: `SettingsPage.js`（:64/:338/:1242-1247/:1717-1728/:1729/:1738、memoryBadge/initialTab 'memory' 相关）、`app.js`（:18 import、:1504 mount、:1751 register、memoryOpen :53 及全部写点 :125/:825/:838/:851/:1041/:1171/:1356/:1369、memoryDetail/memoryReport、console-shell memory 抽屉模板 :1503-1520、onMemoryRailClick/onMemoryOpenDoc、rail 图标收编为 `openProposals`）、`style.css`（:956-1150、:1438-1440 memory 分节、st-pane-memory）
- Test: `tests/test_immersive_shell.py`（`test_memory_in_settings`、`test_console_shell_mobile_only` 删）、`tests/test_web_ui_audit.py`（:41/:452/:463/:612 memory 项）、`tests/test_proposals_page.py`（补退役钉）

**Interfaces:**
- Consumes: Task 3 的全部入口改道已生效（退役不再截断任何路径）
- Produces: 仓库无 `MemoryConsole` 符号；`state.memoryStatus`/`badgeParts`/getMemoryStatus 轮询**保留**（badge 还吃它）

- [x] **Step 1: 退役钉（先挂）** test_proposals_page.py：全 `js/` 文本无 `MemoryConsole`；app.js 无 `memoryOpen`；SettingsPage 无 `section === 'memory'`；style.css 无 `#memory-console`；全 `js/` 无「记忆」二字（命名纪律全局扫，chat 面板文案如已有则豁免项写明再跑）（test_memory_console_retired / test_naming_sweep_no_memory_word 落地，MonitorPage「记忆」字样豁免在 d2e91fc message 在案）
- [x] **Step 2: 跑挂**
- [x] **Step 3: 删面**：MemoryConsole.js 删；SettingsPage memory 面全删（tab 钮、pane、props、watch 里 'memory' 分支、foot 隐藏条件）；app.js memoryOpen 旗标族与抽屉模板全删、rail 图标 → `openProposals()`、Esc 链 :1171 memoryOpen 分支删、openNotif 移动分支 :1356/:1369 改道 `openProposals()`；style.css memory 分节删
- [x] **Step 4: 死钉处置**：`test_memory_in_settings`、`test_console_shell_mobile_only`、`test_esc_chain_memory_precedes_ai` 删除；`test_async_regions_announced`/`test_p2_a11y_text_sweep`/`test_p2_intl_wiring` 的 MemoryConsole 条目摘除；`test_setup_return_no_bare_props` 的 memoryBadge 断言摘除
- [x] **Step 5: 全量 pytest 绿**（`pytest tests/ -q`——此任务后 test_ui.py 的 `#memory-console-shell` 注释行应无碍）
- [ ] **Step 6: 浏览器目检 + 用户拍板**（设置页无 memory tab、移动 rail 直进提案页、Esc 链不残影）（待用户目检）
- [x] **Step 7: Commit** `refactor(ui): MemoryConsole 退役——设置页 memory 槽、memoryOpen 旗标族、console 抽屉与 CSS 全删`（实为 d2e91fc）

---

### Task 5: 详情面 + 动作胶囊 + 裁决闭环（前端）

**Files:**
- Modify: `ProposalsPage.js`、`style.css`（`.pp-` 分节续）、`AGENTS.md`（z 层序表补行）
- Test: `tests/test_proposals_page.py`、`tests/test_web_ui_audit.py`（外点豁免链条目）

**Interfaces:**
- Consumes: `api.getProposal(relpath)`（键：relpath/type/status/actor/run_id/payload/justification/source_refs/reject_reason/created/short_title）、`api.adoptProposal(relpath)`、`api.rejectProposal(relpath, reason)`、`api.getProposalTrail(relpath)`（`{relpath, trail:[{seq,ts,source,op,path}]}`）
- Produces: 详情列（标题 + meta + 说明 + payload 摘录 + 轨迹折叠）；动作胶囊（三钮：采纳/驳回/问管家，z-44，唯一带影）；**浮层旗标命名钉死（Task 6/7 按此消费）**：`state.ppFilter`、`state.ppReject`、`state.ppTrail`、`state.ppSrcOverlay`、`state.ppAskId`（Task 7 写入）

- [x] **Step 1: 行为与红线静态钉（先挂）**，test_proposals_page.py：
  - `pp-capsule` 类存在于 ProposalsPage.js 且 style.css 对应规则含 `box-shadow`，`.pp-` 分节内 `box-shadow` 出现次数 == 1（零影纪律）
  - 无撤销（spec §4）：ProposalsPage.js 无「撤销」二字；adopt 成功路径只出 toast（`toast(` 或既有 toast 工具调用）
  - IME 红线（Review Focus 2）：textarea 段无 `@keydown.enter` / `@keyup.enter`；文件内 Enter 键 handler 计数为 0；Esc 处理段含 `isComposing`
  - 键盘集封闭：`e.key` 字面量只出现 `'j'`/`'k'`/`'Escape'`（+浮层内必要修饰键白名单注释行）
  - AGENTS.md z 表含「44」行
- [x] **Step 2: 跑挂**
- [x] **Step 3: 详情列**：点卡/深链进详情（`getProposal`）；720px 居中阅读列；轨迹折叠段（`t` 不做——点击开合，`getProposalTrail` 懒拉）；「问管家」钮本任务先占位禁用（Task 7 接线）
- [x] **Step 4: 胶囊 + 裁决**：胶囊贴详情区底缘居中（absolute，`left:50%/bottom:16px/transform`，z-44，圆角+阴影+surface 底）；采纳 = 即发 `adoptProposal` → toast「已采纳 · 执行器即将处理」→ 队列摘卡/焦点顺移；驳回 = 开 `ppReject` 浮层（锚胶囊上缘，textarea 自动聚焦、必填、取消/确认驳回；确认调 `rejectProposal`；Esc 带 `isComposing` 守卫；textarea 不挂任何 Enter 语义）；两钮成功后焦点顺移下张
- [x] **Step 5: 迷你卡列让位**：详情开 → 队列 320→112（一次性宽度切换 + `transform` 入场；卡切：类型图标+状态点+短标题单行截断+时间小字；hover title 全名；再点焦点卡回 320）
- [x] **Step 6: 筛选/帮助浮层 + 外点与 Esc 登记**：筛选浮层（状态/类型/actor 三维 + 标题模糊，纯前端过滤列表数组）；帮助浮层（键位只有 j/k/Esc 如实写）；**同次改动** grep `document.addEventListener('click'` 把 `ppFilter/ppReject` 全部 toggle 入口登记进外点豁免链（`data-pp-toggle` 属性）；escTarget 链补层：`ppReject` > `ppFilter` > AI 既有层（对齐 test_web_ui_audit Esc 家族并补钉）（旗标族另含 ppHelp；送审整改后 j/k 让位来源层、离页清旗标由 15ae53c 补钉）
- [x] **Step 7: 钉全绿 + 全量 pytest**
- [ ] **Step 8: 浏览器目检 + 用户拍板**（1440 三景：列表/详情胶囊/驳回浮层开态；toast 告知态）（待用户目检）
- [x] **Step 9: Commit** `feat(ui): 提案详情+动作胶囊裁决闭环——即发即终、驳回必填、迷你卡让位、z44 登记`（实为 3c17623）

---

### Task 6: 来源三层 L1/L2/L3（前后端）

**Files:**
- Modify: `server/routes/memory.py`（detail 内算 source_state）、`server/templates/js/components/ProposalsPage.js`、`style.css`
- Test: `tests/test_memory_api.py`、`tests/test_proposals_page.py`

**Interfaces:**
- Produces: detail payload 新键 `source_state: [{"ref": str, "privacy": bool, "exists": bool, "drift": bool}]`（drift = `files` 表现文 mtime > 提案 `created`；查不到行按 drift=false；privacy 判定 `_privacy_hit`；**exists=false 的路径 privacy 必为 false 且不判 drift**）
- Consumes: `api.getProposal`（含上键）；文档打开走 app.js 既有 `openDoc`（组件 emit `open-doc`，app 已有同款接线模式）

- [x] **Step 1: 后端钉（先挂）** test_memory_api.py：`test_detail_source_state`——活文档 ref → exists=true；删文件后 ref → exists=true→false 且 detail 标 false；mtime 晚于 created 的 ref → drift=true；隐私区 ref → privacy=true 且不落真路径
- [x] **Step 2: 前端钉（先挂）**：`pp-src` 相关类齐（chip/L2 列/L1 卡）；hover 延时常量 `150`；已删 ref 卡禁用开全文（无 openDoc 调用路径）；隐私 ref 渲染 `[隐私]`；来源浮层断点：`@media (min-width: 1280px)` 与 `(max-width: 1279px)` 两组规则在 style.css；`Esc` 链登记 `ppSrcOverlay`（Review Focus 3 后半）
- [x] **Step 3: 跑挂 → 实现后端 source_state → 跑绿**
- [x] **Step 4: 实现 L2**：详情内来源区 chip 行 + ≥1280 in-flow 380px 整文档现文渲染列（拉文档用 raw no-store 既有面，禁 ETag 封装）；chip active 联动；1024–1279 转 fixed 浮层 over 详情右半（握把拖拽、开合与 AI 握把互斥：双向 watch + isDesktop 守卫，对齐关联浮层先例）
- [x] **Step 5: 实现 L1/L3**：chip hover 150ms 文档预览浮卡（标题+首屏摘句+末次修改时间；z-50 下拉带；出屏翻边；触屏跳过）；⌘click → emit openDoc 全文；已删 ref：灰 chip + 「已删」，L1 卡=path+已删，L2 占位卡，⌘click 禁；漂移 chip 挂「⚠ 提案后源已改」
- [x] **Step 6: 全量 pytest 绿**
- [ ] **Step 7: 浏览器目检 + 用户拍板**（1440 三列并置 + 1120 浮层态 + 已删/漂移/隐私三标）（待用户目检）
- [x] **Step 8: Commit** `feat(proposals): 来源三层 L1/L2/L3 + source_state（整文档形态，spec §5）`（实为 fe2686e；隐私掩码优先于 exists 的序裁决送审后落 spec 备案）

---

### Task 7: 问管家接线（前端 + api.js）

**Files:**
- Modify: `server/templates/js/api.js`（agent 投递封装透传 proposal_id）、`ProposalsPage.js`（钮启用）、`app.js`（输入框注入通路）
- Test: `tests/test_proposals_page.py`

**Interfaces:**
- Consumes: Task 2 的 `proposal_id` 投递契约；`api.getProposal` 的 `id` 键（Task 1 已补）
- Produces: 点「问管家」→ 管家输入框预填 `帮我一起审这条提案，先列疑点：`（不自动发送）+ 组件旗标 `ppAskId = <记录 id>`；下一次 chat 投递 payload 含 `proposal_id: ppAskId` 且**不带 doc_path**（互斥在前端也成立）；发送成功清旗标

- [x] **Step 1: 钉（先挂）**：api.js agent 投递函数签名含 `proposal_id`；ProposalsPage.js 含模版句逐字串 `帮我一起审这条提案，先列疑点：`；app.js/api.js 无「doc_path 与 proposal_id 同传」的构造路径（搜组装 payload 处：proposal_id 真值分支须排除 doc_path）（模版句字面已后由 d975ed4 改为类型×状态分叉、1b4f1b4 补兜底，钉改写为 test_ask_butler_wiring/test_ask_prefill_matrix）
- [x] **Step 2: 跑挂 → 实现透传与预填 → 跑绿**（输入框注入走既有 ai 组件暴露的通路——app.js 内找 aiOpen/AI 面板实例，无则加一个 `aiPrefill` ref 由组件 watch；命名钉死进钉）（注入通路 = state.aiPrefillText/Seq ref + 组件 watch，即计划「无则加一个」）
- [x] **Step 3: 全量 pytest 绿**
- [ ] **Step 4: 浏览器目检 + 用户拍板**（点钮 → AI 面板输入框出模版句、发送后后端 log/会话里见 `[当前共审:` reminder 行）（待用户目检）
- [x] **Step 5: Commit** `feat(proposals): 问管家——模版句预填 + proposal_id 投递互斥（spec §6）`（实为 90a2867）

---

### Task 8: 移动堆栈收口 + 全量视觉回归

**Files:**
- Modify: `ProposalsPage.js`、`style.css`
- Test: `tests/test_proposals_page.py`（堆栈门断言）

- [x] **Step 1: 钉**：`@media (max-width: 1023px)` 堆栈规则在；`.pp-back` 返回钮存在；≤1023 无来源 in-flow 列规则
- [x] **Step 2: 实现**：列表全屏 → 点卡详情全屏推进（transform）→ 返回钮复位；胶囊贴底；筛选钮在堆栈顶行
- [x] **Step 3: 全量 pytest 绿**
- [ ] **Step 4: 视觉回归矩阵（用户拍板才收）**：1440 / 1120 / 390 三档 × 列表、详情胶囊、筛选浮层、驳回浮层、来源浮层（1120）、堆栈（390）逐一截图对照预览稿 S1/S2/S4/S5/S6/S8；命名纪律终扫（全仓 UI 模板 grep「记忆」）（命名纪律终扫已由 test_naming_sweep_no_memory_word 覆盖；三档截图对照矩阵待用户目检）
- [x] **Step 5: Commit** `feat(ui): 提案页移动堆栈收口 + 视觉回归`（实为 4b72093）

---

## 收尾（执行完成后）

- 关闭 todo `751f59bb`（提案子页新家）；`0ffb1301` 标注「short_title 口径已落（Task 1），列存字段仍是源路径——标题正名仍开放」；tracking `cfe64db4` 更新。
- spec 状态行改「已实现」；预览稿顶部加「已被实现取代」横幅注。
