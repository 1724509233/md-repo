"""Unit tests for the in-process event bus (server/core/events.py).

Repo convention: no pytest-asyncio mode — async scenarios run via
asyncio.run() inside sync tests (same pattern as tests/test_trigger.py).
Each scenario constructs the Bus inside its own loop and clears the
module singleton afterwards.
"""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest

from server.core import events
from server.bgagent.scheduler import self_exclusion
from server.config import BackgroundAgentConfig
from server.vault.db import recall as recall_db


def _cfg(tmp_path: Path, vault_dir: Path, alias: str = "cons") -> BackgroundAgentConfig:
    """Same shape as tests/test_trigger.py::_cfg_trigger."""
    from server.agent.spec import ModelConfig

    prompt = tmp_path / f"{alias}.md"
    prompt.write_text("p", encoding="utf-8")
    return BackgroundAgentConfig(
        name=alias, alias=alias, enabled=True, cron="0 2 * * *",
        target_dir=(vault_dir / "suggestions").resolve(), prompt=prompt.resolve(),
        report_dir=(vault_dir / ".reports" / alias).resolve(),
        max_rounds=5, timeout_s=10, model=ModelConfig(model_id="m"),
        trigger={"events": ["create"], "arm_count": 3, "min_interval_h": 0.0},
        budget_runs_per_day=10,
    )


# ── bus core ──────────────────────────────────────────────────────────────

def test_same_thread_publish_delivers():
    async def go():
        b = events.Bus()
        events.set_bus(b)
        try:
            q = b.subscribe("change")
            events.publish("change", {"op": "create", "source": "web"})
            assert q.get_nowait() == {"op": "create", "source": "web"}
        finally:
            events.set_bus(None)
    asyncio.run(go())


def test_cross_thread_publish_delivers():
    async def go():
        b = events.Bus()
        events.set_bus(b)
        try:
            q = b.subscribe("change")
            done = threading.Event()

            def worker():
                events.publish("change", {"op": "update", "source": "web"})
                done.set()

            t = threading.Thread(target=worker)
            t.start()
            t.join()
            await asyncio.sleep(0.05)  # let call_soon_threadsafe callbacks run
            ev = q.get_nowait()
            assert ev["op"] == "update"
            assert ev["source"] == "web"
        finally:
            events.set_bus(None)
    asyncio.run(go())


def test_publish_no_bus_is_noop():
    events.set_bus(None)
    events.publish("change", {})  # must not raise


def test_publish_never_raises_stale_bus():
    """A Bus bound to a dead loop must swallow everything (spec B1)."""
    async def make():
        b = events.Bus()
        b.subscribe("change")  # queue bound to this soon-dead loop
        return b
    b = asyncio.run(make())
    events.set_bus(b)
    try:
        events.publish("change", {"op": "create"})  # same (test) thread → put_nowait
        t = threading.Thread(
            target=lambda: events.publish("change", {"op": "create"}))
        t.start()
        t.join()  # cross-thread → call_soon_threadsafe on closed loop → swallowed
    finally:
        events.set_bus(None)


def test_fanout_and_topic_isolation():
    async def go():
        b = events.Bus()
        events.set_bus(b)
        try:
            q1 = b.subscribe("change")
            q2 = b.subscribe("change")
            q3 = b.subscribe("proposal")
            events.publish("change", {"op": "create", "source": "web"})
            assert q1.get_nowait()["source"] == "web"
            assert q2.get_nowait()["source"] == "web"
            assert q3.empty()
        finally:
            events.set_bus(None)
    asyncio.run(go())


def test_wake_wait_event_and_timeout():
    async def go():
        b = events.Bus()
        events.set_bus(b)
        try:
            q = b.subscribe("proposal")
            t0 = time.monotonic()
            task = asyncio.create_task(events.wake_wait(q, timeout=30))
            await asyncio.sleep(0.1)
            events.publish("proposal", {"status": "adopted"})
            await asyncio.wait_for(task, timeout=2)  # woke on event, not 30s
            assert time.monotonic() - t0 < 2

            t1 = time.monotonic()
            await events.wake_wait(q, timeout=0.2)  # empty → timeout path, silent
            assert 0.15 <= time.monotonic() - t1 < 1.5
        finally:
            events.set_bus(None)
    asyncio.run(go())


