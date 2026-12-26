"""Proposal records (reversible-automation v2a, P0).

The DB row in the ``proposals`` table is the single source of truth for
proposal state. The channel lands **no file** — no change_log row. The
record plus the ``proposal_transitions`` state ledger are the whole state
(the console is the sole human face; the channel produces zero file rows).

Card address: the numeric ``id`` (the record primary key) IS the card's
addressing identifier — console URLs, notification deep links, and the
trail/list_trails keying all address by id (spec 2026-12-07-suggestions-
retirement: the synthetic card-address layer is retired — the former
``relpath`` column is dropped — and the proposals zone is dead: records
are ledger-only, end to end).

State machine (illegal transitions raise ``ValueError``):

    pending → processing → adopted | awaiting_review | failed
    adopted → merged | failed | repo_pending | conflict
                                  (merge failure → failed: read-only archive;
                                   remedy = the agent re-proposes a new
                                   record, v2.2 Q6)
    awaiting_review → adopted | rejected | expired
    repo_pending → merged | rejected    (mirror path: backflow-hit
                                          auto-close / human close —
                                          the human close's reason is
                                          MANDATORY, advance() guards it)
    conflict → merged | conflict | rejected   (re-adopt re-runs the hit
                                          check — merged or still conflict;
                                          reject closes; rebase = a NEW
                                          proposal, the old stays conflict)
    merged → ∅    (terminal — the SHARED landed terminal: errata
                   direct-edit landed / mirror revision backflow / the
                   other types' merges; applied merged into it, spec
                   2026-12-11 §3.6)
    expired → awaiting_review    (revive — human-only, invariant 12)

Two-stage mapping (spec 2026-12-09 §3.6; state merge 2026-12-11 §3.6):
the human adopt hop is unchanged (``awaiting_review → adopted``); the
executor's direct-edit outcome lands on
``adopted → merged | repo_pending | conflict``. ``merged`` is the shared
landed terminal — the former ``applied`` state is DELETED (errata
direct-edit and summary/reminder/auto land on the same terminal; the
audit distinction is inherent in type + change_log — the table is
type-agnostic and needs no distinction). The spec's graph
``awaiting_review →(adopt)→ merged|...`` is a logical view — the
``adopted`` hop is load-bearing, the table has no shortcut edges.
``failed`` stays a terminal of its own.

Authorization tiers (spec §四 verb catalog — the full-table replacement of
constitution v0.1 §5, "授权初分表"):

- ``entity_index`` / ``relatedness`` → auto channel (adopted after
  processing): regenerable machine-zone artifacts (entity index section;
  the relatedness DB edge — delete the row / mark it ignored to reverse).
- ``summary`` / ``errata`` / ``reminder`` → review channel
  (awaiting_review after processing): LLM-unique output whose pre-image is
  the only archive (summaries), the section-revision proposal (errata:
  adopt = direct-edit authorization — the executor edits the target
  document's section on adopt, spec 2026-12-09 §3.2; card materialization
  retired), and additions to the person's life (reminder).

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
import time
from datetime import datetime
from enum import Enum

from ..core import events
from ..core.constants import VALID_TYPES
from ..vault.db import proposal_records
from ..vault.orchestration.errata_span import norm_heading_text
from .proposal_schema import normalize_title

# Spec §四: regenerable machine-zone writes = auto; LLM-unique output and
# human-facing additions = review. errata = section-revision proposal:
# adopt = direct-edit authorization — the executor edits the target
# document's section on adopt (spec 2026-12-09 §3.2; the card-era
# "materialization is a human act" single gate is retired).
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
    # Two-stage mapping (spec 2026-12-09 §3.6): the human adopt hop stays
    # awaiting_review → adopted; the executor's direct-edit outcome lands
    # here — merged (native hit; applied merged into it, spec 2026-12-11
    # §3.6 shared landed terminal) | repo_pending (mirror path) | conflict
    # (hit-check miss/ambiguity/TOCTOU). The table is type-agnostic.
    "adopted": frozenset({"merged", "failed", "repo_pending", "conflict"}),
    "awaiting_review": frozenset({"adopted", "rejected", "expired"}),
    "failed": frozenset(),
    # Terminal: the SHARED landed terminal — errata direct-edit landed /
    # mirror revision backflow / the other types' merges (applied merged
    # into merged, spec 2026-12-11 §3.6; audit distinction = type +
    # change_log, inherent — no table rule needed).
    "merged": frozenset(),
    # Mirror-path proposals awaiting the repo-side revision: backflow hit
    # auto-closes to merged; a human close books rejected (reason ledgered).
    "repo_pending": frozenset({"merged", "rejected"}),
    # Human re-review queue: re-adopt re-runs the hit check (merged, or
    # still conflict — the self-loop); reject closes. rebase = a NEW
    # proposal (the old record stays conflict — immutability principle).
    "conflict": frozenset({"merged", "conflict", "rejected"}),
    "rejected": frozenset(),
    "expired": frozenset({"awaiting_review"}),
}

# Awaiting-review proposals older than this are expired (待审队列也要遗忘).
EXPIRE_AFTER_S = 14 * 86400

# Errata 活跃态查重闸（2026-12-26 修订记录，spec 2026-12-09 §3.1）：既有
# errata 处于这些**非终态**状态时，同 (target, section) 的新 errata 提案被
# create() 拦截（ValueError，双通道经既有 ValueError→Error 路径透传）。
# 终态集（merged/rejected/expired/failed/malformed，不在本集）一律不拦——
# 驳回/终态化后再提放行（否则 vault 侧修正永远进不来）。单源：create() 的
# 闸与 bgagent readback 的「未决勘误」清单共用本集（生成侧预防同口径）。
# 注：expired 有 revive 出边（→ awaiting_review），但查重语义按终态对待
# （revive 是人审动作；过期件不锁同节新提案）。
ERRATA_DEDUP_BLOCKING_STATUSES = frozenset({
    "pending", "processing", "adopted", "awaiting_review", "conflict",
    "repo_pending",
})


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
        # Display title (plan 2026-11-26-proposal-title-column): the column
        # is the primary source; '' = legacy/absent → display_title's
        # fallback chain. ``or ""`` guards NULL on externally-shaped rows.
        "title": row["title"] or "",
    }


def record(conn, record_id: int) -> dict | None:
    """Fetch one proposal record by id, or None when absent. The sole
    lookup face: the numeric id IS the card address (spec 2026-12-07)."""
    row = proposal_records.get_proposal_row(conn, record_id)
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

def _errata_duplicate(conn, payload) -> dict | None:
    """The ACTIVE errata proposal revising the same (target, section), or None.

    查重判据（spec 2026-12-09 §3.1 修订记录 2026-12-26，实例 = #141/#143
    近似重复双驳回）：``target`` 精确字符串匹配（路径已规范）；``section``
    经 ``errata_span.norm_heading_text`` 归一后比对——与命中校验同一单一
    源（「## 五、X」vs「五、X」判同节；级别前缀剥除，查重按文本不按
    级别）。仅 ``ERRATA_DEDUP_BLOCKING_STATUSES`` 内的记录参与比对（终态
    不拦）。防御形态：任一侧 payload 非 dict / target/section 非串或空白
    / 归一后空串 → 无定位符，跳过（直调 create 的 legacy 形态不误拦不
    崩溃）。scan 全量 + Python 过滤（ledger 小；「具名函数不裸 SQL」
    纪律——不加裸查询）。并发窗口（scan→insert 非原子）为已知边界：
    跨进程双写同节由命中校验/人审兜底，本闸是事前预防不是并发锁。
    """
    if not isinstance(payload, dict):
        return None
    target = payload.get("target")
    section = payload.get("section")
    if not isinstance(target, str) or not isinstance(section, str):
        return None
    if not target.strip() or not section.strip():
        return None
    want = norm_heading_text(section)
    if not want:
        return None
    for rec in scan(conn):
        if rec["type"] != "errata":
            continue
        if rec["status"] not in ERRATA_DEDUP_BLOCKING_STATUSES:
            continue
        p = rec["payload"]
        if not isinstance(p, dict):
            continue
        t, s = p.get("target"), p.get("section")
        if not isinstance(t, str) or not isinstance(s, str):
            continue
        if t == target and norm_heading_text(s) == want:
            return rec
    return None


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
    row are the whole state. ``now`` is injectable (tests) and fixes
    ``created_at``. ``title`` is the card's short
    display title — accepted RAW and normalized here via
    ``proposal_schema.normalize_title`` (spec 2026-11-26 §3.1: the old
    contract "create only ever receives the finished product" is revised to
    "create takes raw input and normalizes" — with MCP bypassing the tool
    layer this is the single choke point covering both channels); the
    default keeps direct callers/tests working, '' marks a legacy/absent
    title for the read-side fallback chain.

    Errata dedup gate (spec 2026-12-09 §3.1 修订记录 2026-12-26): an
    ``errata`` whose (target, section) matches an ACTIVE proposal
    (``ERRATA_DEDUP_BLOCKING_STATUSES``) raises ``ValueError`` naming the
    existing record — the sole write choke point, both channels pass the
    error through; terminal records never block.
    """
    if type not in VALID_TYPES:
        raise ValueError(f"unknown proposal type: {type!r}")
    if not isinstance(source_refs, list):
        raise ValueError("source_refs must be a list")
    # Errata 活跃态查重闸（单点，spec 2026-12-09 §3.1 修订记录 2026-12-26）：
    # 同 (target, section) 的活跃提案存在 → 拒（错误串含既有 #id + status，
    # MCP/agent 双通道经既有 ValueError→Error 路径透传——勿逐通道改）。
    if type == "errata":
        dup = _errata_duplicate(conn, payload)
        if dup is not None:
            dp = dup["payload"]
            raise ValueError(
                f"active errata proposal #{dup['id']} ({dup['status']}) "
                f"already revises {dp['target']} §{dp['section']}; resolve "
                f"it (adopt/reject) or wait for its verdict — no duplicate "
                f"proposal for the same section")
    title = normalize_title(title)

    now = now if now is not None else time.time()
    # The row-write section (pure INSERT + creation transition, ONE lock —
    # the synthetic card-address step is retired, spec 2026-12-07) is
    # proposal_records.create (card 5: the vault.db write face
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

    # Manual close exit (spec 2026-12-09 §3.6, review must-fix #5): the
    # repo_pending → rejected edge is a HUMAN close — the reason is
    # MANDATORY. The reject_reason ledger gap (5 failed dead-letters with
    # all-None reasons) is fixed at the close chokepoint: a close without
    # a reason raises before any write. Scoped to this edge (the
    # awaiting_review reject path keeps its own reason handling — the
    # console route and the agent tool both already require one).
    if (cur_status == "repo_pending" and new_status == "rejected"
            and not str(reject_reason or "").strip()):
        raise ValueError(
            "manual close (repo_pending → rejected) requires a non-empty "
            "reject_reason — the close action must ledger the reason "
            "(spec 2026-12-09 §3.6; the all-None reject_reason ledger gap "
            "fixes here)"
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

    # Event wakeup: only adopted (executor's sole actionable state). The
    # payload carries the record id (id addressing; spec 2026-12-07) — the
    # scheduler treats it as a wake hint (the scan is the authority).
    if new_status == "adopted":
        events.publish("proposal", {"id": updated["id"], "status": new_status})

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
# last. awaiting_review is the human's review queue, so it always comes first;
# conflict/repo_pending are needs-human states too (spec 2026-12-09 §3.6 —
# conflict first: a human decision is due now; repo_pending's exit is partly
# automatic backflow), right after the review queue. merged is the shared
# landed terminal (applied merged into it, spec 2026-12-11 §3.6).
STATUS_ORDER = {
    "awaiting_review": 0,
    "conflict": 1,
    "repo_pending": 2,
    "pending": 3,
    "adopted": 4,
    "processing": 5,
    "failed": 6,
    "rejected": 7,
    "expired": 8,
    "merged": 9,
    "malformed": 10,
}

# STATUS_ORDER 旁——11 态单源枚举：派生自 STATUS_ORDER，态变自动跟，零手写漂移。
# 内部 list_proposals 工具 + MCP list_proposals 工具的 status 参数同用它（spec 2026-12-12 §3.2）。
StatusEnum = Enum("StatusEnum", {s: s for s in STATUS_ORDER})


def title(record: dict) -> str:
    """Console display title for a record: the first source ref (the note
    the proposal is about), falling back to the type. Records carry no
    free-form title (v1's body H1); this keeps the response shape stable."""
    refs = record.get("source_refs") or []
    return refs[0] if refs else (record.get("type") or "")


def display_title(record: dict) -> str:
    """Human-facing short title for queue cards and the co-review reminder:
    the three-level chain (plan 2026-11-26-proposal-title-column; the stem
    layer retired 2026-12-07 with the relpath column) — the persisted
    ``title`` column is the primary source (propose 必填保证新行恒命中此
    层), and the two fallback layers only serve legacy/abnormal rows:
    justification's first non-empty stripped line (truncated to 40 chars +
    ``…``), and the type. Distinct from ``title()`` (the source-ref pointer)
    — the proposals page never shows a bare ref path as a heading. Pure;
    tolerant of partial record dicts.
    """
    t = (record.get("title") or "").strip()
    if t:
        return t
    for line in (record.get("justification") or "").splitlines():
        line = line.strip()
        if line:
            return line if len(line) <= 40 else line[:40] + "…"
    return record.get("type") or ""


def list_trails(ledger_conn, index_conn, items: list[dict]) -> list[list[dict]]:
    """Per-item trails (newest first) for the proposals list.

    Same match as the /trail endpoint: each record's state-machine
    transitions (the ``proposal_transitions`` rows — the authoritative
    per-record state ledger) plus executor changes carrying the record's
    run_id as batch_id on other paths. One query per source for the whole
    list — a per-item query would be N round-trips; a batch row matching
    several items (a shared run_id) is repeated for each of them.

    Items are keyed by ``it["id"]`` (id addressing — spec 2026-12-07: the
    synthetic relpath card layer is retired). ``proposal_transitions``
    reads on ``ledger_conn``; the ``change_log`` batch read on
    ``index_conn`` — the sole dual-domain query in the codebase, now
    expressed as two explicit conns. Returns a list of row lists parallel
    to ``items``; transition rows are {seq, ts, source, op} (no path —
    the card has no file), batch rows keep their ``path`` (the executor's
    real landing); no batch_id in either shape.
    """
    if not items:
        return []
    ids = [it["id"] for it in items]
    tr_map: dict[int, list[dict]] = {}
    for t in proposal_records.get_transition_rows_for_ids(ledger_conn, ids):
        tr_map.setdefault(t["proposal_id"], []).append(
            {"seq": t["id"], "ts": t["ts"], "source": t["actor"],
             "op": t["to_status"]})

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
        # 排序键 (ts, domain, seq) 降序——与 trail() 同一平票裁决（见其注释：
        # seq 跨 id 空间不可比，batch 行生命周期恒晚于状态迁移行，同 tick 压后）。
        merged: list[tuple[tuple[float, int, int], dict]] = [
            ((x["ts"], 0, x["seq"]), x) for x in tr_map.get(it["id"], [])
        ]
        if it.get("run_id"):
            merged += [((d["ts"], 1, d["seq"]), d)
                       for d in batch_map.get(it["run_id"], [])]
        merged.sort(key=lambda x: x[0], reverse=True)
        out.append([d for _, d in merged])
    return out


def trail(ledger_conn, index_conn, record_id: int) -> list[dict]:
    """The full trail for one proposal record (newest first, untruncated).

    The transition segment is the record's state-machine history from
    ``proposal_transitions`` (the authoritative per-record state ledger),
    plus executor changes that carry the record's run_id as batch_id on
    other paths (the API only moves state; the executor lands the
    change). A missing record yields an empty list (defensive — the 404
    semantics belong to the route layer).

    Row dict keys: transition rows {seq, ts, source, op} (no path — the
    card has no file); batch rows {seq, ts, source, op, path} (the
    executor's real landing). ``proposals`` / ``proposal_transitions``
    read on ``ledger_conn``; ``change_log`` reads on ``index_conn`` (the
    dual-domain query's seam is the two-conn signature). The route layer
    calls in.
    """
    rec = record(ledger_conn, record_id)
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
                          "source": t["actor"], "op": t["to_status"]}))
        if rec["run_id"]:
            # 排除参数已无意义（v2a 记录无投影文件可排）——run_id 的 batch 行全收。
            for r in proposal_records.get_change_log_rows_by_batches(
                index_conn, [rec["run_id"]]
            ):
                d = dict(r)
                d.pop("batch_id", None)
                rows.append(((d["ts"], 1, d["seq"]), d))
    rows.sort(key=lambda x: x[0], reverse=True)
    return [d for _, d in rows]


def status_summary(conn, now: float | None = None) -> dict:
    """The ``data["proposals"]`` segment of ``/api/memory/status``:
    ``by_status`` (all 11 statuses, zero-filled — stable shape for the
    poller; applied merged into merged, spec 2026-12-11 §3.6) +
    ``awaiting_review`` (the review queue, age_days descending).

    ``now`` is injectable (tests); defaults to ``time.time()``.
    """
    if now is None:
        now = time.time()
    # by_status always carries the full status set (stable shape for the
    # poller); awaiting holds the review queue (oldest first).
    by_status = {
        s: 0 for s in ("pending", "processing", "awaiting_review", "adopted",
                       "repo_pending", "conflict", "rejected", "expired",
                       "merged", "failed", "malformed")}
    awaiting = []
    for p in scan(conn):
        age_days = int((now - p["created_at"]) // 86400)
        by_status[p["status"]] = by_status.get(p["status"], 0) + 1
        if p["status"] == "awaiting_review":
            awaiting.append({
                "type": p["type"], "actor": p["actor"],
                "age_days": age_days, "title": title(p),
            })
    awaiting.sort(key=lambda x: -x["age_days"])
    return {"by_status": by_status, "awaiting_review": awaiting}
