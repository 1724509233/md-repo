"""Recall telemetry v3 exposure ledger (task 3): the universe filter,
full-history counts, never-first ordering, dirs rollup, and the
``index/entities.md`` exemption parser.

Seeding is direct SQL (files / recall_log / recall_clicks rows) — the
ledger reads only the DB plus ``index/entities.md`` from disk. Vault fixture
files are written in binary mode per the cross-platform hash rule.
"""
from __future__ import annotations

import time

import pytest

from server.vault.db.recall import v3_exposure_ledger
from server.vault.fs.vault_ops import entities_exempt_paths

DAY = 86400.0


def _seed_file(conn, path: str, mtime: float) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO files (path, hash, mtime) VALUES (?, ?, ?)",
        (path, "0" * 64, mtime),
    )


def _seed_hit(conn, path: str, traffic: str, ts: float) -> None:
    conn.execute(
        "INSERT INTO recall_log (ts, source, query, path, score, recall, "
        "traffic) VALUES (?, 'web', 'q', ?, 0.5, 'strict', ?)",
        (ts, path, traffic),
    )


def _seed_click(conn, path: str, ts: float) -> None:
    conn.execute(
        "INSERT INTO recall_clicks (ts, path) VALUES (?, ?)", (ts, path)
    )


def test_ledger_universe_filters_each(db_conn, vault_dir):
    """Five filters, one victim each: dot segment / index first segment /
    privacy prefix / mtime inside the days window / entities exemption.
    Only the clean file survives; a near-miss privacy name (prefix match is
    a directory boundary, not a string prefix) stays in."""
    now = time.time()
    old = now - 100 * DAY
    victims = {
        ".hidden/a.md": old,   # dot segment at any depth
        "index/e.md": old,     # machine zone first segment
        "私密/p.md": old,      # privacy dir prefix
        "notes/fresh.md": now,  # mtime inside the days window
        "notes/exempt.md": old,  # referenced by index/entities.md
    }
    for path, mtime in victims.items():
        _seed_file(db_conn, path, mtime)
        disk = vault_dir / path
        disk.parent.mkdir(parents=True, exist_ok=True)
        disk.write_bytes(b"x\n")
    _seed_file(db_conn, "notes/plain.md", old)
    (vault_dir / "notes/plain.md").write_bytes(b"x\n")
    _seed_file(db_conn, "私密藏/q.md", old)  # near-miss name, NOT privacy
    (vault_dir / "私密藏").mkdir(exist_ok=True)
    (vault_dir / "私密藏/q.md").write_bytes(b"x\n")
    (vault_dir / "index").mkdir(exist_ok=True)
    (vault_dir / "index/entities.md").write_bytes(
        b"# Entities\n- source: notes/exempt.md\n"
    )

    out = v3_exposure_ledger(db_conn, vault_dir, ("私密",), days=30, limit=50)
    assert out["universe_total"] == 2
    assert {r["path"] for r in out["rows"]} == {"notes/plain.md", "私密藏/q.md"}


def test_ledger_privacy_case_skew(db_conn, vault_dir):
    """红线 5 索引面平齐：隐私过滤必须用规范 ``is_privacy``（两侧 casefold），
    而非大小写敏感的前缀匹配。config 条目 ``Diary`` 对上 files 表 ``diary/x.md``
    （macOS 不分大小写文件系统的形状）——其余五个 LLM 面向读面都经 ``is_privacy``
    隐藏该文，曝光账不得把它的路径/点击/曝光史直倒给 LLM。"""
    now = time.time()
    old = now - 100 * DAY
    _seed_file(db_conn, "diary/x.md", old)
    (vault_dir / "diary").mkdir(parents=True, exist_ok=True)
    (vault_dir / "diary/x.md").write_bytes(b"x\n")
    _seed_hit(db_conn, "diary/x.md", "human", now - 10 * DAY)
    _seed_click(db_conn, "diary/x.md", now - 10 * DAY)
    # 控制组：真正非隐私的文件照常留下。
    _seed_file(db_conn, "notes/plain.md", old)
    (vault_dir / "notes/plain.md").write_bytes(b"x\n")

    out = v3_exposure_ledger(db_conn, vault_dir, ("Diary",), days=30, limit=50)
    assert out["universe_total"] == 1
    assert {r["path"] for r in out["rows"]} == {"notes/plain.md"}


