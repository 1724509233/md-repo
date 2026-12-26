"""Proposal-channel hard-constraint audit (todo 65e328d7, validation-only).

The todo is the 10-22 problem statement from the md-file-proposal era:
"external MCP writes bypass frontmatter validation and the state machine;
the internal agent is held by prompt constraints only". After the v2.1
rebuild (DB record + write-entry hard validation) the user's ruling is that
it should be covered; this file is the *evidence* for that ruling.

Every test asserts the CURRENT behavior and assumes it is correct:
each malformed input must be refused with an error string and zero disk
writes (no file, no proposals row, no suggestions/ dir). If any assertion
here FAILS, the audit found a real bypass — do not patch product code,
report the gap (plan: docs/superpowers/plans/2026-11-02-proposals-
validation-audit.md, Task 2).

2026-11-26 re-grounding (spec 2026-11-26, proposal-tools-by-type split):
the single ``propose`` tool became the five-tool family
(``server/agent/tools/propose_tools.py``) with the payload schema as the
single source in ``server/services/proposal_schema.py``. The tool surface
catches malformed payloads at the L1 pydantic layer (typed payload sub-
models, verbatim error texts via custom validators); the verbatim message
grid is now pinned directly against ``parse_payload`` / ``check_source_refs``
— the same strings the MCP channel returns.

Coverage map (audit objects 1-5 of the plan):

1. write-entry validation (tool family + proposal_schema): envelope
   (services.create VALID_TYPES) + per-verb payload model + privilege
   (ctx.verbs) + source_refs gate. This file adds the malformed-payload grid
   (2-4 per verb): tool-surface refusals (Error + zero disk) AND the
   verbatim message grid through the schema functions (null payload, empty
   source_refs, errata single excerpt, summary empty assertions, v1 prose
   shape, bgagent verb overreach).
2. trusted stamps: each tool's args model exposes exactly the four
   LLM-supplied fields — actor/run_id are NOT model inputs (runner-injected
   via ToolContext; stamp behavior pinned in
   test_proposals.py::test_propose_success_auto_and_review and
   test_mcp_gate.py::test_mcp_propose_creates_stamped_record).
3. merge-time structural re-validation (server/bgagent/executor.py
   _merge_*): covered by tests/test_executor.py + test_executor_errata_
   reject.py (entity nested/v1-shape, relatedness missing source file /
   missing target, summary ref-file missing, errata single-excerpt +
   occupied slot) — cited in the plan matrix, not re-tested here (the v2a
   §5.2 planned second layer; NOT merged into the schema module, spec §7.4).
4. channel surface: McpExternalGate (MCP channel rule — flat-refuse since
   the 2026-12-07 zone retirement; the old SuggestionsGate is gone) —
   existing rows in test_proposals.py and test_mcp_gate.py; this file adds
   the composite validate_tool_call check so the matrix row is
   self-contained.
5. state machine (server/services/proposals.py advance): covered by
   test_proposals.py (illegal transitions), test_proposals_revive.py
   (invariant 12: revive human-only, no agent entry),
   test_proposals_advance_race.py (invariant 11), test_proposals_dead_
   edge.py (terminal states) — cited in the plan matrix.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from server.agent.policy import ChannelPolicy, validate_tool_call
from server.agent.tools.propose_tools import (ProposeEntityIndexTool,
                                              ProposeErrataTool,
                                              ProposeRelatednessTool,
                                              ProposeReminderTool,
                                              ProposeSummaryTool)
from server.agent.tools.tool import ToolContext
from server.mcp_server import McpExternalGate
from server.services import proposals
from server.services.proposal_schema import check_source_refs, parse_payload

_TOOL_BY_TYPE = {
    "entity_index": ProposeEntityIndexTool,
    "relatedness": ProposeRelatednessTool,
    "summary": ProposeSummaryTool,
    "errata": ProposeErrataTool,
    "reminder": ProposeReminderTool,
}


def _ctx(vault_dir: Path, verbs=None):
    return ToolContext(vault_dir=vault_dir, write_source="consolidator",
                       run_id="audit-20261102T000000", verbs=verbs)


def _count_files(vault_dir: Path) -> int:
    return sum(1 for p in vault_dir.rglob("*") if p.is_file())


def _zero_disk(vault_dir: Path, ledger_conn, before_files: int, before_rows: int):
    """The refusal left nothing behind: no file, no row, no buffer dir."""
    assert _count_files(vault_dir) == before_files, "a file appeared on a refused proposal"
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == before_rows, \
        "a proposals row was booked for a refused proposal"
    assert not (vault_dir / "suggestions").is_dir(), "suggestions/ was created on a refused proposal"


def _call(tool_cls, vault_dir: Path, payload, source_refs=None, verbs=None):
    """Refuse at the tool surface: typed-payload L1 validation or the
    source_refs / verbs gates — always an Error, never a write."""
    out = tool_cls().call(
        {"title": "audit", "payload": payload,
         "source_refs": source_refs if source_refs is not None else ["notes/test.md"],
         "justification": "audit"},
        _ctx(vault_dir, verbs=verbs))
    assert out.startswith("Error:"), f"expected a refusal, got: {out!r}"
    return out


def _snapshot(vault_dir: Path, ledger_conn):
    return _count_files(vault_dir), ledger_conn.execute(
        "SELECT COUNT(*) FROM proposals").fetchone()[0]


# ── audit object 1a: write-entry, per-verb malformed grid (tool surface) ──
#
# Each verb gets 2-4 abnormal payloads; the plan names null payload,
# empty source_refs, errata single excerpt, summary empty assertions,
# and bgagent verb overreach explicitly. The verbatim wording of each
# refusal is pinned once at 1b (schema functions) — here: refusal + zero.

def test_entity_index_null_payload_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeEntityIndexTool, _snapshot(vault_dir, ledger_conn)
    _call(tool, vault_dir, None)
    _zero_disk(vault_dir, ledger_conn, *before)


def test_entity_index_empty_entity_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeEntityIndexTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir, {"entity": "   ", "attrs": {"f": "v"}})
    assert "non-empty 'entity'" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_entity_index_nested_attrs_rejected_zero_disk(vault_dir, ledger_conn):
    """D7 at the write entry: attrs values must be scalars — a nested
    structure (a prose-shaped list) is refused before anything lands."""
    tool, before = ProposeEntityIndexTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir, {"entity": "e", "attrs": {"f": ["a", "b"]}})
    assert "must be a scalar" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_entity_index_empty_source_refs_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeEntityIndexTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir, {"entity": "e", "attrs": {"f": "v"}}, source_refs=[])
    assert "at least one source_ref" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_relatedness_null_payload_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeRelatednessTool, _snapshot(vault_dir, ledger_conn)
    _call(tool, vault_dir, None)
    _zero_disk(vault_dir, ledger_conn, *before)


def test_relatedness_blank_target_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeRelatednessTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir, {"target": "  "})
    assert "non-empty 'target'" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_relatedness_empty_source_refs_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeRelatednessTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir, {"target": "notes/other.md"}, source_refs=[])
    assert "at least one source_ref" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_summary_null_payload_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeSummaryTool, _snapshot(vault_dir, ledger_conn)
    _call(tool, vault_dir, None)
    _zero_disk(vault_dir, ledger_conn, *before)


def test_summary_empty_assertions_list_rejected_zero_disk(vault_dir, ledger_conn):
    """D8 at the write entry: a report form with an *empty* assertions
    list (as opposed to a missing key — that one is pinned in
    test_proposals.py::test_propose_summary_report_refs_rejected) is
    equally a report with no supportable claims."""
    tool, before = ProposeSummaryTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir, {"form": "report", "body": "b", "assertions": []})
    assert "non-empty 'assertions' list" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_summary_empty_source_refs_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeSummaryTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir, {"form": "cache", "body": "b"}, source_refs=[])
    assert "at least one source_ref" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_errata_single_excerpt_rejected_zero_disk(vault_dir, ledger_conn):
    """The plan's named case: one excerpt is a claim, not a
    contradiction — refused at the write entry."""
    tool, before = ProposeErrataTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir,
                {"target": "notes/test.md", "section": "## A",
                 "section_revised": "the revised section text",
                 "contradiction": "c",
                 "excerpts": [{"path": "notes/a.md", "quote": "q"}],
                 "candidate": "k", "rationale": "r"})
    assert "at least 2" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_errata_section_required_nonempty_rejected_zero_disk(vault_dir, ledger_conn):
    """裁决（spec 2026-12-09 §3.1 开问 9）：文档级勘误不再支持——缺省/空/
    非串 section 在写入口拒收（文档级修订转取代/重写通道），零落盘。"""
    tool, before = ProposeErrataTool, _snapshot(vault_dir, ledger_conn)
    base = {"target": "notes/test.md",
            "section_revised": "the revised section text",
            "contradiction": "c",
            "excerpts": [{"path": "notes/a.md", "quote": "q"},
                         {"path": "notes/b.md", "quote": "q2"}],
            "candidate": "k", "rationale": "r"}
    for section in ("", "   ", ["## A"], {"h": "## A"}):
        out = _call(tool, vault_dir, {**base, "section": section})
        assert "non-empty string 'section'" in out, section
    out = _call(tool, vault_dir, dict(base))  # 缺省形态（无 section 键）同拒
    assert "non-empty string 'section'" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_errata_blank_section_revised_rejected_zero_disk(vault_dir, ledger_conn):
    """修订后全文即通过时应用文本——``section_revised`` 空白等于无文可
    应用，写入口拒收（零落盘）。"""
    tool, before = ProposeErrataTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir,
                {"target": "notes/test.md", "section": "## A",
                 "section_revised": "   ",
                 "contradiction": "c",
                 "excerpts": [{"path": "notes/a.md", "quote": "q"},
                              {"path": "notes/b.md", "quote": "q2"}],
                 "candidate": "k", "rationale": "r"})
    assert "non-empty 'section_revised'" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_errata_old_form_without_section_revised_rejected_zero_disk(vault_dir, ledger_conn):
    """兼容性断裂是有意的（spec 2026-12-09 §3.1 新提案拒旧形态）：无
    ``section_revised`` 的旧形态（卡时代）payload 在写入口拒收，零落盘。"""
    tool, before = ProposeErrataTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir,
                {"target": "notes/test.md", "section": "## A",
                 "contradiction": "c",
                 "excerpts": [{"path": "notes/a.md", "quote": "q"},
                              {"path": "notes/b.md", "quote": "q2"}],
                 "candidate": "k", "rationale": "r"})
    assert "non-empty 'section_revised'" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_errata_missing_target_rejected_zero_disk(vault_dir, ledger_conn):
    """Task 3（spec 2026-12-04 §6.1，Open Decision #1）：target 是节修订
    定位的第一半（本勘误所修订的文档）——缺失/空白的 errata payload 在写
    入口拒收（零落盘）。（槽键语义已退役，spec 2026-12-09 §3.1。）"""
    tool, before = ProposeErrataTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir,
                {"section": "## A", "section_revised": "the revised section text",
                 "contradiction": "c",
                 "excerpts": [{"path": "notes/a.md", "quote": "q"},
                              {"path": "notes/b.md", "quote": "q2"}],
                 "candidate": "k", "rationale": "r"})
    assert "non-empty 'target'" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_errata_missing_source_refs_rejected_zero_disk(vault_dir, ledger_conn):
    """审计 #15（2026-11-24）：errata 曾是唯一不查 source_refs 的动词——
    「缺 refs 会被工具直接拒绝」在两角色 prompt 里是假陈述。补齐写入口校验。"""
    tool, before = ProposeErrataTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir,
                {"target": "notes/test.md", "section": "## A",
                 "section_revised": "the revised section text",
                 "contradiction": "c", "rationale": "r",
                 "excerpts": [{"path": "notes/a.md", "quote": "q", "label": "甲"},
                              {"path": "notes/b.md", "quote": "q2", "label": "乙"}]},
                source_refs=[])
    assert "at least one source_ref" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_errata_null_payload_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeErrataTool, _snapshot(vault_dir, ledger_conn)
    _call(tool, vault_dir, None)
    _zero_disk(vault_dir, ledger_conn, *before)


def test_errata_excerpt_blank_path_rejected_zero_disk(vault_dir, ledger_conn):
    """Structural half of the known boundary: the excerpt *fields* must
    be non-empty at the write entry (path *existence* is the recorded
    boundary — see the plan's 已知边界)."""
    tool, before = ProposeErrataTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir,
                {"target": "notes/test.md", "section": "## A",
                 "section_revised": "the revised section text",
                 "contradiction": "c",
                 "excerpts": [{"path": " ", "quote": "q"},
                              {"path": "notes/b.md", "quote": "q2"}],
                 "candidate": "k", "rationale": "r"})
    assert "non-empty 'path'" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_errata_excerpt_missing_label_rejected_zero_disk(vault_dir, ledger_conn):
    """R2（spec 2026-12-11 §3.1 payload 返工）：excerpts[].label 从可选升
    为必填——缺 label 的摘录在写入口拒收（零落盘）。label 是摘录的身份标注
    （哪段原文对哪段修订），缺它摘录不可审。"""
    tool, before = ProposeErrataTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir,
                {"target": "notes/test.md", "section": "## A",
                 "section_revised": "the revised section text",
                 "contradiction": "c", "rationale": "r",
                 "excerpts": [{"path": "notes/a.md", "quote": "q"},
                              {"path": "notes/b.md", "quote": "q2", "label": "乙"}]})
    assert "non-empty 'label'" in out
    _zero_disk(vault_dir, ledger_conn, *before)


