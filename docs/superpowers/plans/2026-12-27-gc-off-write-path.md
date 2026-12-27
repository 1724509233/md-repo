# GC 移出写路径 实施计划（gc-off-write-path）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 GC（过期回收 + 死链清理）从写确认路径摘出，改由独立 cron 定时任务 + 启动扫描执行，写确认路径回纯。

**Architecture:** 新建独立 asyncio cron 环模块（croniter `_next_fire` 模式，tick=`gc(ledger_conn, vault_dir)`），挂 `build_runtime` 由 `Runtime.stop()` 收尾；启动时在 reconcile 旁跑一次 `gc()` 补服；从 4 个 agent 写工具 + MCP 写摘除 `gc_after_capture`。复用 A（`b5c6708`）的批量单遍引擎，gc() 语义与守窗不变。

**Tech Stack:** Python 3.12 / FastAPI / SQLite / croniter（已依赖）/ asyncio / pytest。

**Spec:** `docs/superpowers/specs/2026-12-27-gc-off-write-path-design.md`（rev2，`33c252e`）

## Global Constraints

- **复用 A 引擎，不改 gc() 语义**：`_strip_expired_dead_links` + `graph_sql.batched_edge_referrers`（snapshots.py）原样用；`gc()` 过期回收 + 守窗死链剥除逻辑一字不改。
- **conn 选型钉死（F3）**：`gc(conn, ...)` 的 conn 必须是 **ledger conn**（snapshots 表在 ledger.db，`gc_sweep` 查它；gc() 内部自取 index conn 做过期查询）。传成 index conn = 每 tick「no such table: snapshots」静默失效。
- **守窗不变**：`DELETION_RETENTION_S = 30*86400`（snapshots.py:70）——死链只在过 30 天界 + liveness 才剥，本计划不碰。
- **不变量 10（pre-image）保留**：摘 `gc_after_capture` 时**绝不**动 `capture`/`finalize`/`ledger.record`——写仍必须拍 pre-image 快照（可逆层）。
- **保留项**：归档（archive.py:581）、executor 环（executor.py:957）的 GC **保留不动**（spec §4.1/§8）。
- **cron 无热生效**：重启应用生效（YAGNI）。非法 cron 表达式 build 时 fail-fast。
- **依赖**：croniter 已是依赖（pyproject.toml:22），**不引新依赖**。
- **Windows newline**：测试 fixture 写文件用 `write_bytes`（AGENTS.md 备忘）。
- **架构基线**：`tests/architecture_baseline.json` 钉 AST 结构/行号——改动致行号位移破钉时，循既有模式重钉（机械，纳入该任务测试环）。
- **TDD**：每任务先写失败测试→跑红→实现→跑绿→commit。全量 pytest 绿方可进下一任务。commit message 仿仓库约定（中文述要）。
- **分支**：`gc-off-write-path`（已开，含 A + spec）。每任务一 commit，不合并不 push（末了交用户裁）。

## Review Focus（spec 隐含、最易咬人的 5 个失效面 → 各自钉进 owning task）

1. **conn 选错（index 而非 ledger）→「no such table: snapshots」GC 静默永久死**：钉启动扫描 + cron tick 传 ledger_conn（Task 2）。
2. **非法 cron 表达式 → 环内无限报错零 tick / build_runtime 抛服务起不来**：钉 build 时 fail-fast（Task 1 validate + Task 2 build）。
3. **cron task 停机泄漏**：钉 `Runtime.stop()` cancel gc_task（Task 2）。
4. **config 缺 maintenance 段 → gc_cron 无默认 → GC 永不调度**：钉默认 `"0 3 * * *"`（Task 2）。
5. **摘 gc_after_capture 时误伤 capture/finalize → 不变量 10（pre-image/回滚）破**：钉写仍拍 pre-image（Task 3）。

---

## File Structure

