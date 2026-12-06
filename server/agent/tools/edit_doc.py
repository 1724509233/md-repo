"""edit_doc tool."""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from ...core.privacy import detect_privacy_refs, is_privacy
from .tool import DocTool, ToolContext, _check_md_path


class EditDocArgs(BaseModel):
    """Replace exact text in a document. The old_string must match exactly once in the file. Use this for small edits instead of rewriting the whole document. old_string must be the RAW file text: read_doc numbers its output lines as `N: ` — omit that line-number prefix when quoting content."""
    path: str = Field(description="Relative path")
    old_string: str = Field(description="Exact RAW file text to find (must be unique in the file). Omit read_doc's line-number prefixes, such as `1: ` — match the file content, not the numbered display.")
    new_string: str = Field(description="Replacement text (empty string deletes the matched text)")

    @field_validator("path")
    @classmethod
    def validate_path(cls, v): return _check_md_path(v)


class EditDocTool(DocTool):
    name = "edit_doc"
    args_model = EditDocArgs
    permission = "ask"

    def _missing_message(self, path: str, lookup) -> str:
        """Anti-cementation wording: never recreate from memory, verify first."""
        if lookup is None:
            return DocTool.edit_not_found_no_history(path)
        kind, value = lookup
        if kind == "moved":
            return DocTool.edit_not_found_moved(path, value)
        return DocTool.edit_not_found_deleted(path, DocTool._relative_time(value))

    def _execute(self, args, ctx: ToolContext) -> str:
        from ...services.snapshots import capture, discard, finalize, gc_after_capture, hash_bytes
        from ...vault.fs.vault_ops import edit_file
        from ...services import ledger

        fp = ctx.vault_dir / args.path
        if not fp.is_file():
            return self._file_not_found_hint(args.path, ctx.db_conn)
        # suggestions/ 不变量校验已收拢到 SuggestionsGate（validate 阶段）。

        # 可逆层（P1）：写入前捕获全文 pre-image；edit_file 失败（未找到/
        # 多义）时丢弃该快照，不占用/替换本文件的活 pre-image 槽位。
        conn = ctx.ledger_conn
        snap = None
        if conn is not None:
            snap = capture(conn, ctx.vault_dir, args.path, "update",
                           ctx.write_source, run_id=ctx.run_id)
        result = edit_file(ctx.vault_dir, args.path, args.old_string, args.new_string)
        if result.startswith("Error"):
            # 失败路径零记账（无写盘，无 registry 残留）
            if conn is not None:
                discard(conn, ctx.vault_dir, snap)
            return result
        digest = hash_bytes(fp.read_bytes())
        if conn is not None:
            finalize(conn, snap, digest)
            gc_after_capture(conn, ctx.vault_dir)
        # 新约定：change_log 行必须在 tool_result SSE 前入库（UI 快路径
        # loadDocs 得 200）；skip 标记使 watcher 事件记零行，恰好一行。
        # index conn 与 ledger conn 独立解析（与 write/delete 同口径）。
        index_conn = ctx.db_conn
        if index_conn is not None:
            ledger.record(index_conn, ctx.vault_dir, args.path, "modified",
                          ctx.write_source, new_hash=digest, batch_id=ctx.run_id)
        ctx.last_meta = {"from": len(args.old_string), "to": len(args.new_string)}
        # 保存引用警告（spec §2.6）：成功路径、非隐私目标、new_string 显式
        # 引用隐私目录 → 尾部 advisory；错误路径已在上面返回（零 advisory）。
        privacy_dirs = ctx.privacy.dirs if ctx.privacy is not None else ()
        if privacy_dirs and not is_privacy(privacy_dirs, args.path):
            refs = detect_privacy_refs(args.new_string, privacy_dirs)
            if refs:
                result += "\nwarning: content references private paths: " + ", ".join(refs)
        return result
