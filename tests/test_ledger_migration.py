"""First-boot ledger-file split migration (2026-10-31, L4, spec §3.3).

Anchors (spec §四 step 3):

- old DB (all four tables with rows in index.db) → first boot: rows
  per-table equivalent in ledger.db, source tables DROPPED from index.db,
  ``proposal_transitions.proposal_id`` has no orphans;
- second boot → no-op (all tables "skipped", nothing changes);
- crash window (source present + ledger target non-empty) → both copies
  kept, no data loss, warning surfaced;
- dual-process concurrent first boot (main + MCP starting together) →
  WAL single-writer arbitration, data not corrupted.

The "old shape" test DB is built by running BOTH ``init_db`` and
``init_ledger_db`` against the SAME file: the pre-split index.db is exactly
that union (same DDL, one file).
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from server.vault.db.migrate_ledger import (TABLES, migrate_ledger,
                                            retire_card_addressing)
from server.vault.db.schema import init_db, init_ledger_db


def _seed_rows(conn: sqlite3.Connection) -> None:
    """One row per table in the pre-split (single-file) DB."""
    now = time.time()
    conn.execute(
        "INSERT INTO proposals (type, actor, run_id, status, payload, "
        "source_refs, justification, reject_reason, created_at, updated_at, "
        "merged_at) VALUES "
        "('summary', 't', 'r', 'awaiting_review', '', '[]', 'j', '', ?, ?, '')",
        (now, now),
    )
    conn.execute(
        "INSERT INTO proposal_transitions (proposal_id, from_status, "
        "to_status, actor, ts, reason) VALUES (1, 'pending', 'processing', "
        "'t', ?, '')",
        (now,),
    )
    conn.execute(
        "INSERT INTO snapshots (ts, call_id, path, old_path, new_path, op, "
        "pre_hash, post_hash, actor, run_id, blob_name, live, finalized) "
        "VALUES (?, 'c1', 'notes/a.md', '', '', 'update', '', '', 'agent', "
        " '', '', 1, 1)",
        (now,),
    )
    conn.execute(
        "INSERT INTO relatedness (source, target, basis, actor, generated_at, "
        "run_id, ignored) VALUES ('notes/a.md', 'notes/b.md', 'b', 't', ?, "
        "'r', 0)",
        (now,),
    )
    conn.commit()


def _build_old_vault(vault_dir: Path) -> Path:
    """Pre-split index.db: one file holding index tables + the four tables."""
    index_path = vault_dir / ".sync" / "index.db"
    conn = init_db(index_path)  # index tables
    conn.close()
    conn = init_ledger_db(index_path)  # same file → the old shape
    _seed_rows(conn)
    conn.close()
    return index_path


def _all_rows(conn: sqlite3.Connection, table: str) -> list[tuple]:
    conn.row_factory = sqlite3.Row
    return [tuple(r) for r in conn.execute(f"SELECT * FROM {table}").fetchall()]


def _index_tables(index_path: Path) -> set[str]:
    conn = sqlite3.connect(index_path)
    out = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    conn.close()
    return out


def _ledger_conn(ledger_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(ledger_path)
    conn.row_factory = sqlite3.Row
    return conn


# ── anchor 1: first boot migrates, drops the source, no orphans ───────────

def test_first_boot_migrates_rows_and_drops_source(vault_dir):
    index_path = _build_old_vault(vault_dir)
    before = {t: _all_rows(sqlite3.connect(str(index_path)), t) for t in TABLES}
    for t, rows in before.items():
        assert len(rows) == 1, f"{t} must be seeded with one row"

    index_conn = init_db(index_path)
    ledger_path = vault_dir / ".sync" / "ledger.db"
    report = migrate_ledger(index_conn, ledger_path)

    assert report == {t: "migrated" for t in TABLES}
    lconn = _ledger_conn(ledger_path)
    for t in TABLES:
        assert _all_rows(lconn, t) == before[t], f"{t} rows must be equivalent"
    # source tables are gone from index.db; the index tables remain
    tables = _index_tables(index_path)
    for t in TABLES:
        assert t not in tables
    assert "files" in tables and "change_log" in tables
    # transitions reference no missing proposal (no orphans after the move)
    orphans = lconn.execute(
        "SELECT count(*) FROM proposal_transitions tr "
        "LEFT JOIN proposals p ON p.id = tr.proposal_id WHERE p.id IS NULL"
    ).fetchone()[0]
    assert orphans == 0
    lconn.close()
    index_conn.close()


# ── anchor 2: second boot is a no-op ──────────────────────────────────────

def test_second_boot_is_noop(vault_dir):
    index_path = _build_old_vault(vault_dir)
    ledger_path = vault_dir / ".sync" / "ledger.db"
    index_conn = init_db(index_path)
    assert migrate_ledger(index_conn, ledger_path) == {
        t: "migrated" for t in TABLES
    }
    lconn = _ledger_conn(ledger_path)
    before = {t: _all_rows(lconn, t) for t in TABLES}

    report = migrate_ledger(index_conn, ledger_path)
    assert report == {t: "skipped" for t in TABLES}
    for t in TABLES:
        assert _all_rows(lconn, t) == before[t]
    assert not ({t for t in TABLES} & _index_tables(index_path))
    lconn.close()
    index_conn.close()


# ── anchor 3: crash window → keep both, no data loss, warning ─────────────

def test_crash_window_keeps_both_and_warns(vault_dir, caplog):
    index_path = _build_old_vault(vault_dir)
    ledger_path = vault_dir / ".sync" / "ledger.db"
    # Simulate the crashed boot: the ledger file was created AND its tables
    # were filled, but the source tables were never dropped from index.db.
    lconn = init_ledger_db(ledger_path)
    _seed_rows(lconn)
    lconn.close()
    lconn = _ledger_conn(ledger_path)
    ledger_before = {t: _all_rows(lconn, t) for t in TABLES}

    index_conn = init_db(index_path)
    with caplog.at_level("WARNING"):
        report = migrate_ledger(index_conn, ledger_path)

    assert report == {t: "kept-both" for t in TABLES}
    assert any("ledger migration" in m for m in caplog.messages)
    # ledger copy untouched (authoritative), index copy still present
    for t in TABLES:
        assert _all_rows(lconn, t) == ledger_before[t]
    index_conn2 = sqlite3.connect(index_path)
    for t in TABLES:
        assert len(_all_rows(index_conn2, t)) == 1, f"{t} must survive in index.db"
    index_conn2.close()
    lconn.close()
    index_conn.close()


# ── anchor 4: dual-process concurrent first boot ──────────────────────────

_MIGRATE_SNIPPET = (
    "import sys; "
    "from pathlib import Path; "
    "from server.vault.db.schema import init_db, init_ledger_db; "
    "from server.vault.db.migrate_ledger import migrate_ledger; "
    "conn = init_db(Path(sys.argv[1])); "
    "ledger_path = Path(sys.argv[2]); "
    "lc = init_ledger_db(ledger_path); lc.close(); "
    "migrate_ledger(conn, ledger_path); "
    "conn.close()"
)


def test_dual_process_concurrent_first_boot_not_corrupted(vault_dir, tmp_path):
    """Full production sequence in two simultaneous processes: init_db →
    init_ledger_db → migrate_ledger (main.py / mcp_server.py start order).
    The first-boot double start must arbitrate, not crash: the journal-
    mode switch race is retried inside init_ledger_db, and the migration
    transaction serializes on index.db's BEGIN IMMEDIATE (WAL single
    writer); the loser re-runs into an all-"skipped" no-op."""
    index_path = _build_old_vault(vault_dir)
    ledger_path = vault_dir / ".sync" / "ledger.db"
    expected = {
        t: _all_rows(sqlite3.connect(str(index_path)), t) for t in TABLES
    }

    procs = []
    for i in range(2):
        # separate CWDs are irrelevant; both import from the repo root
        p = subprocess.Popen(
            [sys.executable, "-c", _MIGRATE_SNIPPET, str(index_path), str(ledger_path)],
            cwd=str(Path(__file__).resolve().parents[1]),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        procs.append(p)
    outputs = []
    for p in procs:
        out, err = p.communicate(timeout=60)
        outputs.append((p.returncode, err.decode("utf-8", errors="replace")))
    # WAL single-writer: the loser may wait; a lock timeout is a failure.
    for code, err in outputs:
        assert code == 0, f"migration subprocess failed: {err}"
        assert "database is locked" not in err, err

    lconn = _ledger_conn(ledger_path)
    for t in TABLES:
        rows = _all_rows(lconn, t)
        assert rows == expected[t], f"{t} corrupted by concurrent migration"
    lconn.close()
    # exactly one writer dropped the source tables; the final state is
    # consistent either way (all four gone — the loser's no-op confirms it)
    assert not ({t for t in TABLES} & _index_tables(index_path))


# ── anchor 5: legacy 13-column proposals (pre-title) migrates ──────────────
# Plan 2026-11-26-proposal-title-column: the ledger target gained the
# ``title`` column; a real-world pre-split index.db still carries the OLD
# 13-column shape, so the copy must name columns explicitly (the
# _SESSION_COLS idiom) — the positional ``SELECT *`` copy raised
# OperationalError (table ledger.proposals has 14 columns but the SELECT
# expression provides 13 values). title migrates as '' (no backfill).

_LEGACY_PROPOSALS_DDL = """
    CREATE TABLE proposals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        type TEXT NOT NULL,
        actor TEXT NOT NULL,
        run_id TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL,
        payload TEXT DEFAULT '',
        source_refs TEXT DEFAULT '[]',
        justification TEXT NOT NULL DEFAULT '',
        reject_reason TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        merged_at TEXT NOT NULL DEFAULT '',
        relpath TEXT NOT NULL
    )
