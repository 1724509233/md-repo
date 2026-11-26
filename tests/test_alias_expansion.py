"""展开选择层测试（spec 2026-11-25 §5.1/§5.1a/§5.3-2）。

单元面：expand_groups 成员并族（含 I3 血缘并族）、query_tokens families
扩展的 §5.1a 口径、families=() 字节等价。表达式/e2e 面在 Task 6 追加。
"""
from __future__ import annotations

from server.vault.fs.segmenter import tokenize_pairs
from server.vault.db.segments_sql import (
    expand_groups,
    query_token_groups,
    query_tokens,
)

FAMS = (frozenset({"丢链", "断链"}), frozenset({"swift", "swiftui"}))


# ── 分词血缘 ─────────────────────────────────────────────────────

def test_tokenize_pairs_provenance():
    tokens, pairs = tokenize_pairs("SwiftUI")
    assert tokens == ["swiftui", "swift", "ui"]
    assert pairs == [("swiftui", ["swift", "ui"])]
    # 无分解 ⇒ 无血缘（swiftui 全小写形不自证来自 SwiftUI）
    assert tokenize_pairs("swiftui")[1] == []


# ── expand_groups ────────────────────────────────────────────────

def test_expand_head_membership_and_fullform_merge():
    # I3（spec 字面：并入幸存部件组）：血缘全形 swiftui 所属族并入其部件组
    g = expand_groups(["swift", "ui"], [("swiftui", ["swift", "ui"])], FAMS)
    assert g[0] == ["swift", "swiftui"]
    assert g[1] == ["ui", "swift", "swiftui"]


def test_expand_no_family_singletons_order():
    assert expand_groups(["甲", "乙"], [], FAMS) == [["甲"], ["乙"]]


def test_expand_empty_families_all_singletons_even_with_pairs():
    assert expand_groups(["swift"], [("swiftui", ["swift", "ui"])], ()) == [["swift"]]


def test_expand_pair_fullform_without_family_survives():
    # 事故回归 2026-11-26：hex 密钥查询的部件命中血缘，但全形不属任何族——
    # term_fams.get(full, ()) 缺省是 tuple，旧实现 members |= 直接 TypeError
    g = expand_groups(["ded"], [("be2ded8bd49a49b88d687193d3712f7e", ["be", "ded"])], FAMS)
    assert g == [["ded"]]


# ── query_token_groups / query_tokens 口径 ───────────────────────

def test_query_token_groups_tier_selection_with_families():
    # strict T2：全形幸存、部件被消——血缘无需并组（全形已直指族）
    g = query_token_groups("SwiftUI", "strict", families=FAMS)
    assert g == [["swiftui", "swift"]]
    # near T3：反向互消消掉 swiftui（两部件幸存）——I3 血缘把族并回部件组
    g3 = query_token_groups("SwiftUI", "near", families=FAMS)
    assert g3 == [["swift", "swiftui"], ["ui", "swift", "swiftui"]]


def test_query_tokens_extension_empty_byte_identity():
    # families=() ⇒ 扁平视图必须逐字节回到「档位原语链」——与旧实现内联体
    # 同一函数同一判序（独立参照面；同函数自比无信息量，整枝审查 Minor 修正）
    q = "macStudio 设计 设计"
    from server.vault.db.segments_sql import _query_tokens, _select_t2, _select_t3
    assert query_tokens(q, "strict", families=()) == _select_t2(_query_tokens(q))
    for tier in ("near", "relaxed"):
        assert query_tokens(q, tier, families=()) == _select_t3(_query_tokens(q)), tier
    assert (query_tokens(q, "fuzzy", families=())
            == _select_t3(_query_tokens(q, keep_single_cjk=True)))
    for tier in ("strict", "near", "relaxed", "fuzzy"):
        assert query_tokens(q, tier, families=()) == query_tokens(q, tier), tier


def test_query_tokens_originals_then_deduped_members():
    out = query_tokens("丢链", "strict", families=FAMS)
    assert out[0] == "丢链" and set(out[1:]) == {"断链"}


