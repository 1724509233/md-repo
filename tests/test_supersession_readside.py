# tests/test_supersession_readside.py
"""Supersession 读面共享 helper 钉（spec 2026-12-04 §3 链读时派生 / §5 消费面）。

Task 4：三通道（search_docs / read_doc / MCP）唯一 import 源——链推导
（三闭合/环/深度上限）、回显措辞、稳定降档、invalidated 过滤。Task 5-9 续追。
"""
import re
import time
from pathlib import Path

import pytest

from server.agent.tools.read_doc import ReadDocTool
from server.agent.tools.search_docs import SearchDocsTool
from server.agent.tools.tool import ToolContext
from server.vault.db.errata_sql import upsert_errata
from server.vault.db.file_index import upsert_file
from server.vault.db.recall import v3_exposure_ledger
from server.vault.db.supersession_sql import insert_edge, set_invalidated
from server.vault.fs.link_parser import _clear_wikilink_cache
from server.vault.orchestration.indexer import index_segments
from server.vault.orchestration.supersession import (
    PathState,
    demote_results,
    echo_line,
    filter_invalidated,
    invalidated_on_disk,
    resolve_chain,
    supersession_extract_file,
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


def test_chain_display_carries_no_errata_count(db_conn, vault_dir):
    # T13 退役钉（链回显 = 路径 + 取代标记的契约面）：旧节点勘误行在 →
    # display 仍纯路径，无「（携带 N 条已确权勘误）」计数标记（计数随勘误卡
    # 退役，spec 2026-12-09 直改退役批 §3.4-8；三通道回显同源同形态）。
    _w(vault_dir, "old.md", "# Old\n")
    _w(vault_dir, "new.md", "# New\n")
    _edge(db_conn, "old.md", "new.md", "2026-12-01")
    upsert_errata(db_conn, "old.md", "## A", "index/errata/c1.md", "2026-12-08")
    r = resolve_chain(db_conn, vault_dir, "old.md")
    assert r["status"] == "ok"
    assert r["display"] == "old.md → new.md（现行）"
    assert "携带" not in r["display"] and "勘误" not in r["display"]
    assert r["current"] == ["new.md"]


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


# ── search_docs 接线（agent 面；Task 5，spec §5 消费面）──────────────────

def _result_order(out: str) -> list[str]:
    """``<result>`` 呈现序（开标签 path 顺序；``<results`` 总标签不匹配——
    后接 ``s`` 而非空格）。"""
    return re.findall(r'<result path="([^"]+)"', out)


def _result_block(out: str, path: str) -> str:
    start = out.index(f'<result path="{path}"')
    return out[start:out.index("</result>", start)]


def _doc(db_conn, vault_dir, rel: str, content: str, *, files_row: bool = False) -> None:
    """夹具：写盘（二进制）→[files 行]→ 取代抽取 → FTS 索引。

    files_row 必须先于抽取：invalidated 标记是 files 行上的 UPDATE
    （无行 → no-op 不建占位行，而 ``supersession_states`` 信索引面）。
    """
    fp = vault_dir / rel
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(content.encode("utf-8"))
    if files_row:
        upsert_file(db_conn, rel, "h", 1.0)
    supersession_extract_file(db_conn, vault_dir, rel)
    index_segments(db_conn, vault_dir, rel)


def _superseded_pair(db_conn, vault_dir) -> None:
    """old.md（被取代，高分）+ new.md（继承人，低分）夹具。

    old 短且词频高 → 原始 bm25 序 old 先；降档后必须翻转为 new 先
    （score 属性同钉——证明降档真重排而非天然序）。new.md 先落盘：
    old 的 ``superseded_by: [[new.md]]`` 抽取要解析到它。
    4 篇不命中填充文档抬 corpus N——2 文档语料 bm25 idf 趋零，
    score 全舍成 0.00，钉不住分差。
    """
    for i in range(4):
        _doc(db_conn, vault_dir, f"filler{i}.md",
             f"# Filler {i}\n\nUnrelated notes about gardening and cooking "
             f"routines.\n")
    _doc(db_conn, vault_dir, "new.md",
         "# Quantum drift guide\n\n"
         "This document is deliberately long and discusses quantum flux at "
         "length with many additional unrelated words so that its term "
         "frequency stays low.\n")
    _doc(db_conn, vault_dir, "old.md",
         '---\nsuperseded_by: ["[[new.md]]"]\nsupersession_on: 2026-12-01\n---\n'
         "# Quantum flux\n\nquantum flux calibration quantum flux\n")


def test_search_demotes_superseded_and_echoes(db_conn, vault_dir):
    _superseded_pair(db_conn, vault_dir)
    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"query": "quantum flux"}, ctx)

    # 降档不剔除：两者都还在
    assert set(_result_order(out)) == {"old.md", "new.md"}
    # 原始分 old 高（score 属性），最终序 new 先——降档真重排
    scores = dict(re.findall(r'<result path="([^"]+)" score="([\d.]+)"', out))
    assert float(scores["old.md"]) > float(scores["new.md"])
    assert _result_order(out) == ["new.md", "old.md"]
    # <supersession> = 被取代 <result> 的首子元素（先于任何 <segment>）
    block = _result_block(out, "old.md")
    body = [ln for ln in block.splitlines() if ln.strip()][1:]  # [0] = <result 开标签
    assert body[0].lstrip().startswith("<supersession>")
    # 措辞逐字来自 helper（echo_line + resolve_chain display），勿手拼
    assert "已被 new.md 取代（2026-12-01）｜链：old.md → new.md（现行）" in block
    # 未被取代的结果无 <supersession>
    assert "<supersession>" not in _result_block(out, "new.md")