"""


def _build_legacy_proposals_db(index_path: Path) -> float:
    """Pre-split index.db whose proposals table is the OLD 13-column shape
    (the DDL of HEAD before the title column landed, verbatim). The other
    three ledger tables are simply absent — the migration reports them
    "skipped". Returns the seeded row's timestamps."""
    conn = init_db(index_path)
    conn.execute(_LEGACY_PROPOSALS_DDL)
    now = time.time()
    conn.execute(
        "INSERT INTO proposals (id, type, actor, run_id, status, payload, "
        "source_refs, justification, reject_reason, created_at, updated_at, "
        "merged_at, relpath) VALUES (7, 'summary', 't', 'r', "
        "'awaiting_review', 'body', '[\"notes/a.md\"]', 'j', '', ?, ?, "
        "'', 'suggestions/legacy.md')",
        (now, now),
    )
    conn.commit()
    conn.close()
    return now


def test_legacy_proposals_without_title_migrates(vault_dir):
    index_path = vault_dir / ".sync" / "index.db"
    now = _build_legacy_proposals_db(index_path)
    ledger_path = vault_dir / ".sync" / "ledger.db"

    index_conn = init_db(index_path)
    report = migrate_ledger(index_conn, ledger_path)
    assert report == {
        "proposals": "migrated",
        "proposal_transitions": "skipped",
        "snapshots": "skipped",
        "relatedness": "skipped",
    }

    # the row survived with its values; title defaults to '' (no backfill)
    lconn = _ledger_conn(ledger_path)
    row = lconn.execute("SELECT * FROM proposals").fetchone()
    assert row is not None
    d = dict(row)
    assert d["id"] == 7
    assert d["type"] == "summary"
    assert d["actor"] == "t"
    assert d["run_id"] == "r"
    assert d["status"] == "awaiting_review"
    assert d["payload"] == "body"
    assert d["source_refs"] == '["notes/a.md"]'
    assert d["justification"] == "j"
    assert d["reject_reason"] == ""
    assert d["created_at"] == now
    assert d["updated_at"] == now
    assert d["merged_at"] == ""
    # relpath retired (spec 2026-12-07): the pre-split copy DISCARDS the
    # old column — the migrated row carries no relpath key at all.
    assert "relpath" not in d
    assert d["title"] == ""
    # source table dropped from index.db
    assert "proposals" not in _index_tables(index_path)

    # idempotent: the second run is a no-op (anchor 2's pattern)
    before = _all_rows(lconn, "proposals")
    assert len(before) == 1
    assert migrate_ledger(index_conn, ledger_path) == {t: "skipped" for t in TABLES}
    assert _all_rows(lconn, "proposals") == before
    lconn.close()
    index_conn.close()


