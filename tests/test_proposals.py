"""Tests for proposal records (reversible-automation v2a, P0).

Covers: create/advance/process record semantics, legal/illegal
transitions, authorization dispatch (auto vs review), expire_overdue
(created_at-based), the record queries (scan/record/records_by_run),
invariant 5 (v2a, D25): the proposal channel lands zero files (create +
the full advance sequence → zero file landing + zero change_log
rows — the record + proposal_transitions are the whole state), and the
propose tool family validation (invariant 4: malformed payload → zero disk
writes; privileged verb → rejection). 区退役（spec 2026-12-07, Task 7）：
SuggestionsGate 已删——退役区名路径只是普通路径，直写不再被 gate 拒
（残余风险备案显式化：幻觉写入只余 ask 确认门）。
"""
from __future__ import annotations

import hashlib
import sqlite3
import time
from pathlib import Path

import pytest

from server.services import proposals
from server.vault.db.schema import ensure_ledger_tables
from server.agent.policy import ChannelPolicy, validate_tool_call
from server.agent.tools.propose_tools import (ProposeEntityIndexTool,
                                              ProposeErrataTool,
                                              ProposeRelatednessTool,
                                              ProposeReminderTool,
                                              ProposeSummaryTool)
from server.agent.tools.tool import ToolContext


def _create(vault_dir, conn, type="entity_index", source_refs=None,
            payload=None, now=None, actor="consolidator", run_id="batch-test",
            justification="proposal body text"):
    return proposals.create(
        conn, vault_dir, type, actor=actor, run_id=run_id,
        source_refs=source_refs or ["notes/test.md"],
        justification=justification, payload=payload, now=now,
    )


def _drive(vault_dir, conn, rec_id, target, actor="tester"):
    """pending → processing → target (adopted | awaiting_review | failed)."""
    proposals.advance(conn, vault_dir, rec_id, "processing", actor=actor)
    if target in ("adopted", "awaiting_review", "failed"):
        return proposals.advance(conn, vault_dir, rec_id, target, actor=actor)
    raise ValueError(f"test helper: unknown target {target}")


def _ctx(vault_dir, run_id="consolidator-20261026T000000", verbs=None, ledger_conn=None):
    return ToolContext(vault_dir=vault_dir, write_source="consolidator",
                       run_id=run_id, verbs=verbs, ledger_conn=ledger_conn)


# ── create ──────────────────────────────────────────────────────────────

def test_create_record(vault_dir, ledger_conn):
    now = time.time()
    rec = _create(vault_dir, ledger_conn, type="entity_index",
                  payload={"entity": "mirror-x", "attrs": {"version": "v0.9.2"}}, now=now)
    assert rec["status"] == "pending"
    assert rec["type"] == "entity_index"
    assert rec["actor"] == "consolidator"
    assert rec["run_id"] == "batch-test"
    assert rec["payload"] == {"entity": "mirror-x", "attrs": {"version": "v0.9.2"}}
    assert rec["source_refs"] == ["notes/test.md"]
    assert rec["justification"] == "proposal body text"
    assert rec["reject_reason"] == ""
    assert rec["merged_at"] == ""
    assert rec["created_at"] > 0


def test_create_unknown_type_rejected_zero_writes(vault_dir, ledger_conn):
    with pytest.raises(ValueError):
        _create(vault_dir, ledger_conn, type="bogus")
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0
    assert not (vault_dir / "suggestions").is_dir()


# ── title column (2026-11-26: persistent column + idempotent migration) ────
#
# The pre-title ``proposals`` shape (the _LEDGER_DDL CREATE minus the title
# column — same 13-column table shipped since the 2026-10-31 ledger split).
# Migration idiom: schema._ensure_proposal_cols (PRAGMA table_info → ALTER
# only when missing), run from ensure_ledger_tables.