# ── R2（spec 2026-12-11 §3.1）：payload 字段集返工钉 ──────────────────────
#
# 字段集 = {target, section, section_revised, contradiction, rationale,
# excerpts: [{path, quote, label}]}——candidate 删除（卡时代残留）；label
# 必填非空；contradiction 一句话是 PROMPT-SOFT 约束（schema 不校验句数，
# 指引在 R4/proofreader）。旧载荷兼容裁决：candidate 经 extra="allow" 容忍
# （读面不重验 + 写面容忍双保险）；缺 section_revised 的卡时代载荷仍拒
# （有意断裂，spec §7）。


def test_parse_payload_errata_new_shape_passes():
    """(a) 新形态载荷（无 candidate、excerpts 带 label）过闸——pass-through
    契约：返回的 dict 即入参对象。"""
    payload = {"target": "notes/test.md", "section": "## A",
               "section_revised": "the revised section text",
               "contradiction": "c", "rationale": "r",
               "excerpts": [{"path": "notes/a.md", "quote": "q", "label": "甲"},
                            {"path": "notes/b.md", "quote": "q2", "label": "乙"}]}
    parsed, err = parse_payload("errata", payload)
    assert err is None
    assert parsed is payload


def test_parse_payload_errata_legacy_candidate_tolerated():
    """(c) 裁决核验：candidate 已删出字段集，但 model_config extra="allow"
    ——携带 candidate 的旧载荷（卡时代存储形态）仍过闸（容忍是 candidate
    专属：缺 section_revised 的卡时代载荷仍拒，有意断裂 spec §7）。"""
    legacy = {"target": "notes/test.md", "section": "## A",
              "section_revised": "the revised section text",
              "contradiction": "c", "rationale": "r",
              "candidate": "reading A",
              "excerpts": [{"path": "notes/a.md", "quote": "q", "label": "甲"},
                           {"path": "notes/b.md", "quote": "q2", "label": "乙"}]}
    parsed, err = parse_payload("errata", legacy)
    assert err is None
    assert parsed is legacy  # candidate 原样携带（extra 键透传，不剥离）
    # 容忍边界：candidate 在场但缺 section_revised（卡时代旧形态）→ 仍拒
    parsed, err = parse_payload("errata", {k: v for k, v in legacy.items()
                                           if k != "section_revised"})
    assert parsed is None and "section_revised" in (err or "")