# ── fresh-schema pins (Task 1, spec 2026-12-07-suggestions-retirement) ─────
#
# The synthetic card-addressing layer is retired: ``proposals`` carries no
# relpath column/index (the numeric id IS the address), and the
# notifications run-payload column is named ``proposal_ids``. The record
# layer's create() is a pure INSERT (no relpath derivation step) and the
# bulk transition read keys on proposal_id.

def test_fresh_schema_has_no_relpath(ledger_conn, db_conn):
    cols = {r[1] for r in ledger_conn.execute("PRAGMA table_info(proposals)")}
    assert "relpath" not in cols
    # notifications lives in index.db (init_db face) — check it there
    ncols = {r[1] for r in db_conn.execute("PRAGMA table_info(notifications)")}
    assert "proposal_ids" in ncols and "proposal_paths" not in ncols


def test_create_returns_id_without_relpath(ledger_conn):
    """create() = pure INSERT: the row is fetchable by id, its key set
    carries no relpath, and the creation transitions row landed."""
    from server.vault.db import proposal_records

    now = time.time()
    record_id = proposal_records.create(
        ledger_conn, "summary", "t", "r", "{}", "[]", "j", now, title="T")
    assert isinstance(record_id, int)
    row = proposal_records.get_proposal_row(ledger_conn, record_id)
    assert row is not None
    assert row["id"] == record_id
    assert "relpath" not in dict(row).keys()
    ts = ledger_conn.execute(
        "SELECT from_status, to_status, actor, reason FROM proposal_transitions "
        "WHERE proposal_id = ?", (record_id,)).fetchall()
    assert len(ts) == 1
    assert ts[0]["from_status"] is None
    assert ts[0]["to_status"] == "pending"
    assert ts[0]["actor"] == "t"
    assert ts[0]["reason"] == "created"


