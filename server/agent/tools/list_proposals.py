"""list_proposals tool: read-only listing of the proposal channel (v2a⑤).

Final-review collaboration (invariant 9): the main agent surveys the
proposal state the same way the console does — ``proposals.scan`` plus
in-memory type/actor filters. READ-ONLY: no state transition, no write.
Output is a compact JSON list (id/type/status/actor/created/
reject_reason), capped at 20 entries with a count hint on truncation.
"""
from __future__ import annotations

import json
from datetime import datetime

from pydantic import BaseModel, Field

from ...services.proposals import StatusEnum

from .tool import Tool, ToolContext


class ListProposalsArgs(BaseModel):
    """读提案通道账本（只读）。按日期/状态/类型/actor 过滤；返回最新在前（最新必在窗内），附 by_status 全量计数摘要。查「待我处理」用 status="awaiting_review"。查「待仓库修订」用 status="repo_pending"。"""
    status: StatusEnum | None = Field(
        default=None,
        description='按状态过滤（合法值见 enum）。查待人工裁决队列用 awaiting_review；查待仓库修订（镜像勘误）用 repo_pending；查待复审用 conflict。',
    )
    type: str | None = Field(
        default=None,
        description="Filter by proposal type: entity_index | relatedness | summary | errata | reminder",
    )
    actor: str | None = Field(
        default=None,
        description="Filter by the actor that produced the record (e.g. a background-agent alias)",
    )
    since: str | None = Field(
        default=None,
        description='时间过滤："5m"/"1h"/"2d" 或 ISO 日期（如 "2026-11-24"），只返回该时刻之后创建的记录',
    )


class ListProposalsTool(Tool):
    name = "list_proposals"
    args_model = ListProposalsArgs
    permission = "allow"

    def _execute(self, args, ctx: ToolContext) -> str:
        from ...services.proposals import scan

        conn = ctx.ledger_conn
        if conn is None:
            return "Error: proposal database unavailable (server DB not initialized)"

        def _clean(v: str | None) -> str | None:
            if isinstance(v, str) and (v.strip().lower() == "none" or v.strip() == ""):
                return None
            return v

        status = _clean(args.status)
        type_ = _clean(args.type)
        actor = _clean(args.actor)
        since_raw = _clean(args.since)

        since_ts = 0.0
        if since_raw is not None:
            from ..validate import parse_since
            since_ts = parse_since(since_raw)
            if not since_ts:
                return (f"Error: bad since '{since_raw}' — use \"5m\"/\"1h\"/\"2d\" "
                        f"or an ISO date like \"2026-11-24\"")

        recs = scan(conn, status.value if status is not None else None)
        if type_ is not None:
            recs = [r for r in recs if r["type"] == type_]
        if actor is not None:
            recs = [r for r in recs if r["actor"] == actor]
        if since_ts:
            recs = [r for r in recs if r["created_at"] >= since_ts]

        # 审计 #13：最新在前——积压超窗时保新弃旧（旧序截掉头部恰好丢最新）。
        recs = sorted(recs, key=lambda r: (r["created_at"], r["id"]), reverse=True)

        # by_status 摘要按过滤后全集（截断前）计数——一次调用给全貌。
        by_status: dict[str, int] = {}
        for r in recs:
            by_status[r["status"]] = by_status.get(r["status"], 0) + 1

        items = [
            {
                "id": r["id"], "type": r["type"],
                "status": r["status"], "actor": r["actor"],
                "created": datetime.fromtimestamp(r["created_at"]).strftime("%Y-%m-%d"),
                "reject_reason": r["reject_reason"],
            }
            for r in recs[:20]
        ]
        out = json.dumps(items, ensure_ascii=False)
        out += f" — by_status={json.dumps(by_status, ensure_ascii=False)}"
        if len(recs) > 20:
            out += f" — {len(recs)} total, showing first 20 by newest"
        ctx.last_meta = {"count": len(recs)}
        return out
