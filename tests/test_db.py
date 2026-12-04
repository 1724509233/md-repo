"""Tests for server.vault."""
from __future__ import annotations

import inspect
import sqlite3
import time

import pytest

from server.vault.db.changes import clear_changes, get_changes, log_change
from server.vault.db.file_index import delete_file, get_all_files, upsert_file
from server.vault.db.schema import init_db
from server.vault.fs.vault_ops import edit_file


def test_init_db_creates_table(tmp_path) -> None:
    conn = init_db(tmp_path / "index.db")
    try:
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('files', 'change_log')"
        )
        tables = {row[0] for row in cursor.fetchall()}
        assert "files" in tables
        assert "change_log" in tables
    finally:
        conn.close()


def test_upsert_and_get(tmp_path) -> None:
    conn = init_db(tmp_path / "index.db")
    try:
        upsert_file(conn, "notes/a.md", "hash123", 1700000000.5)
        files = get_all_files(conn)
        assert files == [
            {"path": "notes/a.md", "hash": "hash123", "mtime": 1700000000.5}
        ]
    finally:
        conn.close()


def test_upsert_updates_existing(tmp_path) -> None:
    conn = init_db(tmp_path / "index.db")
    try:
        upsert_file(conn, "notes/a.md", "hash1", 1.0)
        upsert_file(conn, "notes/a.md", "hash2", 2.0)
        files = get_all_files(conn)
        assert len(files) == 1
        assert files[0] == {"path": "notes/a.md", "hash": "hash2", "mtime": 2.0}
    finally:
        conn.close()


def test_delete_file(tmp_path) -> None:
    conn = init_db(tmp_path / "index.db")
    try:
        upsert_file(conn, "notes/a.md", "hash1", 1.0)
        delete_file(conn, "notes/a.md")
        assert get_all_files(conn) == []
    finally:
        conn.close()


def test_log_change_and_get(db_conn):
    log_change(db_conn, "notes/foo.md", "created")
    log_change(db_conn, "notes/bar.md", "modified")
    log_change(db_conn, "notes/baz.md", "deleted")

    changes = get_changes(db_conn, since=0)
    assert len(changes) == 3
    # DESC order: newest first
    assert changes[0]["path"] == "notes/baz.md"
    assert changes[0]["action"] == "deleted"
    assert changes[1]["path"] == "notes/bar.md"
    assert changes[1]["action"] == "modified"
    assert changes[2]["path"] == "notes/foo.md"
    assert changes[2]["action"] == "created"


def test_get_changes_since_filter(db_conn):
    log_change(db_conn, "a.md", "created", ts=100.0)
    log_change(db_conn, "b.md", "modified", ts=200.0)

    changes = get_changes(db_conn, since=150.0)
    assert len(changes) == 1
    assert changes[0]["path"] == "b.md"


def test_log_change_moved(db_conn):
    log_change(db_conn, "new/path.md", "moved", from_path="old/path.md")
    changes = get_changes(db_conn, since=0)
    assert len(changes) == 1
    assert changes[0]["action"] == "moved"
    assert changes[0]["from_path"] == "old/path.md"


def test_clear_changes(db_conn):
    log_change(db_conn, "a.md", "created")
    assert len(get_changes(db_conn, since=0)) == 1
    clear_changes(db_conn)
    assert len(get_changes(db_conn, since=0)) == 0


def test_log_change_source_default(db_conn):
    log_change(db_conn, "a.md", "created")
    changes = get_changes(db_conn, since=0)
    assert changes[0]["source"] == "unknown"


def test_log_change_source_explicit(db_conn):
    log_change(db_conn, "a.md", "created", source="agent")
    log_change(db_conn, "b.md", "modified", source="web")
    changes = get_changes(db_conn, since=0)
    # DESC order: newest first
    assert changes[0]["source"] == "web"
    assert changes[1]["source"] == "agent"


def test_log_change_new_hash(db_conn):
    log_change(db_conn, "a.md", "created", new_hash="abc123")
    changes = get_changes(db_conn, since=0)
    assert changes[0]["new_hash"] == "abc123"


def test_log_change_batch_id(db_conn):
    # Default '' (producer without a batch) and explicit run_id.
    log_change(db_conn, "a.md", "created")
    log_change(db_conn, "b.md", "created", batch_id="batch-20261021-1930")
    default = db_conn.execute(
        "SELECT batch_id FROM change_log WHERE path = 'a.md'").fetchone()[0]
    explicit = db_conn.execute(
        "SELECT batch_id FROM change_log WHERE path = 'b.md'").fetchone()[0]
    assert default == ""
    assert explicit == "batch-20261021-1930"


def test_change_log_seq_monotonic(db_conn):
    log_change(db_conn, "a.md", "created", ts=100.0)
    log_change(db_conn, "b.md", "modified", ts=200.0)
    log_change(db_conn, "c.md", "created", ts=300.0)
    changes = get_changes(db_conn, since=0)
    seqs = [c["seq"] for c in changes]
    # DESC order: newest first, so seqs are descending
    assert seqs == sorted(seqs, reverse=True)
    assert len(set(seqs)) == 3


def test_migration_from_old_schema(tmp_path):
    """Simulate an existing DB with old file_changes table, then init_db migrates it."""
    import sqlite3

    db_path = tmp_path / "index.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE files (path TEXT PRIMARY KEY, hash TEXT NOT NULL, mtime REAL NOT NULL)")
    conn.execute(
        "CREATE TABLE file_changes ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "ts REAL NOT NULL, path TEXT NOT NULL, "
        "action TEXT NOT NULL, from_path TEXT DEFAULT ''"
        ")"
    )
    conn.execute("INSERT INTO file_changes (ts, path, action, from_path) VALUES (100.0, 'old.md', 'created', '')")
    conn.commit()
    conn.close()

    conn = init_db(db_path)
    try:
        changes = get_changes(conn, since=0)
        assert len(changes) == 1
        assert changes[0]["path"] == "old.md"
        assert changes[0]["action"] == "created"
        assert changes[0]["source"] == "unknown"
    finally:
        conn.close()


def test_change_log_batch_id_migration(tmp_path):
    """Old change_log DB (no batch_id column) gets it on init_db.

    The pre-existing row keeps the default '' (nothing may require a
    batch_id to be non-empty), and re-running init_db is a no-op.
    """
    db_path = tmp_path / "index.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE change_log (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            source TEXT NOT NULL DEFAULT 'unknown',
            op TEXT NOT NULL CHECK(op IN ('create','update','delete','move')),
            path TEXT NOT NULL,
            old_path TEXT DEFAULT '',
            new_hash TEXT DEFAULT ''
        )
        """
    )
    conn.execute(
        "INSERT INTO change_log (ts, source, op, path) "
        "VALUES (100.0, 'web', 'create', 'old.md')"
    )
    conn.commit()
    conn.close()

    conn = init_db(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(change_log)")}
        assert "batch_id" in cols
        row = conn.execute(
            "SELECT batch_id FROM change_log WHERE path = 'old.md'"
        ).fetchone()
        assert row[0] == ""
    finally:
        conn.close()


def test_change_log_restore_op_migration(tmp_path):
    """Old change_log DB (CHECK without 'restore') gets the 5-op constraint
    on init_db (design 2026-11-10 §12.1): rows preserved across the table
    recreation, indexes rebuilt, op='restore' insertable, re-run is a no-op.
    """
    db_path = tmp_path / "index.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE change_log (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            source TEXT NOT NULL DEFAULT 'unknown',
            op TEXT NOT NULL CHECK(op IN ('create','update','delete','move')),
            path TEXT NOT NULL,
            old_path TEXT DEFAULT '',
            new_hash TEXT DEFAULT '',
            batch_id TEXT DEFAULT ''
        )
        """
    )
    conn.execute("CREATE INDEX idx_changelog_ts ON change_log(ts)")
    conn.execute("CREATE INDEX idx_changelog_path ON change_log(path)")
    conn.execute(
        "INSERT INTO change_log (ts, source, op, path) "
        "VALUES (100.0, 'web', 'delete', 'old.md')"
    )
    conn.commit()
    conn.close()

    conn = init_db(db_path)
    try:
        # Row preserved across the table recreation.
        rows = conn.execute(
            "SELECT ts, source, op, path FROM change_log"
        ).fetchall()
        assert [(r[1], r[2], r[3]) for r in rows] == [("web", "delete", "old.md")]
        # Indexes rebuilt on the new table.
        idx = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='index' AND tbl_name='change_log' AND name LIKE 'idx_%'")}
        assert {"idx_changelog_ts", "idx_changelog_path"} <= idx
        # The 5th op is insertable now.
        log_change(conn, "old.md", "restore", source="web")
        assert conn.execute(
            "SELECT op FROM change_log WHERE path = 'old.md' AND op = 'restore'"
        ).fetchone() is not None
    finally:
        conn.close()

    # Re-run: idempotent no-op (no data loss, no double migration).
    conn = init_db(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0] == 2
    finally:
        conn.close()

    # Idempotency: a second init_db on the migrated DB is a no-op.
    conn = init_db(db_path)
    try:
        row = conn.execute(
            "SELECT batch_id FROM change_log WHERE path = 'old.md'"
        ).fetchone()
        assert row[0] == ""
    finally:
        conn.close()