def test_parse_payload_errata_contradiction_not_sentence_count_validated():
    """(d) contradiction = 一句话是 prompt 层软约束（R4/proofreader 的指引）
    ——schema 只查非空、不查句数：多句 contradiction 过闸（非空校验保留，
    空白/缺失仍拒——网格行钉）。"""
    payload = {"target": "notes/test.md", "section": "## A",
               "section_revised": "the revised section text",
               "contradiction": "第一句。第二句。第三句。",
               "rationale": "r",
               "excerpts": [{"path": "notes/a.md", "quote": "q", "label": "甲"},
                            {"path": "notes/b.md", "quote": "q2", "label": "乙"}]}
    parsed, err = parse_payload("errata", payload)
    assert err is None


def test_reminder_null_payload_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeReminderTool, _snapshot(vault_dir, ledger_conn)
    _call(tool, vault_dir, None)
    _zero_disk(vault_dir, ledger_conn, *before)


def test_reminder_blank_body_rejected_zero_disk(vault_dir, ledger_conn):
    tool, before = ProposeReminderTool, _snapshot(vault_dir, ledger_conn)
    out = _call(tool, vault_dir, {"body": ""})
    assert "non-empty 'body'" in out
    _zero_disk(vault_dir, ledger_conn, *before)


def test_no_entry_for_unknown_or_retired_verbs(vault_dir, ledger_conn):
    """Envelope half, post-split (spec D1/D6): there is no tool surface for
    unknown or retired verbs — the family registers exactly the five live
    names; the envelope gate itself lives in services.create (test_proposals.
    py::test_create_unknown_type_rejected) and the retired redirects are
    MCP-only (test_mcp_gate.py)."""
    from server.agent.tools import TOOL_REGISTRY
    for ghost in ("propose", "bogus_verb", "link", "correction", "archive"):
        assert ghost not in TOOL_REGISTRY
    assert ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


