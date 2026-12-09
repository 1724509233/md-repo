"""search_docs tool."""
from __future__ import annotations

import logging

from pydantic import BaseModel, Field

from .tool import Tool, ToolContext

logger = logging.getLogger("md-vault.agent")


class SearchDocsArgs(BaseModel):
    """Segments-based search using FTS5 + jieba. Returns XML-structured results with file paths, scores, and segment content."""
    query: str = Field(description="Search keywords")
    top_k: int = Field(default=5, description="Number of files to return")
    expand: bool = Field(default=True, description="Include segment content (False for location-only)")
    recall: str = Field(default="strict", description="Recall tier: strict (maximal keywords in one section), near (keywords within 5 words in one section), relaxed (keywords may span sections of the same doc), fuzzy (partial/prefix match, OR semantics)")
    include_superseded: bool = Field(default=True, description="Include documents superseded by newer ones: True (default) keeps them but demotes them below current docs with a supersession echo; False excludes them")
    include_invalidated: bool = Field(default=False, description="Include documents marked invalidated_at: False (default) hard-filters them out; True recalls them like normal results")


# Auto-escalation chain (spec §5.2): strict → near → relaxed.
# fuzzy is never auto-run — it only executes when explicitly requested.
ESCALATION_CHAIN = ("strict", "near", "relaxed")


def _log_recall(ctx: ToolContext, query: str, tier: str, results: list) -> None:
    """Ledger this search in recall telemetry (memory-runtime v2).

    Called after the escalation chain settles — including the zero-hit path,
    which is the failed-recall signal. Never raises: telemetry must not
    change the tool result.
    """
    from ...vault.db import recall as recall_db

    conn = ctx.db_conn
    if conn is None:
        return
    try:
        recall_db.log_query(conn, ctx.write_source, query, tier, results,
                            ctx.session_id or None)
    except Exception:
        # fail-open + 日志可见（spec 2026-11-13 §4.3, D17）：异常必须留痕，
        # 带 source/query/档位上下文。
        logger.exception(
            "recall telemetry failed for search_docs "
            "(source=%s query=%r tier=%s)", ctx.write_source, query, tier)