def test_edit_file_basic(tmp_path) -> None:
    fp = tmp_path / "notes" / "a.md"
    fp.parent.mkdir(parents=True)
    fp.write_bytes(b"hello world\n")
    result = edit_file(tmp_path, "notes/a.md", "world", "there")
    assert result == "Edited: notes/a.md (replaced 5 chars with 5 chars)"
    assert fp.read_bytes() == b"hello there\n"


def test_edit_file_not_found(tmp_path) -> None:
    fp = tmp_path / "notes" / "a.md"
    fp.parent.mkdir(parents=True)
    fp.write_bytes(b"hello world\n")
    result = edit_file(tmp_path, "notes/a.md", "absent", "x")
    assert "Error: old_string not found" in result
    assert "read_doc" in result
    assert fp.read_bytes() == b"hello world\n"


def test_edit_file_multiple(tmp_path) -> None:
    fp = tmp_path / "notes" / "a.md"
    fp.parent.mkdir(parents=True)
    fp.write_bytes(b"foo bar foo\n")
    result = edit_file(tmp_path, "notes/a.md", "foo", "baz")
    assert "Error: old_string found 2 times" in result
    assert "read_doc" in result
    assert fp.read_bytes() == b"foo bar foo\n"


def test_edit_file_empty_new_string(tmp_path) -> None:
    fp = tmp_path / "notes" / "a.md"
    fp.parent.mkdir(parents=True)
    fp.write_bytes(b"hello world\n")
    result = edit_file(tmp_path, "notes/a.md", "world\n", "")
    assert result == "Edited: notes/a.md (replaced 6 chars with 0 chars)"
    assert fp.read_bytes() == b"hello "


def test_edit_file_preserves_rest(tmp_path) -> None:
    fp = tmp_path / "notes" / "a.md"
    fp.parent.mkdir(parents=True)
    fp.write_bytes(b"line one\nline two\nline three\n")
    result = edit_file(tmp_path, "notes/a.md", "two", "TWO")
    assert result == "Edited: notes/a.md (replaced 3 chars with 3 chars)"
    assert fp.read_bytes() == b"line one\nline TWO\nline three\n"


def test_save_and_load_session(ledger_conn):
    from server.vault.db.sessions import save_session, load_session

    msgs = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]
    save_session(ledger_conn, "test-sess", msgs, token_count=100)
    result = load_session(ledger_conn, "test-sess")
    assert result is not None
    assert result["messages"] == msgs
    assert result["token_count"] == 100


def test_load_session_not_found(ledger_conn):
    from server.vault.db.sessions import load_session

    assert load_session(ledger_conn, "nonexistent") is None