- **新建** `server/services/gc_scheduler.py`：独立 cron 环模块（`_next_fire` / `validate_cron` / `run_gc_cron`）。单一职责：调度 + tick 调 gc()。
- **新建** `tests/test_gc_scheduler.py`：cron 模块单测。
- **修改** `server/config/core.py`：`ServerConfig` 加 `gc_cron: str = "0 3 * * *"`；`load_server_config` 读 `maintenance:` 段。
- **修改** `server/main.py`：`build_runtime` 加 `gc_cron` 参 + 启动扫描 `gc()` + 起 cron task；`Runtime` 加 `gc_task` 字段 + `stop()` cancel；`_run` 传 `config.gc_cron`。
- **修改** `server/agent/tools/{write_doc,edit_doc,delete_doc,move_docs}.py`：摘 `gc_after_capture`（import + 调用），保 capture/finalize/ledger.record。
- **修改** `server/mcp_server.py`：摘 `_mcp_write`（:151）、`_mcp_edit`（:189）的 `gc_after_capture`（import + 调用），保 finalize。
- **修改** `config.example.yaml`：加 `maintenance: gc_cron:` 示例（可选，默认已在代码）。
- **修改/新建测试**：`tests/test_runtime.py`（或 `test_main.py`）加 wiring 钉；`tests/test_gc_off_write_path.py`（新）加摘除 + capture 保留钉。

任务顺序（先加新触发、后摘旧触发，无 GC 真空期）：**Task 1 cron 模块 → Task 2 runtime 接线 → Task 3 摘写路径触发**。

---

### Task 1: GC cron 调度模块

**Files:**
- Create: `server/services/gc_scheduler.py`
- Test: `tests/test_gc_scheduler.py`

**Interfaces:**
- Consumes: `server.services.snapshots.gc(conn, vault_dir, now=None) -> int`（ledger conn）；`croniter.croniter`（已依赖）。
- Produces:
  - `_next_fire(cron: str, now: datetime) -> datetime`——croniter 算下次触发点（本地 naive）。
  - `validate_cron(cron: str) -> None`——非法 raise `ValueError`（fail-fast 用）。
  - `async run_gc_cron(ledger_conn, vault_dir, cron: str, *, now_fn=None, sleep_fn=None, max_ticks=None) -> None`——cron 环；tick=`gc(ledger_conn, vault_dir)`；失败 `logger.exception` 续跑。`now_fn`/`sleep_fn`/`max_ticks` 为测试 seam（默认 `datetime.now`/`asyncio.sleep`/None=无限）。

- [ ] **Step 1: 写失败测试** `tests/test_gc_scheduler.py`

```python
"""GC cron 调度模块钉（gc-off-write-path Task 1）。"""
from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

from server.services.gc_scheduler import _next_fire, validate_cron, run_gc_cron


def test_next_fire_uses_croniter():
    now = datetime(2026, 12, 27, 2, 0, 0)
    assert _next_fire("0 3 * * *", now) == datetime(2026, 12, 27, 3, 0, 0)
    # 跨日：23:30 → 次日 03:00
    assert _next_fire("0 3 * * *", datetime(2026, 12, 27, 23, 30, 0)) == \
        datetime(2026, 12, 28, 3, 0, 0)


def test_validate_cron_rejects_invalid():
    validate_cron("0 3 * * *")  # 合法不抛
    with pytest.raises(ValueError):
        validate_cron("not a cron")
    with pytest.raises(ValueError):
        validate_cron("")


async def test_tick_calls_gc_with_ledger_conn(vault_dir, db_conn, ledger_conn, monkeypatch):
    seen = []
    monkeypatch.setattr("server.services.gc_scheduler.gc",
                        lambda conn, vd, now=None: seen.append((conn, vd)) or 0)

    async def noop_sleep(_):  # 测试 seam：不真睡
        return None

    await run_gc_cron(ledger_conn, vault_dir, "0 3 * * *",
                      now_fn=lambda: datetime(2026, 12, 27, 2, 0, 0),
                      sleep_fn=noop_sleep, max_ticks=1)
    assert len(seen) == 1
    assert seen[0][0] is ledger_conn  # F3：必须 ledger conn
    assert seen[0][1] == vault_dir


async def test_tick_failure_continues(vault_dir, db_conn, ledger_conn, monkeypatch):
    calls = []

    def boom(conn, vd, now=None):
        calls.append(conn)
        raise RuntimeError("no such table: snapshots")  # 模拟接线错

    monkeypatch.setattr("server.services.gc_scheduler.gc", boom)

    async def noop_sleep(_):
        return None

    # 两 tick 都尝试、异常不外抛（环不杀）
    await run_gc_cron(ledger_conn, vault_dir, "0 3 * * *",
                      now_fn=lambda: datetime(2026, 12, 27, 2, 0, 0),
                      sleep_fn=noop_sleep, max_ticks=2)
    assert len(calls) == 2


async def test_invalid_cron_fail_fast_before_sleep(vault_dir, db_conn, ledger_conn):
    slept = []

    async def spy_sleep(d):
        slept.append(d)

    with pytest.raises(ValueError):
        await run_gc_cron(ledger_conn, vault_dir, "bad cron", sleep_fn=spy_sleep)
    assert slept == []  # 校验在睡/tick 之前
```