def test_transition_rows_for_ids(ledger_conn):
    """Two records → the bulk transition read hits per proposal_id and
    every row carries its proposal_id (no relpath, no JOIN needed)."""
    from server.vault.db import proposal_records

    now = time.time()
    id1 = proposal_records.create(
        ledger_conn, "summary", "t", "r1", "", "[]", "j", now)
    id2 = proposal_records.create(
        ledger_conn, "summary", "t", "r2", "", "[]", "j", now + 1)
    rows = proposal_records.get_transition_rows_for_ids(ledger_conn, [id1, id2])
    by_pid: dict[int, list] = {}
    for r in rows:
        assert "proposal_id" in r.keys()
        by_pid.setdefault(r["proposal_id"], []).append(r)
    assert set(by_pid) == {id1, id2}
    assert all(len(v) == 1 for v in by_pid.values())
    # ts order across both records
    ts_list = [r["ts"] for r in rows]
    assert ts_list == sorted(ts_list)


# ── retire_card_addressing (Task 2, spec 2026-12-07-suggestions-retirement) ──
#
# The old-shape pair (post-split, pre-retirement): ``proposals.relpath`` +
# ``sidx_proposals_relpath`` live in LEDGER.db, ``notifications.proposal_paths``
# lives in INDEX.db (R6: each side is probed on its own file — a probe on the
# wrong one always finds nothing). The migration drops/renames per PRAGMA
# probe; a fresh (Task 1) DB is a no-op.