def test_wake_wait_cancel_propagates():
    async def go():
        b = events.Bus()
        events.set_bus(b)
        try:
            q = b.subscribe("proposal")
            task = asyncio.create_task(events.wake_wait(q, timeout=30))
            await asyncio.sleep(0.1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            events.set_bus(None)
    asyncio.run(go())


# ── publisher-side early drop (differential vs the scan-side authority) ────

def test_change_filter_differential(tmp_path, vault_dir):
    """A source dropped by the publisher filter is excluded by EVERY agent's
    real scan-side exclusion set — and vice versa (spec §4a)."""
    cfg = _cfg(tmp_path, vault_dir)
    all_aliases = {"cons", "cons2"}
    excluded = {"executor", "agent"} | all_aliases
    pred = lambda p: p.get("source") not in excluded
    real = self_exclusion(all_aliases)
    for source in ["executor", "agent", "cons", "cons2", "web", "reconcile",
                    "system", "human", "unknown", "client-mac"]:
        drops = not pred({"source": source})
        in_real = source in real
        assert drops == in_real, (source, drops, in_real)


def test_recall_filter_differential(db_conn, vault_dir, tmp_path):
    """Rows matching the drop condition (synthetic AND hits>0) contribute
    zero to the REAL scan_recall_arming count; everything the publisher
    still emits contributes (spec §4a)."""
    q0 = db_conn.execute("SELECT COALESCE(MAX(id), 0) FROM recall_queries").fetchone()[0]
    h0 = db_conn.execute("SELECT COALESCE(MAX(id), 0) FROM recall_log").fetchone()[0]
    pred = lambda p: not (p.get("traffic") == "synthetic" and p.get("hits", 0) > 0)

    # synthetic + hits>0 → publisher drops → must contribute 0
    recall_db.log_query(db_conn, "cons", "q with hits", "tier0",
                        [{"path": "notes/test.md", "score": 0.9}])
    recall_db.log_query(db_conn, "cons", "q with hits2", "tier0",
                        [{"path": "notes/test.md", "score": 0.5}])
    for p in ({"traffic": "synthetic", "hits": 1}, {"traffic": "synthetic", "hits": 1}):
        assert not pred(p)
    cnt, _, _ = recall_db.scan_recall_arming(db_conn, q0, h0)
    assert cnt == 0

    # zero-hit synthetic → publisher ALWAYS emits → counts
    recall_db.log_query(db_conn, "cons", "zero hit", "tier0", [])
    assert pred({"traffic": "synthetic", "hits": 0})
    cnt2, _, _ = recall_db.scan_recall_arming(db_conn, q0, h0)
    assert cnt2 == 1

    # low-score human hit → publisher emits → counts
    recall_db.log_query(db_conn, "web", "low score", "tier0",
                        [{"path": "notes/test.md", "score": 0.1}])
    assert pred({"traffic": "human", "hits": 1})
    cnt3, _, _ = recall_db.scan_recall_arming(db_conn, q0, h0)
    assert cnt3 == 2


def test_set_filter_mechanism():
    """set_filter gates fan-out; None clears; unfiltered topics untouched."""
    async def go():
        b = events.Bus()
        events.set_bus(b)
        try:
            q = b.subscribe("change")
            b.set_filter("change", lambda p: p.get("source") != "drop-me")
            events.publish("change", {"source": "drop-me"})
            events.publish("change", {"source": "keep"})
            assert q.get_nowait()["source"] == "keep"
            assert q.empty()
            b.set_filter("change", None)
            events.publish("change", {"source": "drop-me"})
            assert q.get_nowait()["source"] == "drop-me"
        finally:
            events.set_bus(None)
    asyncio.run(go())


# ── publish-point wiring smoke ─────────────────────────────────────────────

def test_apply_change_publishes_change(db_conn, vault_dir):
    """apply_change publishes {op, source, path} with the normalized op."""
    rec = []

    class _Rec:
        def publish(self, topic, payload):
            rec.append((topic, payload))

    real_bus = events._bus
    events._bus = _Rec()  # bypass set_bus: publish() reads _bus at call time
    try:
        from server.vault.orchestration.file_ops import apply_change
        p = vault_dir / "notes" / "wire.md"
        p.write_bytes(b"# Wire\n")
        apply_change(db_conn, vault_dir, "notes/wire.md", "created", source="web")
    finally:
        events._bus = real_bus
    assert rec and rec[0][0] == "change"
    assert rec[0][1] == {"op": "create", "source": "web", "path": "notes/wire.md"}


def test_advance_publishes_only_adopted(ledger_conn, vault_dir):
    """Drive EVERY legal transition in TRANSITIONS: the proposal event
    fires exactly when new_status == 'adopted' (spec §8 item 10)."""
    rec = []

    class _Rec:
        def publish(self, topic, payload):
            rec.append((topic, payload))

    real_bus = events._bus
    events._bus = _Rec()
    try:
        from server.services import proposals

        def rec_at(status):
            rec = proposals.create(
                ledger_conn, vault_dir, "summary", actor="test", run_id="r1",
                source_refs=["notes/test.md"], justification="b",
                now=1760000000.0)
            rid = rec["id"]
            if status == "processing":
                proposals.advance(ledger_conn, vault_dir, rid, "processing", actor="test")
            elif status == "adopted":
                proposals.advance(ledger_conn, vault_dir, rid, "processing", actor="test")
                proposals.advance(ledger_conn, vault_dir, rid, "adopted", actor="test")
            elif status == "awaiting_review":
                proposals.advance(ledger_conn, vault_dir, rid, "processing", actor="test")
                proposals.advance(ledger_conn, vault_dir, rid, "awaiting_review", actor="test")
            elif status == "failed":
                proposals.advance(ledger_conn, vault_dir, rid, "processing", actor="test")
                proposals.advance(ledger_conn, vault_dir, rid, "failed", actor="test")
            elif status == "expired":
                proposals.advance(ledger_conn, vault_dir, rid, "processing", actor="test")
                proposals.advance(ledger_conn, vault_dir, rid, "awaiting_review", actor="test")
                proposals.advance(ledger_conn, vault_dir, rid, "expired", actor="test")
            elif status in ("repo_pending", "conflict"):
                # Two-stage mapping (spec 2026-12-09 §3.6): the executor
                # outcome states hang off adopted, not awaiting_review.
                proposals.advance(ledger_conn, vault_dir, rid, "processing", actor="test")
                proposals.advance(ledger_conn, vault_dir, rid, "adopted", actor="test")
                proposals.advance(ledger_conn, vault_dir, rid, status, actor="test")
            return rec

        def prop_events():
            # The transition's 'change' event fires when the watcher
            # consumer books the row (apply_change); this test does not
            # drive the consumer. Only the 'proposal' topic is under test.
            return [pl for t, pl in rec if t == "proposal"]

        pairs = [(s, d) for s, ds in proposals.TRANSITIONS.items()
                 for d in ds]
        assert len(pairs) == 17  # pending 1 + processing 3 + adopted 4 + awaiting_review 3
        # + repo_pending 2 + conflict 3 + expired 1（applied 并入 merged 后
        # adopted 出边 5→4——spec 2026-12-11 §3.6 状态合并）
        for src, dst in pairs:
            rec.clear()
            crec = rec_at(src)  # setup may emit (e.g. adopted passes through)
            rec.clear()
            # The expired→awaiting_review revive pair is human-only (invariant 12).
            act = "human" if (src == "expired" and dst == "awaiting_review") else "test"
            # The repo_pending→rejected manual close carries a reason
            # (Task 6 guard — the close action must ledger it).
            reason = "t" if (src == "repo_pending" and dst == "rejected") else ""
            proposals.advance(ledger_conn, vault_dir, crec["id"], dst, actor=act,
                              reject_reason=reason)
            if dst == "adopted":
                assert prop_events() == [
                    {"id": crec["id"], "status": "adopted"}], (src, dst, rec)
            else:
                assert prop_events() == [], (src, dst, rec)  # no self-wake
    finally:
        events._bus = real_bus
