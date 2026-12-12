# 外部仓库 Agent 勘误工作流 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给外部仓库 agent 一套处理 `repo_pending` 勘误的读侧工作流——新增 MCP `list_proposals`/`get_proposal` 两个只读工具 + status 枚举单源（根治工具描述漂移）。

**Architecture:** 两个新 MCP 工具复用既有 services 层（`proposals.scan`/`record`），不包内部 agent 工具；`StatusEnum` 从 `STATUS_ORDER`（proposals.py:427）import 时派生（单源、零漂移），内部 agent 工具与新 MCP 工具的 status 参数同用它；描述走模板（做什么/何时用/何时不用交叉指向/副作用只读/返回什么）。仓库路径映射（manifest）与归档（md-archive）留 agent 侧——md-repo 只加只读面、零新增写。

**Tech Stack:** Python 3.12 / FastAPI / FastMCP / Pydantic v2 / pytest / SQLite (ledger.db)

**Spec:** `docs/superpowers/specs/2026-12-12-repo-agent-proposal-workflow-design.md`

## Global Constraints

- **R6 未提交隔离（操作红线）**：R6 的 9 个文件（`server/agent/reminders.py`、`server/templates/js/{api,app}.js`、`components/{FabMenu,MonitorPage,ProposalsPage}.js`、`style.css`、`tests/test_proposals.py`、`tests/test_proposals_page.py`）未提交（浏览器验收中）。本工作流**只 commit 自己的文件**（`server/services/proposals.py`、`server/agent/tools/list_proposals.py`、`server/mcp_server.py`、新测试文件），**绝不用 `git add -A` / `git commit -a`**（会扫进 R6）。新测试一律落新文件 `tests/test_repo_agent_workflow.py`——**不碰 R6 改过的 test_proposals.py**。改 list_proposals.py 后跑现有相关测试确认无回归，但**不去改 test_proposals.py 里的测试**（那是 R6 的未提交面；若回归，改自己的代码）。
- **只读零写**：list/get_proposal 零写——无 change_log、无状态转移、无 snapshot。
- **枚举单源**：`StatusEnum` 派生自 `STATUS_ORDER`；禁止手写态枚举（描述或代码任何一处）。
- **描述模板**：做什么 / 何时用 / 何时不用（交叉指向）/ 副作用（只读零写）/ 返回什么。
- **不包内部工具**：MCP 工具直连 services 层（scan/record），不复用内部 agent 工具的共审框架输出（risk 占位等）。
- **仓库路径**：agent 侧 manifest 自映；server 零反查（§2-4 不动）。
- **测试命令**：`/Users/yq/AI/md-repo/.venv/bin/python -m pytest <path> -q`（worktree 根 cwd）。

## Review Focus

Spec 暗示、单个任务测试未必覆盖、最可能咬人的输入/失败模式（每条在 owning task 钉住）：

1. **非法 status 值**（`status="foo"`）→ enum 校验错（明确反馈），**不是**静默空结果（误导「无提案」）。→ Task 1/2 钉。
2. **新增态未同步枚举**（未来态变）→ 派生钉 `set(StatusEnum.__members__) == set(STATUS_ORDER)` 红。→ Task 1 钉。
3. **get_proposal 读非 errata 提案**（summary/reminder/entity_index）→ 返该类型 payload 原样（不假设 errata 形态、不 KeyError）。→ Task 3 钉。
4. **list_proposals 空结果**（无 repo_pending）→ 明确空提示（非错误、非裸 `[]` 让人困惑）。→ Task 3 钉。
5. **MCP 读边界一致性**——list/get_proposal 走 `validate_tool_call`(MCP_POLICY)；提案是 ledger 数据（无 vault 路径可校），schema 校验适用、路径边界不适用；`ledger_conn` 未接线时返明确错（仿现有 MCP 工具）。→ Task 3 钉。

## File Structure