def test_search_include_superseded_false_filters(db_conn, vault_dir):
    _superseded_pair(db_conn, vault_dir)
    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"query": "quantum flux", "include_superseded": False}, ctx)
    assert _result_order(out) == ["new.md"]
    assert "old.md" not in out
    assert "<supersession>" not in out


def test_search_excludes_invalidated_unless_flag(db_conn, vault_dir):
    _doc(db_conn, vault_dir, "live.md",
         "# Live note\n\nquantum flux stable calibration\n")
    _doc(db_conn, vault_dir, "dead.md",
         "---\ninvalidated_at: 2026-12-01\n---\n"
         "# Dead note\n\nquantum flux dead calibration quantum flux\n",
         files_row=True)
    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    # 默认：invalidated 工具层硬过滤（红线 4 正解——不靠提示词）
    out = tool.call({"query": "quantum flux"}, ctx)
    assert _result_order(out) == ["live.md"]
    assert "dead.md" not in out
    # include_invalidated=True：显式召回
    out2 = tool.call({"query": "quantum flux", "include_invalidated": True}, ctx)
    assert set(_result_order(out2)) == {"live.md", "dead.md"}


def test_search_all_filtered_returns_no_match(db_conn, vault_dir):
    # 唯一命中文档 invalidated → 过滤后全空 → no-match 文案（helper 契约：
    # 过滤后为空由调用方走文案）+ meta 归零
    _doc(db_conn, vault_dir, "dead.md",
         "---\ninvalidated_at: 2026-12-01\n---\n# Dead\n\nquantum flux dead\n",
         files_row=True)
    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"query": "quantum flux"}, ctx)
    assert out == SearchDocsTool.search_no_match("quantum flux")
    assert ctx.last_meta == {"count": 0, "paths": []}


def test_invalidated_filter_shrinks_not_refills(db_conn, vault_dir):
    # Review Focus #5：top_k=3 取回 3 条剔 1 → 结果 2 条，不补采。
    # 4 篇命中：hot（invalidated、最高分——必在 top 3）+ a/b/c（c 最弱）。
    # 取 [hot, a, b] → 剔 hot → [a, b]；补采实现会把 c 捞回凑 3。
    _doc(db_conn, vault_dir, "hot.md",
         "---\ninvalidated_at: 2026-12-01\n---\nquantum flux quantum flux\n",
         files_row=True)
    _doc(db_conn, vault_dir, "a.md", "# A\n\nquantum flux calibration notes\n")
    _doc(db_conn, vault_dir, "b.md",
         "# B\n\nquantum flux calibration notes twice quantum flux\n")
    _doc(db_conn, vault_dir, "c.md",
         "# C\n\n" + ("long tail filler words about quantum flux that go on "
                      "and on " * 8) + "\n")
    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"query": "quantum flux", "top_k": 3}, ctx)
    order = _result_order(out)
    assert len(order) == 2          # 缩水到 2，不补采回 3
    assert "hot.md" not in out      # invalidated 被剔
    assert "c.md" not in out        # 第 4 名未被补捞
    assert set(order) == {"a.md", "b.md"}


