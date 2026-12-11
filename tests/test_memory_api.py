"""Tests for the memory-console routes (memory-runtime).

Covers: the proposals list (shape, sort, age_days, trail summary — DB
records are the source; id addressing per spec 2026-12-07: responses
carry ``id``, never ``relpath``; ``reversible`` derives from the
authorization tier, ``title`` from source_refs/type), the adopt/reject
one-click review endpoints (record-level state-machine transitions
ledgered with actor "human", reason threading), the single-record read
endpoint (field roundtrip, 404 on an unknown id, 422 on a non-int id),
and the /api/memory/status pulse (proposal counts, trigger_state agent
panel incl. the config-derived arm caps, the executor activity block,
recall demand).
"""
from __future__ import annotations

import time
from datetime import datetime

from fastapi.testclient import TestClient

from server.services import proposals
from server.api import create_app
from server.vault.db.changes import log_change


# ── helpers ────────────────────────────────────────────────────────────────

def _create(vault_dir, conn, type="entity_index", source_refs=None,
            now=None, actor="consolidator", run_id="batch-test", title=""):
    return proposals.create(
        conn, vault_dir, type, actor=actor, run_id=run_id,
        source_refs=source_refs or ["notes/test.md"],
        justification="proposal body", payload=None, now=now, title=title,
    )


def _to_awaiting(vault_dir, conn, rec, actor="tester"):
    """Drive a pending review-type record to awaiting_review."""
    proposals.advance(conn, vault_dir, rec["id"], "processing", actor=actor)
    return proposals.advance(conn, vault_dir, rec["id"], "awaiting_review", actor=actor)


# ── id addressing (spec 2026-12-07): the six proposal routes ───────────────

def test_proposal_routes_by_id(client, vault_dir, ledger_conn):
    """The routes address records by numeric id: adopt 200 (response
    carries "id", never "relpath"), detail/trail 200, reject 200 — and
    reason stays required (reason-less body → 400)."""
    rec = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, rec)
    pid = rec["id"]

    resp = client.post(f"/api/memory/proposals/{pid}/adopt")
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == pid
    assert "relpath" not in body
    assert body["status"] == "adopted"

    resp = client.get(f"/api/memory/proposals/{pid}")
    assert resp.status_code == 200
    assert resp.json()["id"] == pid

    resp = client.get(f"/api/memory/proposals/{pid}/trail")
    assert resp.status_code == 200
    assert resp.json()["id"] == pid

    # A second awaiting_review record for the reject face (the first is
    # adopted — status-gated, cannot also be rejected).
    rec2 = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, rec2)
    resp = client.post(f"/api/memory/proposals/{rec2['id']}/reject",
                       json={"reason": "  wrong  "})
    assert resp.status_code == 200
    assert resp.json()["id"] == rec2["id"]
    assert resp.json()["status"] == "rejected"
    # reason 照旧必填: reason-less reject → 400.
    rec3 = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, rec3)
    assert client.post(
        f"/api/memory/proposals/{rec3['id']}/reject", json={}
    ).status_code == 400


def test_proposal_missing_id_404(client, vault_dir, ledger_conn):
    """Unknown id → 404 on every id-addressed route (the record lookup
    carries the not-found semantics — no guard, no file fallback)."""
    assert client.get("/api/memory/proposals/999999").status_code == 404
    assert client.get(
        "/api/memory/proposals/999999/trail").status_code == 404
    assert client.post(
        "/api/memory/proposals/999999/adopt").status_code == 404
    assert client.post(
        "/api/memory/proposals/999999/revive").status_code == 404
    assert client.post(
        "/api/memory/proposals/999999/reject", json={"reason": "x"}
    ).status_code == 404


def test_proposal_non_int_id_422(client, vault_dir, ledger_conn):
    """Non-integer id → 422 (the endpoint's ``id: int`` annotation fails
    validation — the retired path guard's job, now the route layer's)."""
    assert client.get("/api/memory/proposals/abc").status_code == 422
    assert client.get("/api/memory/proposals/abc/trail").status_code == 422
    assert client.post(
        "/api/memory/proposals/abc/adopt").status_code == 422
    assert client.post(
        "/api/memory/proposals/abc/revive").status_code == 422
    assert client.post(
        "/api/memory/proposals/abc/reject", json={"reason": "x"}
    ).status_code == 422


# ── GET /api/memory/proposals ──────────────────────────────────────────────