def test_ledger_never_first_mtime_asc(db_conn, vault_dir):
    """never rows pinned on top, oldest mtime first among them; the
    exposed doc follows by last_ts asc."""
    now = time.time()
    _seed_file(db_conn, "notes/n_old.md", now - 90 * DAY)
    _seed_file(db_conn, "notes/n_new.md", now - 50 * DAY)
    _seed_file(db_conn, "notes/hit.md", now - 80 * DAY)
    _seed_hit(db_conn, "notes/hit.md", "human", now - 10 * DAY)

    out = v3_exposure_ledger(db_conn, vault_dir, (), days=30, limit=50)
    assert out["universe_total"] == 3
    assert out["never_total"] == 2
    assert [r["path"] for r in out["rows"]] == [
        "notes/n_old.md", "notes/n_new.md", "notes/hit.md",
    ]
    assert out["rows"][0]["last_ts"] is None
    assert out["rows"][1]["last_ts"] is None
    assert out["rows"][2]["last_ts"] == pytest.approx(now - 10 * DAY)


def test_ledger_full_history_counts(db_conn, vault_dir):
    """Counts and last_ts ignore the days window (full history); synthetic
    hits count toward ``syn`` but never set last_ts nor un-never a doc."""
    now = time.time()
    _seed_file(db_conn, "notes/old.md", now - 200 * DAY)
    _seed_hit(db_conn, "notes/old.md", "on_demand", now - 70 * DAY)
    _seed_hit(db_conn, "notes/old.md", "human", now - 60 * DAY)
    _seed_hit(db_conn, "notes/old.md", "synthetic", now - 65 * DAY)
    _seed_hit(db_conn, "notes/old.md", "synthetic", now - 1 * DAY)
    _seed_click(db_conn, "notes/old.md", now - 60 * DAY)
    _seed_file(db_conn, "notes/synonly.md", now - 200 * DAY)
    _seed_hit(db_conn, "notes/synonly.md", "synthetic", now - 5 * DAY)

    out = v3_exposure_ledger(db_conn, vault_dir, (), days=30, limit=50)
    assert out["universe_total"] == 2
    assert out["never_total"] == 1  # synthetic-only is never
    by_path = {r["path"]: r for r in out["rows"]}
    old_row = by_path["notes/old.md"]
    assert (old_row["h"], old_row["od"], old_row["syn"]) == (1, 1, 2)
    assert old_row["clicks"] == 1
    assert old_row["last_ts"] == pytest.approx(now - 60 * DAY)
    syn_row = by_path["notes/synonly.md"]
    assert syn_row["syn"] == 1 and syn_row["last_ts"] is None
    # never row sorts first despite the fresher synthetic hit
    assert out["rows"][0]["path"] == "notes/synonly.md"


def test_ledger_rollup_dirs(db_conn, vault_dir):
    """Dirs rollup over the FULL universe (not the limit-truncated rows):
    zero_in_window = no non-synthetic hit in the window; never = full
    history."""
    now = time.time()
    old = now - 100 * DAY
    _seed_file(db_conn, "a/1.md", old)  # never → also zero-in-window
    _seed_file(db_conn, "a/2.md", old)
    _seed_hit(db_conn, "a/2.md", "human", now - 5 * DAY)  # in-window hit
    _seed_file(db_conn, "b/1.md", old)
    _seed_hit(db_conn, "b/1.md", "human", now - 60 * DAY)  # out-of-window
    _seed_file(db_conn, "c/1.md", old)
    _seed_hit(db_conn, "c/1.md", "synthetic", now - 5 * DAY)  # noise only

    out = v3_exposure_ledger(db_conn, vault_dir, (), days=30, limit=1)
    assert out["universe_total"] == 4
    assert len(out["rows"]) == 1  # limit caps rows only
    dirs = {d["dir"]: d for d in out["dirs"]}
    assert dirs["a"] == {"dir": "a", "zero_in_window": 1, "never": 1}
    assert dirs["b"] == {"dir": "b", "zero_in_window": 1, "never": 0}
    assert dirs["c"] == {"dir": "c", "zero_in_window": 1, "never": 1}


def test_entities_exempt_parses_source_field_lines(tmp_path):
    idx = tmp_path / "index"
    idx.mkdir()
    body = "\n".join([
        "# Entities",
        "- 名称: 甲",
        "- source: notes/a.md",
        "- 来源笔记: notes\\b.md",
        "- 类型: xx",
        "- source: [[notes/c#章节|别名]]",
        "[[notes/d|别名]]",
        "- source: notes/e",
    ]) + "\n"
    (idx / "entities.md").write_bytes(body.encode("utf-8"))
    assert entities_exempt_paths(tmp_path) == {
        "notes/a.md", "notes/b.md", "notes/c.md", "notes/d.md", "notes/e.md",
    }


def test_entities_exempt_missing_file(tmp_path):
    assert entities_exempt_paths(tmp_path) == set()
