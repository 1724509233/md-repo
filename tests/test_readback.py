"""Unit tests for ReadbackSystemReminder (server/bgagent/readback.py).

The reminder is constructed directly (no runner): ReadbackSystemReminder(alias,
tools, db_conn=…, ledger_conn=…) — the dual conns are injected at the
construction site (card 11, 案 β; runner is the production one). ``tools`` =
the effective tool list (tool objects with ``.name``); the block-level gate
checks the propose family (any ``propose_*`` member, spec 2026-11-26 §3.3)
(R1/R3).
"""
from __future__ import annotations

import time
from pathlib import Path

from server.agent.tools import TOOL_REGISTRY
from server.bgagent.readback import READBACK_TOP_N, ReadbackSystemReminder


def _tools(names: list[str]) -> list:
    """Build an effective tool list (tool objects) from registry names."""
    wanted = set(names)
    return [t for t in TOOL_REGISTRY.values() if t.name in wanted]


def _propose_tools() -> list:
    # 家族成员之一即过闸（spec §3.3）；此处取 propose_summary。
    return _tools(["read_doc", "search_docs", "propose_summary"])


def _no_propose_tools() -> list:
    return _tools(["read_doc", "search_docs", "list_files"])


# ── Gate (R1) ────────────────────────────────────────────────────────────

def test_gate_any_family_member_passes():
    """家族判定钉（spec 2026-11-26 §6-6）：五个 propose_* 成员任一在
    有效工具面即过闸；无一成员不过闸。"""
    from server.core.constants import PROPOSE_FAMILY
    from server.bgagent.readback import has_propose, RoleCtx

    for name in PROPOSE_FAMILY:
        assert has_propose(RoleCtx("r", frozenset({"read_doc", name})))
    assert has_propose(RoleCtx("r", frozenset({"propose"})))  # 原始白名单形亦过
    assert not has_propose(RoleCtx("r", frozenset({"read_doc", "write_doc"})))

def test_gate_no_propose_returns_none(tmp_path, db_conn, ledger_conn):
    """R1: effective tools without propose → render() is None, even when the
    role has proposal data (the whole block is suppressed)."""
    from server.services import proposals

    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    rec = proposals.create(ledger_conn, vault, "summary", actor="role-x",
                           run_id="r", source_refs=["a.md"], justification="j")
    proposals.advance(ledger_conn, vault, rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault, rec["id"], "failed", actor="t",
                      reject_reason="boom")
    assert ReadbackSystemReminder("role-x", _no_propose_tools(), db_conn=db_conn, ledger_conn=ledger_conn).render() is None


