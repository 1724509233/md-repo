"""索引面排除回归钉（spec 2026-11-25 §4.5，v3 修正——零生产改动）。

顶层 `index/` 由 `EXCLUDED_INDEX_DIRS`（memory-runtime
v1 既有排除；旧提案区成员随区退役摘除，spec 2026-12-07）从**全量**
（`_iter_vault_md`）与**增量**（`apply_change` 经
`_is_index_excluded`）两路 segments/graph 写面排除。本文件是该既有面的行为
证明：若将来有人改坏 `EXCLUDED_INDEX_DIRS` 语义，`index/aliases.md` 会静默
入索引——词密度冠绝全库的自命中将污染 `hits=0` 台账，掐断别名表的进料回路
（§6 通道③ / §8 哨兵验收在最需要信号的失败模式下失明）。红即停：回报，勿改测试。
"""
from __future__ import annotations

from server.vault.orchestration.file_ops import apply_change
from server.vault.orchestration.indexer import rebuild_segments_all


def _seg_count(conn, path: str) -> int:
    return conn.execute(
        "SELECT count(*) FROM segments WHERE path = ?", (path,)).fetchone()[0]


def test_aliases_md_never_segmented_incremental(vault_dir, db_conn):
    p = vault_dir / "index" / "aliases.md"
    p.parent.mkdir()
    p.write_bytes("- 丢链, 断链\n".encode())
    apply_change(db_conn, vault_dir, "index/aliases.md", "created")
    assert _seg_count(db_conn, "index/aliases.md") == 0
    p.write_bytes("- 丢链, 断链, 死链\n".encode())
    apply_change(db_conn, vault_dir, "index/aliases.md", "modified")
    assert _seg_count(db_conn, "index/aliases.md") == 0


def test_aliases_md_never_segmented_full_rebuild(vault_dir, db_conn):
    (vault_dir / "index").mkdir()
    (vault_dir / "index" / "aliases.md").write_bytes("- 甲词, 乙词\n".encode())
    rebuild_segments_all(db_conn, vault_dir)
    db_conn.commit()
    assert vault_dir.joinpath("index/aliases.md").is_file()  # 文件仍在（同步面正常）
    assert _seg_count(db_conn, "index/aliases.md") == 0
