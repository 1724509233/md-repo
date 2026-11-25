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


# ── query_token_groups / query_tokens 口径 ───────────────────────

def test_query_token_groups_tier_selection_with_families():
    # strict T2：全形幸存、部件被消——血缘无需并组（全形已直指族）
    g = query_token_groups("SwiftUI", "strict", families=FAMS)
    assert g == [["swiftui", "swift"]]
    # near T3：反向互消消掉 swiftui（两部件幸存）——I3 血缘把族并回部件组
    g3 = query_token_groups("SwiftUI", "near", families=FAMS)
    assert g3 == [["swift", "swiftui"], ["ui", "swift", "swiftui"]]


def test_query_tokens_extension_empty_byte_identity():
    q = "macStudio 设计 设计"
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
