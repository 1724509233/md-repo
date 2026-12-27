"""GC 接线钉（gc-off-write-path Task 2）：config 默认/显式 + 启动扫描 + stop 收尾。

仓库约定：无 pytest-asyncio 模式——异步场景经 asyncio.run() 在同步测试内
执行（同 tests/test_runtime.py 头注模式）；build_runtime 直测循该文件既有
setup（NotificationsConfig(daily_cap=20) 显式传，Bus 为 loop-bound）。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from server.config import NotificationsConfig
from server.config.core import load_server_config
from server.core import events


def _write_cfg(tmp_path: Path, body: str) -> str:
    p = tmp_path / "config.yaml"
    p.write_bytes(body.encode("utf-8"))  # Windows-safe
    return str(p)


def test_config_default_gc_cron(tmp_path):
    cfg = load_server_config(_write_cfg(
        tmp_path, "server:\n  host: localhost\n  port: 9888\n  vault_dir: .\n"))
    assert cfg.gc_cron == "0 3 * * *"  # Review Focus #4：缺 maintenance 段有默认


def test_config_explicit_gc_cron(tmp_path):
    cfg = load_server_config(_write_cfg(
        tmp_path,
        "server:\n  host: localhost\n  port: 9888\n  vault_dir: .\n"
        "maintenance:\n  gc_cron: \"*/30 * * * *\"\n"))
    assert cfg.gc_cron == "*/30 * * * *"


def test_runtime_stop_cancels_gc_task():
    from server.main import Runtime
    cancelled = []

    class FakeTask:
        def cancel(self):
            cancelled.append(True)

    class FakeWatcher:
        def stop(self):
            pass

    rt = Runtime(FakeWatcher(), lambda p: None, lambda p: None,
                 lambda o, n: None, lambda p: None, [],
                 supervisor=None, notif_hook=None, gc_task=FakeTask())
    rt.stop()
    assert cancelled == [True]  # Review Focus #3：stop 收尾 gc_task


def test_runtime_stop_cancels_gc_task_before_supervisor_early_return():
    """Review Focus #3 生产形态：supervisor 恒非空（stop 走早返回支），
    gc_task 的 cancel 必须在早返回之前——漏这步 = task 泄漏。"""
    from server.main import Runtime
    cancelled = []
    shut_down = []

    class FakeTask:
        def cancel(self):
            cancelled.append(True)

    class FakeSupervisor:
        def shutdown(self):
            shut_down.append(True)

    class FakeWatcher:
        def stop(self):
            pass

    rt = Runtime(FakeWatcher(), lambda p: None, lambda p: None,
                 lambda o, n: None, lambda p: None, [],
                 supervisor=FakeSupervisor(), notif_hook=None,
                 gc_task=FakeTask())
    rt.stop()
    assert cancelled == [True]  # 早返回支也 cancel
    assert shut_down == [True]


def test_build_runtime_startup_gc_uses_ledger_conn(vault_dir, db_conn,
                                                   ledger_conn, monkeypatch):
    """启动扫描跑 gc(ledger_conn)（F3 conn 选型）；cron task 被创建且 stop 收尾。"""
    from server.main import build_runtime
    gc_calls = []
    monkeypatch.setattr("server.main.gc",
                        lambda conn, vd, now=None: gc_calls.append(conn) or 0)

    async def go():
        return await build_runtime(vault_dir, db_conn, ledger_conn, [],
                                   NotificationsConfig(daily_cap=20),
                                   gc_cron="0 3 * * *")

    rt = asyncio.run(go())
    try:
        assert gc_calls and gc_calls[0] is ledger_conn  # 启动扫描传 ledger_conn
        assert rt.gc_task is not None                   # cron task 被创建
    finally:
        rt.stop()  # 收尾 cron task（也验证 stop 不炸）
        events.set_bus(None)


def test_build_runtime_invalid_cron_fail_fast(vault_dir, db_conn, ledger_conn):
    """Review Focus #2：非法 gc_cron 在 build_runtime 函数体首行抛 ValueError
    （fail-fast，任何 bus/reconcile/observe 副作用之前，服务不带病启动）。"""
    from server.main import build_runtime

    async def go():
        await build_runtime(vault_dir, db_conn, ledger_conn, [],
                            NotificationsConfig(daily_cap=20),
                            gc_cron="bad cron")

    with pytest.raises(ValueError):
        asyncio.run(go())
