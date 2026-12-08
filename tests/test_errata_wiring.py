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


# ── Task 2: errata 抽取/扫描（errata_rebuild_all / errata_extract_file + 接线）──
#
# 卡 frontmatter（target/section/errata_on）是法源，errata_index 是投影
# （spec 2026-12-04 §6.1）。卡区在 index/（EXCLUDED_INDEX_DIRS 排除面）——
# 重建批直接扫 index/errata/*.md（_iter_vault_md 不遍历），file_ops 钩子
# 在排除守卫**之外**（守卫内卡事件永不可达）。

import logging

from server.vault.orchestration.errata import (
    errata_extract_file,
    errata_rebuild_all,
)

CARD = ('---\ntarget: "{target}"\nsection: "{section}"\nerrata_on: {date}\n---\n'
        "## 矛盾\n这里有一处矛盾。\n")


def _w(vault, rel, text):
    (vault / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / rel).write_bytes(text.encode("utf-8"))   # 二进制写入（Windows 换行红线）


def _card(vault, rel, target, section="## A", date="2026-12-08"):
    _w(vault, rel, CARD.format(target=target, section=section, date=date))


def _errata_count(conn):
    return conn.execute("SELECT count(*) FROM errata_index").fetchone()[0]


def test_rebuild_all_scans_errata_cards(db_conn, vault_dir):
    # 全量扫描钉：index/errata/*.md → 行；卡区外文件不入表；返回行数；幂等。
    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    _card(vault_dir, "index/errata/c2.md", "notes/test.md", section="## B")
    _w(vault_dir, "index/entities.md", "# 实体\n")        # 机器区非卡 → 不扫
    _w(vault_dir, "notes/plain.md", "# 无 frontmatter\n")  # 非卡区 → 不扫
    assert errata_rebuild_all(db_conn, vault_dir) == 2
    expect = [("index/errata/c1.md", "2026-12-08", "## A"),
              ("index/errata/c2.md", "2026-12-08", "## B")]
    assert sorted(_rows(db_conn, "notes/test.md")) == expect
    # 幂等钉：再跑结果不变
    assert errata_rebuild_all(db_conn, vault_dir) == 2
    assert sorted(_rows(db_conn, "notes/test.md")) == expect


def test_rebuild_all_clears_rows_of_offline_cards(db_conn, vault_dir):
    # clear-first 钉（graph_rebuild_all 先例）：离线删除的卡行同批清掉——
    # 投影 = 在盘卡可推导集；删除事件是增量面，本批是全量兜底。
    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    _card(vault_dir, "index/errata/c2.md", "notes/test.md", section="## B")
    errata_rebuild_all(db_conn, vault_dir)
    (vault_dir / "index/errata/c1.md").unlink()   # 卡离线消亡（删除事件未达）
    assert errata_rebuild_all(db_conn, vault_dir) == 1
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c2.md", "2026-12-08", "## B")]


def test_extract_file_create_upserts(db_conn, vault_dir):
    # 单卡刷新（create/modify → upsert）：target 归一 + section 原样 + 日期规范串。
    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]