def _build_retire_old_pair(vault_dir: Path,
                           relpath_index: str = "sidx_proposals_relpath",
                           ) -> tuple[Path, Path]:
    """Old-shape DB pair: index.db with ``notifications.proposal_paths``
    (1 row, JSON string) + ledger.db with ``proposals.relpath`` and its
    index (2 rows). Built on the current init functions, then INVERTED to
    the pre-retirement shape (Task 1's two schema changes undone): the
    notifications column is renamed proposal_ids → proposal_paths (the old
    table never had proposal_ids), and proposals gets relpath + its index
    back. The migration probes column NAMES, so this reproduces every shape
    it sees. ``relpath_index`` carries the index naming variant — production
    has carried BOTH the legacy ``idx_`` prefix and the schema.py ``sidx_``
    prefix (2026-12-07 prod crash: the hardcoded ``sidx_`` drop missed the
    legacy-named index). Returns ``(index_path, ledger_path)``."""
    index_path = vault_dir / ".sync" / "index.db"
    ledger_path = vault_dir / ".sync" / "ledger.db"
    now = time.time()

    ic = init_db(index_path)
    ic.execute("ALTER TABLE notifications "
               "RENAME COLUMN proposal_ids TO proposal_paths")
    ic.execute(
        "INSERT INTO notifications (ts, alias, name, status, report_path, "
        "summary, proposal_paths) VALUES (?, 'bg1', 'Run', 'done', '', '', "
        "?)",
        (now, '["suggestions/a.md", "suggestions/b.md"]'),
    )
    ic.commit()
    ic.close()

    lc = init_ledger_db(ledger_path)
    lc.execute("ALTER TABLE proposals ADD COLUMN relpath TEXT NOT NULL "
               "DEFAULT ''")
    lc.execute(f"CREATE INDEX {relpath_index} ON proposals(relpath)")
    for pid, typ, rp in ((11, "summary", "suggestions/a.md"),
                         (22, "decision", "suggestions/b.md")):
        lc.execute(
            "INSERT INTO proposals (id, type, actor, run_id, status, "
            "payload, source_refs, justification, reject_reason, "
            "created_at, updated_at, merged_at, title, relpath) VALUES "
            "(?, ?, 't', ?, 'awaiting_review', '', '[]', 'j', '', ?, ?, "
            "'', ?, ?)",
            (pid, typ, f"r{pid}", now + pid, now + pid, f"T{pid}", rp),
        )
    lc.commit()
    lc.close()
    return index_path, ledger_path


_RETAINED_PROPOSAL_COLS = (
    "id, type, actor, run_id, status, payload, source_refs, justification, "
    "reject_reason, created_at, updated_at, merged_at, title")


def _retire_state(index_path: Path, ledger_path: Path, notif_col: str):
    """(retained proposal rows, notification row) for before/after compare.
    ``notif_col`` is the notifications payload column under its CURRENT name
    (``proposal_paths`` pre-retirement, ``proposal_ids`` post)."""
    ic = sqlite3.connect(str(index_path))
    ic.row_factory = sqlite3.Row
    notif = tuple(ic.execute(
        "SELECT ts, alias, name, status, report_path, summary, "
        f"{notif_col} FROM notifications").fetchone())
    ic.close()
    lc = _ledger_conn(ledger_path)
    props = [tuple(r) for r in lc.execute(
        f"SELECT {_RETAINED_PROPOSAL_COLS} FROM proposals ORDER BY id"
    ).fetchall()]
    lc.close()
    return props, notif


@pytest.mark.parametrize("relpath_index",
                         ["sidx_proposals_relpath", "idx_proposals_relpath"])
