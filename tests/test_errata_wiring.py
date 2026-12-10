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


# ── Task 4 生产线接线钉：_apply_errata 直改 → change_log 归因回环 ──────────
# （ruling 9：旧「物化卡 → 抽取回环」钉随卡模型退役——_merge_errata 不再
# 存在；直改模型的接缝 = 节整换 + batch_id=proposal:<id> 归因。）

def test_production_errata_direct_edit_books_proposal_batch(vault_dir, db_conn,
                                                            ledger_conn):
    """生产线直改钉（spec 2026-12-09 §3.2 写纪律）：_apply_errata 新式
    payload → 目标节 [标题行, 最后命中行] 整换（逐字节，周围空行原样保留）
    + register 前置归因 batch_id=proposal:<id>——修订历史面（Task 14）以
    此键 join change_log；run_id 已在提案行上（裁决 4）。
    （_apply_errata 走 ledger_conn：snapshots 表在 ledger 侧；消费侧记账走
    db_conn：change_log 在 index 侧。）"""
    from server.bgagent.executor import _apply_errata

    _w(vault_dir, "notes/test.md", "# Test\n\n## A\n\nold body\n")
    out = _apply_errata(ledger_conn, vault_dir, {
        "id": 42,
        "payload": {"target": "notes/test.md", "section": "## A",
                    "section_current": "## A\n\nold body",
                    "section_revised": "## A\n\nnew body\n",
                    "contradiction": "两注矛盾", "candidate": "现行值",
                    "rationale": "日期冲突",
                    "excerpts": [{"path": "notes/test.md", "quote": "q1"},
                                  {"path": "notes/test.md", "quote": "q2"}]},
        "source_refs": ["notes/test.md"], "actor": "proofreader",
        "run_id": "batch-test",
    })
    assert out == "applied"
    # 逐字节：revised 自带尾换行 → 其空行元素插在周围空行之前（裁决 7）。
    assert (vault_dir / "notes/test.md").read_bytes() == (
        "# Test\n\n## A\n\nnew body\n\n".encode("utf-8"))
    # 归因回环：消费侧记账 = (executor, proposal:42)——batch_id 非 run_id。
    attribution = simulate_consumer(db_conn, vault_dir, "notes/test.md",
                                    "modified")
    assert attribution == ("executor", "proposal:42", False)


# ── Task 4: read_doc 内联勘误注入（spec §6.2）──────────────────────────────
#
# 读面第一个消费者：errata_for_target → 勘误块内联注入目标节之后（补丁贴着
# 被修内容）。与 Plan 1 取代横幅（头部通知、<content> 之前）相异——同文件两
# 机制不混同。锚失效（节改名/删除）→ 文末机械降档 +「锚点未定位」标注（非
# R4 所禁存活校验子系统）。offset/limit best-effort：行段读含注入点才得注入
# （用户已确认块级粒度——已知交互非 bug，preflight ruling 2026-12-08）。

from server.agent.tools.read_doc import ReadDocTool
from server.agent.tools.tool import ToolContext
from server.vault.db.supersession_sql import insert_edge


def _card_file(vault, rel, target, section="## A", date="2026-12-08",
               candidate="现行值 Y", basis="[[notes/src.md]]"):
    """裁决书形态卡（_merge_errata 物化产物同形态）：frontmatter 法源 +
    裁决节（现行值 + 确权日期 + 依据）+ 矛盾摘录（证据附录，降档核对用）。"""
    _w(vault, rel,
       '---\ntarget: "%s"\nsection: "%s"\nerrata_on: %s\n---\n\n'
       "## 裁决\n\n"
       f"⚠️ 本节已过时。现行：{candidate}（确权于 {date}，依据 {basis}）\n\n"
       "## 矛盾\n矛盾描述\n\n"
       "摘录 A（notes/a.md）：q1\n摘录 B（notes/b.md）：q2\n"
       % (target, section, date))


def _read(vault_dir, db_conn, path, **kw):
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    return tool.call({"path": path, **kw}, ctx)


DOC_TWO_SECTIONS = "# Doc\n\n## A\n\nold wrong value\n\n## B\n\nother content\n"


def test_read_doc_injects_errata_after_target_section(vault_dir, db_conn):
    # target=本文档、section=本文档某节 → 块注入该节内容之后（贴着
    # "old wrong value"）、"## B" 之前；措辞 = 效力序声明（spec §6.2 逐字）
    # + 卡现行值 + 卡指针。无取代声明 → 头部无横幅（两机制不混同）。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    out = _read(vault_dir, db_conn, "notes/doc.md")
    lines = out.splitlines()
    assert lines[1] == "<content>"          # 取代横幅不受扰（本 doc 无声明）
    idx_block = next(i for i, ln in enumerate(lines)
                     if "以下为已确权勘误，效力先于正文" in ln)
    idx_a = next(i for i, ln in enumerate(lines) if "old wrong value" in ln)
    idx_b = next(i for i, ln in enumerate(lines) if "## B" in ln)
    assert idx_a < idx_block < idx_b        # 注入位：节 A 之后、节 B 之前
    assert any("现行：现行值 Y" in ln for ln in lines)   # 现行值来自卡裁决节
    assert any("index/errata/c1.md" in ln for ln in lines)  # 卡指针（证据附录在卡）
    assert not any("锚点未定位" in ln for ln in lines)   # 锚命中 → 无降档标注


