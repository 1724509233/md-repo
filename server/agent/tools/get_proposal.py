"""get_proposal tool: the review-summary read of one proposal record (v2a⑤).

Red line 2 / invariant 9 (the speaker must not be confused): the output
carries only the *attribution framework* — the justification block is
quoted verbatim with the producing actor labeled — and a ``risk`` null
placeholder the main agent fills in conversation (marked as its own
output). The tool never writes an assessment of its own.
"""
from __future__ import annotations

import json

from pydantic import BaseModel, Field

from .tool import Tool, ToolContext


class GetProposalArgs(BaseModel):
    """Read one proposal record as a review summary (attribution frame)."""
    id: int = Field(description="The proposal record id (see list_proposals)")


class GetProposalTool(Tool):
    name = "get_proposal"
    args_model = GetProposalArgs
    permission = "allow"

    def _execute(self, args, ctx: ToolContext) -> str:
        from ...services.proposals import record

        conn = ctx.ledger_conn
        if conn is None:
            return "Error: proposal database unavailable (server DB not initialized)"

        rec = record(conn, args.id)
        if rec is None:
            return f"Error: proposal #{args.id} not found. Use list_proposals to see current records."

        out = {
            "id": rec["id"],
            "type": rec["type"],
            "status": rec["status"],
            "justification": {
                "text": rec["justification"],  # verbatim — never reworded
                "by": rec["actor"],
                "by_note": f"以下由 {rec['actor']} 生成",  # attribution frame only
            },
            "payload": rec["payload"],
            "source_refs": rec["source_refs"],
            # failed/rejected 的可操作原因（executor 失败时 park 的 str(e)；
            # 与 list_proposals 同键——提案戳共审链路下钻口不得少键）
            "reject_reason": rec["reject_reason"],
            "risk": None,  # placeholder: the main agent fills this in itself
        }
        ctx.last_meta = {"id": rec["id"], "status": rec["status"]}
        return json.dumps(out, ensure_ascii=False)
