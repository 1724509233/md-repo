# tests/test_supersession.py
import sqlite3
import pytest

from server.vault.db.file_index import upsert_file
from server.vault.orchestration.supersession import (
    supersession_extract_file,
    supersession_rebuild_all,
)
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


# ── 修复轮 1：C1 邻域重建丢边 + I1 死端点边清除（评审官复现钉）──────────

def test_chain_edges_survive_any_endpoint_unrelated_edit(db_conn, vault_dir):
    # C1 形态 1 钉：三篇链 v1 ←v2.1←v3；编辑**任一端点**（含无关 typo 编辑）
    # 都不得截断链——单跳邻域会删掉两跳外的声明边且无重建能力（评审复现：
    # 编辑 v1 后 (v2.1,v3) 静默蒸发 → 读面判 v2.1 为现行权威 = A1 病复发）。
    _w(vault_dir, "v1.md", "# V1\n")
    _w(vault_dir, "v2.1.md", '---\nsupersedes: ["[[v1]]"]\nsupersession_on: 2026-12-01\n---\n# V2.1\n')
    _w(vault_dir, "v3.md", '---\nsupersedes: ["[[v2.1]]"]\nsupersession_on: 2026-12-02\n---\n# V3\n')
    supersession_extract_file(db_conn, vault_dir, "v2.1.md")
    supersession_extract_file(db_conn, vault_dir, "v3.md")
    chain = sorted([("v1.md", "v2.1.md", "2026-12-01"),
                    ("v2.1.md", "v3.md", "2026-12-02")])
    assert sorted(_edge_rows(db_conn)) == chain
    # 逐端点无关 typo 编辑（声明原样），每步后全链边必须存活
    _w(vault_dir, "v1.md", "# V1 typo fix\n")
    supersession_extract_file(db_conn, vault_dir, "v1.md")
    assert sorted(_edge_rows(db_conn)) == chain
    _w(vault_dir, "v2.1.md", '---\nsupersedes: ["[[v1]]"]\nsupersession_on: 2026-12-01\n---\n# V2.1 typo\n')
    supersession_extract_file(db_conn, vault_dir, "v2.1.md")
    assert sorted(_edge_rows(db_conn)) == chain
    _w(vault_dir, "v3.md", '---\nsupersedes: ["[[v2.1]]"]\nsupersession_on: 2026-12-02\n---\n# V3 typo\n')
    supersession_extract_file(db_conn, vault_dir, "v3.md")
    assert sorted(_edge_rows(db_conn)) == chain

def test_new_declaration_to_hub_preserves_existing_edge(db_conn, vault_dir):
    # C1 形态 2 钉：集线器 G 已有出边 (G,F)（F 声明 supersedes G）；H **首次**
    # 落 superseded_by 声明 → 不得摧毁 (G,F)（写一条新声明即摧毁集线器既有边
    # = 评审复现的第二形态）。
    _w(vault_dir, "G.md", "# G\n")
    _w(vault_dir, "F.md", '---\nsupersedes: ["[[G]]"]\nsupersession_on: 2026-12-03\n---\n# F\n')
    supersession_extract_file(db_conn, vault_dir, "F.md")
    assert _edge_rows(db_conn) == [("G.md", "F.md", "2026-12-03")]
    _w(vault_dir, "H.md", '---\nsuperseded_by: ["[[G]]"]\nsupersession_on: 2026-12-04\n---\n# H\n')
    supersession_extract_file(db_conn, vault_dir, "H.md")
    assert sorted(_edge_rows(db_conn)) == sorted([
        ("G.md", "F.md", "2026-12-03"),
        ("H.md", "G.md", "2026-12-04")])

