"""files table: the server-side index of vault files (path, hash, mtime)."""
from __future__ import annotations

import sqlite3


def upsert_file(conn: sqlite3.Connection, path: str, hash: str, mtime: float) -> None:
    """Insert or update a file entry in the index.

    ON CONFLICT DO UPDATE (not INSERT OR REPLACE): the write column set is
    identical, but a row-replacing upsert would wipe the invalidated flag
    (spec 2026-12-04 §3 — any caller that upserts without a following
    extraction would silently drop the mark; defensive closure).
    """
    conn.execute(
        "INSERT INTO files (path, hash, mtime) VALUES (?, ?, ?) "
        "ON CONFLICT(path) DO UPDATE SET hash=excluded.hash, mtime=excluded.mtime",
        (path, hash, mtime),
    )
    conn.commit()


def get_all_files(conn: sqlite3.Connection) -> list[dict]:
    """Return all indexed files as a list of dicts."""
    cursor = conn.execute("SELECT path, hash, mtime FROM files")
    return [
        {"path": row[0], "hash": row[1], "mtime": row[2]}
        for row in cursor.fetchall()
    ]


def get_file_mtime(conn: sqlite3.Connection, path: str) -> float | None:
    """Current indexed mtime of one file; None when files-table rowless."""
    row = conn.execute("SELECT mtime FROM files WHERE path = ?", (path,)).fetchone()
    return row[0] if row else None


def get_file_hash(conn: sqlite3.Connection, path: str) -> str | None:
    """Stored hash of one indexed file, or None when absent (card 10b sink
    of the apply_change moved-branch lookup — read helper, lock-free: safe
    to call while holding the index-write lock)."""
    row = conn.execute("SELECT hash FROM files WHERE path = ?", (path,)).fetchone()
    return row[0] if row else None


def get_mtimes(conn: sqlite3.Connection, paths: list[str]) -> dict[str, float]:
    """Stored mtimes for the given paths (2026-11-24 search 结果 mtime 挂载面,
    route-layer read helper). Paths absent from ``files`` are simply missing
    from the result dict — the caller maps absence to null. Empty input
    short-circuits to ``{}`` (never builds an empty-IN query)."""
    if not paths:
        return {}
    marks = ",".join("?" * len(paths))
    cursor = conn.execute(
        f"SELECT path, mtime FROM files WHERE path IN ({marks})", list(paths)
    )
    return {row[0]: row[1] for row in cursor.fetchall()}


def get_invalidated_flags(conn: sqlite3.Connection, paths: list[str]) -> dict[str, bool]:
    """Stored invalidated flags for the given paths (supersession 读面批量查询,
    2026-12-08 — 仿 ``get_mtimes`` 形态, 取代读面共享 helper 消费). Paths
    absent from ``files`` are simply missing from the result dict — the caller
    maps absence to False (fail-open; 盘上法源重读 fallback 是单路径面
    ``invalidated_on_disk`` 的事). Empty input short-circuits to ``{}``
    (never builds an empty-IN query)."""
    if not paths:
        return {}
    marks = ",".join("?" * len(paths))
    cursor = conn.execute(
        f"SELECT path, invalidated FROM files WHERE path IN ({marks})", list(paths)
    )
    return {row[0]: bool(row[1]) for row in cursor.fetchall()}


def delete_file(conn: sqlite3.Connection, path: str) -> None:
    """Remove a file entry from the index."""
    conn.execute("DELETE FROM files WHERE path = ?", (path,))
    conn.commit()