def test_bgagent_privilege_escalation_rejected_zero_disk(vault_dir, ledger_conn):
    """The plan's named case: a bgagent-style role carrying an auto-tier
    verbs whitelist tries a review-tier verb (errata). Privilege is
    checked at the top of _execute (payload shape is L1), and the error
    names the allowed verbs so the model can self-correct. Zero writes,
    no suggestions/."""
    before = _snapshot(vault_dir, ledger_conn)
    out = _call(ProposeErrataTool, vault_dir,
                {"target": "notes/test.md", "section": "## A",
                 "section_revised": "the revised section text",
                 "contradiction": "c", "rationale": "r",
                 "excerpts": [{"path": "notes/a.md", "quote": "q", "label": "甲"},
                              {"path": "notes/b.md", "quote": "q2", "label": "乙"}]},
                verbs=("entity_index", "relatedness"))
    assert "your role cannot propose" in out
    assert "entity_index" in out and "relatedness" in out
    _zero_disk(vault_dir, ledger_conn, *before)


# ── audit object 1b: verbatim message grid (schema functions, [r1 P2-1]) ──
#
# parse_payload / check_source_refs carry the exact write-entry wording —
# this is what the MCP channel (the tool surface's L1 layer shares the same
# validators) returns. Each row = (type, input, expected substring); full
# strings verbatim from the pre-split _validate_payload.