def test_read_doc_anchor_missing_degrades_to_end(vault_dir, db_conn):
    # 节改名/删除（heading 找不到）→ 注入落文末 +「锚点未定位」标注（机械
    # 降档不淘汰，§6.2）；标注点名声明节（读者知道找的是什么）；现行值不随
    # 降档丢失。
    _w(vault_dir, "notes/doc.md", "# Doc\n\n## Renamed\n\nnew content\n")
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    out = _read(vault_dir, db_conn, "notes/doc.md")
    lines = out.splitlines()
    idx_note = next(i for i, ln in enumerate(lines) if "锚点未定位" in ln)
    idx_last = next(i for i, ln in enumerate(lines) if "new content" in ln)
    assert idx_note > idx_last              # 文末降档（正文最后一行之后）
    assert '"## A"' in lines[idx_note]     # 声明节点名
    assert any("现行：现行值 Y" in ln for ln in lines)


def test_read_doc_no_errata_no_injection(vault_dir, db_conn):
    # 无勘误 → 无注入（现行为不变）：无声明行、无锚标注；<content> 紧跟
    # File 头行（Plan 1 取代横幅形态不受扰）。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    out = _read(vault_dir, db_conn, "notes/doc.md")
    assert "已确权勘误" not in out
    assert "锚点未定位" not in out
    assert out.splitlines()[1] == "<content>"


def test_read_doc_errata_coexists_with_supersession_banner(vault_dir, db_conn):
    # 同文件两机制不混同：取代横幅 = 头部通知（File 头行后、<content> 前，
    # Plan 1 形态不动）；勘误块 = 正文内联（目标节之后）。同读并存各就各位。
    _w(vault_dir, "notes/new.md", "# New\n")
    _w(vault_dir, "notes/old.md",
       '---\nsuperseded_by: ["[[new.md]]"]\nsupersession_on: 2026-12-01\n---\n'
       "# Old\n\n## A\n\nlegacy content\n")
    insert_edge(db_conn, "notes/old.md", "notes/new.md", "2026-12-01")
    _card_file(vault_dir, "index/errata/c1.md", "notes/old.md", "## A")
    upsert_errata(db_conn, "notes/old.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    out = _read(vault_dir, db_conn, "notes/old.md")
    lines = out.splitlines()
    assert lines[0].startswith("File: notes/old.md (")
    # 横幅逐字来自 helper（echo_line + resolve_chain display），位置不变；
    # 链上旧节点携 §6.4 勘误计数标记（本夹具 old 恰有 1 张卡——交界回显
    # 生效，计数标记不扰横幅位置与勘误块内联注入）。
    assert lines[1] == ("[已被 notes/new.md 取代（2026-12-01）] "
                        "链：notes/old.md（携带 1 条已确权勘误） → "
                        "notes/new.md（现行）")
    assert lines[2] == "<content>"
    idx_block = next(i for i, ln in enumerate(lines)
                     if "以下为已确权勘误，效力先于正文" in ln)
    idx_legacy = next(i for i, ln in enumerate(lines) if "legacy content" in ln)
    assert idx_block > idx_legacy          # 勘误块内联在节 A 后（非头部）


def test_read_doc_doc_level_errata_no_anchor_note(vault_dir, db_conn):
    # section=""（文档级勘误）→ 注入文末，但无「锚点未定位」标注——本就
    # 无锚可声明（降档标注只属于「声明了节却找不到」）。
    _w(vault_dir, "notes/doc.md", "# Doc\n\nbody line\n")
    _card_file(vault_dir, "index/errata/doc.md", "notes/doc.md", section="")
    upsert_errata(db_conn, "notes/doc.md", "", "index/errata/doc.md", None)
    out = _read(vault_dir, db_conn, "notes/doc.md")
    lines = out.splitlines()
    idx_block = next(i for i, ln in enumerate(lines)
                     if "以下为已确权勘误，效力先于正文" in ln)
    idx_body = next(i for i, ln in enumerate(lines) if "body line" in ln)
    assert idx_block > idx_body            # 文末
    assert not any("锚点未定位" in ln for ln in lines)


def test_read_doc_partial_read_best_effort(vault_dir, db_conn):
    # offset/limit best-effort（preflight ruling）：doc 9 行，节 A 止于第 5
    # 行（"old value"），注入点 = 第 5 行后。全文读必得；行段读含注入点才得。
    _w(vault_dir, "notes/doc.md",
       "# Doc\n\n## A\n\nold value\n\n## B\n\nother\n")
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    assert "已确权勘误" in _read(vault_dir, db_conn, "notes/doc.md")
    # 行段含注入点（lines 5-6）→ 注入
    out = _read(vault_dir, db_conn, "notes/doc.md", offset=5, limit=2)
    assert "已确权勘误" in out
    # 行段不含注入点（lines 7-8，在注入点之后）→ 不注入（已知交互非 bug）
    out = _read(vault_dir, db_conn, "notes/doc.md", offset=7, limit=2)
    assert "已确权勘误" not in out


def test_read_doc_truncation_beyond_cut_skips_injection(vault_dir, db_conn):
    # 字符预算截断先于注入点 → 补丁不达（best-effort 的截断边界）。
    _w(vault_dir, "notes/doc.md",
       "# Doc\n\n" + "x" * 200 + "\n\n## A\n\ntail\n")
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn,
                      read_doc_max_chars=50)
    out = tool.call({"path": "notes/doc.md"}, ctx)
    assert "[truncated" in out             # 截断确实发生（预算 50 < 填充行）
    assert "已确权勘误" not in out          # 注入点（文末节 A）被截走