def test_list_shape_sort_age(client, vault_dir, ledger_conn):
    # 2026-11-26 用户拍板：列表纯按 created_at 倒序（最新在上），不再按状态分组。
    now = time.time()
    # awaiting_review (review type → summary), created 1d ago.
    r_ar = _create(vault_dir, ledger_conn, type="summary", now=now - 86400)
    _to_awaiting(vault_dir, ledger_conn, r_ar)
    # two pending proposals with distinct ages.
    r_old = _create(vault_dir, ledger_conn, type="entity_index",
                    now=now - 5 * 86400)
    r_new = _create(vault_dir, ledger_conn, type="entity_index", now=now)
    # adopted (auto type → relatedness), created 2d ago.
    r_adopted = _create(vault_dir, ledger_conn, type="relatedness",
                        now=now - 2 * 86400)
    proposals.advance(ledger_conn, vault_dir, r_adopted["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, r_adopted["id"], "adopted", actor="t")

    resp = client.get("/api/memory/proposals")
    assert resp.status_code == 200
    items = resp.json()["proposals"]
    assert len(items) == 4

    # Pure created_at descending across all statuses (newest first).
    assert [i["id"] for i in items] == [
        r_new["id"], r_ar["id"], r_adopted["id"], r_old["id"]]
    ts = [i["created_ts"] for i in items]
    assert ts == sorted(ts, reverse=True)

    # field shape on a normal item.
    old_item = next(i for i in items if i["id"] == r_old["id"])
    assert old_item["status"] == "pending"
    assert old_item["type"] == "entity_index"
    assert old_item["actor"] == "consolidator"
    assert old_item["reversible"] is True  # auto type
    assert old_item["source_refs"] == ["notes/test.md"]
    assert old_item["title"] == "notes/test.md"  # derived: first source ref
    assert old_item["created"]  # ISO date string from created_at
    assert old_item["age_days"] == 5


def test_list_output_has_no_relpath(client, vault_dir, ledger_conn):
    """List items carry "id" and never "relpath" (spec 2026-12-07 — the
    synthetic card-address layer is retired)."""
    rec = _create(vault_dir, ledger_conn, type="summary")
    items = client.get("/api/memory/proposals").json()["proposals"]
    it = next(i for i in items if i["id"] == rec["id"])
    assert it["id"] == rec["id"]
    assert "relpath" not in it


def test_short_title_unit_rule():
    # display_title 三级链（plan 2026-11-26-proposal-title-column；stem 层
    # 2026-12-07 随 relpath 列退役）：title 列主源 → justification 首非空行
    # 截 40 加“…” → type。
    # ① 列为主源：title 列非空即胜出，即使 justification 不同。
    assert proposals.display_title({
        "title": "列标题优先", "justification": "理由正文不该出镜",
        "relpath": "suggestions/同步通道术语勘误.md", "type": "errata",
    }) == "列标题优先"
    # 列值 strip 后判空；空/纯空白 title 落到下一层。
    assert proposals.display_title(
        {"title": "  带空白  ", "justification": "正文", "relpath": "", "type": "t"}
    ) == "带空白"
    for blank in ("", "   ", "\t\n "):
        assert proposals.display_title(
            {"title": blank, "justification": "正文", "relpath": "", "type": "t"}
        ) == "正文"
    # ② justification 首非空行（跳过空行；行内容 strip），截 40 加“…”。
    assert proposals.display_title({
        "title": "", "justification": "\n\n  第一行正文  \n第二行不该出镜",
        "relpath": "", "type": "t",
    }) == "第一行正文"
    a40 = "x" * 40
    assert proposals.display_title({"justification": a40, "type": "t"}) == a40
    a41 = "x" * 41
    assert proposals.display_title({"justification": a41, "type": "t"}) == a41[:40] + "…"
    c40 = "字" * 40  # 40 字边界同规则（len 按字符计）
    assert proposals.display_title({"justification": c40, "type": "t"}) == c40
    assert proposals.display_title(
        {"justification": c40 + "多", "type": "t"}
    ) == c40 + "…"
    # ③ title + justification 均空 → type 兜底（stem 层已退役——spec
    # 2026-12-07：relpath 列删除，茎不再是回退源；非合成茎同落 type）。
    assert proposals.display_title(
        {"relpath": "suggestions/同步通道术语勘误.md", "type": "errata"}
    ) == "errata"
    # ④ relpath 在场但 title/justification 均空 → type（relpath 已不再被读取）。
    assert proposals.display_title(
        {"relpath": "suggestions/2026-01-01_summary_p14.md", "type": "summary"}
    ) == "summary"
    # 全空 → type 兜底。
    assert proposals.display_title({"relpath": "", "type": "errata"}) == "errata"
    assert proposals.display_title({"relpath": "", "type": ""}) == ""


def test_short_title_and_id_in_payloads(client, vault_dir, ledger_conn):
    # 列为主源（plan 2026-11-26）：带 title 的行 list/detail 的 short_title 即列值，
    # justification「proposal body」不再参与派生。
    rec = _create(vault_dir, ledger_conn, type="summary", title="真实短标题")
    items = client.get("/api/memory/proposals").json()["proposals"]
    it = next(i for i in items if i["id"] == rec["id"])
    assert it["short_title"] == "真实短标题"
    assert isinstance(it["created_ts"], float)   # 卡片相对时间要时刻粒度
    d = client.get(f"/api/memory/proposals/{rec['id']}").json()
    assert d["short_title"] == "真实短标题"
    # Task 7（问管家投递）依赖：detail 暴露数值 id。
    assert d["id"] == rec["id"]


def test_list_empty_when_no_records(client, vault_dir, ledger_conn):
    # Nothing in the proposals table (and no suggestions/ dir either).
    assert not (vault_dir / "suggestions").is_dir()
    resp = client.get("/api/memory/proposals")
    assert resp.status_code == 200
    assert resp.json() == {"proposals": []}


# ── POST .../adopt ─────────────────────────────────────────────────────────

def test_adopt_success_and_ledger(client, vault_dir, db_conn, ledger_conn):
    rec = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, rec)

    resp = client.post(f"/api/memory/proposals/{rec['id']}/adopt")
    assert resp.status_code == 200
    assert resp.json() == {"id": rec["id"], "status": "adopted"}
    assert proposals.record(ledger_conn, rec["id"])["status"] == "adopted"
    # v2a (D25): the adoption lands in the state ledger (actor="human") and
    # books no change_log file row — the channel is zero-file.
    rows = ledger_conn.execute(
        "SELECT actor, to_status FROM proposal_transitions "
        "WHERE proposal_id = ? AND to_status = 'adopted'",
        (rec["id"],)).fetchall()
    assert [(r["actor"], r["to_status"]) for r in rows] == [("human", "adopted")]
    assert db_conn.execute(
        "SELECT COUNT(*) FROM change_log WHERE path LIKE 'suggestions/%'"
    ).fetchone()[0] == 0


def test_adopt_wrong_status_and_bad_ids(client, vault_dir, ledger_conn):
    # pending → 400 (with the current status in the detail).
    rec = _create(vault_dir, ledger_conn, type="entity_index")
    resp = client.post(f"/api/memory/proposals/{rec['id']}/adopt")
    assert resp.status_code == 400
    assert "pending" in resp.json()["detail"]

    # id addressing (spec 2026-12-07): non-int id → 422 (endpoint
    # validation); multi-segment shapes match no route → 404;
    # unknown id → 404. Never 500 (the retired guard is gone — R11).
    assert client.post(
        "/api/memory/proposals/abc/adopt").status_code == 422
    assert client.post(
        "/api/memory/proposals/notes/test.md/adopt").status_code == 404
    assert client.post(
        "/api/memory/proposals/suggestions/sub/x.md/adopt").status_code == 404
    assert client.post(
        "/api/memory/proposals/999999/adopt").status_code == 404


# ── POST .../reject ────────────────────────────────────────────────────────

def test_reject_threads_reason(client, vault_dir, ledger_conn):
    rec = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, rec)

    resp = client.post(
        f"/api/memory/proposals/{rec['id']}/reject",
        json={"reason": "  summary is wrong  "},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "rejected"
    assert body["id"] == rec["id"]
    assert "relpath" not in body
    # Reason is stripped and threaded into the record.
    assert body["reject_reason"] == "summary is wrong"
    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "rejected"
    assert p["reject_reason"] == "summary is wrong"
    # v2a (D25): the rejection lands in the state ledger (no file re-render
    # — the channel is zero-file).
    row = ledger_conn.execute(
        "SELECT actor, to_status, reason FROM proposal_transitions "
        "WHERE proposal_id = ? AND to_status = 'rejected'",
        (rec["id"],)).fetchone()
    assert (row["actor"], row["to_status"], row["reason"]) == (
        "human", "rejected", "summary is wrong")


def test_reject_reason_required(client, vault_dir, ledger_conn):
    rec = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, rec)

    assert client.post(
        f"/api/memory/proposals/{rec['id']}/reject", json={}).status_code == 400
    assert client.post(
        f"/api/memory/proposals/{rec['id']}/reject", json={"reason": "   "}
    ).status_code == 400
    # status unchanged after the failed rejects.
    assert proposals.record(
        ledger_conn, rec["id"])["status"] == "awaiting_review"


