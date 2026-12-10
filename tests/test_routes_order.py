"""Route-table order snapshot: the 59 routes' (methods, path) sequence,
the /static mount, and the no-duplicate invariant.

Starlette matches the FIRST fully-matching route in registration order
and silently shadows later duplicates (reviewer-measured), so order IS
behavior: within console, manage must precede the upload catchall and
docs/changes must precede get_doc; within memory, the {id} subpath
routes precede the detail route (convention since spec 2026-12-07 —
single-segment matching, so the detail route cannot shadow them). This
snapshot pins the whole table — a missing, moved, or duplicated route
turns it red.
"""
from __future__ import annotations

from fastapi.routing import APIRoute
from starlette.routing import Mount

from server.api import create_app  # noqa: F401  (api 面 import 存活证明；app fixture 来自 conftest)


# (methods, path) — in registration order (ROUTE_MODULES: console →
# notifications → sync → recall → egress → memory → agent → trash → home →
# settings → archive). 59 routes.
EXPECTED = (
    # console (12): manage ⪯ upload, changes ⪯ get_doc (both order-sensitive);
    # errata = 定向读面（spec 2026-12-04 §7，读路由簇末位、catchall 之前）。
    (("GET",), "/"),                                   # 1  index
    (("GET",), "/api/health"),                         # 2
    (("GET",), "/api/docs"),                           # 3  list (ETag/304)
    (("GET",), "/api/index-files"),                   # 4  index/ 清单（机器区树回显数据源，无 ETag）
    (("GET",), "/api/docs/changes"),                   # 5  ⪯ get_doc
    (("GET",), "/api/graph/backlinks"),                # 6
    (("GET",), "/api/graph/related"),                  # 7
    (("GET",), "/api/errata"),                         # 8  勘误定向读面（§7，path 必填）
    (("GET",), "/api/docs/{path:path}"),               # 9  get_doc (catchall)
    (("POST",), "/api/docs/manage"),                   # 10 ⪯ upload
    (("POST",), "/api/docs/{path:path}"),              # 11 upload (catchall)
    (("PUT",), "/api/docs/{path:path}"),               # 12 save_doc
    # notifications (2).
    (("GET",), "/api/notifications"),                  # 13
    (("POST",), "/api/notifications/read"),            # 14
    # sync (1).
    (("POST",), "/api/sync"),                          # 15
    # recall (5).
    (("POST",), "/api/ai/search"),                     # 16
    (("POST",), "/api/recall/click"),                   # 17 click ledger (fire-and-forget)
    (("GET",), "/api/tags"),                           # 18
    (("GET",), "/api/recall"),                         # 19
    (("GET",), "/api/recall/stats"),                   # 20
    # egress (2).
    (("GET",), "/api/egress"),                          # 21 ts DESC feed
    (("GET",), "/api/egress/status"),                   # 22 cloud set + last_ts
    # memory (14): {id} subpath routes precede the detail route
    # (convention — single-segment matching; no shadowing).
    (("GET",), "/api/memory/proposals"),               # 23 list
    (("POST",), "/api/memory/proposals/{id}/adopt"),      # 24
    (("POST",), "/api/memory/proposals/{id}/revive"),     # 25
    (("POST",), "/api/memory/proposals/{id}/reject"),     # 26
    (("POST",), "/api/memory/proposals/{id}/re-adopt"),   # 27 conflict 动作集 re-adopt（§3.6 Q5，重跑直改）
    (("GET",), "/api/memory/proposals/{id}/trail"),       # 28
    (("GET",), "/api/memory/proposals/{id}"),             # 29 detail
    (("POST",), "/api/memory/rollback"),                # 30
    (("GET",), "/api/memory/rollback-calls"),           # 31
    (("GET",), "/api/memory/reports"),                  # 32
    (("GET",), "/api/memory/reports/{relpath:path}"),   # 33
    (("GET",), "/api/memory/doc/{relpath:path}"),             # 34 (v2b② doc face, spec §6.4)
    (("POST",), "/api/memory/relatedness/{edge_id}/ignore"),  # 35 (v2b② D12/D15)
    (("GET",), "/api/memory/status"),                   # 36
    # agent (13): 运行脱离连接 T3 加 stream/stop/queue.remove（chat 纯投递后
    # 的订阅/停止/队列面，spec 2026-11-20 §6）。
    (("POST",), "/api/ai/chat"),                        # 37
    (("POST",), "/api/agent/chat"),                     # 38 纯投递 202
    (("GET",), "/api/agent/stream"),                    # 39 订阅 SSE
    (("POST",), "/api/agent/stop"),                     # 40
    (("POST",), "/api/agent/queue/remove"),             # 41
    (("POST",), "/api/agent/confirm"),                  # 42
    (("GET",), "/api/agent/settings"),                 # 43
    (("POST",), "/api/agent/settings"),                 # 44
    (("POST",), "/api/agent/new-session"),              # 45
    (("POST",), "/api/agent/feedback"),                 # 46 (lane B, same batch)
    (("GET",), "/api/agent/sessions"),                  # 47 list (会话管理 T2)
    (("GET",), "/api/agent/sessions/{sid}"),            # 48 detail
    (("DELETE",), "/api/agent/sessions/{sid}"),         # 49 delete
    # trash (2).
    (("GET",), "/api/trash"),                           # 50 list
    (("POST",), "/api/trash"),                          # 51 restore/purge/empty
    # home (2): 首页·管家日报（spec 2026-11-22-home-butler-landing）。
    (("GET",), "/api/home"),                            # 52 聚合
    (("POST",), "/api/home/summary"),                   # 53 按需一句话
    # settings (3): config.yaml 页面化编辑（spec 2026-11-22 §4）——GET 掩码回显 /
    # PUT 字段级写回，追加在域序末尾（home 之后，计划 Global Constraints）；
    # 56 = bgagent 提示词只读查看（alias→config 注册项解析，请求面零路径）。
    (("GET",), "/api/settings"),                        # 54 masked echo + _meta
    (("PUT",), "/api/settings"),                        # 55 校验即启动/热生效
    (("GET",), "/api/settings/bgagent/{alias}/prompt"), # 56 提示词只读查看
    # archive (3): 归档飞轮传送带（spec 2026-12-01 §3.3）——ROUTE_MODULES 末位
    # 追加，token 空 = 三端点恒 404（面不存在，路由本身仍在表上）。
    (("POST",), "/api/archive/plan"),                   # 57 权威分类（判定链 server 侧）
    (("POST",), "/api/archive/apply"),                  # 58 单写者锁内逐项写
    (("POST",), "/api/archive/heartbeat"),              # 59 新鲜度灯正源
)


def _table(app):
    return [
        (frozenset(r.methods), r.path)
        for r in app.router.routes
        if isinstance(r, APIRoute)
    ]


def test_route_order_snapshot(app):
    assert _table(app) == [(frozenset(m), p) for m, p in EXPECTED]
    mounts = [r for r in app.router.routes if isinstance(r, Mount)]
    assert [m.path for m in mounts] == ["/static"]


def test_no_duplicate_routes(app):
    seen = set()
    for methods, path in _table(app):
        for m in methods:
            assert (m, path) not in seen, f"duplicate {m} {path} (silent shadowing)"
            seen.add((m, path))