def test_read_doc_missing_card_fails_open(vault_dir, db_conn):
    # 投影行陈旧（卡离线消亡、行未清）→ 跳过该卡（fail-open）不炸；内容
    # 照旧（下轮重建批清行——读面不为陈旧投影崩溃）。
    _w(vault_dir, "notes/doc.md", "# Doc\n\n## A\n\nbody\n")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/gone.md", None)
    out = _read(vault_dir, db_conn, "notes/doc.md")
    assert "已确权勘误" not in out
    assert "body" in out


def test_read_doc_section_form_converges(vault_dir, db_conn):
    # section 自由形态收敛（ErrataPayload 只约束 str）：裸文本 "A" 与面包屑
    # "Doc2 > Deep"（segments heading_path 形态）都命中 "## A"/"## Deep"
    # heading——照常注入，无降档。
    _w(vault_dir, "notes/doc.md", "# Doc\n\n## A\n\nbody A\n")
    _card_file(vault_dir, "index/errata/c-bare.md", "notes/doc.md", "A")
    upsert_errata(db_conn, "notes/doc.md", "A",
                  "index/errata/c-bare.md", None)
    out = _read(vault_dir, db_conn, "notes/doc.md")
    assert "已确权勘误" in out
    assert not any("锚点未定位" in ln for ln in out.splitlines())

    _w(vault_dir, "notes/doc2.md", "# Doc2\n\n## Deep\n\nbody B\n")
    _card_file(vault_dir, "index/errata/c-bc.md", "notes/doc2.md",
               "Doc2 > Deep")
    upsert_errata(db_conn, "notes/doc2.md", "Doc2 > Deep",
                  "index/errata/c-bc.md", None)
    out2 = _read(vault_dir, db_conn, "notes/doc2.md")
    assert "已确权勘误" in out2
    assert not any("锚点未定位" in ln for ln in out2.splitlines())


def test_read_doc_multiple_errata_deterministic_order(vault_dir, db_conn):
    # 多卡并存（不同节）→ 全注入；表不承诺行序 → 输出按 (section, card_path)
    # 升序确定（写库序反转也不影响呈现序）。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    _card_file(vault_dir, "index/errata/c-a.md", "notes/doc.md", "## A",
               candidate="值 A")
    _card_file(vault_dir, "index/errata/c-b.md", "notes/doc.md", "## B",
               candidate="值 B")
    upsert_errata(db_conn, "notes/doc.md", "## B",
                  "index/errata/c-b.md", None)   # 先写 B（反序）
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c-a.md", None)
    out = _read(vault_dir, db_conn, "notes/doc.md")
    lines = out.splitlines()
    idx_a = next(i for i, ln in enumerate(lines) if "现行：值 A" in ln)
    idx_b = next(i for i, ln in enumerate(lines) if "现行：值 B" in ln)
    idx_sec_b = next(i for i, ln in enumerate(lines) if "## B" in ln)
    # A 块贴节 A 内容（"## B" 前），B 块贴节 B 内容（文末）
    assert idx_a < idx_sec_b < idx_b


def test_read_doc_unwired_conn_no_injection(vault_dir):
    # conn 未接线 → fail-open 无注入（取代回显同形态）——不炸。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir)   # db_conn=None
    out = tool.call({"path": "notes/doc.md"}, ctx)
    assert "已确权勘误" not in out
    assert "old wrong value" in out


# ── 评审 fix round 1（Important #1）：块行分离钉 ────────────────────────────
#
# 评审复现：块元素（声明/现行值/卡指针）无换行符，"".join(shown_lines) 把
# 块熔成一条畸形行，并把下一文件编号行前缀（"6: "）与 </content> 闭标签
# 粘上块尾——agent 编辑依赖的编号行契约被打碎。既有 11 钉全是 substring/
# 行索引断言，在熔合行上同样通过；本节钉补形态断言：块行独立成行 + 块后
# 一行编号前缀完好 + </content> 独立。

import re

_NUMBERED_LINE_RE = re.compile(r"^\d+: ")


def test_read_doc_injected_block_lines_stay_separate(vault_dir, db_conn):
    # 文中间注入：块三元素各自独立成行；块后下一文件编号行保持 "^\d+: "
    # 前缀（不被粘连）；</content> 独立。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    out = _read(vault_dir, db_conn, "notes/doc.md")
    lines = out.splitlines()
    # 声明行独立成行（未与现行值行熔合）
    assert "[以下为已确权勘误，效力先于正文]" in lines
    # 现行值行独立（未与卡指针行熔合）
    assert any("现行：现行值 Y" in ln for ln in lines
               if "勘误卡" not in ln and "以下为" not in ln)
    # 卡指针行独立成行，且下一行是文件编号行（前缀完好）
    idx_ptr = next(i for i, ln in enumerate(lines)
                   if ln.startswith("[勘误卡 index/errata/c1.md"))
    assert _NUMBERED_LINE_RE.match(lines[idx_ptr + 1]), \
        f"编号行前缀被粘连: {lines[idx_ptr + 1]!r}"
    # </content> 独立成行
    assert "</content>" in lines