def test_search_meta_paths_follow_final_order(db_conn, vault_dir):
    # ctx.last_meta["paths"] = 最终呈现序（降档后），非原始 score 序
    _superseded_pair(db_conn, vault_dir)
    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"query": "quantum flux"}, ctx)
    assert ctx.last_meta["paths"] == ["new.md", "old.md"]
    assert ctx.last_meta["paths"] == _result_order(out)
    assert ctx.last_meta["count"] == 2


# ── read_doc 接线（agent 面；Task 6，spec §5 消费面）────────────────────

_SUPERSEDED_ECHO = "[已被 new.md 取代（2026-12-01）] 链：old.md → new.md（现行）"


def test_read_doc_superseded_notice_exact(db_conn, vault_dir):
    # 取代回显：File 头行后插 "[已被 X 取代（日期）] 链：{display}"、<content> 前，
    # content 照旧（取代不剔除——裁决④）。new.md 先落盘（old 的解析目标）。
    _doc(db_conn, vault_dir, "new.md", "# New\n\nfresh content\n")
    _doc(db_conn, vault_dir, "old.md",
         '---\nsuperseded_by: ["[[new.md]]"]\nsupersession_on: 2026-12-01\n---\n'
         "# Old\n\nlegacy content line\n")
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"path": "old.md"}, ctx)
    lines = out.splitlines()
    assert lines[0].startswith("File: old.md (")
    # 措辞逐字来自 helper（echo_line + resolve_chain display），勿手拼
    assert lines[1] == _SUPERSEDED_ECHO
    assert lines[2] == "<content>"
    # 全文照旧返回（编号行，含 frontmatter）
    assert "1: ---" in out
    assert "legacy content line" in out
    # ctx.last_meta 不动（paths 语义不变）
    assert ctx.last_meta["paths"] == ["old.md"]
    # 部分读分支（limit → 非 full 返回路径）同插
    out2 = tool.call({"path": "old.md", "limit": 2}, ctx)
    lines2 = out2.splitlines()
    assert lines2[0].startswith("File: old.md (lines 1-2 of 7)")
    assert lines2[1] == _SUPERSEDED_ECHO
    assert lines2[2] == "<content>"


def test_read_doc_clean_doc_no_notice(db_conn, vault_dir):
    # 干净文档（无取代声明、无 invalidated）→ 无回显行插入
    _doc(db_conn, vault_dir, "plain.md", "# Plain\n\nbody text\n")
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"path": "plain.md"}, ctx)
    lines = out.splitlines()
    assert lines[0].startswith("File: plain.md (")
    assert lines[1] == "<content>"          # 头行后直接 <content>
    assert "已被" not in out and "已标记失效" not in out


def test_read_doc_invalidated_error_exact(db_conn, vault_dir):
    # 默认排除：错误文案逐字（spec §5 agent 面硬过滤——红线 4 工具层正解）
    _doc(db_conn, vault_dir, "dead.md",
         "---\ninvalidated_at: 2026-12-01\n---\n# Dead\n\nbody text\n",
         files_row=True)
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"path": "dead.md"}, ctx)
    assert out == ("Error: document marked invalidated — excluded by default "
                   "on the agent surface. Pass include_invalidated=true to "
                   "read it explicitly.")


def test_read_doc_invalidated_with_flag_reads_with_notice(db_conn, vault_dir):
    # include_invalidated=True：显式读取 + "[已标记失效（invalidated_at）]" 头行
    _doc(db_conn, vault_dir, "dead.md",
         "---\ninvalidated_at: 2026-12-01\n---\n# Dead\n\nbody text\n",
         files_row=True)
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"path": "dead.md", "include_invalidated": True}, ctx)
    lines = out.splitlines()
    assert lines[0].startswith("File: dead.md (")
    assert lines[1] == "[已标记失效（invalidated_at）]"
    assert lines[2] == "<content>"
    assert "body text" in out


