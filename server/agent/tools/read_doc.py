"""read_doc tool."""
from __future__ import annotations

import re
import time

from pydantic import BaseModel, Field, field_validator

from .tool import DocTool, ToolContext, _check_md_path

# ATX heading（与 segmenter.segment_markdown 同款 `^(#{1,6})\s+(.+)$`）——
# 勘误注入的锚扫描用。read_doc.py 本地（MCP 同源若需，届时上提 orchestration）。
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")


def _norm_heading_text(raw: str) -> str:
    """heading 行 / section 值 → 归一 heading 文本（机械精确比对，不模糊）。

    section 字段自由形态（ErrataPayload 只约束 str）：heading 行形态 ``"## A"``、
    裸文本 ``"A"``、面包屑 ``"A > B"``（segments heading_path 形态，spec §6.1）
    → 先剥 heading 前缀、再取最深段。两侧经同一函数归一，形态收敛同串
    （heading 名自带 " > " 时两侧同取最深段，亦收敛）。"""
    text = raw.strip()
    m = _HEADING_RE.match(text)
    if m:
        text = m.group(2).strip()
    return text.rsplit(" > ", 1)[-1].strip()


def _section_last_line(lines: list[str], start: int, end: int) -> int:
    """``[start, end)`` 内最后非空行（0-based）；无则 start（heading 行本身）。"""
    last = start
    for i in range(start + 1, end):
        if lines[i].strip():
            last = i
    return last


def _find_section_insert_at(lines: list[str], section: str) -> int | None:
    """勘误块应插入的绝对行索引（插入该行之后）；None = 锚未定位。

    扫描规则：跳过首部 frontmatter 块（YAML 里 ``#`` 注释非 heading）；
    同名 heading 多个 → 首个 wins（确定性）；节边界 = 下一个同级或更高级
    heading（exclusive——子节属本节）；注入点 = 节内最后非空行之后（补丁
    贴着内容）。None = section 空（文档级勘误）或 heading 找不到（改名/
    删除）→ 调用方降档文末（§6.2 机械降档，非淘汰——非 R4 所禁存活校验）。"""
    want = _norm_heading_text(section)
    if not want:
        return None
    n = len(lines)
    start = 0
    if lines and lines[0].strip() == "---":
        for j in range(1, n):
            if lines[j].strip() == "---":
                start = j + 1
                break
        # 无闭合行 = frontmatter 畸形：从头扫（退化形态，不猜）
    target_idx = -1
    target_level = 0
    for i in range(start, n):
        m = _HEADING_RE.match(lines[i].rstrip("\r\n"))
        if not m:
            continue
        if target_idx < 0:
            if _norm_heading_text(lines[i]) == want:
                target_idx = i
                target_level = len(m.group(1))
        elif len(m.group(1)) <= target_level:
            return _section_last_line(lines, target_idx, i)
    if target_idx < 0:
        return None
    return _section_last_line(lines, target_idx, n)