- [ ] **Step 2: 跑测试确认红**

Run: `.venv/bin/python -m pytest tests/test_gc_scheduler.py -q`
Expected: FAIL（`ModuleNotFoundError: server.services.gc_scheduler`）。

- [ ] **Step 3: 实现** `server/services/gc_scheduler.py`

```python
"""GC cron 调度（gc-off-write-path）——独立 asyncio 环，不复用 BgSupervisor。

tick = gc(ledger_conn, vault_dir)：过期 pre-image 回收 + 守窗死链清理（复用 A
批量单遍引擎）。调度循 bgagent scheduler 的 croniter `_next_fire` 模式（算点 →
睡到点 → tick），但维护任务不背 LLM agent 的槽/reload/privacy/通知。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from croniter import croniter

from .snapshots import gc

logger = logging.getLogger(__name__)


def _next_fire(cron: str, now: datetime) -> datetime:
    """下次 cron 触发点（本地 naive）——循 scheduler._next_fire 模式。"""
    return croniter(cron, now).get_next(datetime)


def validate_cron(cron: str) -> None:
    """非法表达式 fail-fast（build 时调，不让服务带病启动/环内无限报错）。"""
    if not croniter.is_valid(cron):
        raise ValueError(f"invalid gc_cron expression: {cron!r}")


async def run_gc_cron(ledger_conn, vault_dir, cron: str, *,
                      now_fn=None, sleep_fn=None, max_ticks=None) -> None:
    """cron 环：validate → 循环{算点→睡到点→tick gc}。

    tick 失败 logger.exception 续下一 tick（不杀环）；启动扫描（Task 2）已在
    build 时跑过一次 gc(ledger_conn) 作接线健康检查，故「no such table」类
    错在 build 即暴露、不会沉到这里的 tick。now_fn/sleep_fn/max_ticks 为测试 seam。
    """
    validate_cron(cron)
    _now = now_fn or datetime.now
    _sleep = sleep_fn or asyncio.sleep
    ticks = 0
    while True:
        if max_ticks is not None and ticks >= max_ticks:
            return
        now = _now()
        fire = _next_fire(cron, now)
        await _sleep(max((fire - now).total_seconds(), 0.0))
        ticks += 1
        try:
            gc(ledger_conn, vault_dir)
        except Exception:
            logger.exception("gc cron tick failed")  # 健康哨兵：ERROR 级、不静默
```

- [ ] **Step 4: 跑测试确认绿**

Run: `.venv/bin/python -m pytest tests/test_gc_scheduler.py -q`
Expected: PASS（5 钉）。

- [ ] **Step 5: 全量回归 + commit**

Run: `.venv/bin/python -m pytest tests/ -q`
Expected: 全绿（新模块无回归；架构基线若因新文件破钉，循既有模式重钉 architecture_baseline.json）。