def test_gate_with_propose_renders(tmp_path, db_conn, ledger_conn):
    """R1: effective tools with propose → the block renders (section 1)."""
    from server.services import proposals

    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    rec = proposals.create(ledger_conn, vault, "summary", actor="role-x",
                           run_id="r", source_refs=["a.md"], justification="j")
    proposals.advance(ledger_conn, vault, rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault, rec["id"], "failed", actor="t",
                      reject_reason="boom")
    out = ReadbackSystemReminder("role-x", _propose_tools(), db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None
    assert "## 你的提案回读（未决积压 / 失败 / 驳回）" in out
    assert "失败 #" in out and "boom" in out


def test_readback_lines_have_no_path(tmp_path, db_conn, ledger_conn):
    """spec 2026-12-07 suggestions 退役（Task 5）：失败/驳回行形状 =
    `- 失败 #N [type]: reason` / `- 驳回 #N [type]: reason`——id + 类型
    寻址，无路径串；「合成寻址值，无实体文件」化石注记随 relpath 列
    退役删除（12-06 轮的虚构归因风险源已消失：行内再无路径可读）。"""
    from server.services import proposals

    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    f_rec = proposals.create(ledger_conn, vault, "summary", actor="role-x",
                             run_id="r", source_refs=["a.md"], justification="j")
    proposals.advance(ledger_conn, vault, f_rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault, f_rec["id"], "failed", actor="t",
                      reject_reason="boom")
    r_rec = proposals.create(ledger_conn, vault, "errata", actor="role-x",
                             run_id="r", source_refs=["a.md"], justification="j")
    proposals.advance(ledger_conn, vault, r_rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault, r_rec["id"], "awaiting_review", actor="t")
    proposals.advance(ledger_conn, vault, r_rec["id"], "rejected", actor="human",
                      reject_reason="not for me")
    out = ReadbackSystemReminder("role-x", _propose_tools(),
                                 db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert f"- 失败 #{f_rec['id']} [summary]: boom" in out
    assert f"- 驳回 #{r_rec['id']} [errata]: not for me" in out
    for ln in out.splitlines():
        if ln.startswith("- 失败 #") or ln.startswith("- 驳回 #"):
            assert "/" not in ln          # 行内无路径串（id 寻址）
    assert "合成寻址值" not in out        # 化石注记已退役


# ── Rejected section (R5) ────────────────────────────────────────────────

def test_rejected_section_alias_filter_newest_first_top5(tmp_path, db_conn, ledger_conn):
    """R5: rejected rows are alias-filtered, newest-first, top 5 + marker,
    reason = reject_reason (the human's reason)."""
    from server.services import proposals

    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    # 6 rejected under role-x (newest = reason-5); 1 under other-role (must not appear).
    for i in range(6):
        rec = proposals.create(ledger_conn, vault, "summary", actor="role-x",
                               run_id=f"r-{i}", source_refs=["a.md"],
                               justification="j")
        proposals.advance(ledger_conn, vault, rec["id"], "processing", actor="t")
        proposals.advance(ledger_conn, vault, rec["id"], "awaiting_review", actor="t")
        proposals.advance(ledger_conn, vault, rec["id"], "rejected", actor="human",
                          reject_reason=f"reason-{i}")
        time.sleep(0.005)
    other = proposals.create(ledger_conn, vault, "summary", actor="other-role",
                             run_id="r-o", source_refs=["a.md"], justification="j")
    proposals.advance(ledger_conn, vault, other["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault, other["id"], "awaiting_review", actor="t")
    proposals.advance(ledger_conn, vault, other["id"], "rejected", actor="human",
                      reject_reason="other-reason")

    out = ReadbackSystemReminder("role-x", _propose_tools(), db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None
    assert "驳回 #" in out
    assert "reason-5" in out            # newest present
    assert "reason-0" not in out        # oldest dropped (top 5)
    assert "…另有 1 条驳回未列出" in out
    assert "other-reason" not in out    # alias filter


def test_rejected_empty_reason_fallback(tmp_path, db_conn, ledger_conn):
    """R5: an empty reject_reason falls back to '(no reason recorded)' (defensive)."""
    from server.services import proposals

    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    rec = proposals.create(ledger_conn, vault, "summary", actor="role-x",
                           run_id="r", source_refs=["a.md"], justification="j")
    proposals.advance(ledger_conn, vault, rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault, rec["id"], "awaiting_review", actor="t")
    proposals.advance(ledger_conn, vault, rec["id"], "rejected", actor="human")
    out = ReadbackSystemReminder("role-x", _propose_tools(), db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None
    assert "(no reason recorded)" in out


# ── Section 2 regression (relatedness) ───────────────────────────────────

def test_relatedness_section_live_and_ignored(tmp_path, db_conn, ledger_conn):
    """Section 2: the role's live machine edges + ignored-pair telemetry,
    alias-filtered; silent for a role with nothing."""
    from server.vault.db import relatedness as rel

    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    t0 = time.time()
    rel.upsert_edge(ledger_conn, "notes/a.md", "notes/b.md", "same topic",
                    "role-x", now=t0)
    eid = rel.upsert_edge(ledger_conn, "notes/c.md", "notes/d.md", "nope",
                          "role-x", now=t0 + 1)
    rel.mark_ignored(ledger_conn, eid)

    out = ReadbackSystemReminder("role-x", _propose_tools(), db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None
    assert "## 相关性边（机器建议层 · 只进账本，不进笔记）" in out
    assert "notes/a.md → notes/b.md" in out
    assert "notes/c.md → notes/d.md（忽略 ×1）" in out
    # A role with no edges → the relatedness section is absent.
    out2 = ReadbackSystemReminder("other-role", _propose_tools(), db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out2 is None or "相关性边" not in out2


# ── Section 3 regression (telemetry) ─────────────────────────────────────

def test_telemetry_section_co_click_kept_ungrounded_dropped(tmp_path, db_conn, ledger_conn):
    """Section 3 (v3): co-click pairs stay (不依赖引用匹配); the ungrounded
    citation segment is withdrawn with the rating surface (spec 2026-12-03
    §4.2) — seeded ungrounded feedback must NOT appear in the injection."""
    import json

    now = time.time()
    for path in ("notes/a.md", "notes/b.md"):
        db_conn.execute(
            "INSERT INTO recall_clicks (ts, path, via, session_id) "
            "VALUES (?, ?, 'ai', 's1')", (now, path))
    db_conn.execute(
        "INSERT INTO recall_feedback (ts, session_id, message_id, verdict, "
        "citations, click_paths) VALUES (?, 's1', 'm1', 'useful', ?, NULL)",
        (now, json.dumps([
            {"path": "notes/c.md", "exists": "ok", "grounded": "ungrounded"}])))
    db_conn.commit()

    out = ReadbackSystemReminder("role-x", _propose_tools(), db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None
    assert "## 消费信号" in out
    assert "notes/a.md ↔ notes/b.md（×1）" in out   # co_click 照旧在场
    assert "ungrounded" not in out                  # 注入段不再含 ungrounded 字样
    assert "notes/c.md" not in out                  # ungrounded 文档不再列出


def test_telemetry_section_absent_when_only_ungrounded(tmp_path, db_conn, ledger_conn):
    """Section 3 (v3): 数据只剩 ungrounded（无 co_click）→ 该节整体缺席，
    不留空段头。"""
    import json

    now = time.time()
    db_conn.execute(
        "INSERT INTO recall_feedback (ts, session_id, message_id, verdict, "
        "citations, click_paths) VALUES (?, 's1', 'm1', 'useful', ?, NULL)",
        (now, json.dumps([
            {"path": "notes/c.md", "exists": "ok", "grounded": "ungrounded"}])))
    db_conn.commit()

    out = ReadbackSystemReminder("role-x", _propose_tools(), db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is None or "消费信号" not in out


# ── Silent (nothing to say) ──────────────────────────────────────────────

def test_silent_when_no_data(tmp_path, db_conn, ledger_conn):
    """No proposal / relatedness / telemetry data → render() is None."""
    assert ReadbackSystemReminder("role-x", _propose_tools(), db_conn=db_conn, ledger_conn=ledger_conn).render() is None


# ── Degraded independence (S4) ───────────────────────────────────────────

def test_degraded_ledger_down_index_up(tmp_path, db_conn, ledger_conn):
    """S4: ledger conn None → sections 1/2 silent; index conn up → section 3
    still renders (the old code killed the whole block including section 3)."""
    import json

    now = time.time()
    for path in ("notes/a.md", "notes/b.md"):
        db_conn.execute(
            "INSERT INTO recall_clicks (ts, path, via, session_id) "
            "VALUES (?, ?, 'ai', 's1')", (now, path))
    db_conn.commit()

    # card 11 (案 β): degradation is now the injected conn itself —
    # ledger_conn=None reproduces the "ledger down" state directly.

    out = ReadbackSystemReminder("role-x", _propose_tools(),
                                 db_conn=db_conn, ledger_conn=None).render()
    assert out is not None
    assert "## 消费信号" in out          # section 3 renders
    assert "你的提案回读" not in out      # section 1 silent
    assert "相关性边" not in out          # section 2 silent