def test_read_doc_degraded_block_not_glued_to_content_tag(vault_dir, db_conn):
    # 文末降档注入：块末行不得与 </content> 粘连（评审第二复现形态）——
    # </content> 独立成行；声明行独立。
    _w(vault_dir, "notes/doc.md", "# Doc\n\n## Renamed\n\nnew content\n")
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    out = _read(vault_dir, db_conn, "notes/doc.md")
    lines = out.splitlines()
    assert "</content>" in lines          # 独立成行（未粘在块尾）
    idx_ptr = next(i for i, ln in enumerate(lines)
                   if ln.startswith("[勘误卡 index/errata/c1.md"))
    assert lines[idx_ptr + 1] == "</content>"
    assert "[以下为已确权勘误，效力先于正文]" in lines


# ── Task 5: grounded 证据集扩展（spec §6.2 连带必修）───────────────────────
#
# read_doc 注入勘误块后，勘误卡路径随 meta["paths"] 上报 → 运行体既有一行
# lift（runtime.py: meta.paths → agent.evidence_paths）收录 → agent 引勘误
# 现行值时 citation grounded == in_evidence，修「引用现行值被判无事实依据」
# 误报放大。只计实际注入的块：best-effort（行段读/截断）未达注入点 → 卡
# 内容未进上下文 → 不 lift（证据集 = 实际呈现，非投影行全集）。


def test_read_doc_injected_errata_card_in_meta_paths(vault_dir, db_conn):
    # 全文读注入 → meta.paths = [目标文档, 勘误卡]（目标在前、卡在后；
    # 运行体按 paths 逐条 lift 进 evidence_paths）。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"path": "notes/doc.md"}, ctx)
    assert "已确权勘误" in out                    # 注入确实发生（钉的前提）
    assert ctx.last_meta["paths"] == ["notes/doc.md", "index/errata/c1.md"]


def test_read_doc_no_errata_meta_paths_unchanged(vault_dir, db_conn):
    # 无勘误（conn 已接线但无行）→ meta.paths 保持原形态 [目标文档]——
    # 既有钉（test_recall_feedback::test_read_doc_meta_paths 等）不得回归。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    tool.call({"path": "notes/doc.md"}, ctx)
    assert ctx.last_meta["paths"] == ["notes/doc.md"]


def test_read_doc_partial_read_missing_injection_point_no_card_lift(vault_dir, db_conn):
    # best-effort 边界：行段读不含注入点（lines 7-8 在注入点之后）→ 块未
    # 注入 → 卡内容未进上下文 → 卡路径不 lift。
    _w(vault_dir, "notes/doc.md",
       "# Doc\n\n## A\n\nold value\n\n## B\n\nother\n")
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"path": "notes/doc.md", "offset": 7, "limit": 2}, ctx)
    assert "已确权勘误" not in out
    assert ctx.last_meta["paths"] == ["notes/doc.md"]


# 运行体级钉的假流式客户端（pattern：tests/test_egress_runtime.py）

import asyncio
from types import SimpleNamespace

from server.agent.agent import Agent
from server.agent.runtime import LoopRuntime
from server.agent.spec import AgentSpec
from server.agent.tools import TOOL_REGISTRY
from server.core.types import ModelConfig


def _chunk(content=None, tool_calls=None):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(delta=delta)
    return SimpleNamespace(usage=None, choices=[choice])


def _tc(index, id, name, arguments):
    return SimpleNamespace(
        index=index, id=id,
        function=SimpleNamespace(name=name, arguments=arguments))


def _astream(chunks):
    async def gen():
        for c in chunks:
            yield c
    return gen()


def _install_fake_client(monkeypatch, streams):
    state = {"i": 0}

    class _Completions:
        async def create(self, **kwargs):
            item = streams[state["i"]]
            state["i"] += 1
            return item

    class _Client:
        def __init__(self, **kw):
            self.chat = SimpleNamespace(completions=_Completions())

    monkeypatch.setattr("server.agent.runtime.AsyncOpenAI", _Client)


def test_errata_card_citation_grounded_after_read(vault_dir, db_conn, monkeypatch):
    # 端到端钉（§6.2 误报修复本体）：read_doc 注入勘误块 → 运行体把卡路径
    # lift 进 agent.evidence_paths → 答案引勘误卡现行值 → citation
    # grounded == in_evidence（修复前：ungrounded 误报）。对照钉：同答案里
    # 未读的文档仍 ungrounded（grounding 有判别力，非全过 vacuous）。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    _w(vault_dir, "notes/other.md", "# Other\n\nunread content\n")
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    streams = [
        _astream([_chunk(tool_calls=[
            _tc(0, id="c1", name="read_doc",
                arguments='{"path": "notes/doc.md"}')])]),
        _astream([_chunk(content=(
            "现行值以勘误卡为准：[[index/errata/c1]]。"
            "原文见 [[notes/doc]]。对照 [[notes/other]] 未读。"))]),
    ]
    _install_fake_client(monkeypatch, streams)
    spec = AgentSpec(
        system_prompt="test",
        model=ModelConfig(model_id="m", base_url="http://x"),
        tools=[TOOL_REGISTRY["read_doc"]],
        max_rounds=3,
        vault_dir=vault_dir,
        db_conn=db_conn,
    )
    agent = Agent(spec, runtime=LoopRuntime())

    async def go():
        return [e async for e in agent.chat("go")]
    events = asyncio.run(go())

    # 运行体 lift：勘误卡路径进会话证据集（既有 meta.paths → evidence 机制）
    assert "index/errata/c1.md" in agent.evidence_paths
    done = [e for e in events if e.type == "done"][-1]
    cites = {c["path"]: c for c in done.data["citations"]}
    # 勘误卡引用 → in_evidence（修复前为 ungrounded——§6.2 误报放大点）
    assert cites["index/errata/c1.md"]["grounded"] == "in_evidence"
    assert cites["index/errata/c1.md"]["exists"] == "ok"
    # 目标文档引用 → in_evidence（既有 lift 不回归）
    assert cites["notes/doc.md"]["grounded"] == "in_evidence"
    # 对照：未读文档 → ungrounded（判别力钉）
    assert cites["notes/other.md"]["grounded"] == "ungrounded"


