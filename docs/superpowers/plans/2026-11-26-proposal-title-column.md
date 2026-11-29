# 提案标题正名：proposals.title 持久化列（2026-11-26）

> Todo `0ffb1301` 收口计划。short_title 读时派生口径已落（提案独立页 Task 1）；
> 本计划补上另一半：**title 列持久化 + propose 两通道必填**，读时派生降为存量/异常行的回退层。

## 决策定稿（2026-11-26 与用户敲定）

| 决策点 | 结论 |
|---|---|
| 方向 | 持久化 `title` 列为主源；读时按 justification 首行派生为回退层（列→派生→stem→type 链） |
| propose 契约 | **agent + MCP 两通道 title 均必填**（用户拍板：不接受通道分化；MCP 旧 schema 调用方报错自纠一次往返，可接受） |
| 存量行 | **不回填**（截断 prose 固化进权威列 = 否掉的脏数据）；读取走回退链 |
| 校验 | **软归一**：strip → 取首非空行 → 硬截 80（存储侧不加省略号）；永不因标题拒绝提案。pydantic 必填（缺失/非 str）仍报错自纠 |
| 读时派生 | justification 首非空行截 40 加“…”（展 40）；relpath stem 仅当**非**合成 slug（`^\d{4}-\d{2}-\d{2}_.+_p\d+$`）时作第三层；末层 type |
| 归一层 | 工具层（`ProposeTool._execute`），`services.create()` 只收成品 |

## 现状事实（写计划时核实）

- `proposals` 表（`.sync/ledger.db`，`server/vault/db/schema.py` `_LEDGER_DDL` :516）无 title 列；relpath 自 v2a 起为合成 slug `suggestions/YYYY-MM-DD_<type>_p<id>.md`（`proposal_records.create` :69），故新行现有 short_title 全是 slug——本 todo 真缺口。
- 建记录只有两个入口：`server/agent/tools/propose.py::ProposeTool`（agent/bgagent，MCP 也复用它——`mcp_server.py::_mcp_propose` :201-208）→ `services/proposals.py::create` → `proposal_records.create`。
- 标题消费面：list/detail payload 的 `short_title`（`routes/memory.py` :148/:286）、聊天共审帧（`routes/agent.py` :247）均走 `proposals.display_title`（:380）；首页气泡只取 `status_summary().by_status` 计数，`title()`（源路径口径，:372）前端无消费者——**title() 不动**。
- 加列迁移既有惯用法：`schema.py::_ensure_notification_cols` / `_ensure_trigger_cols`（PRAGMA table_info → 缺则 ALTER，幂等）；ledger 侧落点在 `ensure_ledger_tables`（`init_ledger_db` :742 调用）。
- 前端 ProposalsPage 只用 `p.short_title`（搜索过滤 :122、卡题 :519、移动卡 :528、详情题 :433），后端保证非空即**前端零改动**。
- `Tool.validate`（tool.py :129）把 pydantic `Field required` 转成给模型的错误串——必填=缺失即自纠，正是所需行为。

## 文件改动表

