"""Recall telemetry v2 tests: query ledger, traffic dimensioning, decay,
failed-recall detection, the stats endpoint, and agent-side logging.

Constitution: recall traffic is dimensioned (human = the human's own
searches, on_demand = main agent, synthetic = background agents — synthetic
never counts toward value judgment), with time decay
(w = Σ 0.5^(age_days/half_life)). Zero-hit searches are ledgered (they are
the failed-recall signal). Telemetry must never break the search response.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import AsyncIterator

import pytest

from server.agent.events import Event
from server.agent.runtime import Runtime
from server.agent.tools.recall_stats import RecallStatsTool
from server.agent.tools.search_docs import SearchDocsTool
from server.agent.tools.tool import ToolContext
from server.bgagent.runner import filter_tools, run_once
from server.vault.db import recall as recall_db


def _hit(conn, path: str, ts: float, traffic: str, score: float = 0.8) -> None:
    """Seed one recall_log row with a controlled timestamp."""
    conn.execute(
        "INSERT INTO recall_log (ts, source, query, path, score, recall, traffic) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (ts, "seed", "q", path, score, "strict", traffic),
    )


def _mock_rag_search(monkeypatch, results):
    """Stub server.ai.rag_search with fixed results (search_docs imports it
    at call time, so patching the module attribute is picked up)."""
    import server.ai as ai_mod

    calls = []

    def stub(vault_dir, query, top_k=5, expand=True, recall="strict", **kw):
        calls.append({"query": query, "top_k": top_k, "recall": recall})
        return results

    monkeypatch.setattr(ai_mod, "rag_search", stub)
    return calls


# ── log_query ──────────────────────────────────────────────────────────────

def test_log_query_hit_rows_and_query_row(db_conn):
    results = [
        {"path": "notes/a.md", "score": 0.9, "segments": []},
        {"path": "notes/b.md", "score": 0.7, "segments": []},
    ]
    recall_db.log_query(db_conn, "web", "hello", "strict", results)

    q = db_conn.execute("SELECT * FROM recall_queries").fetchone()
    assert q["source"] == "web"
    assert q["traffic"] == "human"
    assert q["query"] == "hello"
    assert q["recall"] == "strict"
    assert q["hits"] == 2
    assert q["ts"] > 0

    rows = db_conn.execute(
        "SELECT path, score, recall, traffic FROM recall_log").fetchall()
    assert len(rows) == 2  # one row per hit
    assert {r["path"] for r in rows} == {"notes/a.md", "notes/b.md"}
    assert {r["score"] for r in rows} == {0.9, 0.7}
    assert all(r["traffic"] == "human" for r in rows)  # traffic stored on recall_log


@pytest.mark.parametrize("source,expected", [
    ("web", "human"),
    ("agent", "on_demand"),
    ("mcp", "on_demand"),
    ("somealias", "synthetic"),
])
def test_log_query_traffic_derivation(db_conn, source, expected):
    recall_db.log_query(db_conn, source, "q", "near",
                        [{"path": "notes/a.md", "score": 0.5}])
    q = db_conn.execute("SELECT traffic FROM recall_queries").fetchone()
    hit = db_conn.execute("SELECT traffic FROM recall_log").fetchone()
    assert q["traffic"] == expected
    assert hit["traffic"] == expected


def test_log_query_zero_hits_ledgered(db_conn):
    recall_db.log_query(db_conn, "agent", "zzz_missing", "relaxed", [])
    q = db_conn.execute("SELECT * FROM recall_queries").fetchone()
    assert q["hits"] == 0
    assert q["traffic"] == "on_demand"
    n = db_conn.execute("SELECT count(*) FROM recall_log").fetchone()[0]
    assert n == 0  # no hit rows on zero hits


def test_log_query_skips_malformed_results(db_conn):
    recall_db.log_query(db_conn, "web", "q", "strict", [
        {"path": "notes/a.md", "score": 0.5},
        {"score": 0.9},       # missing path → no hit row
        "not-a-dict",         # no hit row
    ])
    assert db_conn.execute("SELECT hits FROM recall_queries").fetchone()["hits"] == 3
    assert db_conn.execute("SELECT count(*) FROM recall_log").fetchone()[0] == 1


# ── log_click (spec 2026-11-13 §4.3) ───────────────────────────────────────

def test_log_click_row_shape_and_recall_id_match(db_conn):
    now = time.time()
    db_conn.execute(
        "INSERT INTO recall_log (ts, source, query, path, score, recall, traffic) "
        "VALUES (?, 'web', 'q1', 'notes/a.md', 0.8, 'relaxed', 'human')",
        (now - 60,))
    db_conn.commit()

    recall_db.log_click(db_conn, "notes/a.md", "search",
                        query="q1", session_id=None, rank=2, message_id=None)

    r = db_conn.execute("SELECT * FROM recall_clicks").fetchone()
    assert r["path"] == "notes/a.md"
    assert r["source"] == "web"
    assert r["traffic"] == "human"
    assert r["via"] == "search"
    assert r["query"] == "q1"
    assert r["session_id"] is None
    assert r["rank"] == 2
    assert r["message_id"] is None
    assert r["ts"] > 0
    # recall_id = best-effort match: same path + query within 10min → the hit row
    hit_id = db_conn.execute(
        "SELECT id FROM recall_log WHERE path = 'notes/a.md'").fetchone()["id"]
    assert r["recall_id"] == hit_id


def test_log_click_recall_id_window_miss_is_null(db_conn):
    """A hit older than the 10-minute window does not match → recall_id NULL
    (never blocks the click row)."""
    now = time.time()
    db_conn.execute(
        "INSERT INTO recall_log (ts, source, query, path, score, recall, traffic) "
        "VALUES (?, 'web', 'q1', 'notes/a.md', 0.8, 'relaxed', 'human')",
        (now - 11 * 60,))
    db_conn.commit()

    recall_db.log_click(db_conn, "notes/a.md", "search", query="q1")

    r = db_conn.execute("SELECT * FROM recall_clicks").fetchone()
    assert r["recall_id"] is None  # window miss → NULL, row still written


def test_log_click_recall_id_query_mismatch_is_null(db_conn):
    """With a query given, the match requires path AND query; a different
    query (or a query-less click) falls back to path-only matching."""
    now = time.time()
    db_conn.execute(
        "INSERT INTO recall_log (ts, source, query, path, score, recall, traffic) "
        "VALUES (?, 'web', 'other', 'notes/a.md', 0.8, 'relaxed', 'human')",
        (now - 60,))
    db_conn.commit()

    recall_db.log_click(db_conn, "notes/a.md", "search", query="q1")
    r1 = db_conn.execute("SELECT recall_id FROM recall_clicks ORDER BY id LIMIT 1").fetchone()
    assert r1["recall_id"] is None  # query mismatch → NULL

    recall_db.log_click(db_conn, "notes/a.md", "preview")
    r2 = db_conn.execute("SELECT recall_id FROM recall_clicks ORDER BY id DESC LIMIT 1").fetchone()
    assert r2["recall_id"] is not None  # no query → path-only match


def test_log_click_no_hit_row_still_writes(db_conn):
    """No recall_log row at all → recall_id NULL, click row still lands."""
    recall_db.log_click(db_conn, "notes/ghost.md", "ai",
                        query="q", session_id="web-1")
    r = db_conn.execute("SELECT * FROM recall_clicks").fetchone()
    assert r["recall_id"] is None
    assert r["via"] == "ai"
    assert r["session_id"] == "web-1"


# ── click_stats (spec 2026-11-13 §4.5) ─────────────────────────────────────

def test_click_stats_ctr_and_avg_rank(db_conn):
    now = time.time()
    # 5 ranked clicks: ranks 1,2,3,4,5 → CTR@1=0.2, @3=0.6, @5=1.0, avg=3.0
    for rank in (1, 2, 3, 4, 5):
        db_conn.execute(
            "INSERT INTO recall_clicks (ts, path, via, query, rank) "
            "VALUES (?, 'notes/a.md', 'search', 'q', ?)",
            (now, rank))
    db_conn.commit()

    stats = recall_db.click_stats(db_conn, since_ts=0.0)
    assert stats["ctr"] == {1: pytest.approx(0.2), 3: pytest.approx(0.6),
                            5: pytest.approx(1.0)}
    assert stats["avg_rank"] == pytest.approx(3.0)


def test_click_stats_ctr_ignores_unranked_and_window(db_conn):
    """Clicks without a rank are not 'attributed' (excluded from the CTR
    denominator); clicks outside the window are excluded entirely."""
    now = time.time()
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via, rank) "
        "VALUES (?, 'notes/a.md', 'search', 1)", (now,))
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via) "
        "VALUES (?, 'notes/b.md', 'preview')", (now,))  # no rank
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via, rank) "
        "VALUES (?, 'notes/c.md', 'search', 1)", (now - 100 * 86400,))  # out of window
    db_conn.commit()

    stats = recall_db.click_stats(db_conn, since_ts=now - 86400)
    assert stats["ctr"][1] == pytest.approx(1.0)  # only the in-window ranked click
    assert stats["avg_rank"] == pytest.approx(1.0)


def test_click_stats_doc_click_rate(db_conn):
    """Per-path clicks/hits in the window: a=2/4=0.5, b=1/0=None (no hits),
    c=0/3=0.0 (no clicks)."""
    now = time.time()
    for _ in range(2):
        db_conn.execute(
            "INSERT INTO recall_clicks (ts, path, via) VALUES (?, 'notes/a.md', 'search')",
            (now,))
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via) VALUES (?, 'notes/b.md', 'search')",
        (now,))
    for _ in range(4):
        db_conn.execute(
            "INSERT INTO recall_log (ts, source, query, path, score, recall, traffic) "
            "VALUES (?, 'web', 'q', 'notes/a.md', 0.8, 'relaxed', 'human')", (now,))
    for _ in range(3):
        db_conn.execute(
            "INSERT INTO recall_log (ts, source, query, path, score, recall, traffic) "
            "VALUES (?, 'web', 'q', 'notes/c.md', 0.8, 'relaxed', 'human')", (now,))
    db_conn.commit()

    rate = recall_db.click_stats(db_conn, since_ts=0.0)["doc_click_rate"]
    assert rate["notes/a.md"] == {"clicks": 2, "hits": 4,
                                  "rate": pytest.approx(0.5)}
    assert rate["notes/b.md"]["rate"] is None  # no hits in window
    assert rate["notes/c.md"] == {"clicks": 0, "hits": 3, "rate": pytest.approx(0.0)}


def test_click_stats_recall_miss(db_conn):
    """via=ai clicks: share of paths NOT in that session's recall_log path
    set (session_id column, spec §3 F3 / §5 — landed in the same batch)."""
    now = time.time()
    # session s1's search 'q1' recalled notes/a.md only
    db_conn.execute(
        "INSERT INTO recall_log (ts, source, query, path, score, recall, traffic, session_id) "
        "VALUES (?, 'agent', 'q1', 'notes/a.md', 0.8, 'relaxed', 'on_demand', 's1')",
        (now - 60,))
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via, query, session_id) "
        "VALUES (?, 'notes/a.md', 'ai', 'q1', 's1')", (now,))      # recalled → not a miss
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via, query, session_id) "
        "VALUES (?, 'notes/b.md', 'ai', 'q1', 's1')", (now,))      # not recalled → miss
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via) "
        "VALUES (?, 'notes/c.md', 'preview')", (now,))             # not via=ai → ignored
    db_conn.commit()

    stats = recall_db.click_stats(db_conn, since_ts=0.0)
    assert stats["recall_miss"] == pytest.approx(0.5)


def test_session_recall_paths_fallback_without_session_col(tmp_path):
    """Pre-migration DBs (no session_id column on recall_log): the session's
    recall set is approximated by the click's own query attribution."""
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE recall_log (id INTEGER PRIMARY KEY, ts REAL, source TEXT, "
        "query TEXT, path TEXT, score REAL, recall TEXT, traffic TEXT)")
    conn.execute(
        "INSERT INTO recall_log (ts, source, query, path, score, recall, traffic) "
        "VALUES (1, 'agent', 'q1', 'notes/a.md', 0.8, 'relaxed', 'on_demand')")
    conn.commit()

    assert recall_db._session_recall_paths(conn, "s1", "q1") == {"notes/a.md"}
    assert recall_db._session_recall_paths(conn, "s1", "q2") == set()
    assert recall_db._session_recall_paths(conn, "s1", None) == set()