# ── Task 6: move 保鲜钩子（spec §6.3）───────────────────────────────────────
#
# target 文档移动 → 指向旧路径的勘误卡跟随（改写卡 frontmatter target → 新
# 路径 + 同步 errata_index 投影）。钩子挂 apply_change moved 分支（move 落账
# 后，与 _update_references/supersession_extract_file 同站位；relatedness 改写
# 是单点先例）。卡改写前 register（归因——precedents 皆 DB 写，此钩子做文件
# 写；watcher 消费恰好记一行归因行，无重复记账）。register 是**注入**的
# ledger.register（orchestration ⊄ services 架构硬边——R5 基线恒空；consume/
# record 把注册器传下来），钩子不反向 import。卡改写 = "modified" 事件，不再
# 进 moved 钩子（递归安全）。保鲜承诺如实降格：只「落账的 moved 行」保鲜
# （watcher 配对失败 / 文件夹级移动不保鲜——哨兵巡检兜底，不超诺）。

from tests.conftest import simulate_consumer
from server.services.ledger import register


_FM_BLOCK_RE = re.compile(r"^---\s*\n.*?\n---", re.DOTALL)


def _split_fm_body(text):
    """frontmatter 块 / 正文切分（正文人所有——逐字节保持的断言基准）。"""
    m = _FM_BLOCK_RE.match(text)
    assert m is not None
    return text[:m.end()], text[m.end():]