| 动作 | 文件 | 改动 |
|---|---|---|
| Modify | `server/vault/db/schema.py` | `_LEDGER_DDL` proposals 建表加 `title TEXT NOT NULL DEFAULT ''`；新增 `_ensure_proposal_cols(conn)`（PRAGMA 惯用法），在 `ensure_ledger_tables` 内调用 |
| Modify | `server/vault/db/proposal_records.py` | `create()` 增参 `title: str`，INSERT 带上（锁内复合段不变） |
| Modify | `server/services/proposals.py` | `create()` 增参 `title: str = ""`（默认值保直调方不破）透传；`_row_to_record` 透出 `"title"`；`display_title()` 重写为四级链 |
| Modify | `server/agent/tools/propose.py` | `ProposeArgs` 加必填 `title`（Field 描述：≤80 单行短标题）；新增 `_normalize_title(raw) -> str`；`_execute` 归一后传 create |
| Modify | `server/mcp_server.py` | `propose()` 工具签名加 `title: str`（置于 `justification` 前，必填）+ docstring；`_mcp_propose` 透传 |
| Modify | `server/agent/policy.py` | :125 动词目录串补 title 参数 |
| Modify | `tests/test_memory_api.py` | `test_short_title_unit_rule` 重写为四级链；`_create` fixture 带 title；payload 钉补列值优先 |
| Create/Modify | `tests/test_proposals.py`（或就近迁移钉家族文件） | 迁移幂等钉、create 落列钉、软归一钉、必填钉 |
| Modify | 既有 ProposeTool 调用测试 | `test_proposals_validation_audit.py` / `test_invariants_v2.py` / `test_mcp_gate.py` / `test_abort_signals.py` / `test_proposals.py` 中成功路径的参数 dict 补 `"title"`（有 helper 的改 helper 一处） |
| Modify | `server/vault/db/README.md` | proposals 行形状一行补 `title` |

## Tasks

> 执行状态（2026-11-26 收口核账）：全部任务已落地于 commit 5ab6e0e（计划预设的三次分任务提交实际合并为单次提交，Step 5/6 类提交框按合并口径打勾）。

### Task 1 — 数据层：title 列 + 幂等迁移 + 写路径

**Produces**：`proposals.title` 列（老库启动自动加列，存量行 `''`）；`proposal_records.create(..., title)`；`services.proposals.create(..., title="")`；record dict 新键 `title`。

- [x] **Step 1（钉先行）** 迁移钉：以不含 title 列的旧形状建库（手搓 `CREATE TABLE proposals (...)` 老 DDL 插一行）→ 跑 `ensure_ledger_tables` → 断言列出现、存量行 `title == ''`、再跑一次零异常（幂等）。仿既有 `_ensure_notification_cols` 测试家族的写法。
- [x] **Step 2** `schema.py`：`_LEDGER_DDL` proposals 段 `relpath TEXT NOT NULL` 前加 `title TEXT NOT NULL DEFAULT ''`；新增 `_ensure_proposal_cols`（PRAGMA table_info(proposals)，缺 title 才 `ALTER TABLE proposals ADD COLUMN title TEXT NOT NULL DEFAULT ''`），在 `ensure_ledger_tables` 里与其余 `_ensure_*` 同站位。
- [x] **Step 3** `proposal_records.create` / `services.proposals.create` 加参（服务层默认 `""` 保测试/直调不破）；`_row_to_record` 加 `"title": row["title"] or ""`。
- [x] **Step 4** 跑绿 `pytest tests/ -k "proposal" -v`；全量 `pytest tests/ -q` 确认直调 create 的 fixtures 零破（默认值的意义所在）。
- [x] **Step 5** Commit `feat(db): proposals.title 列（幂等加列迁移）`。

### Task 2 — 写面：propose 两通道必填 + 软归一

**Consumes**：Task 1 的 create 签名。

- [x] **Step 1（钉先行）** `test_proposals.py` 增钉：
  - 缺 title → `tool.call` 返回含 `title` 的 `Error:` 串且 ledger 零新增；
  - 多行 title → 落库只含首非空行；前后空白 strip；100 字符 → 落库恰 80（无省略号）；
  - 归一后全空串 → 落库 `''`（软归一不拒绝，读时链兜底）；
  - 正常 title → record["title"] 即成品。