def test_read_doc_files_row_absent_disk_fallback(db_conn, vault_dir):
    # 前线 fallback 钉：files 无行（索引未播种）但盘上 frontmatter 携
    # invalidated_at → 仍默认排除（读面不信缓存；单路径面双路径裁决）
    _w(vault_dir, "unindexed.md",
       "---\ninvalidated_at: 2026-12-01\n---\n# X\n")
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"path": "unindexed.md"}, ctx)
    assert out == ("Error: document marked invalidated — excluded by default "
                   "on the agent surface. Pass include_invalidated=true to "
                   "read it explicitly.")


# ── MCP 同源接线（spec §5「MCP 同源生效」；Task 7）────────────────────────
# 直调模块级 _mcp_search/_mcp_read（conn 经 db_conn 夹具注册的模块句柄）；
# 同源钉 = 与 agent 面同输入比同降档序/同回显 + 文案唯一构建源逐字比对。

def _supersession_line(out: str, path: str) -> str:
    """``<result>`` 块内 ``<supersession>`` 行（首子元素位）——两面逐字比对用。"""
    block = _result_block(out, path)
    body = [ln for ln in block.splitlines() if ln.strip()][1:]  # [0] = <result 开标签
    ss = [ln for ln in body if ln.strip().startswith("<supersession>")]
    assert len(ss) == 1, f"{path}: expected exactly one <supersession> line"
    return ss[0]


def test_mcp_search_same_demotion_and_echo(db_conn, vault_dir):
    from server.mcp_server import _mcp_search

    # 同源钉（spec §5「MCP 同源生效」——禁止通道各写一份）：与 agent 面
    # 同输入 → 同降档序 + 同 <supersession> 子元素（首子元素、措辞逐字一致）。
    _superseded_pair(db_conn, vault_dir)
    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    agent_out = tool.call({"query": "quantum flux"}, ctx)
    mcp_out = _mcp_search(vault_dir, "quantum flux")

    # 同降档序：被取代者沉底、组内 score 原序（old 原始分高——真重排非天然序）
    assert _result_order(agent_out) == ["new.md", "old.md"]
    assert _result_order(mcp_out) == _result_order(agent_out)
    scores = dict(re.findall(r'<result path="([^"]+)" score="([\d.]+)"', mcp_out))
    assert float(scores["old.md"]) > float(scores["new.md"])
    # 同 <supersession>：被取代 <result> 的首子元素，两面逐字一致
    mcp_block = _result_block(mcp_out, "old.md")
    mcp_body = [ln for ln in mcp_block.splitlines() if ln.strip()][1:]
    assert mcp_body[0].lstrip().startswith("<supersession>")   # 首子元素位
    agent_ss = _supersession_line(agent_out, "old.md")
    mcp_ss = _supersession_line(mcp_out, "old.md")
    assert mcp_ss == agent_ss
    # 措辞逐字来自 helper（echo_line + resolve_chain display），勿手拼
    assert "已被 new.md 取代（2026-12-01）｜链：old.md → new.md（现行）" in mcp_ss
    # 未被取代的结果无 <supersession>（两面一致）
    assert "<supersession>" not in _result_block(mcp_out, "new.md")


def test_mcp_search_invalidated_excluded(db_conn, vault_dir):
    from server.mcp_server import _mcp_search

    # invalidated 硬过滤两面同口径（红线 4 工具层正解——不靠提示词）：
    # 默认剔除；include_invalidated=True 显式召回。
    _doc(db_conn, vault_dir, "live.md",
         "# Live note\n\nquantum flux stable calibration\n")
    _doc(db_conn, vault_dir, "dead.md",
         "---\ninvalidated_at: 2026-12-01\n---\n"
         "# Dead note\n\nquantum flux dead calibration quantum flux\n",
         files_row=True)
    out = _mcp_search(vault_dir, "quantum flux")
    assert _result_order(out) == ["live.md"]
    assert "dead.md" not in out
    out2 = _mcp_search(vault_dir, "quantum flux", include_invalidated=True)
    assert set(_result_order(out2)) == {"live.md", "dead.md"}


