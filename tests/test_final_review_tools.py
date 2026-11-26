"""v2a⑤ 协同终审四工具：与控制台同 decide 单路径 + 红线三条（不变量 9）。"""
import json
import time

from server.agent.tools import TOOL_REGISTRY
from server.agent.tools.adopt_proposal import AdoptProposalArgs
from server.agent.tools.reject_proposal import RejectProposalArgs
from server.agent.tools.get_proposal import GetProposalArgs, GetProposalTool
from server.agent.tools.list_proposals import ListProposalsArgs, ListProposalsTool
from server.agent.tools.tool import ToolContext
from server.services import proposals


def _awaiting(ledger_conn, vault_dir):
    rec = proposals.create(ledger_conn, vault_dir, "summary", actor="consolidator",
                           run_id="r1", source_refs=["notes/a.md"],
                           justification="请采纳此总结", payload={"form": "cache", "body": "b"})
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing", actor="executor")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "awaiting_review", actor="executor")
    return rec


def test_registry_has_four_final_review_tools():
    for name in ("list_proposals", "get_proposal", "adopt_proposal", "reject_proposal"):
        assert name in TOOL_REGISTRY, f"missing tool: {name}"


def test_no_batch_adopt_code_path(ledger_conn, vault_dir):
    """红线 3 静态断言：adopt/reject 参数面只有单 id（无 ids/批量字段）。"""
    for model in (AdoptProposalArgs, RejectProposalArgs):
        fields = set(model.model_fields)
        assert "ids" not in fields and "batch" not in fields, fields
        assert "id" in fields


def test_adopt_writes_human_receipt(ledger_conn, vault_dir):
    """不变量 9：对话渠道 adopt 的 transitions 行 = actor human + via: 主agent 回执。"""
    rec = _awaiting(ledger_conn, vault_dir)
    ctx = ToolContext(vault_dir=vault_dir, write_source="human", run_id="", verbs=None,
                    ledger_conn=ledger_conn)
    out = TOOL_REGISTRY["adopt_proposal"]._execute(
        AdoptProposalArgs(id=rec["id"], note="ok"), ctx)
    assert "adopted" in out
    row = ledger_conn.execute(
        "SELECT actor, reason FROM proposal_transitions WHERE proposal_id = ? "
        "ORDER BY id DESC LIMIT 1", (rec["id"],)).fetchone()
    assert row["actor"] == "human"
    assert "via: 主agent" in row["reason"]


def test_get_proposal_carries_attribution(ledger_conn, vault_dir):
    """红线 2：justification 区块原样引用 + 标注生成角色。"""
    rec = _awaiting(ledger_conn, vault_dir)
    ctx = ToolContext(vault_dir=vault_dir, write_source="human", run_id="", verbs=None,
                    ledger_conn=ledger_conn)
    out = GetProposalTool()._execute(GetProposalArgs(id=rec["id"]), ctx)
    data = json.loads(out)
    assert data["justification"]["text"] == "请采纳此总结"
    assert data["justification"]["by"] == "consolidator"


# ── list_proposals 升级（审计 #13）：since / 最新在前 / by_status 摘要 ──

def _lctx(ledger_conn, vault_dir):
    return ToolContext(vault_dir=vault_dir, write_source="agent", run_id="",
                       verbs=None, ledger_conn=ledger_conn)


def _seed_backlog(ledger_conn, vault_dir, n_old=2, n_recent=22):
    """n_old 条造旧（10 天前），n_recent 条近期（now-60s 起每分钟递增一条，
    最后一条时间最大 = 全库最新）。"""
    now = time.time()
    for _ in range(n_old):
        proposals.create(ledger_conn, vault_dir, "reminder", actor="consolidator",
                         run_id="old", source_refs=["个人记忆.md"],
                         justification="old", payload={"body": "b"},
                         now=now - 10 * 86400)
    ids = []
    for i in range(n_recent):
        rec = proposals.create(ledger_conn, vault_dir, "reminder", actor="consolidator",
                               run_id="new", source_refs=["个人记忆.md"],
                               justification="new", payload={"body": "b"},
                               now=now - 60 * (n_recent - i))
        ids.append(rec["id"])
    return ids  # ids[-1] = 全库 created_at 最新


def test_list_proposals_since_and_newest_first(ledger_conn, vault_dir):
    """核心回归：积压超 20 时，无过滤/带 since 返回的前 20 条必须是最新 20 条。"""
    ids = _seed_backlog(ledger_conn, vault_dir)
    ctx = _lctx(ledger_conn, vault_dir)
    out = ListProposalsTool()._execute(
        ListProposalsArgs(status=None, type=None, actor=None, since="24h"), ctx)
    assert "by_status=" in out
    head = out.split(" — ")[0]
    items = json.loads(head)
    assert len(items) == 20  # 截断仍在，但保新弃旧
    assert {it["id"] for it in items} == set(ids[-20:])
    assert items[0]["id"] == ids[-1]  # 最新在前，恰不被截掉


def test_list_proposals_since_malformed_rejected(ledger_conn, vault_dir):
    _seed_backlog(ledger_conn, vault_dir, n_old=0, n_recent=1)
    ctx = _lctx(ledger_conn, vault_dir)
    out = ListProposalsTool()._execute(
        ListProposalsArgs(status=None, type=None, actor=None, since="24hh"), ctx)
    assert out.startswith("Error:")


def test_list_proposals_empty_shape(ledger_conn, vault_dir):
    """空结果形状：空列表 + by_status 摘要在场，不崩不吞。"""
    ctx = _lctx(ledger_conn, vault_dir)
    out = ListProposalsTool()._execute(
        ListProposalsArgs(status="awaiting_review", type=None, actor=None, since=None), ctx)
    assert out.startswith("[]")
    assert "by_status=" in out


def test_get_proposal_exposes_failure_reason(ledger_conn, vault_dir):
    """failed 提案的可操作失败原因（executor 落 reject_reason）必须从
    get_proposal 出口可见——提案戳共审链路的天然下钻口不得比
    list_proposals 少键（问管家排查模版句的数据支撑）。"""
    rec = proposals.create(ledger_conn, vault_dir, "relatedness", actor="consolidator",
                           run_id="r9", source_refs=["notes/a.md"],
                           justification="j", payload={"target": "notes/b.md"})
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing", actor="executor")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "failed", actor="executor",
                      reject_reason="boom: 目标端点缺失")
    ctx = ToolContext(vault_dir=vault_dir, write_source="agent", run_id="",
                      verbs=None, ledger_conn=ledger_conn)
    data = json.loads(GetProposalTool()._execute(GetProposalArgs(id=rec["id"]), ctx))
    assert data["status"] == "failed"
    assert "boom: 目标端点缺失" in data["reject_reason"]