```bash
git add server/services/gc_scheduler.py tests/test_gc_scheduler.py
git commit -m "feat(gc): 独立 cron 调度模块 gc_scheduler（_next_fire/validate_cron/run_gc_cron）

gc-off-write-path Task 1：tick=gc(ledger_conn, vault_dir) 复用 A 批量单遍引擎；
croniter 算点→睡到点→tick，失败 logger.exception 续跑；validate_cron build 时
fail-fast；now_fn/sleep_fn/max_ticks 测试 seam。5 钉（算点/校验/ledger_conn/
失败续跑/校验先于睡）。"
```

---

### Task 2: runtime 接线（config + build_runtime + 启动扫描 + stop）

**Files:**
- Modify: `server/config/core.py:15-27`（ServerConfig 加 gc_cron）、`:88-104+`（load_server_config 读 maintenance 段）
- Modify: `server/main.py:40-71`（Runtime 类 + stop）、`:72-140`（build_runtime）、`:266-272`（_run 传参）
- Modify: `config.example.yaml`（加 maintenance.gc_cron 示例）
- Test: `tests/test_runtime.py`（循既有 build_runtime 测试模式）或新建 `tests/test_gc_wiring.py`

**Interfaces:**
- Consumes: Task 1 的 `run_gc_cron(ledger_conn, vault_dir, cron, *, now_fn, sleep_fn, max_ticks)` + `validate_cron(cron)`；`snapshots.gc(ledger_conn, vault_dir)`。
- Produces:
  - `ServerConfig.gc_cron: str`（默认 `"0 3 * * *"`）。
  - `build_runtime(..., gc_cron: str = "0 3 * * *") -> Runtime`——启动扫描 + 起 cron task。
  - `Runtime.gc_task: asyncio.Task | None`；`Runtime.stop()` cancel 它。

- [ ] **Step 1: 写失败测试**（config + wiring）

```python
# tests/test_gc_wiring.py（或并入 test_runtime.py）
"""GC 接线钉（gc-off-write-path Task 2）：config 默认/显式 + 启动扫描 + stop 收尾。"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from server.config.core import load_server_config


def _write_cfg(tmp_path: Path, body: str) -> str:
    p = tmp_path / "config.yaml"
    p.write_bytes(body.encode("utf-8"))  # Windows-safe
    return str(p)


def test_config_default_gc_cron(tmp_path):
    cfg = load_server_config(_write_cfg(tmp_path, "server:\n  host: localhost\n  port: 9888\n  vault_dir: .\n"))
    assert cfg.gc_cron == "0 3 * * *"  # Review Focus #4：缺 maintenance 段有默认


def test_config_explicit_gc_cron(tmp_path):
    cfg = load_server_config(_write_cfg(tmp_path,
        "server:\n  host: localhost\n  port: 9888\n  vault_dir: .\nmaintenance:\n  gc_cron: \"*/30 * * * *\"\n"))
    assert cfg.gc_cron == "*/30 * * * *"


def test_runtime_stop_cancels_gc_task():
    from server.main import Runtime
    cancelled = []

    class FakeTask:
        def cancel(self): cancelled.append(True)

    class FakeWatcher:
        def stop(self): pass

    rt = Runtime(FakeWatcher(), lambda p: None, lambda p: None,
                 lambda o, n: None, lambda p: None, [],
                 supervisor=None, notif_hook=None, gc_task=FakeTask())
    rt.stop()
    assert cancelled == [True]  # Review Focus #3：stop 收尾 gc_task


async def test_build_runtime_startup_gc_uses_ledger_conn(vault_dir, db_conn, ledger_conn, monkeypatch):
    """启动扫描跑 gc(ledger_conn)（F3 conn 选型）；cron task 被创建。"""
    from server.main import build_runtime
    gc_calls = []
    monkeypatch.setattr("server.main.gc", lambda conn, vd, now=None: gc_calls.append(conn) or 0)
    created_tasks = []
    real_create = asyncio.create_task
    def spy_create(coro):
        t = real_create(coro)
        created_tasks.append(t)
        return t
    monkeypatch.setattr("server.main.asyncio.create_task", spy_create)

    rt = await build_runtime(vault_dir, db_conn, ledger_conn, [], notifications_cfg=None,
                             privacy=None, gc_cron="0 3 * * *")
    try:
        assert gc_calls and gc_calls[0] is ledger_conn  # 启动扫描传 ledger_conn
    finally:
        rt.stop()  # 收尾 cron task（也验证 stop 不炸）


async def test_build_runtime_invalid_cron_fail_fast(vault_dir, db_conn, ledger_conn):
    """Review Focus #2：非法 gc_cron 在 build_runtime 首行抛 ValueError（fail-fast，
    任何 bus/reconcile/observe 副作用之前，服务不带病启动）。"""
    from server.main import build_runtime
    with pytest.raises(ValueError):
        await build_runtime(vault_dir, db_conn, ledger_conn, [], notifications_cfg=None,
                            privacy=None, gc_cron="bad cron")
```

