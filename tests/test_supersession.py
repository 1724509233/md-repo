# tests/test_supersession.py
import sqlite3
import pytest

from server.vault.db.file_index import upsert_file
from server.vault.orchestration.supersession import supersession_extract_file
from tests.conftest import simulate_consumer

def test_supersession_table_shape(db_conn):
    cols = {r[1] for r in db_conn.execute("PRAGMA table_info(supersession)")}
    assert cols == {"source_path", "target_path", "supersession_on"}
    db_conn.execute("INSERT INTO supersession VALUES ('a.md', 'b.md', '2026-12-08')")
    with pytest.raises(sqlite3.IntegrityError):          # (source, target) 唯一钉
        db_conn.execute("INSERT INTO supersession VALUES ('a.md', 'b.md', NULL)")
    idx = [r[1] for r in db_conn.execute("PRAGMA index_list(supersession)")]
    assert "idx_supersession_target" in idx

def test_files_invalidated_col_default_zero(db_conn):
    row = db_conn.execute(
        "SELECT invalidated FROM files WHERE path='notes/test.md'").fetchone()
    assert row["invalidated"] == 0

def test_upsert_file_preserves_invalidated(db_conn):
    from server.vault.db.file_index import upsert_file
    upsert_file(db_conn, "notes/test.md", "h1", 1.0)
    db_conn.execute("UPDATE files SET invalidated=1 WHERE path='notes/test.md'")
    upsert_file(db_conn, "notes/test.md", "h2", 2.0)   # 重扫/移动再播种
    row = db_conn.execute(
        "SELECT hash, mtime, invalidated FROM files WHERE path='notes/test.md'").fetchone()
    assert (row["hash"], row["mtime"], row["invalidated"]) == ("h2", 2.0, 1)


# ── Task 2: 抽取面（frontmatter 声明 → 规范边）──────────────────────────

FRONT = "---\nsupersedes: [\"[[{target}]]\"]\nsupersession_on: {date}\n---\n# N\n"

def _w(vault, rel, text): (vault / rel).write_bytes(text.encode("utf-8"))

def _edge_rows(conn):
    return [(r["source_path"], r["target_path"], r["supersession_on"])
            for r in conn.execute(
                "SELECT source_path, target_path, supersession_on FROM supersession").fetchall()]

def test_supersedes_notation_flips_direction(db_conn, vault_dir):
    _w(vault_dir, "old.md", "# O\n")
    _w(vault_dir, "new.md", FRONT.format(target="old.md", date="2026-12-08"))
    supersession_extract_file(db_conn, vault_dir, "new.md")
    rows = _edge_rows(db_conn)
    assert rows == [("old.md", "new.md", "2026-12-08")]   # 方向翻转钉：新侧声明 → source=旧

def test_superseded_by_notation_keeps_direction(db_conn, vault_dir):
    _w(vault_dir, "old.md", "---\nsuperseded_by: [\"[[new.md]]\"]\nsupersession_on: 2026-12-08\n---\n# O\n")
    _w(vault_dir, "new.md", "# N\n")
    supersession_extract_file(db_conn, vault_dir, "old.md")
    # 旧侧声明不翻转：边 == ("old.md", "new.md", "2026-12-08")
    assert _edge_rows(db_conn) == [("old.md", "new.md", "2026-12-08")]

def test_missing_date_is_null_with_warn(db_conn, vault_dir, caplog):
    _w(vault_dir, "old.md", "# O\n"); _w(vault_dir, "new.md", "# N\n")
    _w(vault_dir, "new.md", "---\nsupersedes: [\"[[old.md]]\"]\n---\n# N\n")   # 无日期
    with caplog.at_level("WARNING"):
        supersession_extract_file(db_conn, vault_dir, "new.md")
    rows = _edge_rows(db_conn)
    assert [r[2] for r in rows] == [None]
    assert any("supersession" in r.message.lower() for r in caplog.records)  # warn 钉

def test_double_declaration_merge_rules(db_conn, vault_dir, caplog):
    # 变体一：新侧 supersedes(old, 无日期) + 旧侧 superseded_by(new, 2026-12-01)
    # → 一行，取非 NULL，不产生合并 warn
    _w(vault_dir, "old.md", "---\nsuperseded_by: [\"[[new.md]]\"]\nsupersession_on: 2026-12-01\n---\n# O\n")
    _w(vault_dir, "new.md", "---\nsupersedes: [\"[[old.md]]\"]\n---\n# N\n")
    with caplog.at_level("WARNING"):
        supersession_extract_file(db_conn, vault_dir, "new.md")
    assert _edge_rows(db_conn) == [("old.md", "new.md", "2026-12-01")]
    assert not any("conflict" in r.message.lower() for r in caplog.records)

    # 变体二：两侧均非 NULL 且不同 → 取较早 + warn
    db_conn.execute("DELETE FROM supersession")
    _w(vault_dir, "old.md", "---\nsuperseded_by: [\"[[new.md]]\"]\nsupersession_on: 2026-12-05\n---\n# O\n")
    _w(vault_dir, "new.md", FRONT.format(target="old.md", date="2026-12-01"))
    caplog.clear()
    with caplog.at_level("WARNING"):
        supersession_extract_file(db_conn, vault_dir, "new.md")
    assert _edge_rows(db_conn) == [("old.md", "new.md", "2026-12-01")]   # 较早
    assert any("conflict" in r.message.lower() for r in caplog.records)

    # 变体三：两侧均 NULL → NULL，无合并 warn（缺省 warn 已在索引期，合并不重复）
    db_conn.execute("DELETE FROM supersession")
    _w(vault_dir, "old.md", "---\nsuperseded_by: [\"[[new.md]]\"]\n---\n# O\n")
    _w(vault_dir, "new.md", "---\nsupersedes: [\"[[old.md]]\"]\n---\n# N\n")
    caplog.clear()
    with caplog.at_level("WARNING"):
        supersession_extract_file(db_conn, vault_dir, "new.md")
    assert _edge_rows(db_conn) == [("old.md", "new.md", None)]
    assert not any("conflict" in r.message.lower() for r in caplog.records)