def test_list_session_summaries(ledger_conn):
    from server.vault.db.sessions import save_session, list_session_summaries
    from server.agent.reminders import DocPathUserReminder, ProposalUserReminder
    # 空行（auto_approve 预建形态）不进列表
    save_session(ledger_conn, "empty", [])
    save_session(ledger_conn, "s1", [{"role": "user", "content": DocPathUserReminder._PREFIX + " a.md]"},
                                 {"role": "user", "content": "重构提案通道" * 30},
                                 {"role": "assistant", "content": "好"}])
    save_session(ledger_conn, "s2", [{"role": "assistant", "content": "x"}])  # 无 user
    # 混合口径样本（2026-11-19 目检轮拍板，spec §1.1）：3 user(含1提醒) + 2 段
    # assistant(段A 含 2 tool_calls + 2 tool 结果行，提醒行插在段中不封段) + 提醒行
    save_session(ledger_conn, "s3", [
        {"role": "user", "content": "第一问"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "function": {"name": "read_doc", "arguments": "{}"}},
            {"id": "t2", "function": {"name": "search_docs", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "ok"},
        {"role": "user", "content": DocPathUserReminder._PREFIX + " a.md]"},
        {"role": "tool", "tool_call_id": "t2", "content": "ok"},
        {"role": "assistant", "content": "搞定"},
        {"role": "user", "content": "第二问"},
        {"role": "assistant", "content": "答"},
    ])
    out = list_session_summaries(ledger_conn)
    assert [s["id"] for s in out] == ["s3", "s2", "s1"]    # last_active DESC
    t = next(s for s in out if s["id"] == "s1")["title"]
    assert not t.startswith(DocPathUserReminder._PREFIX)    # 跳提醒行
    assert t.startswith("重构提案通道") and len(t) <= 41    # 40 字符 + 可选省略号
    # 双数口径：message_count = 非提醒 user 行数 + 连续 assistant/tool 段数
    s1 = next(s for s in out if s["id"] == "s1")
    assert s1["message_count"] == 2                        # 1 user + 1 段
    assert s1["tool_count"] == 0
    s3 = next(s for s in out if s["id"] == "s3")
    assert s3["message_count"] == 4                        # 2 user + 2 段（提醒不封段不计行）
    assert s3["tool_count"] == 2                           # tool_calls 条目总数
    t2 = next(s for s in out if s["id"] == "s2")["title"]
    assert t2 == "工具会话 · 0 次工具"                      # 兜底链：N=tool_count
    # 同源钉（Python 三面版，spec §1.1；第四面 chatRestore.js 前缀镜像钉在
    # context-docs-injection Task 6 补入）：
    from server.vault.db.sessions import REMINDER_PREFIXES
    from server.agent.reminders import CONTEXT_DOC_SPECS, ContextDocsUserReminder
    from server.bgagent import interrupts as _interrupts_mod
    assert DocPathUserReminder._PREFIX in REMINDER_PREFIXES
    # 共审元信息行同豁免（2026-11-25 落地即有的既存缺陷修复）：
    # ProposalUserReminder._PREFIX 不是用户话语——不计 message_count、不作标题、
    # 不进 abort blob（消费面豁免由 test_abort_signals.py 的 REMINDER_PREFIXES
    # parametrize 钉自动覆盖，此处只钉登记面不漏）
    assert ProposalUserReminder._PREFIX in REMINDER_PREFIXES
    # 集合钉（I-1 修）：遍历装配点注册表（routes/agent.py 遍历 CONTEXT_DOC_SPECS
    # 逐条装配）——新增 context doc 忘登记前缀 → 此处即红，不手抄字面量
    for label, fn in CONTEXT_DOC_SPECS:
        assert ContextDocsUserReminder(label, fn).prefix in REMINDER_PREFIXES
    assert "from ..vault.db.sessions import REMINDER_PREFIXES" in \
        inspect.getsource(_interrupts_mod)


def test_context_doc_prefix_rows_not_counted_not_title(ledger_conn):
    """context-doc 注入行（``[个人记忆]`` / ``[维护指南]`` 前缀）与
    ``[当前打开:`` 同豁免：不计 message_count、不作标题（REMINDER_PREFIXES
    元组任一头匹配即豁免，context-docs-injection Task 4）。"""
    from server.vault.db.sessions import save_session, list_session_summaries

    save_session(ledger_conn, "ctx1", [
        {"role": "user", "content": "[个人记忆]\n记得每周日复盘。"},
        {"role": "user", "content": "[维护指南]\n保持简洁。"},
        {"role": "assistant", "content": "好"},
        {"role": "user", "content": "真问"},
    ])
    s = next(x for x in list_session_summaries(ledger_conn) if x["id"] == "ctx1")
    assert s["message_count"] == 2    # 1 真 user + 1 段（注入行不计数不封段）
    assert s["title"] == "真问"       # 注入行不作标题


def test_delete_session(ledger_conn):
    from server.vault.db.sessions import save_session, delete_session
    save_session(ledger_conn, "s1", [{"role": "user", "content": "hi"}])
    assert delete_session(ledger_conn, "s1") is True
    assert delete_session(ledger_conn, "s1") is False


def test_save_session_updates_existing(ledger_conn):
    from server.vault.db.sessions import save_session, load_session

    save_session(ledger_conn, "upd", [{"role": "user", "content": "v1"}], token_count=10)
    save_session(ledger_conn, "upd", [{"role": "user", "content": "v2"}], token_count=20)
    result = load_session(ledger_conn, "upd")
    assert result is not None
    assert result["messages"][0]["content"] == "v2"
    assert result["token_count"] == 20


def test_save_session_preserves_auto_approve(ledger_conn):
    """先 set 再 save（消息持久化路径不带 auto_approve 参数），开关值不丢。"""
    from server.vault.db.sessions import save_session
    from server.vault.db.sessions import set_auto_approve, get_auto_approve

    set_auto_approve(ledger_conn, "s-aa", True)
    save_session(ledger_conn, "s-aa", [{"role": "user", "content": "hi"}], token_count=1)
    assert get_auto_approve(ledger_conn, "s-aa") is True


def test_load_session_returns_auto_approve(ledger_conn):
    """load_session 带回 auto_approve（int）。"""
    from server.vault.db.sessions import load_session
    from server.vault.db.sessions import set_auto_approve

    set_auto_approve(ledger_conn, "s-on", True)
    assert load_session(ledger_conn, "s-on")["auto_approve"] == 1
    set_auto_approve(ledger_conn, "s-off", False)
    assert load_session(ledger_conn, "s-off")["auto_approve"] == 0


def test_set_auto_approve_creates_empty_row(ledger_conn):
    """无行时按 create_new 形态建空行（messages []、token_count 0）再写值。"""
    from server.vault.db.sessions import set_auto_approve, get_auto_approve, load_session

    set_auto_approve(ledger_conn, "s-new", True)
    assert get_auto_approve(ledger_conn, "s-new") is True
    row = load_session(ledger_conn, "s-new")
    assert row is not None
    assert row["messages"] == []
    assert row["token_count"] == 0
    assert row["auto_approve"] == 1


def test_get_auto_approve_missing_returns_false(ledger_conn):
    """无行 → False。"""
    from server.vault.db.sessions import get_auto_approve

    assert get_auto_approve(ledger_conn, "no-such-session") is False


def test_set_auto_approve_none_conn_noop():
    """conn None → 静默 no-op（不抛）。"""
    from server.vault.db.sessions import set_auto_approve, get_auto_approve

    set_auto_approve(None, "x", True)  # 不抛
    assert get_auto_approve(None, "x") is False


def test_update_references_wikilink(vault_dir):
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "old.md").write_text("# Old")
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/old.md]] for details.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = _update_references(conn, vault_dir, "notes/old.md", "notes/new.md")
        assert count == 1

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[notes/new.md]]" in content
        assert "[[notes/old.md]]" not in content
    finally:
        conn.close()


def test_update_references_wikilink_alias(vault_dir):
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "old.md").write_text("# Old")
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/old.md|my alias]] for details.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = _update_references(conn, vault_dir, "notes/old.md", "notes/new.md")
        assert count == 1

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[notes/new.md|my alias]]" in content
    finally:
        conn.close()


def test_update_references_plain_path(vault_dir):
    """Plain text path replacement is disabled; only wikilinks are updated."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "old.md").write_text("# Old")
        (vault_dir / "notes" / "ref.md").write_text("Check notes/old.md for info.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = _update_references(conn, vault_dir, "notes/old.md", "notes/new.md")
        # Plain text "notes/old.md" is NOT a wikilink, so no replacement
        assert count == 0

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "notes/old.md" in content  # unchanged
    finally:
        conn.close()


def test_update_references_multiple_files(vault_dir):
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "old.md").write_text("# Old")
        for i in range(3):
            (vault_dir / "notes" / f"ref{i}.md").write_text(f"See [[notes/old.md]] from file {i}.")

        for i in range(3):
            graph_extract_file(conn, vault_dir, f"notes/ref{i}.md")

        count = _update_references(conn, vault_dir, "notes/old.md", "notes/new.md")
        assert count == 3
    finally:
        conn.close()


def test_update_references_no_refs(vault_dir):
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "old.md").write_text("# Old")
        (vault_dir / "notes" / "unrelated.md").write_text("No references here.")

        graph_extract_file(conn, vault_dir, "notes/unrelated.md")

        count = _update_references(conn, vault_dir, "notes/old.md", "notes/new.md")
        assert count == 0
    finally:
        conn.close()


def test_update_references_short_name_no_slash(vault_dir):
    """Short filenames without '/' should NOT be replaced in plain text."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "a.md").write_text("# A")
        (vault_dir / "ref.md").write_text("The word a.md appears in text but is not a path ref.")

        graph_extract_file(conn, vault_dir, "ref.md")

        count = _update_references(conn, vault_dir, "a.md", "b.md")
        # Plain text "a.md" is not a wikilink, so no replacement
        content = (vault_dir / "ref.md").read_text()
        assert "a.md" in content  # plain text NOT replaced
    finally:
        conn.close()


def test_update_references_short_name_wikilink_unique(vault_dir):
    """Short-name wikilink [[a]] → [[b]] when old filename is unique."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "a.md").write_text("# A")
        (vault_dir / "notes" / "ref.md").write_text("See [[a]] for details.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = _update_references(conn, vault_dir, "notes/a.md", "docs/b.md")
        assert count == 1

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[b]]" in content
        assert "[[a]]" not in content
    finally:
        conn.close()


def test_update_references_short_name_wikilink_alias(vault_dir):
    """Short-name wikilink with alias: [[a|alias]] → [[b|alias]]."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "a.md").write_text("# A")
        (vault_dir / "notes" / "ref.md").write_text("See [[a|my alias]] for details.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = _update_references(conn, vault_dir, "notes/a.md", "docs/b.md")
        assert count == 1

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[b|my alias]]" in content
    finally:
        conn.close()


