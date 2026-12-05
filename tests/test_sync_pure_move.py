"""Pure-move deletion gate (spec 2026-12-05-sync-pure-move-deletion-gate-design).

The all-time deletion gate (``derive_deleted_hashes``) used to be filled ONLY
by delete rows — a pure server-side move (no delete) left the client's stale
copy unprotected once the windowed move rule's window expired (last_sync past
the move row) → the stale copy fell back to to_push → resurrection loop.
The fix: move rows carry pre_hash (file_ops move branch) and the gate marks
the move's SOURCE path stale when the row's pre_hash is non-empty (§2.2);
empty pre_hash is conservatively skipped (§3.4 — windowed move rule still
guards).

Covers T1–T8 of spec §5 (user decision §7: all land HERE;
test_deletion_rollback.py stays regression-only):

- T1 pure-move resurrection (core bug pin): stale copy → to_delete, NOT
  to_push, window expired.
- T2 move chain A→B→C: client holding A or B → both to_delete.
- T3 move-after-edit: stale (== pre_hash) → to_delete; rebuilt (≠ pre_hash)
  → to_push (G2).
- T4 move back to original (A→B→A): path alive on server → NOT to_delete
  (liveness check backstop).
- T5 empty pre_hash → conservative skip (§3.4): window rule still guards
  inside the window; outside it the copy stays to_push (never to_delete).
- T6 move→delete chain: the delete row's pre_hash OVERWRITES the move row's
  on the source path (seq ASC, latest wins) — no regression.
- T7 delete-row gate regression: delete semantics unchanged.
- T8 end-to-end: REAL apply_change move (production move branch) + /api/sync,
  window expired → to_delete contains the old path, to_push does not.

Test files are written in binary mode (AGENTS.md: Windows newline
translation would break hash equality).
"""
from __future__ import annotations

import hashlib
import time

from server.vault.db.changes import log_change
from server.vault.db.file_index import delete_file, upsert_file
from server.vault.orchestration.file_ops import apply_change


SAMPLE = b"# Test note\n\nSample content.\n"  # == notes/test.md in vault_dir fixture


