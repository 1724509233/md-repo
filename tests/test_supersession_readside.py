# tests/test_supersession_readside.py
"""Supersession 读面共享 helper 钉（spec 2026-12-04 §3 链读时派生 / §5 消费面）。

Task 4：三通道（search_docs / read_doc / MCP）唯一 import 源——链推导
（三闭合/环/深度上限）、回显措辞、稳定降档、invalidated 过滤。Task 5-9 续追。
"""
import pytest

from server.vault.db.file_index import upsert_file
from server.vault.db.supersession_sql import insert_edge, set_invalidated
from server.vault.fs.link_parser import _clear_wikilink_cache
from server.vault.orchestration.supersession import (
    PathState,
    demote_results,
    echo_line,
    filter_invalidated,
    invalidated_on_disk,
    resolve_chain,
    supersession_states,
)


@pytest.fixture(autouse=True)
def _wikilink_cache_clean():
    """wikilink 缓存是模块级 rglob 结果缓存（跨测试不同 tmp vault 同名文件
    会互染）——读面法源重读走 ``_resolve_wikilink``，逐测试前后清。"""
    _clear_wikilink_cache()
    yield
    _clear_wikilink_cache()


def _w(vault, rel, text): (vault / rel).write_bytes(text.encode("utf-8"))


def _edge(conn, source, target, date=None):
    insert_edge(conn, source, target, date)


# ── 链推导（spec §3：沿边走到无出边节点=现行权威；三闭合）──────────────

def test_chain_linear_marks_current(db_conn, vault_dir):
    for name in ("a.md", "b.md", "c.md"):
        _w(vault_dir, name, "# T\n")
    _edge(db_conn, "a.md", "b.md", "2026-12-01")
    _edge(db_conn, "b.md", "c.md", "2026-12-02")
    r = resolve_chain(db_conn, vault_dir, "a.md")
    assert r["status"] == "ok"
    assert r["display"] == "a.md → b.md → c.md（现行）"
    assert r["current"] == ["c.md"]


def test_branch_order_from_frontmatter_not_rowid(db_conn, vault_dir):
    # 法源序钉：old.md 书写 superseded_by [z, y]，表插入序 y 先 z 后（反序）——
    # 表不承诺序，display 分支序必须重读法源 = z ｜ y，不得读行序
    _w(vault_dir, "old.md",
       '---\nsuperseded_by: ["[[z.md]]", "[[y.md]]"]\n'
       "supersession_on: 2026-12-01\n---\n# O\n")
    _w(vault_dir, "y.md", "# Y\n")
    _w(vault_dir, "z.md", "# Z\n")
    _edge(db_conn, "old.md", "y.md")
    _edge(db_conn, "old.md", "z.md")
    r = resolve_chain(db_conn, vault_dir, "old.md")
    assert r["status"] == "ok"
    assert r["display"] == "old.md → z.md（现行） ｜ old.md → y.md（现行）"
    assert r["current"] == ["z.md", "y.md"]


def test_chain_endpoint_invalidated(db_conn, vault_dir):
    # 三闭合①：终点 invalidated → 不把死文档标成现行
    _w(vault_dir, "a.md", "# A\n")
    _w(vault_dir, "b.md", "# B\n")
    _edge(db_conn, "a.md", "b.md")
    upsert_file(db_conn, "b.md", "h", 1.0)
    set_invalidated(db_conn, "b.md", True)
    r = resolve_chain(db_conn, vault_dir, "a.md")
    assert r["status"] == "ok"
    # spec §3 逐字「无现行权威（末端已失效）」（控制器裁定 2026-12-08）
    assert r["display"] == "a.md → b.md：无现行权威（末端已失效）"
    assert r["current"] == []


def test_chain_endpoint_invalidated_disk_fallback(db_conn, vault_dir):
    # files 无行 → 盘上法源重读 invalidated_at（读面不信缓存）
    _w(vault_dir, "a.md", "# A\n")
    _w(vault_dir, "b.md", "---\ninvalidated_at: 2026-12-01\n---\n# B\n")
    _edge(db_conn, "a.md", "b.md")
    r = resolve_chain(db_conn, vault_dir, "a.md")
    assert r["display"] == "a.md → b.md：无现行权威（末端已失效）"
    assert r["current"] == []