> 注：`build_runtime` 测试循 `tests/test_runtime.py` 既有 setup（已有 fixture/monkeypatch 模式处理 watcher/bus/supervisor 重量）；`notifications_cfg`/`privacy` 按既有 build_runtime 测试传法。若 build_runtime 直测过重，退路=把「启动扫描 + cron task 创建」提为 build_runtime 内可单测的小步，仍断言 ledger_conn + task 创建。

- [ ] **Step 2: 跑测试确认红**

Run: `.venv/bin/python -m pytest tests/test_gc_wiring.py -q`
Expected: FAIL（`ServerConfig` 无 `gc_cron`；`Runtime` 无 `gc_task`；`build_runtime` 无 `gc_cron` 参）。

- [ ] **Step 3a: config 加 gc_cron**（`server/config/core.py`）

- `ServerConfig`（:15-27）加字段：`gc_cron: str = "0 3 * * *"`。
- `load_server_config`（:88+）读 maintenance 段：在解析 server 段后加
  `maint = data.get("maintenance") or {}` → `gc_cron = maint.get("gc_cron", "0 3 * * *")`（**不在此校验**——校验在 build 时，spec §4.2/§6）→ 传入 ServerConfig 构造。

- [ ] **Step 3b: Runtime 加 gc_task + stop cancel**（`server/main.py:40-71`）

- `Runtime.__init__`（:51-61）加参 `gc_task=None` + `self.gc_task = gc_task`。
- `Runtime.stop()`（:63-71）：在 `self.watcher.stop()` 后、`if self.supervisor is not None` **之前**加
  `if self.gc_task is not None: self.gc_task.cancel()`——**关键**：现有 stop 在 supervisor 非空时早返回（:66-67 `return`），gc_task 必须在早返回前 cancel（生产 supervisor 恒非空）。

- [ ] **Step 3c: build_runtime 启动扫描 + 起 cron task**（`server/main.py:72-140`）

- 签名加 `gc_cron: str = "0 3 * * *"`。
- 顶部 import：`from .services.snapshots import gc`、`from .services.gc_scheduler import run_gc_cron, validate_cron`。
- 启动扫描：在 `reconcile(watcher.scan(), ...)`（:121）后、`watcher.observe()`（:122）前加 `gc(ledger_conn, vault_dir)`（build 时跑一次 = 接线健康检查，conn 错即 build 失败 fail-fast）。
- **校验在首行**：`validate_cron(gc_cron)` 放 **build_runtime 函数体第一行**（fail-fast——非法表达式在 events.set_bus/reconcile/observe 任何副作用之前即抛 ValueError，服务不带病启动；Review Focus #2）。
- 起 cron task：`gc_task = asyncio.create_task(run_gc_cron(ledger_conn, vault_dir, gc_cron))`，放启动扫描（reconcile 后）之后。
- `return Runtime(...)`（:139-140）加 `gc_task=gc_task`。

- [ ] **Step 3d: _run 传 config.gc_cron**（`server/main.py:270-272`）

`build_runtime(vault_dir, conn, ledger_conn, bg_agents, notifications_cfg, privacy=privacy, gc_cron=config.gc_cron)`（`config` 是 main 里的 ServerConfig；确认 main 加载 config 处把 gc_cron 带上）。