def _h(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _seed_move(db_conn, src: str, dst: str, *, pre_hash: str = "",
               new_hash: str = "", ts: float | None = None):
    """Seed a move change_log row (+ files-table bookkeeping: src leaves the
    manifest, dst enters it) the way the fixed file_ops move branch would."""
    log_change(db_conn, dst, "moved", from_path=src, source="web",
               new_hash=new_hash, pre_hash=pre_hash, ts=ts)
    delete_file(db_conn, src)
    if new_hash:
        upsert_file(db_conn, dst, new_hash, time.time())


def _sync(client, local_files: dict, last_sync: float) -> dict:
    r = client.post("/api/sync", json={
        "device_name": "mac",
        "local_files": local_files,
        "logs": [],
        "last_sync": last_sync,
    })
    assert r.status_code == 200
    return r.json()


# ── T1: pure-move resurrection (core bug pin) ─────────────────────────────


def test_t1_pure_move_stale_copy_to_delete_not_push(client, vault_dir, db_conn):
    """Server moved A→B (clean); the client's last_sync is PAST the move row
    (window expired — the windowed move rule is blind) and the client still
    holds A with the pre-move hash. The all-time gate must judge it
    to_delete, never to_push (the resurrection hole)."""
    a, b = "notes/test.md", "notes/archived/test.md"
    h = _h(SAMPLE)
    _seed_move(db_conn, a, b, pre_hash=h, new_hash=h, ts=time.time() - 86400)
    body = _sync(client, {a: h}, time.time())  # window expired
    assert body["to_delete"] == [a]
    assert body["to_push"] == []


# ── T2: move chain A→B→C ───────────────────────────────────────────────────


def test_t2_move_chain_either_holder_to_delete(client, vault_dir, db_conn):
    """A→B→C: a client holding EITHER intermediate copy (A or B) is caught —
    both source paths carry stale entries (§3.1)."""
    a, b, c = "notes/test.md", "notes/b.md", "notes/c.md"
    ha, hb, hc = _h(b"content-a"), _h(b"content-b"), _h(b"content-c")
    _seed_move(db_conn, a, b, pre_hash=ha, new_hash=hb, ts=time.time() - 2 * 86400)
    _seed_move(db_conn, b, c, pre_hash=hb, new_hash=hc, ts=time.time() - 86400)
    for held, h in ((a, ha), (b, hb)):
        body = _sync(client, {held: h}, time.time())
        assert body["to_delete"] == [held], held
        assert body["to_push"] == []


# ── T3: move-after-edit ────────────────────────────────────────────────────


def test_t3_move_after_edit_stale_vs_rebuilt(client, vault_dir, db_conn):
    """A→B with content change (digest ≠ pre_hash). Client holding the OLD
    content (== pre_hash) → stale → to_delete; a client that REBUILT A with
    different content → genuine recreation → to_push (G2, §3.2)."""
    a, b = "notes/test.md", "notes/b.md"
    h_old, h_new = _h(b"old"), _h(b"new")
    _seed_move(db_conn, a, b, pre_hash=h_old, new_hash=h_new,
               ts=time.time() - 86400)
    body = _sync(client, {a: h_old}, time.time())
    assert body["to_delete"] == [a]
    assert body["to_push"] == []
    # Rebuilt with yet another content → genuine → to_push.
    body = _sync(client, {a: _h(b"rebuilt")}, time.time())
    assert body["to_push"] == [a]
    assert body["to_delete"] == []


# ── T4: move back to original ──────────────────────────────────────────────


def test_t4_move_back_to_original_not_deleted(client, vault_dir, db_conn):
    """A→B→A: A is ALIVE on the server again — the liveness check skips the
    deletion gate, so the client's copy of A is NOT to_delete even though
    out[A] carries a stale entry (§3.3)."""
    a, b = "notes/test.md", "notes/b.md"
    h = _h(SAMPLE)
    _seed_move(db_conn, a, b, pre_hash=h, new_hash=h, ts=time.time() - 2 * 86400)
    _seed_move(db_conn, b, a, pre_hash=h, new_hash=h, ts=time.time() - 86400)
    body = _sync(client, {a: h}, time.time())
    assert a not in body["to_delete"]
    assert body["to_push"] == []


# ── T5: empty pre_hash → conservative skip (§3.4 decision) ─────────────────


def test_t5_empty_pre_hash_conservative_skip(client, vault_dir, db_conn):
    """A move row WITHOUT pre_hash (old_hash unavailable, rare) is
    conservatively SKIPPED by the all-time gate — it must NOT be marked
    to_delete on hash alone (would misjudge genuine rebuilds). Protection
    falls back to the windowed move rule: inside the window → to_delete;
    outside it → to_push (never to_delete)."""
    a, b = "notes/test.md", "notes/b.md"
    h = _h(b"content")
    _seed_move(db_conn, a, b, pre_hash="", new_hash=h, ts=time.time() - 86400)
    # Inside the window: the move rule claims the stale copy (its hash
    # matches the server's new path).
    body = _sync(client, {a: h}, 1.0)
    assert body["to_delete"] == [a]
    assert body["to_push"] == []
    # Outside the window: the gate skips (empty pre_hash) → stays to_push.
    body = _sync(client, {a: h}, time.time())
    assert body["to_push"] == [a]
    assert body["to_delete"] == []


# ── T6: move→delete chain, no regression ───────────────────────────────────


def test_t6_move_then_delete_chain_delete_row_wins(client, vault_dir, db_conn):
    """A→B then B deleted: the delete row's pre_hash OVERWRITES the move
    row's on path A (seq ASC, latest wins) — exactly as before the pure-move
    gate existed (§2.2 safety argument)."""
    a, b = "notes/test.md", "notes/b.md"
    h_a, h_b = _h(b"at-a"), _h(b"at-b")
    _seed_move(db_conn, a, b, pre_hash=h_a, new_hash=h_b,
               ts=time.time() - 2 * 86400)
    log_change(db_conn, b, "deleted", source="web", pre_hash=h_b,
               ts=time.time() - 86400)
    delete_file(db_conn, b)
    # Client holds A with the LATER pre-image (h_b) → to_delete proves the
    # delete row overwrote the move row's entry (h_a would mean to_push).
    body = _sync(client, {a: h_b}, time.time())
    assert body["to_delete"] == [a]
    assert body["to_push"] == []


# ── T7: delete-row gate regression ─────────────────────────────────────────


def test_t7_delete_row_gate_semantics_unchanged(client, vault_dir, db_conn):
    """Plain delete-row gate: stale copy (== pre_hash) → to_delete;
    recreated with different content → to_push. Delete semantics are
    untouched by the pure-move gate (§5 T7)."""
    a = "notes/test.md"
    h = _h(SAMPLE)
    log_change(db_conn, a, "deleted", source="web", pre_hash=h,
               ts=time.time() - 86400)
    delete_file(db_conn, a)
    body = _sync(client, {a: h}, time.time())
    assert body["to_delete"] == [a]
    assert body["to_push"] == []
    body = _sync(client, {a: _h(b"recreated")}, time.time())
    assert body["to_push"] == [a]
    assert body["to_delete"] == []


# ── T8: end-to-end, real move branch ───────────────────────────────────────


def test_t8_end_to_end_real_move_window_expired(client, vault_dir, db_conn,
                                                 ledger_conn):
    """End-to-end: a REAL server-side move through the production move branch
    (apply_change) books the move row WITH pre_hash; after the window
    expires, /api/sync reports the old path in to_delete and NOT in to_push
    (§5 T8 — pins the file_ops pre_hash booking together with the gate)."""
    a, b = "notes/test.md", "notes/archived/test.md"
    h = _h(SAMPLE)
    (vault_dir / b).parent.mkdir(parents=True)
    (vault_dir / a).rename(vault_dir / b)  # real disk move
    apply_change(db_conn, vault_dir, b, "moved", source="web", from_path=a,
                 ledger_conn=ledger_conn)
    body = _sync(client, {a: h}, time.time() + 60)  # window expired
    assert body["to_delete"] == [a]
    assert body["to_push"] == []