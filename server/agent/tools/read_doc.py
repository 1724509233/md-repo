"""read_doc tool."""
from __future__ import annotations

import time

from pydantic import BaseModel, Field, field_validator

from .tool import DocTool, ToolContext, _check_md_path


class ReadDocArgs(BaseModel):
    """Read a markdown document. By default returns the full content. Use offset/limit to read a specific line range (e.g. after an edit failure, re-read the affected section). Each returned content line is prefixed with its absolute line number as `N: ` (e.g. `1: `); strip the prefix before editing."""
    path: str = Field(description="Relative path, e.g. 'notes/Skill-Scanner.md'")
    offset: int = Field(default=1, description="Line number to start from (1-indexed). Default 1.")
    limit: int | None = Field(default=None, description="Number of lines to read. Default: all remaining lines.")
    include_invalidated: bool = Field(default=False, description="Read a document marked invalidated_at: False (default) excludes it with an error; True reads it with an invalidated notice line")

    @field_validator("path")
    @classmethod
    def validate_path(cls, v): return _check_md_path(v)


class ReadDocTool(DocTool):
    name = "read_doc"
    args_model = ReadDocArgs

    @staticmethod
    def read_offset_exceeds(offset: int, total: int) -> str:
        return f"Error: offset {offset} exceeds file length ({total} lines). Use read_doc with offset <= {total}."

    @staticmethod
    def invalidated_excluded() -> str:
        """默认排除文案（spec §5：agent 面对 invalidated 硬过滤——红线 4 工具层
        正解，保护不靠提示词）。消息唯一构建源（agent/MCP 两面共用，防文案漂移）。"""
        return ("Error: document marked invalidated — excluded by default on the agent surface. "
                "Pass include_invalidated=true to read it explicitly.")

    def _execute(self, args, ctx: ToolContext) -> str:
        from ...vault.db.file_index import get_invalidated_flags
        from ...vault.orchestration.supersession import (
            echo_line,
            invalidated_on_disk,
            resolve_chain,
            supersession_states,
        )

        fp = ctx.vault_dir / args.path
        if not fp.is_file():
            return self._file_not_found_hint(args.path, ctx.db_conn)
        # 取代消费（spec §5，红线 4 工具层正解）：invalidated 硬过滤先行——默认
        # 排除（保护不靠提示词），include_invalidated 显式读取。裁决双路径：
        # files 行先（索引投影），无行/conn 未接线 → 盘上法源重读（读面不信
        # 缓存；Task 4 语义分离——批量面 fail-open 信索引，单路径面不信）。
        conn = ctx.db_conn
        row_flag = (get_invalidated_flags(conn, [args.path]).get(args.path)
                    if conn is not None else None)
        invalidated = (row_flag if row_flag is not None
                       else invalidated_on_disk(ctx.vault_dir, args.path))
        if invalidated and not args.include_invalidated:
            return self.invalidated_excluded()
        content = fp.read_bytes().decode("utf-8", errors="replace")
        lines = content.splitlines(keepends=True)
        total = len(lines)
        offset = max(int(args.offset), 1)
        limit = args.limit
        if limit is not None:
            limit = int(limit)
        if offset > total:
            return self.read_offset_exceeds(offset, total)
        if limit is not None:
            selected = lines[offset - 1: offset - 1 + limit]
        else:
            selected = lines[offset - 1:]

        # Number every line with its ABSOLUTE line number (offset-aware),
        # mirroring OpenChamber's read tool: "{n}: {line}". Applied to both
        # the full and the partial/truncated branch (single `text` builder).
        def _numbered(lineno: int, line: str) -> str:
            body = line.rstrip("\r\n")
            return f"{lineno}: {body}{line[len(body):]}"

        numbered = [_numbered(offset + i, ln) for i, ln in enumerate(selected)]

        # Truncate by char budget (tail truncation, no partial lines).
        # Budget applies to the DISPLAYED (numbered) text — a true output cap.
        char_count = 0
        cut = len(numbered)
        truncated = False
        for i, line in enumerate(numbered):
            char_count += len(line)
            if char_count > ctx.read_doc_max_chars:
                cut = i
                truncated = True
                break

        shown_lines = numbered[:cut]
        end_line = offset + len(shown_lines) - 1

        text = "".join(shown_lines)

        # UI side-channel: structured read facts for the chat summary (→ SSE meta).
        full = not truncated and offset == 1 and len(selected) == total
        ctx.last_meta = {
            "start": offset,
            "end": end_line,
            "total": total,
            "truncated": truncated,
            "chars": len(content),
            "full": full,
            # The retrieved document path (citation grounding, spec 2026-11-13
            # §5.2 D9): the runtime lifts it into the session evidence set.
            "paths": [args.path],
        }
        # 取代回显（裁决④：降档不剔除——唯一细节仍可达）：通知行插在 File
        # 头行之后、<content> 之前（full/截断两分支同插）；措辞逐字来自 helper
        # （echo_line + resolve_chain display），勿手拼。conn 未接线 → 无 states，
        # 回显 fail-open（search_docs 同形态）。
        notices: list[str] = []
        if invalidated:
            notices.append("[已标记失效（invalidated_at）]")
        if conn is not None:
            st = supersession_states(conn, ctx.vault_dir, [args.path])[args.path]
            if st.superseded:
                chain = resolve_chain(conn, ctx.vault_dir, args.path)
                notices.append(f"[{echo_line(st)}] 链：{chain['display']}")
        notice_block = "".join(f"\n{n}" for n in notices)

        if full:
            return f"File: {args.path} ({total} lines, {len(content)} chars){notice_block}\n<content>\n{text}</content>"

        header = f"File: {args.path} (lines {offset}-{end_line} of {total})"
        if truncated:
            remaining = len(selected) - cut
            next_offset = offset + cut
            header += f"\n[truncated — {remaining} more lines, use read_doc with offset={next_offset} to continue]"
        return f"{header}{notice_block}\n<content>\n{text}</content>"

    def on_success(self, args: dict, result: str, ctx: ToolContext) -> None:
        """Track the read timestamp for change detection (doc-path reminder)."""
        path = args.get("path")
        if path and ctx.last_read_ts is not None:
            ctx.last_read_ts[path] = time.time()