def test_click_stats_empty_window(db_conn):
    stats = recall_db.click_stats(db_conn, since_ts=0.0)
    assert stats["ctr"] == {1: 0.0, 3: 0.0, 5: 0.0}
    assert stats["avg_rank"] is None
    assert stats["doc_click_rate"] == {}
    assert stats["recall_miss"] is None
    assert stats["co_click"] == []


def test_click_stats_co_click_pairs(db_conn):
    """§6.3-③：同会话/同 query 内点击 ≥2 文档的配对计数（cap 20）。

    组 1（session s1）：a+b 各点 2 次 → 配对 {a,b} ×1；
    组 2（query q2，无 session）：a+b+c → 3 个无序对各 ×1；
    组 1 与组 2 的 {a,b} 聚合 → ×2（top）。preview 点击（无 session 无
    query）不成组。只进读面——relatedness 表零写入（D14）。
    """
    now = time.time()
    for _ in range(2):
        db_conn.execute(
            "INSERT INTO recall_clicks (ts, path, via, session_id) "
            "VALUES (?, 'notes/a.md', 'ai', 's1')", (now,))
        db_conn.execute(
            "INSERT INTO recall_clicks (ts, path, via, session_id) "
            "VALUES (?, 'notes/b.md', 'ai', 's1')", (now,))
    for path in ("notes/a.md", "notes/b.md", "notes/c.md"):
        db_conn.execute(
            "INSERT INTO recall_clicks (ts, path, via, query) "
            "VALUES (?, ?, 'search', 'q2')", (now, path))
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via) "
        "VALUES (?, 'notes/z.md', 'preview')", (now,))  # 无归因 → 不成组
    db_conn.commit()

    co = recall_db.click_stats(db_conn, since_ts=0.0)["co_click"]
    assert co == [
        {"a": "notes/a.md", "b": "notes/b.md", "count": 2},
        {"a": "notes/a.md", "b": "notes/c.md", "count": 1},
        {"a": "notes/b.md", "b": "notes/c.md", "count": 1},
    ]