- [x] **Step 2** 跑挂确认。
- [x] **Step 3** `ProposeArgs.title: str = Field(description="Short human-readable title for the proposal card (one line, ≤80 chars; auto-truncated)")`；`_normalize_title`：`raw.replace("\r\n", "\n").replace("\r","\n")` → splitlines 取首 `strip()` 非空行（无则 `""`）→ `[:80]`；`_execute` 在 create 前调用。
- [x] **Step 4** `mcp_server.py`：`propose(type, payload, source_refs, title, justification="")` 必填位 + docstring 补一句（含「非合成短标题，勿复述路径」倾向的措辞）；`_mcp_propose` 形参透传。`policy.py` :125 串补 title。
- [x] **Step 5** 既有成功路径测试参数 dict 补 `"title": ...`（validation_audit 若共用 arg builder 改一处）；`test_mcp_gate.py` 三处 `_mcp_propose` 实参补齐。
- [x] **Step 6** 全量跑绿；Commit `feat(propose): title 必填进 agent+MCP 双通道（工具层软归一 80）`。

### Task 3 — 读面：display_title 四级链

**Consumes**：record dict 的 `title` 键。

- [x] **Step 1（钉先行）** 重写 `test_short_title_unit_rule` 为链序钉（`title` 列非空优先 → justification 首非空行截 40 加“…” → 非合成 stem → 合成 slug 行落 type/下一层）；新增 payload 钉：带 title 行 list/detail `short_title == title`（`test_short_title_and_id_in_payloads` 扩）。
- [x] **Step 2** 跑挂。
- [x] **Step 3** `display_title()` 重写（纯函数，签名不变；`title()` 不动）：

  ```python
  _SYN_STEM = re.compile(r"^\d{4}-\d{2}-\d{2}_.+_p\d+$")

  def display_title(record: dict) -> str:
      t = (record.get("title") or "").strip()
      if t:
          return t
      for line in (record.get("justification") or "").splitlines():
          line = line.strip()
          if line:
              return line if len(line) <= 40 else line[:40] + "…"
      stem = (record.get("relpath") or "").split("/")[-1].removesuffix(".md")
      if stem and not _SYN_STEM.match(stem):
          return stem
      return record.get("type") or ""
  ```

  注释注明口径：列为主源（propose 必填保证新行恒命中），三层回退只服务存量/异常。
- [x] **Step 4** 全量跑绿（共审帧 agent.py:247 无改动自动受益）；Commit `feat(proposals): display_title 四级链（title 列主源）`。

### Task 4 — 文档与收口

- [x] `server/vault/db/README.md` proposals 行形状补 `title`；`services/proposals.py` 模块 docstring 如有参数叙述同步。
- [x] 真实库冒烟（5ab6e0e 留痕：42 存量行不动，title 恒 `''`，读取走回退链）：复制 `.sync/ledger.db` 副本 → `init_ledger_db` 打开 → `PRAGMA table_info(proposals)` 含 title、行数不变（演练纪律：不碰原件，rename 回滚面本就不适用 DDL-only 变更）。
- [ ] 外部 MCP 面手动验一次（可选）：起 stdio 进程 `tools/list`，确认 propose schema 含必填 title。（未手动执行；schema 必填面已有 `test_mcp_gate.py` 参数钉覆盖，用户侧外部调用方 prompt 模板待补 title）
- [x] todo `0ffb1301` 置完成（openchamber_knowledge，2026-11-26 已置）。

## 验证汇总

1. `pytest tests/ -q` 全绿（迁移/必填/软归一/链序四类新钉在案）。
2. 真实 ledger 副本冒烟（Task 4）——列加得上、行不动。
3. 前端无需浏览器目检：API 形状与前端消费面均未变（仅 `short_title` 值变好）。

## 风险与备案

- **MCP 外部通道 breaking**：旧 schema 缓存会话/硬编码模板的首次调用报错自纠一次（用户知情拍板）。外部 prompt/AGENTS 模板需同步补 title（不在本仓库改动面）。
- **软归一静默截断**：模型看不到 80 截断——Field 描述与 MCP docstring 言明。
- **旧钉半边货**：stem 派生旧钉与链实现必须同一改动内同时翻（Task 3 Step 1/3 同 commit）。
- **直调 create 的 fixtures**（10+ 测试文件）：靠 `title=""` 默认值不破；若后续想让测试也带真标题，属可选润色，不在关键路径。
