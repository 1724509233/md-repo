"""Proposal record SQL face: the ``proposals`` / ``proposal_transitions``
mutations (lock-holding, card 5) and the lock-free read face (card 6b sink).

Split along the lock boundary: this module owns ALL the SQL (mutations below
run inside the shared ``_ledger_lock``; the read face never takes the lock);
``server/services/proposals.py`` keeps the record-dict shaping, the
state-machine orchestration (transition legality, the authorization policy,
event publishing) and the dual-domain folding (trail / list_trails).

Concurrency (card 5): the lock is held INTERNALLY by these functions —
outside ``server/vault`` ``_ledger_lock`` is no longer importable, the named
functions are the interface. Reads stay lock-free: the single non-reentrant
lock must never be held by a reader (a reader inside a locked section would
deadlock the same thread).

Import direction (pinned): this module must NOT import
``server/services/proposals.py`` (that would be a cycle — proposals depends on
proposal_records). It returns ids/rows only; the record-dict shaping stays
in ``server/services/proposals.py`` (the caller reads the record back through the
lock-free ``record()`` after the mutation returns).
"""
from __future__ import annotations

import sqlite3
import time

from .schema import _ledger_lock


def create(
    conn: sqlite3.Connection,
    type: str,
    actor: str,
    run_id: str,
    payload_json: str,
    source_refs_json: str,
    justification: str,
    now: float,
    title: str = "",
) -> int:
    """Insert a new proposal record with ``status='pending'``; returns the id.

    Compound in ONE lock: the proposals INSERT + the creation
    ``proposal_transitions`` row — a pure INSERT (the synthetic card
    addressing column is retired, spec 2026-12-07-suggestions-retirement:
    the numeric id IS the card address). The caller validates the type /
    source_refs and shapes the JSON before calling. ``title`` is the card's
    short display title (plan 2026-11-26-proposal-title-column); ``""`` =
    absent/legacy, stored verbatim (normalization lives in the tool layer).
    """
    with _ledger_lock:
        cur = conn.execute(
            """
            INSERT INTO proposals
                (type, actor, run_id, status, payload, source_refs, justification,
                 reject_reason, created_at, updated_at, merged_at, title)
            VALUES (?, ?, ?, 'pending', ?, ?, ?, '', ?, ?, '', ?)
            """,
            (type, actor, run_id, payload_json, source_refs_json,
             justification, now, now, title),
        )
        record_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO proposal_transitions
                (proposal_id, from_status, to_status, actor, ts, reason)
            VALUES (?, NULL, 'pending', ?, ?, 'created')
            """,
            (record_id, actor, now),
        )
        conn.commit()
    return record_id


def advance(
    conn: sqlite3.Connection,
    record_id: int,
    cur_status: str,
    new_status: str,
    new_reason: str,
    merged_at: str,
    actor: str,
    reason: str,
) -> int:
    """The SOLE status UPDATE (invariant 11): conditional on the expected
    pre-state. Returns the affected row count; 0 = the record moved
    underneath us (concurrent decision) — the caller raises ``ValueError``
    and the losing path writes zero side effects (no transitions row).

    Compound UPDATE + transitions INSERT in ONE lock.
    """
    with _ledger_lock:
        now = time.time()
        cur = conn.execute(
            "UPDATE proposals SET status = ?, reject_reason = ?, merged_at = ?, "
            "updated_at = ? WHERE id = ? AND status = ?",
            (new_status, new_reason, merged_at, now, record_id, cur_status),
        )
        if cur.rowcount == 0:
            return 0
        conn.execute(
            "INSERT INTO proposal_transitions "
            "(proposal_id, from_status, to_status, actor, ts, reason) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (record_id, cur_status, new_status, actor, now, reason),
        )
        conn.commit()
        return cur.rowcount


def revive_rearm(conn: sqlite3.Connection, record_id: int) -> None:
    """TTL re-arm (revive, Q5): ``created_at`` is ``expire_overdue``'s
    window base, so it is set to now — the original creation moment stays
    in the ``proposal_transitions`` created row (no audit loss).
    Conditional on the status the revive just wrote."""
    with _ledger_lock:
        conn.execute(
            "UPDATE proposals SET created_at = ? "
            "WHERE id = ? AND status = 'awaiting_review'",
            (time.time(), record_id),
        )
        conn.commit()


# ── Read face (lock-free; card 6b SQL sink) ────────────────────────────────
#
# Reads never take the lock (same discipline as the mutations above: the
# single non-reentrant lock must never be held by a reader); row → dict
# shaping and all orchestration stay in server/services/proposals.py.
#
# The change_log reader is the dual-domain seam (trail / list_trails are
# the codebase's only dual-domain queries): the index.db handle is passed
# explicitly (index_conn), kept here beside the transition reads they feed.
# (The two per-batch/per-path readers died with the trail rework —
# spec 2026-12-07-suggestions-retirement, ruling R12.)


def get_proposal_row(conn: sqlite3.Connection, record_id: int):
    """One ``proposals`` row by id, or None."""
    return conn.execute(
        "SELECT * FROM proposals WHERE id = ?", (record_id,)
    ).fetchone()


def get_proposal_rows(conn: sqlite3.Connection, status: str | None = None):
    """All ``proposals`` rows (id order); optionally filtered by status."""
    if status is None:
        return conn.execute("SELECT * FROM proposals ORDER BY id").fetchall()
    return conn.execute(
        "SELECT * FROM proposals WHERE status = ? ORDER BY id", (status,)
    ).fetchall()


def get_proposal_rows_by_run(
    conn: sqlite3.Connection, run_id: str, since_ts: float
):
    """``proposals`` rows produced by a run (created at or after
    ``since_ts``), id order."""
    return conn.execute(
        "SELECT * FROM proposals WHERE run_id = ? AND created_at >= ? ORDER BY id",
        (run_id, since_ts),
    ).fetchall()


def get_errata_revision_rows(conn: sqlite3.Connection):
    """``proposals`` rows of type ``errata`` in the TERMINAL revision states
    (``merged`` / ``repo_pending``), id order — the revision-history read
    face (spec 2026-12-09 §5 开问 4, plan 2026-12-10 T14): the errata card
    view is retired; the web revision-history panel reads the authoritative
    ledger (proposals + change_log via ``get_change_log_rows_by_batches``),
    never the retired ``errata_index`` projection. (applied merged into
    merged, spec 2026-12-11 §3.6.)

    Status gate rationale: a revision-history entry = a revision that
    HAPPENED (merged; repo_pending = revision queued for the repository
    mirror — zero vault writes but the audit row is real). Non-terminal
    states (pending/awaiting_review/conflict/rejected/expired/malformed) are
    queue states, not history — they belong to the proposals page. Target
    matching (payload JSON) and the change_log join stay in the caller (the
    route layer shapes the response); lock-free like the rest of the read
    face."""
    return conn.execute(
        "SELECT * FROM proposals WHERE type = 'errata' "
        "AND status IN ('merged', 'repo_pending') ORDER BY id"
    ).fetchall()


def get_transition_rows_for_ids(ledger_conn: sqlite3.Connection, ids):
    """Transitions for many proposal ids (ts order)."""
    marks = ",".join("?" * len(ids))
    return ledger_conn.execute(
        "SELECT t.id, t.ts, t.actor, t.to_status, t.proposal_id "
        "FROM proposal_transitions t "
        f"WHERE t.proposal_id IN ({marks}) ORDER BY t.ts",
        ids,
    ).fetchall()


def get_transition_rows_for_proposal(
    ledger_conn: sqlite3.Connection, proposal_id: int
):
    """One record's state-machine history (ts order)."""
    return ledger_conn.execute(
        "SELECT id, ts, actor, to_status FROM proposal_transitions "
        "WHERE proposal_id = ? ORDER BY ts",
        (proposal_id,),
    ).fetchall()


def get_change_log_rows_by_batches(index_conn: sqlite3.Connection, batch_ids):
    """``change_log`` rows carrying any of the batch ids (carries batch_id
    for the caller's folding)."""
    marks = ",".join("?" * len(batch_ids))
    return index_conn.execute(
        "SELECT seq, ts, source, op, path, batch_id FROM change_log "
        f"WHERE batch_id IN ({marks})",
        batch_ids,
    ).fetchall()