def test_query_tokens_keeps_duplicate_originals():
    # §5.1a：现状不去重——重复原词必须原样保留（成员才去重）
    # （样本用双字词：单字 CJK 被分词过滤链拦下，不是本口径的观测面）
    out = query_tokens("设计 设计", "strict", families=())
    assert out == ["设计", "设计"]
    out2 = query_tokens("丢链 丢链", "strict", families=FAMS)
    assert out2[:2] == ["丢链", "丢链"] and out2[2:] == ["断链"]


# ── 四档表达式接入（Task 6）──────────────────────────────────────

import pytest

from server.vault.db import segments_sql
from server.vault.fs.aliases import load_alias_families
from server.vault.orchestration.indexer import index_segments


@pytest.fixture()
def captured_expr(monkeypatch):
    """拦截 _search_single_match，捕获四档构建出的 MATCH 表达式。"""
    seen: list[str] = []

    def fake(conn, expr, *a, **k):
        seen.append(expr)
        return []

    monkeypatch.setattr(segments_sql, "_search_single_match", fake)
    return seen


def test_strict_group_or_inside_and(db_conn, captured_expr):
    from server.vault.db.segments_sql import segments_search as _ss
    _ss(db_conn, "丢链 断链", recall="strict", families=FAMS)
    # 两 token 都命中族（同族）：AND 骨架 + 组内显式括号 OR
    assert captured_expr[0] == '("丢链" OR "断链") AND ("断链" OR "丢链")'


def test_near_single_group_is_member_or(db_conn, captured_expr):
    # S4：单组（单 token+族）= strict 组语义（成员顶层 OR）
    from server.vault.db.segments_sql import segments_search as _ss
    _ss(db_conn, "丢链", recall="near", families=FAMS)
    assert captured_expr[0] == '("丢链" OR "断链")'


def test_near_bare_token_rendering_byte_identity(db_conn, captured_expr):
    from server.vault.db.segments_sql import segments_search as _ss
    # §5.5 字节等价半边：main 的 near 档是裸 token（NEAR(t1 t2, N)）——
    # 空表四组形态必须逐字节回落到同一形态（引用渲染破字节等价，整枝审查 Major-1）
    fams = (frozenset({"kwaa"}), frozenset({"kwbb"}))
    _ss(db_conn, "kwaa kwbb", recall="near", families=fams)
    _ss(db_conn, "kwaa kwbb", recall="near")
    assert captured_expr[0] == captured_expr[1] == "NEAR(kwaa kwbb, 5)"


def test_near_combos_within_cap(db_conn, captured_expr):
    from server.vault.db.segments_sql import segments_search as _ss
    # 样本用不可分解纯字母词（kw00 类会被轨 1 自分解，稀释表达式断言）
    fams = (frozenset({"kwaa", "za"}), frozenset({"kwbb", "zb"}))
    _ss(db_conn, "kwaa kwbb", recall="near", families=fams)
    expr = captured_expr[0]
    assert expr.startswith("NEAR(kwaa kwbb, 5) OR NEAR(")
    assert expr.count("NEAR(") == 4  # 2×2 组合


def test_near_combo_cap_degrades_to_heads(db_conn, captured_expr, monkeypatch):
    from itertools import product as _real_product
    from server.vault.db import segments_sql as m
    from server.vault.db.segments_sql import segments_search as _ss
    calls = []
    monkeypatch.setattr(m, "product",
                        lambda *a, **k: calls.append(1) or _real_product(*a, **k))
    # 成员用单字母：避免与查询 token 的子串互消（ma ⊂ kwaa 类碰撞改变组形）
    fams = (
        frozenset({"kwaa"} | {chr(97 + i) for i in range(5)}),
        frozenset({"kwbb"} | {chr(107 + i) for i in range(5)}),
    )
    _ss(db_conn, "kwaa kwbb", recall="near", families=fams)
    # 6×6=36 > cap 32 ⇒ 降回 heads：表达式逐字节等于无展开形态
    assert captured_expr[0] == "NEAR(kwaa kwbb, 5)"
    assert not calls  # 超限时 product 根本不得被调用（乘法先判，不物化全积）