- `server/services/proposals.py`（改）：`STATUS_ORDER`(:427) 旁加 `StatusEnum`。职责：态清单 + 枚举权威单源。
- `server/agent/tools/list_proposals.py`（改）：`status` 参数 `str`→`StatusEnum` + 描述更新（用法提示）。职责：内部 agent 提案列表（修 (b) 漂移）。
- `server/mcp_server.py`（改）：加工具工厂闭包内 `list_proposals` + `get_proposal` 两个 `@mcp.tool()`（拿 `ledger_conn`、走 `validate_tool_call`）。职责：MCP 提案读面。
- `tests/test_repo_agent_workflow.py`（新）：本特性全部测试。新文件隔离 R6。

---

### Task 1: StatusEnum 单源

**Files:**
- Modify: `server/services/proposals.py:427`（`STATUS_ORDER` 之后）
- Test: `tests/test_repo_agent_workflow.py`（新）

**Interfaces:**
- Produces: `StatusEnum`（proposals.py 模块级）——函数式 Enum，成员名 = 态名、值 = 态名串。`StatusEnum.repo_pending.value == "repo_pending"`；`list(StatusEnum)` = 11 态；`set(StatusEnum.__members__) == set(STATUS_ORDER)`。供 Task 2/3 import：`from server.services.proposals import StatusEnum`。

- [ ] **Step 1: 写失败测试** `tests/test_repo_agent_workflow.py`:

```python
from server.services.proposals import STATUS_ORDER, StatusEnum


def test_status_enum_mirrors_status_order():
    # 派生钉：态变没同步枚举即红（根治手写枚举漂移）
    assert set(StatusEnum.__members__) == set(STATUS_ORDER)


def test_status_enum_values_are_state_names():
    assert StatusEnum.repo_pending.value == "repo_pending"
    assert StatusEnum.merged.value == "merged"
    assert StatusEnum.conflict.value == "conflict"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `/Users/yq/AI/md-repo/.venv/bin/python -m pytest tests/test_repo_agent_workflow.py -q`
Expected: FAIL —`ImportError: cannot import name 'StatusEnum'`

- [ ] **Step 3: 实现** `server/services/proposals.py`（`STATUS_ORDER` 字典之后，:439 附近）:

```python
from enum import Enum  # 文件顶部 import 区（若未导入）

# STATUS_ORDER 旁——11 态单源枚举：派生自 STATUS_ORDER，态变自动跟，零手写漂移。
# 内部 list_proposals 工具 + MCP list_proposals 工具的 status 参数同用它（spec 2026-12-12 §3.2）。
StatusEnum = Enum("StatusEnum", {s: s for s in STATUS_ORDER})
```

- [ ] **Step 4: 跑测试确认通过**

Run: `/Users/yq/AI/md-repo/.venv/bin/python -m pytest tests/test_repo_agent_workflow.py -q`
Expected: PASS（2 passed）

- [ ] **Step 5: Commit**（只 add 自己的文件）

```bash
git add server/services/proposals.py tests/test_repo_agent_workflow.py
git commit -m "feat(proposals): StatusEnum 派生自 STATUS_ORDER 单源（态枚举零手写漂移）"
```

---

### Task 2: 内部 list_proposals → StatusEnum + 描述修正（解 (b)）

**Files:**
- Modify: `server/agent/tools/list_proposals.py:19-24`（`ListProposalsArgs` docstring + `status` Field）、`:44-69`（`_execute` 用 enum 值调 scan）
- Test: `tests/test_repo_agent_workflow.py`（追加）

**Interfaces:**
- Consumes: `StatusEnum`（Task 1，`from server.services.proposals import StatusEnum`）。
- Produces: `ListProposalsArgs.status: StatusEnum | None`（Pydantic 自动把合法态串 coerce 成 enum；非法串 → ValidationError）。`_execute` 内 `scan(conn, args.status.value if args.status is not None else None)`（enum → 串给 scan）。工具输出形态不变（紧凑行 + by_status）。

- [ ] **Step 1: 写失败测试** `tests/test_repo_agent_workflow.py` 追加:

```python
import pytest
from pydantic import ValidationError
from server.agent.tools.list_proposals import ListProposalsArgs