def test_update_references_short_name_wikilink_not_unique(vault_dir):
    """Short-name wikilink NOT replaced when old filename is ambiguous."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "projects").mkdir(exist_ok=True)
        (vault_dir / "notes" / "a.md").write_text("# A in notes")
        (vault_dir / "projects" / "a.md").write_text("# A in projects")
        (vault_dir / "notes" / "ref.md").write_text("See [[a]] for details.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = _update_references(conn, vault_dir, "notes/a.md", "docs/b.md")
        # Full-path wikilink [[notes/a.md]] would be replaced, but short [[a]] should NOT
        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[a]]" in content  # short-name NOT replaced (ambiguous)
    finally:
        conn.close()


def test_update_references_short_name_same_stem(vault_dir):
    """Short-name wikilink NOT replaced when only directory changes (same stem)."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "docs").mkdir(exist_ok=True)
        (vault_dir / "notes" / "a.md").write_text("# A")
        (vault_dir / "notes" / "ref.md").write_text("See [[a]] for details.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        # notes/a.md → docs/a.md: stem unchanged, short-name link still valid
        count = _update_references(conn, vault_dir, "notes/a.md", "docs/a.md")
        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[a]]" in content  # short-name NOT replaced (stem unchanged)
    finally:
        conn.close()


def test_is_filename_unique(vault_dir):
    """_is_filename_unique returns True only when exactly one file matches."""
    from server.vault.orchestration.refs import _is_filename_unique

    (vault_dir / "notes").mkdir(exist_ok=True)
    (vault_dir / "projects").mkdir(exist_ok=True)
    (vault_dir / "notes" / "a.md").write_text("# A1")
    assert _is_filename_unique(vault_dir, "a.md") is True

    (vault_dir / "projects" / "a.md").write_text("# A2")
    assert _is_filename_unique(vault_dir, "a.md") is False

    assert _is_filename_unique(vault_dir, "nonexistent.md") is False


def test_update_references_batch_single_move(vault_dir):
    """Batch with one move works same as _update_references."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import update_references_batch

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "a.md").write_text("# A")
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/a.md]]")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = update_references_batch(conn, vault_dir, [("notes/a.md", "docs/b.md")])
        assert count == 1

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[docs/b.md]]" in content
    finally:
        conn.close()


def test_update_references_batch_multiple_moves(vault_dir):
    """Batch with multiple moves updates all references in one scan."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import update_references_batch

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "a.md").write_text("# A")
        (vault_dir / "notes" / "b.md").write_text("# B")
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/a.md]] and [[notes/b.md]]")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = update_references_batch(conn, vault_dir, [
            ("notes/a.md", "docs/x.md"),
            ("notes/b.md", "docs/y.md"),
        ])
        assert count == 1

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[docs/x.md]]" in content
        assert "[[docs/y.md]]" in content
        assert "[[notes/a.md]]" not in content
        assert "[[notes/b.md]]" not in content
    finally:
        conn.close()


def test_update_references_batch_empty(vault_dir):
    """Empty moves list is a no-op."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.refs import update_references_batch

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "a.md").write_text("# A")
        count = update_references_batch(conn, vault_dir, [])
        assert count == 0
    finally:
        conn.close()


def test_update_references_batch_short_name(vault_dir):
    """Batch handles short-name wikilinks when filename is unique."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import update_references_batch

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "a.md").write_text("# A")
        (vault_dir / "notes" / "ref.md").write_text("See [[a]]")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = update_references_batch(conn, vault_dir, [("notes/a.md", "docs/b.md")])
        assert count == 1

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[b]]" in content
    finally:
        conn.close()


def test_update_references_plain_text_boundary(vault_dir):
    """Plain text replacement is disabled; only wikilinks are updated."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import _update_references

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "a.md").write_text("# A")
        (vault_dir / "notes" / "abc.md").write_text("# ABC")
        (vault_dir / "notes" / "ref.md").write_text(
            "See notes/a.md and notes/abc.md for details."
        )

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = _update_references(conn, vault_dir, "notes/a.md", "docs/b.md")
        # Plain text paths are NOT wikilinks, so no replacement
        assert count == 0

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "notes/a.md" in content       # unchanged
        assert "notes/abc.md" in content     # unchanged
    finally:
        conn.close()


def test_update_references_plain_text_boundary_batch(vault_dir):
    """Batch plain text replacement is disabled; only wikilinks are updated."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import update_references_batch

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "a.md").write_text("# A")
        (vault_dir / "notes" / "abc.md").write_text("# ABC")
        (vault_dir / "notes" / "ref.md").write_text(
            "See notes/a.md and notes/abc.md for details."
        )

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        count = update_references_batch(conn, vault_dir, [("notes/a.md", "docs/b.md")])
        # Plain text paths are NOT wikilinks, so no replacement
        assert count == 0

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "notes/a.md" in content
        assert "notes/abc.md" in content
    finally:
        conn.close()


def test_move_docs_updates_references(vault_dir):
    """move_docs renames the file; reference updates are handled inline via update_references_batch."""
    from server.agent import ToolContext, execute_tool

    (vault_dir / "notes").mkdir(exist_ok=True)
    (vault_dir / "notes" / "old.md").write_text("# Old doc")
    (vault_dir / "notes" / "ref.md").write_text("See [[notes/old.md]] for info.")

    result = execute_tool(
        "move_docs",
        {"moves": [{"from_path": "notes/old.md", "to_path": "notes/new.md"}]},
        ToolContext(vault_dir=vault_dir),
    )

    assert "Moved" in result

    # Verify the file was moved
    assert (vault_dir / "notes" / "new.md").is_file()
    assert not (vault_dir / "notes" / "old.md").exists()

    # move_docs updates references inline via update_references_batch
    content = (vault_dir / "notes" / "ref.md").read_text()
    assert "[[notes/new.md]]" in content


def test_resolve_wikilink_exact_path(vault_dir):
    """_resolve_wikilink resolves exact relative paths."""
    from server.vault.fs.link_parser import _resolve_wikilink

    (vault_dir / "notes" / "a.md").write_text("# A")

    assert _resolve_wikilink(vault_dir, "notes/a.md") == "notes/a.md"
    assert _resolve_wikilink(vault_dir, "notes/a") == "notes/a.md"


def test_resolve_wikilink_short_name(vault_dir):
    """_resolve_wikilink resolves Obsidian short names via vault-wide search."""
    from server.vault.fs.link_parser import _resolve_wikilink

    (vault_dir / "notes" / "MOC.md").write_text("# MOC")

    # Short name should resolve to the vault-wide file
    assert _resolve_wikilink(vault_dir, "MOC") == "notes/MOC.md"
    assert _resolve_wikilink(vault_dir, "MOC.md") == "notes/MOC.md"


def test_resolve_wikilink_not_found(vault_dir):
    """_resolve_wikilink returns None for non-existent targets."""
    from server.vault.fs.link_parser import _resolve_wikilink

    assert _resolve_wikilink(vault_dir, "nonexistent") is None