@pytest.mark.parametrize("type_,payload,needle", [
    ("entity_index", None, "Error: entity_index requires a payload dict {entity, attrs}"),
    ("entity_index", {"entity": "   ", "attrs": {"f": "v"}},
     "Error: entity_index payload requires a non-empty 'entity' field"),
    ("entity_index", {"entity": "e", "value": "prose"},
     "Error: entity_index payload must use the structured shape "
     "{entity, attrs: {field: value}} — the v1 prose shape "
     "{entity, value} is rejected (D7: values are fields, not narrative)"),
    ("entity_index", {"entity": "e", "attrs": {}},
     "Error: entity_index payload requires a non-empty 'attrs' dict {field: scalar value}"),
    ("entity_index", {"entity": "e", "attrs": {"k": ""}},
     "Error: entity_index payload attrs['k'] must be a non-empty scalar "
     "(prose values are forbidden — attrs are fields, not narrative)"),
    ("entity_index", {"entity": "e", "attrs": {"k": ["a"]}},
     "Error: entity_index payload attrs['k'] must be a scalar "
     "(str/int/float/bool), got list — nested structures and prose are "
     "forbidden (D7: attrs are fields, not narrative)"),
    ("relatedness", None,
     "Error: relatedness requires a payload with a non-empty 'target' (the note this one relates to)"),
    ("relatedness", {"target": " "},
     "Error: relatedness requires a payload with a non-empty 'target' (the note this one relates to)"),
    ("summary", None, "Error: summary requires a payload dict with 'form' and 'body'"),
    ("summary", {}, "Error: summary payload requires 'form': 'cache' or 'report'"),
    ("summary", {"form": "bogus", "body": "b"},
     "Error: summary payload requires 'form': 'cache' or 'report'"),
    ("summary", {"form": "cache", "body": ""},
     "Error: summary cache form requires a non-empty 'body' (the summary text)"),
    ("summary", {"form": "report", "body": ""},
     "Error: summary report form requires a non-empty 'body'"),
    ("summary", {"form": "report", "body": "b"},
     "Error: summary report form requires a non-empty 'assertions' list "
     "[{text, refs}] — every assertion carries its own source refs (D8)"),
    ("summary", {"form": "report", "body": "b", "assertions": []},
     "Error: summary report form requires a non-empty 'assertions' list "
     "[{text, refs}] — every assertion carries its own source refs (D8)"),
    ("summary", {"form": "report", "body": "b", "assertions": ["x"]},
     "Error: summary assertion #0 must be a dict {text, refs}"),
    ("summary", {"form": "report", "body": "b", "assertions": [{"text": " ", "refs": ["a"]}]},
     "Error: summary assertion #0 requires a non-empty 'text'"),
    ("summary", {"form": "report", "body": "b", "assertions": [{"text": "t", "refs": ["  "]}]},
     "Error: summary assertion #0 requires non-empty 'refs' "
     "(vault-relative paths supporting this assertion — a report "
     "assertion without refs is rejected, D8)"),
    ("errata", None,
     "Error: errata requires a payload dict "
     "{target, contradiction, excerpts: [{path, quote, label}], rationale}"),
    ("errata", {"contradiction": "c", "candidate": "k", "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q"}, {"path": "b", "quote": "q2"}]},
     "Error: errata payload requires a non-empty 'target' field"),
    ("errata", {"target": "   ", "contradiction": "c", "candidate": "k",
                "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q"}, {"path": "b", "quote": "q2"}]},
     "Error: errata payload requires a non-empty 'target' field"),
    ("errata", {"target": "notes/test.md", "section": ["## A"],
                "section_revised": "the revised section text",
                "contradiction": "c", "candidate": "k", "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q"}, {"path": "b", "quote": "q2"}]},
     "Error: errata payload requires a non-empty string 'section' "
     "(document-level erratum is no longer supported — empty or omitted "
     "section is rejected at proposal time; route document-level "
     "corrections to the supersession/rewrite channel)"),
    ("errata", {"target": "notes/test.md", "section": "",
                "section_revised": "the revised section text",
                "contradiction": "c", "candidate": "k", "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q"}, {"path": "b", "quote": "q2"}]},
     "Error: errata payload requires a non-empty string 'section' "
     "(document-level erratum is no longer supported — empty or omitted "
     "section is rejected at proposal time; route document-level "
     "corrections to the supersession/rewrite channel)"),
    # section 缺省（旧形态文档级勘误）→ 同拒（开问 9 裁决）
    ("errata", {"target": "notes/test.md",
                "section_revised": "the revised section text",
                "contradiction": "c", "candidate": "k", "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q"}, {"path": "b", "quote": "q2"}]},
     "Error: errata payload requires a non-empty string 'section' "
     "(document-level erratum is no longer supported — empty or omitted "
     "section is rejected at proposal time; route document-level "
     "corrections to the supersession/rewrite channel)"),
    # 旧形态 payload（无 section_revised）→ 拒（兼容性断裂有意，§3.1）
    ("errata", {"target": "notes/test.md", "section": "## A",
                "contradiction": "c", "candidate": "k", "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q"}, {"path": "b", "quote": "q2"}]},
     "Error: errata payload requires a non-empty 'section_revised' field"),
    ("errata", {"target": "notes/test.md", "section": "## A",
                "section_revised": "  ",
                "contradiction": "c", "candidate": "k", "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q"}, {"path": "b", "quote": "q2"}]},
     "Error: errata payload requires a non-empty 'section_revised' field"),
    ("errata", {"target": "notes/test.md", "section": "## A",
                "section_revised": "the revised section text",
                "contradiction": "", "candidate": "k",
                "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q"}, {"path": "b", "quote": "q2"}]},
     "Error: errata payload requires a non-empty 'contradiction' field"),
    ("errata", {"target": "notes/test.md", "section": "## A",
                "section_revised": "the revised section text",
                "contradiction": "c", "candidate": "k",
                "rationale": "",
                "excerpts": [{"path": "a", "quote": "q"}, {"path": "b", "quote": "q2"}]},
     "Error: errata payload requires a non-empty 'rationale' field"),
    ("errata", {"target": "notes/test.md", "section": "## A",
                "section_revised": "the revised section text",
                "contradiction": "c", "candidate": "k",
                "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q"}]},
     "Error: errata payload requires 'excerpts': a list of at least 2 "
     "entries [{path, quote, label}] — one per contradicting passage "
     "(a single excerpt is a claim, not a contradiction)"),
    ("errata", {"target": "notes/test.md", "section": "## A",
                "section_revised": "the revised section text",
                "contradiction": "c", "candidate": "k",
                "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q", "label": "甲"}, "x"]},
     "Error: errata excerpt #1 must be a dict {path, quote, label}"),
    ("errata", {"target": "notes/test.md", "section": "## A",
                "section_revised": "the revised section text",
                "contradiction": "c", "candidate": "k",
                "rationale": "r",
                "excerpts": [{"path": "", "quote": "q"}, {"path": "b", "quote": "q2"}]},
     "Error: errata excerpt #0 requires a non-empty 'path'"),
    ("errata", {"target": "notes/test.md", "section": "## A",
                "section_revised": "the revised section text",
                "contradiction": "c", "candidate": "k",
                "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q", "label": "甲"},
                             {"path": "b", "quote": "  "}]},
     "Error: errata excerpt #1 requires a non-empty 'quote' (the verbatim passage)"),
    # R2（spec 2026-12-11 §3.1）：label 必填非空；contradiction 仍必填非空
    # （句数不校验——多句过闸钉在 test_parse_payload_errata_contradiction_
    # not_sentence_count_validated）
    ("errata", {"target": "notes/test.md", "section": "## A",
                "section_revised": "the revised section text",
                "contradiction": "c", "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q"},
                             {"path": "b", "quote": "q2", "label": "乙"}]},
     "Error: errata excerpt #0 requires a non-empty 'label'"),
    ("errata", {"target": "notes/test.md", "section": "## A",
                "section_revised": "the revised section text",
                "contradiction": "c", "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q", "label": "  "},
                             {"path": "b", "quote": "q2", "label": "乙"}]},
     "Error: errata excerpt #0 requires a non-empty 'label'"),
    ("errata", {"target": "notes/test.md", "section": "## A",
                "section_revised": "the revised section text",
                "rationale": "r",
                "excerpts": [{"path": "a", "quote": "q", "label": "甲"},
                             {"path": "b", "quote": "q2", "label": "乙"}]},
     "Error: errata payload requires a non-empty 'contradiction' field"),
    ("reminder", None,
     "Error: reminder requires a payload with a non-empty 'body' (the reminder text)"),
    ("reminder", {"body": "  "},
     "Error: reminder requires a payload with a non-empty 'body' (the reminder text)"),
])
def test_parse_payload_error_strings_verbatim(type_, payload, needle):
    """[r1 P2-1] 文案钉：schema 层每个错误串与拆分前 _validate_payload 逐字
    一致（全等，非子串）。"""
    parsed, err = parse_payload(type_, payload)
    assert parsed is None and err is not None
    assert err == needle


