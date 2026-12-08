"""Task 7 / debt #2: errata slot occupied → executor rejects, no overwrite.

Invariant 7 (v2.1 spec §十, 生成类动词合规): a materialized errata card is
confirmed content (adopted = 确权); after materialization the system is
read-only for it. Debt #2 (D23/#C1): a re-adopted errata whose slot is
already occupied must be rejected at merge time, never silently
overwritten — overwriting would destroy confirmed content.

Raise-point contract: the pre-check fires BEFORE ``capture()`` → no
pre-image slot consumed, no file write, no snapshots row left for the
path. ``run_executor``'s existing ValueError branch parks the record in
``failed`` with ``reject_reason`` carrying the human exit (message kept
≤200 chars so the ``str(e)[:200]`` truncation cannot eat the tail).

Task 3 (spec 2026-12-04 §6.1/§6.2): the slot is keyed (target, section)
— 同节拒 / 异节并存; the materialized card carries frontmatter
(target/section/errata_on — 抽取法源) and the 裁决书 body (裁决先行,
原矛盾摘录降为证据附录). The ≤200-char reject_reason pin survives.
"""
from __future__ import annotations

from datetime import date

import pytest
import yaml

from server.services import proposals
from server.bgagent.executor import _merge_errata, run_executor


def _valid_payload(target="notes/test.md", section=None):
    """A structurally valid errata payload. ``target`` = the document the
    erratum adjudicates (slot-key half 1, required); ``section`` omitted =
    document-level erratum (slot-key half 2, empty)."""
    payload = {
        "target": target,
        "contradiction": "the two notes disagree on X",
        "excerpts": [
            {"path": "notes/test.md", "quote": "X is A"},
            {"path": "notes/test.md", "quote": "X is B", "label": "later"},
        ],
        "candidate": "X is A (B is the later correction)",
        "rationale": "the dates conflict",
    }
    if section is not None:
        payload["section"] = section
    return payload


def _adopted_errata(vault_dir, conn, payload=None, source_refs=None):
    """Create an errata record and drive it to ``adopted`` via legal
    transitions (errata is a review-tier type: awaiting_review → human)."""
    rec = proposals.create(
        conn, vault_dir, "errata", actor="consolidator", run_id="batch-test",
        source_refs=source_refs or ["notes/test.md"], justification="body",
        payload=payload if payload is not None else _valid_payload(),
    )
    proposals.advance(conn, vault_dir, rec["id"], "processing", actor="consolidator")
    proposals.advance(conn, vault_dir, rec["id"], "awaiting_review", actor="consolidator")
    proposals.advance(conn, vault_dir, rec["id"], "adopted", actor="human")
    return rec


def _snap_rows(ledger_conn, path: str) -> int:
    return ledger_conn.execute(
        "SELECT COUNT(*) FROM snapshots WHERE path = ?", (path,)
    ).fetchone()[0]


# ── scenario 1: empty slot → normal materialization (regression) ──────────

def test_errata_empty_slot_materializes_regression(vault_dir, ledger_conn):
    """Empty slot: the card lands in the machine zone exactly as before
    (existing behavior must not be broken by the pre-check)."""
    rec = _adopted_errata(vault_dir, ledger_conn)
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 1
    assert summary["errors"] == []

    card = vault_dir / "index" / "errata" / "test.md"
    assert card.is_file()
    text = card.read_text(encoding="utf-8")
    assert "## 矛盾" in text
    assert "candidate, by: consolidator" in text  # invariant 7 annotation
    assert proposals.record(ledger_conn, rec["id"])["status"] == "merged"


# ── scenario 2: occupied slot → rejected, no overwrite (invariant 7) ──────

def test_errata_occupied_slot_rejects_no_overwrite_invariant_7(vault_dir, ledger_conn):
    """Invariant 7 (v2.1 spec §十, 生成类动词合规): the materialized errata
    card is confirmed content — system read-only after materialization.
    A second adoption into the occupied slot is rejected with zero side
    effects, and the record is parked in ``failed`` with the human exit."""
    # 1) First adoption materializes the card (now the occupied slot).
    rec1 = _adopted_errata(vault_dir, ledger_conn)
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 1

    card = vault_dir / "index" / "errata" / "test.md"
    pre_bytes = card.read_bytes()
    pre_rows = _snap_rows(ledger_conn, "index/errata/test.md")

    # 2) Second adoption into the occupied slot → rejected via run_executor
    #    (full chain: ValueError → advance(failed, reject_reason=str(e)[:200])).
    rec2 = _adopted_errata(vault_dir, ledger_conn)
    summary2 = run_executor(vault_dir, ledger_conn)
    assert summary2["merged"] == 0
    assert summary2["errors"] == []  # ValueError = structural → failed, not errors

    # a) The materialized card is byte-identical: no overwrite, no destruction.
    assert card.read_bytes() == pre_bytes
    # b) No new snapshots row for the path: the raise precedes capture(), so
    #    no pre-image slot is consumed and the old card's pre-image survives
    #    as the recovery credential.
    assert _snap_rows(ledger_conn, "index/errata/test.md") == pre_rows
    # c) The record is parked in failed; reject_reason carries the human exit
    #    (delete the old card → re-materialize) and the D23 口径, intact
    #    through the [:200] truncation.
    p = proposals.record(ledger_conn, rec2["id"])
    assert p["status"] == "failed"
    assert "errata slot occupied" in p["reject_reason"]
    assert "delete the old card" in p["reject_reason"]
    assert "D23" in p["reject_reason"]
    # d) The first (merged) record is untouched.
    assert proposals.record(ledger_conn, rec1["id"])["status"] == "merged"