def test_reject_wrong_status(client, vault_dir, ledger_conn):
    rec = _create(vault_dir, ledger_conn, type="entity_index")
    resp = client.post(
        f"/api/memory/proposals/{rec['id']}/reject", json={"reason": "nope"})
    assert resp.status_code == 400
    assert "pending" in resp.json()["detail"]


# ── POST .../revive (invariant 12: expired → awaiting_review, human-only) ──

def test_revive_expired_returns_awaiting_review(client, vault_dir, ledger_conn):
    """expired 记录 → POST revive → 200 + status awaiting_review；TTL 窗口
    重新计时（Q5：created_at = 窗口基准，回读 > now-60）。"""
    rec = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, rec)
    proposals.advance(ledger_conn, vault_dir, rec["id"], "expired", actor="system")

    resp = client.post(f"/api/memory/proposals/{rec['id']}/revive")
    assert resp.status_code == 200
    assert resp.json() == {"id": rec["id"], "status": "awaiting_review"}
    rec_now = proposals.record(ledger_conn, rec["id"])
    assert rec_now["status"] == "awaiting_review"
    assert rec_now["created_at"] > time.time() - 60  # TTL 重新计时（Q5）
    # 状态账本：expired → awaiting_review 行带 actor=human（人裁决）
    row = ledger_conn.execute(
        "SELECT actor, to_status FROM proposal_transitions "
        "WHERE proposal_id = ? AND to_status = 'awaiting_review' "
        "ORDER BY ts DESC, id DESC LIMIT 1",
        (rec["id"],)).fetchone()
    assert (row["actor"], row["to_status"]) == ("human", "awaiting_review")


def test_revive_wrong_status_and_bad_ids(client, vault_dir, ledger_conn):
    """非 expired → 400（detail 含当前状态）；id 寻址坏形 → 422/404，
    never 500（R11：悬空 guard 已随路由重写删除）。"""
    rec = _create(vault_dir, ledger_conn, type="entity_index")  # pending
    resp = client.post(f"/api/memory/proposals/{rec['id']}/revive")
    assert resp.status_code == 400
    assert "pending" in resp.json()["detail"]
    # status unchanged after the failed revive.
    assert proposals.record(ledger_conn, rec["id"])["status"] == "pending"

    assert client.post(
        "/api/memory/proposals/abc/revive").status_code == 422
    assert client.post(
        "/api/memory/proposals/notes/test.md/revive").status_code == 404
    assert client.post(
        "/api/memory/proposals/suggestions/sub/x.md/revive").status_code == 404
    assert client.post(
        "/api/memory/proposals/999999/revive").status_code == 404


# ── GET /api/memory/status ─────────────────────────────────────────────────