def test_chain_endpoint_deleted(db_conn, vault_dir):
    # 三闭合③（D18）：端点盘上不存在 → 边留表、可见标注、分支止于死端点
    _w(vault_dir, "a.md", "# A\n")
    _edge(db_conn, "a.md", "ghost.md")   # ghost.md 从未落盘
    r = resolve_chain(db_conn, vault_dir, "a.md")
    assert r["status"] == "ok"
    assert r["display"] == "a.md → ghost.md（后继已删除）"
    assert r["current"] == []


def test_chain_cycle(db_conn, vault_dir):
    # 环检测：成环回显逐字措辞，可见失败不静默
    _w(vault_dir, "a.md", "# A\n")
    _w(vault_dir, "b.md", "# B\n")
    _edge(db_conn, "a.md", "b.md")
    _edge(db_conn, "b.md", "a.md")
    r = resolve_chain(db_conn, vault_dir, "a.md")
    assert r["status"] == "cycle"
    assert r["display"] == "取代链成环（声明错误）"
    assert r["current"] == []
    # 自环同样是环
    _w(vault_dir, "s.md", "# S\n")
    _edge(db_conn, "s.md", "s.md")
    r2 = resolve_chain(db_conn, vault_dir, "s.md")
    assert r2["status"] == "cycle"
    assert r2["display"] == "取代链成环（声明错误）"


def test_chain_depth_cap(db_conn, vault_dir):
    # 深度上限 10（节点数含起点）：11 节点链 → depth_cap + 截断标记
    names = [f"n{i}.md" for i in range(11)]
    for name in names:
        _w(vault_dir, name, "# N\n")
    for i in range(10):
        _edge(db_conn, names[i], names[i + 1])
    r = resolve_chain(db_conn, vault_dir, "n0.md")
    assert r["status"] == "depth_cap"
    assert "n9.md" in r["display"]          # 第 10 节点仍在 trail
    assert "n10.md" not in r["display"]     # 第 11 节点未行走
    assert "已截断" in r["display"]         # 截断标记
    assert r["current"] == []
    # 边界钉：10 节点链恰在限内 → ok（上限是 10 不是 9）
    m = [f"m{i}.md" for i in range(10)]
    for name in m:
        _w(vault_dir, name, "# M\n")
    for i in range(9):
        _edge(db_conn, m[i], m[i + 1])
    r2 = resolve_chain(db_conn, vault_dir, "m0.md")
    assert r2["status"] == "ok"
    assert r2["current"] == ["m9.md"]


def test_chain_diamond_convergence_dedups_current(db_conn, vault_dir):
    # 分叉收敛于同一终点：环检测按分支祖先集（收敛非环），current 去重
    for name in ("a.md", "b.md", "c.md", "d.md"):
        _w(vault_dir, name, "# N\n")
    _edge(db_conn, "a.md", "b.md")
    _edge(db_conn, "a.md", "c.md")
    _edge(db_conn, "b.md", "d.md")
    _edge(db_conn, "c.md", "d.md")
    r = resolve_chain(db_conn, vault_dir, "a.md")
    assert r["status"] == "ok"
    assert r["current"] == ["d.md"]
    assert "b.md" in r["display"] and "c.md" in r["display"]


# ── 批量状态面（search/曝光账消费）───────────────────────────────────

def test_supersession_states_batch(db_conn, vault_dir):
    _w(vault_dir, "a.md", "# A\n")
    _w(vault_dir, "b.md", "# B\n")
    _w(vault_dir, "c.md", "# C\n")
    _edge(db_conn, "a.md", "b.md", "2026-12-01")
    _edge(db_conn, "b.md", "c.md", None)
    upsert_file(db_conn, "b.md", "h", 1.0)
    set_invalidated(db_conn, "b.md", True)
    states = supersession_states(db_conn, vault_dir, ["a.md", "b.md", "c.md"])
    assert states["a.md"].superseded is True
    assert states["a.md"].successors == [("b.md", "2026-12-01")]
    assert states["a.md"].invalidated is False
    assert states["b.md"].superseded is True
    assert states["b.md"].invalidated is True
    # c.md files 无行 → invalidated fail-open False（注记在 docstring）
    assert states["c.md"].invalidated is False
    assert states["c.md"].superseded is False
    assert states["c.md"].successors == []


