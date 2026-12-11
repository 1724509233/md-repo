"""Task 4 (errata direct edit, spec 2026-12-09 §3.2/§3.6): executor-level
errata state-routing pins — run_executor drives ``adopted`` → the handler's
returned outcome status (two-stage mapping's executor half).

The old card-machinery pins (slot occupied / frontmatter 法源 / 裁决书
template / illegal-stem park) retire with the card model (controller ruling
10 — ``_merge_errata`` → ``_apply_errata``; direct edit replaces card
materialization). What remains at the executor level:

- native·hit·stable → ``merged``: the revision lands in the target document
  itself; ``index/errata/`` zero materialization. (applied merged into
  merged — spec 2026-12-11 §3.6 shared landed terminal.)
- native·drift → ``conflict`` (zero writes, human re-review queue).
- mirror (pin subtree) → ``repo_pending`` (zero writes, repo-side queue).
- structural defects (old-form payload / missing payload) → ``failed`` park
  (the existing taxonomy; §3.5 period-0 drain semantics).
- non-str ``section_revised`` → ``conflict`` (ruling 6 — the schema's
  _nonblank gate is type-lax; the executor type-checks, never blind-applies).
- summary counting: ``merged`` books every record processed to a non-error
  outcome (merged/repo_pending/conflict included — the outcome status lives
  on the record; ``errors`` stays the anomaly channel).
"""
from __future__ import annotations

import time

from server.services import proposals
from server.bgagent.executor import run_executor
from server.vault.db import archive_state


def _adopted_errata(vault_dir, conn, payload, source_refs=None,
                    run_id="batch-test"):
    """Create an errata record and drive it to ``adopted`` via legal
    transitions (errata is a review-tier type: awaiting_review → human)."""
    rec = proposals.create(
        conn, vault_dir, "errata", actor="consolidator", run_id=run_id,
        source_refs=source_refs or ["notes/test.md"], justification="body",
        payload=payload,
    )
    proposals.advance(conn, vault_dir, rec["id"], "processing",
                      actor="consolidator")
    proposals.advance(conn, vault_dir, rec["id"], "awaiting_review",
                      actor="consolidator")
    proposals.advance(conn, vault_dir, rec["id"], "adopted", actor="human")
    return rec


def _valid_payload(target="notes/test.md", section="## A",
                   section_current="## A\n\nX is A.",
                   section_revised="## A\n\nX is B (corrected)."):
    """A structurally valid NEW-FORM errata payload (spec 2026-12-09 §3.1:
    section + section_revised required; section_current = the server-
    extracted anchor the hit-check compares against)."""
    return {
        "target": target,
        "section": section,
        "section_current": section_current,
        "section_revised": section_revised,
        "contradiction": "the two notes disagree on X",
        "excerpts": [
            {"path": "notes/test.md", "quote": "X is A", "label": "现行"},
            {"path": "notes/test.md", "quote": "X is B", "label": "later"},
        ],
        "rationale": "the dates conflict",
    }


def _n_snapshots(ledger_conn) -> int:
    return ledger_conn.execute(
        "SELECT COUNT(*) FROM snapshots").fetchone()[0]


# ── native: merged lands in the document itself ──────────────────────────

def test_errata_native_merged_via_run_executor(vault_dir, ledger_conn):
    """Native·hit·stable → the executor advances adopted→merged and the
    revision lands in the target document (direct edit — the read faces see
    truth on landing; applied merged into merged, spec 2026-12-11 §3.6).
    The card layer is retired: index/errata/ zero materialization."""
    (vault_dir / "notes" / "test.md").write_bytes(
        b"# Test note\n\n## A\n\nX is A.\n")
    rec = _adopted_errata(vault_dir, ledger_conn, _valid_payload())
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 1
    assert summary["errors"] == []

    text = (vault_dir / "notes" / "test.md").read_text(encoding="utf-8")
    assert "X is B (corrected)" in text
    assert "X is A." not in text
    assert not (vault_dir / "index" / "errata").exists()
    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "merged"


# ── native: drift → conflict, zero writes ─────────────────────────────────