def test_list_proposals_status_coerces_to_enum():
    args = ListProposalsArgs(status="repo_pending")
    assert args.status.value == "repo_pending"  # coerce 成 StatusEnum


def test_list_proposals_rejects_invalid_status():
    # Review Focus #1：非法 status → 校验错（非静默空）
    with pytest.raises(ValidationError):
        ListProposalsArgs(status="not_a_state")
```

- [ ] **Step 2: 跑测试确认失败**

Run: `/Users/yq/AI/md-repo/.venv/bin/python -m pytest tests/test_repo_agent_workflow.py -q`
Expected: FAIL —`status` 仍是 `str`，`args.status.value`  AttributeError / 非法串不抛 ValidationError

- [ ] **Step 3: 实现** `server/agent/tools/list_proposals.py`:
  - import：`from ..services.proposals import StatusEnum`（注意相对路径层级，照文件现有 import 形态）。
  - `status: str | None` → `status: StatusEnum | None`（:21）。
  - status Field 描述（:23）改成**用法提示**（枚举值由 schema 的 enum 承载，描述不再手写态清单）：`"按状态过滤（合法值见 enum）。查待人工裁决队列用 awaiting_review；查待仓库修订（镜像勘误）用 repo_pending；查待复审用 conflict。"`
  - `ListProposalsArgs` docstring（:20）句尾加：`查「待仓库修订」用 status="repo_pending"。`
  - `_execute`（:69）：`scan(conn, status)` 的 `status` 现在是 enum 或 None → 改 `scan(conn, status.value if status is not None else None)`（:56 的 `_clean` 后、:69 调用处对齐；enum 不是 str，`_clean` 对它无效——直接判 None 取 `.value`）。

- [ ] **Step 4: 跑测试确认通过 + 无回归**

Run: `/Users/yq/AI/md-repo/.venv/bin/python -m pytest tests/test_repo_agent_workflow.py -q`
Expected: PASS
再跑现有提案测试确认无回归（**只跑不改**——test_proposals.py 是 R6 未提交面）：
Run: `/Users/yq/AI/md-repo/.venv/bin/python -m pytest tests/test_proposals.py -q`
Expected: PASS（若 FAIL 且因 status 严格化 → 改自己的代码适配，勿动 test_proposals.py）

- [ ] **Step 5: Commit**

```bash
git add server/agent/tools/list_proposals.py tests/test_repo_agent_workflow.py
git commit -m "fix(tools): list_proposals status 用 StatusEnum 单源 + 描述改用法提示（解态描述漂移 (b)）"
```

---

### Task 3: MCP list_proposals + get_proposal 工具

**Files:**
- Modify: `server/mcp_server.py`（工具工厂闭包内，:623 `propose` 之后加两个 `@mcp.tool()`；闭包已持 `ledger_conn`/`vault_dir`/`privacy`）
- Test: `tests/test_repo_agent_workflow.py`（追加）

**Interfaces:**
- Consumes: `StatusEnum`（Task 1）；`proposals.scan`/`proposals.record`（services 层）；`validate_tool_call` + `MCP_POLICY`（照 :569 `get_related_docs` 形态）；闭包 `ledger_conn`（:516 init）。
- Produces（照 `_mcp_write`/`_mcp_propose` 形态——逻辑在 `_mcp_*` helper（同步、显式参、可直调测），@mcp.tool 薄包装）：
  - `_mcp_list_proposals(ledger_conn, status, type, actor, since) -> str` + MCP `list_proposals(...)`：复用 scan + type/actor/since 内存过滤 + by_status + 20 条窗（最新在前）；返紧凑 JSON 行（id/type/status/**actor**/created/reject_reason，对齐内部工具行形态）；空结果返明确提示（Review Focus #4）。
  - `_mcp_get_proposal(ledger_conn, id) -> str` + MCP `get_proposal(id)`：复用 record；返完整 payload JSON（id/type/status/payload/source_refs/reject_reason，**无 risk 占位**）；非 errata 类型返原样（Review Focus #3）；id 不存在返明确错。

- [ ] **Step 1: 写失败测试** `tests/test_repo_agent_workflow.py` 追加。Harness 照 `tests/test_mcp_writes.py`：**直接调 `_mcp_*` 内部 helper**（不走 MCP 协议）+ conftest fixtures（`ledger_conn`/`db_conn`）；提案 seed 照 `tests/test_proposals.py`（proposals.create 或 ledger_conn INSERT 摆出目标态）：

```python
from server.mcp_server import _mcp_list_proposals, _mcp_get_proposal