_OLD_PROPOSALS_DDL = """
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


def test_proposals_title_column_migration_idempotent(tmp_path):
    """Old ledger DB (proposals without the title column + one existing row)
    → ensure_ledger_tables adds the column idempotently; the existing row
    gets title == '' (no backfill); a second run is a no-op. Same idiom as
    the _ensure_notification_cols / _ensure_session_cols test family."""
    db = tmp_path / "ledger-legacy.db"
    conn = sqlite3.connect(db)
    conn.execute(_OLD_PROPOSALS_DDL)
    conn.execute(
        "INSERT INTO proposals (type, actor, run_id, status, payload, "
        "source_refs, justification, reject_reason, created_at, updated_at, "
        "merged_at, relpath) VALUES "
        "('summary', 't', 'r', 'awaiting_review', '', '[]', 'j', '', ?, ?, '', "
        "'suggestions/2026-10-31_summary_p1.md')",
        (100.0, 100.0),
    )
    conn.commit()

    ensure_ledger_tables(conn)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(proposals)")]
    assert "title" in cols
    row = conn.execute("SELECT title FROM proposals WHERE id = 1").fetchone()
    assert row[0] == ""  # existing row keeps the default ('' — no backfill)

    ensure_ledger_tables(conn)  # idempotent: column present, no re-ALTER
    cols2 = [r[1] for r in conn.execute("PRAGMA table_info(proposals)")]
    assert cols2 == cols
    conn.close()


def test_create_record_with_title(vault_dir, ledger_conn):
    """services.create(title=...) lands the column and the record dict."""
    rec = proposals.create(
        ledger_conn, vault_dir, "summary", actor="consolidator", run_id="r",
        source_refs=["notes/test.md"], justification="body text",
        title="短标题",
    )
    assert rec["title"] == "短标题"
    assert proposals.record(ledger_conn, rec["id"])["title"] == "短标题"


def test_create_record_title_defaults_empty(vault_dir, ledger_conn):
    """No title (direct callers / fixtures): the default keeps them working
    and the record carries title == '' (the read-side fallback chain's job)."""
    rec = proposals.create(
        ledger_conn, vault_dir, "summary", actor="consolidator", run_id="r",
        source_refs=["notes/test.md"], justification="body text",
    )
    assert rec["title"] == ""
    assert proposals.record(ledger_conn, rec["id"])["title"] == ""


# ── propose tools: title 必填 + 归一经 create（spec 2026-11-26 §3.1）─────
#
# 必填 = pydantic（缺失即 Error 自纠，零落库）；软归一 = services.create()
# 内部（proposal_schema.normalize_title，原工具层 _normalize_title 逐字迁
# 入）：\r\n/\r → \n，取首非空行（strip），硬截 80 不加省略号，归一后全空
# 落 ''——永不因标题拒绝提案，读时四级链兜底。create 契约 = 「收原料并归一」
# （MCP 绕过工具层后唯一兜住两通道的落点）。

def _propose_stored_title(vault_dir, ledger_conn, title):
    """Propose through the reminder tool; assert success; return stored title."""
    out = ProposeReminderTool().call(
        {"payload": {"body": "b"}, "title": title,
         "source_refs": [], "justification": "j"},
        _ctx(vault_dir, ledger_conn=ledger_conn))
    assert out.startswith("proposal #"), out
    rec = proposals.scan(ledger_conn)[-1]
    return proposals.record(ledger_conn, rec["id"])["title"]


def test_propose_missing_title_rejected(vault_dir, ledger_conn):
    """title 必填（pydantic required）：缺失 → Error 串点名 title，零落库。"""
    out = ProposeReminderTool().call(
        {"payload": {"body": "b"}, "source_refs": [], "justification": "j"},
        _ctx(vault_dir, ledger_conn=ledger_conn))
    assert out.startswith("Error:")
    assert "title" in out
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


# ── title 归一经 create（新增钉：归一落点 = services.create 本体）────────

def test_create_normalizes_title(vault_dir, ledger_conn):
    """create 收原料并归一：多行/空白/超长 title 落库即成品。"""
    rec = proposals.create(
        ledger_conn, vault_dir, "summary", actor="t", run_id="r",
        source_refs=["notes/test.md"], justification="j",
        title="  \n第一行\r\n第二行  ")
    assert rec["title"] == "第一行"
    assert proposals.record(ledger_conn, rec["id"])["title"] == "第一行"


def test_create_normalizes_title_truncates_and_blanks(vault_dir, ledger_conn):
    rec = proposals.create(
        ledger_conn, vault_dir, "summary", actor="t", run_id="r",
        source_refs=["notes/test.md"], justification="j", title="x" * 100)
    assert rec["title"] == "x" * 80
    rec2 = proposals.create(
        ledger_conn, vault_dir, "summary", actor="t", run_id="r",
        source_refs=["notes/test.md"], justification="j", title="\n  \t \n")
    assert rec2["title"] == ""


def test_propose_title_multiline_first_nonempty_line_wins(vault_dir, ledger_conn):
    """多行 title → 落库只含首个 strip 后非空行（\r\n 与 \r 先行归一为 \n）。"""
    assert _propose_stored_title(vault_dir, ledger_conn, "  \n第一行\r\n第二行  ") == "第一行"


def test_propose_title_whitespace_stripped(vault_dir, ledger_conn):
    """前后空白（含制表/换行）strip 后进列。"""
    assert _propose_stored_title(vault_dir, ledger_conn, "  \t 短标题 \t ") == "短标题"


def test_propose_title_hard_truncated_to_80_no_ellipsis(vault_dir, ledger_conn):
    """100 字符 → 恰 80，硬截不加省略号（存储侧纯净；截断对模型静默，
    Field 描述言明）。"""
    out = _propose_stored_title(vault_dir, ledger_conn, "x" * 100)
    assert out == "x" * 80
    assert len(out) == 80
    assert not out.endswith("…")


def test_propose_title_blank_soft_normalized_to_empty(vault_dir, ledger_conn):
    """软归一永不拒绝：全空白/纯换行 title → 提案照常创建，落库 ''
    （读时链兜底）。"""
    assert _propose_stored_title(vault_dir, ledger_conn, "\n   \t  \n") == ""


def test_propose_title_roundtrip(vault_dir, ledger_conn):
    """正常单行 title → record['title'] 即成品。"""
    assert _propose_stored_title(vault_dir, ledger_conn, "部署结论待归档") == "部署结论待归档"


# ── state machine ───────────────────────────────────────────────────────

def test_legal_full_path_to_merged(vault_dir, ledger_conn):
    rec = _create(vault_dir, ledger_conn, type="entity_index")
    adopted = _drive(vault_dir, ledger_conn, rec["id"], "adopted")
    assert adopted["status"] == "adopted"
    merged = proposals.advance(ledger_conn, vault_dir, rec["id"], "merged",
                               actor="executor")
    assert merged["status"] == "merged"
    assert merged["merged_at"]  # merged_at back-filled


def test_legal_review_reject_path(vault_dir, ledger_conn):
    rec = _create(vault_dir, ledger_conn, type="summary")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "awaiting_review", actor="t")
    p = proposals.advance(ledger_conn, vault_dir, rec["id"], "rejected", actor="human",
                          reject_reason="summary is wrong")
    assert p["status"] == "rejected"
    assert p["reject_reason"] == "summary is wrong"


def test_failed_retry_edge_removed(vault_dir, ledger_conn):
    """v2.2 Q6: failed = read-only archive — the old failed→pending retry
    edge is gone (dead edge, debt #10); remedy = the agent re-proposes a
    new record. The transition now raises ValueError."""
    rec = _create(vault_dir, ledger_conn, type="relatedness")
    _drive(vault_dir, ledger_conn, rec["id"], "failed", actor="executor")
    with pytest.raises(ValueError):
        proposals.advance(ledger_conn, vault_dir, rec["id"], "pending", actor="t")


