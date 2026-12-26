"""get_related_docs direction/types filter pins (user 裁决 2026-12-23 = 方向+类型).

Semantics pinned here:
- direction: "in" = 谁引用我 (backlinks) / "out" = 我引用谁 / None = 现状双向混合。
- types: comma-separated subset of wikilink/tag/related/relatedness; None = 混合。
- 机器层 (relatedness) 是无序对: direction 筛选对它不适用（照常返回）；
  types="relatedness" 即选中机器层（无独立 layer 参数）。
- 验收钉: 双向链接 A↔B 时，B 在 A 的 in 与 out 两个筛选下都出现（入边路正确性）。
- 默认 None = 现状输出逐字节不变（等价钉 + 既有回归网）。
- 两层格式化单一源（format_two_layer，agent 工具 + MCP handler 共用）。
- MCP validate_tool_call 参数字典登记新参数且保序（path → direction → types）。
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from server.agent import ToolContext, execute_tool
from server.agent.tools.get_related_docs import (
    GetRelatedDocsArgs,
    GetRelatedDocsTool,
    parse_related_filters,
)
from server.core.privacy import PrivacyConfig
from server.vault.db import relatedness as rel
from server.vault.db.graph_sql import (
    graph_add_edge,
    graph_get_related,
    graph_get_related_with_machine,
    graph_upsert_entity,
)
from server.vault.orchestration.indexer import graph_extract_file


def _write(vault: Path, relpath: str, content: str = "# doc\n") -> None:
    """Binary write (Windows-safe hash convention per AGENTS.md gotcha)."""
    fp = vault / relpath
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(content.encode("utf-8"))


def _mk_edge(conn, src: str, dst: str, etype: str = "wikilink") -> None:
    a = graph_upsert_entity(conn, src, "doc")
    b = graph_upsert_entity(conn, dst, "doc")
    graph_add_edge(conn, a, b, etype)


def _mk_tag_edge(conn, doc: str, tag: str) -> None:
    a = graph_upsert_entity(conn, doc, "doc")
    t = graph_upsert_entity(conn, tag, "tag")
    graph_add_edge(conn, a, t, "tag")


def _pcfg(tmp_path: Path, dirs_yaml: str) -> PrivacyConfig:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"server:\n  host: localhost\nprivacy:\n  dirs: {dirs_yaml}\n",
                   encoding="utf-8")
    return PrivacyConfig(cfg)


def _paths(rows) -> list[str]:
    return [r["path"] for r in rows]


# ── direction: in / out ──────────────────────────────────────────────────

def test_direction_in_returns_backlinks_only(vault_dir, db_conn, ledger_conn):
    """b→a（入边）+ a→c（出边）：in(a) 只有 b；out(a) 只有 c；None 双向混合。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _write(vault_dir, "notes/c.md")
    _mk_edge(db_conn, "notes/b.md", "notes/a.md")
    _mk_edge(db_conn, "notes/a.md", "notes/c.md")

    kw = dict(hops=1)
    assert _paths(graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md", direction="in", **kw)) == ["notes/b.md"]
    assert _paths(graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md", direction="out", **kw)) == ["notes/c.md"]
    assert set(_paths(graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md", **kw))) == {"notes/b.md", "notes/c.md"}


def test_direction_mutual_link_boundary_present_in_both(vault_dir, db_conn, ledger_conn):
    """验收钉（入边路正确性）：A↔B 双向链接——B 在 in 与 out 两个筛选下都出现。
    后置过滤混合行会丢此情形（_record 每 path 只留一条、方向丢弃），故走查询面。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _mk_edge(db_conn, "notes/a.md", "notes/b.md")
    _mk_edge(db_conn, "notes/b.md", "notes/a.md")

    inn = graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md", direction="in")
    out = graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md", direction="out")
    assert _paths(inn) == ["notes/b.md"]
    assert _paths(out) == ["notes/b.md"]

    # 工具面同钉（格式化串里双侧都在）。
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn)
    out_in = GetRelatedDocsTool().call({"path": "notes/a.md", "direction": "in"}, ctx)
    out_out = GetRelatedDocsTool().call({"path": "notes/a.md", "direction": "out"}, ctx)
    assert "notes/b.md" in out_in and "notes/b.md" in out_out


def test_direction_in_excludes_tag_only_neighbours(vault_dir, db_conn, ledger_conn):
    """tag 中介是前沿文档的出向行为：co-tagged 文档不引用查询文档 →
    in 不含它；out 含它（经查询文档自己的 tag）。None 混合含它。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _mk_tag_edge(db_conn, "notes/a.md", "proj")
    _mk_tag_edge(db_conn, "notes/b.md", "proj")

    assert graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md", direction="in") == []
    assert _paths(graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md", direction="out")) == ["notes/b.md"]
    assert _paths(graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md")) == ["notes/b.md"]


def test_direction_in_privacy_backlink_excluded(vault_dir, db_conn, ledger_conn, tmp_path):
    """隐私名单下的入边 referrer 同样被剔除（privacy skip 覆盖 in 路）。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "日记/secret.md")
    _mk_edge(db_conn, "日记/secret.md", "notes/a.md")

    ctx = ToolContext(vault_dir=vault_dir, privacy=_pcfg(tmp_path, "[日记]"),
                      db_conn=db_conn, ledger_conn=ledger_conn)
    out = GetRelatedDocsTool().call(
        {"path": "notes/a.md", "direction": "in"}, ctx)
    assert "日记/secret.md" not in out
    assert "No related documents" in out  # 唯一入边被剔 → 空态文案


def test_empty_msg_filter_aware(vault_dir, db_conn, ledger_conn):
    """空态文案过滤感知（vault 管家实测瑕疵 #1，2026-12-26 备案）：
    wikilink-only 文档上 types=relatedness 空 → 不得声称全文无链（报过滤
    条件 + 指路去过滤）；direction 过滤空同款；无过滤真空态保持原文案。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _write(vault_dir, "notes/c.md")
    _mk_edge(db_conn, "notes/a.md", "notes/b.md")  # a 仅一条 out 边（wikilink）
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn)
    # types 过滤空：报条件、不谎称全文无链
    out = GetRelatedDocsTool().call({"path": "notes/a.md", "types": "relatedness"}, ctx)
    assert "No related documents" in out
    assert "under the filter" in out and "relatedness" in out
    assert "no [[wikilinks]] or #tags" not in out
    # direction 过滤空：同款感知
    out4 = GetRelatedDocsTool().call({"path": "notes/c.md", "direction": "in"}, ctx)
    assert "under the filter" in out4 and "direction: in" in out4
    assert "no [[wikilinks]] or #tags" not in out4
    # 无过滤真空态：原文案不变（防过度改写）
    out3 = GetRelatedDocsTool().call({"path": "notes/c.md"}, ctx)
    assert "no [[wikilinks]] or #tags" in out3


def test_graph_get_related_unknown_direction_raises(db_conn):
    """查询面防御钉：未知 direction 值 raise（工具面先校验，图面不静默吞）。"""
    with pytest.raises(ValueError):
        graph_get_related(db_conn, "notes/a.md", direction="sideways")


# ── types filter ─────────────────────────────────────────────────────────

def test_types_filter_user_layer(vault_dir, db_conn, ledger_conn):
    """a→b wikilink + a→c related：types 子集精确筛选用户层。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _write(vault_dir, "notes/c.md")
    _mk_edge(db_conn, "notes/a.md", "notes/b.md", "wikilink")
    _mk_edge(db_conn, "notes/a.md", "notes/c.md", "related")

    assert _paths(graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md",
        types=frozenset({"wikilink"}))) == ["notes/b.md"]
    assert _paths(graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md",
        types=frozenset({"related"}))) == ["notes/c.md"]
    assert set(_paths(graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md",
        types=frozenset({"wikilink", "related"})))) == {"notes/b.md", "notes/c.md"}


def test_types_relatedness_selects_machine_layer(vault_dir, db_conn, ledger_conn):
    """types="relatedness" = 机器层（无独立 layer 参数的裁决落点）。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _write(vault_dir, "notes/m.md")
    _mk_edge(db_conn, "notes/a.md", "notes/b.md", "wikilink")
    rel.upsert_edge(ledger_conn, "notes/a.md", "notes/m.md", "topic", "t")

    rows = graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md",
        types=frozenset({"relatedness"}))
    assert _paths(rows) == ["notes/m.md"]
    assert rows[0]["layer"] == "machine"

    rows = graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md",
        types=frozenset({"wikilink"}))
    assert _paths(rows) == ["notes/b.md"]


def test_direction_machine_layer_unordered_always_returned(vault_dir, db_conn, ledger_conn):
    """机器 relatedness 是无序对：direction 筛选不适用——照常返回。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _write(vault_dir, "notes/m.md")
    _mk_edge(db_conn, "notes/a.md", "notes/b.md", "wikilink")
    rel.upsert_edge(ledger_conn, "notes/a.md", "notes/m.md", "topic", "t")

    # in：用户层无入边（a→b 是出边），机器层照常。
    inn = graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md", direction="in")
    assert _paths(inn) == ["notes/m.md"]
    assert inn[0]["layer"] == "machine"
    # out：用户层 a→b + 机器层。
    out = graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md", direction="out")
    assert set(_paths(out)) == {"notes/b.md", "notes/m.md"}


def test_d20_drain_survives_direction_filter(vault_dir, db_conn, ledger_conn):
    """D20 × direction 边界钉：机器边 A↔B 已被用户层 out 边（A→B）adopted
    （drained）——direction="in" 下 B 不得以机器建议身份复活（机器层文案
    声称 "not yet in the document"，而内容已带该链接）；dedup 对 FULL 用户
    层生效，与显示方向无关。types="relatedness" 同钉。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _mk_edge(db_conn, "notes/a.md", "notes/b.md", "wikilink")
    rel.upsert_edge(ledger_conn, "notes/a.md", "notes/b.md", "topic", "t")

    # 基线：B 恰一次、用户层（既有 D20 行为）。
    base = graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md")
    assert _paths(base) == ["notes/b.md"] and base[0]["layer"] == "user"

    # direction="in"：用户层 in 为空，机器层 B 仍 drained → 全空。
    assert graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md",
        direction="in") == []
    # types="relatedness"：B 的机器行同样 drained → 全空。
    assert graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md",
        types=frozenset({"relatedness"})) == []
    # direction="out"：用户层 B 在（机器层 drained 不重复）。
    out = graph_get_related_with_machine(
        db_conn, ledger_conn, vault_dir, "notes/a.md", direction="out")
    assert _paths(out) == ["notes/b.md"]


# ── 默认零破坏 + 参数清洗 ────────────────────────────────────────────────

def test_default_and_explicit_none_byte_identical(vault_dir, db_conn, ledger_conn):
    """默认（无参数）与显式 None/none/空串 输出逐字节一致（现状零破坏）。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _write(vault_dir, "notes/m.md")
    _mk_edge(db_conn, "notes/a.md", "notes/b.md", "wikilink")
    rel.upsert_edge(ledger_conn, "notes/a.md", "notes/m.md", "topic", "t")

    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn)
    base = GetRelatedDocsTool().call({"path": "notes/a.md"}, ctx)
    assert base == "Related documents for notes/a.md:\n" \
                   "Your links:\n" \
                   "  notes/b.md (via wikilink, score 0.80)\n" \
                   "Machine suggestions (via relatedness — agent-discovered, " \
                   "not yet in the document):\n" \
                   "  notes/m.md (basis: topic)"
    for explicit in ({"direction": None, "types": None},
                     {"direction": "none", "types": "none"},
                     {"direction": "", "types": ""}):
        args = {"path": "notes/a.md", **explicit}
        assert GetRelatedDocsTool().call(args, ctx) == base


def test_invalid_direction_error_lists_legal_values(vault_dir, db_conn, ledger_conn):
    _write(vault_dir, "notes/a.md")
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn)
    out = GetRelatedDocsTool().call({"path": "notes/a.md", "direction": "sideways"}, ctx)
    assert out.startswith("Error: invalid direction")
    assert "in" in out and "out" in out


def test_invalid_types_error_lists_legal_values(vault_dir, db_conn, ledger_conn):
    _write(vault_dir, "notes/a.md")
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn)
    out = GetRelatedDocsTool().call({"path": "notes/a.md", "types": "bogus"}, ctx)
    assert out.startswith("Error: invalid type")
    for legal in ("wikilink", "tag", "related", "relatedness"):
        assert legal in out


def test_parse_related_filters_unit():
    """共享解析函数（两面唯一源）：清洗 + 校验 + 合法值文案。"""
    assert parse_related_filters(None, None) == (None, None, None)
    assert parse_related_filters("none", "") == (None, None, None)
    assert parse_related_filters("OUT", None)[2] is not None  # 大小写敏感（惯例）
    d, t, err = parse_related_filters("out", "wikilink, tag")
    assert (d, t, err) == ("out", frozenset({"wikilink", "tag"}), None)
    assert parse_related_filters("out", "wikilink,,tag")[2] is not None  # 空项 = 非法
    err = parse_related_filters("bogus", None)[2]
    assert err is not None and "in" in err and "out" in err


def test_args_model_registers_new_fields():
    """L1 模型登记：新字段可选、默认 None（既有调用零破坏）。"""
    a = GetRelatedDocsArgs(path="notes/a.md")
    assert a.direction is None and a.types is None
    b = GetRelatedDocsArgs(path="notes/a.md", direction="in", types="wikilink")
    assert b.direction == "in" and b.types == "wikilink"


# ── last_meta 契约（spec 2026-11-13 §5.2 D9）─────────────────────────────

def test_meta_paths_follow_filter(vault_dir, db_conn, ledger_conn):
    """meta.count/paths = 过滤后实际呈现行（citation grounding 不破）。"""
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _write(vault_dir, "notes/c.md")
    _write(vault_dir, "notes/m.md")
    _mk_edge(db_conn, "notes/a.md", "notes/b.md", "wikilink")
    _mk_edge(db_conn, "notes/a.md", "notes/c.md", "related")
    rel.upsert_edge(ledger_conn, "notes/a.md", "notes/m.md", "topic", "t")

    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn)
    GetRelatedDocsTool().call(
        {"path": "notes/a.md", "types": "wikilink,relatedness"}, ctx)
    assert ctx.last_meta == {"count": 2,
                             "paths": ["notes/b.md", "notes/m.md"]}
    # 过滤后全空 → 空态 meta（与 no-links 分支同契约）。
    ctx2 = ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn)
    out = GetRelatedDocsTool().call({"path": "notes/a.md", "types": "tag"}, ctx2)
    assert ctx2.last_meta == {"count": 0, "paths": []}
    assert "No related documents" in out


# ── 端到端（注册表面 execute_tool）───────────────────────────────────────

def test_execute_tool_direction_in_end_to_end(vault_dir, db_conn, ledger_conn):
    _write(vault_dir, "notes/a.md")
    _write(vault_dir, "notes/b.md")
    _write(vault_dir, "notes/c.md")
    _mk_edge(db_conn, "notes/b.md", "notes/a.md")
    _mk_edge(db_conn, "notes/a.md", "notes/c.md")

    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn)
    out = execute_tool("get_related_docs",
                       {"path": "notes/a.md", "direction": "in"}, ctx)
    assert "notes/b.md" in out and "notes/c.md" not in out


# ── 接线钉：MCP validate 登记保序 + 格式化单一源 ─────────────────────────

def test_mcp_validate_dict_registers_filters_in_order():
    """MCP handler 的 validate_tool_call 参数字典登记 direction/types 且保序
    （path → direction → types）；既有「先 validate 后查询」钉不回归。"""
    import server.mcp_server as m

    src = inspect.getsource(m.main)
    start = src.index("async def get_related_docs")
    body = src[start:src.index("@mcp.tool()", start)]
    assert '"path": path' in body
    assert '"direction": direction' in body
    assert '"types": types' in body
    assert (body.index('"path": path') < body.index('"direction": direction')
            < body.index('"types": types'))
    # 既有接线钉语义保持：validate 在查询之前。
    assert body.index('validate_tool_call("get_related_docs"') < \
        body.index("results = graph_get_related_with_machine(")


def test_two_layer_format_single_source():
    """两层格式化单一源：MCP handler 与 agent _execute 都走 format_two_layer，
    "Your links:" 字面量只存在于共享函数一处（防漂移）。"""
    import server.agent.tools.get_related_docs as mod
    import server.mcp_server as m

    # 字面量在模块源码里恰好一处（format_two_layer 内）。
    assert inspect.getsource(mod).count("Your links:") == 1

    src = inspect.getsource(m.main)
    start = src.index("async def get_related_docs")
    body = src[start:src.index("@mcp.tool()", start)]
    assert "format_two_layer" in body       # MCP 面走共享格式化
    assert "Your links:" not in body        # 本地副本退役

    tool_src = inspect.getsource(GetRelatedDocsTool._execute)
    assert "format_two_layer" in tool_src
    assert "Your links:" not in tool_src


# ── console doc face 守恒（additive 字段不影响同函数消费方）──────────────

def test_doc_face_unaffected_by_new_params(client, vault_dir, db_conn, ledger_conn):
    """doc face 不传新参数 → 输出形态不变（links/suggestions 两段、字段齐全）。"""
    _write(vault_dir, "notes/a.md", "# A\n\nSee [[b]].\n")
    _write(vault_dir, "notes/b.md")
    _write(vault_dir, "notes/c.md")
    graph_extract_file(db_conn, vault_dir, "notes/a.md")
    eid = rel.upsert_edge(ledger_conn, "notes/a.md", "notes/c.md", "topic", "t")

    resp = client.get("/api/memory/doc/notes/a.md")
    assert resp.status_code == 200
    data = resp.json()
    assert data["path"] == "notes/a.md"
    assert [r["path"] for r in data["links"]] == ["notes/b.md"]
    assert [r["layer"] for r in data["links"]] == ["user"]
    assert [r["path"] for r in data["suggestions"]] == ["notes/c.md"]
    assert data["suggestions"][0]["layer"] == "machine"
    assert data["suggestions"][0]["edge_id"] == eid
    assert data["suggestions"][0]["basis"] == "topic"