def test_status_shape_and_counts(client, vault_dir, db_conn, ledger_conn):
    # Seed records with distinct statuses.
    r_ar = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, r_ar)
    _create(vault_dir, ledger_conn, type="entity_index")

    # Trigger-state row (inserted directly, as the scheduler would).
    today = datetime.now().strftime("%Y-%m-%d")
    db_conn.execute(
        "INSERT INTO trigger_state "
        "(agent, last_run_ts, armed, last_armed_scan, last_armed_seq, "
        "runs_date, runs_count) VALUES (?, ?, ?, 0.0, 0, ?, ?)",
        ("agent-x", 1234.0, 2, today, 5),
    )
    # Recall demand rows (inserted directly with old ts).
    now_ts = time.time()
    db_conn.execute(
        "INSERT INTO recall_queries "
        "(ts, source, traffic, query, recall, hits) "
        "VALUES (?, 'web', 'human', 'no results', 'strict', 0)",
        (now_ts - 2 * 86400,),
    )
    db_conn.execute(
        "INSERT INTO recall_log "
        "(ts, source, query, path, score, recall, traffic) "
        "VALUES (?, 'web', 'q', 'notes/a.md', 0.9, 'strict', 'human')",
        (now_ts - 3 * 86400,),
    )
    db_conn.execute(
        "INSERT INTO recall_log "
        "(ts, source, query, path, score, recall, traffic) "
        "VALUES (?, 'web', 'q', 'notes/b.md', 0.5, 'strict', 'human')",
        (now_ts - 10 * 86400,),
    )
    db_conn.commit()

    resp = client.get("/api/memory/status")
    assert resp.status_code == 200
    data = resp.json()

    # proposals: by_status counts + review queue.
    by_status = data["proposals"]["by_status"]
    assert by_status["awaiting_review"] == 1
    assert by_status["pending"] == 1
    # Records cannot be malformed (the DB row IS the state) — the key stays
    # in the shape for the poller with a zero count.
    assert by_status["malformed"] == 0
    assert by_status["merged"] == 0
    assert by_status["adopted"] == 0
    assert len(by_status) == 11  # 十一态零填充（applied 并入 merged，spec 2026-12-11 §3.6）
    # The review queue carries no relpath (id addressing, spec 2026-12-07)
    # — type/actor identify the row.
    queue = data["proposals"]["awaiting_review"]
    assert len(queue) == 1
    assert queue[0]["type"] == "summary"
    assert queue[0]["actor"] == "consolidator"

    # agents: the trigger_state row; config-derived caps unavailable → null.
    agent = data["agents"][0]
    assert agent["alias"] == "agent-x"
    assert agent["armed"] == 2
    assert agent["armed_target"] is None
    assert agent["last_run"] == 1234.0
    assert agent["runs_today"] == 5
    assert agent["runs_cap"] is None

    # recall: failed_7d + top docs over 30d.
    assert data["recall"]["failed_7d"] == 1
    assert data["recall"]["docs_tracked"] == 2
    assert [t["path"] for t in data["recall"]["top"]] == ["notes/a.md", "notes/b.md"]
    # by_source_7d (P0 L5): recall_queries rows per source over 7d;
    # sources with no rows in the window are simply absent.
    assert data["recall"]["by_source_7d"] == {"web": 1}
    assert "recall_error" not in data["recall"]


def test_status_frozen_surface_keyset_snapshot(client, db_conn):
    """冻结面回归钉（telemetry v3 spec §4.3/§8-5）：/api/memory/status JSON
    键集合快照——人面 UI（MonitorPage L1 加权条）消费 doc_traffic.weighted，
    「判断出域」法则不管辖人面；recall_stats 工具换血前后此面逐键不变。"""
    today = datetime.now().strftime("%Y-%m-%d")
    db_conn.execute(
        "INSERT INTO trigger_state "
        "(agent, last_run_ts, armed, last_armed_scan, last_armed_seq, "
        "runs_date, runs_count) VALUES (?, ?, ?, 0.0, 0, ?, ?)",
        ("agent-x", 1234.0, 2, today, 5))
    db_conn.execute(
        "INSERT INTO recall_log "
        "(ts, source, query, path, score, recall, traffic) "
        "VALUES (?, 'web', 'q', 'notes/a.md', 0.9, 'strict', 'human')",
        (time.time() - 3600,))
    db_conn.commit()

    resp = client.get("/api/memory/status")
    assert resp.status_code == 200
    data = resp.json()
    assert set(data) == {"proposals", "agents", "executor", "recall",
                         "snapshot"}
    assert set(data["proposals"]) == {"by_status", "awaiting_review"}
    assert len(data["proposals"]["by_status"]) == 11  # 十一态零填充，poller 稳定形
    assert set(data["agents"][0]) == {
        "alias", "armed", "armed_target", "last_run", "runs_today",
        "runs_cap", "last_status", "last_status_ts", "last_summary",
        "last_report_path", "failed_7d"}
    assert set(data["executor"]) == {"last_op_ts", "ops_today", "last_batch"}
    assert set(data["recall"]) == {"failed_7d", "docs_tracked", "top",
                                   "by_source_7d"}
    assert set(data["recall"]["top"][0]) == {"path", "weighted", "last_hit"}
    assert set(data["snapshot"]) == {"degraded"}