- [ ] **Step 3e: config.example.yaml 加示例**

加 `maintenance:\n  gc_cron: "0 3 * * *"   # 每天凌晨 3 点；重启生效`（注释标明默认值 + 无热生效）。

- [ ] **Step 4: 跑测试确认绿**

Run: `.venv/bin/python -m pytest tests/test_gc_wiring.py tests/test_runtime.py tests/test_main.py -q`
Expected: PASS（config 默认/显式 + stop cancel + 启动扫描 ledger_conn + 既有 runtime/main 测试不回归）。

- [ ] **Step 5: 全量回归 + commit**

Run: `.venv/bin/python -m pytest tests/ -q`
Expected: 全绿（架构基线若破钉循既有模式重钉）。

```bash
git add server/config/core.py server/main.py config.example.yaml tests/test_gc_wiring.py
git commit -m "feat(gc): runtime 接线——config gc_cron + 启动扫描 + cron task + stop 收尾

gc-off-write-path Task 2：ServerConfig.gc_cron（默认 0 3 * * *，load 读 maintenance
段不校验）；build_runtime 加 gc_cron 参、reconcile 旁启动扫描 gc(ledger_conn)
（=接线健康检查）、validate_cron fail-fast、起 run_gc_cron task；Runtime.gc_task
+ stop() 在 supervisor 早返回前 cancel（生产 supervisor 恒非空）。钉：config 默认/
显式、stop cancel、启动扫描传 ledger_conn。"
```

---

### Task 3: 摘写确认路径的 GC 触发（4 agent 工具 + MCP 写）

**Files:**
- Modify: `server/agent/tools/write_doc.py:26,57`、`edit_doc.py:36,60`、`delete_doc.py:61,81`、`move_docs.py:60,128`
- Modify: `server/mcp_server.py:131,151`（_mcp_write）、`:170,189`（_mcp_edit）
- **不动**：`server/services/archive.py:581`、`server/bgagent/executor.py:957`（保留）。
- Test: `tests/test_gc_off_write_path.py`（新建）

**Interfaces:**
- Consumes: 无新接口（纯摘除）。依赖 Task 1/2 已让 GC 经 cron + 启动运行（摘除后无真空期）。
- Produces: 写确认路径不再调 `gc_after_capture`；capture/finalize/ledger.record 不变。

- [ ] **Step 1: 写失败测试** `tests/test_gc_off_write_path.py`

```python
"""摘写路径 GC 触发钉（gc-off-write-path Task 3）：gc_after_capture 摘除 +
不变量 10（pre-image）保留。"""
from __future__ import annotations

from pathlib import Path

import pytest

# Review Focus #5：摘 gc 时不得误伤 capture/finalize（pre-image 回滚层）。
STRIPPED_FILES = [
    "server/agent/tools/write_doc.py",
    "server/agent/tools/edit_doc.py",
    "server/agent/tools/delete_doc.py",
    "server/agent/tools/move_docs.py",
    "server/mcp_server.py",
]
RETAINED_FILES = [
    "server/services/archive.py",
    "server/bgagent/executor.py",
]


@pytest.mark.parametrize("rel", STRIPPED_FILES)
def test_gc_after_capture_stripped(repo_root: Path, rel: str):
    src = (repo_root / rel).read_text(encoding="utf-8")
    assert "gc_after_capture" not in src  # import + 调用全摘


@pytest.mark.parametrize("rel", RETAINED_FILES)
def test_gc_retained_in_archive_and_executor(repo_root: Path, rel: str):
    src = (repo_root / rel).read_text(encoding="utf-8")
    assert "gc" in src  # 归档/executor 保留（archive 用 gc_after_capture、executor 用 gc）


def test_write_still_captures_preimage(vault_dir, db_conn, ledger_conn):
    """不变量 10：写覆仍拍 pre-image（摘 gc 没误伤 capture/finalize）。"""
    from server.agent import ToolContext, execute_tool
    target = vault_dir / "notes" / "a.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes("# old\n".encode("utf-8"))
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn,
                      write_source="agent", run_id="t1")
    execute_tool("write_doc", {"path": "notes/a.md", "content": "# new\n"}, ctx)
    # pre-image 快照行存在（旧内容可回滚）
    rows = ledger_conn.execute(
        "SELECT path, blob_hash FROM snapshots WHERE path='notes/a.md'").fetchall()
    assert rows, "覆写必须拍 pre-image（不变量 10）"
```