def test_mcp_list_proposals_filters_repo_pending(ledger_conn):
    # seed：一条 repo_pending + 一条 awaiting_review（照 test_proposals.py 摆法）
    out = _mcp_list_proposals(ledger_conn, status="repo_pending")
    assert "repo_pending" in out           # 命中 repo_pending
    assert "awaiting_review" not in out    # awaiting_review 被滤掉


def test_mcp_list_proposals_empty_hint(ledger_conn):
    out = _mcp_list_proposals(ledger_conn, status="merged")  # 账里无 merged
    assert out  # 非裸错/裸 []；明确空提示（Review Focus #4）


def test_mcp_get_proposal_full_payload(ledger_conn):
    eid = <seed 一条含 section_revised 的 errata，返其 id>
    out = _mcp_get_proposal(ledger_conn, eid)
    assert "section_revised" in out  # 完整 payload


def test_mcp_get_proposal_non_errata(ledger_conn):
    sid = <seed 一条 summary（非 errata），返其 id>
    out = _mcp_get_proposal(ledger_conn, sid)
    assert "payload" in out  # 原样返、不 KeyError（Review Focus #3）


def test_mcp_proposal_tools_read_only(ledger_conn, db_conn):
    # Review Focus：零写——change_log 无新增（change_log 在 db_conn/index.db）
    before = db_conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0]
    _mcp_list_proposals(ledger_conn, status="repo_pending")
    _mcp_get_proposal(ledger_conn, 1)
    assert db_conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0] == before
```

- [ ] **Step 2: 跑测试确认失败**

Run: `/Users/yq/AI/md-repo/.venv/bin/python -m pytest tests/test_repo_agent_workflow.py -q`
Expected: FAIL —`list_proposals`/`get_proposal` MCP 工具不存在

- [ ] **Step 3: 实现** `server/mcp_server.py`。照 `_mcp_write`/`_mcp_propose` 形态——**逻辑在模块级 `_mcp_*` helper**（同步、显式参、可直调测），**工厂闭包内只留薄 @mcp.tool 包装**（闭包 ledger_conn + validate_tool_call + 调 helper）:

```python
# 模块级（照 _mcp_propose 站位）——同步 helper，可直调测：
def _mcp_list_proposals(ledger_conn, status=None, type=None, actor=None, since=None) -> str:
    """复用 services/proposals.scan + type/actor/since 内存过滤 + by_status + 20 窗。
    过滤/格式化照 server/agent/tools/list_proposals.py:_execute（轻 duplication——过滤逻辑
    稳定、非漂移源；态枚举已单源于 StatusEnum；若增长再抽共享 helper=演进位）。空结果返明确提示串。"""
    ...  # body 由实施者写

def _mcp_get_proposal(ledger_conn, id: int) -> str:
    """复用 services/proposals.record(ledger_conn, id)；返完整 payload JSON（无 risk 占位）。
    非 errata：payload 原样序列化（不假设 section_revised 形态）。id 不存在 → 明确错。"""
    ...  # body 由实施者写