def test_status_agent_run_health(client, vault_dir, db_conn):
    """Failed-run health on the status endpoint (bug b621b5b4): the newest
    notifications row per alias exposes last_status / last_status_ts /
    last_summary / last_report_path, and failed_7d counts error rows over
    7d — the monitor page's failed-run face (previously a failed run was
    only an empty feed row, invisible on the monitor)."""
    now_ts = time.time()
    today = datetime.now().strftime("%Y-%m-%d")
    db_conn.execute(
        "INSERT INTO trigger_state "
        "(agent, last_run_ts, armed, last_armed_scan, last_armed_seq, "
        "runs_date, runs_count) VALUES (?, ?, ?, 0.0, 0, ?, ?)",
        ("agent-x", now_ts, 0, today, 1),
    )
    # An older ok run, then a newer failed run → the newest row drives health.
    db_conn.execute(
        "INSERT INTO notifications (ts, alias, name, status, report_path, "
        "summary) VALUES (?, ?, ?, ?, ?, ?)",
        (now_ts - 2 * 3600, "agent-x", "测试整理", "ok",
         "index/reports/test-org/2026-11-02_2100.md", "正常完成"),
    )
    db_conn.execute(
        "INSERT INTO notifications (ts, alias, name, status, report_path, "
        "summary) VALUES (?, ?, ?, ?, ?, ?)",
        (now_ts - 3600, "agent-x", "测试整理", "error",
         "index/reports/test-org/2026-11-02_2322.md",
         "运行出错：APIError: Model output contains an unrecoverable tool call."),
    )
    # A second alias with trigger_state but no runs yet → null/zero defaults.
    db_conn.execute(
        "INSERT INTO trigger_state "
        "(agent, last_run_ts, armed, last_armed_scan, last_armed_seq, "
        "runs_date, runs_count) VALUES (?, 0.0, 0, 0.0, 0, ?, 0)",
        ("agent-y", today),
    )
    db_conn.commit()

    resp = client.get("/api/memory/status")
    assert resp.status_code == 200
    agents = {a["alias"]: a for a in resp.json()["agents"]}

    a = agents["agent-x"]
    assert a["last_status"] == "error"
    assert a["last_status_ts"] > 0
    assert "unrecoverable" in a["last_summary"]
    assert a["last_report_path"] == "index/reports/test-org/2026-11-02_2322.md"
    assert a["failed_7d"] == 1

    y = agents["agent-y"]
    assert y["last_status"] is None
    assert y["last_status_ts"] == 0
    assert y["last_summary"] == ""
    assert y["last_report_path"] == ""
    assert y["failed_7d"] == 0


def test_status_recall_table_dropped(client, vault_dir, db_conn):
    # Old DBs may lack the recall tables → zeros + recall_error, 200 overall.
    db_conn.execute("DROP TABLE recall_log")
    db_conn.execute("DROP TABLE recall_queries")
    db_conn.commit()

    resp = client.get("/api/memory/status")
    assert resp.status_code == 200
    recall = resp.json()["recall"]
    assert recall["failed_7d"] == 0
    assert recall["docs_tracked"] == 0
    assert recall["top"] == []
    assert recall["by_source_7d"] == {}
    assert recall["recall_error"]


def test_status_recall_by_source_7d(client, vault_dir, db_conn, ledger_conn):
    """P0 L5: per-source recall counts — recall_queries rows are grouped
    by source over the 7d window, so web / agent / mcp (and bgagent
    aliases) are distinguishable on the poll face. Rows outside the
    window do not count."""
    now_ts = time.time()
    db_conn.executemany(
        "INSERT INTO recall_queries (ts, source, traffic, query, recall, hits) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (now_ts - 2 * 86400, "web", "human", "q1", "strict", 1),
            (now_ts - 1 * 86400, "agent", "on_demand", "q2", "strict", 1),
            (now_ts - 1 * 86400, "agent", "on_demand", "q3", "near", 0),
            (now_ts - 2 * 86400, "mcp", "on_demand", "q4", "strict", 1),
            (now_ts - 8 * 86400, "mcp", "on_demand", "old", "strict", 1),
            (now_ts - 5 * 86400, "bgalias", "synthetic", "q5", "strict", 1),
        ],
    )
    db_conn.commit()

    resp = client.get("/api/memory/status")
    assert resp.status_code == 200
    assert resp.json()["recall"]["by_source_7d"] == {
        "web": 1, "agent": 2, "mcp": 1, "bgalias": 1,
    }


# ── /api/memory/status: agents[] config-derived caps ──────────────────────

def test_status_agent_caps_from_bg_targets(vault_dir, db_conn, ledger_conn):
    """bg_targets wired → armed_target/runs_cap take the config values; an
    alias absent from the config keeps null (no error, shape unchanged)."""
    today = datetime.now().strftime("%Y-%m-%d")
    db_conn.execute(
        "INSERT INTO trigger_state "
        "(agent, last_run_ts, armed, last_armed_scan, last_armed_seq, "
        "runs_date, runs_count) VALUES (?, ?, ?, 0.0, 0, ?, ?)",
        ("consolidator", 1234.0, 2, today, 1),
    )
    db_conn.execute(
        "INSERT INTO trigger_state "
        "(agent, last_run_ts, armed, last_armed_scan, last_armed_seq, "
        "runs_date, runs_count) VALUES (?, ?, ?, 0.0, 0, ?, ?)",
        ("narrator", 0.0, 0, "", 0),
    )
    db_conn.commit()

    app = create_app(
        vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn,
        bg_targets={"consolidator": {"armed_target": 3, "runs_cap": 3}},
    )
    resp = TestClient(app).get("/api/memory/status")
    assert resp.status_code == 200
    agents = {a["alias"]: a for a in resp.json()["agents"]}
    # Config entry present → the config values (the design's arm 2/3 · 1/3).
    assert agents["consolidator"]["armed_target"] == 3
    assert agents["consolidator"]["runs_cap"] == 3
    assert agents["consolidator"]["armed"] == 2
    assert agents["consolidator"]["runs_today"] == 1
    # No config entry → null, the pre-wiring shape.
    assert agents["narrator"]["armed_target"] is None
    assert agents["narrator"]["runs_cap"] is None


