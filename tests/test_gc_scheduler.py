"""GC cron 调度模块钉（gc-off-write-path Task 1 + 跟进 e2e 组合钉）。

仓库约定：无 pytest-asyncio 模式——异步场景经 asyncio.run() 在同步测试内
执行（同 tests/test_runtime.py 头注模式）。
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime

import pytest

from server.services.gc_scheduler import _next_fire, validate_cron, run_gc_cron
from server.vault.db.changes import log_change
from server.vault.db.graph_sql import graph_add_edge, graph_upsert_entity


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


def test_tick_calls_gc_with_ledger_conn(vault_dir, db_conn, ledger_conn, monkeypatch):
    seen = []
    monkeypatch.setattr("server.services.gc_scheduler.gc",
                        lambda conn, vd, now=None: seen.append((conn, vd)) or 0)

    async def noop_sleep(_):  # 测试 seam：不真睡
        return None

    async def go():
        await run_gc_cron(ledger_conn, vault_dir, "0 3 * * *",
                          now_fn=lambda: datetime(2026, 12, 27, 2, 0, 0),
                          sleep_fn=noop_sleep, max_ticks=1)
    asyncio.run(go())
    assert len(seen) == 1
    assert seen[0][0] is ledger_conn  # F3：必须 ledger conn
    assert seen[0][1] == vault_dir


def test_tick_failure_continues(vault_dir, db_conn, ledger_conn, monkeypatch):
    calls = []

    def boom(conn, vd, now=None):
        calls.append(conn)
        raise RuntimeError("no such table: snapshots")  # 模拟接线错

    monkeypatch.setattr("server.services.gc_scheduler.gc", boom)

    async def noop_sleep(_):
        return None

    async def go():
        # 两 tick 都尝试、异常不外抛（环不杀）
        await run_gc_cron(ledger_conn, vault_dir, "0 3 * * *",
                          now_fn=lambda: datetime(2026, 12, 27, 2, 0, 0),
                          sleep_fn=noop_sleep, max_ticks=2)
    asyncio.run(go())
    assert len(calls) == 2


def test_invalid_cron_fail_fast_before_sleep(vault_dir, db_conn, ledger_conn):
    slept = []

    async def spy_sleep(d):
        slept.append(d)

    async def go():
        await run_gc_cron(ledger_conn, vault_dir, "bad cron", sleep_fn=spy_sleep)

    with pytest.raises(ValueError):
        asyncio.run(go())
    assert slept == []  # 校验在睡/tick 之前


# ── e2e 组合钉（跟进任务）：cron tick → 真 gc → 死链剥/守窗 ────────────────
#
# seam 三件套（now_fn/sleep_fn/max_ticks）驱动 run_gc_cron，但 tick 跑**真
# gc()**（不 monkeypatch）——本钉钉的是「cron 触发 → ledger_conn 接线 →
# change_log 过期查询 → liveness 预检 → 剥链/守窗」全链（Task 1 单测钉的是
# 环机制本身；gc() 语义的直钉在 test_deletion_rollback.py，此处不复刻）。
#
# F1 陷阱规避（spec 2026-12-27 §4.4）：setup 不走 apply_change/consume——
# 空边库上外部删除会当场剥链（假保护形态）；用 log_change 直插旧 ts 行。
# run_gc_cron 的 tick 调 gc() 不带 now（真实时钟），故行的 ts 必须对**真实
# now** 过期——不能仿 A 钉的 gc(now+31d) 未来时形态，要让行自己变旧。
# 库中含一条无关边：edges 表非空 = 真实 vault 形态（edge_count>0 走边分支
# → 目标无边命中 → 内容发现腿剥链，正是生产路径）。


def _mk_unrelated_edge(db_conn):
    """一条与 target 无关的边（edges 表非空，贴近真实 vault 形态）。"""
    a = graph_upsert_entity(db_conn, "notes/other-a.md", "doc")
    b = graph_upsert_entity(db_conn, "notes/other-b.md", "doc")
    graph_add_edge(db_conn, a, b, "wikilink")


def _run_one_tick(ledger_conn, vault_dir):
    """run_gc_cron 跑一个 tick 即回（seam：固定钟/noop 睡/单 tick）。"""
    async def noop_sleep(_):
        return None

    async def go():
        await run_gc_cron(ledger_conn, vault_dir, "0 3 * * *",
                          now_fn=lambda: datetime(2026, 12, 27, 2, 0, 0),
                          sleep_fn=noop_sleep, max_ticks=1)
    asyncio.run(go())


def test_gc_cron_e2e_expired_deadlink_stripped(vault_dir, db_conn, ledger_conn):
    """正向：过期删除行（31d，source=watchdog）→ cron tick 真 gc → referrer
    的 [[expired-target]] 被剥（断言形态循 A 钉
    test_deletion_rollback.py::test_gc_deadlink_expired_absent_target_strips）。"""
    ref = vault_dir / "notes" / "ref.md"
    ref.write_bytes(b"See [[expired-target]] for info.")  # Windows-safe
    _mk_unrelated_edge(db_conn)
    # expired-target 磁盘不存在（liveness 预检通过 → 进 target 集）；
    # log_change 的 action "deleted" 归一为 op='delete'（过期查询条件）。
    log_change(db_conn, "notes/expired-target.md", "deleted",
               source="watchdog", ts=time.time() - 31 * 86400)

    _run_one_tick(ledger_conn, vault_dir)

    assert b"[[expired-target]]" not in ref.read_bytes()


def test_gc_cron_e2e_within_retention_link_kept(vault_dir, db_conn, ledger_conn):
    """负向：窗内删除行（1d < DELETION_RETENTION_S=30d）→ 守窗不剥，链接保留。
    与正向钉互为牙口：同一形态只差 ts，断言相反——剥链逻辑「永剥/永不剥」
    任一退化都会有一例红。"""
    ref = vault_dir / "notes" / "ref.md"
    ref.write_bytes(b"See [[expired-target]] for info.")
    _mk_unrelated_edge(db_conn)
    log_change(db_conn, "notes/expired-target.md", "deleted",
               source="watchdog", ts=time.time() - 1 * 86400)

    _run_one_tick(ledger_conn, vault_dir)

    assert b"[[expired-target]]" in ref.read_bytes()