def test_click_stats_co_click_cap_and_window(db_conn):
    """cap 20：21 个不同配对 → 只留 top 20（count 相同按路径序确定）；
    窗口外的点击不进配对。"""
    now = time.time()
    paths = [f"notes/p{i:02d}.md" for i in range(21)]
    for i, path in enumerate(paths):
        db_conn.execute(
            "INSERT INTO recall_clicks (ts, path, via, query) "
            "VALUES (?, ?, 'search', ?)", (now, path, f"q{i}"))
        db_conn.execute(
            "INSERT INTO recall_clicks (ts, path, via, query) "
            "VALUES (?, 'notes/anchor.md', 'search', ?)", (now, f"q{i}"))
    # 窗口外：anchor + 一个文档，同 query qold
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via, query) "
        "VALUES (?, 'notes/anchor.md', 'search', 'qold')",
        (now - 100 * 86400,))
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via, query) "
        "VALUES (?, 'notes/old.md', 'search', 'qold')",
        (now - 100 * 86400,))
    db_conn.commit()

    co = recall_db.click_stats(db_conn, since_ts=now - 86400)["co_click"]
    assert len(co) == 20  # capped
    assert all(p["count"] == 1 for p in co)
    # 第 21 个配对（路径序最末）被 cap 丢弃
    assert not any(p["b"] == "notes/p20.md" for p in co)
    # 窗口外的 qold 配对不在
    assert not any(p["b"] == "notes/old.md" for p in co)


def test_clicks_do_not_affect_arming_scan(db_conn):
    """Regression (spec §4 验收 5): the recall_clicks table is telemetry —
    click rows must not count toward the arming signal (only zero-hit
    recall_queries rows and weak recall_log hits do)."""
    recall_db.log_query(db_conn, "web", "miss", "fuzzy", [])  # 1 arming row
    recall_db.log_click(db_conn, "notes/a.md", "search", query="q")
    recall_db.log_click(db_conn, "notes/b.md", "ai", session_id="s1")
    db_conn.commit()

    count, q_cursor, h_cursor = recall_db.scan_recall_arming(
        db_conn, query_since_id=0, hit_since_id=0)
    assert count == 1  # the failed query only — clicks contribute 0
    assert q_cursor > 0


# ── doc_traffic ────────────────────────────────────────────────────────────

def test_doc_traffic_decay_weights_and_sorting(db_conn):
    now = time.time()
    day, hl = 86400, 30.0
    # a.md: fresh hit (w≈1.0) + hit exactly one half-life old (w≈0.5) → 1.5
    _hit(db_conn, "notes/a.md", now, "human")
    _hit(db_conn, "notes/a.md", now - hl * day, "human")
    # b.md: fresh on_demand hit → 1.0
    _hit(db_conn, "notes/b.md", now, "on_demand")
    # c.md: hit two half-lives old → 0.25
    _hit(db_conn, "notes/c.md", now - 2 * hl * day, "synthetic")
    db_conn.commit()

    docs = recall_db.doc_traffic(db_conn, since_ts=0.0, half_life_days=hl)
    assert [d["path"] for d in docs] == ["notes/a.md", "notes/b.md", "notes/c.md"]
    a, b, c = docs
    assert a["counts"] == {"human": 2, "on_demand": 0, "synthetic": 0}
    assert a["weights"]["human"] == pytest.approx(1.5, abs=0.01)
    assert b["counts"]["on_demand"] == 1
    assert b["weights"]["on_demand"] == pytest.approx(1.0, abs=0.01)
    assert c["weights"]["synthetic"] == pytest.approx(0.25, abs=0.01)
    # weighted excludes synthetic: a=1.5, b=1.0, c=0.0 (synthetic-only)
    assert a["weighted"] == pytest.approx(1.5, abs=0.01)
    assert b["weighted"] == pytest.approx(1.0, abs=0.01)
    assert c["weighted"] == 0.0
    assert a["last_hit"] == pytest.approx(now, abs=2)


def test_doc_traffic_synthetic_only_ranks_last(db_conn):
    # Core regression of the weighted-excludes-synthetic fix: a fresh
    # synthetic hit (weighted 0.0) must rank BELOW an older human hit
    # (weighted > 0) — under the old all-class sum it would rank first.
    now = time.time()
    day, hl = 86400, 30.0
    _hit(db_conn, "notes/syn.md", now, "synthetic")            # fresh, w_syn≈1.0 → weighted 0.0
    _hit(db_conn, "notes/old.md", now - 25 * day, "human")    # 25d old → w≈0.54 > 0
    db_conn.commit()

    docs = recall_db.doc_traffic(db_conn, since_ts=0.0, half_life_days=hl)
    assert [d["path"] for d in docs] == ["notes/old.md", "notes/syn.md"]
    old, syn = docs
    assert old["weighted"] == pytest.approx(0.5 ** (25 / 30), abs=0.01)
    assert syn["weighted"] == 0.0
    assert syn["counts"]["synthetic"] == 1  # kept for sentinel visibility


def test_doc_traffic_since_filter(db_conn):
    now = time.time()
    _hit(db_conn, "notes/old.md", now - 100 * 86400, "human")
    db_conn.commit()
    assert recall_db.doc_traffic(db_conn, since_ts=now - 30 * 86400) == []
    docs = recall_db.doc_traffic(db_conn, since_ts=0.0)
    assert [d["path"] for d in docs] == ["notes/old.md"]


# ── failed_queries / count_low_failed ──────────────────────────────────────

def test_failed_queries_returns_only_zero_hit_rows(db_conn):
    now = time.time()
    recall_db.log_query(db_conn, "web", "found", "strict",
                        [{"path": "notes/a.md", "score": 0.9}])
    recall_db.log_query(db_conn, "agent", "missing", "near", [])
    db_conn.commit()

    failed = recall_db.failed_queries(db_conn, since_ts=0.0)
    assert [f["query"] for f in failed] == ["missing"]
    assert failed[0]["source"] == "agent"
    assert failed[0]["traffic"] == "on_demand"
    assert failed[0]["recall"] == "near"
    assert recall_db.failed_queries(db_conn, since_ts=now + 10) == []


def test_count_low_failed_cursor_and_filters(db_conn):
    now = time.time()
    # Batch 1 (before the cursor):
    recall_db.log_query(db_conn, "web", "old miss", "strict", [])
    _hit(db_conn, "notes/low.md", now - 2 * 86400, "human", score=0.1)
    db_conn.commit()
    cursor = max(
        db_conn.execute("SELECT max(id) FROM recall_log").fetchone()[0] or 0,
        db_conn.execute("SELECT max(id) FROM recall_queries").fetchone()[0] or 0,
    )
    # Batch 2 (after the cursor):
    recall_db.log_query(db_conn, "agent", "new miss", "strict", [])   # counts
    _hit(db_conn, "notes/low2.md", now, "on_demand", score=0.1)       # counts
    _hit(db_conn, "notes/high.md", now, "human", score=0.9)           # excluded: high score
    _hit(db_conn, "notes/syn.md", now, "synthetic", score=0.1)        # excluded: synthetic
    db_conn.commit()

    # since_id=0 counts both batches: 2 failed queries + 2 low non-synthetic hits.
    assert recall_db.count_low_failed(db_conn, since_id=0) == 4
    # Cursor semantics (id > since_id): only batch 2.
    assert recall_db.count_low_failed(db_conn, since_id=cursor) == 2


