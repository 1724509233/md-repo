"""Web route package: one module per URL-prefix domain.

WebContext is the per-create_app shared state handed to every route
module's ``register()`` — config/handle fields only, no domain-private
objects. create_app exposes it at ``app.state.ctx`` (the test seam —
tests drive injected objects, never module globals).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..core.sync_lock import SyncLock


@dataclass
class SettingsDeps:
    """/api/settings 接线面（spec 2026-11-22 §4.3）。

    ``config_path`` 是 config.yaml 的唯一真相路径；``runtime`` 是可变槽——
    main() 先 create_app 后 build_runtime，槽在 build_runtime 完成后填充。
    runtime 为 duck-typed 属性集：``supervisor`` / ``notif_hook`` /
    ``root_logger`` / ``file_handler`` / ``privacy``。None = 未接线 → 503。
    测试 seam：deps 可全 mock。
    """

    config_path: Path
    runtime: object | None = None


@dataclass
class WebContext:
    """Per-app shared state for the route modules.

    ``db_conn`` is the index/file-ledger connection (``.sync/index.db``);
    ``ledger_conn`` is the authoritative-state connection (``.sync/ledger.db``)
    — the four tables with no rebuild source (proposals / proposal_transitions
    / snapshots / relatedness; 2026-10-31 ledger-file split, L4).

    ``bg_targets``: optional per-alias caps from the background-agent
    config (wired in main.py); only routes/memory reads it.
    """

    db_conn: object
    ledger_conn: object
    vault_dir: Path
    ai_config: object | None
    sync_lock: SyncLock
    bg_targets: dict[str, dict] | None = None
    # Privacy live view (spec 2026-11-18 §2.2/§2.5): the process-wide
    # PrivacyConfig shared from main.py; the web surface reads it ONLY for
    # display annotations (/api/docs privacy_dirs, save privacy_refs) — the
    # tree itself is never privacy-filtered. None = not configured/wired.
    privacy: object | None = None
    # 设置写面（spec 2026-11-22 §4.3）：None → /api/settings 503。
    settings: SettingsDeps | None = None
    # 热生效代际戳（spec §5.1）：设置路由保存成功后 ++；agent_cache 的
    # _get_agent 读侧比对（Task 6）——失效只在读侧发生，永不外清缓存。
    settings_gen: int = 0
    # 检索配置活引用（plan 2026-11-23 T8，spec §5 全局默认层）：main 启动值，
    # /api/settings 保存成功后换引用（同 notif 套路）；None = 未接线 → 路由用
    # SearchConfig() 缺省。
    search_cfg: object | None = None
    # TTS tee 配置活引用（spec 2026-11-29 §5）：main.py 装载 load_tts 结果，
    # routes/agent.py 装配点（RunHub 诞生处）读它决定是否 spawn。
    # None / enabled=false = 默认关（零任务零连接，与现状同形）。
    tts_tee: object | None = None
    # 归档飞轮 API 门（spec 2026-12-01 §3.3.1）：server.archive.api_token 的
    # 装载值；空 = /api/archive/* 三端点一律 404（面不存在）。常数时间比对在
    # routes/archive.py；先例防火墙（r4-P2-7）：不得援引为其他面加鉴权先例。
    archive_token: str = ""
    # confirm 队列读面（home 书房网格 2026-12-25）：agent 路由装配点注入
    # runhub.pending_confirms（绑定方法句柄）——可变槽（settings.runtime /
    # search_cfg 同套先例）；None = 未接线 → home C 区「确认」行恒空（无
    # RunHub 形态降级，不拖垮整页）。
    confirm_queue: object | None = None


from . import agent, archive, console, egress, home, memory, notifications, recall, settings, sync, trash

# Fixed order. Cross-domain URL prefixes do not overlap today, so this
# tuple is an explicit freeze, not a functional requirement; the
# order-sensitive registrations are within each module (see module docs).
# Pinned by tests/test_routes_order.py.
ROUTE_MODULES = (console, notifications, sync, recall, egress, memory, agent,
                 trash, home, settings, archive)


def register_all(app, ctx: WebContext) -> None:
    for mod in ROUTE_MODULES:
        mod.register(app, ctx)