def test_unresolvable_target_warns_and_skips(db_conn, vault_dir, caplog):
    _w(vault_dir, "a.md", "---\nsupersedes: [\"[[ghost.md]]\"]\n---\n# A\n")
    with caplog.at_level("WARNING"):
        supersession_extract_file(db_conn, vault_dir, "a.md")
    assert db_conn.execute("SELECT count(*) FROM supersession").fetchone()[0] == 0
    assert caplog.records  # Review Focus #1：边不静默蒸发，日志留痕

def test_broken_frontmatter_warns_and_treats_as_no_declaration(db_conn, vault_dir, caplog):
    # 解析炸 → warn + 视为无声明（不崩、不出边）
    _w(vault_dir, "b.md", "---\nsupersedes: [unclosed\n---\n# B\n")
    with caplog.at_level("WARNING"):
        supersession_extract_file(db_conn, vault_dir, "b.md")
    assert db_conn.execute("SELECT count(*) FROM supersession").fetchone()[0] == 0
    assert any("supersession" in r.message.lower() for r in caplog.records)

def test_neighbor_declaration_survives_unrelated_edit(db_conn, vault_dir):
    # Review Focus #2 承重钉：X 声明 superseded_by: [F] → 边 (X, F)。
    # 随后 F 被改写（自身无声明）并重抽 → 边必须存活。
    _w(vault_dir, "x.md", "---\nsuperseded_by: [\"[[f.md]]\"]\nsupersession_on: 2026-12-01\n---\n# X\n")
    _w(vault_dir, "f.md", "# F v1\n")
    supersession_extract_file(db_conn, vault_dir, "x.md")
    assert _edge_rows(db_conn) == [("x.md", "f.md", "2026-12-01")]
    _w(vault_dir, "f.md", "# F v2 — unrelated edit\n")
    supersession_extract_file(db_conn, vault_dir, "f.md")
    assert _edge_rows(db_conn) == [("x.md", "f.md", "2026-12-01")]

def test_invalidated_mark_set_and_clear(db_conn, vault_dir):
    _w(vault_dir, "d.md", "---\ninvalidated_at: 2026-12-08\n---\n# D\n")
    supersession_extract_file(db_conn, vault_dir, "d.md")
    # files 无行 → UPDATE no-op 不炸
    assert db_conn.execute("SELECT invalidated FROM files WHERE path='d.md'").fetchone() is None
    upsert_file(db_conn, "d.md", "h1", 1.0)
    supersession_extract_file(db_conn, vault_dir, "d.md")
    assert db_conn.execute("SELECT invalidated FROM files WHERE path='d.md'").fetchone()[0] == 1
    _w(vault_dir, "d.md", "# D\n")   # 删字段
    supersession_extract_file(db_conn, vault_dir, "d.md")
    assert db_conn.execute("SELECT invalidated FROM files WHERE path='d.md'").fetchone()[0] == 0

def test_invalidated_wins_over_supersession_with_warn(db_conn, vault_dir, caplog):
    # 两字段共存 → files.invalidated=1 + warn（§2.1 冲突裁决钉）
    _w(vault_dir, "e.md", "---\ninvalidated_at: 2026-12-08\nsuperseded_by: [\"[[f.md]]\"]\nsupersession_on: 2026-12-01\n---\n# E\n")
    _w(vault_dir, "f.md", "# F\n")
    upsert_file(db_conn, "e.md", "h1", 1.0)
    with caplog.at_level("WARNING"):
        supersession_extract_file(db_conn, vault_dir, "e.md")
    assert db_conn.execute("SELECT invalidated FROM files WHERE path='e.md'").fetchone()[0] == 1
    assert any("invalidated" in r.message.lower() for r in caplog.records)

def test_apply_change_projects_declaration(db_conn, vault_dir):
    # 驱动生产消费路径（conftest.simulate_consumer）：created 事件后边已在表
    _w(vault_dir, "notes/a.md", "# A\n")
    _w(vault_dir, "notes/b.md", FRONT.format(target="notes/a.md", date="2026-12-08"))
    simulate_consumer(db_conn, vault_dir, "notes/b.md", "created")
    assert db_conn.execute(
        "SELECT count(*) FROM supersession WHERE source_path='notes/a.md'").fetchone()[0] == 1