def _errata_verdict_lines(vault_dir, card_path: str) -> list[str] | None:
    """卡 ``## 裁决`` 节的非空行（现行值法源——卡正文人所有，照读不加工）。

    卡不在盘/不可读 → None（调用方跳过该卡——投影行可能陈旧，fail-open）；
    无裁决节 → ``[]``（块降为声明+卡指针，卡本体仍可达）。"""
    fp = vault_dir / card_path
    if not fp.is_file():
        return None
    try:
        content = fp.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None
    lines = content.splitlines()
    start = -1
    level = 0
    for i, ln in enumerate(lines):
        m = _HEADING_RE.match(ln)
        if m and _norm_heading_text(ln) == "裁决":
            start = i
            level = len(m.group(1))
            break
    if start < 0:
        return []
    out: list[str] = []
    for ln in lines[start + 1:]:
        m = _HEADING_RE.match(ln)
        if m and len(m.group(1)) <= level:
            break
        if ln.strip():
            out.append(ln.strip())
    return out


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
        from ...vault.db.errata_sql import errata_for_target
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

        # 勘误内联注入（spec §6.2，读面第一个消费者）：errata_for_target →
        # 每卡块注入目标节之后（补丁贴着被修内容）。与取代横幅（头部通知、
        # <content> 之前）同文件两机制——不混同：横幅是 notice，勘误块是
        # body 内容（编号行之间、不带行号）。
        #
        # best-effort 粒度（用户已确认块级粒度——已知交互非 bug，preflight
        # 2026-12-08）：全文读必覆盖注入点；行段读（offset/limit）仅在行段
        # 覆盖注入点时得注入；字符预算截断先于注入点 → 补丁不达。
        #
        # 措辞声明效力序（§6.2，数据语义非提示词约束——红线 4 边界评审已
        # 确认）：「以下为已确权勘误，效力先于正文」。锚失效（节改名/删除）
        # → 文末机械降档 +「锚点未定位」标注（非 R4 所禁存活校验子系统）；
        # 卡正文保留引文摘录供人工核对锚漂移。文档级勘误（section 空）落
        # 文末但无锚标注（本无锚可声明）。conn 未接线 → fail-open 无注入
        # （取代回显同形态）。
        #
        # grounded 证据集扩展（spec 2026-12-04 §6.2 连带必修）：实际注入的
        # 勘误卡路径——meta["paths"] 随目标文档一并上报，运行体既有机制
        # （meta.paths → agent.evidence_paths）收录，agent 引勘误现行值时
        # citation grounded（修「无事实依据」误报放大）。只计实际注入的块：
        # best-effort（行段读/截断）未达注入点 → 卡内容未进上下文 → 不 lift
        # （证据集 = 实际呈现，非投影行全集；egress touched 同口径——表有行
        # ⇔ 内容真进了模型上下文）。
        injected_cards: list[str] = []
        if conn is not None:
            injections: list[tuple[int, list[str], str]] = []
            # 表不承诺次序——(section, card_path) 升序确定输出（消费方不得
            # 依赖行序，errata_for_target 契约）。
            for row in sorted(errata_for_target(conn, args.path),
                              key=lambda r: (r["section"], r["card_path"])):
                verdict = _errata_verdict_lines(ctx.vault_dir, row["card_path"])
                if verdict is None:
                    continue   # 卡不在盘/不可读：投影行可能陈旧，跳过（fail-open）
                section = row["section"] or ""
                at = _find_section_insert_at(lines, section)
                head = ["[以下为已确权勘误，效力先于正文]"]
                if at is None:
                    # 锚降档（§6.2）：文末。声明了节却找不到 → 「锚点未定位」
                    # 标注点名声明节；文档级（section 空）无标注。
                    if section.strip():
                        head.append(f'[锚点未定位——节 "{section}" '
                                    "已改名或删除，注入文末]")
                    at = total - 1
                block_lines = head + verdict + [
                    f"[勘误卡 {row['card_path']}（矛盾摘录与证据附录见卡）]"]
                # 每行自带换行：shown_lines 元素各保行尾（_numbered），
                # "".join 不补分隔——无换行则块与相邻行熔合（评审
                # Important #1，fix round 1）。
                block = [ln + "\n" for ln in block_lines]
                injections.append((at, block, row["card_path"]))
            injections.sort(key=lambda ib: ib[0])
            shift = 0
            for at, block, card_path in injections:
                pos = at - (offset - 1)   # 绝对行 → numbered 列表位
                if pos < 0 or pos >= len(numbered) or pos >= cut:
                    continue   # 注入点在行段之外/被截断切走：best-effort 不注入
                at_idx = pos + 1 + shift
                shown_lines[at_idx:at_idx] = block
                shift += len(block)
                injected_cards.append(card_path)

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
            # Injected errata card paths join (spec 2026-12-04 §6.2): the
            # card's verdict content entered the context with the block, so
            # citing the erratum's current value via the card is grounded too
            # (dedup: a self-targeting card must not double-stamp).
            "paths": list(dict.fromkeys([args.path, *injected_cards])),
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