def test_parse_payload_scalar_strictness_no_lax_coercion():
    """禁止 lax 强转：bool 先判（True 是标量不是 int 报错）；"42" 不被当 int
    拒、原样透传；标量全型通过。"""
    parsed, err = parse_payload(
        "entity_index",
        {"entity": "e", "attrs": {"flag": True, "n": 42, "x": 1.5, "s": "ok", "num": "42"}})
    assert err is None
    assert parsed["attrs"] == {"flag": True, "n": 42, "x": 1.5, "s": "ok", "num": "42"}


@pytest.mark.parametrize("type_,needle", [
    ("entity_index", "Error: entity_index requires at least one source_ref "
     "(the user note the entity is drawn from)"),
    ("relatedness", "Error: relatedness requires at least one source_ref "
     "(the note the relation is observed from)"),
    ("summary", "Error: summary requires at least one source_ref (the note being summarized)"),
    ("errata", "Error: errata requires at least one source_ref (both sides of the "
     "contradiction — a contradiction card without provenance cannot be reviewed)"),
])
def test_check_source_refs_messages_verbatim(type_, needle):
    assert check_source_refs(type_, []) == needle
    assert check_source_refs(type_, ["notes/test.md"]) is None


def test_check_source_refs_reminder_exempt():
    """reminder 是唯一不要求 source_refs 的动词（SOURCE_REF_REQUIRED 契约）。"""
    assert check_source_refs("reminder", []) is None


# ── audit object 2: trusted stamps (structural half) ─────────────────────

def test_envelope_args_surface_has_no_actor_or_run_id():
    """Actor and run_id cannot be forged by the model: every family tool's
    argument schema exposes exactly the four content fields (title required
    at the pydantic layer; plan 2026-11-26; spec 2026-11-26 §3.2).
    (The stamping half — ctx values winning on the landed record — is
    pinned in test_proposals.py::test_propose_success_auto_and_review
    and test_mcp_gate.py::test_mcp_propose_creates_stamped_record.)"""
    for tool_cls in _TOOL_BY_TYPE.values():
        assert set(tool_cls.args_model.model_fields) == {
            "payload", "source_refs", "title", "justification"}, tool_cls


# ── audit object 4: channel surface (composite check) ────────────────────

def test_channel_surface_mcp_writes_rejected(vault_dir):
    """MCP channel, composite: the main-area rule (McpExternalGate — flat-
    refuse since the 2026-12-07 zone retirement; the old vault-invariant
    SuggestionsGate is gone) is applied by validate_tool_call — every
    external write is refused with a pointer at the propose tool, and reads
    pass. (Existing rows: test_mcp_gate.py and
    test_proposals.py::test_write_doc_into_suggestions_no_longer_rejected;
    this makes the audit matrix row self-contained.)"""
    policy = ChannelPolicy(vault_dir, gates=(McpExternalGate(),))

    err_main = validate_tool_call(
        "write_doc", {"path": "notes/x.md", "content": "x"}, policy)
    assert err_main is not None and "NOT performed" in err_main
    assert "propose tool" in err_main

    err_buffer = validate_tool_call(
        "write_doc", {"path": "suggestions/2026-11-02_audit_x.md",
                      "content": "x"}, policy)
    assert err_buffer is not None and "propose" in err_buffer

    assert not (vault_dir / "suggestions").is_dir()

    # The same policy lets the read through — the gate is write-scoped.
    assert validate_tool_call("read_doc", {"path": "notes/x.md"}, policy) is None