def test_extract_file_modify_retarget_removes_old_row(db_conn, vault_dir):
    # delete-first 钉：target 改写后旧行不残留（投影恒随法源可再推导）。
    _w(vault_dir, "notes/other.md", "# 另一篇\n")
    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    _card(vault_dir, "index/errata/c1.md", "notes/other.md")   # 人改 target
    errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    assert _rows(db_conn, "notes/test.md") == []
    assert _rows(db_conn, "notes/other.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]


def test_extract_file_delete_removes_rows(db_conn, vault_dir):
    # 卡死 = 行死（与 supersession D18 死端点留表相异——卡是法源实体）。
    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    (vault_dir / "index/errata/c1.md").unlink()
    errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    assert _rows(db_conn, "notes/test.md") == []


def test_extract_file_missing_frontmatter_skips_warns(db_conn, vault_dir, caplog):
    # 缺 frontmatter → skip + warn（可见性纪律，logger.warning）。
    _w(vault_dir, "index/errata/no-fm.md", "# 无 frontmatter\n正文。\n")
    with caplog.at_level(logging.WARNING):
        errata_extract_file(db_conn, vault_dir, "index/errata/no-fm.md")
    assert _errata_count(db_conn) == 0
    assert any("index/errata/no-fm.md" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)


def test_extract_file_missing_target_skips_warns(db_conn, vault_dir, caplog):
    # §9-4 补齐面：无 target 卡 = 未关联卡——skip + warn，不静默。
    _w(vault_dir, "index/errata/no-target.md",
       '---\nsection: "## A"\nerrata_on: 2026-12-08\n---\n# 正文\n')
    with caplog.at_level(logging.WARNING):
        errata_extract_file(db_conn, vault_dir, "index/errata/no-target.md")
    assert _errata_count(db_conn) == 0
    assert any("index/errata/no-target.md" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)


def test_extract_file_bad_yaml_skips_warns(db_conn, vault_dir, caplog):
    # frontmatter YAML 解析炸 → warn + 视为无 frontmatter（不成日志风暴）。
    _w(vault_dir, "index/errata/bad.md", "---\ntarget: [oops\n---\n# 正文\n")
    with caplog.at_level(logging.WARNING):
        errata_extract_file(db_conn, vault_dir, "index/errata/bad.md")
    assert _errata_count(db_conn) == 0
    assert any("index/errata/bad.md" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)


def test_target_full_path_preferred(db_conn, vault_dir):
    # v3 先例 §3 钉①（与 supersession target 同解析规则）：全路径优先。
    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]


def test_target_shortname_unique_fallback(db_conn, vault_dir):
    # v3 先例 §3 钉②：短名唯一 → 兜底解析（.md 补齐含）。
    # 测试直接写盘（不经 apply_change → 无 invalidate 事件）→ 清缓存防
    # 跨测试陈旧条目（test_db.py:967 / test_supersession_readside 同款）。
    from server.vault.fs.link_parser import _clear_wikilink_cache
    _clear_wikilink_cache()
    _card(vault_dir, "index/errata/c1.md", "test")
    errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]


def test_target_unresolvable_skips_warns(db_conn, vault_dir, caplog):
    # v3 先例 §3 钉③：解析不到 → warn + skip（边不静默蒸发——同纪律）。
    from server.vault.fs.link_parser import _clear_wikilink_cache
    _clear_wikilink_cache()
    _card(vault_dir, "index/errata/c1.md", "ghost.md")
    with caplog.at_level(logging.WARNING):
        errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    assert _errata_count(db_conn) == 0
    assert any("ghost.md" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)


def test_target_ambiguous_shortname_skips_warns(db_conn, vault_dir, caplog):
    # v3 先例 §3 钉④：短名歧义 → 不猜（None）+ warn + skip。
    from server.vault.fs.link_parser import _clear_wikilink_cache
    _w(vault_dir, "notes/a/test.md", "# A\n")
    _w(vault_dir, "notes/b/test.md", "# B\n")
    _clear_wikilink_cache()   # 直接写盘不经 apply_change → 手动失效陈旧条目
    _card(vault_dir, "index/errata/c1.md", "test.md")
    with caplog.at_level(logging.WARNING):
        errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    assert _errata_count(db_conn) == 0
    assert any("test.md" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)


def test_errata_on_bare_yaml_date_becomes_iso(db_conn, vault_dir):
    # YAML 裸日期（date 对象）与 ISO 串（fromisoformat 校验）同归一为规范串。
    _card(vault_dir, "index/errata/c1.md", "notes/test.md", date="2026-12-08")
    errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    _card(vault_dir, "index/errata/c2.md", "notes/test.md",
          section="## B", date='"2026-12-09"')
    errata_extract_file(db_conn, vault_dir, "index/errata/c2.md")
    assert sorted(_rows(db_conn, "notes/test.md")) == [
        ("index/errata/c1.md", "2026-12-08", "## A"),
        ("index/errata/c2.md", "2026-12-09", "## B"),
    ]


