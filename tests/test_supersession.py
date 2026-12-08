# tests/test_supersession.py
import sqlite3
import pytest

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