# ── errata 活跃态查重闸（2026-12-26 修订，spec 2026-12-09 §3.1 修订记录）──
#
# 实例 = vault issue 2026-12-26：proofreader 就同一矛盾先后产出 #141/#143
# 两条近似重复 errata，双双被驳回——同 (target, section) 无查重拦截。闸落
# services.proposals.create() 单点：非终态既有 errata 同 (target, section)
# → ValueError（错误串含既有 #id + status；MCP/agent 双通道经既有
# ValueError→Error 路径透传，勿逐通道改）。终态集（merged/rejected/
# expired/failed/malformed）不拦——驳回后再提放行（否则 vault 侧修正永远
# 进不来）。判据：target 精确字符串匹配 + section 经 errata_span.
# norm_heading_text 归一（与命中校验同口径——「## 五、X」vs「五、X」判
# 同节）；跨 actor 也拦（硬闸不看 actor，跨 actor 重复由此兜底）。

def _errata_payload(target="notes/dup.md", section="## A"):
    """合法 ErrataPayload 形态（过 pydantic L1 + create 直调均可用）。"""
    return {
        "target": target,
        "section": section,
        "section_revised": "the revised section text",
        "contradiction": "c",
        "rationale": "r",
        "excerpts": [{"path": "notes/a.md", "quote": "q", "label": "甲"},
                     {"path": "notes/b.md", "quote": "q2", "label": "乙"}],
    }


def _seed_active_errata(vault_dir, ledger_conn, *, actor="proofreader",
                        target="notes/dup.md", section="## A"):
    """建一条 errata 并驱动至 awaiting_review（review-tier 开放态）。"""
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor=actor, run_id="r-dup",
        source_refs=[target], justification="j",
        payload=_errata_payload(target=target, section=section))
    proposals.process_proposal(ledger_conn, vault_dir, rec["id"], actor=actor)
    return proposals.record(ledger_conn, rec["id"])


def test_errata_duplicate_active_same_section_rejected(vault_dir, ledger_conn):
    """重复活跃 errata（同 target+section）→ ValueError 含既有 #id + status
    + target + section，零新增行。"""
    first = _seed_active_errata(vault_dir, ledger_conn)
    before = ledger_conn.execute(
        "SELECT COUNT(*) FROM proposals").fetchone()[0]
    with pytest.raises(ValueError) as exc:
        proposals.create(
            ledger_conn, vault_dir, "errata", actor="consolidator",
            run_id="r-dup2", source_refs=["notes/dup.md"], justification="j",
            payload=_errata_payload())
    msg = str(exc.value)
    assert f"#{first['id']}" in msg            # 既有提案 id 在错误串
    assert first["status"] in msg              # 既有状态在错误串
    assert "notes/dup.md" in msg and "## A" in msg
    assert ledger_conn.execute(
        "SELECT COUNT(*) FROM proposals").fetchone()[0] == before


def test_errata_duplicate_after_rejected_allowed(vault_dir, ledger_conn):
    """终态（rejected）→ 放行：驳回后再提同节勘误必须可进（否则 vault 侧
    修正永远进不来）。"""
    first = _seed_active_errata(vault_dir, ledger_conn)
    proposals.advance(ledger_conn, vault_dir, first["id"], "rejected",
                      actor="human", reject_reason="not for me")
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-dup3", source_refs=["notes/dup.md"], justification="j",
        payload=_errata_payload())
    assert rec["status"] == "pending"


@pytest.mark.parametrize("drive", [
    pytest.param([("adopted", "human"), ("merged", "executor")], id="merged"),
    pytest.param([("rejected", "human")], id="rejected"),
    pytest.param([("expired", "system")], id="expired"),
])
def test_errata_terminal_statuses_never_block(vault_dir, ledger_conn, drive):
    """终态集不拦（状态机可达形态：merged/rejected/expired）——终态化后
    同节新提案放行。"""
    first = _seed_active_errata(vault_dir, ledger_conn)
    for status, actor in drive:
        proposals.advance(ledger_conn, vault_dir, first["id"], status,
                          actor=actor)
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-dup4", source_refs=["notes/dup.md"], justification="j",
        payload=_errata_payload())
    assert rec["status"] == "pending"


def test_errata_failed_terminal_never_block(vault_dir, ledger_conn):
    """failed 终态不拦（failed 只能从 processing/adopted 进入——单独摆）。"""
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-dup5", source_refs=["notes/dup.md"], justification="j",
        payload=_errata_payload())
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing",
                      actor="proofreader")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "failed",
                      actor="executor", reject_reason="boom")
    again = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-dup6", source_refs=["notes/dup.md"], justification="j",
        payload=_errata_payload())
    assert again["status"] == "pending"