def test_errata_on_missing_is_null_with_warn(db_conn, vault_dir, caplog):
    # 绝不造日期：缺 errata_on → NULL + warn（行照常投影——只降日期级）。
    _w(vault_dir, "index/errata/c1.md",
       '---\ntarget: "notes/test.md"\nsection: "## A"\n---\n# 正文\n')
    with caplog.at_level(logging.WARNING):
        errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c1.md", None, "## A")]
    assert any("errata_on" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)


def test_errata_on_invalid_is_null_with_warn(db_conn, vault_dir, caplog):
    # 形似合法日期（2026-02-30）→ fromisoformat 挡下 → NULL + warn。
    _card(vault_dir, "index/errata/c1.md", "notes/test.md", date='"2026-02-30"')
    with caplog.at_level(logging.WARNING):
        errata_extract_file(db_conn, vault_dir, "index/errata/c1.md")
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c1.md", None, "## A")]
    assert any("errata_on" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)


def test_section_missing_defaults_empty(db_conn, vault_dir):
    # 文档级勘误：section 缺省 → ""（db 层 DEFAULT ''，与 Task 1 钉同形态）。
    _w(vault_dir, "index/errata/doc-level.md",
       '---\ntarget: "notes/test.md"\nerrata_on: 2026-12-08\n---\n# 正文\n')
    errata_extract_file(db_conn, vault_dir, "index/errata/doc-level.md")
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/doc-level.md", "2026-12-08", "")]


def test_extract_file_non_card_path_noop(db_conn, vault_dir, caplog):
    # 门控钉：非卡路径（普通笔记 / 机器区非卡 / 深层同名目录）→ 立即返回，
    # 零行零 warn（卡区门 = 顶层 index/errata/ 下 .md）。
    _card(vault_dir, "notes/sub/errata/x.md", "notes/test.md")   # 深层同名 = 用户内容
    with caplog.at_level(logging.WARNING):
        errata_extract_file(db_conn, vault_dir, "notes/test.md")
        errata_extract_file(db_conn, vault_dir, "index/entities.md")
        errata_extract_file(db_conn, vault_dir, "index/errata-notes/x.md")
        errata_extract_file(db_conn, vault_dir, "notes/sub/errata/x.md")
    assert _errata_count(db_conn) == 0
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


# ── Task 2 接线钉：ensure_indexed 两分支 + 恢复演练 + file_ops 卡事件 ──────

def test_ensure_indexed_first_run_populates_errata(db_conn, vault_dir):
    # ensure_indexed 接线钉：首跑重建批含 errata_rebuild_all（supersession 同站位）。
    from server.vault.orchestration.indexer import ensure_indexed

    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    ensure_indexed(db_conn, vault_dir)   # segments 空 → 首跑全量重建批
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]