def test_merge_errata_occupied_slot_raises_before_capture(vault_dir, ledger_conn):
    """Unit anchor on the raise point: ``_merge_errata`` raises ValueError
    BEFORE capture — no pre-image slot consumed, no write, no snapshots row."""
    _rec = _adopted_errata(vault_dir, ledger_conn)
    run_executor(vault_dir, ledger_conn)  # materialize the occupied card

    card = vault_dir / "index" / "errata" / "test.md"
    pre_bytes = card.read_bytes()
    pre_rows = _snap_rows(ledger_conn, "index/errata/test.md")

    with pytest.raises(ValueError, match="errata slot occupied"):
        _merge_errata(ledger_conn, vault_dir, {
            "payload": _valid_payload(),
            "source_refs": ["notes/test.md"],
            "actor": "consolidator",
            "run_id": "batch-test",
        })

    assert card.read_bytes() == pre_bytes
    assert _snap_rows(ledger_conn, "index/errata/test.md") == pre_rows


# ── M4b 防御：非法 stem → park failed（memory-pipeline spec §3 评审 M4）────

def test_errata_illegal_stem_parks_failed_no_poison_loop(vault_dir, ledger_conn):
    """M4b 防御（卡 B 附带）：target 误放 abort_log 章 → stem 含
    ``:``（Windows 备用数据流名 / POSIX 均非法）→ _merge_errata 抛
    _MergeFailed park 到 failed，附可行动原因——堵死旧毒环：非法名落到
    atomic_write 抛 OSError 走「环境/进程级」分支 → 提案永驻 adopted
    每周期重报错。Task 3 起文件名源自 target（槽键法源），防御随 target。"""
    from server.bgagent.executor import _MergeFailed, _merge_errata

    # 单元面：_merge_errata 直接抛类型化失败（不落到 OSError）
    with pytest.raises(_MergeFailed, match="illegal filename"):
        _merge_errata(ledger_conn, vault_dir, {
            "payload": _valid_payload(target="abort_log:123"),
            "source_refs": ["abort_log:123"],
            "actor": "abort-analyzer",
            "run_id": "batch-test",
        })

    # 全链路：adopted → run_executor → failed park（errors 空 = 非环境级；
    # 不 crash、不 adopted、零文件落）
    rec = _adopted_errata(vault_dir, ledger_conn,
                          payload=_valid_payload(target="abort_log:123"),
                          source_refs=["abort_log:123"])
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 0
    assert summary["errors"] == []
    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "failed"
    assert "illegal filename" in p["reject_reason"]
    assert "abort_log" in p["reject_reason"]
    # 非法名零落盘：index/errata/ 目录压根不该被创建
    assert not (vault_dir / "index" / "errata").exists()


# ── Task 3：槽键 (target, section) + frontmatter + 裁决书模板 ──────────────

def _frontmatter_of(text: str) -> dict:
    """Parse the card's leading frontmatter block — the extraction face
    (Task 2, ``supersession._frontmatter`` acceptance: 首部 --- 块 +
    yaml mapping)."""
    lines = text.split("\n")
    assert lines[0] == "---", "card must open with a frontmatter block"
    close = lines.index("---", 1)
    return yaml.safe_load("\n".join(lines[1:close]))


def test_errata_card_carries_frontmatter_slot_key(vault_dir, ledger_conn):
    """Task 3（spec §6.1）：物化卡 frontmatter = 抽取法源——
    target/section/errata_on 三键齐；errata_on = 物化日（真实日期，
    唯一法源是物化时刻，绝不造日期）。"""
    today = date.today().isoformat()
    _adopted_errata(vault_dir, ledger_conn,
                    payload=_valid_payload(section="## Bug 1"))
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 1
    card = vault_dir / "index" / "errata" / "test--Bug-1.md"
    assert card.is_file()
    fm = _frontmatter_of(card.read_text(encoding="utf-8"))
    assert fm == {"target": "notes/test.md", "section": "## Bug 1",
                  "errata_on": today}