def test_mcp_search_include_superseded_false_excludes(db_conn, vault_dir):
    from server.mcp_server import _mcp_search

    # include_superseded=False 剔除被取代者（agent 面同形态）。
    _superseded_pair(db_conn, vault_dir)
    out = _mcp_search(vault_dir, "quantum flux", include_superseded=False)
    assert _result_order(out) == ["new.md"]
    assert "old.md" not in out
    assert "<supersession>" not in out


def test_mcp_search_all_filtered_returns_no_match(db_conn, vault_dir):
    from server.mcp_server import _mcp_search

    # 空检查单点（T5 评审裁定序的严格超集——放两道过滤之后）：唯一命中
    # 文档 invalidated → 默认过滤后全空 → no-match 文案，
    # 杜绝 <results count="0"> 退化形态。
    _doc(db_conn, vault_dir, "dead.md",
         "---\ninvalidated_at: 2026-12-01\n---\n# Dead\n\nquantum flux dead\n",
         files_row=True)
    out = _mcp_search(vault_dir, "quantum flux")
    assert out == SearchDocsTool.search_no_match("quantum flux")
    assert "<results" not in out


def test_mcp_read_invalidated_excluded_and_flag_reads(db_conn, vault_dir):
    from server.mcp_server import _mcp_read

    # 排除文案与 T6 逐字一致（ReadDocTool.invalidated_excluded——消息唯一
    # 构建源，防文案漂移）；flag 读取 → 显式读取 + 失效通知行（T6 同构）；
    # files 无行 → 盘上法源 fallback（读面不信缓存，T6 钉同构）。
    _doc(db_conn, vault_dir, "dead.md",
         "---\ninvalidated_at: 2026-12-01\n---\n# Dead\n\nbody text\n",
         files_row=True)
    out = _mcp_read(vault_dir, "dead.md")
    assert out == ReadDocTool.invalidated_excluded()
    assert out == ("Error: document marked invalidated — excluded by default "
                   "on the agent surface. Pass include_invalidated=true to "
                   "read it explicitly.")
    # include_invalidated=True：显式读取 + "[已标记失效（invalidated_at）]" 通知行
    out2 = _mcp_read(vault_dir, "dead.md", include_invalidated=True)
    lines = out2.splitlines()
    assert lines[0].startswith("File: dead.md (")
    assert lines[1] == "[已标记失效（invalidated_at）]"
    assert "body text" in out2
    # 盘上法源 fallback：files 无行（索引未播种）但 frontmatter 携 invalidated_at
    _w(vault_dir, "unindexed.md",
       "---\ninvalidated_at: 2026-12-01\n---\n# X\n")
    assert _mcp_read(vault_dir, "unindexed.md") == ReadDocTool.invalidated_excluded()


def test_mcp_read_superseded_notice(db_conn, vault_dir):
    from server.mcp_server import _mcp_read

    # 取代回显行与 T6 同构："[echo_line] 链：{display}" 插 File 头行后
    # （措辞逐字来自 helper，勿手拼）；content 照旧（取代不剔除——裁决④）。
    # new.md 先落盘（old 的解析目标）。
    _doc(db_conn, vault_dir, "new.md", "# New\n\nfresh content\n")
    _doc(db_conn, vault_dir, "old.md",
         '---\nsuperseded_by: ["[[new.md]]"]\nsupersession_on: 2026-12-01\n---\n'
         "# Old\n\nlegacy content line\n")
    out = _mcp_read(vault_dir, "old.md")
    lines = out.splitlines()
    assert lines[0].startswith("File: old.md (")
    assert lines[1] == _SUPERSEDED_ECHO
    assert "legacy content line" in out
    # 干净文档：无回显行插入，既有形态不变（File 头行 + content）
    _doc(db_conn, vault_dir, "plain.md", "# Plain\n\nbody text\n")
    out2 = _mcp_read(vault_dir, "plain.md")
    lines2 = out2.splitlines()
    assert lines2[0].startswith("File: plain.md (")
    assert "已被" not in out2 and "已标记失效" not in out2


