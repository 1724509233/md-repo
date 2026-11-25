"""别名族表解析（spec 2026-11-25 §4.1）。

六条规则全部钉死：格式行/成员归一/去重与上下限/族数上限/永不抛/CRLF+BOM。
warn 文案必含原始行 + 各成员归一产物（I5——「规则 2 违规」与「分词盲区」
两种病必须可分辨，否则热更回路里用户只见「加了行还是不中」）。
"""
from __future__ import annotations

import logging

import pytest

from server.vault.fs.aliases import (
    ALIASES_MAX_FAMILIES,
    ALIASES_REL_PATH,
    load_alias_families,
    parse_alias_families,
)

log = logging.getLogger("server.vault.fs.aliases")


# ── 基本格式 ─────────────────────────────────────────────────────

def test_parse_basic_and_order():
    fams = parse_alias_families("# t\n\n- 丢链, 断链, 死链\n- 知识, zhishi\n")
    assert fams == [frozenset({"丢链", "断链", "死链"}), frozenset({"知识", "zhishi"})]


def test_non_list_lines_ignored():
    assert parse_alias_families("标题行\n> 引用\n\n- 丢链, 断链\n") == [
        frozenset({"丢链", "断链"})]
    assert parse_alias_families("") == []


# ── 成员必须归一后恰 1 token（规则 2）─────────────────────────────

def test_multi_token_member_drops_whole_family():
    # "mac studio" 复合形归轨 1 管，表内拒收
    assert parse_alias_families("- 知识, mac studio\n") == []


# ── 0 token 成员（分词盲区）：整族忽略 + warn 可辨（I5）──────────

def test_zero_token_member_warn_carries_line_and_products(caplog):
    caplog.set_level(logging.WARNING)
    fams = parse_alias_families("- 知识, 热更\n")
    assert fams == []
    msg = caplog.text
    assert "知识" in msg and "热更" in msg          # 原始行成员可辨
    assert "→" in msg                               # 归一产物对照
    assert "[]" in msg.replace("'", "")             # 热更归一后 0 token


def test_warn_on_non_list_member_kind(caplog):
    caplog.set_level(logging.WARNING)
    assert parse_alias_families("- 知识, mac studio\n") == []
    assert "mac studio" in caplog.text


# ── 上下限（规则 3/4）────────────────────────────────────────────

def test_dedup_below_two_members_dropped():
    assert parse_alias_families("- 知识, 知识\n") == []


def test_over_ten_members_dropped(caplog):
    caplog.set_level(logging.WARNING)
    assert parse_alias_families("- " + ", ".join(_kw(i) for i in range(11)) + "\n") == []


def _kw(i: int) -> str:
    # 纯字母单 token 成员（jieba 对字母↔数字≥2 连串会切词，数字形不可用作样本）
    return f"kw{chr(97 + i // 26)}{chr(97 + i % 26)}"


def test_over_two_hundred_families_tail_dropped(caplog):
    caplog.set_level(logging.WARNING)
    text = "\n".join(f"- {_kw(i)}, zz{_kw(i)}" for i in range(ALIASES_MAX_FAMILIES + 5))
    fams = parse_alias_families(text)
    assert len(fams) == ALIASES_MAX_FAMILIES
    assert str(ALIASES_MAX_FAMILIES) in caplog.text   # 越界可观测


# ── 容错面（规则 6：CRLF / BOM）──────────────────────────────────

def test_crlf_and_bom_tolerated(tmp_path):
    (tmp_path / "index").mkdir()
    raw = "\ufeff# 别名族表\r\n- 丢链, 断链\r\n".encode("utf-8-sig")
    (tmp_path / "index" / "aliases.md").write_bytes(raw)
    fams = load_alias_families(tmp_path)
    assert fams == (frozenset({"丢链", "断链"}),)
    raw_lf = "- 知识, zhishi\n- aa, bb\n".encode()
    (tmp_path / "index" / "aliases.md").write_bytes(raw_lf.replace(b"\n", b"\r\n"))
    fams = load_alias_families(tmp_path)
    assert fams == (frozenset({"知识", "zhishi"}), frozenset({"aa", "bb"}))


# ── 装载：永不抛 + 固定路径（Review Focus-4）─────────────────────

def test_load_missing_dir_returns_empty(tmp_path):
    assert load_alias_families(tmp_path) == ()


def test_load_corrupt_file_never_raises(tmp_path):
    (tmp_path / "index").mkdir()
    (tmp_path / "index" / "aliases.md").write_bytes(b"\x00\xff\xfe not utf8")
    assert load_alias_families(tmp_path) == ()


def test_load_reads_only_fixed_path(tmp_path):
    assert ALIASES_REL_PATH == "index/aliases.md"
    (tmp_path / "index").mkdir()
    (tmp_path / "index" / "aliases.md").write_bytes("- 丢链, 断链\n".encode())
    (tmp_path / "index" / "aliases.conflict-mac.md").write_bytes("- aa, bb\n".encode())
    assert load_alias_families(tmp_path) == (frozenset({"丢链", "断链"}),)


# ── 整枝审查 Minor 补钉 ──────────────────────────────────────────

def test_missing_file_warns_once(caplog, tmp_path, monkeypatch):
    """缺失 ⇒ ()+warn（含路径）是计划 Interfaces 契约；每进程 warn-once
    （无表用户每查询全量读不得刷屏——warn-once 兼护 index/Aliases.md
    大小写笔误这类「加了行还是不中」的首次可辨性）。"""
    import server.vault.fs.aliases as al
    monkeypatch.setattr(al, "_warned_missing", False)
    caplog.set_level(logging.WARNING)
    assert load_alias_families(tmp_path) == ()
    assert load_alias_families(tmp_path) == ()
    assert caplog.text.count("index/aliases.md") == 1


def test_fullwidth_comma_is_not_a_separator_pin(caplog):
    """全角逗号口径焊死（spec 委托计划定死而计划未言——此钉即口径）：
    「，」不作成员分隔 ⇒ 整行成为 1 个畸形成员，归一 2 token → 整族忽略，
    warn 含成员→产物对照可自救。将来若升格支持全角逗号，改此钉即契约变更。"""
    caplog.set_level(logging.WARNING)
    assert parse_alias_families("- 知识，zhishi\n") == []
    assert "知识，zhishi" in caplog.text
