"""Archive-flywheel observation state: dst_roots pins + per-target heartbeat.

Both tables live in ``index.db`` (schema.init_db): this is *observation*
state — what the server has seen clients claim and when they last reported
alive — not authoritative user data. A recovery drill that drops the
rebuildable index therefore self-heals within one archive cycle (spec
2026-12-01 §3.3: 心跳表 index.db、恢复演练丢表 → 灯红 ≤1 interval 自愈;
the pin table joins the same domain — pins are re-observed on the next
/plan, spec plan 卡① 「pin 是 server 观察事实，operational，与心跳同库」).

Concurrency: same discipline as :mod:`trigger_state` — mutation functions
hold the shared ``_db_lock`` internally (the named functions ARE the
interface); pure reads stay lock-free.
"""
from __future__ import annotations

import json
import sqlite3

from .schema import _db_lock


# ── Pins (target → claimed dst namespace roots) ────────────────────────────

def get_pin(conn: sqlite3.Connection, target: str) -> list[str] | None:
    """The pinned dst_roots list for ``target``, or None when never seen."""
    row = conn.execute(
        "SELECT dst_roots FROM archive_pins WHERE target = ?", (target,)
    ).fetchone()
    if row is None:
        return None
    try:
        roots = json.loads(row[0])
    except (ValueError, TypeError):
        return []
    return [str(r) for r in roots] if isinstance(roots, list) else []


def list_pins(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """All pins ``{target: [dst_root, …]}`` (cross-target overlap checks)."""
    out: dict[str, list[str]] = {}
    for row in conn.execute("SELECT target, dst_roots FROM archive_pins"):
        try:
            roots = json.loads(row[1])
        except (ValueError, TypeError):
            roots = []
        out[row[0]] = [str(r) for r in roots] if isinstance(roots, list) else []
    return out


def set_pin(conn: sqlite3.Connection, target: str, roots: list[str],
            ts: float) -> None:
    """Upsert the target's pinned dst_roots (first pin or drift rewrite)."""
    with _db_lock:
        conn.execute(
            "INSERT INTO archive_pins (target, dst_roots, pinned_at) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT(target) DO UPDATE SET dst_roots = excluded.dst_roots",
            (target, json.dumps(roots, ensure_ascii=False), ts),
        )
        conn.commit()


# ── Heartbeat (freshness light's positive source) ─────────────────────────

def get_heartbeat(conn: sqlite3.Connection, target: str) -> dict | None:
    """The target's heartbeat row, or None when never seen."""
    row = conn.execute(
        "SELECT last_ok, last_ok_ts, last_batch_id, last_seen_ts "
        "FROM archive_heartbeat WHERE target = ?", (target,)
    ).fetchone()
    if row is None:
        return None
    return {"last_ok": row[0], "last_ok_ts": row[1],
            "last_batch_id": row[2], "last_seen_ts": row[3]}


def record_heartbeat(conn: sqlite3.Connection, target: str, batch_id: str,
                     ok: bool, ts: float, iso: str) -> None:
    """Book one heartbeat. ``last_ok`` advances ONLY on ok=true ([r5-P2-4]).

    The row itself is created/refreshed on every beat (``last_seen_ts`` /
    ``last_batch_id`` are observation facts regardless of the verdict) —
    only the freshness anchor is gated on success.
    """
    with _db_lock:
        conn.execute(
            "INSERT INTO archive_heartbeat "
            "(target, last_ok, last_ok_ts, last_batch_id, last_seen_ts) "
            "VALUES (?, NULL, NULL, ?, ?) "
            "ON CONFLICT(target) DO UPDATE SET "
            "last_batch_id = excluded.last_batch_id, "
            "last_seen_ts = excluded.last_seen_ts",
            (target, batch_id, ts),
        )
        if ok:
            conn.execute(
                "UPDATE archive_heartbeat SET last_ok = ?, last_ok_ts = ? "
                "WHERE target = ?",
                (iso, ts, target),
            )
        conn.commit()