> 注：`repo_root` fixture 若不存在，用 `Path(__file__).resolve().parents[1]` 直接定位仓库根。`execute_tool`/`ToolContext` 签名循 `tests/test_related_filters.py` 等既有工具测试模式；snapshots 表名/列名循 `server/vault/db/snapshot_records.py` 实际 schema（写测试前核一下 `snapshots` 表列）。

- [ ] **Step 2: 跑测试确认红**

Run: `.venv/bin/python -m pytest tests/test_gc_off_write_path.py -q`
Expected: `test_gc_after_capture_stripped` 5 例 FAIL（源里还有 gc_after_capture）；capture 钉 PASS（现状已有）。

- [ ] **Step 3: 摘除 gc_after_capture**（逐文件，import + 调用，保 capture/finalize/ledger.record）

- `write_doc.py`：:26 import 去掉 `gc_after_capture`（留 capture/finalize/hash_bytes）；:57 删 `gc_after_capture(conn, ctx.vault_dir)` 行（保 :56 `finalize`）。
- `edit_doc.py`：:36 import 去 `gc_after_capture`；:60 删调用行（保 finalize）。
- `delete_doc.py`：:61 import 去 `gc_after_capture`；:81 删调用行。
- `move_docs.py`：:60 import 去 `gc_after_capture`；:128 删调用行。
- `mcp_server.py`：:131 import 去 `gc_after_capture`（_mcp_write 段）；:151 删 `gc_after_capture(conn, vault_dir)`（保 :150 finalize，try/except fail-open 结构不动）；:170 import 去 `gc_after_capture`（_mcp_edit 段）；:189 删调用（保 finalize）。
- **不动** archive.py:581、executor.py:957。

> 摘除后核：各文件 `conn`/`ledger_conn` 仍被 capture/finalize/record 使用（无未用变量）；mcp_server 的 try/except fail-open 块去掉 gc 行后 finalize 仍在 try 内。

- [ ] **Step 4: 跑测试确认绿**

Run: `.venv/bin/python -m pytest tests/test_gc_off_write_path.py -q`
Expected: PASS（5 摘除钉 + 2 保留钉 + capture 钉）。

- [ ] **Step 5: 全量回归 + commit**

Run: `.venv/bin/python -m pytest tests/ -q`
Expected: 全绿（摘除安全：无测试钉「写工具调 gc_after_capture」，测试直调 snapshots.gc——oracle F8 核实；架构基线若因行号位移破钉循既有模式重钉）。

```bash
git add server/agent/tools/write_doc.py server/agent/tools/edit_doc.py \
        server/agent/tools/delete_doc.py server/agent/tools/move_docs.py \
        server/mcp_server.py tests/test_gc_off_write_path.py
git commit -m "refactor(gc): 写确认路径摘 gc_after_capture（4 agent 工具 + MCP 写）

gc-off-write-path Task 3：write/edit/delete/move + mcp _write/_edit 摘 gc_after_capture
（import+调用），保 capture/finalize/ledger.record（不变量 10 pre-image 不动）；
归档 archive.py:581 / executor 环 :957 保留。GC 现经 Task 2 的 cron + 启动扫描运行，
无真空期。钉：5 文件摘除 + 2 保留 + 覆写仍拍 pre-image。全量绿。"
```

---

## 完成后（交用户裁，不在本计划内）

- 三任务全绿后：活服务重启核证（cron 环起、启动扫描跑、写确认无 gc 段）→ 用户裁合并 main →（可选）push。
- 备案未做（spec §8 演进位）：cron 热生效、反向候选索引、watchdog 主动唤醒、摘 executor 环 gc、F5 skip-TTL 双记窄窗加固。