# 工厂闭包内（:623 propose 之后）——薄包装：
@mcp.tool()
async def list_proposals(status: StatusEnum | None = None, type: str | None = None,
                         actor: str | None = None, since: str | None = None) -> str:
    """查提案账本（只读）。何时用：查待人工裁决队列（status=awaiting_review）、查待仓库修订的镜像勘误（status=repo_pending，外部仓库 agent 工作流入口）、按 type/actor/since 收窄。何时不用：单个提案详情用 get_proposal；创建提案用 propose。副作用：只读零写。返回：紧凑 JSON 行（id/type/status/actor/created/reject_reason）+ by_status 计数，最新在前 20 条窗；空结果给明确提示。"""
    error = validate_tool_call("list_proposals", {"status": status}, MCP_POLICY)
    if error:
        return error
    # StatusEnum → 串（scan 收串；照 Task 2 _execute 的 .value 转换）
    return _mcp_list_proposals(
        ledger_conn, status.value if status is not None else None, type, actor, since)

@mcp.tool()
async def get_proposal(id: int) -> str:
    """读单个提案详情（只读）。何时用：拿到 list_proposals 的 id 后下钻完整 payload。errata 的 section_revised 是修订后全文——外部仓库 agent 据此用 archive.manifest.yaml（src→dst）映到仓库文件改镜像原文，再 md-archive 回流归档（巡检回流命中自动关单 merged）。何时不用：列表用 list_proposals；创建用 propose。副作用：只读零写。返回：完整 payload JSON（id/type/status/payload/source_refs/reject_reason）；id 不存在给明确错。"""
    error = validate_tool_call("get_proposal", {"id": id}, MCP_POLICY)
    if error:
        return error
    return _mcp_get_proposal(ledger_conn, id)
```

实现要点（body 由实施者写，签名/值已定）：
- `from server.services.proposals import scan, record, StatusEnum`（照文件现有 import 形态）。
- helper 接 `ledger_conn` 显式参（同步）；包装传闭包 `ledger_conn`（:516 init 的同一条）。`ledger_conn is None` → 返明确错（仿 :259 `_mcp_propose` 的 None 处理）。
- list 的空结果：返明确提示串（非裸 `[]`）——Review Focus #4。
- get 的非 errata：`record` 返的 payload 原样序列化（不 `.get("section_revised")` 假设 errata 形态）——Review Focus #3。
- `validate_tool_call` 在包装层（仿 `write_doc`:610 包装层校验）；描述串已给死（上方 docstring）——模板五要素 + 交叉指向照抄。

- [ ] **Step 4: 跑测试确认通过 + 全量无回归**

Run: `/Users/yq/AI/md-repo/.venv/bin/python -m pytest tests/test_repo_agent_workflow.py -q`
Expected: PASS
Run: `/Users/yq/AI/md-repo/.venv/bin/python -m pytest tests/ -q`
Expected: 全绿（R6 未提交面已 code-verify CLEAN；若见 `test_proposals_advance_race` / `PytestUnhandledThreadExceptionWarning` 已知 flake → 重跑，非本工作 bug）

- [ ] **Step 5: Commit**

```bash
git add server/mcp_server.py tests/test_repo_agent_workflow.py
git commit -m "feat(mcp): list_proposals + get_proposal 只读工具（外部仓库 agent repo_pending 工作流）"
```

---

## 完工后（不在本计划任务内）

- 全分支 review（oracle）——三任务落地后。
- 端到端验收：vault-记忆卡作管道用例（errata-direct-edit spec T8，另批）。
- 工作流文档：四步工作流（列→取→改→归档）是否要落一篇 notes/README 给外部 agent 用户——实施后按需（工具描述已含逐工具指引 + 交叉指向）。