def test_status_agent_caps_null_without_bg_targets(vault_dir, db_conn, ledger_conn):
    """create_app without bg_targets (default None) → the caps stay null:
    the pre-memory-console shape, backward compatible for existing callers
    (conftest's app fixture exercises the same path)."""
    today = datetime.now().strftime("%Y-%m-%d")
    db_conn.execute(
        "INSERT INTO trigger_state "
        "(agent, last_run_ts, armed, last_armed_scan, last_armed_seq, "
        "runs_date, runs_count) VALUES (?, 0.0, 0, 0.0, 0, ?, 0)",
        ("consolidator", today),
    )
    db_conn.commit()

    app = create_app(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn)
    resp = TestClient(app).get("/api/memory/status")
    assert resp.status_code == 200
    agent = resp.json()["agents"][0]
    assert agent["armed_target"] is None
    assert agent["runs_cap"] is None
    # Shape: the key set incl. the run-health fields (bug b621b5b4).
    assert set(agent) == {"alias", "armed", "armed_target", "last_run",
                          "runs_today", "runs_cap", "last_status",
                          "last_status_ts", "last_summary",
                          "last_report_path", "failed_7d"}


# ── /api/memory/status: executor block ────────────────────────────────────

def test_status_executor_block(client, vault_dir, db_conn):
    """The executor's write attribution lands in change_log with
    source='executor' (batch_id = the merged proposal's run_id); the block
    aggregates it: last op, today's op count (local date, same basis as
    runs_today), and the newest batch."""
    now = time.time()
    midnight = datetime.now().replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp()
    mid = midnight + (now - midnight) / 2  # earlier today, any hour of the day
    # A row from two days ago (strictly before local midnight) → excluded
    # from ops_today, and older rows don't set last_op_ts either.
    log_change(db_conn, "index/entities.md", "update", source="executor",
               ts=now - 2 * 86400, batch_id="batch-old")
    log_change(db_conn, "notes/a.md", "update", source="executor",
               ts=mid, batch_id="batch-mid")
    log_change(db_conn, "index/entities.md", "update", source="executor",
               ts=now, batch_id="batch-new")
    # A same-day non-executor row must not count.
    log_change(db_conn, "notes/b.md", "update", source="web", ts=now)
    db_conn.commit()

    resp = client.get("/api/memory/status")
    assert resp.status_code == 200
    ex = resp.json()["executor"]
    assert ex["last_op_ts"] == int(now)
    assert ex["ops_today"] == 2
    assert ex["last_batch"] == "batch-new"


def test_status_executor_block_empty(vault_dir, db_conn, ledger_conn):
    """No executor rows → {last_op_ts: 0, ops_today: 0, last_batch: null}."""
    app = create_app(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn)
    resp = TestClient(app).get("/api/memory/status")
    assert resp.status_code == 200
    assert resp.json()["executor"] == {
        "last_op_ts": 0, "ops_today": 0, "last_batch": None}


# ── /api/memory/proposals: trail summary ──────────────────────────────────

def test_list_trail_fields(client, vault_dir, db_conn, ledger_conn):
    """List items carry a trail summary: the newest 3 rows matching the
    /trail endpoint's match (the record's proposal_transitions rows +
    change_log rows carrying batch_id = run_id on other paths) + the total
    match count. Every record carries at least its creation transition;
    no other record's batch rows may leak in."""
    # Record A (run_id "batch-test", the _create helper's batch): 5
    # state-machine transitions (one proposal_transitions row per advance,
    # creation included) + one executor file merge carrying the batch id
    # but a different path. v2a (D25): the channel books no change_log
    # rows of its own — the trail sources the state ledger + other-path
    # batch rows only.
    rec_a = _create(vault_dir, ledger_conn, type="summary")
    proposals.advance(ledger_conn, vault_dir, rec_a["id"], "processing", actor="tester")
    proposals.advance(ledger_conn, vault_dir, rec_a["id"], "awaiting_review", actor="tester")
    resp = client.post(f"/api/memory/proposals/{rec_a['id']}/adopt")
    assert resp.status_code == 200  # +adopted row (source=human)
    proposals.advance(ledger_conn, vault_dir, rec_a["id"], "merged", actor="executor")
    # +the executor's file merge (same batch, other path) — what the
    # 30-minute loop ledgered via apply_change.
    log_change(db_conn, "index/entities.md", "update", source="executor",
               batch_id="batch-test")
    db_conn.commit()

    # Record B: a run of its own — under the new source it carries its own
    # creation transition only (the shared "batch-test" batch must not leak
    # into it: no other-path batch rows in "batch-quiet").
    rec_b = _create(vault_dir, ledger_conn, type="entity_index", run_id="batch-quiet")

    resp = client.get("/api/memory/proposals")
    assert resp.status_code == 200
    items = {i["id"]: i for i in resp.json()["proposals"]}

    a = items[rec_a["id"]]
    # 6 = 5 state-machine transitions (proposal_transitions: created,
    # →processing, →awaiting_review, →adopted, →merged) + 1 executor file
    # merge row (batch_id = run_id, other path). v2a (D25): the channel
    # books no change_log rows of its own — the state ledger is the whole
    # state trail source.
    assert a["trail_count"] == 6
    assert len(a["trail"]) == 3   # truncated to the newest 3
    # Newest-first by ts (seq spans two id spaces — change_log.seq and
    # proposal_transitions.id — so ts is the ordering invariant).
    assert [t["ts"] for t in a["trail"]] == sorted(
        (t["ts"] for t in a["trail"]), reverse=True)
    # /trail-endpoint row shape (no batch_id) — the batch file row is the
    # newest; then the two newest transitions (→merged by the executor,
    # →adopted by the human); the human adopt the oldest of the three.
    # Id addressing (spec 2026-12-07): transition rows carry no path (the
    # card has no file); batch rows keep theirs (the executor's landing).
    assert all(set(t) <= {"seq", "ts", "source", "op", "path"}
               for t in a["trail"])
    assert a["trail"][0]["path"] == "index/entities.md"
    assert a["trail"][0]["source"] == "executor"
    assert "path" not in a["trail"][1]
    assert a["trail"][1]["op"] == "merged"
    assert a["trail"][1]["source"] == "executor"
    assert "path" not in a["trail"][2]
    assert a["trail"][2]["op"] == "adopted"
    assert a["trail"][2]["source"] == "human"

    # Same basis as the drill endpoint: the list trail is its first rows.
    full = client.get(
        f"/api/memory/proposals/{rec_a['id']}/trail").json()["trail"]
    assert len(full) == 6
    assert [t["seq"] for t in a["trail"]] == [t["seq"] for t in full[:3]]

    # 1 = the creation transition (NULL → pending, recorded at create);
    # the run's own batch rows on other paths are absent, so nothing of
    # record A's "batch-test" batch leaks in.
    b = items[rec_b["id"]]
    assert b["trail_count"] == 1
    assert len(b["trail"]) == 1
    assert b["trail"][0]["op"] == "pending"
    assert b["trail"][0]["source"] == "consolidator"
    assert "path" not in b["trail"][0]


