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