# ── /api/recall/stats endpoint ─────────────────────────────────────────────

def test_recall_stats_endpoint_shape_and_caps(app, db_conn, client):
    now = time.time()
    db_conn.executemany(
        "INSERT INTO recall_log (ts, source, query, path, score, recall, traffic) "
        "VALUES (?, 'web', 'q', ?, 0.8, 'strict', 'human')",
        [(now - i * 0.001, f"notes/d{i:03d}.md") for i in range(201)])
    for i in range(205):
        db_conn.execute(
            "INSERT INTO recall_queries (ts, source, traffic, query, recall, hits) "
            "VALUES (?, 'agent', 'on_demand', ?, 'strict', 0)",
            (now - i * 0.001, f"miss-{i:03d}"))
    db_conn.commit()

    resp = client.get("/api/recall/stats", params={"days": 30, "half_life": 30})
    assert resp.status_code == 200
    body = resp.json()
    assert body["window_days"] == 30
    assert body["half_life_days"] == 30
    assert len(body["docs"]) == 200  # capped
    d0 = body["docs"][0]
    assert set(d0) == {"path", "counts", "weights", "weighted", "last_hit"}
    assert d0["counts"]["human"] == 1
    assert body["failed_count"] == 205  # pre-cap total
    assert len(body["failed_queries"]) == 200  # capped
    assert body["failed_queries"][0]["query"] == "miss-000"  # ts DESC


def test_recall_stats_endpoint_content(app, db_conn, client):
    recall_db.log_query(db_conn, "web", "found", "strict",
                        [{"path": "notes/a.md", "score": 0.9}])
    recall_db.log_query(db_conn, "agent", "gone", "relaxed", [])

    resp = client.get("/api/recall/stats")
    assert resp.status_code == 200
    body = resp.json()
    assert body["docs"][0]["path"] == "notes/a.md"
    assert body["docs"][0]["counts"]["human"] == 1
    assert body["failed_count"] == 1
    assert body["failed_queries"][0]["query"] == "gone"
    assert body["failed_queries"][0]["traffic"] == "on_demand"


# ── search_docs logging ────────────────────────────────────────────────────

def test_search_docs_ledgers_on_demand(db_conn, vault_dir, monkeypatch):
    results = [{"path": "notes/a.md", "score": 0.8,
                "segments": [{"heading_path": "", "kind": "text",
                              "content": "x", "score": 0.8}]}]
    calls = _mock_rag_search(monkeypatch, results)

    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, write_source="agent", db_conn=db_conn)
    out = tool.call({"query": "hello"}, ctx)
    assert "<results" in out

    q = db_conn.execute("SELECT * FROM recall_queries").fetchone()
    assert q["source"] == "agent"
    assert q["traffic"] == "on_demand"
    assert q["recall"] == "strict"
    assert q["hits"] == 1
    row = db_conn.execute("SELECT * FROM recall_log").fetchone()
    assert row["traffic"] == "on_demand"
    assert row["path"] == "notes/a.md"
    assert calls == [{"query": "hello", "top_k": 5, "recall": "strict"}]


def test_search_docs_ledgers_synthetic_for_bg_alias(db_conn, vault_dir, monkeypatch):
    _mock_rag_search(monkeypatch, [
        {"path": "notes/a.md", "score": 0.8,
         "segments": [{"heading_path": "", "kind": "text", "content": "x", "score": 0.8}]},
    ])
    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, write_source="somealias", db_conn=db_conn)
    out = tool.call({"query": "hello"}, ctx)
    assert "<results" in out
    row = db_conn.execute("SELECT * FROM recall_log").fetchone()
    q = db_conn.execute("SELECT * FROM recall_queries").fetchone()
    assert row["traffic"] == "synthetic"
    assert q["source"] == "somealias"
    assert q["traffic"] == "synthetic"


def test_search_docs_zero_hit_ledgered_at_settled_tier(db_conn, vault_dir, monkeypatch):
    _mock_rag_search(monkeypatch, [])  # empty at every tier

    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, write_source="agent", db_conn=db_conn)
    out = tool.call({"query": "nope"}, ctx)
    assert out == SearchDocsTool.search_no_match("nope")

    q = db_conn.execute("SELECT * FROM recall_queries").fetchone()
    assert q["hits"] == 0
    assert q["recall"] == "relaxed"  # logged AFTER the escalation chain settles
    assert db_conn.execute("SELECT count(*) FROM recall_log").fetchone()[0] == 0


def test_search_docs_telemetry_failure_never_breaks_result(db_conn, vault_dir,
                                                           monkeypatch):
    _mock_rag_search(monkeypatch, [
        {"path": "notes/a.md", "score": 0.8,
         "segments": [{"heading_path": "", "kind": "text", "content": "x", "score": 0.8}]},
    ])

    def boom(*a, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(recall_db, "log_query", boom)

    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, write_source="agent", db_conn=db_conn)
    out = tool.call({"query": "hello"}, ctx)
    assert "<results" in out  # tool result unaffected


# ── mcp channel logging (P0 L5: the unified recall ledger) ────────────────

def test_mcp_search_ledgers_on_demand(db_conn, vault_dir, monkeypatch):
    """MCP search_docs: one recall_queries row (source='mcp') plus one
    recall_log row per hit; traffic=on_demand — agent-mediated,
    user-initiated recall from the external IDE (same demand class as the
    in-app agent, so it counts toward value judgment)."""
    from server.mcp_server import _mcp_search

    results = [{"path": "notes/a.md", "score": 0.8,
                "segments": [{"heading_path": "", "kind": "text",
                              "content": "x", "score": 0.8}]}]
    calls = _mock_rag_search(monkeypatch, results)

    out = _mcp_search(vault_dir, "hello")
    assert "<results" in out

    q = db_conn.execute("SELECT * FROM recall_queries").fetchone()
    assert q["source"] == "mcp"
    assert q["traffic"] == "on_demand"
    assert q["recall"] == "strict"
    assert q["hits"] == 1
    row = db_conn.execute("SELECT * FROM recall_log").fetchone()
    assert row["source"] == "mcp"
    assert row["traffic"] == "on_demand"
    assert row["path"] == "notes/a.md"
    assert calls == [{"query": "hello", "top_k": 5, "recall": "strict"}]


def test_mcp_search_zero_hit_ledgered(db_conn, vault_dir, monkeypatch):
    """A zero-hit MCP search is ledgered too (failed-recall signal)."""
    from server.mcp_server import _mcp_search

    _mock_rag_search(monkeypatch, [])

    out = _mcp_search(vault_dir, "nope")
    assert out == SearchDocsTool.search_no_match("nope")

    q = db_conn.execute("SELECT * FROM recall_queries").fetchone()
    assert q["source"] == "mcp"
    assert q["hits"] == 0
    assert db_conn.execute("SELECT count(*) FROM recall_log").fetchone()[0] == 0