# ── GET /api/memory/proposals/{id} (record read) ───────────────────────────

def test_record_read_roundtrip(client, vault_dir, ledger_conn):
    """200 on a created record; fields roundtrip — justification is the
    detail-pane excerpt body, payload passes through its JSON (empty
    column → None), created/updated are ISO dates."""
    rec = _create(vault_dir, ledger_conn, type="summary")
    rec2 = proposals.create(
        ledger_conn, vault_dir, "entity_index", actor="consolidator",
        run_id="batch-test", source_refs=["notes/a.md"],
        justification="explore more", payload={"entity": "x"},
    )

    resp = client.get(f"/api/memory/proposals/{rec['id']}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == rec["id"]
    assert "relpath" not in body
    assert body["type"] == "summary"
    assert body["status"] == "pending"
    assert body["actor"] == "consolidator"
    assert body["run_id"] == "batch-test"
    assert body["justification"] == "proposal body"
    assert body["payload"] is None  # empty payload column → None
    assert body["source_refs"] == ["notes/test.md"]
    assert body["reject_reason"] == ""
    assert body["merged_at"] == ""
    assert body["created"] == datetime.fromtimestamp(
        rec["created_at"]).strftime("%Y-%m-%d")
    assert body["updated"] == datetime.fromtimestamp(
        rec["updated_at"]).strftime("%Y-%m-%d")

    # Non-null payload roundtrips as the parsed object.
    resp = client.get(f"/api/memory/proposals/{rec2['id']}")
    assert resp.status_code == 200
    body2 = resp.json()
    assert body2["justification"] == "explore more"
    assert body2["payload"] == {"entity": "x"}
    assert body2["source_refs"] == ["notes/a.md"]


def test_record_read_bad_shape_routed_away(client, vault_dir, ledger_conn):
    """The retired guard's shapes under id routing (R11 closure):
    multi-segment shapes match no proposal route → 404 (the detail route
    is no longer a greedy catchall); never 500."""
    assert client.get("/api/memory/proposals/index/x.md").status_code == 404
    assert client.get(
        "/api/memory/proposals/suggestions/sub/x.md").status_code == 404
    # .. / empty-segment shapes: the client may normalize before the
    # request — tolerant assertion (the old test's family), never 500.
    assert client.get("/api/memory/proposals/../x").status_code in (400, 404)
    assert client.get("/api/memory/proposals//abs.md").status_code in (400, 404)


# ── proposals read face: unit tests (direct interface) ─────────────────────

def test_trail_shape_and_order(vault_dir, db_conn, ledger_conn):
    """proposals.trail by id: new-first rows with the endpoint's row dict
    keys; a 3-state record (pending→processing→awaiting_review) yields
    exactly 3 transition rows — ``{seq, ts, source, op}``, no path key
    (the card has no file, spec 2026-12-07); a missing id yields [] (the
    404 semantics belong to the route layer)."""
    rec = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, rec)

    rows = proposals.trail(ledger_conn, db_conn, rec["id"])
    # 3 transition rows: created (NULL→pending), →processing, →awaiting_review.
    assert len(rows) == 3
    # Row dict key set matches the /trail endpoint's shape.
    assert all(set(r) == {"seq", "ts", "source", "op"} for r in rows)
    # Newest first by ts.
    assert [r["ts"] for r in rows] == sorted((r["ts"] for r in rows), reverse=True)
    # The 3 ops in newest-first order:
    # awaiting_review, processing, pending (the creation transition).
    assert [r["op"] for r in rows] == ["awaiting_review", "processing", "pending"]

    # The record-less fallback is retired (spec 2026-12-07): a missing id
    # yields [] even with orphan change_log rows around — the route layer
    # owns the 404.
    log_change(db_conn, "index/orphan.md", "update", source="web")
    db_conn.commit()
    assert proposals.trail(ledger_conn, db_conn, 999999) == []


