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


def edges_touching(conn: sqlite3.Connection, path: str) -> list[sqlite3.Row]:
    """All rows where ``path`` is source OR target (PK + target index).

    邻域重建第①步：单文件重抽的删除面。表不承诺次序（Global Constraints）
    ——消费方不得依赖行序。Row 按列序取用（row_factory 无关）。
    """
    return conn.execute(
        "SELECT source_path, target_path, supersession_on FROM supersession "
        "WHERE source_path = ? OR target_path = ?",
        (path, path),
    ).fetchall()


def delete_edges_touching(conn: sqlite3.Connection, paths: set[str]) -> None:
    """Delete every row with either endpoint in ``paths``.

    Empty set → no-op（绝不构建空 IN）。No commit——抽取函数同批提交
    （与 graph_delete_edges_from 同纪律）。

    .. note:: 抽取面（C1/I1 修复后）的删除面已收窄为 ``delete_edges_within``
       （双端点在盘才删）；本函数保留为 db 层原语（Task 2 brief Interfaces
       产物，全量重建面候选消费方）。
    """
    if not paths:
        return
    members = sorted(paths)   # 确定性 SQL，调试友好
    ph = ",".join("?" * len(members))
    conn.execute(
        f"DELETE FROM supersession "
        f"WHERE source_path IN ({ph}) OR target_path IN ({ph})",
        [*members, *members],
    )


def delete_edges_within(conn: sqlite3.Connection, paths: set[str]) -> None:
    """Delete every row with **both** endpoints in ``paths``.

    邻域重建的删除面（C1/I1 修复）：重建能力集 = ``paths`` 中在盘文件的声明，
    而声明文件必为边端点（规范化不变量）——删除范围因此限定「双端点都在
    ``paths``」，闭包不动点下被删边的声明文件必在盘可重建。含死端点的边
    一律跳过（D18：边留表、读面死端点过滤 +「后继已删除」标注——删之会让
    frontmatter 仍宣称取代的文档被判现行权威）。空集 → no-op。No commit——
    抽取函数同批提交。
    """
    if not paths:
        return
    members = sorted(paths)   # 确定性 SQL，调试友好
    ph = ",".join("?" * len(members))
    conn.execute(
        f"DELETE FROM supersession "
        f"WHERE source_path IN ({ph}) AND target_path IN ({ph})",
        [*members, *members],
    )


def insert_edge(
    conn: sqlite3.Connection,
    source: str,
    target: str,
    supersession_on: str | None,
) -> None:
    """Insert one canonical edge.

    (source, target) 唯一性与日期合并的唯一权威是编排层 ``_merge_and_store``
    ——REPLACE 只是幂等保险（投影表可再推导，与 upsert_file 的 ON CONFLICT
    保全同哲学）。No commit——调用方同批提交。
    """
    conn.execute(
        "INSERT OR REPLACE INTO supersession "
        "(source_path, target_path, supersession_on) VALUES (?, ?, ?)",
        (source, target, supersession_on),
    )


def count_edges(conn: sqlite3.Connection) -> int:
    """边表总行数——全量重建批（``supersession_rebuild_all``）的返回值。

    纯 SQL（无盘 I/O）。SQL 驻 db 层是 R1 纪律。表不承诺次序。
    """
    return conn.execute("SELECT count(*) FROM supersession").fetchone()[0]


def successors_of(
    conn: sqlite3.Connection, path: str
) -> list[tuple[str, str | None]]:
    """``path`` 的全部出边 ``(target_path, supersession_on)``——读面链推导与
    状态查询用（Task 4 消费）。纯 SQL（无盘 I/O）。表不承诺次序。
    """
    return [
        (row[0], row[1])
        for row in conn.execute(
            "SELECT target_path, supersession_on FROM supersession "
            "WHERE source_path = ?",
            (path,),
        ).fetchall()
    ]


def set_invalidated(conn: sqlite3.Connection, path: str, invalidated: bool) -> None:
    """files 侧标记面（spec 2026-12-04 §3「invalidated 标记随抽取落 files 侧」）：
    抽取按 frontmatter ``invalidated_at`` 落/清 ``files.invalidated``。

    files 无行 → UPDATE no-op，**绝不建占位行**（hash='' 行会污染同步面）。
    SQL 落在 db 层是 R1 纪律（``.execute`` 只允许在 server/vault/db/**）；
    本模块是取代机制的 db 面，标记与边表同属抽取产物，故驻此而非 file_index。
    No commit——抽取函数同批提交。
    """
    conn.execute(
        "UPDATE files SET invalidated = ? WHERE path = ?",
        (int(bool(invalidated)), path),
    )