@pytest.mark.parametrize(
    "src,dst",
    [
        ("pending", "adopted"), ("pending", "awaiting_review"),
        ("pending", "merged"), ("pending", "rejected"),
        ("processing", "pending"), ("processing", "merged"),
        ("adopted", "awaiting_review"), ("adopted", "rejected"),
        ("awaiting_review", "merged"), ("awaiting_review", "pending"),
        ("failed", "adopted"), ("failed", "rejected"), ("failed", "pending"),
        ("merged", "pending"), ("rejected", "pending"), ("expired", "pending"),
    ],
)
def test_illegal_transitions_raise(vault_dir, ledger_conn, src, dst):
    rec = _create(vault_dir, ledger_conn)
    cur = rec
    if src == "processing":
        proposals.advance(ledger_conn, vault_dir, rec["id"], "processing", actor="t")
    elif src in ("adopted", "awaiting_review", "failed"):
        cur = _drive(vault_dir, ledger_conn, rec["id"], src)
    elif src == "merged":
        cur = _drive(vault_dir, ledger_conn, rec["id"], "adopted")
        cur = proposals.advance(ledger_conn, vault_dir, rec["id"], "merged", actor="t")
    elif src in ("rejected", "expired"):
        cur = _drive(vault_dir, ledger_conn, rec["id"], "awaiting_review")
        cur = proposals.advance(ledger_conn, vault_dir, rec["id"], src, actor="t")
    with pytest.raises(ValueError):
        proposals.advance(ledger_conn, vault_dir, cur["id"], dst, actor="t")


def test_advance_unknown_status_raises(vault_dir, ledger_conn):
    rec = _create(vault_dir, ledger_conn)
    with pytest.raises(ValueError):
        proposals.advance(ledger_conn, vault_dir, rec["id"], "bogus", actor="t")


def test_advance_missing_record_raises(vault_dir, ledger_conn):
    with pytest.raises(FileNotFoundError):
        proposals.advance(ledger_conn, vault_dir, 99999, "processing", actor="t")


# ── 勘误直改态（spec 2026-12-09 §3.6 + 2026-12-11 §3.6 状态合并）──────────
#
# 人 adopt 跳不变（awaiting_review → adopted）；executor 直改结果落
# adopted → merged | repo_pending | conflict。merged = 共享落地终态
# ——applied 已并入（spec 2026-12-11 §3.6：勘误直改与 summary/
# reminder/auto 共用同一终态；审计区分靠 type + change_log，表无感）。
# spec §3.6 转移图是逻辑视图，实施两段式。TRANSITIONS/advance 类型
# 无关——「errata 原生命中落 merged」是 executor 行为（Task 4），
# 不在本表面。