def test_graph_extract_short_name_wikilink(vault_dir):
    """graph_extract_file creates edges for short-name wikilinks."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.db.graph_sql import graph_get_related

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "a.md").write_text("See [[MOC]] for overview.")
        (vault_dir / "notes" / "MOC.md").write_text("# MOC\n- [[a]]")

        graph_extract_file(conn, vault_dir, "notes/a.md")
        graph_extract_file(conn, vault_dir, "notes/MOC.md")

        # a.md should link to MOC.md (short name resolved)
        related = graph_get_related(conn, "notes/a.md")
        paths = [r["path"] for r in related]
        assert "notes/MOC.md" in paths

        # MOC.md should link back to a.md
        related_moc = graph_get_related(conn, "notes/MOC.md")
        paths_moc = [r["path"] for r in related_moc]
        assert "notes/a.md" in paths_moc
    finally:
        conn.close()


def test_apply_change_create_invalidates_wikilink_cache(vault_dir):
    """A create event invalidates the cached empty resolution of its filename.

    Regression for issue agent-get-related-backlinks-inconsistent: the
    module-level _wikilink_cache used to keep a stale "not found" entry for a
    filename written after a referrer was extracted, silently dropping the
    edge until a full rebuild. apply_change now pops exactly the changed
    filename's entry on create/delete/move, so the next extraction re-scans.
    Short names in a subdirectory are used so resolution goes through the
    vault-wide rglob + cache path, not the exact-path shortcut. The forward
    a→b edge is asserted directly via the edges table (graph_get_related is
    bidirectional and would pass for the wrong reason via the reverse edge).
    """
    from server.vault.db.schema import init_db
    from server.vault.fs.link_parser import _clear_wikilink_cache
    from server.vault.orchestration.file_ops import apply_change

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        # Self-contained: the module cache is process-wide, so start (and end)
        # clean to make the poisoning scenario deterministic and not leak state.
        _clear_wikilink_cache()

        # 1. Referrer extracted first; [[b]] does not exist yet, so the empty
        #    rglob result for "b.md" is cached (the poisoning).
        (vault_dir / "notes" / "a.md").write_text("See [[b]].")
        apply_change(conn, vault_dir, "notes/a.md", "created")

        # 2. Target appears; its creation is what invalidates the cached
        #    "b.md" miss (apply_change → invalidate_wikilink_filename).
        (vault_dir / "notes" / "b.md").write_text("See [[a]].")
        apply_change(conn, vault_dir, "notes/b.md", "created")

        # 3. Re-extract a as if edited; [[b]] must resolve now.
        apply_change(conn, vault_dir, "notes/a.md", "modified")

        row = conn.execute(
            """
            SELECT COUNT(*) FROM edges e
            JOIN entities s ON s.id = e.src_id
            JOIN entities d ON d.id = e.dst_id
            WHERE s.path = ? AND d.path = ?
            """,
            ("notes/a.md", "notes/b.md"),
        ).fetchone()
        assert row[0] == 1  # forward a→b edge, dropped if the miss was cached
    finally:
        conn.close()
        _clear_wikilink_cache()


def test_remove_dead_links_full_path(vault_dir):
    """remove_dead_links removes wikilinks pointing to a deleted file (full path)."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import remove_dead_links

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "target.md").write_text("# Target")
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/target]] for details.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        # Liveness check (actor separation 2026-11-15): target on disk → 0.
        assert remove_dead_links(conn, vault_dir, "notes/target.md") == 0
        assert "[[notes/target]]" in (vault_dir / "notes" / "ref.md").read_text()

        (vault_dir / "notes" / "target.md").unlink()
        count = remove_dead_links(conn, vault_dir, "notes/target.md")
        assert count == 1

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[notes/target]]" not in content
    finally:
        conn.close()


def test_remove_dead_links_short_name(vault_dir):
    """remove_dead_links removes short-name wikilinks when target is unique."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import remove_dead_links

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "unique.md").write_text("# Unique")
        (vault_dir / "notes" / "ref.md").write_text("See [[unique]] for details.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        # Liveness check (actor separation 2026-11-15): target on disk → 0.
        assert remove_dead_links(conn, vault_dir, "notes/unique.md") == 0
        assert "[[unique]]" in (vault_dir / "notes" / "ref.md").read_text()

        (vault_dir / "notes" / "unique.md").unlink()
        count = remove_dead_links(conn, vault_dir, "notes/unique.md")
        assert count == 1

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[unique]]" not in content
    finally:
        conn.close()


def test_remove_dead_links_alias(vault_dir):
    """remove_dead_links removes wikilinks with aliases."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import remove_dead_links

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "target.md").write_text("# Target")
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/target|my alias]] for details.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        # Liveness check (actor separation 2026-11-15): target on disk → 0.
        assert remove_dead_links(conn, vault_dir, "notes/target.md") == 0
        assert "[[notes/target" in (vault_dir / "notes" / "ref.md").read_text()

        (vault_dir / "notes" / "target.md").unlink()
        count = remove_dead_links(conn, vault_dir, "notes/target.md")
        assert count == 1

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[notes/target" not in content
    finally:
        conn.close()


def test_remove_dead_links_no_match(vault_dir):
    """remove_dead_links returns 0 when no references exist."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.refs import remove_dead_links

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "target.md").write_text("# Target")
        (vault_dir / "notes" / "ref.md").write_text("No links here.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        # Liveness check (actor separation 2026-11-15): target on disk → 0.
        assert remove_dead_links(conn, vault_dir, "notes/target.md") == 0

        (vault_dir / "notes" / "target.md").unlink()
        count = remove_dead_links(conn, vault_dir, "notes/target.md")
        assert count == 0
    finally:
        conn.close()


def test_expand_wikilinks_basic():
    """_expand_wikilinks converts [[target]] to plain text."""
    from server.vault.fs.link_parser import _expand_wikilinks

    assert _expand_wikilinks("See [[target]] here") == "See target here"
    assert _expand_wikilinks("See [[notes/target]] here") == "See notes target here"
    assert _expand_wikilinks("See [[notes/target|my alias]] here") == "See notes target my alias here"
    assert _expand_wikilinks("No links") == "No links"


def test_expand_wikilinks_md_extension():
    """_expand_wikilinks strips .md extension."""
    from server.vault.fs.link_parser import _expand_wikilinks

    assert _expand_wikilinks("See [[target.md]] here") == "See target here"
    assert _expand_wikilinks("See [[notes/target.md|alias]] here") == "See notes target alias here"


def test_segments_search_wikilink_target(vault_dir):
    """Segments search finds documents by wikilink target name."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import index_segments
    from server.vault.db.segments_sql import segments_search

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "target.md").write_text("# Target Doc\nContent here.")
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/target]] for details.")

        index_segments(conn, vault_dir, "notes/target.md")
        index_segments(conn, vault_dir, "notes/ref.md")

        # Search for "target" should find both docs
        results = segments_search(conn, "target")
        paths = [r["path"] for r in results]
        assert "notes/target.md" in paths
    finally:
        conn.close()


def test_segments_search_wikilink_alias(vault_dir):
    """Segments search finds documents by wikilink alias."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import index_segments
    from server.vault.db.segments_sql import segments_search

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "target.md").write_text("# Target Doc")
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/target|my special alias]] for details.")

        index_segments(conn, vault_dir, "notes/target.md")
        index_segments(conn, vault_dir, "notes/ref.md")

        # Search for the alias should find ref.md
        results = segments_search(conn, "special")
        paths = [r["path"] for r in results]
        assert "notes/ref.md" in paths
    finally:
        conn.close()


def test_apply_change_moved_updates_references(vault_dir):
    """apply_change('moved') rewrites wikilinks in other docs."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.file_ops import apply_change

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "old.md").write_bytes(b"# Old doc\n")
        (vault_dir / "notes" / "ref.md").write_bytes(b"See [[notes/old.md]] for info.\n")

        # Simulate the rename on disk, then apply the move
        (vault_dir / "notes" / "old.md").rename(vault_dir / "notes" / "new.md")
        apply_change(conn, vault_dir, "notes/new.md", "moved", source="watchdog", from_path="notes/old.md")

        content = (vault_dir / "notes" / "ref.md").read_bytes().decode()
        assert "[[notes/new.md]]" in content
        assert "[[notes/old.md]]" not in content
    finally:
        conn.close()


