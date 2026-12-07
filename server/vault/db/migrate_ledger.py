"""First-boot migration of the authoritative-state tables from
``.sync/index.db`` into ``.sync/ledger.db`` (2026-10-31 ledger-file split,
L4; sessions promotion joined 2026-11-20, spec
``2026-11-20-sessions-ledger-promotion``).

The pre-split index DB still carries ``proposals`` / ``proposal_transitions``
/ ``snapshots`` / ``relatedness``. On the first boot after the split,
``main.py`` (and the other entry points) call :func:`migrate_ledger` AFTER
both ``init_db`` and ``init_ledger_db``: the rows move to the new file and
the source tables are dropped from index.db — the source of truth for the
four tables is ledger.db from that moment on.

The 2026-11-20 promotion adds :func:`promote_sessions` (same standing:
startup path, after both conns exist, before serving; both entry points
call it), moving the ``sessions`` table the same way — except the source is
RENAMED (``sessions_pre_ledger_migration``), never dropped: the rollback
window = rename back (spec §2.1-4; closed by the first recovery drill,
which wipes index.db — spec §6).

The 2026-12-07 suggestions-retirement adds :func:`retire_card_addressing`
(same standing: both entry points, after :func:`promote_sessions`), a
column-level cleanup on OLD databases — ``proposals.relpath`` (+ its index)
dropped from ledger.db, ``notifications.proposal_paths`` renamed to
``proposal_ids`` in index.db. PRAGMA-probed per side, so fresh databases
are a no-op.

Per-table branches:

- source table in main, target empty  → ``INSERT ... SELECT`` + ``DROP TABLE``
  on main (the normal first-boot path);
- source table in main, target NON-empty → a previous boot crashed between
  the INSERT and the DROP: keep BOTH copies, warn, drop nothing (the ledger
  copy is authoritative; the stale main copy is inert residue humans can
  remove);
- source table absent from main → no-op (already migrated / fresh DB).

The whole migration runs in ONE explicit transaction on the index connection
(the connection is autocommit, ``isolation_level=None``) so a crash cannot
leave a half-moved table. Ensuring the ledger file's tables also happens
INSIDE that transaction (``ensure_ledger_tables(index_conn, "ledger.")`` on
the ATTACHed database) — not on a second connection: the ``PRAGMA
journal_mode=WAL`` of a second-connection setup fails immediately against
the other process's in-flight write transaction (a journal-mode pragma does
not wait), which would corrupt a dual-process first boot (spec: main + MCP
starting together must arbitrate on WAL, not crash). With the in-transaction
setup, the second process parks on ``BEGIN IMMEDIATE`` until the first
commits, then finds the source tables already dropped → all "skipped".
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from .schema import _ensure_session_cols, ensure_ledger_tables

logger = logging.getLogger("md-vault.migrate")

TABLES = ("proposals", "proposal_transitions", "snapshots", "relatedness")

# Explicit column list (the _SESSION_COLS idiom; relpath retired per spec
# 2026-12-07-suggestions-retirement): the ledger target no longer carries
# ``relpath`` — the pre-split copy DISCARDS it (the synthetic card address
# is re-derivable from the row's own created_at/type/id columns; no
# backfill). ``title`` is not copied either: the target column defaults to
# '' (no backfill — same rule as _ensure_proposal_cols). Naming the columns
# on BOTH sides keeps the copy correct across every historical source
# shape (13-col pre-title, 14-col post-title, 13-col post-retirement); a
# positional ``SELECT *`` would mismatch (OperationalError). The other
# three tables gained no column, so the generic positional copy stays
# correct for them.
_PROPOSAL_COLS = ("id", "type", "actor", "run_id", "status", "payload",
                  "source_refs", "justification", "reject_reason",
                  "created_at", "updated_at", "merged_at")


def _table_exists(conn: sqlite3.Connection, schema: str, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM %s.sqlite_master WHERE type = 'table' AND name = ?"
        % schema,
        (name,),
    ).fetchone()
    return row is not None


def _attach_ledger(index_conn: sqlite3.Connection, ledger_path: Path) -> None:
    """ATTACH the ledger file as schema ``ledger`` on ``index_conn``.

    Idempotent across repeated calls on one connection (the second-boot
    no-op path re-runs the whole function): if a ``ledger`` attachment
    already exists it is detached first, since a second ``ATTACH ... AS
    ledger`` is an error.
    """
    attached = {
        r[1] for r in index_conn.execute("PRAGMA database_list")
    }
    if "ledger" in attached:
        index_conn.execute("DETACH DATABASE ledger")
    index_conn.execute("ATTACH DATABASE ? AS ledger", (str(ledger_path),))


def migrate_ledger(index_conn: sqlite3.Connection, ledger_path: Path) -> dict[str, str]:
    """Migrate the four tables out of ``index_conn``'s database into the
    ledger file. Idempotent: a second call is a no-op (all tables
    "skipped"). Returns a per-table report: ``migrated`` | ``kept-both`` |
    ``skipped``."""
    ledger_path = Path(ledger_path)
    _attach_ledger(index_conn, ledger_path)
    report: dict[str, str] = {}
    try:
        index_conn.execute("BEGIN IMMEDIATE")
        # Ensure the ledger file + its four tables exist (the entry points
        # call init_ledger_db first; this keeps the function self-contained
        # for callers that don't). Inside the transaction on the ATTACHed
        # database — see the module docstring for why NOT a second
        # connection.
        ensure_ledger_tables(index_conn, "ledger.")
        for table in TABLES:
            if not _table_exists(index_conn, "main", table):
                report[table] = "skipped"
                continue
            n = index_conn.execute(
                "SELECT count(*) FROM ledger.%s" % table
            ).fetchone()[0]
            if n:
                # Crash window: a previous boot inserted but did not drop.
                # The ledger copy is authoritative; keep both, warn.
                report[table] = "kept-both"
                logger.warning(
                    "ledger migration: %s exists in BOTH index.db and "
                    "ledger.db (%d rows in ledger) — keeping both copies; "
                    "the index.db copy is inert residue from a crashed "
                    "migration", table, n,
                )
                continue
            if table == "proposals":
                # explicit columns on BOTH sides — see _PROPOSAL_COLS
                cols = ", ".join(_PROPOSAL_COLS)
                index_conn.execute(
                    f"INSERT INTO ledger.proposals ({cols}) "
                    f"SELECT {cols} FROM main.proposals"
                )
            else:
                index_conn.execute(
                    "INSERT INTO ledger.%s SELECT * FROM main.%s" % (table, table)
                )
            index_conn.execute("DROP TABLE main.%s" % table)
            report[table] = "migrated"
            # Per-machine audit trail (spec §2.4-1): every boot that still
            # finds the table in index.db is a first boot after the split —
            # the warning in server.log IS the migration checkpoint.
            logger.warning(
                "ledger migration: %s found in index.db — moved to "
                "ledger.db (first boot after the 2026-10-31 split)", table,
            )
        index_conn.execute("COMMIT")
    except BaseException:
        index_conn.execute("ROLLBACK")
        raise
    finally:
        index_conn.execute("DETACH DATABASE ledger")
    return report


# Explicit column list (spec §2.1-2, review M2): the pre-promotion index
# table is 5-column CREATE + auto_approve appended by ALTER — ``SELECT *``
# would positionally couple to whatever shape the zombie happens to have.
_SESSION_COLS = ("id", "messages", "token_count", "last_active",
                 "created_at", "auto_approve")


def promote_sessions(index_conn: sqlite3.Connection,
                     ledger_path: Path) -> str:
    """Move the ``sessions`` table out of ``index_conn``'s database into
    the ledger file (spec 2026-11-20-sessions-ledger-promotion).

    Idempotent: after a completed promotion the source name is gone →
    ``"skipped"``. Returns the branch taken:

    - ``"migrated"`` — rows copied (explicit column list), count verified
      (mismatch raises → the single transaction rolls back → the boot fails
      visibly, spec §2.2), then the source is RENAMED to
      ``sessions_pre_ledger_migration`` (hidden, never dropped — rollback =
      rename back; the first recovery drill closes that window, spec §6).
      An EMPTY zombie (the upgrade boot where ``init_db`` of the old code
      had just created it) takes this branch too: rename to yield the name
      (spec §2.0).
    - ``"kept-both"`` — the ledger target is non-empty while the source
      still exists (half-state residue / re-upgrade after rollback: same
      ids may hold diverged content). Following the migrate_ledger precedent
      we NEVER silently resolve (no ``INSERT OR IGNORE``): warn with both
      row counts, skip the migration, boot continues — humans decide which
      copy wins (clearing the target re-triggers the move on next boot).
    - ``"skipped"`` — source table absent (already promoted / fresh DB).

    Same transaction discipline as :func:`migrate_ledger`: ONE explicit
    ``BEGIN IMMEDIATE`` on the index connection, ledger DDL ensured INSIDE
    it on the ATTACHed database, so a concurrent MCP-process promote parks
    on the write lock instead of racing.
    """
    ledger_path = Path(ledger_path)
    _attach_ledger(index_conn, ledger_path)
    try:
        index_conn.execute("BEGIN IMMEDIATE")
        # ledger side: DDL + auto_approve backfill on BOTH faces (see
        # ensure_ledger_tables / _ensure_session_cols — spec §2.1-1).
        ensure_ledger_tables(index_conn, "ledger.")
        if not _table_exists(index_conn, "main", "sessions"):
            index_conn.execute("COMMIT")
            return "skipped"
        # ancient zombies can predate the auto_approve ALTER; backfill the
        # source too so the explicit-column copy never sees a missing column.
        _ensure_session_cols(index_conn, "main.")
        src_rows = index_conn.execute(
            "SELECT count(*) FROM main.sessions").fetchone()[0]
        dst_rows = index_conn.execute(
            "SELECT count(*) FROM ledger.sessions").fetchone()[0]
        if dst_rows:
            logger.warning(
                "sessions promotion: sessions exists in BOTH index.db "
                "(%d rows) and ledger.db (%d rows) — kept-both: migration "
                "SKIPPED, boot continues; the ledger side is authoritative, "
                "the index.db copy at %s is human-adjudication residue "
                "(diverged same-id content must never be silently merged — "
                "clear the ledger side to re-trigger the move)",
                src_rows, dst_rows, index_conn.execute(
                    "PRAGMA database_list").fetchone()[2] or "?",
            )
            report = "kept-both"
        else:
            cols = ", ".join(_SESSION_COLS)
            index_conn.execute(
                f"INSERT INTO ledger.sessions ({cols}) "
                f"SELECT {cols} FROM main.sessions"
            )
            moved = index_conn.execute(
                "SELECT count(*) FROM ledger.sessions").fetchone()[0]
            if moved != src_rows:
                # cannot happen under one transaction; belt for the
                # "拒绝带疑迁移" rule (spec §2.2) — raise → ROLLBACK below.
                raise RuntimeError(
                    "sessions promotion: row count mismatch after copy "
                    f"(source {src_rows}, target {moved}) — refusing to "
                    "promote a doubtful migration"
                )
            index_conn.execute(
                "ALTER TABLE main.sessions RENAME TO sessions_pre_ledger_migration"
            )
            report = "migrated"
            logger.warning(
                "sessions promotion: %d session row(s) moved index.db → "
                "ledger.db; source renamed sessions_pre_ledger_migration "
                "(first boot after the 2026-11-20 promotion)", src_rows,
            )
        index_conn.execute("COMMIT")
    except BaseException:
        index_conn.execute("ROLLBACK")
        raise
    finally:
        index_conn.execute("DETACH DATABASE ledger")
    return report


def retire_card_addressing(index_conn: sqlite3.Connection,
                           ledger_path: Path) -> dict[str, str]:
    """Retire the synthetic card-addressing layer (spec
    2026-12-07-suggestions-retirement): the numeric proposal id IS the card
    address; the old ``relpath`` addressing keys are dropped, not migrated.

    Two independent column-level retirements, each PRAGMA-probed so a fresh
    (post-retirement) database is a no-op:

    - ``ledger.db`` ``proposals.relpath`` (+ the ``sidx_proposals_relpath``
      index) → DROPPED (no backfill — the id is the address);
    - ``index.db`` ``notifications.proposal_paths`` → RENAMED to
      ``proposal_ids`` (the run payload carries proposal ids now; the JSON
      value survives the rename untouched).

    The two tables live in DIFFERENT files (R6): proposals is in ledger.db
    (reached via the ``ledger`` ATTACH), notifications in index.db — each
    side is probed on its OWN file; probing the wrong one always finds
    nothing.

    Version floor: the proposals branch needs SQLite >= 3.35 (``ALTER TABLE
    ... DROP COLUMN``); below that floor WITH relpath still present the
    function raises RuntimeError with guidance instead of booting
    half-migrated. (The rename branch alone would only need >= 3.25; the
    floor is set by the DROP.) A fresh database never reaches the floor —
    the probe short-circuits before the guard.

    Returns a report of the actions taken (``"proposals.relpath":
    "dropped"``, ``"notifications.proposal_paths":
    "renamed-to-proposal_ids"``); a no-op returns ``{}``. Same transaction
    discipline as :func:`migrate_ledger`: ONE explicit ``BEGIN IMMEDIATE``
    on the index connection (ledger via ATTACH), so a concurrent main+MCP
    boot arbitrates on the write lock and the loser re-probes into a no-op.
    """
    ledger_path = Path(ledger_path)
    _attach_ledger(index_conn, ledger_path)
    report: dict[str, str] = {}
    try:
        index_conn.execute("BEGIN IMMEDIATE")
        # ledger side: proposals.relpath + its index (the table lives in
        # ledger.db — probing index.db would always find nothing).
        if _table_exists(index_conn, "ledger", "proposals"):
            cols = {
                r[1]
                for r in index_conn.execute(
                    "PRAGMA ledger.table_info(proposals)")
            }
            if "relpath" in cols:
                if sqlite3.sqlite_version_info < (3, 35, 0):
                    raise RuntimeError(
                        "retire_card_addressing: dropping "
                        "proposals.relpath requires SQLite >= 3.35 (this "
                        f"runtime: {sqlite3.sqlite_version}) — upgrade the "
                        "Python/SQLite runtime, or do it manually on a "
                        ">= 3.35 runtime in this exact order: "
                        "(1) DROP INDEX every index on proposals whose "
                        "definition references relpath (names in "
                        "sqlite_master — production has carried both the "
                        "legacy `idx_` and the `sidx_` prefix); "
                        "(2) ALTER TABLE proposals DROP COLUMN relpath — "
                        "the column drop fails while such an index still "
                        "references it; then reboot"
                    )
                # Drop EVERY index referencing the column, by its actual
                # name from sqlite_master — never a hardcoded prefix: the
                # live ledger carried the legacy `idx_proposals_relpath`
                # while the code dropped `sidx_proposals_relpath` (2026-12-07
                # prod crash: DROP COLUMN then hit the index-reference wall).
                blocking = [
                    r[0] for r in index_conn.execute(
                        "SELECT name FROM ledger.sqlite_master "
                        "WHERE type = 'index' AND tbl_name = 'proposals' "
                        "AND sql IS NOT NULL AND sql LIKE '%relpath%'")
                ]
                for idx_name in blocking:
                    index_conn.execute(
                        f'DROP INDEX ledger."{idx_name}"')
                index_conn.execute(
                    "ALTER TABLE ledger.proposals DROP COLUMN relpath")
                report["proposals.relpath"] = "dropped"
                logger.warning(
                    "retire_card_addressing: dropped proposals.relpath "
                    "(indexes: %s) from ledger.db — the numeric id is the "
                    "card address now (first boot after the 2026-12-07 "
                    "suggestions-retirement)",
                    ", ".join(blocking) if blocking else "none",
                )
        # index side: notifications.proposal_paths → proposal_ids (the
        # table lives in index.db — probing ledger.db would always find
        # nothing).
        if _table_exists(index_conn, "main", "notifications"):
            cols = {
                r[1]
                for r in index_conn.execute(
                    "PRAGMA main.table_info(notifications)")
            }
            if "proposal_paths" in cols:
                index_conn.execute(
                    "ALTER TABLE notifications "
                    "RENAME COLUMN proposal_paths TO proposal_ids")
                report["notifications.proposal_paths"] = (
                    "renamed-to-proposal_ids")
                logger.warning(
                    "retire_card_addressing: renamed "
                    "notifications.proposal_paths → proposal_ids in "
                    "index.db (first boot after the 2026-12-07 "
                    "suggestions-retirement)")
        index_conn.execute("COMMIT")
    except BaseException:
        index_conn.execute("ROLLBACK")
        raise
    finally:
        index_conn.execute("DETACH DATABASE ledger")
    return report
