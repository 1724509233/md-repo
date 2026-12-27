"""GC cron 调度模块钉（gc-off-write-path Task 1）。

仓库约定：无 pytest-asyncio 模式——异步场景经 asyncio.run() 在同步测试内
执行（同 tests/test_runtime.py 头注模式）。
"""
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
