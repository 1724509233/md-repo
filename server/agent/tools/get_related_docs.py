"""get_related_docs tool."""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from .tool import Tool, ToolContext, _check_md_path

# Legal filter values (user ruling 2026-12-23 = direction + types). The three
# user-layer edge types + the machine-layer type — "relatedness" IS the
# machine-layer selector (no separate layer param, per the ruling). Bare
# "related" here is the frontmatter related-edge type only (the GLOSSARY
# 三义警告: the tool/endpoint namesake stays generic, the edge type stays
# specific).
RELATED_TYPES = ("wikilink", "tag", "related", "relatedness")
DIRECTIONS = ("in", "out")


class GetRelatedDocsArgs(BaseModel):
    """Get documents linked to the given document via [[wikilinks]], #tags, or frontmatter related field, plus machine-suggested relations the agent discovered (via relatedness). Use for relationship/exploration queries."""
    path: str = Field(description="Document path, e.g. 'notes/fastapi.md'")
    direction: str | None = Field(
        default=None,
        description='Edge-direction filter: "in" = documents that link TO this one (backlinks); "out" = documents this one links to; omit or "none" = both directions (default). Machine suggestions are unordered pairs — always returned regardless of direction.',
    )
    types: str | None = Field(
        default=None,
        description='Comma-separated subset of edge types to keep: wikilink, tag, related, relatedness (relatedness = the machine-suggestion layer). Omit or "none" = all types (default).',
    )

    @field_validator("path")
    @classmethod
    def validate_path(cls, v): return _check_md_path(v)


class GetRelatedDocsTool(Tool):
    name = "get_related_docs"
    args_model = GetRelatedDocsArgs

    @staticmethod
    def related_no_file(path: str) -> str:
        return f"Error: file not found: {path}. Use list_files to find the correct path."

    @staticmethod
    def related_no_links(path: str) -> str:
        return (f"No related documents for {path}. The file has no [[wikilinks]] or #tags and "
                f"no machine-suggested relations. "
                f"Tip: use search_docs to find related content by keyword.")

    @staticmethod
    def invalid_direction(value: str) -> str:
        """消息唯一构建源（agent/MCP 两面共用；invalid_recall_tier 同款惯例）。"""
        return f'Error: invalid direction "{value}". Use one of: {", ".join(DIRECTIONS)}.'

    @staticmethod
    def invalid_type(value: str) -> str:
        """消息唯一构建源（agent/MCP 两面共用；合法值随 RELATED_TYPES）。"""
        return f'Error: invalid type "{value}". Use one of: {", ".join(RELATED_TYPES)}.'

    @staticmethod
    def format_two_layer(path: str, results: list[dict]) -> str:
        """Two-layer output — 唯一构建源（agent 工具 _execute + MCP handler
        共用，invalid_recall_tier 同款防漂移纪律）。用户层在前、机器建议层在
        后（layer order = demotion；机器层内 derived 沉底——顺序由
        graph_get_related_with_machine 排好，此处只渲染）。"""
        user = [r for r in results if r["layer"] == "user"]
        machine = [r for r in results if r["layer"] == "machine"]
        lines: list[str] = []
        if user:
            lines.append("Your links:")
            lines += [f"  {r['path']} (via {r['type']}, score {r['score']:.2f})"
                      for r in user]
        if machine:
            lines.append("Machine suggestions (via relatedness — agent-discovered, "
                         "not yet in the document):")
            lines += [
                f"  {r['path']} (basis: {r['basis']})" if r["basis"]
                else f"  {r['path']}"
                for r in machine
            ]
        return f"Related documents for {path}:\n" + "\n".join(lines)

    def _execute(self, args, ctx: ToolContext) -> str:
        from ...vault.db.graph_sql import graph_get_related_with_machine

        direction, types, err = parse_related_filters(args.direction, args.types)
        if err is not None:
            return err

        fp = ctx.vault_dir / args.path
        if not fp.is_file():
            return self.related_no_file(args.path)

        privacy_dirs = ctx.privacy.dirs if ctx.privacy is not None else ()
        results = graph_get_related_with_machine(
            ctx.db_conn, ctx.ledger_conn, ctx.vault_dir, args.path, hops=1,
            privacy_dirs=privacy_dirs, direction=direction, types=types)
        if not results:
            # meta.paths = surfaced paths (citation grounding, spec 2026-11-13
            # §5.2 D9); empty on no links.
            ctx.last_meta = {"count": 0, "paths": []}
            return self.related_no_links(args.path)

        # meta.paths = every surfaced path (user + machine layers) — the runtime
        # lifts them into the session citation-grounding set (spec §5.2 D9).
        ctx.last_meta = {"count": len(results), "paths": [r["path"] for r in results]}
        return self.format_two_layer(args.path, results)


def _clean_filter(v: str | None) -> str | None:
    """list_proposals 惯例："none"/"" 归 None（无过滤）。"""
    if isinstance(v, str) and (v.strip().lower() == "none" or v.strip() == ""):
        return None
    return v


def parse_related_filters(direction: str | None,
                          types: str | None) -> tuple[str | None,
                                                      frozenset[str] | None,
                                                      str | None]:
    """Normalize + validate the two filter params — 唯一构建源 for both faces
    (agent tool ``_execute`` + MCP handler), 防语义校验漂移.

    Returns ``(direction, types, error)``: ``direction`` ∈ {None, "in", "out"}
    (case-sensitive, search_docs tier 惯例); ``types`` None (no filter) or a
    non-empty frozenset of legal values (comma-separated, whitespace-tolerant,
    empty item = 非法); ``error`` non-None = reject string verbatim (lists
    the legal values, invalid_* 同款文案).
    """
    d = _clean_filter(direction)
    if d is not None and d not in DIRECTIONS:
        return None, None, GetRelatedDocsTool.invalid_direction(d)
    t = _clean_filter(types)
    if t is None:
        return d, None, None
    items = [x.strip() for x in t.split(",")]
    bad = next((x for x in items if x not in RELATED_TYPES), None)
    if bad is not None:
        return None, None, GetRelatedDocsTool.invalid_type(bad)
    return d, frozenset(items), None
