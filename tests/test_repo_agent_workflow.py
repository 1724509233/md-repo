import pytest
from pydantic import ValidationError

from server.agent.tools.list_proposals import ListProposalsArgs
from server.mcp_server import _mcp_get_proposal, _mcp_list_proposals
from server.services import proposals
from server.services.proposals import STATUS_ORDER, StatusEnum


def test_status_enum_mirrors_status_order():
    # 派生钉：态变没同步枚举即红（根治手写枚举漂移）
    assert set(StatusEnum.__members__) == set(STATUS_ORDER)


def test_status_enum_values_are_state_names():
    assert StatusEnum.repo_pending.value == "repo_pending"
    assert StatusEnum.merged.value == "merged"
    assert StatusEnum.conflict.value == "conflict"


def test_list_proposals_status_coerces_to_enum():
    args = ListProposalsArgs(status="repo_pending")
    assert args.status.value == "repo_pending"  # coerce 成 StatusEnum


def test_list_proposals_rejects_invalid_status():
    # Review Focus #1：非法 status → 校验错（非静默空）
    with pytest.raises(ValidationError):
        ListProposalsArgs(status="not_a_state")


# ── Task 3: MCP list_proposals + get_proposal（只读工具）──────────────────
# Harness 照 tests/test_mcp_writes.py：直接调模块级 _mcp_* helper（不走 MCP
# 协议）+ conftest fixtures；seed 照 tests/test_proposals.py（proposals.create
# + advance 摆出目标态）。

ERRATA_PAYLOAD = {
    "target": "notes/test.md",
    "section": "Test note",
    "section_current": "the current section text",
    "section_revised": "the revised section text",
    "contradiction": "c",
    "rationale": "r",
    "excerpts": [{"path": "notes/a.md", "quote": "q", "label": "甲"}],
}


def _seed(vault_dir, ledger_conn, type="errata", payload=None):
    """Seed 一条 pending 提案（test_proposals.py 的 _create 摆法）。"""
    return proposals.create(
        ledger_conn, vault_dir, type, actor="mcp", run_id="",
        source_refs=["notes/test.md"], justification="seed",
        payload=payload if payload is not None else {},
    )


def _drive_to(vault_dir, ledger_conn, rec_id, target):
    """pending → processing → adopted → target（test_proposals.py 的
    _drive_executor_state 摆法）。"""
    proposals.advance(ledger_conn, vault_dir, rec_id, "processing", actor="t")
    proposals.advance(ledger_conn, vault_dir, rec_id, "adopted", actor="t")
    return proposals.advance(ledger_conn, vault_dir, rec_id, target,
                             actor="executor")


def test_mcp_list_proposals_filters_repo_pending(vault_dir, ledger_conn):
    # seed：一条 repo_pending + 一条 awaiting_review（照 test_proposals.py 摆法）
    _drive_to(vault_dir, ledger_conn,
              _seed(vault_dir, ledger_conn, payload=ERRATA_PAYLOAD)["id"],
              "repo_pending")
    rec2 = _seed(vault_dir, ledger_conn, type="summary",
                 payload={"form": "cache", "body": "b"})
    proposals.process_proposal(ledger_conn, vault_dir, rec2["id"], actor="t")
    out = _mcp_list_proposals(ledger_conn, status="repo_pending")
    assert "repo_pending" in out           # 命中 repo_pending
    assert "awaiting_review" not in out    # awaiting_review 被滤掉


def test_mcp_list_proposals_empty_hint(ledger_conn):
    out = _mcp_list_proposals(ledger_conn, status="merged")  # 账里无 merged
    assert out  # 非裸错/裸 []；明确空提示（Review Focus #4）
    assert out.strip() != "[]"  # 「非裸 []」钉死（注释要求的具体形态）


def test_mcp_get_proposal_full_payload(vault_dir, ledger_conn):
    eid = _seed(vault_dir, ledger_conn, payload=ERRATA_PAYLOAD)["id"]
    out = _mcp_get_proposal(ledger_conn, eid)
    assert "section_revised" in out  # 完整 payload
    assert "the revised section text" in out  # payload 原文完整可见（非仅键名）
    assert "justification" in out  # spec §3.1：justification 字段在（final review fix）


def test_mcp_get_proposal_non_errata(vault_dir, ledger_conn):
    sid = _seed(vault_dir, ledger_conn, type="summary",
                payload={"form": "cache", "body": "the cache body"})["id"]
    out = _mcp_get_proposal(ledger_conn, sid)
    assert "payload" in out  # 原样返、不 KeyError（Review Focus #3）
    assert "the cache body" in out  # 非 errata payload 同样完整可见


def test_mcp_proposal_tools_read_only(vault_dir, ledger_conn, db_conn):
    # Review Focus：零写——change_log 无新增（change_log 在 db_conn/index.db）
    # seed 一条 repo_pending errata：两工具走成功路径（非仅错误路径）零写
    _drive_to(vault_dir, ledger_conn,
              _seed(vault_dir, ledger_conn, payload=ERRATA_PAYLOAD)["id"],
              "repo_pending")
    before = db_conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0]
    out_list = _mcp_list_proposals(ledger_conn, status="repo_pending")
    out_get = _mcp_get_proposal(ledger_conn, 1)
    assert "repo_pending" in out_list and "section_revised" in out_get
    assert db_conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0] == before


def test_mcp_proposal_tools_ledger_unavailable():
    # ledger_conn is None → 明确错串（仿 _mcp_propose 的 None 处理），非裸 raise
    assert _mcp_list_proposals(None, status="repo_pending").startswith("Error")
    assert _mcp_get_proposal(None, 1).startswith("Error")