def test_list_trails_parallel(vault_dir, db_conn, ledger_conn):
    """proposals.list_trails returns a list parallel to items (keyed by
    ``id``); a shared batch_id row is repeated for each matching item;
    empty items → []."""
    rec_a = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, rec_a)
    rec_b = _create(vault_dir, ledger_conn, type="summary")
    _to_awaiting(vault_dir, ledger_conn, rec_b)
    # Shared run_id ("batch-test" from _create); add a batch row on another path.
    log_change(db_conn, "index/other.md", "update", source="executor",
               batch_id="batch-test")
    db_conn.commit()

    items = [
        {"id": rec_a["id"], "run_id": rec_a["run_id"]},
        {"id": rec_b["id"], "run_id": rec_b["run_id"]},
    ]
    result = proposals.list_trails(ledger_conn, db_conn, items)
    # Parallel: one trail list per item.
    assert len(result) == 2
    # Each item's trail is non-empty (at least the creation transition).
    assert len(result[0]) >= 1
    assert len(result[1]) >= 1
    # The shared batch row (other path) appears in both items' trails.
    assert any(r.get("path") == "index/other.md" for r in result[0])
    assert any(r.get("path") == "index/other.md" for r in result[1])
    # Row key shape: transitions {seq, ts, source, op}; batch rows may
    # carry path (the executor's real landing).
    assert all(set(r) <= {"seq", "ts", "source", "op", "path"}
               for tr in result for r in tr)

    # Empty items → [].
    assert proposals.list_trails(ledger_conn, db_conn, []) == []


def test_status_summary_shape(vault_dir, ledger_conn):
    """proposals.status_summary: by_status carries all 11 statuses (stable
    shape; applied merged into merged, spec 2026-12-11 §3.6); awaiting_review
    elements have the documented key set; the queue is sorted age_days
    descending."""
    # Two awaiting_review records (distinct ages: 3d old vs now) + one pending.
    # Distinct source_refs keep the order assertion honest — the queue
    # items carry no relpath (id addressing, spec 2026-12-07); ``title``
    # (proposals.title) derives from the first source ref.
    r_ar_old = _create(vault_dir, ledger_conn, type="summary",
                       source_refs=["notes/old.md"],
                       now=time.time() - 3 * 86400)
    _to_awaiting(vault_dir, ledger_conn, r_ar_old)
    r_ar = _create(vault_dir, ledger_conn, type="summary",
                   source_refs=["notes/new.md"])
    _to_awaiting(vault_dir, ledger_conn, r_ar)
    _create(vault_dir, ledger_conn, type="entity_index")  # pending

    out = proposals.status_summary(ledger_conn)
    # by_status: all 11 keys present (applied gone — merged into merged).
    assert set(out["by_status"]) == {
        "pending", "processing", "awaiting_review", "adopted",
        "repo_pending", "conflict", "rejected", "expired",
        "merged", "failed", "malformed"}
    assert out["by_status"]["awaiting_review"] == 2
    assert out["by_status"]["pending"] == 1
    # awaiting_review: key set + age_days descending (the review queue's
    # stable-shape contract, now actually asserted with two distinct ages).
    ar = out["awaiting_review"]
    assert len(ar) == 2
    assert set(ar[0]) == {"type", "actor", "age_days", "title"}
    assert [a["title"] for a in ar] == ["notes/old.md", "notes/new.md"]
    assert [a["age_days"] for a in ar] == [3, 0]


# ── GET /api/memory/proposals/{id} · source_state（spec 2026-11-25 §5）──

def test_detail_source_state(client, vault_dir, ledger_conn, db_conn):
    """三态直读：活 ref exists；已删 ref exists=false 且 drift=false 不判；
    files 表 mtime 晚于提案 created_at → drift=true；行缺失 → drift=false。"""
    import time as _t
    from server.vault.db.file_index import upsert_file

    def _w(rel, text="body"):
        fp = vault_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(text.encode("utf-8"))

    _w("notes/live.md")
    _w("notes/drifted.md")
    now = _t.time()
    upsert_file(db_conn, "notes/live.md", "h", now - 3600)      # 旧于提案 → 不漂
    upsert_file(db_conn, "notes/drifted.md", "h", now + 3600)   # 新于提案 → 漂
    # notes/rowless.md: 盘上有文件但 files 表无行 → exists=true drift=false
    _w("notes/rowless.md")
    rec = _create(vault_dir, ledger_conn,
                  source_refs=["notes/live.md", "notes/drifted.md",
                               "notes/gone.md", "notes/rowless.md"],
                  now=now)
    body = client.get(f"/api/memory/proposals/{rec['id']}").json()
    ss = body["source_state"]
    assert [e["ref"] for e in ss] == ["notes/live.md", "notes/drifted.md",
                                      "notes/gone.md", "notes/rowless.md"]
    live, drifted, gone, rowless = ss
    assert (live["exists"], live["drift"], live["privacy"]) == (True, False, False)
    assert (drifted["exists"], drifted["drift"]) == (True, True)
    assert (gone["exists"], gone["drift"], gone["privacy"]) == (False, False, False)
    assert (rowless["exists"], rowless["drift"]) == (True, False)


def test_detail_source_state_privacy_masks_path(vault_dir, ledger_conn, db_conn, tmp_path):
    """隐私区 ref → privacy=true 且响应不落真路径（占位符替换 ref）；不判 drift。"""
    import time as _t
    from types import SimpleNamespace
    from server.core.privacy import PrivacyConfig
    from server.routes.memory import _source_state

    cfg = tmp_path / "config.yaml"
    cfg.write_text("server:\n  host: localhost\nprivacy:\n  dirs: [\"\\u79c1\\u5bc6\"]\n",
                   encoding="utf-8")
    (vault_dir / "私密").mkdir(parents=True, exist_ok=True)
    (vault_dir / "私密" / "secret.md").write_bytes(b"x" * 30)
    now = _t.time()
    ctx = SimpleNamespace(vault_dir=vault_dir, db_conn=db_conn, privacy=PrivacyConfig(cfg))
    out = _source_state(ctx, {"source_refs": ["私密/secret.md", "notes/ok.md"],
                              "created_at": now})
    secret, ok = out
    assert secret["privacy"] is True
    assert "secret" not in str(out)          # 真路径不落响应
    assert secret["drift"] is False
    assert ok["privacy"] is False