def test_move_rewrites_card_target_and_syncs_projection(db_conn, vault_dir):
    # §6.3 核心钉：target 文档移动 → 卡 frontmatter target → 新路径；
    # errata_index 投影同批同步（旧 target 行清、新 target 行承接
    # card_path/section/errata_on——投影恒随法源可再推导）。
    from server.vault.orchestration.file_ops import apply_change
    from server.vault.orchestration.supersession import _frontmatter

    _card(vault_dir, "index/errata/c1.md", "notes/test.md")
    apply_change(db_conn, vault_dir, "index/errata/c1.md", "created")
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]

    (vault_dir / "notes" / "test.md").rename(
        vault_dir / "notes" / "renamed.md")
    apply_change(db_conn, vault_dir, "notes/renamed.md", "moved",
                 from_path="notes/test.md", register=register)

    fm = _frontmatter(
        (vault_dir / "index/errata/c1.md").read_bytes().decode("utf-8"))
    assert fm["target"] == "notes/renamed.md"       # 法源随移动
    assert _rows(db_conn, "notes/test.md") == []    # 旧 target 行清
    assert _rows(db_conn, "notes/renamed.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]   # 投影同步承接


def test_move_hook_preserves_card_body_and_identity_fields(db_conn, vault_dir):
    # §6.1 carve-out 钉：只改 frontmatter target 字段——section/errata_on
    # 值保留，正文人所有逐字节不动（byte-for-byte 比对）。
    from server.vault.orchestration.file_ops import apply_change
    from server.vault.orchestration.supersession import _frontmatter

    card_rel = "index/errata/c1.md"
    _card_file(vault_dir, card_rel, "notes/test.md", "## A")
    apply_change(db_conn, vault_dir, card_rel, "created")
    before = (vault_dir / card_rel).read_bytes().decode("utf-8")
    _, body_before = _split_fm_body(before)

    (vault_dir / "notes" / "test.md").rename(
        vault_dir / "notes" / "renamed.md")
    apply_change(db_conn, vault_dir, "notes/renamed.md", "moved",
                 from_path="notes/test.md", register=register)

    after = (vault_dir / card_rel).read_bytes().decode("utf-8")
    _, body_after = _split_fm_body(after)
    assert body_after == body_before            # 正文逐字节不动
    fm = _frontmatter(after)
    assert fm["target"] == "notes/renamed.md"   # 只改 target
    assert fm["section"] == "## A"              # 身份字段值保留
    assert str(fm["errata_on"]) == "2026-12-08"


def test_card_rewrite_registers_before_and_books_exactly_one_row(
        db_conn, vault_dir):
    # §6.3 实现约束钉：ledger.register 先于卡改写（归因——此钩子做文件写，
    # precedents 皆 DB 写）；钩子自身零落行，watcher 消费恰好记一行归因行
    # （无重复记账：register 先于 → consume 弹出 → 恰一行，非 watchdog 脏行）。
    from server.vault.orchestration.file_ops import apply_change
    from server.services import ledger

    card_rel = "index/errata/c1.md"
    _card(vault_dir, card_rel, "notes/test.md")
    apply_change(db_conn, vault_dir, card_rel, "created")

    def _card_rows():
        return [tuple(r) for r in db_conn.execute(
            "SELECT source, batch_id, op FROM change_log "
            "WHERE path = ? ORDER BY seq", (card_rel,))]

    base = _card_rows()
    assert base == [("unknown", "", "create")]     # created 行（默认 source）

    (vault_dir / "notes" / "test.md").rename(
        vault_dir / "notes" / "renamed.md")
    apply_change(db_conn, vault_dir, "notes/renamed.md", "moved",
                 from_path="notes/test.md", source="agent", batch_id="run-9",
                 register=register)
    # 钩子只 register 不落行（写前登记是 watcher 归因契约）
    assert _card_rows() == base
    attribution = simulate_consumer(db_conn, vault_dir, card_rel, "modified")
    assert attribution == ("agent", "run-9", False)   # register 先于 → 归因行
    assert _card_rows() == base + [("agent", "run-9", "update")]
    assert card_rel not in ledger._registry        # 已消费（无残留 → 无二次记账）


def test_card_rewrite_does_not_retrigger_move_hook(db_conn, vault_dir):
    # 递归安全钉：卡改写 = "modified" 事件——consume 落行 op=update（非
    # move），且不再进 moved 钩子：卡文件不再被动、target 保持新路径、无新
    # 登记（无回流二次记账环）。
    from server.services import ledger
    from server.vault.orchestration.file_ops import apply_change
    from server.vault.orchestration.supersession import _frontmatter

    card_rel = "index/errata/c1.md"
    _card(vault_dir, card_rel, "notes/test.md")
    apply_change(db_conn, vault_dir, card_rel, "created")
    (vault_dir / "notes" / "test.md").rename(
        vault_dir / "notes" / "renamed.md")
    apply_change(db_conn, vault_dir, "notes/renamed.md", "moved",
                 from_path="notes/test.md", register=register)

    after_move = (vault_dir / card_rel).read_bytes()
    simulate_consumer(db_conn, vault_dir, card_rel, "modified")
    after_consume = (vault_dir / card_rel).read_bytes()
    assert after_consume == after_move             # modified 事件不动卡文件
    fm = _frontmatter(after_consume.decode("utf-8"))
    assert fm["target"] == "notes/renamed.md"      # 无二次改写
    assert card_rel not in ledger._registry        # modified 分支不写文件 → 无新登记
    ops = [r[0] for r in db_conn.execute(
        "SELECT op FROM change_log WHERE path = ?", (card_rel,))]
    assert ops == ["create", "update"]             # 落账形态 = modified，非 move


def test_unbooked_move_leaves_card_untouched(db_conn, vault_dir):
    # 保鲜如实降格钉①：watcher 配对失败（呈现为 delete+create，无 moved 行）
    # → 钩子不触发 → 卡 target 未改写、投影行仍指旧路径（陈旧可见——与引用
    # 维护同盲区，哨兵巡检兜底，不超诺）。
    from server.vault.orchestration.file_ops import apply_change

    card_rel = "index/errata/c1.md"
    _card(vault_dir, card_rel, "notes/test.md")
    apply_change(db_conn, vault_dir, card_rel, "created")
    before = (vault_dir / card_rel).read_bytes()

    # 纯盘改名（无 moved 落账）→ 后续事件是 delete(旧)+create(新)——配对失败形态
    (vault_dir / "notes" / "test.md").rename(
        vault_dir / "notes" / "renamed.md")
    apply_change(db_conn, vault_dir, "notes/test.md", "deleted")
    apply_change(db_conn, vault_dir, "notes/renamed.md", "created")

    assert (vault_dir / card_rel).read_bytes() == before   # 卡未动
    assert _rows(db_conn, "notes/test.md") == [
        ("index/errata/c1.md", "2026-12-08", "## A")]      # 行仍指旧路径


def test_folder_move_does_not_rewrite_card(db_conn, vault_dir):
    # 保鲜如实降格钉②：文件夹级移动（apply_folder_change——watcher 无 folder
    # 回调，只有文件夹行、无逐文件 moved 行）→ 不保鲜，卡未动。
    from server.vault.orchestration.file_ops import (
        apply_change,
        apply_folder_change,
    )

    _w(vault_dir, "notes/olddir/doc.md", "# Doc\n")
    apply_change(db_conn, vault_dir, "notes/olddir/doc.md", "created")
    _card(vault_dir, "index/errata/c1.md", "notes/olddir/doc.md")
    apply_change(db_conn, vault_dir, "index/errata/c1.md", "created")
    before = (vault_dir / "index/errata/c1.md").read_bytes()

    (vault_dir / "notes" / "olddir").rename(vault_dir / "notes" / "newdir")
    apply_folder_change(db_conn, vault_dir, "notes/newdir", "moved",
                        from_path="notes/olddir")
    assert (vault_dir / "index/errata/c1.md").read_bytes() == before


def test_move_freshness_degradation_is_documented():
    # 不超诺钉：钩子 docstring 如实写明保鲜降格（spec §6.3——只「落账的
    # moved 行」保鲜；watcher 配对失败 / 文件夹级移动不保鲜，哨兵兜底）。
    # GLOSSARY 词条修订是 Task 8。
    from server.vault.orchestration import file_ops

    doc = file_ops._refresh_errata_targets_on_move.__doc__ or ""
    assert "不保鲜" in doc                        # 降格结论明示（不超诺）
    assert "watcher" in doc                      # 盲区来源①点名
    assert "文件夹" in doc                        # 盲区来源②点名


# ── Task 7: §6.4 勘误与取代链的交界（消费侧计数 + 生产侧义务文档）─────────
#
# 消费侧：取代链回显（resolve_chain display——三通道唯一 import 源）聚合旧
# 节点勘误数：读者见「A 已被 B 取代」同时见「A 携带 N 条已确权勘误」（继承
# 人不带病上岗的提示）。口径 = count_errata_for_target(old_path)；死端点卡
# 照计——卡是独立实体、挂旧路径，目标文档消亡不减卡账（D18 死端点纪律的勘
# 误侧镜像，评审 focus #5）。无勘误 → 不加计数（现行为不变）。生产侧 = 闸
# ② 吸收核对义务文档化（Open Decision #3 默认——无代码辅助）。

from pathlib import Path

from server.vault.orchestration.supersession import resolve_chain

_REPO_ROOT = Path(__file__).resolve().parents[1]


def test_chain_echo_shows_old_node_errata_count(db_conn, vault_dir):
    # §6.4 消费面：旧节点有勘误 → 回显含其计数（标记贴旧节点，链形态不变；
    # current 口径不动——原始路径）。
    _w(vault_dir, "old.md", "# Old\n")
    _w(vault_dir, "new.md", "# New\n")
    insert_edge(db_conn, "old.md", "new.md", "2026-12-01")
    upsert_errata(db_conn, "old.md", "## A", "index/errata/c1.md", "2026-12-08")
    upsert_errata(db_conn, "old.md", "## B", "index/errata/c2.md", "2026-12-08")
    r = resolve_chain(db_conn, vault_dir, "old.md")
    assert r["status"] == "ok"
    assert r["display"] == "old.md（携带 2 条已确权勘误） → new.md（现行）"
    assert r["current"] == ["new.md"]


def test_chain_echo_counts_dead_endpoint_cards(db_conn, vault_dir):
    # 死端点卡纪律（评审 focus #5）：旧文档删、卡挂旧路径——卡是独立实体，
    # 目标消亡不减卡账；边留表（D18），计数照显。
    _w(vault_dir, "new.md", "# New\n")
    insert_edge(db_conn, "old.md", "new.md", "2026-12-01")   # old.md 不在盘
    upsert_errata(db_conn, "old.md", "## A", "index/errata/c1.md", "2026-12-08")
    r = resolve_chain(db_conn, vault_dir, "old.md")
    assert r["display"] == "old.md（携带 1 条已确权勘误） → new.md（现行）"


def test_chain_echo_no_errata_no_count(db_conn, vault_dir):
    # 无勘误 → 不加计数行（现行为不变——Plan 1 读面钉同形态）。
    _w(vault_dir, "old.md", "# Old\n")
    _w(vault_dir, "new.md", "# New\n")
    insert_edge(db_conn, "old.md", "new.md", "2026-12-01")
    r = resolve_chain(db_conn, vault_dir, "old.md")
    assert r["display"] == "old.md → new.md（现行）"


def test_chain_echo_marks_every_superseded_node(db_conn, vault_dir):
    # 多跳链的中间节点同为旧节点（边源）：携勘误照标——聚合口径 = 链上全部
    # 被取代节点（spec §6.4「聚合旧节点勘误数」）。
    _w(vault_dir, "a.md", "# A\n")
    _w(vault_dir, "b.md", "# B\n")
    _w(vault_dir, "c.md", "# C\n")
    insert_edge(db_conn, "a.md", "b.md", "2026-12-01")
    insert_edge(db_conn, "b.md", "c.md", "2026-12-02")
    upsert_errata(db_conn, "b.md", "## A", "index/errata/c1.md", "2026-12-08")
    r = resolve_chain(db_conn, vault_dir, "a.md")
    assert r["display"] == "a.md → b.md（携带 1 条已确权勘误） → c.md（现行）"


def test_absorption_obligation_documented():
    # 生产侧义务文档钉（Open Decision #3 默认落地 = 文档，非代码辅助）：
    # 闸②吸收核对义务在 sentinel 取代候选出口与 GLOSSARY 取代边词条在案。
    sentinel = (_REPO_ROOT / "server" / "prompts" / "sentinel.md").read_text(
        encoding="utf-8")
    assert "吸收核对" in sentinel
    assert "是否吸收" in sentinel
    glossary = (_REPO_ROOT / "GLOSSARY.md").read_text(encoding="utf-8")
    assert "吸收核对" in glossary


# ── Final review fix round（merge 前三项 MUST-FIX）：register seam 钉 +
# 非 UTF-8 卡跳过钉 + 哨兵 §6.3 兜底行钉 ────────────────────────────────────
#
# seam 钉（MUST-FIX #1）：record()/consume() 的 register=register 接线
# （ledger.py:121/167）是卡改写归因到移动写者的唯一机制——既有 Task 6 钉
# 全部直调 apply_change（绕过 seam）或驱动 "modified" 事件；删掉任一处的
# 接线，套件全绿却静默复活 §6.3 禁止的 source="watchdog" 脏行。下面两钉
# 分别驱动完整 record/consume seam，断言卡改写的 watcher 消费归因 = 移动
# 写者身份而非 watchdog。


def test_record_seam_pins_card_rewrite_attribution(db_conn, vault_dir,
                                                   monkeypatch):
    # record seam 钉：record() 同步落 moved 行 + 钩子改写卡前 register →
    # simulate_consumer 弹卡 "modified" 事件归因 = ("agent", "run-9", False)
    # （非 ("watchdog", "", False)）。排序钉折叠：register 时刻盘上卡仍是
    # 旧 target（register 先于改写——「排序未钉」债同批闭合）。
    from server.services import ledger as ledger_mod
    from server.vault.orchestration.file_ops import apply_change

    card_rel = "index/errata/c1.md"
    _card(vault_dir, card_rel, "notes/test.md")
    apply_change(db_conn, vault_dir, card_rel, "created")

    (vault_dir / "notes" / "test.md").rename(
        vault_dir / "notes" / "renamed.md")

    real_register = ledger_mod.register
    captured = []

    def _spy(rel_path, source, vdir, batch_id):
        fp = vdir / rel_path
        if fp.is_file():
            captured.append(fp.read_bytes())
        real_register(rel_path, source, vdir, batch_id)

    monkeypatch.setattr(ledger_mod, "register", _spy)
    ledger_mod.record(db_conn, vault_dir, "notes/renamed.md", "moved",
                      "agent", from_path="notes/test.md", batch_id="run-9")

    # 排序钉：register 时刻卡仍是旧 target（先于改写）
    assert captured and b'target: "notes/test.md"' in captured[0]

    attribution = simulate_consumer(db_conn, vault_dir, card_rel, "modified")
    assert attribution == ("agent", "run-9", False)   # 非 watchdog 脏归因
    rows = [tuple(r) for r in db_conn.execute(
        "SELECT source, batch_id, op FROM change_log "
        "WHERE path = ? ORDER BY seq", (card_rel,))]
    assert rows[-1] == ("agent", "run-9", "update")   # 归因行，非 watchdog 脏行


def test_consume_seam_pins_card_rewrite_attribution(db_conn, vault_dir):
    # consume seam 钉：写者侧 register 前置（move 路径）→ simulate_consumer
    # 驱动 watcher "moved" 事件 → consume 把 register 传给 apply_change →
    # 钩子改写卡前 register → 卡 "modified" 事件归因 = 移动写者身份。删掉
    # consume() 的 register=register 接线 → 第二段归因退化为 watchdog。
    from server.vault.orchestration.file_ops import apply_change

    card_rel = "index/errata/c1.md"
    _card(vault_dir, card_rel, "notes/test.md")
    apply_change(db_conn, vault_dir, card_rel, "created")

    (vault_dir / "notes" / "test.md").rename(
        vault_dir / "notes" / "renamed.md")
    register("notes/renamed.md", "agent", vault_dir, "run-9")

    move_attr = simulate_consumer(
        db_conn, vault_dir, "notes/renamed.md", "moved",
        from_path="notes/test.md")
    assert move_attr == ("agent", "run-9", False)   # move 行归因正常弹出

    card_attr = simulate_consumer(db_conn, vault_dir, card_rel, "modified")
    assert card_attr == ("agent", "run-9", False)   # 卡改写归因移动写者


def test_move_hook_leaves_non_utf8_card_untouched(db_conn, vault_dir):
    # §6.1 正文保全钉（MUST-FIX #2）：非 UTF-8 卡正文（人存 GBK 形态）→
    # 钩子 reader strict decode 失败闭合：跳过不改写（卡逐字节不动、无
    # U+FFFD 写回毁正文——钩子不取 pre-image，物化后的人编辑快照亦不可
    # 恢复），投影行仍指旧 target（重建批兜底）。errors="replace" 会解码
    # 后把 U+FFFD 写回——不可逆销毁正文，本钉判死该形态。
    from server.vault.orchestration.file_ops import apply_change

    card_rel = "index/errata/c1.md"
    fm = ('---\ntarget: "notes/test.md"\nsection: "## A"\n'
          "errata_on: 2026-12-08\n---\n")
    body_gbk = "矛盾描述：目标路径".encode("gbk")   # 非合法 UTF-8（开发时验证）
    fp = vault_dir / card_rel
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(fm.encode("utf-8") + body_gbk)   # 二进制写入（Windows 换行红线）
    with pytest.raises(UnicodeDecodeError):
        fp.read_bytes().decode("utf-8")             # 前提钉：卡确实非 UTF-8
    apply_change(db_conn, vault_dir, card_rel, "created")
    assert _rows(db_conn, "notes/test.md") == [
        (card_rel, "2026-12-08", "## A")]           # 投影照常（frontmatter 是合法 UTF-8）
    before = fp.read_bytes()

    (vault_dir / "notes" / "test.md").rename(
        vault_dir / "notes" / "renamed.md")
    apply_change(db_conn, vault_dir, "notes/renamed.md", "moved",
                 from_path="notes/test.md", register=register)

    assert fp.read_bytes() == before                # 卡逐字节不动
    assert b"\xef\xbf\xbd" not in fp.read_bytes()   # 无 U+FFFD 写回
    assert _rows(db_conn, "notes/test.md") == [
        (card_rel, "2026-12-08", "## A")]           # 行仍指旧 target（跳过未改写）
    assert _rows(db_conn, "notes/renamed.md") == []


def test_sentinel_errata_freshness_patrol_documented():
    # §6.3 哨兵兜底行钉（MUST-FIX #3）：GLOSSARY 勘误词条断言两类不保鲜盲区
    # 「由哨兵巡检供料兜底」——哨兵行为全由提示词驱动，无此行则具名兜底在
    # 运行时不存在（术语权威超诺）。巡检义务行 + 盲区来源须在案（与
    # test_move_freshness_degradation_is_documented 同形态）。
    sentinel = (_REPO_ROOT / "server" / "prompts" / "sentinel.md").read_text(
        encoding="utf-8")
    assert "勘误保鲜巡检" in sentinel      # 义务行在案（运行时兜底存在）
    assert "配对失败" in sentinel          # 盲区来源①点名（watcher 配对失败）
    assert "文件夹级移动" in sentinel      # 盲区来源②点名（文件夹级移动）
    assert "不保鲜" in sentinel            # 降格结论明示（不超诺）
