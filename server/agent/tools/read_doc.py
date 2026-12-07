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

    @field_validator("path")
    @classmethod
    def validate_path(cls, v): return _check_md_path(v)


class ReadDocTool(DocTool):
    name = "read_doc"
    args_model = ReadDocArgs

    @staticmethod
    def read_offset_exceeds(offset: int, total: int) -> str:
        return f"Error: offset {offset} exceeds file length ({total} lines). Use read_doc with offset <= {total}."

    def _execute(self, args, ctx: ToolContext) -> str:
        fp = ctx.vault_dir / args.path
        if not fp.is_file():
            return self._file_not_found_hint(args.path, ctx.db_conn)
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
        text = "".join(shown_lines)
        end_line = offset + len(shown_lines) - 1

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
        if full:
            return f"File: {args.path} ({total} lines, {len(content)} chars)\n<content>\n{text}</content>"

        header = f"File: {args.path} (lines {offset}-{end_line} of {total})"
        if truncated:
            remaining = len(selected) - cut
            next_offset = offset + cut
            header += f"\n[truncated — {remaining} more lines, use read_doc with offset={next_offset} to continue]"
        return f"{header}\n<content>\n{text}</content>"

    def on_success(self, args: dict, result: str, ctx: ToolContext) -> None:
        """Track the read timestamp for change detection (doc-path reminder)."""
        path = args.get("path")
        if path and ctx.last_read_ts is not None:
            ctx.last_read_ts[path] = time.time()