def test_apply_change_moved_migrates_db_indexes(vault_dir):
    """apply_change('moved') migrates files, segments and graph to the new path."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.file_ops import apply_change, index_segments, graph_extract_file

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        # Content with a heading + body so segment_markdown produces segments.
        (vault_dir / "notes" / "old.md").write_bytes(b"# Old doc\n\nSome body text.\n")
        index_segments(conn, vault_dir, "notes/old.md")
        graph_extract_file(conn, vault_dir, "notes/old.md")

        (vault_dir / "notes" / "old.md").rename(vault_dir / "notes" / "new.md")
        apply_change(conn, vault_dir, "notes/new.md", "moved", source="watchdog", from_path="notes/old.md")

        # files table: old path gone, new path present
        rows = conn.execute("SELECT path FROM files").fetchall()
        paths = {r[0] for r in rows}
        assert "notes/new.md" in paths
        assert "notes/old.md" not in paths

        # segments: migrated (old path gone, new path present)
        segs = conn.execute("SELECT path FROM segments WHERE path LIKE 'notes/%'").fetchall()
        assert {r[0] for r in segs} == {"notes/new.md"}

        # graph: entity renamed
        ents = conn.execute("SELECT name FROM entities WHERE type='doc'").fetchall()
        assert "notes/new.md" in {r[0] for r in ents}
        assert "notes/old.md" not in {r[0] for r in ents}

        # change_log: recorded as a move
        changes = [tuple(r) for r in conn.execute("SELECT op, path, old_path FROM change_log").fetchall()]
        assert ("move", "notes/new.md", "notes/old.md") in changes
    finally:
        conn.close()


def test_apply_change_moved_content_changed_logs_move_and_update(vault_dir):
    """A move-after-edit logs two records: move, then update (same source)."""
    import hashlib

    from server.vault.orchestration.file_ops import apply_change

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        old_content = b"# Old doc\n"
        new_content = b"# Old doc\n\nEdited.\n"
        (vault_dir / "notes" / "old.md").write_bytes(old_content)
        upsert_file(conn, "notes/old.md", hashlib.sha256(old_content).hexdigest(), 1000.0)

        # Move + edit on disk, then apply the move.
        (vault_dir / "notes" / "old.md").rename(vault_dir / "notes" / "new.md")
        (vault_dir / "notes" / "new.md").write_bytes(new_content)
        apply_change(conn, vault_dir, "notes/new.md", "moved", source="test", from_path="notes/old.md")

        changes = conn.execute(
            "SELECT op, path, old_path, new_hash FROM change_log ORDER BY seq"
        ).fetchall()
        assert len(changes) == 2
        # First: the move (path change).
        assert changes[0][0] == "move"
        assert changes[0][1] == "notes/new.md"
        assert changes[0][2] == "notes/old.md"
        # Second: the update (content change), carrying the new hash.
        assert changes[1][0] == "update"
        assert changes[1][1] == "notes/new.md"
        assert changes[1][3] == hashlib.sha256(new_content).hexdigest()
    finally:
        conn.close()


def test_apply_change_moved_unchanged_logs_single_move(vault_dir):
    """A pure rename (content unchanged) logs exactly one move record."""
    import hashlib

    from server.vault.orchestration.file_ops import apply_change

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        content = b"# Old doc\n"
        (vault_dir / "notes" / "old.md").write_bytes(content)
        upsert_file(conn, "notes/old.md", hashlib.sha256(content).hexdigest(), 1000.0)

        (vault_dir / "notes" / "old.md").rename(vault_dir / "notes" / "new.md")
        apply_change(conn, vault_dir, "notes/new.md", "moved", source="test", from_path="notes/old.md")

        ops = [r[0] for r in conn.execute("SELECT op FROM change_log ORDER BY seq")]
        assert ops == ["move"]
    finally:
        conn.close()


def test_apply_change_moved_plain_text_path_not_rewritten(vault_dir):
    """apply_change('moved') does NOT rewrite plain-text path references (only wikilinks)."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.file_ops import apply_change

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "old.md").write_bytes(b"# Old\n")
        (vault_dir / "notes" / "ref.md").write_bytes(b"Backup at notes/old.md\n")

        (vault_dir / "notes" / "old.md").rename(vault_dir / "notes" / "new.md")
        apply_change(conn, vault_dir, "notes/new.md", "moved", source="watchdog", from_path="notes/old.md")

        content = (vault_dir / "notes" / "ref.md").read_bytes().decode()
        # Plain text path is NOT a wikilink, so it's left unchanged
        assert "notes/old.md" in content
    finally:
        conn.close()


# --- _find_referrers tests ---

def test_find_referrers_basic(vault_dir):
    """_find_referrers returns src paths that have wikilink edges to target."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.db.graph_sql import _find_referrers

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "target.md").write_text("# Target")
        (vault_dir / "notes" / "ref1.md").write_text("See [[notes/target]]")
        (vault_dir / "notes" / "ref2.md").write_text("Also [[notes/target|alias]]")
        (vault_dir / "notes" / "unrelated.md").write_text("No links here.")

        graph_extract_file(conn, vault_dir, "notes/ref1.md")
        graph_extract_file(conn, vault_dir, "notes/ref2.md")
        graph_extract_file(conn, vault_dir, "notes/unrelated.md")

        result = _find_referrers(conn, vault_dir, "notes/target.md")
        assert sorted(result) == ["notes/ref1.md", "notes/ref2.md"]
    finally:
        conn.close()


def test_find_referrers_short_name(vault_dir):
    """_find_referrers resolves short-name targets via rglob(filename)."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.db.graph_sql import _find_referrers

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "MOC.md").write_text("# MOC")
        (vault_dir / "notes" / "ref.md").write_text("See [[MOC]]")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        # Target given as short name "MOC" — should resolve to notes/MOC.md
        result = _find_referrers(conn, vault_dir, "MOC")
        assert result == ["notes/ref.md"]
    finally:
        conn.close()


def test_find_referrers_empty_edges_fallback(vault_dir):
    """When edges table is empty, falls back to full-vault scan."""
    from server.vault.db.schema import init_db
    from server.vault.db.graph_sql import _find_referrers

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "target.md").write_text("# Target")
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/target]]")
        # Do NOT call graph_extract_file — edges is empty

        result = _find_referrers(conn, vault_dir, "notes/target.md")
        # Fallback: full scan finds ref.md (it contains the wikilink)
        assert "notes/ref.md" in result
    finally:
        conn.close()


def test_find_referrers_no_refs(vault_dir):
    """Returns empty list when edges is populated but no file links to target."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.db.graph_sql import _find_referrers

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "target.md").write_text("# Target")
        (vault_dir / "notes" / "other.md").write_text("See [[notes/other]]")
        (vault_dir / "notes" / "ref.md").write_text("No links to target.")

        # Extract other.md (has a self-wikilink → edges is non-empty)
        graph_extract_file(conn, vault_dir, "notes/other.md")
        graph_extract_file(conn, vault_dir, "notes/ref.md")

        edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        assert edge_count > 0  # ensure we're NOT in fallback mode

        result = _find_referrers(conn, vault_dir, "notes/target.md")
        assert result == []
    finally:
        conn.close()


# --- Integration tests: apply_change with edges-based ref update ---

def test_apply_change_moved_updates_refs_via_edges(vault_dir):
    """apply_change(moved) updates references using edges, not full scan."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.file_ops import apply_change

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "old.md").write_text("# Old")
        # Use full-path wikilink with .md so the regex matches old_path exactly
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/old.md]] for info.")

        # Build graph so edges exist
        graph_extract_file(conn, vault_dir, "notes/ref.md")

        # Simulate a move: old.md → docs/new.md
        (vault_dir / "docs").mkdir(exist_ok=True)
        (vault_dir / "notes" / "old.md").rename(vault_dir / "docs" / "new.md")

        apply_change(conn, vault_dir, "docs/new.md", "moved", source="test", from_path="notes/old.md")

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[docs/new.md]]" in content
        assert "[[notes/old.md]]" not in content
    finally:
        conn.close()