# ── 曝光账宇宙第⑥条（spec §5；Task 8）──────────────────────────────────
# §5 联动修正版：invalidated 文档从曝光账宇宙除名（五条过滤器之后第⑥条），
# 取代文档**不**除名——两条钉各一（不对称是故意的）。

_DAY = 86400.0


def _hit(db_conn, path: str, traffic: str, ts: float) -> None:
    db_conn.execute(
        "INSERT INTO recall_log (ts, source, query, path, score, recall, "
        "traffic) VALUES (?, 'web', 'q', ?, 0.5, 'strict', ?)",
        (ts, path, traffic),
    )


def test_universe_excludes_invalidated(db_conn, vault_dir):
    # 老 mtime + invalidated=1 → 宇宙第⑥条除名；四口径全消失
    # （universe_total/rows/never_total/dirs），曝光史也不得漏回判冷视图。
    now = time.time()
    old = now - 100 * _DAY
    upsert_file(db_conn, "notes/live.md", "0" * 64, old)
    upsert_file(db_conn, "notes/dead.md", "0" * 64, old)
    set_invalidated(db_conn, "notes/dead.md", True)
    # 对照组：窗内 human 命中 → 非 never、recent（zero_in_window 不计）。
    _hit(db_conn, "notes/live.md", "human", now - 10 * _DAY)
    # dead.md 携 synthetic 曝光史（不置 last_ts）——若未除名必以 never 行
    # 进四口径；syn 计数同步不得泄漏。
    _hit(db_conn, "notes/dead.md", "synthetic", now - 5 * _DAY)

    out = v3_exposure_ledger(db_conn, vault_dir, (), days=30, limit=50)
    assert out["universe_total"] == 1
    assert [r["path"] for r in out["rows"]] == ["notes/live.md"]
    assert out["never_total"] == 0
    assert out["dirs"] == [{"dir": "notes", "zero_in_window": 0,
                            "never": 0}]


def test_universe_superseded_doc_still_counted(db_conn, vault_dir):
    # §5 不对称钉：取代文档**不**除名——agent 面没排除（降档不剔除）、两端
    # 都在，正常计账无怪形态；除名只认 invalidated 标记。有取代边、无
    # invalidated_at（files.invalidated=0）→ 宇宙内照常计账。
    now = time.time()
    old = now - 100 * _DAY
    upsert_file(db_conn, "old.md", "0" * 64, old)
    upsert_file(db_conn, "new.md", "0" * 64, old)
    _edge(db_conn, "old.md", "new.md", "2026-12-01")
    # old.md 携窗内 human 命中 → 非 never 正常计账；new.md never。
    _hit(db_conn, "old.md", "human", now - 10 * _DAY)

    out = v3_exposure_ledger(db_conn, vault_dir, (), days=30, limit=50)
    assert out["universe_total"] == 2
    assert {r["path"] for r in out["rows"]} == {"old.md", "new.md"}
    by_path = {r["path"]: r for r in out["rows"]}
    assert by_path["old.md"]["h"] == 1
    assert by_path["old.md"]["last_ts"] == pytest.approx(now - 10 * _DAY)
    assert out["never_total"] == 1  # new.md 从未命中
    # 根目录文件折进 ""——取代对 dirs 口径同样零扰动
    assert {"dir": "", "zero_in_window": 1, "never": 1} in out["dirs"]


# ── 文档交付物（spec §8「哨兵」行 + 「文档交付物」行；Task 9）──────────────
# 静态钉：断言 prompt / GLOSSARY 内容在案（措辞承重语义见各文件本体）。

_REPO_ROOT = Path(__file__).resolve().parents[1]


def test_sentinel_prompt_supersession_exit_and_invalidated_universe():
    text = (_REPO_ROOT / "server" / "prompts" / "sentinel.md").read_text(
        encoding="utf-8")
    assert "invalidated" in text                      # 宇宙排除名单
    assert "取代候选" in text and "frontmatter" in text  # 结案出口


def test_glossary_supersession_edge_entry():
    text = (_REPO_ROOT / "GLOSSARY.md").read_text(encoding="utf-8")
    assert "**取代边**" in text