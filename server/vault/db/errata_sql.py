"""Errata card projection: index.db table mapping errata cards to targets.

Spec 2026-12-04-doc-supersession-lifecycle-design §6.1: 勘误卡 frontmatter
(``target`` / ``section`` / ``errata_on``) 是法源, 本表是投影——抽取期从卡
frontmatter 归一化写入。槽键 ``(target_path, section)``：同节唯一（重复裁决
的拒绝发生在生产线 ``_merge_errata`` 槽位 pre-check; db 层 upsert 幂等
OR REPLACE——投影纪律）; ``errata_on`` 缺省 NULL（绝不造日期）。重建面：属
index.db 投影，全库重建/恢复演练须同批重建（与 supersession 表同纪律）。
"""
from __future__ import annotations

import sqlite3


def init_errata(conn: sqlite3.Connection) -> None:
    """Create the errata_index table and target index if they don't exist."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS errata_index (
            target_path TEXT NOT NULL,
            section     TEXT NOT NULL DEFAULT '',
            card_path   TEXT NOT NULL,
            errata_on   TEXT,
            PRIMARY KEY (target_path, section)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_errata_target "
        "ON errata_index(target_path)"
    )
    conn.commit()


def errata_for_target(
    conn: sqlite3.Connection, target_path: str
) -> list[sqlite3.Row]:
    """All errata cards for one target document (read-side injection consumer).

    表不承诺次序——消费方不得依赖行序。Row 按列名取用（row_factory 无关）。
    """
    return conn.execute(
        "SELECT target_path, section, card_path, errata_on FROM errata_index "
        "WHERE target_path = ?",
        (target_path,),
    ).fetchall()


def count_errata_for_target(conn: sqlite3.Connection, target_path: str) -> int:
    """One target's errata count——§6.4 消费侧：取代链回显的旧节点勘误计数
    （含死端点卡——卡是独立实体，目标消亡不减卡账）。纯 SQL（无盘 I/O）。
    """
    return conn.execute(
        "SELECT count(*) FROM errata_index WHERE target_path = ?",
        (target_path,),
    ).fetchone()[0]


def upsert_errata(
    conn: sqlite3.Connection,
    target_path: str,
    section: str,
    card_path: str,
    errata_on: str | None,
) -> None:
    """Insert one errata projection row.

    INSERT OR REPLACE——槽键唯一性与合并的唯一权威是生产线/编排层; REPLACE
    只是幂等保险（投影表可再推导，与 supersession insert_edge 同哲学）。
    No commit——抽取函数同批提交（与 supersession 同纪律）。
    """
    conn.execute(
        "INSERT OR REPLACE INTO errata_index "
        "(target_path, section, card_path, errata_on) VALUES (?, ?, ?, ?)",
        (target_path, section, card_path, errata_on),
    )


def delete_errata_for_cards(
    conn: sqlite3.Connection, card_paths: set[str]
) -> None:
    """Delete every row whose card_path is in ``card_paths`` (卡删除/改名
    重建的删除面).

    Empty set → no-op（绝不构建空 IN）。No commit——抽取函数同批提交
    （与 delete_edges_touching 同纪律）。
    """
    if not card_paths:
        return
    members = sorted(card_paths)   # 确定性 SQL，调试友好
    ph = ",".join("?" * len(members))
    conn.execute(
        f"DELETE FROM errata_index WHERE card_path IN ({ph})",
        members,
    )


def clear_errata(conn: sqlite3.Connection) -> None:
    """Wipe the table——全量重建批的 clear-first（``graph_clear`` 先例）：
    投影 = 在盘卡可推导集，离线删除的卡行（删除事件未达）同批清掉；删除
    事件是增量面，本批是全量兜底。No commit——调用方同批提交
    （``errata_rebuild_all`` 的逐文件 extract 提交 + 零卡兜底提交）。"""
    conn.execute("DELETE FROM errata_index")


def count_errata(conn: sqlite3.Connection) -> int:
    """表总行数——全量重建批（``errata_rebuild_all``）的返回值。
    纯 SQL（无盘 I/O）。表不承诺次序。"""
    return conn.execute("SELECT count(*) FROM errata_index").fetchone()[0]