def test_apply_change_deleted_removes_dead_links_via_edges(vault_dir):
    """apply_change(deleted) removes dead links using edges, not full scan."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file
    from server.vault.orchestration.file_ops import apply_change

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes").mkdir(exist_ok=True)
        (vault_dir / "notes" / "target.md").write_text("# Target")
        (vault_dir / "notes" / "ref.md").write_text("See [[notes/target]] for info.")

        graph_extract_file(conn, vault_dir, "notes/ref.md")

        # Delete the target file
        (vault_dir / "notes" / "target.md").unlink()

        apply_change(conn, vault_dir, "notes/target.md", "deleted", source="test")

        content = (vault_dir / "notes" / "ref.md").read_text()
        assert "[[notes/target]]" not in content
    finally:
        conn.close()


# --- Task 1: tag extraction (frontmatter meta + heading removal) ---

def _tag_edges(conn, doc_path):
    """Return {tag_name: edge_type} for a doc's outgoing tag edges."""
    rows = conn.execute(
        "SELECT e.name, ed.type FROM edges ed "
        "JOIN entities d ON d.id = ed.src_id AND d.type = 'doc' "
        "JOIN entities e ON e.id = ed.dst_id "
        "WHERE d.name = ? AND ed.type = 'tag'",
        (doc_path,),
    ).fetchall()
    return {r[0]: r[1] for r in rows}


def _tag_entity_names(conn):
    return {r[0] for r in conn.execute("SELECT name FROM entities WHERE type = 'tag'")}


def test_extract_tags_frontmatter_inline(vault_dir):
    """frontmatter `tags: [alpha, beta]` → two doc→tag edges."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "a.md").write_bytes(
            b"---\ntags: [alpha, beta]\n---\nbody\n"
        )
        graph_extract_file(conn, vault_dir, "notes/a.md")

        assert {"alpha", "beta"} <= _tag_entity_names(conn)
        assert _tag_edges(conn, "notes/a.md") == {"alpha": "tag", "beta": "tag"}
    finally:
        conn.close()


def test_extract_tags_frontmatter_block(vault_dir):
    """frontmatter block `tags:\\n  - alpha` → doc→tag edge."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "a.md").write_bytes(
            b"---\ntags:\n  - alpha\n---\nbody\n"
        )
        graph_extract_file(conn, vault_dir, "notes/a.md")

        assert "alpha" in _tag_entity_names(conn)
        assert _tag_edges(conn, "notes/a.md") == {"alpha": "tag"}
    finally:
        conn.close()


def test_extract_tags_body_inline(vault_dir):
    """mid-sentence `#beta` in body → tag edge (current behavior preserved)."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "a.md").write_bytes(
            "body\n\nsee #beta usage here\n".encode("utf-8")
        )
        graph_extract_file(conn, vault_dir, "notes/a.md")

        assert "beta" in _tag_entity_names(conn)
        assert _tag_edges(conn, "notes/a.md") == {"beta": "tag"}
    finally:
        conn.close()


def test_extract_tags_h1_no_space_not_tag(vault_dir):
    """H1 `#标题` (no space) → no '标题' tag edge; a real body tag still extracts."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "a.md").write_bytes(
            "#标题\n\nsome body #real tag\n".encode("utf-8")
        )
        graph_extract_file(conn, vault_dir, "notes/a.md")

        assert "标题" not in _tag_entity_names(conn)
        assert _tag_edges(conn, "notes/a.md") == {"real": "tag"}
    finally:
        conn.close()


def test_extract_tags_heading_space_not_tag(vault_dir):
    """`# 标题` (heading with space) → no tag edge (regression pin)."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "a.md").write_bytes(
            "# 标题\n\nbody\n".encode("utf-8")
        )
        graph_extract_file(conn, vault_dir, "notes/a.md")

        assert "标题" not in _tag_entity_names(conn)
        assert _tag_edges(conn, "notes/a.md") == {}
    finally:
        conn.close()


def test_extract_tags_normalization(vault_dir):
    """`tags: [Alpha, \"#beta\"]` → entities alpha, beta (strip + lstrip# + lowercase)."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "a.md").write_bytes(
            b'---\ntags: [Alpha, "#beta"]\n---\nbody\n'
        )
        graph_extract_file(conn, vault_dir, "notes/a.md")

        names = _tag_entity_names(conn)
        assert "alpha" in names
        assert "beta" in names
        assert "Alpha" not in names
        assert "#beta" not in names
    finally:
        conn.close()


def test_extract_tags_reextract_idempotent(vault_dir):
    """re-extract with the tag removed → old tag edge disappears (L158 cleanup)."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "a.md").write_bytes(b"---\ntags: [alpha]\n---\nbody\n")
        graph_extract_file(conn, vault_dir, "notes/a.md")
        assert _tag_edges(conn, "notes/a.md") == {"alpha": "tag"}

        # Rewrite the doc without the tag, then re-extract the same path.
        (vault_dir / "notes" / "a.md").write_bytes(b"body with no tag\n")
        graph_extract_file(conn, vault_dir, "notes/a.md")
        assert _tag_edges(conn, "notes/a.md") == {}
    finally:
        conn.close()


def test_extract_tags_bad_frontmatter_no_crash(vault_dir):
    """malformed frontmatter (not YAML) → no exception; body tags still extracted."""
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import graph_extract_file

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        (vault_dir / "notes" / "a.md").write_bytes(
            b"---\n: : : {bad]\n---\nbody #real\n"
        )
        graph_extract_file(conn, vault_dir, "notes/a.md")  # must not raise

        assert "real" in _tag_entity_names(conn)
        assert _tag_edges(conn, "notes/a.md") == {"real": "tag"}
    finally:
        conn.close()


# --- Task 2: related BFS tag pass-through + score ---

def test_related_tag_hub_two_hop(vault_dir):
    """A #t, B #t (no direct edge) → B reachable via tag hub: score 0.5, via tag."""
    from server.vault.db.schema import init_db
    from server.vault.db.graph_sql import graph_upsert_entity, graph_add_edge, graph_get_related

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        a = graph_upsert_entity(conn, "a.md", "doc", "a.md")
        b = graph_upsert_entity(conn, "b.md", "doc", "b.md")
        t = graph_upsert_entity(conn, "t", "tag")
        graph_add_edge(conn, a, t, "tag", "a.md")
        graph_add_edge(conn, b, t, "tag", "b.md")

        results = graph_get_related(conn, "a.md")
        by_path = {r["path"]: r for r in results}
        assert "b.md" in by_path
        assert by_path["b.md"]["type"] == "tag"
        assert by_path["b.md"]["score"] == 0.5
    finally:
        conn.close()


def test_related_direct_wikilink_score(vault_dir):
    """A→B wikilink one-hop → score 0.8, type wikilink."""
    from server.vault.db.schema import init_db
    from server.vault.db.graph_sql import graph_upsert_entity, graph_add_edge, graph_get_related

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        a = graph_upsert_entity(conn, "a.md", "doc", "a.md")
        b = graph_upsert_entity(conn, "b.md", "doc", "b.md")
        graph_add_edge(conn, a, b, "wikilink", "a.md")

        results = graph_get_related(conn, "a.md")
        by_path = {r["path"]: r for r in results}
        assert "b.md" in by_path
        assert by_path["b.md"]["type"] == "wikilink"
        assert by_path["b.md"]["score"] == 0.8
    finally:
        conn.close()


def test_related_tag_not_a_result(vault_dir):
    """the tag entity itself is never a result; every result path is a doc."""
    from server.vault.db.schema import init_db
    from server.vault.db.graph_sql import graph_upsert_entity, graph_add_edge, graph_get_related

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        a = graph_upsert_entity(conn, "a.md", "doc", "a.md")
        b = graph_upsert_entity(conn, "b.md", "doc", "b.md")
        t = graph_upsert_entity(conn, "t", "tag")
        graph_add_edge(conn, a, t, "tag", "a.md")
        graph_add_edge(conn, b, t, "tag", "b.md")

        results = graph_get_related(conn, "a.md")
        paths = [r["path"] for r in results]
        assert "t" not in paths  # tag entity never emitted as a result
        assert all(p.endswith(".md") for p in paths)  # every result is a doc path
        assert "b.md" in paths
    finally:
        conn.close()