def test_errata_doc_level_frontmatter_empty_section(vault_dir, ledger_conn):
    """文档级勘误（section 缺省）：frontmatter section 空串（与 Task 1
    db 层 DEFAULT '' 同形态）；卡名保持 <stem>.md（向后兼容）。"""
    today = date.today().isoformat()
    _adopted_errata(vault_dir, ledger_conn)
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 1
    card = vault_dir / "index" / "errata" / "test.md"
    assert card.is_file()
    fm = _frontmatter_of(card.read_text(encoding="utf-8"))
    assert fm == {"target": "notes/test.md", "section": "",
                  "errata_on": today}


def test_errata_same_section_slot_rejected_before_capture(vault_dir, ledger_conn):
    """槽键 (target, section)（§6.1）：同节重复裁决仍拒（v2a 原始意图保住）。
    raise 点在 capture 前——无 pre-image 消耗、无文件写、无 snapshots 行；
    reject_reason ≤200 钉保留。"""
    _adopted_errata(vault_dir, ledger_conn, payload=_valid_payload(section="## A"))
    run_executor(vault_dir, ledger_conn)
    rel = "index/errata/test--A.md"
    card = vault_dir / rel
    pre_bytes = card.read_bytes()
    pre_rows = _snap_rows(ledger_conn, rel)

    rec2 = _adopted_errata(vault_dir, ledger_conn,
                           payload=_valid_payload(section="## A"))
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 0
    assert summary["errors"] == []  # ValueError = structural → failed
    assert card.read_bytes() == pre_bytes            # 不覆写
    assert _snap_rows(ledger_conn, rel) == pre_rows  # raise 在 capture 前
    p = proposals.record(ledger_conn, rec2["id"])
    assert p["status"] == "failed"
    assert "errata slot occupied" in p["reject_reason"]
    assert "delete the old card" in p["reject_reason"]
    assert len(p["reject_reason"]) <= 200


def test_errata_different_sections_coexist(vault_dir, ledger_conn):
    """不同节并存（§6.1：部分失效常态化——取代旧「每目标单槽」裁决）：
    同 target 两节各得一卡；文档级（section 空）与节级是不同槽。"""
    _adopted_errata(vault_dir, ledger_conn, payload=_valid_payload(section="## A"))
    _adopted_errata(vault_dir, ledger_conn, payload=_valid_payload(section="## B"))
    _adopted_errata(vault_dir, ledger_conn)   # 文档级
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 3
    assert summary["errors"] == []
    for name in ("test--A.md", "test--B.md", "test.md"):
        assert (vault_dir / "index" / "errata" / name).is_file(), name


def test_errata_card_body_is_ruling_first(vault_dir, ledger_conn):
    """§6.2 裁决书模板：裁决先行——现行值（candidate）+ 确权日期 + 依据
    在矛盾摘录之前；原摘录降为证据附录（保留供人工核对锚漂移）；提案卡
    形态（矛盾+候选）物化时收敛，invariant 7 标注保留。"""
    today = date.today().isoformat()
    _adopted_errata(vault_dir, ledger_conn)
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["merged"] == 1
    text = (vault_dir / "index" / "errata" / "test.md").read_text(encoding="utf-8")
    # 节序：裁决 → 矛盾 → 候选读法 → 理由
    assert (text.index("## 裁决") < text.index("## 矛盾")
            < text.index("## 候选读法") < text.index("## 理由"))
    ruling = text.split("## 裁决")[1].split("## 矛盾")[0]
    assert "⚠️ 本节已过时" in ruling
    assert "X is A (B is the later correction)" in ruling  # 现行值 = candidate
    assert f"确权于 {today}" in ruling                     # 确权日期 = 物化日
    assert "[[notes/test.md]]" in ruling                  # 依据 = source_refs wikilink
    # 摘录降证据附录（仍在卡上）
    assert "摘录 A" in text
    # invariant 7：候选是待人署名的草稿——标注保留
    assert "candidate, by: consolidator" in text


def test_merge_errata_more_than_eight_excerpts_no_index_error(vault_dir, ledger_conn):
    """冗长矛盾不得压垮物化：摘录标签只有八位（``letters = "ABCDEFGH"``），
    ``letters[i]`` 在第 9 条（index 8）越界 IndexError。前八条 A–H，第 9 条
    起数字兜底（9、10、…）——物化绝不因合法（虽冗长）的载荷崩溃。"""
    nine = [{"path": "notes/test.md", "quote": f"X is {v}"} for v in range(9)]
    _merge_errata(ledger_conn, vault_dir, {
        "payload": {
            "target": "notes/test.md",
            "contradiction": "nine-way disagreement on X",
            "excerpts": nine,
            "candidate": "X is 0",
            "rationale": "the dates conflict",
        },
        "source_refs": ["notes/test.md"],
        "actor": "consolidator",
        "run_id": "batch-test",
    })
    text = (vault_dir / "index" / "errata" / "test.md").read_text(encoding="utf-8")
    # 九条摘录全渲染：前八 A–H，第九条数字 9。
    for tag in "ABCDEFGH":
        assert f"摘录 {tag}" in text
    assert "摘录 9" in text
    assert text.count("摘录 ") == 9
