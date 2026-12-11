"""Spec invariants for reversible-automation v2 (P2) — full-flow integration.

Invariant 1 (iron rule: 用户区零自动化写入): the user area is zero-write
through the v2 pipeline — propose (auto + review) → executor merge
(entity_index → index/entities.md; relatedness → DB-only; summary →
index/summaries/) — no user-area byte changes, no user-area files added or
moved. Exception (spec 2026-12-09-errata-direct-edit §2-5, user ruling):
errata direct edit — human approval IS the edit authorization (写权限升级),
the approved revision lands in the target section itself; the invariant
narrows to "no write beyond the authorized revision" (the changed user-area
set must equal exactly the erratum's target).

Invariant 6 (machine zone is FTS-excluded): after the full flow and
re-indexing, ZERO segments exist for index/* paths — the machine zone
never enters recall; the user's notes stay fully searchable. (Mechanism:
EXCLUDED_INDEX_DIRS — the MD walker and apply_change both skip the
excluded top dirs.)
"""
from __future__ import annotations

import hashlib

from server.services import proposals
from server.agent.tools.propose_tools import (ProposeEntityIndexTool,
                                              ProposeErrataTool,
                                              ProposeRelatednessTool)
from server.agent.tools.tool import ToolContext
from server.bgagent.executor import run_executor
from server.vault.fs.vault_ops import EXCLUDED_INDEX_DIRS

_TOP_EXCLUDED = EXCLUDED_INDEX_DIRS | frozenset({".sync"})


def test_excluded_index_dirs_shrunk():
    """区退役（spec 2026-12-07-suggestions-retirement, Task 7）：索引排除集
    缩为机器区 {index}——旧提案区成员随区死亡摘除（磁盘清盘后该目录不再
    存在；本钉钉住集合终态，防复活）。"""
    assert EXCLUDED_INDEX_DIRS == frozenset({"index"})


def _user_area(vault_dir) -> dict[str, str]:
    """(path, sha256) of every user-area byte — everything except the
    machine zone (index/) and .sync/."""
    out = {}
    for p in sorted(vault_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(vault_dir).as_posix()
        if rel.split("/", 1)[0] in _TOP_EXCLUDED:
            continue
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def test_user_area_zero_writes_through_full_flow(vault_dir, ledger_conn):
    (vault_dir / "notes" / "other.md").write_bytes(b"# Other\n\nbody text\n")
    # 提案期服务端抽取（spec 2026-12-09 §3.1）：errata 提案要求目标节在
    # 文档中唯一存在——给 notes/test.md 补一节 ## A（抽取钩子的前提）。
    (vault_dir / "notes" / "test.md").write_bytes(
        b"# Test note\n\nSample content.\n\n## A\n\nsection a body.\n")
    before = _user_area(vault_dir)

    ctx = ToolContext(vault_dir=vault_dir, write_source="consolidator",
                      run_id="consolidator-20261026T000000",
                      ledger_conn=ledger_conn)
    # Auto channel: entity_index + relatedness → adopted immediately.
    assert ProposeEntityIndexTool().call(
        {"title": "e1 字段",
         "payload": {"entity": "e1", "attrs": {"f": "v"}},
         "source_refs": ["notes/test.md"], "justification": "j"}, ctx
    ).startswith("proposal #")
    assert ProposeRelatednessTool().call(
        {"title": "关联建议",
         "payload": {"target": "notes/other.md"},
         "source_refs": ["notes/test.md"], "justification": "j"}, ctx
    ).startswith("proposal #")
    # Review channel: errata → awaiting_review, the human adopts it.
    assert ProposeErrataTool().call(
        {"title": "两注矛盾",
         "payload": {"target": "notes/test.md", "section": "## A",
                     "section_revised": "the revised section text",
                     "contradiction": "the notes disagree",
                     "excerpts": [{"path": "notes/test.md", "quote": "A", "label": "甲"},
                                  {"path": "notes/other.md", "quote": "B", "label": "乙"}],
                     "rationale": "dates"},
         "source_refs": ["notes/test.md"], "justification": "j"}, ctx
    ).startswith("proposal #")
    for r in proposals.scan(ledger_conn):
        if r["status"] == "awaiting_review":
            proposals.advance(ledger_conn, vault_dir, r["id"], "adopted", actor="human")

    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 3
    assert summary["errors"] == []

    # Machine-zone artifacts only: file landings in index/, the edge DB-only.
    assert (vault_dir / "index" / "entities.md").is_file()
    # Errata direct edit (spec 2026-12-09 §3.2, Task 4): the revision lands
    # in the target document itself — the card layer is retired (index/
    # errata/ zero materialization; the old <stem>--<slug>.md slot-key
    # naming died with _merge_errata).
    assert not (vault_dir / "index" / "errata").exists()
    revised = (vault_dir / "notes" / "test.md").read_text(encoding="utf-8")
    assert "the revised section text" in revised
    assert ledger_conn.execute("SELECT COUNT(*) FROM relatedness").fetchone()[0] == 1
    assert not (vault_dir / "archive").is_dir()

    # Invariant 1 (narrowed caliber — §2-5 直改授权): the user-area delta is
    # EXACTLY the authorized erratum target, nothing else.
    after = _user_area(vault_dir)
    changed = {k for k in set(before) | set(after)
               if before.get(k) != after.get(k)}
    assert changed == {"notes/test.md"}


def test_machine_zone_absent_from_segments_after_flow(vault_dir, db_conn, ledger_conn):
    """After the full flow lands index/* artifacts and re-indexing runs, no
    segment may carry a machine-zone path (invariant 6) — while the user
    notes remain searchable."""
    from server.vault.orchestration.indexer import ensure_indexed

    rec = proposals.create(
        ledger_conn, vault_dir, "entity_index", actor="consolidator", run_id="b",
        source_refs=["notes/test.md"], justification="j",
        payload={"entity": "e1", "attrs": {"f": "v"}},
    )
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "adopted", actor="t")
    summary_rec = proposals.create(
        ledger_conn, vault_dir, "summary", actor="consolidator", run_id="b",
        source_refs=["notes/test.md"], justification="j",
        payload={"form": "cache", "body": "s"},
    )
    proposals.advance(ledger_conn, vault_dir, summary_rec["id"], "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, summary_rec["id"], "awaiting_review", actor="t")
    proposals.advance(ledger_conn, vault_dir, summary_rec["id"], "adopted", actor="human")
    assert run_executor(vault_dir, ledger_conn)["merged"] == 2

    # Machine-zone landings exist on disk; v2a (D25) the proposal channel
    # landed no file (id 寻址 — records carry no path; the proposal zone
    # never materializes).
    assert (vault_dir / "index" / "entities.md").is_file()
    assert (vault_dir / "index" / "summaries" / "test-summary.md").is_file()
    assert not (vault_dir / "suggestions").exists()

    ensure_indexed(db_conn, vault_dir)
    paths = {r[0] for r in db_conn.execute("SELECT DISTINCT path FROM segments")}
    assert "notes/test.md" in paths  # user notes fully indexed
    assert not any(p.startswith("index/") for p in paths)
    assert not any(p.startswith("suggestions/") for p in paths)
