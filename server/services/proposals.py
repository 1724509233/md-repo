"""Proposal records (reversible-automation v2a, P0).

The DB row in the ``proposals`` table is the single source of truth for
proposal state. v2a (D25): the proposal channel lands **no file** — no
projection under ``suggestions/``, no change_log row. The record plus the
``proposal_transitions`` state ledger are the whole state (the console is
the sole human face; the channel produces zero file rows).

Card address: ``relpath`` = ``suggestions/YYYY-MM-DD_<type>_p<id>.md``
(date = creation date, ``id`` = the record primary key — deterministic and
collision-free). The relpath is the card's addressing identifier (console
URLs, notification deep links); it is a *synthetic* value — v2a records
have no backing file and the directory stays zero-change end to end.
Legacy projection files from pre-v2a runs are inert artifacts: never
re-rendered, never imported, and direct writes into ``suggestions/`` are
refused by the vault gate.

State machine (illegal transitions raise ``ValueError``):

    pending → processing → adopted | awaiting_review | failed
    adopted → merged | failed    (merge failure → failed: read-only archive;
                                  remedy = the agent re-proposes a new record, v2.2 Q6)
    awaiting_review → adopted | rejected | expired
    expired → awaiting_review    (revive — human-only, invariant 12)

Authorization tiers (spec §四 verb catalog — the full-table replacement of
constitution v0.1 §5, "授权初分表"):

- ``entity_index`` / ``relatedness`` → auto channel (adopted after
  processing): regenerable machine-zone artifacts (entity index section;
  the relatedness DB edge — delete the row / mark it ignored to reverse).
- ``summary`` / ``errata`` / ``reminder`` → review channel
  (awaiting_review after processing): LLM-unique output whose pre-image is
  the only archive (summaries), the single-gate contradiction card (errata:
  adopt = confirmation; materialization is a human act), and additions to
  the person's life (reminder).

Retired types (D5, spec §四 "退役三件"): ``link`` (machine relations now
live in the relatedness ledger, never in user files), ``correction``
(exact user-text replacement is the human-only ``rebase``; surfacing
contradictions is ``errata``), ``archive`` (automation never moves user
files — the sentinel reports read-only). Retired rows created before the
cutover keep working on every read path (scan / console / counts): no
validator touches ``row["type"]`` on reads; ``create`` rejects retired types
(the propose tool family has no retired member — the operational redirects
moved to ``proposal_schema.RETIRED_REDIRECTS``, consumed by the MCP channel
only; internal tool surface retired, D6).
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime

from ..core import events
from ..core.constants import (  # noqa: F401  public re-export: consumers import these names from HERE (card 13 族一: the literals moved to core)
    PROPOSALS_DIR,
    VALID_TYPES,
)
from ..vault.db import proposal_records
from .proposal_schema import normalize_title

# Spec §四: regenerable machine-zone writes = auto; LLM-unique output and
# human-facing additions = review. errata materialization is a human gate
# (single gate: adopt = confirmation; the system never touches the user
# area before materialization, D6).
AUTO_TYPES = frozenset({"entity_index", "relatedness"})
REVIEW_TYPES = frozenset({"summary", "errata", "reminder"})

# Retired by the v2 verb catalog (D5). Kept as documentation + test anchor:
# the operational redirects live in services/proposal_schema.py
# (RETIRED_REDIRECTS) for the MCP channel to consume; the internal tool
# surface has no retired entry (the redirects were removed there, D6), and
# the read paths (scan / console / counts) must tolerate legacy rows
# of these types without crashing (frozen constraint: no validator may
# reject a row's type on read).
RETIRED_TYPES = frozenset({"link", "correction", "archive"})

# No function here touches the file ledger: v2a (D25) the proposal channel
# lands no file — create/advance write only the record row and its
# proposal_transitions rows (the sole state ledger; zero change_log rows).
# The file channel's writer-side convention (ledger.register → watcher
# consumer → ledger.consume → exactly ONE apply_change row) is untouched.
# ``events.publish("proposal")`` fires only on ``adopted`` — the executor's
# sole actionable state.

TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"processing"}),
    "processing": frozenset({"adopted", "awaiting_review", "failed"}),
    "adopted": frozenset({"merged", "failed"}),
    "awaiting_review": frozenset({"adopted", "rejected", "expired"}),
    "failed": frozenset(),
    "merged": frozenset(),
    "rejected": frozenset(),
    "expired": frozenset({"awaiting_review"}),
}

# Awaiting-review proposals older than this are expired (待审队列也要遗忘).
EXPIRE_AFTER_S = 14 * 86400


# ── Record access ─────────────────────────────────────────────────────────

def _row_to_record(row) -> dict:
    """Map a proposals-table row to the canonical record dict."""
    def _json(value, default):
        if not value:
            return default
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return default
        # default=None marks "no type expectation" (payload): accept any JSON.
        if default is None or isinstance(parsed, type(default)):
            return parsed
        return default

    return {
        "id": row["id"],
        "type": row["type"],
        "actor": row["actor"],
        "run_id": row["run_id"],
        "status": row["status"],
        "payload": _json(row["payload"], None),
        "source_refs": _json(row["source_refs"], []),
        "justification": row["justification"],
        "reject_reason": row["reject_reason"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "merged_at": row["merged_at"],
        "relpath": row["relpath"],
        # Display title (plan 2026-11-26-proposal-title-column): the column
        # is the primary source; '' = legacy/absent → display_title's
        # fallback chain. ``or ""`` guards NULL on externally-shaped rows.
        "title": row["title"] or "",
    }


def record(conn, record_id: int) -> dict | None:
    """Fetch one proposal record by id, or None when absent."""
    row = proposal_records.get_proposal_row(conn, record_id)
    return _row_to_record(row) if row is not None else None


def record_by_relpath(conn, relpath: str) -> dict | None:
    """Fetch the proposal record owning a card relpath, or None.

    The console URLs stay relpath-based; this is the record lookup behind
    them (v2a: the row is the state; the relpath is a synthetic card
    identifier with no backing file).
    """
    row = proposal_records.get_proposal_row_by_relpath(conn, relpath)
    return _row_to_record(row) if row is not None else None


def scan(conn, status: str | None = None) -> list[dict]:
    """All proposal records (id order); optionally filtered by status."""
    rows = proposal_records.get_proposal_rows(conn, status)
    return [_row_to_record(r) for r in rows]


def records_by_run(conn, run_id: str, since_ts: float) -> list[dict]:
    """Records produced by a run (created at or after ``since_ts``), id order.

    ``since_ts`` is the run's start timestamp; run ids are unique per run,
    the bound guards against clock-skew duplicates of a reused id.
    """
    rows = proposal_records.get_proposal_rows_by_run(conn, run_id, since_ts)
    return [_row_to_record(r) for r in rows]


# ── Policy (authorization initial split) ─────────────────────────────────

def authorization(type_: str) -> str:
    """Policy function: post-processing state for a proposal type.

    auto types → ``adopted``; review types → ``awaiting_review``.
    Unknown type raises ``ValueError``.
    """
    if type_ in AUTO_TYPES:
        return "adopted"
    if type_ in REVIEW_TYPES:
        return "awaiting_review"
    raise ValueError(f"unknown proposal type: {type_!r}")


# ── Creation ──────────────────────────────────────────────────────────────

def create(
    conn,
    vault_dir,
    type: str,
    actor: str,
    run_id: str,
    source_refs: list[str],
    justification: str,
    payload: dict | None = None,
    now: float | None = None,
    title: str = "",
) -> dict:
    """Insert a new proposal record with ``status: pending``.

    Returns the created record dict. v2a (D25): no file is written — the
    channel books no change_log row; the record + the creation transition
    row are the whole state. ``now`` is injectable (tests) and fixes both
    created_at and the card relpath's date. ``title`` is the card's short
    display title — accepted RAW and normalized here via
    ``proposal_schema.normalize_title`` (spec 2026-11-26 §3.1: the old
    contract "create only ever receives the finished product" is revised to
    "create takes raw input and normalizes" — with MCP bypassing the tool
    layer this is the single choke point covering both channels); the
    default keeps direct callers/tests working, '' marks a legacy/absent
    title for the read-side fallback chain.
    """
    if type not in VALID_TYPES:
        raise ValueError(f"unknown proposal type: {type!r}")
    if not isinstance(source_refs, list):
        raise ValueError("source_refs must be a list")
    title = normalize_title(title)

    now = now if now is not None else time.time()
    # The row-write section (INSERT → relpath → creation transition, ONE
    # lock) is proposal_records.create (card 5: the vault.db write face
    # holds the lock internally); this module keeps the policy + shaping.
    record_id = proposal_records.create(
        conn, type, actor, str(run_id or ""),
        json.dumps(payload) if payload is not None else "",
        json.dumps([str(r) for r in source_refs], ensure_ascii=False),
        justification, now, title=title)
    rec = record(conn, record_id)
    return rec


# ── State machine ─────────────────────────────────────────────────────────

def advance(
    conn,
    vault_dir,
    record_id: int,
    new_status: str,
    actor: str,
    reject_reason: str = "",
) -> dict:
    """Transition a proposal record to ``new_status`` (legal moves only).

    Updates the row and appends a proposal_transitions row (the state
    ledger). v2a (D25): no file write, no change_log row — state moves in
    the record only. ``events.publish("proposal")`` fires only on
    ``adopted``. Returns the updated record. Raises ``ValueError`` on
    illegal transitions (including unknown ``new_status`` and the
    invariant-11 concurrent-decision case: the conditional UPDATE matched
    zero rows because the record moved between our read and write) and
    ``FileNotFoundError`` if the record is missing.
    """
    rec = record(conn, record_id)
    if rec is None:
        raise FileNotFoundError(f"proposal not found: {record_id}")

    cur_status = rec["status"]
    if new_status not in TRANSITIONS.get(cur_status, frozenset()):
        raise ValueError(
            f"illegal transition: {cur_status or '<empty>'} → {new_status}"
        )

    # Invariant 12: the expired → awaiting_review revive route is
    # human-only — the agent tool surface has no revive entry, and any
    # non-human actor on this edge is refused before any write.
    if (cur_status == "expired" and new_status == "awaiting_review"
            and actor != "human"):
        raise ValueError("revive is human-only (invariant 12)")

    merged_at = rec["merged_at"]
    if new_status == "merged":
        merged_at = datetime.now().isoformat(timespec="seconds")
    new_reason = rec["reject_reason"]
    if reject_reason:
        new_reason = reject_reason

    # Row-write section: one conditional UPDATE (invariant 11 — the UPDATE
    # is guarded on the pre-state we read, so a concurrent decision from
    # the other channel loses with zero side effects; see
    # proposal_records.advance — the vault.db write face holds the lock
    # internally, card 5).
    n = proposal_records.advance(conn, record_id, cur_status, new_status,
                                 new_reason, merged_at, actor, reject_reason)
    if n == 0:
        raise ValueError(
            f"illegal pre-state: expected {cur_status!r} but the record moved "
            "(invariant 11 — concurrent decision)"
        )

    updated = record(conn, record_id)

    # Event wakeup: only adopted (executor's sole actionable state).
    if new_status == "adopted":
        events.publish("proposal", {"relpath": updated["relpath"], "status": new_status})

    return updated


def process_proposal(conn, vault_dir, record_id: int, actor: str) -> dict:
    """pending → processing → the authorized post-processing state.

    Applies the authorization policy for the proposal's type (auto →
    adopted, review → awaiting_review). Convenience for the two-transition
    sequence; each transition records a proposal_transitions row (v2a:
    zero file landing — the state ledger is the whole state).
    """
    rec = record(conn, record_id)
    if rec is None:
        raise FileNotFoundError(f"proposal not found: {record_id}")
    if rec["status"] != "pending":
        raise ValueError(
            f"process_proposal requires status pending, got {rec['status']!r}"
        )
    target = authorization(rec["type"])
    advance(conn, vault_dir, record_id, "processing", actor=actor)
    return advance(conn, vault_dir, record_id, target, actor=actor)


# ── Expiry ────────────────────────────────────────────────────────────────

def expire_overdue(conn, vault_dir, now_ts: float | None = None) -> int:
    """Expire ``awaiting_review`` records older than 14 days (created_at).

    Returns the number expired. Each expiry records a proposal_transitions
    row (actor = "system"); v2a: no file write.
    """
    now = now_ts if now_ts is not None else time.time()
    count = 0
    for rec in scan(conn, status="awaiting_review"):
        if now - rec["created_at"] <= EXPIRE_AFTER_S:
            continue
        advance(conn, vault_dir, rec["id"], "expired", actor="system")
        count += 1
    return count


def revive(conn, vault_dir, record_id: int) -> dict:
    """Human-only expired → awaiting_review (invariant 12): the sole route
    back into the review queue after expiry.

    The advance carries ``actor="human"`` (the decision's actor). The TTL
    window re-arms (Q5): ``created_at`` is ``expire_overdue``'s window base,
    so it is set to now — the original creation moment stays in the
    ``proposal_transitions`` created row (no audit loss). Raises
    ``FileNotFoundError`` when the record is absent and ``ValueError`` when
    its status is not ``expired`` (same parity as ``advance`` / the
    adopt endpoint's 404/400). Returns the updated record dict with
    ``actor`` = the decision's actor.
    """
    rec = record(conn, record_id)
    if rec is None:
        raise FileNotFoundError(f"proposal not found: {record_id}")
    if rec["status"] != "expired":
        raise ValueError(f"revive requires status expired, got {rec['status']!r}")
    advance(conn, vault_dir, record_id, "awaiting_review", actor="human")
    # TTL re-arm under the shared DB lock (see create(); the vault.db write
    # face holds the lock internally, card 5).
    proposal_records.revive_rearm(conn, record_id)
    out = record(conn, record_id)
    out["actor"] = "human"  # the decision's actor (revive is human-only)
    return out


# ── Read face (console / status / trail) ───────────────────────────────────
# Split along the lock boundary (card 5): this module keeps the read face
# (record/scan/trail/status) + the state-machine orchestration (legality,
# authorization policy, event publishing); the write SQL lives in
# vault.db.proposal_records — lock-holding mutation functions (outside
# server/vault the shared mutation lock is no longer importable, the named
# functions are the interface). The route layer calls into these functions;
# the DB shape stays in the vault.

# Console sort priority: actionable states first, terminal + parse failures
# last. awaiting_review is the human's review queue, so it always comes first.
STATUS_ORDER = {
    "awaiting_review": 0,
    "pending": 1,
    "adopted": 2,
    "processing": 3,
    "failed": 4,
    "rejected": 5,
    "expired": 6,
    "merged": 7,
    "malformed": 8,
}


def title(record: dict) -> str:
    """Console display title for a record: the first source ref (the note
    the proposal is about), falling back to the type. Records carry no
    free-form title (v1's body H1); this keeps the response shape stable."""
    refs = record.get("source_refs") or []
    return refs[0] if refs else (record.get("type") or "")


# Synthetic card-slug stem (v2a: ``suggestions/YYYY-MM-DD_<type>_p<id>.md``)
# — never a meaningful heading, so the stem fallback layer skips it.
_SYN_STEM = re.compile(r"^\d{4}-\d{2}-\d{2}_.+_p\d+$")


def display_title(record: dict) -> str:
    """Human-facing short title for queue cards and the co-review reminder:
    the four-level chain (plan 2026-11-26-proposal-title-column) — the
    persisted ``title`` column is the primary source (propose 必填保证新行
    恒命中此层), and the three fallback layers only serve legacy/abnormal
    rows: justification's first non-empty stripped line (truncated to 40
    chars + ``…``), the card relpath's stem unless it is a synthetic slug,
    and the type. Distinct from ``title()`` (the source-ref pointer) — the
    proposals page never shows a bare ref path as a heading. Pure; tolerant
    of partial record dicts.
    """
    t = (record.get("title") or "").strip()
    if t:
        return t
    for line in (record.get("justification") or "").splitlines():
        line = line.strip()
        if line:
            return line if len(line) <= 40 else line[:40] + "…"
    stem = (record.get("relpath") or "").split("/")[-1].removesuffix(".md")
    if stem and not _SYN_STEM.match(stem):
        return stem
    return record.get("type") or ""


def list_trails(ledger_conn, index_conn, items: list[dict]) -> list[list[dict]]:
    """Per-item trails (newest first) for the proposals list.

    Same match as the /trail endpoint: each record's state-machine
    transitions (the ``proposal_transitions`` rows — the authoritative
    per-record state ledger; pre-D25 the change_log tail of the projection
    file under-reported them, back-to-back re-projections coalescing into
    one file row) plus executor changes carrying the record's run_id as
    batch_id on other paths. One query per source for the whole list —
    a per-item query would be N round-trips; a batch row matching several
    items (a shared run_id) is repeated for each of them.

    ``proposal_transitions`` (JOIN ``proposals``) reads on ``ledger_conn``;
    the ``change_log`` batch read on ``index_conn`` — the sole dual-domain
    query in the codebase, now expressed as two explicit conns. Returns a
    list of row lists parallel to ``items``; each row dict is shaped like
    the /trail endpoint's (seq/ts/source/op/path, no batch_id).
    """
    if not items:
        return []
    paths = [it["relpath"] for it in items]
    tr_map: dict[str, list[dict]] = {}
    for t in proposal_records.get_transition_rows_for_relpaths(
        ledger_conn, paths
    ):
        tr_map.setdefault(t["relpath"], []).append(
            {"seq": t["id"], "ts": t["ts"], "source": t["actor"],
             "op": t["to_status"], "path": t["relpath"]})

    run_ids = sorted({it["run_id"] for it in items if it.get("run_id")})
    batch_map: dict[str, list[dict]] = {}
    if run_ids:
        rows = proposal_records.get_change_log_rows_by_batches(index_conn, run_ids)
        for r in rows:
            d = dict(r)
            bid = d.pop("batch_id")
            batch_map.setdefault(bid, []).append(d)

    out: list[list[dict]] = []
    for it in items:
        rel = it["relpath"]
        # 排序键 (ts, domain, seq) 降序——与 trail() 同一平票裁决（见其注释：
        # seq 跨 id 空间不可比，batch 行生命周期恒晚于状态迁移行，同 tick 压后）。
        merged: list[tuple[tuple[float, int, int], dict]] = [
            ((x["ts"], 0, x["seq"]), x) for x in tr_map.get(rel, [])
        ]
        if it.get("run_id"):
            # Legacy (pre-D25) projection-file rows are the coalesced shadow
            # of the record's transitions (never a source); keep other paths.
            merged += [((d["ts"], 1, d["seq"]), d)
                       for d in batch_map.get(it["run_id"], [])
                       if d["path"] != rel]
        merged.sort(key=lambda x: x[0], reverse=True)
        out.append([d for _, d in merged])
    return out


def trail(ledger_conn, index_conn, relpath: str) -> list[dict]:
    """The full trail for one proposal record (newest first, untruncated).

    The transition segment is the record's state-machine history from
    ``proposal_transitions`` (the authoritative per-record state ledger
    — pre-D25 the change_log tail of the projection file under-reported
    it: back-to-back re-projections coalesced into one file row), plus
    executor changes that carry the record's run_id as batch_id on
    other paths (the API only moves state; the executor lands the
    change). Record-less (legacy) projection files fall back to the
    change_log tail on the file itself.

    Row dict keys: {seq, ts, source, op, path} — the /trail endpoint's
    shape. ``proposals`` / ``proposal_transitions`` read on ``ledger_conn``;
    ``change_log`` reads on ``index_conn`` (the dual-domain query's seam is
    the two-conn signature). The route layer calls in.
    """
    rec = record_by_relpath(ledger_conn, relpath)
    # 排序键 (ts, domain, seq) 降序。Windows 时钟 tick（~15.6ms）下同一串状态
    # 迁移常落同 ts——只按 ts 平票即乱序（r8/r9 裁定同族：never sort NTP ties）。
    # domain 处理跨 id 空间平票：seq 在 change_log.seq 与 proposal_transitions.id
    # 两空间不可比（test_list_trail_fields 注释在案），而 batch 行只可能是
    # executor 对 adopted 记录的落地（adopt 之后才存在），同 tick 时恒晚于
    # 状态迁移行 → domain 1（batch）压过 domain 0（transitions）。同域内 seq
    # 各自是因果序，平票裁决精确。
    rows: list[tuple[tuple[float, int, int], dict]] = []
    if rec is not None:
        for t in proposal_records.get_transition_rows_for_proposal(
            ledger_conn, rec["id"]
        ):
            rows.append(((t["ts"], 0, t["id"]),
                         {"seq": t["id"], "ts": t["ts"],
                          "source": t["actor"], "op": t["to_status"],
                          "path": relpath}))
        if rec["run_id"]:
            for r in proposal_records.get_change_log_rows_by_batch_excluding_path(
                index_conn, rec["run_id"], relpath
            ):
                d = dict(r)
                rows.append(((d["ts"], 1, d["seq"]), d))
    else:
        for r in proposal_records.get_change_log_rows_by_path(index_conn, relpath):
            d = dict(r)
            rows.append(((d["ts"], 1, d["seq"]), d))
    rows.sort(key=lambda x: x[0], reverse=True)
    return [d for _, d in rows]


def status_summary(conn, now: float | None = None) -> dict:
    """The ``data["proposals"]`` segment of ``/api/memory/status``:
    ``by_status`` (all 9 statuses, zero-filled — stable shape for the
    poller) + ``awaiting_review`` (the review queue, age_days descending).

    ``now`` is injectable (tests); defaults to ``time.time()``.
    """
    if now is None:
        now = time.time()
    # by_status always carries the full status set (stable shape for the
    # poller); awaiting holds the review queue (oldest first).
    by_status = {
        s: 0 for s in ("pending", "processing", "awaiting_review", "adopted",
                       "rejected", "expired", "merged", "failed", "malformed")}
    awaiting = []
    for p in scan(conn):
        age_days = int((now - p["created_at"]) // 86400)
        by_status[p["status"]] = by_status.get(p["status"], 0) + 1
        if p["status"] == "awaiting_review":
            awaiting.append({
                "relpath": p["relpath"], "type": p["type"], "actor": p["actor"],
                "age_days": age_days, "title": title(p),
            })
    awaiting.sort(key=lambda x: -x["age_days"])
    return {"by_status": by_status, "awaiting_review": awaiting}