class SearchDocsTool(Tool):
    name = "search_docs"
    args_model = SearchDocsArgs

    @staticmethod
    def fts_syntax_error(query: str) -> str:
        return f'Error: invalid search query "{query}". Avoid special characters (", *, (, ), AND, OR, NOT). Use plain keywords.'

    @staticmethod
    def search_no_match(query: str) -> str:
        # 机器区盲区声明（2026-12-03 待办缺口 2 读面）：index/ 与点前缀目录
        # 不入索引（_iter_vault_md / is_hidden_content 排除），零命中不能反推
        # 这些区无内容——前两句保持逐字稳定（MCP 面 alias 同函数 + 既有钉）。
        return (f'No match for "{query}". Try recall="fuzzy" for partial/prefix matching, '
                f'remove one keyword at a time, or use list_files to browse. '
                f'Note: the machine zone (index/ and dot-prefixed directories) is not '
                f'indexed and cannot be searched — a zero match does not mean content '
                f'there is absent.')

    @staticmethod
    def invalid_recall_tier(tier: str) -> str:
        """消息唯一构建源（agent/MCP 两面共用，防文案漂移；MCP 面 alias 同 fts_syntax_error）。"""
        return f'Error: invalid recall tier "{tier}". Use one of: strict, near, relaxed, fuzzy.'

    def _execute(self, args, ctx: ToolContext) -> str:
        import html as _html

        from ...ai import rag_search
        from ...vault.orchestration.supersession import (
            demote_results,
            echo_line,
            filter_invalidated,
            resolve_chain,
            supersession_states,
        )

        expand = args.expand
        tier = args.recall
        if tier not in ("strict", "near", "relaxed", "fuzzy"):
            return self.invalid_recall_tier(tier)
        # 隐私读边界（spec 2026-11-18 §2.3）：名单由通道注入的 ctx.privacy
        # 现读（mtime 活视图）；None/空 = () 惰性，SQL 子句整体缺席。
        privacy_dirs = ctx.privacy.dirs if ctx.privacy is not None else ()
        try:
            results = rag_search(str(ctx.vault_dir), args.query, top_k=args.top_k, expand=expand, recall=tier,
                                 privacy_dirs=privacy_dirs)
            # Auto-escalation: walk the chain forward from the requested tier
            # (strict → near → relaxed); fuzzy is never auto-run.
            while not results and tier in ESCALATION_CHAIN:
                idx = ESCALATION_CHAIN.index(tier)
                if idx + 1 >= len(ESCALATION_CHAIN):
                    break
                tier = ESCALATION_CHAIN[idx + 1]
                results = rag_search(str(ctx.vault_dir), args.query, top_k=args.top_k, expand=expand, recall=tier,
                                     privacy_dirs=privacy_dirs)
        except Exception as e:
            if "syntax error" in str(e).lower() or "fts5" in str(e).lower():
                return self.fts_syntax_error(args.query)
            raise
        _log_recall(ctx, args.query, tier, results)
        # 取代消费（spec §5，红线 4 工具层正解）：台账已记**原始**结果——
        # 呈现层降档/过滤不回头改账。db_conn 未接线 → states 空：helper 的
        # fail-open 面（路径不在 states → 过滤/降档原样保留），零扰动。
        conn = ctx.db_conn
        states = (supersession_states(conn, ctx.vault_dir,
                                      [r["path"] for r in results])
                  if conn is not None else {})
        # invalidated 硬过滤（include=True 时 helper 原样返回——返回值勿就地变更）
        results = filter_invalidated(results, states,
                                     include=args.include_invalidated)
        if not args.include_superseded:
            results = [r for r in results
                       if not (states.get(r["path"]) is not None
                               and states[r["path"]].superseded)]
        # meta.paths = the surfaced document paths (UI side-channel; the
        # runtime lifts them into the session citation-grounding set, spec
        # 2026-11-13 §5.2 D9). Never enters the LLM channel (the result string
        # is the only thing appended to agent.messages). 搜索零命中与过滤后
        # 全空同走 no-match 文案（过滤后为空由调用方走文案——helper 契约）。
        if not results:
            ctx.last_meta = {"count": 0, "paths": []}
            return self.search_no_match(args.query)
        # 确定性降档：被取代者沉底（不剔除——唯一细节仍可达）
        results = demote_results(results, states)
        # meta 用最终呈现序（降档后），非原始 score 序
        ctx.last_meta = {"count": len(results),
                         "paths": [r["path"] for r in results]}
        lines = [f'<results count="{len(results)}" query="{_html.escape(args.query, quote=False)}" tier="{tier}">']
        for r in results:
            lines.append(f'  <result path="{_html.escape(r["path"], quote=False)}" score="{r["score"]:.2f}">')
            st = states.get(r["path"])
            if st is not None and st.superseded:
                # 首子元素回显：措辞逐字来自 helper（echo_line/resolve_chain
                # display），勿手拼；html.escape 同既有形态（quote=False）。
                chain = resolve_chain(conn, ctx.vault_dir, r["path"])
                echo = f"{echo_line(st)}｜链：{chain['display']}"
                lines.append(
                    f'    <supersession>{_html.escape(echo, quote=False)}</supersession>')
            for seg in r["segments"]:
                heading = _html.escape(seg["heading_path"], quote=False) if seg["heading_path"] else ""
                kind = seg["kind"]
                if expand and seg["content"]:
                    content = _html.escape(seg["content"].replace("\n", " "), quote=False)
                    lines.append(f'    <segment heading="{heading}" kind="{kind}">{content}</segment>')
                else:
                    lines.append(f'    <segment heading="{heading}" kind="{kind}"/>')
            lines.append('  </result>')
        lines.append('</results>')
        return "\n".join(lines)