def test_near_combo_cap_never_materializes_oversized_product(db_conn, captured_expr,
                                                             monkeypatch):
    """整枝审查 Major-2：词表合法上限（10 成员）× 7 head = 10⁷ 元组不得物化。"""
    from itertools import product as _real_product
    from server.vault.db import segments_sql as m
    from server.vault.db.segments_sql import segments_search as _ss
    calls = []
    monkeypatch.setattr(m, "product",
                        lambda *a, **k: calls.append(1) or _real_product(*a, **k))
    heads = [f"kw{i}" for i in range(7)]
    fams = tuple(frozenset({h} | {f"m{i}{chr(97 + j)}" for j in range(9)})
                 for i, h in enumerate(heads))
    _ss(db_conn, " ".join(heads), recall="near", families=fams)
    assert not calls
    assert captured_expr[0] == "NEAR(" + " ".join(heads) + ", 5)"


def test_fuzzy_members_join_or(db_conn, captured_expr):
    from server.vault.db.segments_sql import segments_search as _ss
    _ss(db_conn, "丢链", recall="fuzzy", families=FAMS)
    assert captured_expr[0] == '-code : ("丢链" OR "断链")'


def test_fuzzy_decomposed_hex_query_survives_lineage_merge(db_conn, captured_expr):
    # 事故回归 2026-11-26（线上 search_docs 原参回放）：32 位 hex 密钥被分解成
    # 一堆部件，部件全命中血缘而全形不属任何族——旧实现血缘并族处
    # members |= term_fams.get(full, ()) 吃 tuple 缺省直接 TypeError 崩掉整轮 run。
    # 钉整条链（分词→T3 选词→血缘→并族→表达式装配）不再炸且走到 MATCH 装配位。
    from server.vault.db.segments_sql import segments_search as _ss
    _ss(db_conn, "be2ded8bd49a49b88d687193d3712f7e", recall="fuzzy", families=FAMS)
    assert captured_expr and captured_expr[0].startswith("-code : (")


# ── spec §8-6 退化形钉（relaxed/fuzzy 档补全，整枝审查 Minor）─────

def test_degenerate_form_relaxed_fuzzy_keep_fullform(tmp_path, db_conn, captured_expr):
    from server.vault.db.segments_sql import segments_search as _ss
    # fuzzy 档表达式钉：全形 ios 不得被消成裸 os（守卫在 T3，fuzzy 走同链）
    _ss(db_conn, "iOS os", recall="fuzzy")
    # 全形 ios 幸存成前缀（守卫在则此形态；无守卫塌成 '-code : (os*)'）
    assert captured_expr[0] == "-code : (ios* OR os*)"
    # relaxed 档结果面钉（relaxed 不走 _search_single_match，用可判别形态）：
    # 守卫在 ⇒ 选择为 {ios, os} 两组，仅含全形 ios 的文档以部分覆盖在列；
    # 守卫不在 ⇒ 选择塌成裸 {os}，该文档整体缺席——此钉即判别位。
    (tmp_path / "d.md").write_bytes("ios 内核调参\n".encode())
    index_segments(db_conn, tmp_path, "d.md")
    hits = _ss(db_conn, "iOS os", recall="relaxed")
    assert "d.md" in [h["path"] for h in hits]


# ── 真文件 e2e（装载面 + 检索面合流，strict 档跨词形命中）────────

def test_aliases_file_e2e_strict(tmp_path, db_conn):
    (tmp_path / "issue.md").write_bytes(
        "rename 之后出现断链与死链问题\n".encode())
    index_segments(db_conn, tmp_path, "issue.md")
    (tmp_path / "index").mkdir()
    (tmp_path / "index" / "aliases.md").write_bytes("- 丢链, 断链\n".encode())
    fams = load_alias_families(tmp_path)
    hits = segments_sql.segments_search(db_conn, "丢链",
                                        recall="strict", families=fams)
    assert [h["path"] for h in hits] == ["issue.md"]


# ── 路由 tokens 键（成员入高亮口径）──────────────────────────────

def test_route_tokens_include_family_members(client, vault_dir, db_conn):
    (vault_dir / "index").mkdir(exist_ok=True)
    (vault_dir / "index" / "aliases.md").write_bytes("- 丢链, 断链\n".encode())
    resp = client.post("/api/ai/search",
                       json={"query": "丢链", "recall": "strict", "top_k": 5})
    assert resp.status_code == 200
    tokens = resp.json()["tokens"]
    assert tokens[0] == "丢链" and "断链" in tokens
