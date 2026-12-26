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


# ── 未决勘误逐条列出（2026-12-26 查重闸生成侧预防，spec 2026-12-09 §3.1
#    修订记录）：本角色开放态 errata 逐条 = #id + status + target + §归一节
#    +「同节勿重提」；开放集与硬闸同单源（ERRATA_DEDUP_BLOCKING_STATUSES）；
#    跨 actor 不列（跨 actor 重复由硬闸兜底）；top N + 截断标记仿 failed/
#    rejected 模式。consolidator 无 errata 动词 → 天然列不出、零噪音。──

def _errata(ledger_conn, vault, alias, *, section="## A",
            target="notes/a.md", to=None):
    """建 errata → awaiting_review；``to`` = 追加 (status, actor) 步骤。"""
    from server.services import proposals
    rec = proposals.create(
        ledger_conn, vault, "errata", actor=alias, run_id="r",
        source_refs=[target], justification="j",
        payload={"target": target, "section": section,
                 "section_revised": "the revised section text",
                 "contradiction": "c", "rationale": "r",
                 "excerpts": [{"path": "notes/a.md", "quote": "q", "label": "甲"},
                              {"path": "notes/b.md", "quote": "q2", "label": "乙"}]})
    proposals.process_proposal(ledger_conn, vault, rec["id"], actor=alias)
    for status, actor in (to or []):
        proposals.advance(ledger_conn, vault, rec["id"], status, actor=actor)
    return proposals.record(ledger_conn, rec["id"])


def test_open_errata_listed_item_by_item(tmp_path, db_conn, ledger_conn):
    """本角色开放态 errata 逐条列出（#id + status + target + 归一节）；
    跨 actor 的同节勘误不进本角色清单。"""
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    rec = _errata(ledger_conn, vault, "role-x", target="notes/a.md",
                  section="## 五、X")
    # 跨 actor 隔离钉用不同 section（同 target+section 的第二条会被硬闸
    # 拦——跨 actor 拦截另有 test_proposals_validation_audit 钉）。
    other = _errata(ledger_conn, vault, "other-role", target="notes/a.md",
                    section="## 他角")

    out = ReadbackSystemReminder("role-x", _propose_tools(),
                                 db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None
    assert (f"- 未决勘误 #{rec['id']} [awaiting_review]: "
            f"notes/a.md §五、X — 同节勿重提") in out
    assert f"#{other['id']}" not in out      # 跨 actor 不列（硬闸兜底）


def test_open_errata_all_open_statuses_listed(tmp_path, db_conn, ledger_conn):
    """开放集 = 硬闸活跃集（pending/processing/adopted/awaiting_review/
    conflict/repo_pending）——conflict/repo_pending 也在列（同单源
    ERRATA_DEDUP_BLOCKING_STATUSES，勿各自为政）。"""
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    _errata(ledger_conn, vault, "role-x", section="## AR")           # awaiting_review
    c = _errata(ledger_conn, vault, "role-x", section="## C",
                to=[("adopted", "human"), ("conflict", "executor")])
    rp = _errata(ledger_conn, vault, "role-x", section="## RP",
                 to=[("adopted", "human"), ("repo_pending", "executor")])

    out = ReadbackSystemReminder("role-x", _propose_tools(),
                                 db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None
    assert f"- 未决勘误 #{c['id']} [conflict]:" in out
    assert f"- 未决勘误 #{rp['id']} [repo_pending]:" in out
    assert "§C" in out and "§RP" in out


def test_open_errata_only_repo_pending_still_rendered(tmp_path, db_conn, ledger_conn):
    """角钉：角色仅有 conflict/repo_pending 勘误（不在 open_counts 四态
    内）→ 清单照旧渲染（段头条件含 open_errata——「同节勿重提」不因
    计数口径缺席）。"""
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    rp = _errata(ledger_conn, vault, "role-x", section="## RP",
                 to=[("adopted", "human"), ("repo_pending", "executor")])
    out = ReadbackSystemReminder("role-x", _propose_tools(),
                                 db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None
    assert "## 你的提案回读" in out
    assert f"- 未决勘误 #{rp['id']} [repo_pending]:" in out


def test_open_errata_terminal_statuses_not_listed(tmp_path, db_conn, ledger_conn):
    """终态（merged/rejected/expired/failed/malformed）不列——终态化后
    同节可重提，回读不再提示（与硬闸终态集同口径）。"""
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    _errata(ledger_conn, vault, "role-x", section="## M",
            to=[("adopted", "human"), ("merged", "executor")])
    _errata(ledger_conn, vault, "role-x", section="## R",
            to=[("rejected", "human")])
    _errata(ledger_conn, vault, "role-x", section="## E",
            to=[("expired", "system")])
    # failed：只能从 processing/adopted 进入——单独摆
    from server.services import proposals
    f = proposals.create(ledger_conn, vault, "errata", actor="role-x",
                         run_id="r", source_refs=["notes/a.md"],
                         justification="j",
                         payload={"target": "notes/a.md", "section": "## F",
                                  "section_revised": "rev",
                                  "contradiction": "c", "rationale": "r",
                                  "excerpts": [
                                      {"path": "notes/a.md", "quote": "q", "label": "甲"},
                                      {"path": "notes/b.md", "quote": "q2", "label": "乙"}]})
    proposals.advance(ledger_conn, vault, f["id"], "processing", actor="role-x")
    proposals.advance(ledger_conn, vault, f["id"], "failed", actor="executor",
                      reject_reason="boom")
    # malformed：状态机无入边——直插摆形态
    import json
    import time
    now = time.time()
    ledger_conn.execute(
        "INSERT INTO proposals (type, actor, run_id, status, payload, "
        "source_refs, justification, reject_reason, created_at, updated_at, "
        "merged_at, title) VALUES ('errata', 'role-x', 'r-mal', 'malformed', "
        "?, '[]', 'j', '', ?, ?, '', '')",
        (json.dumps({"target": "notes/a.md", "section": "## MAL"}), now, now))
    ledger_conn.commit()

    out = ReadbackSystemReminder("role-x", _propose_tools(),
                                 db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None          # failed 段仍在（失败清单照旧）
    assert "未决勘误" not in out     # 终态勘误一律不列


def test_no_open_errata_no_lines(tmp_path, db_conn, ledger_conn):
    """无开放勘误 → 零「未决勘误」行（只有 summary 积压时亦不出现）。"""
    from server.services import proposals
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    rec = proposals.create(ledger_conn, vault, "summary", actor="role-x",
                           run_id="r", source_refs=["a.md"], justification="j")
    proposals.process_proposal(ledger_conn, vault, rec["id"], actor="role-x")
    out = ReadbackSystemReminder("role-x", _propose_tools(),
                                 db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None
    assert "未决勘误" not in out


def test_open_errata_top_n_truncation(tmp_path, db_conn, ledger_conn):
    """top N=READBACK_TOP_N + 截断标记（仿 failed/rejected 模式）。"""
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    for i in range(READBACK_TOP_N + 1):
        _errata(ledger_conn, vault, "role-x", section=f"## S{i}")
    out = ReadbackSystemReminder("role-x", _propose_tools(),
                                 db_conn=db_conn, ledger_conn=ledger_conn).render()
    assert out is not None
    assert out.count("- 未决勘误 #") == READBACK_TOP_N
    assert f"…另有 1 条未决勘误未列出" in out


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