def test_supersession_states_successor_order_from_frontmatter(db_conn, vault_dir):
    # 多继承回显序 = 法源序：states 的 successors 按 frontmatter 书写序
    _w(vault_dir, "old.md",
       '---\nsuperseded_by: ["[[z.md]]", "[[y.md]]"]\n---\n# O\n')
    _w(vault_dir, "y.md", "# Y\n")
    _w(vault_dir, "z.md", "# Z\n")
    _edge(db_conn, "old.md", "y.md")
    _edge(db_conn, "old.md", "z.md")
    states = supersession_states(db_conn, vault_dir, ["old.md"])
    assert [t for t, _ in states["old.md"].successors] == ["z.md", "y.md"]


# ── 盘上前线 fallback（read_doc/MCP read 单路径面）────────────────────

def test_invalidated_on_disk(db_conn, vault_dir):
    _w(vault_dir, "x.md", "# X\n")
    assert invalidated_on_disk(vault_dir, "x.md") is False
    _w(vault_dir, "y.md", "---\ninvalidated_at: 2026-12-01\n---\n# Y\n")
    assert invalidated_on_disk(vault_dir, "y.md") is True
    assert invalidated_on_disk(vault_dir, "missing.md") is False


# ── 回显措辞（spec §5 逐字；Global Constraints 照抄）──────────────────

def test_echo_line_date_unknown():
    st = PathState(superseded=True, successors=[("x.md", None)],
                   invalidated=False)
    assert echo_line(st) == "已被 x.md 取代（日期未知）"
    # 有日期形态
    st2 = PathState(superseded=True, successors=[("x.md", "2026-12-08")],
                    invalidated=False)
    assert echo_line(st2) == "已被 x.md 取代（2026-12-08）"
    # 多继承形态：每继承人带日期，NULL 降格日期未知
    st3 = PathState(superseded=True,
                    successors=[("x.md", "2026-12-08"), ("y.md", None)],
                    invalidated=False)
    assert echo_line(st3) == "已被 x.md（2026-12-08）、y.md（日期未知）取代"
    # 无继承人 → 空串（未被取代，无可回显）
    assert echo_line(PathState(superseded=False, successors=[],
                               invalidated=False)) == ""


# ── 稳定降档 / invalidated 过滤 ──────────────────────────────────────

def _st(superseded=False, invalidated=False):
    return PathState(superseded=superseded,
                     successors=[("s.md", None)] if superseded else [],
                     invalidated=invalidated)


def test_demote_results_stable():
    results = [
        {"path": "a.md", "score": 1.0},
        {"path": "b.md", "score": 0.9},
        {"path": "c.md", "score": 0.8},
        {"path": "d.md", "score": 0.7},
    ]
    states = {"a.md": _st(True), "b.md": _st(),
              "c.md": _st(True), "d.md": _st()}
    out = demote_results(results, states)
    # 被取代者沉底，组内 score 原序不变（derived never outrank 同哲学）
    assert [r["path"] for r in out] == ["b.md", "d.md", "a.md", "c.md"]
    # 路径不在 states → fail-open 保留（视为未被取代）
    out2 = demote_results([{"path": "zz.md", "score": 0.5},
                           {"path": "a.md", "score": 0.4}],
                          {"a.md": _st(True)})
    assert [r["path"] for r in out2] == ["zz.md", "a.md"]
    # 输入不被变异
    assert [r["path"] for r in results] == ["a.md", "b.md", "c.md", "d.md"]


def test_filter_invalidated():
    results = [{"path": "a.md"}, {"path": "b.md"}, {"path": "c.md"}]
    states = {"a.md": _st(), "b.md": _st(invalidated=True), "c.md": _st()}
    out = filter_invalidated(results, states, include=False)
    assert [r["path"] for r in out] == ["a.md", "c.md"]
    # include=True → 原样返回
    kept = filter_invalidated(results, states, include=True)
    assert [r["path"] for r in kept] == ["a.md", "b.md", "c.md"]
    # 路径不在 states → fail-open 保留（过滤后为空由调用方走 no-match 文案）
    out2 = filter_invalidated([{"path": "zz.md"}], {}, include=False)
    assert [r["path"] for r in out2] == ["zz.md"]