def test_merge_date_survives_cross_declaration_neighbor_edit(db_conn, vault_dir):
    # 承重钉（方案 A 的全量重存健全性）：X—Y 双侧声明不同日期 → 合并取较早；
    # 随后编辑与 X 相连的 P（无关）→ 重抽不得把 (X,Y) 的合并日期覆写回单侧。
    # 旧单跳算法在此也丢合并值（Y ∉ P → 单侧重存覆写）；闭包保证双侧同批重抽。
    _w(vault_dir, "X.md", '---\nsuperseded_by: ["[[Y]]", "[[P]]"]\nsupersession_on: 2026-12-05\n---\n# X\n')
    _w(vault_dir, "Y.md", '---\nsupersedes: ["[[X]]"]\nsupersession_on: 2026-12-01\n---\n# Y\n')
    _w(vault_dir, "P.md", '---\nsupersedes: ["[[X]]"]\nsupersession_on: 2026-12-03\n---\n# P\n')
    supersession_extract_file(db_conn, vault_dir, "X.md")
    assert ("X.md", "Y.md", "2026-12-01") in _edge_rows(db_conn)   # 合并取较早
    _w(vault_dir, "P.md", '---\nsupersedes: ["[[X]]"]\nsupersession_on: 2026-12-03\n---\n# P typo\n')
    supersession_extract_file(db_conn, vault_dir, "P.md")
    assert ("X.md", "Y.md", "2026-12-01") in _edge_rows(db_conn)   # 未被单侧覆写

def test_dead_endpoint_edge_survives_declarer_edit(db_conn, vault_dir):
    # I1 钉（D18 边留表）：X 声明 superseded_by [[F]] → 边 (X,F)；F 被删后
    # X 任一次编辑，(X,F) 必须仍留表——读面靠它做「后继已删除」标注；
    # 删边会让 frontmatter 明写已被取代的 X 被判现行权威。
    _w(vault_dir, "X.md", '---\nsuperseded_by: ["[[F]]"]\nsupersession_on: 2026-12-05\n---\n# X\n')
    _w(vault_dir, "F.md", "# F\n")
    supersession_extract_file(db_conn, vault_dir, "X.md")
    assert _edge_rows(db_conn) == [("X.md", "F.md", "2026-12-05")]
    (vault_dir / "F.md").unlink()
    supersession_extract_file(db_conn, vault_dir, "X.md")   # F 删后 X 任一次编辑
    assert _edge_rows(db_conn) == [("X.md", "F.md", "2026-12-05")]   # 边留表


# ── Task 3: 重建批（supersession_rebuild_all + ensure_indexed 两分支 + 恢复演练）──

def test_rebuild_all_restores_edges_and_marks(db_conn, vault_dir):
    # 同批纪律钉（spec §3 重建面）：supersession 是 index.db 投影，全量重建
    # 须同批复原。冷损模拟 = 清边表 + 清标记（files 行保留——等价 drill
    # reseed 后）→ supersession_rebuild_all → 边与 files.invalidated 全部复原；
    # 幂等：再跑一次结果不变。
    _w(vault_dir, "old.md", "# Old document\n")
    _w(vault_dir, "new.md", FRONT.format(target="old.md", date="2026-12-08"))
    _w(vault_dir, "inv.md", "---\ninvalidated_at: 2026-12-08\n---\n# Invalidated note\n")
    upsert_file(db_conn, "inv.md", "h-inv", 1.0)
    for p in ("old.md", "new.md", "inv.md"):
        supersession_extract_file(db_conn, vault_dir, p)
    assert _edge_rows(db_conn) == [("old.md", "new.md", "2026-12-08")]
    assert db_conn.execute(
        "SELECT invalidated FROM files WHERE path='inv.md'").fetchone()[0] == 1
    # 冷损：清边表 + 清标记
    db_conn.execute("DELETE FROM supersession")
    db_conn.execute("UPDATE files SET invalidated=0")
    db_conn.commit()
    assert supersession_rebuild_all(db_conn, vault_dir) == 1   # 返回边数
    assert _edge_rows(db_conn) == [("old.md", "new.md", "2026-12-08")]
    assert db_conn.execute(
        "SELECT invalidated FROM files WHERE path='inv.md'").fetchone()[0] == 1
    # 幂等钉：再跑一次，边与标记不变
    assert supersession_rebuild_all(db_conn, vault_dir) == 1
    assert _edge_rows(db_conn) == [("old.md", "new.md", "2026-12-08")]
    assert db_conn.execute(
        "SELECT invalidated FROM files WHERE path='inv.md'").fetchone()[0] == 1