def test_mcp_search_invalid_recall_tier_returns_hint(db_conn, vault_dir, monkeypatch):
    """事故回归 2026-11-28：agent 传 recall="loose"（不存在的档位）曾在
    segments_search 裸 raise ValueError，经 FastMCP 包成无上下文的
    "Error executing tool search_docs"，调用端 agent 无法自纠只能崩轮。
    MCP 面须与 agent 工具面同口径回提示串；搜索未执行 → 不记台账。"""
    from server.mcp_server import _mcp_search

    calls = _mock_rag_search(monkeypatch, [])

    out = _mcp_search(vault_dir, "分句", recall="loose")
    assert out == SearchDocsTool.invalid_recall_tier("loose")
    assert calls == []
    assert db_conn.execute("SELECT count(*) FROM recall_queries").fetchone()[0] == 0


def test_search_docs_agent_tool_invalid_recall_tier_returns_hint(db_conn, vault_dir,
                                                                 monkeypatch):
    """同口径钉：agent 工具面的非法档位提示串与 MCP 面共用同一构建源
    （invalid_recall_tier），且不调 rag_search、不记台账。"""
    tool = SearchDocsTool()
    ctx = ToolContext(vault_dir=vault_dir, write_source="agent", db_conn=db_conn)
    calls = _mock_rag_search(monkeypatch, [])

    out = tool.call({"query": "分句", "recall": "loose"}, ctx)
    assert out == SearchDocsTool.invalid_recall_tier("loose")
    assert calls == []
    assert db_conn.execute("SELECT count(*) FROM recall_queries").fetchone()[0] == 0