def test_ensure_indexed_tokenizer_branch_rebuilds_errata(tmp_path, db_conn):
    # tokenizer-version 重建分支接线钉：版本失配走全量重建批时 errata 同批重抽。
    from server.vault.db.segments_sql import set_search_meta
    from server.vault.orchestration.indexer import ensure_indexed, index_segments

    _w(tmp_path, "old.md", "# Old document\n")
    _card(tmp_path, "index/errata/c1.md", "old.md")
    index_segments(db_conn, tmp_path, "old.md")        # segments 非空 → 绕开首跑分支
    set_search_meta(db_conn, "tokenizer_version", "1")  # 假装旧代 → 触发版本重建
    db_conn.commit()
    ensure_indexed(db_conn, tmp_path)
    assert _rows(db_conn, "old.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]


def test_drill_restores_errata_after_cold_loss(vault_dir):
    # 恢复演练接线钉（Task 1 评审 ⚠️① carry）：drill 冷损重建——errata_index
    # 必须同批复原（_rebuild_files_table 后 mirror 站位），否则冷恢复后卡账
    # 静默丢失（⚠️①：rebuild 钩子未落地前 drill 会把表重建成空）。
    from server.services.recovery import run_recovery_drill

    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    report = run_recovery_drill(vault_dir)
    assert report["ok"] is True

    conn = sqlite3.connect(vault_dir / ".sync" / "index.db")
    try:
        rows = [(r[0], r[1], r[2]) for r in conn.execute(
            "SELECT card_path, errata_on, section FROM errata_index")]
    finally:
        conn.close()
    assert rows == [("index/errata/c1.md", "2026-12-08", "## A")]


def test_apply_change_card_events_refresh_errata(db_conn, vault_dir):
    # file_ops 接线钉：卡区在 index/（EXCLUDED_INDEX_DIRS 排除面）——errata
    # 钩子在守卫之外；created/modified → upsert（含改 target 清旧行），
    # deleted → 行删。
    from server.vault.orchestration.file_ops import apply_change

    _w(vault_dir, "notes/other.md", "# 另一篇\n")
    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    apply_change(db_conn, vault_dir, "index/errata/c1.md", "created")
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]

    _card(vault_dir, "index/errata/c1.md", "notes/other.md")   # 改 target
    apply_change(db_conn, vault_dir, "index/errata/c1.md", "modified")
    assert _rows(db_conn, "notes/test.md") == []
    assert _rows(db_conn, "notes/other.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]

    (vault_dir / "index/errata/c1.md").unlink()
    apply_change(db_conn, vault_dir, "index/errata/c1.md", "deleted")
    assert _rows(db_conn, "notes/other.md") == []


def test_apply_change_card_moved_upserts_new_path(db_conn, vault_dir):
    # file_ops moved 分支 sibling 钉（file_ops.py:194 站位）：卡改名 → 新路径
    # 重抽，同槽键 (target, section) OR REPLACE 承接——旧 card_path 不残留。
    # （Task 6 的 move 保鲜钩子是另一站位，不在本任务。）
    from server.vault.orchestration.file_ops import apply_change

    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    apply_change(db_conn, vault_dir, "index/errata/c1.md", "created")
    (vault_dir / "index/errata/c1.md").rename(
        vault_dir / "index/errata" / "c2.md")
    apply_change(db_conn, vault_dir, "index/errata/c2.md", "moved",
                 from_path="index/errata/c1.md")
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c2.md", "2026-12-08", "## A")]


# ── Task 3 生产线接线钉：_merge_errata 物化卡 → 抽取回环 ──────────────────

def test_production_card_roundtrips_through_extraction(vault_dir, db_conn,
                                                       ledger_conn):
    """生产线 → 抽取回环钉（⚠️② 闭合的另一半）：_merge_errata 写出的
    frontmatter（target/section/errata_on）正是 errata_extract_file 消费
    的法源——物化节级卡 → 抽取 → errata_index 行 = (target, section,
    card_path, errata_on=物化日)。写面与读面同一法源，投影可再推导。
    （_merge_errata 走 ledger_conn：snapshots 表在 ledger 侧；抽取走
    db_conn：errata_index 是 index.db 投影。）"""
    from datetime import date

    from server.bgagent.executor import _merge_errata

    _merge_errata(ledger_conn, vault_dir, {
        "payload": {"target": "notes/test.md", "section": "## A",
                    "contradiction": "两注矛盾", "candidate": "现行值",
                    "rationale": "日期冲突",
                    "excerpts": [{"path": "notes/test.md", "quote": "q1"},
                                  {"path": "notes/test.md", "quote": "q2"}]},
        "source_refs": ["notes/test.md"], "actor": "proofreader",
        "run_id": "batch-test",
    })
    rel = "index/errata/test--A.md"
    assert (vault_dir / rel).is_file()
    errata_extract_file(db_conn, vault_dir, rel)
    assert _rows(db_conn, "notes/test.md") == [
        (rel, date.today().isoformat(), "## A")]