def test_related_best_path_dedup(vault_dir):
    """B reachable via wikilink (0.8) AND tag hub (0.5) → one entry, score 0.8 (max)."""
    from server.vault.db.schema import init_db
    from server.vault.db.graph_sql import graph_upsert_entity, graph_add_edge, graph_get_related

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        a = graph_upsert_entity(conn, "a.md", "doc", "a.md")
        b = graph_upsert_entity(conn, "b.md", "doc", "b.md")
        t = graph_upsert_entity(conn, "t", "tag")
        graph_add_edge(conn, a, b, "wikilink", "a.md")   # direct, 0.8
        graph_add_edge(conn, a, t, "tag", "a.md")         # tag hub
        graph_add_edge(conn, b, t, "tag", "b.md")         # B via tag hub, 0.5

        results = graph_get_related(conn, "a.md")
        b_entries = [r for r in results if r["path"] == "b.md"]
        assert len(b_entries) == 1  # deduped to one
        assert b_entries[0]["score"] == 0.8  # max wins
        assert b_entries[0]["type"] == "wikilink"
    finally:
        conn.close()


def test_related_multi_hop_decay(vault_dir):
    """A→B→C wikilink chain, hops=2 → C score 0.64 (0.8×0.8), type wikilink."""
    from server.vault.db.schema import init_db
    from server.vault.db.graph_sql import graph_upsert_entity, graph_add_edge, graph_get_related

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        a = graph_upsert_entity(conn, "a.md", "doc", "a.md")
        b = graph_upsert_entity(conn, "b.md", "doc", "b.md")
        c = graph_upsert_entity(conn, "c.md", "doc", "c.md")
        graph_add_edge(conn, a, b, "wikilink", "a.md")
        graph_add_edge(conn, b, c, "wikilink", "b.md")

        results = graph_get_related(conn, "a.md", hops=2)
        by_path = {r["path"]: r for r in results}
        assert by_path["b.md"]["score"] == 0.8
        assert by_path["c.md"]["score"] == pytest.approx(0.64, abs=1e-9)
        assert by_path["c.md"]["type"] == "wikilink"
    finally:
        conn.close()


def test_related_sorted_by_score(vault_dir):
    """multiple results are sorted by score descending."""
    from server.vault.db.schema import init_db
    from server.vault.db.graph_sql import graph_upsert_entity, graph_add_edge, graph_get_related

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        a = graph_upsert_entity(conn, "a.md", "doc", "a.md")
        b = graph_upsert_entity(conn, "b.md", "doc", "b.md")   # wikilink 0.8
        c = graph_upsert_entity(conn, "c.md", "doc", "c.md")   # related 0.7
        t = graph_upsert_entity(conn, "t", "tag")
        d = graph_upsert_entity(conn, "d.md", "doc", "d.md")   # tag hub 0.5
        graph_add_edge(conn, a, b, "wikilink", "a.md")
        graph_add_edge(conn, a, c, "related", "a.md")
        graph_add_edge(conn, a, t, "tag", "a.md")
        graph_add_edge(conn, d, t, "tag", "d.md")

        results = graph_get_related(conn, "a.md")
        scores = [r["score"] for r in results]
        assert scores == sorted(scores, reverse=True)
        by_path = {r["path"]: r for r in results}
        assert by_path["b.md"]["score"] == 0.8
        assert by_path["c.md"]["score"] == 0.7
        assert by_path["d.md"]["score"] == 0.5
    finally:
        conn.close()


def test_related_loop_via_tag(vault_dir):
    """A #t, B #t, B→A wikilink → no infinite loop; A (start) never in results."""
    from server.vault.db.schema import init_db
    from server.vault.db.graph_sql import graph_upsert_entity, graph_add_edge, graph_get_related

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        a = graph_upsert_entity(conn, "a.md", "doc", "a.md")
        b = graph_upsert_entity(conn, "b.md", "doc", "b.md")
        t = graph_upsert_entity(conn, "t", "tag")
        graph_add_edge(conn, a, t, "tag", "a.md")
        graph_add_edge(conn, b, t, "tag", "b.md")
        graph_add_edge(conn, b, a, "wikilink", "b.md")

        results = graph_get_related(conn, "a.md", hops=3)
        paths = [r["path"] for r in results]
        assert "a.md" not in paths  # start doc excluded
        assert "b.md" in paths
    finally:
        conn.close()


# --- Task 3: closed-loop e2e (frontmatter tag → get_related_docs) ---

def test_e2e_frontmatter_tag_related(vault_dir, db_conn):
    """two docs sharing a frontmatter tag → get_related_docs output has the other doc + score.

    Full extraction→query loop through the real tool ``_execute`` (LLM face
    bypassed): the index conn is the ``db_conn`` fixture, so ``get_index_conn()``
    resolves to it.
    """
    from server.agent import ToolContext
    from server.agent.tools.get_related_docs import GetRelatedDocsTool, GetRelatedDocsArgs
    from server.vault.orchestration.indexer import graph_extract_file

    (vault_dir / "notes").mkdir(exist_ok=True)
    (vault_dir / "notes" / "a.md").write_bytes(b"---\ntags: [shared]\n---\nbody A\n")
    (vault_dir / "notes" / "b.md").write_bytes(b"---\ntags: [shared]\n---\nbody B\n")

    graph_extract_file(db_conn, vault_dir, "notes/a.md")
    graph_extract_file(db_conn, vault_dir, "notes/b.md")

    tool = GetRelatedDocsTool()
    args = GetRelatedDocsArgs(path="notes/a.md")
    out = tool._execute(args, ToolContext(vault_dir=vault_dir, db_conn=db_conn))

    assert "notes/b.md" in out
    assert "score 0.50" in out


# --- shared tag names on tag-mediated related rows (doc-face chips) ---

def test_shared_tags_aggregates_multi_tag_dedup(vault_dir):
    """doc×tag 多行按 doc 聚合去重；tag 名升序；start doc 不入键。"""
    from server.vault.db.schema import init_db
    from server.vault.db.graph_sql import (
        graph_upsert_entity, graph_add_edge, graph_shared_tags)

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        a = graph_upsert_entity(conn, "a.md", "doc", "a.md")
        b = graph_upsert_entity(conn, "b.md", "doc", "b.md")
        c = graph_upsert_entity(conn, "c.md", "doc", "c.md")
        t1 = graph_upsert_entity(conn, "beta", "tag")
        t2 = graph_upsert_entity(conn, "alpha", "tag")
        graph_add_edge(conn, a, t1, "tag", "a.md")
        graph_add_edge(conn, a, t2, "tag", "a.md")
        graph_add_edge(conn, b, t1, "tag", "b.md")   # b shares both tags
        graph_add_edge(conn, b, t2, "tag", "b.md")
        graph_add_edge(conn, c, t2, "tag", "c.md")   # c shares one

        out = graph_shared_tags(conn, "a.md")
        assert out == {"b.md": ["alpha", "beta"], "c.md": ["alpha"]}
        assert "a.md" not in out  # start doc never a key
    finally:
        conn.close()


def test_shared_tags_empty_without_tag_edges(vault_dir):
    """wikilink-only doc / unknown path → {}（非 tag 中介行拿不到 tags）。"""
    from server.vault.db.schema import init_db
    from server.vault.db.graph_sql import (
        graph_upsert_entity, graph_add_edge, graph_shared_tags)

    conn = init_db(vault_dir / ".sync" / "index.db")
    try:
        a = graph_upsert_entity(conn, "a.md", "doc", "a.md")
        b = graph_upsert_entity(conn, "b.md", "doc", "b.md")
        graph_add_edge(conn, a, b, "wikilink", "a.md")

        assert graph_shared_tags(conn, "a.md") == {}
        assert graph_shared_tags(conn, "missing.md") == {}
    finally:
        conn.close()