def test_mcp_search_telemetry_failure_never_breaks_response(db_conn, vault_dir,
                                                            monkeypatch):
    """The ledger write is fail-open: a failing recall write must not
    change the MCP search response."""
    from server.mcp_server import _mcp_search

    _mock_rag_search(monkeypatch, [
        {"path": "notes/a.md", "score": 0.8,
         "segments": [{"heading_path": "", "kind": "text", "content": "x", "score": 0.8}]},
    ])

    def boom(*a, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(recall_db, "log_query", boom)

    out = _mcp_search(vault_dir, "hello")
    assert "<results" in out  # MCP response unaffected


# ── recall_stats tool (v3 表形：原始统计按维度零判断——spec 2026-12-03 §4) ──

def _seed_query(conn, ts: float, source: str, query: str, hits: int,
                recall: str = "relaxed") -> None:
    """Seed one recall_queries row with a controlled timestamp."""
    traffic = {"web": "human", "agent": "on_demand"}.get(source, "synthetic")
    conn.execute(
        "INSERT INTO recall_queries (ts, source, traffic, query, recall, hits) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (ts, source, traffic, query, recall, hits))


def _seed_file_row(conn, path: str, mtime: float) -> None:
    """Seed one files-table row (an exposure-ledger universe member)."""
    conn.execute(
        "INSERT OR REPLACE INTO files (path, hash, mtime) VALUES (?, ?, ?)",
        (path, "0" * 64, mtime))


def test_recall_stats_tool_v3_blocks(db_conn, vault_dir):
    """v3 表形逐块钉（spec §4）：三块 + 默认 rollup + defs 随行。

    种子：本窗 web 8 查询（5 零命中）/ agent 2（0 零命中），上窗 web 1（1 零
    命中）；「部署记录」爬梯 strict 失败×2 → fuzzy 成功×1 → strict 失败×1；
    曝光账 never 1 篇 + 全史曝光 1 篇（命中在窗外——全史口径钉）；rollup
    notes 2/1。负向：无比率符号/箭头/阈值措辞。
    """
    now = time.time()
    day = 86400
    for i in range(4):
        _seed_query(db_conn, now - i, "web", f"web-q{i}", 0 if i < 2 else 1)
    for i in range(2):
        _seed_query(db_conn, now - i, "agent", f"agent-q{i}", 1)
    _seed_query(db_conn, now - 31 * day, "web", "old-q", 0)  # 上一窗
    for ts, hits, tier in ((now - 4, 0, "strict"), (now - 3, 0, "strict"),
                           (now - 2, 3, "fuzzy"), (now - 1, 0, "strict")):
        _seed_query(db_conn, ts, "web", "部署记录", hits, recall=tier)
    _seed_file_row(db_conn, "notes/never.md", now - 90 * day)
    _seed_file_row(db_conn, "notes/old.md", now - 80 * day)
    _hit(db_conn, "notes/old.md", now - 60 * day, "human")  # 窗外全史曝光
    db_conn.commit()

    tool = RecallStatsTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({}, ctx)

    # 块一：窗口原始计数（本窗/上窗并排原始数，无 delta 无箭头无比率）
    assert "== Window 30d (vs prev 30d) ==" in out
    q_line = next(ln for ln in out.splitlines() if ln.startswith("queries:"))
    z_line = next(ln for ln in out.splitlines() if ln.startswith("zero-hit:"))
    assert "web 8, agent 2" in q_line and "prev: web 1, agent 0" in q_line
    assert "web 5, agent 0" in z_line and "prev: web 1, agent 0" in z_line
    # 块二：失败查询（规模事实段头 + 来源分布 + 轨迹 + 最近 ts）
    assert "== Failed queries (共 3 个，列 top 3 by repeats) ==" in out
    assert '3× "部署记录"' in out
    assert "web×3, 轨迹 strict×2→fuzzy(中)→strict" in out  # count=1 省 ×1
    assert "最近 " in out
    # 块三：曝光账（全史口径段头；never 置顶；窗外命中仍计入）
    assert ("== Exposure ledger (全史口径; oldest non-synthetic exposure "
            "first; never 共 1 篇，列 2 篇) ==") in out
    assert out.index("notes/never.md") < out.index("notes/old.md")
    assert "last never" in out
    assert "h1 od0 syn0" in out
    # 块四：目录 rollup（默认开）
    assert "== Dir rollup (共 1 个目录; 30d 内零曝光 / 全史从未曝光) ==" in out
    assert "notes: 2 / 1" in out
    # defs 口径注记随行（§3-6 定义随行）
    assert "h=human(web检索)" in out and "od=on_demand(agent任务检索)" in out
    assert "syn=synthetic(后台角色)" in out
    assert "clicks 仅含 web" in out
    assert "曝光账为全史口径" in out
    assert "轨迹=同查询全部执行行的终档序列" in out
    # 负向钉（§4.2 退役清单）：无比率符号、无解读箭头、无阈值/半衰期措辞
    assert "%" not in out
    assert "→ suspected" not in out and "→ task gap" not in out
    # 空态标记只随空宇宙出现——非空输出不得携带（防标记泄漏）
    assert "(空结果" not in out
    # last_meta.exposed 契约（AIChatPanel.js）：{"count": 曝光数}
    assert ctx.last_meta == {"count": 1}


def test_recall_stats_tool_v3_rollup_toggle_off(db_conn, vault_dir):
    """rollup=0 → rollup 块整体缺席，其余块不受牵连。"""
    now = time.time()
    _seed_query(db_conn, now, "web", "q1", 0)
    _seed_file_row(db_conn, "notes/a.md", now - 100 * 86400)
    db_conn.commit()

    tool = RecallStatsTool()
    out_on = tool.call({}, ToolContext(vault_dir=vault_dir, db_conn=db_conn))
    out_off = tool.call({"rollup": 0},
                        ToolContext(vault_dir=vault_dir, db_conn=db_conn))
    assert "Dir rollup" in out_on
    assert "Dir rollup" not in out_off
    assert "== Window 30d (vs prev 30d) ==" in out_off
    assert "== Exposure ledger" in out_off


def test_recall_stats_tool_v3_rollup_root_label(db_conn, vault_dir):
    """rollup 的 dir="" 桶（vault 根文件）渲染人类可读标签「(根目录)」。"""
    now = time.time()
    _seed_query(db_conn, now, "web", "q", 0)
    _seed_file_row(db_conn, "root.md", now - 100 * 86400)
    db_conn.commit()

    out = RecallStatsTool().call(
        {}, ToolContext(vault_dir=vault_dir, db_conn=db_conn))
    assert "(根目录): 1 / 1" in out


def test_recall_stats_tool_v3_failed_scale_and_cap(db_conn, vault_dir):
    """规模事实随行（§3-7 减震器）：共 23 个，列 top 10；第 11 名出局
    （并列 1 次组按最近 ts 降序取头部）。"""
    now = time.time()
    for i in range(23):
        _seed_query(db_conn, now - i, "web", f"miss-{i:02d}", 0)
    db_conn.commit()

    out = RecallStatsTool().call(
        {}, ToolContext(vault_dir=vault_dir, db_conn=db_conn))
    assert "== Failed queries (共 23 个，列 top 10 by repeats) ==" in out
    census = out.split("by repeats) ==")[1].split("==")[0]
    assert census.count('× "') == 10
    assert '1× "miss-09"' in out
    assert '1× "miss-10"' not in out


def test_recall_stats_tool_v3_ledger_truncation(db_conn, vault_dir):
    """曝光账 limit 截断处 (+K more)；段头「列 M 篇」= 实列行数、never 总数
    恒为全宇宙口径。"""
    now = time.time()
    _seed_query(db_conn, now, "web", "q", 0)
    for i in range(25):
        _seed_file_row(db_conn, f"notes/n{i:02d}.md", now - (100 + i) * 86400)
    db_conn.commit()

    out = RecallStatsTool().call(
        {"docs_limit": 20}, ToolContext(vault_dir=vault_dir, db_conn=db_conn))
    assert "never 共 25 篇，列 20 篇" in out
    assert "(+5 more)" in out


def test_recall_stats_tool_v3_retired_signals_absent(db_conn, vault_dir):
    """§4.2 退役清单逐项钉：种满曾触发旧信号的数据（11 hits 0 clicks、
    human_w≥3、leakage、趋势基线），v3 输出一字不吐旧信号词汇。"""
    now = time.time()
    _seed_query(db_conn, now, "web", "q", 1)
    for i in range(11):
        _hit(db_conn, "notes/a.md", now - i, "on_demand")   # 旧 not-consumed
    for i in range(4):
        _hit(db_conn, "notes/spec.md", now - i, "human")    # 旧 task-gap
    db_conn.execute(
        "INSERT INTO recall_log (ts, source, query, path, score, recall, "
        "traffic, session_id) VALUES (?, 'agent', 'q1', 'notes/a.md', 0.8, "
        "'relaxed', 'on_demand', 's1')", (now - 60,))
    db_conn.execute(
        "INSERT INTO recall_clicks (ts, path, via, query, session_id) "
        "VALUES (?, 'notes/leak.md', 'ai', 'q1', 's1')", (now,))  # 旧 leakage
    for i in range(10):  # 上一窗趋势基线（旧 delta 原料）
        _seed_query(db_conn, now - 31 * 86400 - i, "web", f"old-{i}", 0)
    db_conn.commit()

    out = RecallStatsTool().call(
        {}, ToolContext(vault_dir=vault_dir, db_conn=db_conn))
    for retired in ("%", "→ suspected", "→ task gap", "not-consumed",
                    "task-gap", "demand-coverage", "low-score", "CTR",
                    "consumed", "half_life", "Document signals",
                    "Session signals", "leakage", "↑", "↓", "→ flat"):
        assert retired not in out


def test_recall_stats_tool_v3_empty_universe_explicit_marker(db_conn, vault_dir):
    """空结果歧义修复（2026-12-21）：宇宙被 mtime 窗过滤清空时，曝光账与
    Dir rollup 不再静默丢块——输出显式空态标记（「评估了但结果为空」），
    与 no_data（窗内无查询且零曝光）是两种状态，不混用。

    种子复刻 bug 现场：全部文件 mtime 落在 30d 窗内（冷候选过滤器全排除，
    宇宙=∅）+ 窗内有查询（no_data 不触发）。fixture 的 notes/test.md
    mtime=now 本就被窗滤除，再补两篇显式钉「窗内被修改」意图。
    """
    now = time.time()
    _seed_query(db_conn, now, "web", "q1", 0)
    _seed_file_row(db_conn, "notes/recent-a.md", now - 1 * 86400)
    _seed_file_row(db_conn, "notes/recent-b.md", now - 2 * 86400)
    db_conn.commit()

    out = RecallStatsTool().call(
        {}, ToolContext(vault_dir=vault_dir, db_conn=db_conn))

    # 非 no_data 兜底（两种状态不混用）
    assert out != RecallStatsTool.no_data()
    assert "No recall data in window" not in out
    # 窗口块照常渲染
    assert "== Window 30d (vs prev 30d) ==" in out
    # 曝光账块在场 + 显式空态标记（而非静默消失）
    assert "== Exposure ledger (全史口径) ==" in out
    assert "(空结果：评估后 0 篇合格文档，非缺数据)" in out
    # Dir rollup 块在场（rollup 默认开）+ 显式空态标记
    assert "== Dir rollup ==" in out
    assert "(空结果：评估后 0 个目录，非缺数据)" in out
    # 宇宙确为空：无文档行泄漏
    assert "notes/recent-a.md" not in out and "notes/recent-b.md" not in out
    # defs 口径行照常随行（块结构完整）
    assert "h=human(web检索)" in out


def test_recall_stats_tool_v3_empty_universe_rollup_off(db_conn, vault_dir):
    """rollup=false + 空宇宙：ledger 空态标记照出（与 rollup 参数无关）；
    Dir rollup 块整体缺席（rollup=false 不返回该块属设计，非缺陷）。"""
    now = time.time()
    _seed_query(db_conn, now, "web", "q1", 0)
    _seed_file_row(db_conn, "notes/recent-a.md", now - 1 * 86400)
    db_conn.commit()

    out = RecallStatsTool().call(
        {"rollup": 0}, ToolContext(vault_dir=vault_dir, db_conn=db_conn))
    assert "== Exposure ledger (全史口径) ==" in out
    assert "(空结果：评估后 0 篇合格文档，非缺数据)" in out
    assert "Dir rollup" not in out


def test_recall_stats_tool_empty_window(db_conn, vault_dir):
    tool = RecallStatsTool()
    out = tool.call({}, ToolContext(vault_dir=vault_dir, db_conn=db_conn))
    assert out == RecallStatsTool.no_data()


def test_recall_stats_tool_no_db(tmp_path):
    tool = RecallStatsTool()
    out = tool.call({}, ToolContext(vault_dir=tmp_path))
    assert out == "Error: database not available"


def test_recall_stats_tool_v3_args_defaults(db_conn):
    """v3 args 形（默认窗 30d 沿 2026-12-02 用户裁决）：half_life_days 退役。"""
    from server.agent.tools.recall_feedback_stats import RecallFeedbackStatsArgs
    from server.agent.tools.recall_stats import RecallStatsArgs

    args = RecallStatsArgs()
    assert (args.days, args.failed_limit, args.docs_limit, args.rollup) \
        == (30, 10, 20, True)
    assert not hasattr(args, "half_life_days")
    assert RecallFeedbackStatsArgs().days == 30


# ── /api/recall/stats 冻结面（v3 换血前后键集合快照钉——spec §4.3/§8-5）────

def test_recall_stats_endpoint_frozen_keyset(app, db_conn, client):
    """人面深钻端点形态冻结：JSON 键集合快照（含 docs 条目与 failed_queries
    条目键集合）。工具读面换血不得触碰此面。"""
    now = time.time()
    _hit(db_conn, "notes/a.md", now, "human")
    _seed_query(db_conn, now, "agent", "gone", 0)
    db_conn.commit()

    body = client.get("/api/recall/stats").json()
    assert set(body) == {"window_days", "half_life_days", "docs",
                         "failed_queries", "failed_count"}
    assert set(body["docs"][0]) == {"path", "counts", "weights", "weighted",
                                    "last_hit"}
    assert set(body["failed_queries"][0]) == {"ts", "source", "traffic",
                                              "query", "recall"}


# ── recall_feedback_stats tool（D23 新工具：回答质量单职责）────────────────

def _seed_feedback(conn, ts: float, session_id: str, message_id: str,
                   verdict: str, citations: list, click_paths=None) -> None:
    import json as _json

    conn.execute(
        "INSERT INTO recall_feedback (ts, session_id, message_id, verdict, "
        "citations, click_paths) VALUES (?, ?, ?, ?, ?, ?)",
        (ts, session_id, message_id, verdict, _json.dumps(citations),
         _json.dumps(click_paths) if click_paths is not None else None))


def test_recall_feedback_stats_formulas(db_conn, vault_dir):
    """验收 3：三比率与手算一致。

    3 行反馈：useful 2 / not_useful 1 → useful 67% (2/3)；
    引用 10 个（3+3+4）：grounded 7 → 70% (7/10)；cited-clicked 4 → 40% (4/10)；
    ungrounded 信号列出正确文档（b.md ×2, c.md ×1，count desc）。
    """
    from server.agent.tools.recall_feedback_stats import RecallFeedbackStatsTool

    now = time.time()
    _seed_feedback(db_conn, now, "s1", "m1", "useful", [
        {"path": "notes/a.md", "exists": "ok", "grounded": "in_evidence"},
        {"path": "notes/b.md", "exists": "ok", "grounded": "ungrounded"},
        {"path": "notes/c.md", "exists": "ok", "grounded": "ungrounded"},
    ], click_paths=["notes/a.md", "notes/b.md"])
    _seed_feedback(db_conn, now - 1, "s1", "m2", "useful", [
        {"path": "notes/a.md", "exists": "ok", "grounded": "in_evidence"},
        {"path": "notes/b.md", "exists": "ok", "grounded": "ungrounded"},
        {"path": "notes/d.md", "exists": "missing", "grounded": "in_evidence"},
    ], click_paths=["notes/a.md", "notes/d.md"])
    _seed_feedback(db_conn, now - 2, "s2", "m3", "not_useful", [
        {"path": "notes/e.md", "exists": "ok", "grounded": "in_evidence"},
        {"path": "notes/f.md", "exists": "ok", "grounded": "in_evidence"},
        {"path": "notes/g.md", "exists": "ok", "grounded": "in_evidence"},
        {"path": "notes/h.md", "exists": "ok", "grounded": "in_evidence"},
    ])
    db_conn.commit()

    tool = RecallFeedbackStatsTool()
    out = tool.call({"days": 30}, ToolContext(vault_dir=vault_dir, db_conn=db_conn))

    assert "Answer quality (30d)" in out
    assert ("useful 67% (2/3) | grounded 70% (7/10) "
            "| cited-clicked 40% (4/10)") in out
    assert "Signals (threshold-exceeded only):" in out
    assert ("- ungrounded citations: notes/b.md cited 2x, "
            "never read in session") in out
    assert ("- ungrounded citations: notes/c.md cited 1x, "
            "never read in session") in out
    # 顺序：count desc（b.md 2x 在 c.md 1x 之前）
    assert out.index("notes/b.md cited 2x") < out.index("notes/c.md cited 1x")


def test_recall_feedback_stats_empty_window(db_conn, vault_dir):
    from server.agent.tools.recall_feedback_stats import RecallFeedbackStatsTool

    tool = RecallFeedbackStatsTool()
    out = tool.call({}, ToolContext(vault_dir=vault_dir, db_conn=db_conn))
    assert out == RecallFeedbackStatsTool.no_data()


def test_recall_feedback_stats_no_db(tmp_path):
    from server.agent.tools.recall_feedback_stats import RecallFeedbackStatsTool

    tool = RecallFeedbackStatsTool()
    out = tool.call({}, ToolContext(vault_dir=tmp_path))
    assert out == "Error: database not available"


# ── config: tools whitelist parsing ────────────────────────────────────────

def _bg_config_file(tmp_path: Path, tools_block: str = "") -> Path:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("p", encoding="utf-8")
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "background_agents:\n"
        "  - alias: test\n"
        "    cron: '0 3 * * *'\n"
        "    target_dir: notes\n"
        "    prompt: prompt.md\n"
        "    model:\n"
        "      model_id: m\n"
        f"{tools_block}",
        encoding="utf-8",
    )
    return cfg_file


def test_config_tools_absent_llm_role_rejected(tmp_path):
    """v2 legal layer supersedes the old fail-open default: an LLM role
    without an explicit tools whitelist is a start-time error (Q7); the
    executor role is exempt (no LLM tool surface) and keeps tools=None."""
    from server.config import load_background_agents

    cfg_file = _bg_config_file(tmp_path)
    with pytest.raises(ValueError, match="tools is required"):
        load_background_agents(str(cfg_file), tmp_path)
    cfg_file = _bg_config_file(tmp_path, "    is_executor: true\n")
    agents = load_background_agents(str(cfg_file), tmp_path)
    assert len(agents) == 1
    assert agents[0].tools is None


def test_config_tools_valid_names(tmp_path):
    from server.config import load_background_agents

    cfg_file = _bg_config_file(tmp_path, "    tools:\n      - read_doc\n      - search_docs\n")
    agents = load_background_agents(str(cfg_file), tmp_path)
    assert agents[0].tools == ("read_doc", "search_docs")


def test_config_tools_unknown_name_raises(tmp_path):
    from server.config import load_background_agents
    from server.agent.tools import validate_tool_whitelists

    # card 13: membership is the registry owner's rule — load stores raw,
    # the assembly-point validator raises (startup fail-fast preserved).
    cfg_file = _bg_config_file(tmp_path, "    tools:\n      - nope_tool\n")
    agents = load_background_agents(str(cfg_file), tmp_path)
    with pytest.raises(ValueError, match="unknown tool name"):
        validate_tool_whitelists(bg_agents=agents)


def test_config_tools_empty_list_raises(tmp_path):
    from server.config import load_background_agents

    cfg_file = _bg_config_file(tmp_path, "    tools: []\n")
    with pytest.raises(ValueError, match="non-empty"):
        load_background_agents(str(cfg_file), tmp_path)


# ── runner: tool whitelist filtering ───────────────────────────────────────

def _runner_cfg(tmp_path: Path, tools=None):
    from server.agent.spec import ModelConfig
    from server.config import BackgroundAgentConfig

    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    target = (vault / "notes").resolve()
    prompt = tmp_path / "prompt.md"
    prompt.write_text("p", encoding="utf-8")
    return BackgroundAgentConfig(
        name="t", alias="t", enabled=True, cron="0 3 * * *",
        target_dir=target, prompt=prompt.resolve(),
        report_dir=(target / ".reports" / "t").resolve(),
        max_rounds=2, timeout_s=10,
        model=ModelConfig(model_id="m"),
        tools=tools,
    )


class _FakeRuntime(Runtime):
    """Scripted no-op stream; records the agent for spec inspection."""

    def __init__(self):
        self.agent = None

    async def run(self, agent) -> AsyncIterator[Event]:
        self.agent = agent
        yield Event("round", {"n": 1})
        yield Event("done", {"reason": "final"})


def test_filter_tools_helper():
    tools = filter_tools(("read_doc", "search_docs"))
    assert [t.name for t in tools] == ["read_doc", "search_docs"]
    assert filter_tools(("nope",)) == []


def test_runner_whitelist_applied_to_spec(tmp_path):
    cfg = _runner_cfg(tmp_path, tools=("read_doc", "search_docs"))
    rt = _FakeRuntime()

    async def go():
        return await run_once(cfg, tmp_path / "vault", runtime_cls=lambda: rt)

    asyncio.run(go())
    assert [t.name for t in rt.agent.spec.tools] == ["read_doc", "search_docs"]


def test_runner_no_whitelist_uses_full_registry(tmp_path):
    cfg = _runner_cfg(tmp_path)
    rt = _FakeRuntime()

    async def go():
        return await run_once(cfg, tmp_path / "vault", runtime_cls=lambda: rt)

    asyncio.run(go())
    names = [t.name for t in rt.agent.spec.tools]
    # 19 = full registry (20) minus delete_doc (bgagent channel
    # hard-removal, spec §3.2/D3: the registry, not the config whitelist,
    # is the mechanism). 2026-11-26: propose 分型拆分 registry 16→20.
    assert len(names) == 19
    assert "delete_doc" not in names


def test_runner_unmatched_whitelist_raises(tmp_path):
    cfg = _runner_cfg(tmp_path, tools=("nope_tool",))

    async def go():
        await run_once(cfg, tmp_path / "vault", runtime_cls=lambda: _FakeRuntime())

    with pytest.raises(ValueError, match="matched no registered tools"):
        asyncio.run(go())


# ── v3 read-face sinks（db 层：窗口按源计数 + 失败查询聚组，轨迹含成功行）──

def test_v3_window_counts_by_source(db_conn):
    """web 4 行（2 零命中）+ agent 2 行（0 零命中）→ 按源 q/f 计数；
    窗外行（含恰在 since 边界）不计，恰在 until 边界计入——
    窗口口径 (since, until]。"""
    now = time.time()
    for i in range(4):
        _seed_query(db_conn, now - i, "web", f"w{i}", 0 if i < 2 else 1)
    for i in range(2):
        _seed_query(db_conn, now - i, "agent", f"a{i}", 1)
    _seed_query(db_conn, now - 1000, "web", "old", 0)      # 窗外 → 排除
    _seed_query(db_conn, now - 100, "web", "edge-lo", 0)   # 恰在 since → 排除
    _seed_query(db_conn, now + 10, "web", "edge-hi", 0)    # 恰在 until → 计入
    db_conn.commit()

    out = recall_db.v3_window_counts(db_conn, now - 100, now + 10)
    assert out == {"web": {"q": 5, "f": 3}, "agent": {"q": 2, "f": 0}}


def test_v3_failed_groups_trajectory_includes_success(db_conn):
    """"部署记录"：strict 失败×2 → fuzzy 成功×1 → strict 失败×1。
    轨迹取窗内同归一化 query 的全部执行行（含 hits>0 成功行）ts 升序、
    连续同 (tier, hit) 折叠；fails 只数零命中行；
    last_fail_ts = 最后一条零命中行 ts。"""
    now = time.time()
    _seed_query(db_conn, now - 4, "web", "部署记录", 0, recall="strict")
    _seed_query(db_conn, now - 3, "web", "部署记录", 0, recall="strict")
    _seed_query(db_conn, now - 2, "web", "部署记录", 3, recall="fuzzy")
    _seed_query(db_conn, now - 1, "web", "部署记录", 0, recall="strict")
    _seed_query(db_conn, now - 2, "web", "无关查询", 0, recall="strict")  # 他组噪声
    db_conn.commit()

    out = recall_db.v3_failed_groups(db_conn, now - 100, now + 10, 5)
    assert out["total"] == 2  # 两组都计，轨迹只属各自组
    g = next(g for g in out["groups"] if g["query"] == "部署记录")
    assert g["fails"] == 3  # 只数零命中行（成功行不计）
    assert g["sources"] == {"web": 3}
    assert g["trajectory"] == [
        ("strict", 2, False), ("fuzzy", 1, True), ("strict", 1, False)]
    assert g["last_fail_ts"] == now - 1


def test_v3_failed_groups_total_and_order(db_conn):
    """3 组（fails 4/2/2，并列组 last_fail_ts 新者在前），limit=2：
    total 恒为全组数，groups 收 fails=4 组与 ts 较新的 fails=2 组；
    归一化口径 = strip().lower()（"Alpha"/" beta " 各并入一组，归一键仅
    内部作分组）；query 字段回末次零命中行的**原文**（控制器裁定 2026-12-03：
    喂 LLM 面回原文，归一化键不出 db 层）。"""
    now = time.time()
    for i in range(4):  # 组 alpha：4 次零命中，大小写混合归一同组
        _seed_query(db_conn, now - 10 + i, "web", "Alpha", 0)
    for i in range(2):  # 组 beta：2 次零命中，末次较新（now-4）
        _seed_query(db_conn, now - 5 + i, "agent", " beta ", 0)
    for i in range(2):  # 组 gamma：2 次零命中，末次较旧（now-19）
        _seed_query(db_conn, now - 20 + i, "web", "gamma", 0)
    db_conn.commit()

    out = recall_db.v3_failed_groups(db_conn, now - 100, now + 10, 2)
    assert out["total"] == 3  # 落选组仍计 total
    # query = 末次零命中行原文（"Alpha" 非归一化 "alpha"；" beta " 保空白）
    assert [g["query"] for g in out["groups"]] == ["Alpha", " beta "]
    assert out["groups"][0]["fails"] == 4
    assert out["groups"][1]["fails"] == 2
    assert out["groups"][1]["sources"] == {"agent": 2}