def test_errata_malformed_terminal_never_block(vault_dir, ledger_conn):
    """malformed 终态不拦（状态机无 malformed 入边——直插摆形态）。"""
    import json
    import time
    now = time.time()
    ledger_conn.execute(
        "INSERT INTO proposals (type, actor, run_id, status, payload, "
        "source_refs, justification, reject_reason, created_at, updated_at, "
        "merged_at, title) VALUES ('errata', 'proofreader', 'r-mal', "
        "'malformed', ?, '[]', 'j', '', ?, ?, '', '')",
        (json.dumps(_errata_payload()), now, now))
    ledger_conn.commit()
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-dup7", source_refs=["notes/dup.md"], justification="j",
        payload=_errata_payload())
    assert rec["status"] == "pending"


def test_errata_heading_prefix_normalized_still_blocks(vault_dir, ledger_conn):
    """节归一钉（norm_heading_text 单一源，与命中校验同口径）：「## 五、X」
    vs「五、X」判同节仍拦；反向（存量裸文本、新提案带前缀）同拦；级别
    漂移（## vs ###）归一后同文亦拦（查重按文本，不按级别）。"""
    first = _seed_active_errata(vault_dir, ledger_conn, section="## 五、X")
    for bare in ("五、X", "### 五、X"):
        with pytest.raises(ValueError) as exc:
            proposals.create(
                ledger_conn, vault_dir, "errata", actor="proofreader",
                run_id="r-dup8", source_refs=["notes/dup.md"],
                justification="j", payload=_errata_payload(section=bare))
        assert f"#{first['id']}" in str(exc.value)
    # 反向：存量裸文本 → 新提案「##」前缀同拦
    second = _seed_active_errata(vault_dir, ledger_conn, section="乙节")
    with pytest.raises(ValueError) as exc2:
        proposals.create(
            ledger_conn, vault_dir, "errata", actor="proofreader",
            run_id="r-dup9", source_refs=["notes/dup.md"],
            justification="j", payload=_errata_payload(section="## 乙节"))
    assert f"#{second['id']}" in str(exc2.value)


def test_errata_duplicate_cross_actor_blocked(vault_dir, ledger_conn):
    """跨 actor 也拦：proofreader 的活跃勘误挡住 mcp/consolidator 的同节
    新提案（硬闸不看 actor——#141/#143 类跨通道重复由此兜底）。"""
    first = _seed_active_errata(vault_dir, ledger_conn, actor="proofreader")
    for actor in ("mcp", "consolidator"):
        with pytest.raises(ValueError) as exc:
            proposals.create(
                ledger_conn, vault_dir, "errata", actor=actor,
                run_id=f"r-dup-{actor}", source_refs=["notes/dup.md"],
                justification="j", payload=_errata_payload())
        assert f"#{first['id']}" in str(exc.value)


def test_errata_different_section_allowed(vault_dir, ledger_conn):
    """不同 section → 放行（查重键 = (target, section) 二元组）。"""
    _seed_active_errata(vault_dir, ledger_conn, section="## A")
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-dup10", source_refs=["notes/dup.md"], justification="j",
        payload=_errata_payload(section="## B"))
    assert rec["status"] == "pending"


def test_errata_different_target_allowed(vault_dir, ledger_conn):
    """同 target 不同 section 与不同 target 同 section 均放行（精确匹配）。"""
    _seed_active_errata(vault_dir, ledger_conn, target="notes/dup.md",
                        section="## A")
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-dup11", source_refs=["notes/other.md"], justification="j",
        payload=_errata_payload(target="notes/other.md", section="## A"))
    assert rec["status"] == "pending"


def test_errata_dedup_defensive_no_locator(vault_dir, ledger_conn):
    """防御形态：无 target/section 定位符的载荷（直调 create 的 legacy
    形态）两侧都跳过闸——存量无定位符记录不拦新提案，新提案无定位符不
    误拦不崩溃。"""
    proposals.create(
        ledger_conn, vault_dir, "errata", actor="x", run_id="r-dup12",
        source_refs=["notes/a.md"], justification="j",
        payload={"contradiction": "c"})
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-dup13", source_refs=["notes/dup.md"], justification="j",
        payload=_errata_payload())
    assert rec["status"] == "pending"
    rec2 = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-dup14", source_refs=["notes/dup.md"], justification="j",
        payload=None)
    assert rec2["status"] == "pending"


def test_errata_duplicate_tool_channel_error_passthrough(vault_dir,
                                                         ledger_conn):
    """agent 工具通道透传钉：create() 的 ValueError 经 _ProposeToolBase.
    _execute 既有路径变 Error 串（勿逐通道改——钉住透传不破）+ 零落盘。"""
    (vault_dir / "notes" / "dup.md").write_bytes(
        b"# Dup\n\n## A\n\nold body\n")
    ctx = ToolContext(vault_dir=vault_dir, write_source="agent",
                      run_id="r-dup-tool", ledger_conn=ledger_conn)
    args = {"title": "dup", "payload": _errata_payload(),
            "source_refs": ["notes/dup.md"], "justification": "j"}
    out1 = ProposeErrataTool().call(args, ctx)
    assert out1.startswith("proposal #")
    first_id = proposals.scan(ledger_conn)[0]["id"]
    out2 = ProposeErrataTool().call(
        {**args, "title": "dup-2"}, ctx)
    assert out2.startswith("Error:")
    assert f"#{first_id}" in out2
    assert len(proposals.scan(ledger_conn)) == 1  # 被拒零新增行
