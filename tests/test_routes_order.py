"""Route-table order snapshot: the 57 routes' (methods, path) sequence,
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
# settings → archive). 57 routes.
EXPECTED = (
    # console (11): manage ⪯ upload, changes ⪯ get_doc (both order-sensitive).
    (("GET",), "/"),                                   # 1  index
    (("GET",), "/api/health"),                         # 2
    (("GET",), "/api/docs"),                           # 3  list (ETag/304)
    (("GET",), "/api/index-files"),                   # 4  index/ 清单（机器区树回显数据源，无 ETag）
    (("GET",), "/api/docs/changes"),                   # 5  ⪯ get_doc
    (("GET",), "/api/graph/backlinks"),                # 6
    (("GET",), "/api/graph/related"),                  # 7
    (("GET",), "/api/docs/{path:path}"),               # 8  get_doc (catchall)
    (("POST",), "/api/docs/manage"),                   # 9  ⪯ upload
    (("POST",), "/api/docs/{path:path}"),              # 10 upload (catchall)
    (("PUT",), "/api/docs/{path:path}"),               # 11 save_doc
    # notifications (2).
    (("GET",), "/api/notifications"),                  # 12
    (("POST",), "/api/notifications/read"),            # 13
    # sync (1).
    (("POST",), "/api/sync"),                          # 14
    # recall (5).
    (("POST",), "/api/ai/search"),                     # 15
    (("POST",), "/api/recall/click"),                   # 16 click ledger (fire-and-forget)
    (("GET",), "/api/tags"),                           # 17
    (("GET",), "/api/recall"),                         # 18
    (("GET",), "/api/recall/stats"),                   # 19
    # egress (2).
    (("GET",), "/api/egress"),                          # 20 ts DESC feed
    (("GET",), "/api/egress/status"),                   # 21 cloud set + last_ts
    # memory (13): {id} subpath routes precede the detail route
    # (convention — single-segment matching; no shadowing).
    (("GET",), "/api/memory/proposals"),               # 22 list
    (("POST",), "/api/memory/proposals/{id}/adopt"),      # 23
    (("POST",), "/api/memory/proposals/{id}/revive"),     # 24
    (("POST",), "/api/memory/proposals/{id}/reject"),     # 25
    (("GET",), "/api/memory/proposals/{id}/trail"),       # 26
    (("GET",), "/api/memory/proposals/{id}"),             # 27 detail
    (("POST",), "/api/memory/rollback"),                # 28
    (("GET",), "/api/memory/rollback-calls"),           # 29
    (("GET",), "/api/memory/reports"),                  # 30
    (("GET",), "/api/memory/reports/{relpath:path}"),   # 31
    (("GET",), "/api/memory/doc/{relpath:path}"),             # 32 (v2b② doc face, spec §6.4)
    (("POST",), "/api/memory/relatedness/{edge_id}/ignore"),  # 33 (v2b② D12/D15)
    (("GET",), "/api/memory/status"),                   # 34
    # agent (13): 运行脱离连接 T3 加 stream/stop/queue.remove（chat 纯投递后
    # 的订阅/停止/队列面，spec 2026-11-20 §6）。
    (("POST",), "/api/ai/chat"),                        # 35
    (("POST",), "/api/agent/chat"),                     # 36 纯投递 202
    (("GET",), "/api/agent/stream"),                    # 37 订阅 SSE
    (("POST",), "/api/agent/stop"),                     # 38
    (("POST",), "/api/agent/queue/remove"),             # 39
    (("POST",), "/api/agent/confirm"),                  # 40
    (("GET",), "/api/agent/settings"),                 # 41
    (("POST",), "/api/agent/settings"),                 # 42
    (("POST",), "/api/agent/new-session"),              # 43
    (("POST",), "/api/agent/feedback"),                 # 44 (lane B, same batch)
    (("GET",), "/api/agent/sessions"),                  # 45 list (会话管理 T2)
    (("GET",), "/api/agent/sessions/{sid}"),            # 46 detail
    (("DELETE",), "/api/agent/sessions/{sid}"),         # 47 delete
    # trash (2).
    (("GET",), "/api/trash"),                           # 48 list
    (("POST",), "/api/trash"),                          # 49 restore/purge/empty
    # home (2): 首页·管家日报（spec 2026-11-22-home-butler-landing）。
    (("GET",), "/api/home"),                            # 50 聚合
    (("POST",), "/api/home/summary"),                   # 51 按需一句话
    # settings (3): config.yaml 页面化编辑（spec 2026-11-22 §4）——GET 掩码回显 /
    # PUT 字段级写回，追加在域序末尾（home 之后，计划 Global Constraints）；
    # 54 = bgagent 提示词只读查看（alias→config 注册项解析，请求面零路径）。
    (("GET",), "/api/settings"),                        # 52 masked echo + _meta
    (("PUT",), "/api/settings"),                        # 53 校验即启动/热生效
    (("GET",), "/api/settings/bgagent/{alias}/prompt"), # 54 提示词只读查看
    # archive (3): 归档飞轮传送带（spec 2026-12-01 §3.3）——ROUTE_MODULES 末位
    # 追加，token 空 = 三端点恒 404（面不存在，路由本身仍在表上）。
    (("POST",), "/api/archive/plan"),                   # 55 权威分类（判定链 server 侧）
    (("POST",), "/api/archive/apply"),                  # 56 单写者锁内逐项写
    (("POST",), "/api/archive/heartbeat"),              # 57 新鲜度灯正源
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