def test_rebuild_after_reseed_restores_marks(db_conn, vault_dir):
    # 顺序契约钉（Review Focus #3）：invalidated 标记只落在**已存在**的 files
    # 行上（extract 步⑥ UPDATE no-op 语义）。颠倒序（先抽取后播种）→ 标记
    # 丢失；正确序（先播种后抽取）→ 标记落行。
    # ⇒ 契约：drill 里 supersession_rebuild_all 必须在 _rebuild_files_table 之后。
    _w(vault_dir, "inv.md", "---\ninvalidated_at: 2026-12-08\n---\n# Invalidated note\n")
    # 颠倒序（反例钉）：先抽取（files 无行 → UPDATE no-op），后播种 → 标记丢
    supersession_extract_file(db_conn, vault_dir, "inv.md")
    upsert_file(db_conn, "inv.md", "h1", 1.0)
    assert db_conn.execute(
        "SELECT invalidated FROM files WHERE path='inv.md'").fetchone()[0] == 0
    # 正确序：播种先行，抽取（再抽）在后 → 标记落行
    supersession_extract_file(db_conn, vault_dir, "inv.md")
    assert db_conn.execute(
        "SELECT invalidated FROM files WHERE path='inv.md'").fetchone()[0] == 1

def test_ensure_indexed_tokenizer_branch_rebuilds_supersession(tmp_path, db_conn):
    # tokenizer-version 重建分支接线钉：版本失配走全量重建批时 supersession
    # 同批重抽（边复原），且 meta 后写序不变（重建提交后才 bump）。
    from server.vault.db.segments_sql import get_search_meta, set_search_meta
    from server.vault.fs.segmenter import TOKENIZER_VERSION
    from server.vault.orchestration.indexer import ensure_indexed, index_segments

    _w(tmp_path, "old.md", "# Old document\n")
    _w(tmp_path, "new.md", FRONT.format(target="old.md", date="2026-12-08"))
    index_segments(db_conn, tmp_path, "new.md")       # segments 非空 → 绕开首跑分支
    set_search_meta(db_conn, "tokenizer_version", "1")  # 假装旧代 → 触发版本重建分支
    db_conn.commit()
    ensure_indexed(db_conn, tmp_path)
    assert _edge_rows(db_conn) == [("old.md", "new.md", "2026-12-08")]
    assert get_search_meta(db_conn, "tokenizer_version") == TOKENIZER_VERSION

def test_drill_restores_supersession_after_reseed(vault_dir):
    # drill 接线钉：ensure_indexed 首跑重建发生在 files reseed **之前**
    # （标记无处落），recovery drill 必须在 _rebuild_files_table 之后
    # 重跑 supersession_rebuild_all——否则冷恢复后 invalidated 标记静默丢失。
    from server.services.recovery import run_recovery_drill

    _w(vault_dir, "old.md", "# Old document\n")
    _w(vault_dir, "new.md", FRONT.format(target="old.md", date="2026-12-08"))
    _w(vault_dir, "inv.md", "---\ninvalidated_at: 2026-12-08\n---\n# Invalidated note\n")

    report = run_recovery_drill(vault_dir)
    assert report["ok"] is True

    conn = sqlite3.connect(vault_dir / ".sync" / "index.db")
    try:
        rows = [(r[0], r[1], r[2]) for r in conn.execute(
            "SELECT source_path, target_path, supersession_on FROM supersession")]
        inv = conn.execute(
            "SELECT invalidated FROM files WHERE path='inv.md'").fetchone()
    finally:
        conn.close()
    assert rows == [("old.md", "new.md", "2026-12-08")]
    assert inv is not None and inv[0] == 1
