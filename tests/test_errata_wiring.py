# tests/test_errata_wiring.py
import sqlite3

import pytest

from server.vault.db.errata_sql import (
    count_errata_for_target,
    delete_errata_for_cards,
    errata_for_target,
    init_errata,
    upsert_errata,
)


def _rows(conn, target):
    """One target's rows as (card_path, errata_on, section) tuples."""
    return [
        (r["card_path"], r["errata_on"], r["section"])
        for r in errata_for_target(conn, target)
    ]


# ── Task 1: errata_index db 层（index.db 投影，卡 frontmatter 是法源）──────

def test_init_errata_creates_table_and_index(db_conn):
    # init_db 挂接钉：db_conn 走 init_db → 表+索引必须已在
    info = db_conn.execute("PRAGMA table_info(errata_index)").fetchall()
    assert {r[1] for r in info} == {
        "target_path", "section", "card_path", "errata_on"}
    assert sorted(r[1] for r in info if r[5]) == ["section", "target_path"]  # PK 钉
    idx = [r[1] for r in db_conn.execute("PRAGMA index_list(errata_index)")]
    assert "idx_errata_target" in idx
    # PK 唯一性钉：同 (target, section) 裸插入被拒（槽键同节唯一）
    db_conn.execute(
        "INSERT INTO errata_index VALUES ('t.md', '## A', 'c.md', NULL)")
    with pytest.raises(sqlite3.IntegrityError):
        db_conn.execute(
            "INSERT INTO errata_index VALUES ('t.md', '## A', 'd.md', NULL)")


def test_init_errata_idempotent_fresh_conn(tmp_path):
    # init_errata 独立可调用：CREATE IF NOT EXISTS，重复调用不炸
    conn = sqlite3.connect(str(tmp_path / "fresh.db"))
    try:
        init_errata(conn)
        init_errata(conn)
        assert conn.execute(
            "SELECT count(*) FROM errata_index").fetchone()[0] == 0
    finally:
        conn.close()


def test_upsert_then_read_back(db_conn):
    upsert_errata(
        db_conn, "notes/a.md", "## Bug 1", "index/errata/e1.md", "2026-12-08")
    assert _rows(db_conn, "notes/a.md") == [
        ("index/errata/e1.md", "2026-12-08", "## Bug 1")]
    assert _rows(db_conn, "notes/other.md") == []   # 无行目标 → 空表


def test_same_slot_or_replace_idempotent(db_conn):
    # 同键 (target, section) OR REPLACE：幂等投影，不出重复行
    upsert_errata(db_conn, "t.md", "## S", "card-a.md", "2026-12-01")
    upsert_errata(db_conn, "t.md", "## S", "card-a.md", "2026-12-02")   # 同卡重抽
    upsert_errata(db_conn, "t.md", "## S", "card-b.md", "2026-12-03")   # 异卡接槽
    assert _rows(db_conn, "t.md") == [("card-b.md", "2026-12-03", "## S")]
    assert count_errata_for_target(db_conn, "t.md") == 1


def test_different_sections_coexist(db_conn):
    # 不同节多卡并存（取代旧「每目标单槽」裁决）；表不承诺次序 → 排序比对
    upsert_errata(db_conn, "t.md", "", "card-doc.md", None)   # 文档级勘误
    upsert_errata(db_conn, "t.md", "## A", "card-a.md", "2026-12-08")
    assert sorted(_rows(db_conn, "t.md")) == [
        ("card-a.md", "2026-12-08", "## A"),
        ("card-doc.md", None, ""),
    ]
    assert count_errata_for_target(db_conn, "t.md") == 2


def test_delete_errata_for_cards(db_conn):
    # 卡删除/改名重建的删除面：按 card_path 删行（跨目标全删）
    upsert_errata(db_conn, "t.md", "## A", "card-a.md", None)
    upsert_errata(db_conn, "t.md", "## B", "card-b.md", None)
    upsert_errata(db_conn, "u.md", "## A", "card-a.md", None)   # 同卡异目标
    delete_errata_for_cards(db_conn, {"card-a.md"})
    assert _rows(db_conn, "t.md") == [("card-b.md", None, "## B")]
    assert _rows(db_conn, "u.md") == []


def test_delete_errata_for_cards_empty_set_noop(db_conn):
    # 空集 → no-op（绝不构建空 IN），不炸不清表
    upsert_errata(db_conn, "t.md", "## A", "card-a.md", None)
    delete_errata_for_cards(db_conn, set())
    assert _rows(db_conn, "t.md") == [("card-a.md", None, "## A")]


def test_count_errata_for_target(db_conn):
    # §6.4 消费侧：旧节点勘误计数（含死端点卡——卡是独立实体）
    assert count_errata_for_target(db_conn, "t.md") == 0
    upsert_errata(db_conn, "t.md", "## A", "card-a.md", None)
    upsert_errata(db_conn, "t.md", "## B", "card-b.md", None)
    upsert_errata(db_conn, "other.md", "## A", "card-x.md", None)
    assert count_errata_for_target(db_conn, "t.md") == 2
    assert count_errata_for_target(db_conn, "ghost.md") == 0   # 无行 → 0