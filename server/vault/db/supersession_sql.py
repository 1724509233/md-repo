"""Supersession edge projection: index.db table for document supersession.

Spec 2026-12-04-doc-supersession-lifecycle-design §3 存储条: frontmatter 是
法源, 本表是投影——抽取期从 ``supersedes:`` / ``superseded_by:`` 归一化写入。
方向钉死 source=被取代方（旧）→ target=继承人（新）; ``(source_path,
target_path)`` 唯一去重（新侧 supersedes + 旧侧 superseded_by 指同一对的
重复声明合并一行）; ``supersession_on`` 缺省 NULL（绝不造日期）。
重建面：属 index.db 投影，全库重建/恢复演练须同批重建。
"""
from __future__ import annotations

import sqlite3


def init_supersession(conn: sqlite3.Connection) -> None:
    """Create the supersession table and target index if they don't exist."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS supersession (
            source_path TEXT NOT NULL,
            target_path TEXT NOT NULL,
            supersession_on TEXT,
            PRIMARY KEY (source_path, target_path)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_supersession_target "
        "ON supersession(target_path)"
    )
    conn.commit()