def _drive_executor_state(vault_dir, ledger_conn, rec_id, target):
    """pending → processing → adopted → target（target ∈ 三新态）。"""
    proposals.advance(ledger_conn, vault_dir, rec_id, "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, rec_id, "adopted", actor="t")
    return proposals.advance(ledger_conn, vault_dir, rec_id, target,
                             actor="executor")


def test_new_state_transitions_table():
    """状态合并钉（spec 2026-12-11 §3.6）：executor 结果边挂 adopted；
    merged = 共享落地终态（applied 已删——表上无此态）；repo_pending/
    conflict 为活态；merged 终态无出边；人 adopt 跳不变。"""
    assert {"merged", "repo_pending", "conflict"} <= set(
        proposals.TRANSITIONS["adopted"])
    assert {"merged", "failed"} <= set(proposals.TRANSITIONS["adopted"])
    assert "applied" not in proposals.TRANSITIONS
    assert "applied" not in proposals.TRANSITIONS["adopted"]
    assert proposals.TRANSITIONS["repo_pending"] == frozenset({"merged", "rejected"})
    assert proposals.TRANSITIONS["conflict"] == frozenset(
        {"merged", "conflict", "rejected"})  # conflict→conflict = re-adopt 重试仍 miss
    assert proposals.TRANSITIONS["merged"] == frozenset()
    assert proposals.TRANSITIONS["awaiting_review"] == frozenset(
        {"adopted", "rejected", "expired"})


@pytest.mark.parametrize("target", ["merged", "repo_pending", "conflict"])
def test_adopted_to_new_states_legal(vault_dir, ledger_conn, target):
    """adopted → merged/repo_pending/conflict 合法（executor 三结果态——
    merged = 原生命中落地，applied 已并入）。"""
    rec = _create(vault_dir, ledger_conn, type="errata")
    _drive(vault_dir, ledger_conn, rec["id"], "adopted")
    out = proposals.advance(ledger_conn, vault_dir, rec["id"], target,
                            actor="executor")
    assert out["status"] == target


def test_adopted_to_applied_illegal(vault_dir, ledger_conn):
    """applied 态已删（spec 2026-12-11 §3.6 并入 merged）：adopted →
    applied 非法——落地终态唯一出口 = merged。"""
    rec = _create(vault_dir, ledger_conn, type="errata")
    _drive(vault_dir, ledger_conn, rec["id"], "adopted")
    with pytest.raises(ValueError):
        proposals.advance(ledger_conn, vault_dir, rec["id"], "applied",
                          actor="executor")


def test_adopted_to_merged_still_legal(vault_dir, ledger_conn):
    """类型无关状态机：adopted → merged 仍合法（summary/reminder 等仍用
    merged；errata 原生命中现亦落 merged——spec 2026-12-11 §3.6 共享
    终态）。"""
    rec = _create(vault_dir, ledger_conn, type="summary")
    _drive(vault_dir, ledger_conn, rec["id"], "adopted")
    out = proposals.advance(ledger_conn, vault_dir, rec["id"], "merged",
                            actor="executor")
    assert out["status"] == "merged"


def test_repo_pending_outcomes(vault_dir, ledger_conn):
    """repo_pending → merged（回流命中自动关单）/ → rejected（人工关单，
    理由必填——Task 6 守卫）合法。"""
    for target, actor, reason in (("merged", "sentinel", ""),
                                  ("rejected", "human", "仓库侧不修")):
        rec = _create(vault_dir, ledger_conn, type="errata")
        _drive_executor_state(vault_dir, ledger_conn, rec["id"], "repo_pending")
        out = proposals.advance(ledger_conn, vault_dir, rec["id"], target,
                                actor=actor, reject_reason=reason)
        assert out["status"] == target


def test_conflict_outcomes(vault_dir, ledger_conn):
    """conflict → merged（re-adopt 命中）/ → conflict（re-adopt 仍 miss，
    自环）/ → rejected（人工 reject）全合法。"""
    for target in ("merged", "conflict", "rejected"):
        rec = _create(vault_dir, ledger_conn, type="errata")
        _drive_executor_state(vault_dir, ledger_conn, rec["id"], "conflict")
        out = proposals.advance(ledger_conn, vault_dir, rec["id"], target,
                                actor="human")
        assert out["status"] == target


def test_merged_is_terminal(vault_dir, ledger_conn):
    """merged = 共享落地终态（applied 并入后勘误直改亦落于此）：无出边
    （failed/rejected 同形）。"""
    rec = _create(vault_dir, ledger_conn, type="errata")
    _drive_executor_state(vault_dir, ledger_conn, rec["id"], "merged")
    with pytest.raises(ValueError):
        proposals.advance(ledger_conn, vault_dir, rec["id"], "pending", actor="t")


def test_no_shortcut_edges_to_new_states(vault_dir, ledger_conn):
    """两段式映射负面钉：awaiting_review → repo_pending/conflict 全非法
    （必经 adopted 跳；applied 态已删——同样非法）；repo_pending →
    applied 非法（终态收敛 merged/rejected）。"""
    rec = _create(vault_dir, ledger_conn, type="errata")
    _drive(vault_dir, ledger_conn, rec["id"], "awaiting_review")
    for target in ("repo_pending", "conflict", "applied"):
        with pytest.raises(ValueError):
            proposals.advance(ledger_conn, vault_dir, rec["id"], target,
                              actor="executor")
    rec2 = _create(vault_dir, ledger_conn, type="errata")
    _drive_executor_state(vault_dir, ledger_conn, rec2["id"], "repo_pending")
    with pytest.raises(ValueError):
        proposals.advance(ledger_conn, vault_dir, rec2["id"], "applied", actor="t")


def test_status_order_covers_new_states():
    """STATUS_ORDER 登记直改态：repo_pending/conflict 归「待人」高优先
    （awaiting_review 邻位、pending 之前）；merged = 共享落地终态
    （applied 已删——不再登记）。"""
    for s in ("repo_pending", "conflict"):
        assert s in proposals.STATUS_ORDER
    assert "applied" not in proposals.STATUS_ORDER
    assert proposals.STATUS_ORDER["awaiting_review"] < proposals.STATUS_ORDER["conflict"]
    assert proposals.STATUS_ORDER["conflict"] < proposals.STATUS_ORDER["pending"]
    assert proposals.STATUS_ORDER["awaiting_review"] < proposals.STATUS_ORDER["repo_pending"]
    assert proposals.STATUS_ORDER["repo_pending"] < proposals.STATUS_ORDER["pending"]
    assert proposals.STATUS_ORDER["expired"] < proposals.STATUS_ORDER["merged"]
    assert proposals.STATUS_ORDER["merged"] < proposals.STATUS_ORDER["malformed"]


def test_status_summary_zero_fills_eleven(vault_dir, ledger_conn):
    """by_status 零填充 11 态（spec 2026-12-11 §3.6 状态合并：applied
    删出——12→11）；无记录时十一态全 0。"""
    out = proposals.status_summary(ledger_conn)
    assert set(out["by_status"]) == {
        "pending", "processing", "awaiting_review", "adopted",
        "repo_pending", "conflict", "rejected", "expired",
        "merged", "failed", "malformed"}
    assert len(out["by_status"]) == 11
    assert all(v == 0 for v in out["by_status"].values())


# ── authorization dispatch (auto vs review) ──────────────────────────────

def test_authorization_policy():
    # v2 verb table: regenerable machine-zone writes = auto; LLM-unique
    # output and human-facing additions = review.
    assert proposals.authorization("entity_index") == "adopted"
    assert proposals.authorization("relatedness") == "adopted"
    assert proposals.authorization("summary") == "awaiting_review"
    assert proposals.authorization("errata") == "awaiting_review"
    assert proposals.authorization("reminder") == "awaiting_review"
    # Retired v1 verbs are outside the verb table: ValueError (the propose
    # tool redirects them operationally before this dispatch is ever used).
    for retired in ("link", "correction", "archive"):
        with pytest.raises(ValueError):
            proposals.authorization(retired)
    with pytest.raises(ValueError):
        proposals.authorization("bogus")


def test_process_proposal_auto_vs_review(vault_dir, ledger_conn):
    auto = _create(vault_dir, ledger_conn, type="entity_index")
    p = proposals.process_proposal(ledger_conn, vault_dir, auto["id"],
                                   actor="consolidator")
    assert p["status"] == "adopted"

    review = _create(vault_dir, ledger_conn, type="summary")
    p = proposals.process_proposal(ledger_conn, vault_dir, review["id"],
                                   actor="consolidator")
    assert p["status"] == "awaiting_review"

    # process requires pending
    with pytest.raises(ValueError):
        proposals.process_proposal(ledger_conn, vault_dir, review["id"], actor="x")

    # process on a missing record
    with pytest.raises(FileNotFoundError):
        proposals.process_proposal(ledger_conn, vault_dir, 99999, actor="x")


# ── record queries ──────────────────────────────────────────────────────

def test_scan_returns_all_id_order(vault_dir, ledger_conn):
    _create(vault_dir, ledger_conn, type="entity_index")
    r2 = _create(vault_dir, ledger_conn, type="relatedness")
    out = proposals.scan(ledger_conn)
    assert len(out) == 2
    assert [p["id"] for p in out] == sorted(p["id"] for p in out)
    assert all("status" in p and "payload" in p for p in out)


def test_scan_filter_status(vault_dir, ledger_conn):
    r1 = _create(vault_dir, ledger_conn, type="entity_index")
    r2 = _create(vault_dir, ledger_conn, type="summary")
    proposals.process_proposal(ledger_conn, vault_dir, r1["id"], actor="t")  # → adopted
    proposals.process_proposal(ledger_conn, vault_dir, r2["id"], actor="t")  # → awaiting_review
    assert [p["id"] for p in proposals.scan(ledger_conn, status="adopted")] == [r1["id"]]
    assert [p["id"] for p in proposals.scan(ledger_conn, status="awaiting_review")] == [r2["id"]]


def test_scan_empty_when_no_records(vault_dir, ledger_conn):
    assert proposals.scan(ledger_conn) == []


def test_record_missing_returns_none(vault_dir, ledger_conn):
    _create(vault_dir, ledger_conn)
    assert proposals.record(ledger_conn, 99999) is None


def test_records_by_run(vault_dir, ledger_conn):
    now = time.time()
    r1 = _create(vault_dir, ledger_conn, run_id="run-A", now=now)
    _create(vault_dir, ledger_conn, run_id="run-B", now=now)
    out = proposals.records_by_run(ledger_conn, "run-A", now - 10)
    assert [p["id"] for p in out] == [r1["id"]]


# ── expire_overdue (created_at-based) ───────────────────────────────────

def test_expire_overdue(vault_dir, ledger_conn):
    now = time.time()
    old = _create(vault_dir, ledger_conn, type="summary", now=now - 20 * 86400)
    proposals.process_proposal(ledger_conn, vault_dir, old["id"], actor="t")
    recent = _create(vault_dir, ledger_conn, type="summary", now=now - 2 * 86400)
    proposals.process_proposal(ledger_conn, vault_dir, recent["id"], actor="t")

    n = proposals.expire_overdue(ledger_conn, vault_dir)
    assert n == 1
    assert proposals.record(ledger_conn, old["id"])["status"] == "expired"
    assert proposals.record(ledger_conn, recent["id"])["status"] == "awaiting_review"
    # v2a (D25): the expiry transitions are ledgered in proposal_transitions
    # only (actor = "system"); the channel books no file row.
    rows = ledger_conn.execute(
        "SELECT actor, to_status FROM proposal_transitions "
        "WHERE proposal_id = ? AND to_status = 'expired'",
        (old["id"],)).fetchall()
    assert len(rows) == 1
    assert rows[0]["actor"] == "system"


def test_expire_overdue_now_ts_param(vault_dir, ledger_conn):
    rec = _create(vault_dir, ledger_conn, type="summary")
    proposals.process_proposal(ledger_conn, vault_dir, rec["id"], actor="t")
    # 15 days after creation (creation = "now" → created_at = now).
    n = proposals.expire_overdue(ledger_conn, vault_dir,
                                 now_ts=time.time() + 15 * 86400)
    assert n == 1


# ── v2a (D25): the channel books no file rows ─────────────────────────────

def test_creation_writes_no_change_log_row(vault_dir, db_conn, ledger_conn):
    """v2a: creation is quiet — no file written, no change_log row at all
    (the pre-v2a "row lands via the watcher consumer" half is gone: there
    is no projection write for the consumer to book).

    Two-conn after the 2026-10-31 split: the record lands in ledger.db
    (ledger_conn); the change_log assertion reads index.db (db_conn)."""
    _create(vault_dir, ledger_conn, type="entity_index")
    assert db_conn.execute(
        "SELECT COUNT(*) FROM change_log WHERE path LIKE 'suggestions/%'"
    ).fetchone()[0] == 0


def test_proposal_transitions_table(vault_dir, ledger_conn):
    rec = _create(vault_dir, ledger_conn, type="entity_index")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing", actor="role-a")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "adopted", actor="role-b")
    rows = ledger_conn.execute(
        "SELECT from_status, to_status, actor, reason FROM proposal_transitions "
        "WHERE proposal_id = ? ORDER BY ts, rowid", (rec["id"],)).fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [
        (None, "pending", "consolidator"),
        ("pending", "processing", "role-a"),
        ("processing", "adopted", "role-b"),
    ]
    assert rows[0][3] == "created"


# ── invariant 5 (v2a, D25): the proposal channel lands zero files ─────────

def _suggestions_snapshot(vault_dir: Path):
    """Snapshot of suggestions/: (dir exists, (relpath, sha256) of each file)."""
    d = vault_dir / "suggestions"
    if not d.is_dir():
        return (False, ())
    return (True, tuple(
        (p.relative_to(vault_dir).as_posix(),
         hashlib.sha256(p.read_bytes()).hexdigest())
        for p in sorted(d.rglob("*")) if p.is_file()
    ))


def test_proposal_channel_zero_file_landing(vault_dir, db_conn, ledger_conn):
    """inv-5 (v2a, D25): create + the full advance sequence land NO file and
    book NO change_log row — both authorization channels (auto: processing
    → adopted; review: processing → awaiting_review), each driven to
    merged. The record + proposal_transitions rows are the whole state:
    after the flow, suggestions/ is zero-change and the channel has booked
    zero file rows.

    Two-conn after the 2026-10-31 split: the state rows live in ledger.db
    (ledger_conn); the change_log assertion reads index.db (db_conn)."""
    before = _suggestions_snapshot(vault_dir)

    auto = _create(vault_dir, ledger_conn, type="entity_index",
                   payload={"entity": "e", "attrs": {"f": "v"}})
    proposals.advance(ledger_conn, vault_dir, auto["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, auto["id"], "adopted", actor="t")
    proposals.advance(ledger_conn, vault_dir, auto["id"], "merged", actor="executor")

    review = _create(vault_dir, ledger_conn, type="summary",
                     payload={"form": "cache", "body": "b"})
    proposals.advance(ledger_conn, vault_dir, review["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, review["id"], "awaiting_review", actor="t")
    proposals.advance(ledger_conn, vault_dir, review["id"], "adopted", actor="human")
    proposals.advance(ledger_conn, vault_dir, review["id"], "merged", actor="executor")

    # The directory is zero-change end to end (no file created, no file
    # re-rendered).
    assert _suggestions_snapshot(vault_dir) == before
    # The proposal channel books no file ledger row (index.db).
    assert db_conn.execute(
        "SELECT COUNT(*) FROM change_log WHERE path LIKE 'suggestions/%'"
    ).fetchone()[0] == 0
    # The state ledger is the whole state: auto = 4 transition rows
    # (created, →processing, →adopted, →merged); review = 5 (… →
    # awaiting_review inserted).
    for rec, n in ((auto, 4), (review, 5)):
        got = ledger_conn.execute(
            "SELECT COUNT(*) FROM proposal_transitions WHERE proposal_id = ?",
            (rec["id"],)).fetchone()[0]
        assert got == n


# ── invariant 4: the propose tool is the only write path ─────────────────

def _count_files(vault_dir: Path) -> int:
    return sum(1 for p in vault_dir.rglob("*") if p.is_file())


def test_propose_malformed_payload_zero_disk(vault_dir, ledger_conn):
    """Malformed payload → refused at the L1 pydantic layer (typed payload),
    error to the agent, zero disk writes."""
    before_files = _count_files(vault_dir)
    before_rows = ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0]

    # entity_index with an empty 'attrs' dict
    out = ProposeEntityIndexTool().call(
        {"title": "t", "payload": {"entity": "e", "attrs": {}},
         "source_refs": ["notes/test.md"],
         "justification": "j"}, _ctx(vault_dir, ledger_conn=ledger_conn))
    assert out.startswith("Error:")
    # relatedness without source_refs (source_refs gate in _execute)
    out = ProposeRelatednessTool().call(
        {"title": "t", "payload": {"target": "notes/x.md"},
         "source_refs": [], "justification": "j"}, _ctx(vault_dir, ledger_conn=ledger_conn))
    assert out.startswith("Error:")
    assert "at least one source_ref" in out
    # summary without a form
    out = ProposeSummaryTool().call(
        {"title": "t", "payload": {},
         "source_refs": ["notes/test.md"], "justification": "j"},
        _ctx(vault_dir, ledger_conn=ledger_conn))
    assert out.startswith("Error:")
    assert "'form'" in out

    assert _count_files(vault_dir) == before_files  # nothing on disk
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == before_rows


def test_tool_family_registered_no_bare_propose():
    """The split tool surface (spec 2026-11-26 D1/§6.1): the family's five
    names replace the single ``propose``; there is no unknown-type or
    retired-type entry point on the internal tool surface — the envelope
    lives in services.create (pinned by test_create_unknown_type_rejected)
    and the retired redirects are MCP-only (test_mcp_gate)."""
    from server.agent.tools import TOOL_REGISTRY
    assert "propose" not in TOOL_REGISTRY
    family = {"propose_entity_index", "propose_relatedness", "propose_summary",
              "propose_errata", "propose_reminder"}
    assert family <= set(TOOL_REGISTRY)
    assert TOOL_REGISTRY["propose_entity_index"].proposal_type == "entity_index"
    assert TOOL_REGISTRY["propose_reminder"].proposal_type == "reminder"


def test_propose_privileged_verb_rejected(vault_dir, ledger_conn):
    """type ∉ the role's verbs (config) → actionable error, zero writes."""
    out = ProposeReminderTool().call(
        {"title": "t", "payload": {"body": "at 07:00"},
         "source_refs": ["notes/test.md"], "justification": "j"},
        _ctx(vault_dir, verbs=("entity_index", "relatedness", "summary"), ledger_conn=ledger_conn))
    assert out.startswith("Error:")
    assert "reminder" in out and "entity_index" in out  # lists the allowed verbs
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0
    assert not (vault_dir / "suggestions").is_dir()


@pytest.mark.parametrize("tool_cls,type_,payload", [
    (ProposeEntityIndexTool, "entity_index", {"entity": "e", "attrs": {"f": "v"}}),
    (ProposeRelatednessTool, "relatedness", {"target": "notes/other.md"}),
    (ProposeSummaryTool, "summary", {"form": "cache", "body": "b"}),
    (ProposeErrataTool, "errata",
     {"target": "notes/test.md", "section": "Test note",
      "section_revised": "the revised section text",
      "contradiction": "c", "rationale": "r",
      "excerpts": [{"path": "notes/a.md", "quote": "q", "label": "甲"},
                   {"path": "notes/b.md", "quote": "q2", "label": "乙"}]}),
    (ProposeReminderTool, "reminder", {"body": "at 07:00"}),
])
def test_propose_verbs_gate_both_states(vault_dir, ledger_conn, tool_cls, type_, payload):
    """每型 verbs 门两态：本型在 verbs 内 → 成功落库；不在 → 「your role
    cannot propose」列允许清单，零落库（D3 语义的工具面落点）。"""
    tool = tool_cls()
    needs_refs = type_ != "reminder"
    refs = ["notes/test.md"] if needs_refs else []
    # 允许态：verbs 恰含本型
    out = tool.call({"title": "t", "payload": payload, "source_refs": refs,
                     "justification": "j"},
                    _ctx(vault_dir, verbs=(type_,), ledger_conn=ledger_conn))
    assert out.startswith("proposal #"), out
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 1
    # 拒绝态：verbs 不含本型
    others = tuple(t for t in ("entity_index", "relatedness", "summary",
                               "errata", "reminder") if t != type_)
    out = tool.call({"title": "t2", "payload": payload, "source_refs": refs,
                     "justification": "j"},
                    _ctx(vault_dir, verbs=others, ledger_conn=ledger_conn))
    assert out.startswith("Error: your role cannot propose")
    assert f"'{type_}'" in out
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 1


def test_propose_passthrough_unknown_extra_keys(vault_dir, ledger_conn):
    """[r1 P0-2] 透传钉：带未知附加键的 summary/entity_index payload，落库
    payload 与传入逐键相等（abort-analyzer 条目级附加键是承重契约）。"""
    summary_in = {"form": "cache", "body": "b",
                  "target_note": "notes/test.md", "section": "决策",
                  "extra": {"nested": [1, "two", True]}}
    out = ProposeSummaryTool().call(
        {"title": "t", "payload": summary_in, "source_refs": ["notes/test.md"],
         "justification": "j"}, _ctx(vault_dir, ledger_conn=ledger_conn))
    assert out.startswith("proposal #"), out

    entity_in = {"entity": "e", "attrs": {"f": "v"},
                 "origin_line": 12, "flags": ["a"]}
    out = ProposeEntityIndexTool().call(
        {"title": "t", "payload": entity_in, "source_refs": ["notes/test.md"],
         "justification": "j"}, _ctx(vault_dir, ledger_conn=ledger_conn))
    assert out.startswith("proposal #"), out

    stored = proposals.scan(ledger_conn)
    assert [r["payload"] for r in stored] == [summary_in, entity_in]


def test_propose_success_auto_and_review(vault_dir, ledger_conn):
    out = ProposeEntityIndexTool().call(
        {"title": "mirror-x 版本字段",
         "payload": {"entity": "e", "attrs": {"f": "v"}},
         "source_refs": ["notes/test.md"], "justification": "why"},
        _ctx(vault_dir, verbs=("entity_index",), ledger_conn=ledger_conn))
    assert out.startswith("proposal #")
    rec = proposals.scan(ledger_conn)[0]
    assert rec["status"] == "adopted"  # auto channel
    assert rec["actor"] == "consolidator"  # stamped from ctx.write_source
    assert rec["run_id"] == "consolidator-20261026T000000"
    assert rec["title"] == "mirror-x 版本字段"  # title 进列（create 归一后成品）

    out2 = ProposeSummaryTool().call(
        {"title": "决策草稿",
         "payload": {"form": "cache", "body": "decision draft"},
         "source_refs": ["notes/test.md"], "justification": "why"},
        _ctx(vault_dir, verbs=("summary",), ledger_conn=ledger_conn))
    assert out2.startswith("proposal #")
    rec2 = proposals.scan(ledger_conn, status="awaiting_review")[0]
    assert rec2["status"] == "awaiting_review"  # review channel
    assert rec2["title"] == "决策草稿"


def test_propose_result_has_no_path(vault_dir, ledger_conn):
    """spec 2026-12-07 suggestions 退役（Task 5）：工具结果串 =
    `proposal #N created (status: X)`——id 寻址，无路径串（relpath 列
    已退役；Task 6 前端与 readback 同口径消费 id）。"""
    import re

    out = ProposeReminderTool().call(
        {"title": "t", "payload": {"body": "at 07:00"},
         "source_refs": [], "justification": "j"},
        _ctx(vault_dir, ledger_conn=ledger_conn))
    assert re.search(r"proposal #\d+ created", out), out
    assert "(status: awaiting_review)" in out   # review 型终态随行
    assert "/" not in out


def test_retired_redirects_live_in_schema_only(vault_dir, ledger_conn):
    """D6 / [r1 P0-3]: the three v1 verbs' operational redirects migrated to
    services/proposal_schema.RETIRED_REDIRECTS — consumed by the MCP channel
    only (pinned in test_mcp_gate); the internal tool surface has no retired
    entry at all (D1: no redirect stub)."""
    from server.agent.tools import TOOL_REGISTRY
    from server.services.proposal_schema import RETIRED_REDIRECTS
    assert set(RETIRED_REDIRECTS) == {"link", "correction", "archive"}
    for verb, needle in (("link", "relatedness"),
                         ("correction", "errata"),
                         ("archive", "read-only")):
        assert "retired" in RETIRED_REDIRECTS[verb]
        assert needle in RETIRED_REDIRECTS[verb]
    assert not any(verb in TOOL_REGISTRY for verb in RETIRED_REDIRECTS)
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0
    assert not (vault_dir / "suggestions").is_dir()


def test_propose_entity_v1_prose_shape_rejected(vault_dir, ledger_conn):
    """D7: the v1 prose shape {entity, value} is rejected structurally at
    the propose entry — attrs are fields, not narrative."""
    out = ProposeEntityIndexTool().call(
        {"title": "t", "payload": {"entity": "e", "value": "some prose"},
         "source_refs": ["notes/test.md"], "justification": "j"},
        _ctx(vault_dir, ledger_conn=ledger_conn))
    assert out.startswith("Error:")
    assert "attrs" in out  # names the required structured shape
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


def test_propose_summary_report_refs_rejected(vault_dir, ledger_conn):
    """D8 / invariant 7 (propose half): a report assertion without its own
    source refs is rejected at the write entry — a report claim with no
    supporting paths is not landable."""
    # Empty refs on the assertion.
    out = ProposeSummaryTool().call(
        {"title": "t",
         "payload": {"form": "report", "body": "b",
                     "assertions": [{"text": "t", "refs": []}]},
         "source_refs": ["notes/test.md"], "justification": "j"},
        _ctx(vault_dir, ledger_conn=ledger_conn))
    assert out.startswith("Error:")
    assert "refs" in out
    # assertions missing entirely.
    out = ProposeSummaryTool().call(
        {"title": "t",
         "payload": {"form": "report", "body": "b"},
         "source_refs": ["notes/test.md"], "justification": "j"},
        _ctx(vault_dir, ledger_conn=ledger_conn))
    assert out.startswith("Error:")
    assert "assertions" in out
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


def test_write_doc_into_suggestions_no_longer_rejected(vault_dir):
    """spec 2026-12-07 区退役（Task 7）：SuggestionsGate 已删——suggestions/
    不再是领地，validate_tool_call 对该路径放行（残余风险备案显式化：
    模型幻觉写入只余 ask 确认门，spec §5）。"""
    assert validate_tool_call(
        "write_doc",
        {"path": "suggestions/2026-10-26_summary_x.md", "content": "x"},
        ChannelPolicy(vault_dir),
    ) is None


def test_move_docs_into_suggestions_no_longer_rejected(vault_dir):
    """同上：移入已退役区名只是普通 move，无 gate 拒绝。"""
    assert validate_tool_call(
        "move_docs",
        {"moves": [{"from_path": "notes/a.md",
                    "to_path": "suggestions/b.md"}]},
        ChannelPolicy(vault_dir),
    ) is None


# ── v1 API retired（随 test_suggestions_validation.py 删除迁入）────────────

def test_v1_content_hook_retired():
    """The file-frontmatter API is gone: no validate_suggestions_write, no
    parse_proposal/create_proposal (record semantics replaced them)."""
    assert not hasattr(proposals, "validate_suggestions_write")
    assert not hasattr(proposals, "parse_proposal")
    assert not hasattr(proposals, "create_proposal")
    assert not hasattr(proposals, "_created_ts")


# ── id 寻址（spec 2026-12-07-suggestions-retirement：relpath 列退役，
#    数字 id 接管卡片寻址）──────────────────────────────────────────────────

def test_display_title_three_layers():
    """三层链：title → justification 首非空行（≤40 截断加…）→ type。
    stem 层与 _SYN_STEM 已退役（relpath 列删除）——legacy dict 携带
    非合成 stem 也不再出镜，直落 type。"""
    assert proposals.display_title(
        {"title": "T", "justification": "j", "type": "summary"}) == "T"
    assert proposals.display_title(
        {"title": "", "justification": "  首行\n第二行", "type": "summary"}
    ) == "首行"
    assert proposals.display_title(
        {"title": "", "justification": "", "type": "summary"}) == "summary"
    # 截断层：首非空行 >40 → [:40] + "…"
    assert proposals.display_title(
        {"title": "", "justification": "x" * 41}) == "x" * 40 + "…"
    # stem 层退役钉：relpath 键即使在场也不再被读取
    assert proposals.display_title(
        {"title": "", "justification": "",
         "relpath": "suggestions/同步通道术语勘误.md",
         "type": "errata"}) == "errata"


def test_no_record_by_relpath():
    """record 是唯一查找面：id 寻址（record_by_relpath 已删）。"""
    assert not hasattr(proposals, "record_by_relpath")


def test_record_dict_has_no_relpath_key(vault_dir, ledger_conn):
    """记录 dict 无 relpath 键（:132 输出去键）；id 查找照常。"""
    rec = _create(vault_dir, ledger_conn)
    assert "relpath" not in rec
    assert proposals.record(ledger_conn, rec["id"])["id"] == rec["id"]


def test_trail_by_id_no_path_key_on_transitions(vault_dir, ledger_conn, db_conn):
    """trail(ledger, index, record_id)：签名按 id；transition 行形状
    {seq, ts, source, op}——无 path 键（卡片无文件，spec 2026-12-07）。"""
    rec = _create(vault_dir, ledger_conn, type="entity_index")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "adopted", actor="t")
    rows = proposals.trail(ledger_conn, db_conn, rec["id"])
    assert rows
    # 最新在前：首行 = adopted transition（同 tick 平票由 seq 裁决）
    assert rows[0]["op"] == "adopted"
    assert {r["op"] for r in rows} == {"pending", "processing", "adopted"}
    for r in rows:
        assert "path" not in r
        assert set(r) == {"seq", "ts", "source", "op"}


def test_trail_batch_row_keeps_path(vault_dir, ledger_conn, db_conn):
    """trail() 的 batch 行（executor 落地 change_log，batch_id=run_id）
    保留 path 键；transition 行无 path。"""
    rec = _create(vault_dir, ledger_conn, type="entity_index", run_id="run-X")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "adopted", actor="t")
    db_conn.execute(
        "INSERT INTO change_log (ts, source, op, path, batch_id) "
        "VALUES (?, 'executor', 'update', 'index/entities.md', 'run-X')",
        (time.time() + 5.0,))  # 晚于 transition → 排序居首
    db_conn.commit()
    rows = proposals.trail(ledger_conn, db_conn, rec["id"])
    batch = [r for r in rows if "path" in r]
    transitions = [r for r in rows if "path" not in r]
    assert len(batch) == 1
    assert batch[0]["path"] == "index/entities.md"
    assert set(batch[0]) == {"seq", "ts", "source", "op", "path"}
    assert len(transitions) == 3


def test_trail_missing_id(vault_dir, ledger_conn, db_conn):
    """防御钉：不存在 id → 空列表；404 语义由路由层承担（服务层不抛）。"""
    assert proposals.trail(ledger_conn, db_conn, 99999) == []


def test_list_trails_keyed_by_id(vault_dir, ledger_conn, db_conn):
    """list_trails 按 it["id"] 键控：transition 行归位到正确记录；
    batch 行（run_id 匹配、带 path）只进对应记录的 trail。"""
    rec_a = _create(vault_dir, ledger_conn, type="entity_index", run_id="run-A")
    rec_b = _create(vault_dir, ledger_conn, type="relatedness", run_id="run-B")
    proposals.advance(ledger_conn, vault_dir, rec_a["id"], "processing", actor="a1")
    proposals.advance(ledger_conn, vault_dir, rec_b["id"], "processing", actor="b1")
    db_conn.execute(
        "INSERT INTO change_log (ts, source, op, path, batch_id) "
        "VALUES (?, 'executor', 'update', 'index/entities.md', 'run-A')",
        (time.time(),))
    db_conn.commit()
    items = [{"id": rec_a["id"], "run_id": "run-A"},
             {"id": rec_b["id"], "run_id": "run-B"}]
    trails = proposals.list_trails(ledger_conn, db_conn, items)
    assert len(trails) == 2
    # A：2 条 transition（无 path）+ 1 条 batch（带 path，只进 A）
    a_batch = [r for r in trails[0] if "path" in r]
    assert len(a_batch) == 1 and a_batch[0]["path"] == "index/entities.md"
    # B：只有自己的 transition，无 batch（run_id 不同）
    assert all("path" not in r for r in trails[1])
    # 归位精确：a1/b1 各归各
    a_src = {r["source"] for r in trails[0] if "path" not in r}
    b_src = {r["source"] for r in trails[1] if "path" not in r}
    assert "a1" in a_src and "b1" not in a_src
    assert "b1" in b_src and "a1" not in b_src


def test_list_trails_empty_items(vault_dir, ledger_conn, db_conn):
    """空 items 前置守卫：返回 []（不触达 IN () 空列表 SQL）。"""
    assert proposals.list_trails(ledger_conn, db_conn, []) == []


def test_event_payload_has_id_not_relpath(vault_dir, ledger_conn, monkeypatch):
    """事件载荷 = {"id": int, "status": str}（id 寻址；relpath 已退役）。
    只在 adopted 触发（执行器的唯一可行动状态）。"""
    captured = []
    monkeypatch.setattr(
        proposals.events, "publish",
        lambda topic, payload: captured.append((topic, payload)))
    rec = _create(vault_dir, ledger_conn, type="entity_index")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing", actor="t")
    assert captured == []  # processing 不触发
    proposals.advance(ledger_conn, vault_dir, rec["id"], "adopted", actor="t")
    assert captured == [("proposal", {"id": rec["id"], "status": "adopted"})]


def test_status_summary_awaiting_no_relpath(vault_dir, ledger_conn):
    """status_summary 的 awaiting 项去 relpath 键（:553，id 寻址面）。"""
    rec = _create(vault_dir, ledger_conn, type="summary")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "awaiting_review", actor="t")
    out = proposals.status_summary(ledger_conn)
    ar = out["awaiting_review"]
    assert len(ar) == 1
    assert "relpath" not in ar[0]
    assert ar[0]["type"] == "summary"
    assert ar[0]["title"] == "notes/test.md"  # title() = 首 source ref