def test_errata_conflict_via_run_executor_zero_writes(vault_dir,
                                                      ledger_conn):
    """Native·section_current drifted (the doc changed after proposal) →
    adopted→conflict: zero writes, the human re-review queue (re-adopt /
    reject / rebase, §3.6). The ``merged`` counter books processed records —
    the outcome status lives on the record."""
    (vault_dir / "notes" / "test.md").write_bytes(
        b"# Test note\n\n## A\n\nX was rewritten by someone else.\n")
    rec = _adopted_errata(vault_dir, ledger_conn, _valid_payload())
    before = (vault_dir / "notes" / "test.md").read_bytes()
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 1  # processed (not an error)
    assert summary["errors"] == []

    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "conflict"
    assert (vault_dir / "notes" / "test.md").read_bytes() == before
    assert _n_snapshots(ledger_conn) == 0
    assert not (vault_dir / "index" / "errata").exists()


# ── mirror: repo_pending, zero writes ─────────────────────────────────────

def test_errata_mirror_repo_pending_via_run_executor(vault_dir, db_conn,
                                                      ledger_conn, caplog):
    """Mirror zone (pin subtree member — mechanical and authoritative) →
    adopted→repo_pending: ZERO vault writes (the vault-side copy of a mirror
    is evaporated by the next archive cycle — the revision queues
    repo-side), best-effort hint (repo name + vault dst) logged."""
    import logging

    archive_state.set_pin(db_conn, "repo-x", ["1-项目"], time.time())
    rel = "1-项目/repo-x/notes/mirror.md"
    doc = b"# Mirror\n\n## A\n\nvault-side text.\n"
    (vault_dir / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault_dir / rel).write_bytes(doc)
    rec = _adopted_errata(
        vault_dir, ledger_conn,
        _valid_payload(target=rel, section_current="## A\n\nstale"))
    with caplog.at_level(logging.INFO):
        summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 1
    assert summary["errors"] == []

    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "repo_pending"
    assert (vault_dir / rel).read_bytes() == doc  # zero writes
    assert _n_snapshots(ledger_conn) == 0
    msgs = [r.getMessage() for r in caplog.records]
    assert any("repo-x" in m and rel in m for m in msgs), msgs


# ── structural defects → failed park (the existing taxonomy) ──────────────

def test_errata_old_form_payload_parks_failed(vault_dir, ledger_conn):
    """Old-form payload (no section/section_revised — pre-direct-edit
    record) → structural ValueError → failed park with an actionable reason
    (§3.5 period-0 drain: in-flight old-form errata are cleared before the
    cutover; this is the defensive branch for stragglers). Zero writes."""
    (vault_dir / "notes" / "test.md").write_bytes(
        b"# Test note\n\n## A\n\nX is A.\n")
    old_form = {
        "target": "notes/test.md",
        "contradiction": "the two notes disagree on X",
        "excerpts": [{"path": "notes/test.md", "quote": "X is A"},
                     {"path": "notes/test.md", "quote": "X is B"}],
        "candidate": "X is B (B is the later correction)",
        "rationale": "the dates conflict",
    }
    rec = _adopted_errata(vault_dir, ledger_conn, old_form)
    before = (vault_dir / "notes" / "test.md").read_bytes()
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 0
    assert summary["errors"] == []  # structural → failed, not errors

    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "failed"
    assert "section" in p["reject_reason"]
    assert (vault_dir / "notes" / "test.md").read_bytes() == before
    assert _n_snapshots(ledger_conn) == 0


# ── ruling 6: non-str section_revised → conflict (never blind-apply) ──────

def test_errata_non_str_section_revised_conflicts_via_executor(
        vault_dir, ledger_conn):
    """The schema's _nonblank gate is TYPE-LAX (123/["x"] pass the non-empty
    check) — the executor type-checks section_revised: non-str → conflict
    (zero writes, human re-review), NEVER a blind-apply of a non-string."""
    (vault_dir / "notes" / "test.md").write_bytes(
        b"# Test note\n\n## A\n\nX is A.\n")
    rec = _adopted_errata(
        vault_dir, ledger_conn,
        _valid_payload(section_revised=123))
    before = (vault_dir / "notes" / "test.md").read_bytes()
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 1  # processed → conflict outcome
    assert summary["errors"] == []

    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "conflict"
    assert (vault_dir / "notes" / "test.md").read_bytes() == before
    assert _n_snapshots(ledger_conn) == 0