def test_retire_drops_relpath_and_renames_notifications(vault_dir,
                                                        relpath_index):
    index_path, ledger_path = _build_retire_old_pair(vault_dir,
                                                     relpath_index)
    props_before, notif_before = _retire_state(
        index_path, ledger_path, "proposal_paths")
    assert len(props_before) == 2  # fixture sanity

    index_conn = init_db(index_path)
    result = retire_card_addressing(index_conn, ledger_path)

    # result describes what was done (non-empty on the old shape)
    assert result

    # ledger side: relpath column gone, its index gone (BOTH naming variants
    # — the legacy ``idx_`` prefix is the prod shape), rows otherwise intact
    lconn = _ledger_conn(ledger_path)
    cols = {r[1] for r in lconn.execute("PRAGMA table_info(proposals)")}
    assert "relpath" not in cols
    assert lconn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
        (relpath_index,)).fetchone() is None
    assert lconn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'index' "
        "AND tbl_name = 'proposals' AND sql LIKE '%relpath%'"
    ).fetchone()[0] == 0  # naming-agnostic: no relpath-referencing index left
    props_after = [tuple(r) for r in lconn.execute(
        f"SELECT {_RETAINED_PROPOSAL_COLS} FROM proposals ORDER BY id"
    ).fetchall()]
    assert props_after == props_before
    lconn.close()

    # index side: proposal_paths renamed to proposal_ids, value + rest intact
    ncols = {r[1] for r in index_conn.execute(
        "PRAGMA table_info(notifications)")}
    assert "proposal_ids" in ncols and "proposal_paths" not in ncols
    _, notif_after = _retire_state(index_path, ledger_path, "proposal_ids")
    assert notif_after == notif_before
    index_conn.close()


def test_retire_second_run_noop(vault_dir):
    index_path, ledger_path = _build_retire_old_pair(vault_dir)
    index_conn = init_db(index_path)
    assert retire_card_addressing(index_conn, ledger_path)  # first run acts
    before = _retire_state(index_path, ledger_path, "proposal_ids")

    assert retire_card_addressing(index_conn, ledger_path) == {}
    assert _retire_state(index_path, ledger_path, "proposal_ids") == before
    index_conn.close()


def test_retire_fresh_db_noop(vault_dir):
    """Task 1's new schema (no relpath, column already ``proposal_ids``) →
    the migration is a pure no-op returning {}."""
    index_path = vault_dir / ".sync" / "index.db"
    ledger_path = vault_dir / ".sync" / "ledger.db"
    ic = init_db(index_path)
    ic.close()
    lc = init_ledger_db(ledger_path)
    lc.close()

    index_conn = init_db(index_path)
    assert retire_card_addressing(index_conn, ledger_path) == {}
    index_conn.close()


def test_retire_relpath_branch_requires_sqlite_335(vault_dir, monkeypatch):
    """Version floor (docstring-declared): with relpath still present, a
    runtime below SQLite 3.35 raises RuntimeError with guidance instead of
    half-migrating — and the old shape survives the failed boot (rollback)."""
    index_path, ledger_path = _build_retire_old_pair(vault_dir)
    index_conn = init_db(index_path)
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 34, 0))
    with pytest.raises(RuntimeError, match="3\\.35"):
        retire_card_addressing(index_conn, ledger_path)
    # nothing was renamed/dropped: the old shape is still intact
    cols = {r[1] for r in index_conn.execute(
        "PRAGMA table_info(notifications)")}
    assert "proposal_paths" in cols
    lconn = _ledger_conn(ledger_path)
    assert "relpath" in {r[1] for r in
                         lconn.execute("PRAGMA table_info(proposals)")}
    lconn.close()
    index_conn.close()


def test_boot_sequence_retires_card_addressing_at_both_entries():
    """启动站位：main / mcp 双入口都在 promote_sessions 之后调用
    retire_card_addressing（2026-12-07 suggestions-retirement 双入口站位）。
    静态钉防「某入口漏登记」的静默回归——迁移是每机一次性动作，运行态测试
    （走 fixture）抓不到入口接线缺失。镜像 test_sessions_promotion 的同款钉。"""
    repo_root = Path(__file__).resolve().parents[1]
    for name in ("main.py", "mcp_server.py"):
        src = (repo_root / "server" / name).read_text(encoding="utf-8")
        assert "retire_card_addressing" in src, name
        assert src.index("promote_sessions(") < src.index(
            "retire_card_addressing("), name
