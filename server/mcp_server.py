"""MCP stdio server exposing md-vault as agent memory."""
from __future__ import annotations

import hmac
import logging
import os
import sys
import threading
from pathlib import Path

# Config auto-discovery: CWD → project root
def _find_config() -> Path:
    cwd = Path.cwd() / "config.yaml"
    if cwd.is_file():
        return cwd
    project_root = Path(__file__).parent.parent / "config.yaml"
    if project_root.is_file():
        return project_root
    raise FileNotFoundError("config.yaml not found in CWD or project root")

from server.agent.policy import WriteGate, _extract_paths
from server.agent.tools import TOOL_REGISTRY
from server.agent.tools.read_doc import ReadDocTool
from server.agent.tools.edit_doc import EditDocTool
from server.agent.tools.search_docs import SearchDocsTool
from server.agent.tools.get_related_docs import GetRelatedDocsTool

# StatusEnum rides at module level (not function-local like the other
# services imports): the MCP list_proposals wrapper's annotation
# (`StatusEnum | None`) is resolved by the tool decorator's pydantic schema
# build against the MODULE globals (PEP 563 string annotations) — a
# main()-local import would NameError at registration. Zero extra cost:
# server.agent.tools → list_proposals already imports it top-level.
from server.services.proposals import StatusEnum

_read_doc_tool = ReadDocTool()
_edit_doc_tool = EditDocTool()
search_no_match = SearchDocsTool.search_no_match
fts_syntax_error = SearchDocsTool.fts_syntax_error
invalid_recall_tier = SearchDocsTool.invalid_recall_tier
related_no_file = GetRelatedDocsTool.related_no_file
related_no_links = GetRelatedDocsTool.related_no_links
# Two-layer output 唯一构建源（与 agent 工具 _execute 共用，防文案漂移）。
format_two_layer = GetRelatedDocsTool.format_two_layer


def _resolve_mcp_auth(env_token: str, config_token: str) -> bool:
    """Resolve MCP write-channel authentication (user decision 2026-11-17).

    The stdio process's env token (``MD_VAULT_MCP_WRITE_TOKEN``) and the
    configured ``mcp.write_token`` must BOTH be non-empty and equal
    (constant-time compare — never a plain ``==`` on secrets). Two empty
    tokens must NOT authenticate: no config token = the write channel is
    closed, even when the env var is unset/empty too. Comparison runs on
    UTF-8 encoded bytes — ``compare_digest`` on str raises TypeError for
    non-ASCII tokens.
    """
    if not env_token or not config_token:
        return False
    return hmac.compare_digest(env_token.encode("utf-8"),
                               config_token.encode("utf-8"))


class McpExternalGate(WriteGate):
    """Channel rule (MCP only): the main memory area is read-only for
    external agents (memory-runtime v2 immune pipeline, physical isolation).

    Replaces ``_gate_external_write``; injected via
    ``ChannelPolicy(gates=...)``. The protocol-guidance error wording is the
    contract with external LLMs — it points at the propose tool as the
    proposal channel (the channel lands no file: proposal records live in
    the ledger only, D25 zero file-landing). Read tools are no-ops
    (validate_tool_call invokes gates for every tool). The gate is always
    installed — no config flag removes it; the auth state only flips its
    verdict (below).

    Authenticated mode (user decision 2026-11-17): when the stdio process
    presented the write token (``_resolve_mcp_auth``), the gate passes ask
    tools through — the main memory area becomes writable over MCP. The
    default (unauthenticated) behavior: read-only + propose — a flat
    refusal of every path-naming ask call (the old proposal-zone exception
    died with the zone, spec 2026-12-07 区退役). VAULT_GATES (PrivacyGate)
    still apply unconditionally inside validate_tool_call in every auth
    state; proposals stay ledger-only by construction (a hallucinated
    direct write into the retired zone name lands an orphan dir — the
    accepted residual risk, spec 2026-12-07 §5).
    """

    name = "mcp_external"

    def __init__(self, authenticated: bool = False):
        self._authenticated = authenticated

    def check(self, tool_name: str, args: dict, policy) -> str | None:
        if self._authenticated:
            return None  # authenticated: ask tools pass (VAULT_GATES still apply)
        tool = TOOL_REGISTRY.get(tool_name)
        if tool is None or tool.permission != "ask":
            return None  # reads are not gated
        # Flat refusal (spec 2026-12-07 zone retirement): the old "first
        # segment == proposal zone" exception died with the zone — ANY ask
        # call naming a path is refused. The propose tool takes no path
        # args, so it passes — consistent with the guidance below.
        if _extract_paths(args):
            return (
                "Error: the main memory area is read-only for external agents — "
                "this write was NOT performed. To propose a change, use the "
                "propose tool (e.g. type 'errata' with payload {target, section, "
                "section_revised, contradiction, rationale, excerpts: [{path, quote, "
                "label}]} to surface a contradiction, or type 'relatedness' with "
                "payload {target} to suggest a relation); proposal records live in "
                "the ledger only (no file; see server/services/proposals.py)."
            )
        return None


def _mcp_write(vault_dir: Path, db_conn, path: str, content: str) -> str:
    """The MCP channel's write_doc body (R1, P2): the external write goes
    through the same reversibility layer as the agent channel — the full
    pre-image is captured BEFORE the write (create class: no pre-image
    bytes, just the row); a failed write drops the capture (no residue).
    Mirrors ``server/agent/tools/write_doc.py`` (actor="mcp", no run stamp
    — stdio has no bgagent run).

    No change_log row is written here: the MCP stdio process is a separate
    process that cannot register with the server's write registry, so the
    change lands only via the watcher's fallback attribution
    (source="watchdog") — the 2026-10-07 ledger convention (MCP 归入
    watchdog 兜底).
    """
    from server.services.snapshots import capture, discard, finalize, gc_after_capture, hash_bytes
    from server.vault.db.conn import get_ledger_conn

    fp = vault_dir / path
    fp.parent.mkdir(parents=True, exist_ok=True)
    existed = fp.is_file()
    new_bytes = content.encode("utf-8")
    conn = get_ledger_conn()
    snap = None
    if conn is not None:
        snap = capture(conn, vault_dir, path, "update" if existed else "create", "mcp")
    try:
        fp.write_bytes(new_bytes)
    except OSError:
        if snap is not None:
            discard(conn, vault_dir, snap)
        raise
    if snap is not None:
        try:
            finalize(conn, snap, hash_bytes(new_bytes))
            gc_after_capture(conn, vault_dir)
        except Exception as e:  # fail-open (spec D19): the write already
            # succeeded — do not error the external MCP client. The
            # in-flight row (live=0, finalized=0) stays rollback-able via
            # by_call, and GC never reclaims in-flight rows.
            logging.getLogger("mcp_server").warning(
                "snapshot finalize failed after successful MCP write %s: %s "
                "(write stands; pre-image stays rollback-able in-flight)",
                path, e, exc_info=True)
    if existed:
        return f"Saved: {path} ({len(content)} chars, overwritten)"
    return f"Saved: {path} ({len(content)} chars)"


def _mcp_edit(vault_dir: Path, db_conn, path: str, old_string: str, new_string: str) -> str:
    """The MCP channel's edit_doc body (R1, P2): the full pre-image is
    captured before the edit; an errored edit (not-found/ambiguous) drops
    the capture so it never claims the file's live slot. Mirrors
    ``server/agent/tools/edit_doc.py`` (actor="mcp")."""
    from server.services.snapshots import capture, discard, finalize, gc_after_capture, hash_bytes
    from server.vault.db.conn import get_ledger_conn
    from server.vault.fs.vault_ops import edit_file

    fp = vault_dir / path
    if not fp.is_file():
        return _edit_doc_tool._file_not_found_hint(path, db_conn)
    conn = get_ledger_conn()
    snap = None
    if conn is not None:
        snap = capture(conn, vault_dir, path, "update", "mcp")
    result = edit_file(vault_dir, path, old_string, new_string)
    if conn is not None:
        if result.startswith("Error"):
            discard(conn, vault_dir, snap)  # discard is None-safe
        elif snap is not None:
            # Hash the post-edit content from disk (edit_file already wrote it).
            try:
                finalize(conn, snap, hash_bytes(fp.read_bytes()))
                gc_after_capture(conn, vault_dir)
            except Exception as e:  # fail-open (spec D19): the edit stands;
                # the in-flight row stays rollback-able via by_call.
                logging.getLogger("mcp_server").warning(
                    "snapshot finalize failed after successful MCP edit %s: %s "
                    "(edit stands; pre-image stays rollback-able in-flight)",
                    path, e, exc_info=True)
    return result


def _mcp_propose(vault_dir: Path, type: str, payload: dict, source_refs: list[str],
                 title: str, justification: str = "", privacy=None,
                 db_conn=None, ledger_conn=None) -> str:
    """The MCP channel's propose entry (oracle gate P0-Q6a), direct to the
    service layer (spec 2026-11-26 D2: no longer through the tool layer).

    The external agent proposes through the same record pipeline as every
    other channel — trusted stamps (write_source="mcp" is the ledger's source
    convention), no run stamp (stdio has no bgagent run), unrestricted verbs.
    The sequence is the tool family's, relocated: retired redirect
    (``RETIRED_REDIRECTS`` — the retired verbs stay on the EXTERNAL surface
    only, [r1 P0-3]) → envelope (VALID_TYPES) → ``parse_payload`` (pydantic
    schema module; error wording verbatim per §3.1) → ``check_source_refs`` →
    errata structural gate (server-side section_current extraction via the
    shared ``prepare_errata_payload`` — the SAME single implementation as the
    agent tool channel: identical payload shape + identical reject strings,
    spec 2026-12-09 §3.1 开问 6) → ``create`` + ``process_proposal``. Success
    string: ``proposal #<id> created (status: X)`` (id 寻址, spec
    2026-12-07); DB-unavailable string verbatim [r1 P2-6].

    ``privacy``/``db_conn`` are kept for the tool-wrapper signature (channel
    entry passes them); the proposal pipeline reads neither (v2a: ledger
    records, zero file-landing — no read boundary engages).

    ``title``: the soft normalization (first non-empty line, stripped,
    hard-truncated to 80) lives in ``proposals.create`` (spec §3.1) — the
    channel entry passes the raw argument through.
    """
    from server.core.constants import VALID_TYPES
    from server.services.proposal_schema import (RETIRED_REDIRECTS,
                                                  check_source_refs,
                                                  parse_payload)
    from server.services.proposals import create, process_proposal

    # 1. retired verbs → operational redirect (external surface only)
    if type in RETIRED_REDIRECTS:
        return f"Error: {RETIRED_REDIRECTS[type]}"

    # 2. envelope (wording verbatim from the pre-split tool)
    if type not in VALID_TYPES:
        return (f"Error: unknown proposal type '{type}'. "
                f"Valid types: {', '.join(sorted(VALID_TYPES))}")

    # 3. per-type payload schema (pydantic; pass-through: the returned dict
    #    IS the payload object, extra keys land unchanged in the record)
    parsed, err = parse_payload(type, payload)
    if err is not None:
        return err

    # 4. source_refs gate (per-type wording, verbatim contract)
    err = check_source_refs(type, list(source_refs or []))
    if err is not None:
        return err

    # 4b. errata structural gate: server-side section_current extraction —
    # the SAME single implementation as the agent tool channel
    # (prepare_errata_payload; identical payload shape + identical reject
    # strings, spec 2026-12-09 §3.1 开问 6). The agent never transcribes the
    # current section text; a reject string short-circuits before any DB
    # touch (no proposal without section_current is ever created).
    prepared = parsed
    if type == "errata":
        from server.vault.orchestration.errata_span import (
            prepare_errata_payload,
        )
        prepared = prepare_errata_payload(vault_dir, parsed)
        if isinstance(prepared, str):
            return prepared

    # 5. insert (pending) → process (adopted/awaiting_review per tier)
    if ledger_conn is None:
        return "Error: proposal database unavailable (server DB not initialized)"

    try:
        rec = create(ledger_conn, vault_dir, type, "mcp", "",
                     list(source_refs or []), justification, prepared,
                     title=title)
        final = process_proposal(ledger_conn, vault_dir, rec["id"], actor="mcp")
    except ValueError as e:
        return f"Error: {e}"

    # id 寻址（spec 2026-12-07 退役：relpath 列已删——结果串无路径；
    # DB-unavailable 串照旧 [r1 P2-6]）
    return f"proposal #{rec['id']} created (status: {final['status']})"


def _mcp_list_proposals(ledger_conn, status=None, type=None, actor=None,
                        since=None) -> str:
    """The MCP channel's list_proposals body: READ-ONLY survey of the
    proposal ledger — zero state transitions, zero writes (Review Focus).

    过滤/格式化照 ``server/agent/tools/list_proposals.py::_execute``（轻
    duplication 是有意裁定：过滤逻辑稳定、非漂移源；态枚举已单源于
    StatusEnum；若增长再抽共享 helper=演进位——services 层抽取被层序阻住：
    ``parse_since`` 在 server/agent/validate.py，services helper import 它
    即 services→agent 违例）。``scan`` 收 status 串；type/actor/since 内存
    过滤；最新在前 20 条窗（审计 #13——积压超窗保新弃旧）；by_status 按
    过滤后全集（截断前）计数。空结果返明确提示串，非裸 ``[]``（Review
    Focus #4）。
    """
    import json
    from datetime import datetime

    from server.services.proposals import scan

    if ledger_conn is None:
        return "Error: proposal database unavailable (server DB not initialized)"

    since_ts = 0.0
    if since is not None:
        from server.agent.validate import parse_since
        since_ts = parse_since(since)
        if not since_ts:
            return (f"Error: bad since '{since}' — use \"5m\"/\"1h\"/\"2d\" "
                    f"or an ISO date like \"2026-11-24\"")

    recs = scan(ledger_conn, status)
    if type is not None:
        recs = [r for r in recs if r["type"] == type]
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

    if not recs:
        # Review Focus #4：明确空提示（非裸 [] / 非裸错）。
        filt = ", ".join(
            f"{k}={v}"
            for k, v in (("status", status), ("type", type),
                         ("actor", actor), ("since", since))
            if v is not None)
        scope = f" matching {filt}" if filt else ""
        return (f"No proposals{scope} — the ledger has nothing for this "
                f"query (read-only; nothing was created or changed).")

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
    return out


def _mcp_get_proposal(ledger_conn, id: int) -> str:
    """The MCP channel's get_proposal body: READ-ONLY detail fetch of one
    proposal record — zero writes.

    返完整 payload JSON（id/type/status/payload/justification/source_refs/reject_reason，
    **无 risk 占位**——risk 占位是内部 agent 面的归因框架，MCP 面不带）。
    非 errata 类型：``record`` 返的 payload 原样序列化（不假设
    section_revised 形态——Review Focus #3）。id 不存在 → 明确错（id 即
    记录地址，spec 2026-12-07）。
    """
    import json

    from server.services.proposals import record

    if ledger_conn is None:
        return "Error: proposal database unavailable (server DB not initialized)"

    rec = record(ledger_conn, id)
    if rec is None:
        return (f"Error: proposal #{id} not found. Use list_proposals to "
                f"see current records.")

    out = {
        "id": rec["id"],
        "type": rec["type"],
        "status": rec["status"],
        "payload": rec["payload"],
        "justification": rec["justification"],
        "source_refs": rec["source_refs"],
        "reject_reason": rec["reject_reason"],
    }
    return json.dumps(out, ensure_ascii=False)


def _mcp_log_recall(query: str, tier: str, results: list) -> None:
    """Ledger this MCP search in recall telemetry (P0 L5: the unified
    recall ledger gains the mcp channel alongside agent/web — the three
    channels' search streams are traceable in recall_queries/recall_log,
    and stats can distinguish them by source).

    Mirrors ``server/agent/tools/search_docs.py::_log_recall``: the
    connection is resolved lazily via the module handle (``main()``
    registers the stdio process's own index.db connection — module-level
    reuse, WAL, busy_timeout 5s), zero-hit searches are ledgered too
    (the failed-recall signal), and the write is fail-open — telemetry
    must never break the MCP response.
    """
    from server.vault.db import recall as recall_db
    from server.vault.db.conn import get_index_conn

    conn = get_index_conn()
    if conn is None:
        return
    try:
        recall_db.log_query(conn, "mcp", query, tier, results)
    except Exception:
        # fail-open + 日志可见（spec 2026-11-13 §4.3, D17）：异常必须留痕，
        # 带 source/query/档位上下文。
        logging.getLogger("mcp_server").exception(
            "recall telemetry failed for mcp search_docs "
            "(source=mcp query=%r tier=%s)", query, tier)


def _mcp_search(vault_dir: Path, query: str, top_k: int = 5,
                expand: bool = True, recall: str = "strict",
                privacy_dirs: tuple[str, ...] = (),
                include_superseded: bool = True,
                include_invalidated: bool = False) -> str:
    """The MCP channel's search_docs body: segments-based search + recall
    ledger (P0 L5). The ledger write is fail-open (telemetry never breaks
    the response); zero-hit searches are ledgered too — the failed-recall
    signal. An FTS syntax error returns the error hint WITHOUT ledgering
    (the search never ran — same convention as the agent channel).

    ``privacy_dirs`` (spec 2026-11-18 §2.3): the stdio process's privacy
    list (PrivacyConfig live view) — model-surface filter, empty = zero
    change.

    档位校验（2026-11-28 recall="loose" 崩轮事故）：非法档位与 agent 工具面
    同口径回提示串而非裸 raise——ValueError 经 FastMCP 包成无上下文的
    "Error executing tool search_docs"，调用端 agent 无法自纠只能崩轮。
    搜索未执行，不记台账（与 fts_syntax_error 同约定）。

    取代消费（spec §5「MCP 同源生效」）：与 agent 面 search_docs 完全同序、
    共用同一套 helper（supersession.py 唯一 import 源，禁止通道各写一份）
    ——台账记**原始**结果 → 批量状态 → invalidated 硬过滤 →
    include_superseded 剔除 → 空检查单点（两道过滤之后，全空态走 no-match，
    杜绝 <results count="0"> 退化形态）→ 稳定降档 → XML 装配（<supersession>
    首子元素）。
    """
    import html as _html

    from server.ai import rag_search
    from server.vault.db.conn import get_index_conn
    from server.vault.db.segments_sql import RECALL_TIERS
    from server.vault.orchestration.supersession import (
        demote_results,
        echo_line,
        filter_invalidated,
        resolve_chain,
        supersession_states,
    )

    if recall not in RECALL_TIERS:
        return invalid_recall_tier(recall)

    try:
        results = rag_search(str(vault_dir), query, top_k=top_k,
                             expand=expand, recall=recall,
                             privacy_dirs=privacy_dirs)
    except Exception as e:
        if "syntax error" in str(e).lower() or "fts5" in str(e).lower():
            return fts_syntax_error(query)
        raise
    _mcp_log_recall(query, recall, results)
    # 取代消费（spec §5，红线 4 工具层正解）：台账已记**原始**结果——呈现层
    # 降档/过滤不回头改账。conn 经模块句柄解析（_mcp_log_recall 同纪律——
    # main() 已注册 stdio 进程自己的 conn）；None → states 空：helper 的
    # fail-open 面（路径不在 states → 过滤/降档原样保留），零扰动。
    conn = get_index_conn()
    states = (supersession_states(conn, vault_dir,
                                  [r["path"] for r in results])
              if conn is not None else {})
    # invalidated 硬过滤（include=True 时 helper 原样返回——返回值勿就地变更）
    results = filter_invalidated(results, states,
                                 include=include_invalidated)
    if not include_superseded:
        results = [r for r in results
                   if not (states.get(r["path"]) is not None
                           and states[r["path"]].superseded)]
    # 空检查单点放两道过滤之后（T5 评审裁定序的严格超集）：零命中与过滤后
    # 全空同走 no-match 文案（helper 契约：过滤后为空由调用方走文案）。
    if not results:
        return search_no_match(query)
    # 确定性降档：被取代者沉底（不剔除——唯一细节仍可达）
    results = demote_results(results, states)
    lines = [f'<results count="{len(results)}" query="{_html.escape(query, quote=False)}">']
    for r in results:
        lines.append(f'  <result path="{_html.escape(r["path"], quote=False)}" score="{r["score"]:.2f}">')
        st = states.get(r["path"])
        if st is not None and st.superseded:
            # 首子元素回显：措辞逐字来自 helper（echo_line/resolve_chain
            # display），勿手拼；html.escape 同既有形态（quote=False）。
            chain = resolve_chain(conn, vault_dir, r["path"])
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


def _mcp_read(vault_dir: Path, path: str, include_invalidated: bool = False) -> str:
    """The MCP channel's read_doc body: full-content read + supersession
    consumption (spec §5「MCP 同源生效」) — the same helpers as the agent
    surface (``server/agent/tools/read_doc.py``), no per-channel copy.

    invalidated verdict is dual-path (T6 语义分离): files row first (index
    projection), no row / conn unwired → 盘上法源重读
    (``invalidated_on_disk`` fallback——读面不信缓存). Default excludes with
    the agent surface's verbatim message (``ReadDocTool.invalidated_excluded``
    ——消息唯一构建源，防文案漂移); ``include_invalidated=True`` reads it
    explicitly + invalidated notice line. Supersession echo line is isomorphic
    to T6: ``[echo_line] 链：{display}`` inserted after the File header
    (裁决④：取代不剔除——唯一细节仍可达).

    conn resolves via the module handle (``_mcp_log_recall`` 同纪律——
    ``main()`` 已注册 stdio 进程自己的 conn；not-found hint 用同一句柄，
    main() 注册的即同一 conn); None → states 空 → echo fail-open.
    """
    from server.vault.db.conn import get_index_conn
    from server.vault.db.file_index import get_invalidated_flags
    from server.vault.orchestration.supersession import (
        echo_line,
        invalidated_on_disk,
        resolve_chain,
        supersession_states,
    )

    fp = vault_dir / path
    conn = get_index_conn()
    if not fp.is_file():
        return _read_doc_tool._file_not_found_hint(path, conn)
    # invalidated 裁决双路径（T6 同构）：files 行先（索引投影），无行/conn
    # 未接线 → 盘上法源重读（读面不信缓存）。
    row_flag = (get_invalidated_flags(conn, [path]).get(path)
                if conn is not None else None)
    invalidated = (row_flag if row_flag is not None
                   else invalidated_on_disk(vault_dir, path))
    if invalidated and not include_invalidated:
        return ReadDocTool.invalidated_excluded()
    content = fp.read_bytes().decode("utf-8", errors="replace")
    # 取代回显（裁决④）：措辞逐字来自 helper（echo_line + resolve_chain
    # display），勿手拼；conn 未接线 → 无 states，回显 fail-open
    # （search_docs 同形态）。
    notices: list[str] = []
    if invalidated:
        notices.append("[已标记失效（invalidated_at）]")
    if conn is not None:
        st = supersession_states(conn, vault_dir, [path])[path]
        if st.superseded:
            chain = resolve_chain(conn, vault_dir, path)
            notices.append(f"[{echo_line(st)}] 链：{chain['display']}")
    notice_block = "".join(f"\n{n}" for n in notices)
    return f"File: {path} ({len(content)} chars){notice_block}\n\n{content}"


def main():
    from server.config import load_server_config
    from server.vault.db.schema import init_db
    from server.vault.orchestration.indexer import ensure_indexed
    from server.agent import ChannelPolicy, validate_tool_call

    # stderr is the MCP stdio log surface (stdout carries the protocol);
    # without a handler the two-state startup log below would be dropped.
    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    config_path = _find_config()
    config = load_server_config(str(config_path))
    # Tool-whitelist validation (card 13): same aggregate the main server
    # calls — stdio loads no background_agents, ai.tools only. Fail-fast
    # before any runtime objects (privacy/db/mcp registry) are built.
    from server.agent.tools import validate_tool_whitelists
    validate_tool_whitelists(config)
    vault_dir = config.vault_dir

    # Privacy read boundary (spec 2026-11-18 §2.1/§2.2): one PrivacyConfig
    # per process — the stdio process and the main server read the same
    # config.yaml through the same mtime-cache loader, so a privacy.dirs
    # edit applies to the next query without restarting either process.
    from server.core.privacy import PrivacyConfig

    privacy = PrivacyConfig(config_path)

    # MCP write-channel authentication (user decision 2026-11-17): the
    # stdio process must present MD_VAULT_MCP_WRITE_TOKEN matching
    # config.yaml mcp.write_token (constant-time compare) to write the
    # main memory area; unauthenticated = read-only + propose (unchanged).
    config_token = getattr(config, "mcp_write_token", "") or ""
    authenticated = _resolve_mcp_auth(
        os.environ.get("MD_VAULT_MCP_WRITE_TOKEN", ""), config_token)
    logging.getLogger("mcp_server").info(
        "MCP write channel %s",
        "AUTHENTICATED — main-area writes enabled (VAULT_GATES still apply)"
        if authenticated else
        "read-only + propose — set MD_VAULT_MCP_WRITE_TOKEN to match "
        "config.yaml mcp.write_token to enable main-area writes")
    db_conn = init_db(vault_dir / ".sync" / "index.db", busy_timeout_ms=5000)
    # Cross-process concurrency with the main server (both processes can
    # write index.db): WAL is already on via init_db, so readers are
    # unaffected; the busy_timeout (armed inside init_db, card 8) makes
    # the writer lock paths (the recall ledger write) wait up to 5s for
    # the other process's transaction instead of failing the MCP search
    # with SQLITE_BUSY (P0 L5).

    # Ledger file split (2026-10-31, L4): same first-boot migration as
    # server/main.py — the authoritative-state tables move to ledger.db
    # (incl. sessions, 2026-11-20 promotion; the MCP process reads no
    # sessions but participates in the migration — the BEGIN IMMEDIATE
    # queue covers the concurrent-boot face).
    from server.vault.db.migrate_ledger import (migrate_ledger,
                                                promote_sessions,
                                                retire_card_addressing)
    from server.vault.db.schema import init_ledger_db

    ledger_path = vault_dir / ".sync" / "ledger.db"
    ledger_conn = init_ledger_db(ledger_path)
    migrate_ledger(db_conn, ledger_path)
    promote_sessions(db_conn, ledger_path)
    # Card-addressing retirement (2026-12-07): same standing as main.py.
    retire_card_addressing(db_conn, ledger_path)

    # Register the module-level DB handle pair for lazy access (agent tools).
    from server.vault.db.conn import init as register_db_conn

    register_db_conn(db_conn, ledger_conn)
    
    # Warm up jieba in background thread
    def _warmup():
        import jieba
        jieba.cut("warmup")
    threading.Thread(target=_warmup, daemon=True).start()
    
    # Ensure segments + FTS (+ graph on first run) are populated and in sync.
    ensure_indexed(db_conn, vault_dir)
    
    from mcp.server import MCPServer
    mcp = MCPServer("md-vault")
    
    # --- Tools ---

    # Channel policy for the external MCP channel: the channel rule gate
    # (main area read-only unless authenticated — user decision
    # 2026-11-17) is injected here; VAULT_GATES (vault-level invariants +
    # privacy move gate) is applied unconditionally by validate_tool_call.
    # The privacy live view (§2.2) rides on the policy: privacy-dir reads get
    # the uniform INVISIBLE_MSG refusal, move-out is rejected.
    MCP_POLICY = ChannelPolicy(vault_dir, gates=(McpExternalGate(authenticated=authenticated),),
                               privacy=privacy)
    
    @mcp.tool()
    async def search_docs(query: str, top_k: int = 5, expand: bool = True,
                          recall: str = "strict",
                          include_superseded: bool = True,
                          include_invalidated: bool = False) -> str:
        """Search vault documents by keyword using segments-based FTS5 + jieba. Returns XML-structured results with file paths, scores, and segment content. recall: strict (maximal keywords in one section), near (keywords within 5 words in one section), relaxed (keywords may span sections of the same doc), fuzzy (partial/prefix match, OR semantics). include_superseded: True (default) keeps documents superseded by newer ones but demotes them below current docs with a supersession echo; False excludes them. include_invalidated: False (default) hard-filters documents marked invalidated_at; True recalls them like normal results."""
        return _mcp_search(vault_dir, query, top_k=top_k, expand=expand, recall=recall,
                           privacy_dirs=privacy.dirs,
                           include_superseded=include_superseded,
                           include_invalidated=include_invalidated)
    
    @mcp.tool()
    async def get_related_docs(path: str, hops: int = 1,
                               direction: str | None = None,
                               types: str | None = None) -> str:
        """Get documents related to the given document via wikilinks, tags, or frontmatter related field, plus machine-suggested relations the agent discovered (via relatedness). direction: "in" = documents that link TO this one (backlinks), "out" = documents this one links to, omit or "none" = both directions (default); machine suggestions are unordered pairs and always returned regardless of direction. types: comma-separated subset of wikilink, tag, related, relatedness (relatedness = the machine-suggestion layer), omit or "none" = all types (default)."""
        from server.agent.tools.get_related_docs import parse_related_filters
        from server.vault.db.conn import get_ledger_conn
        from server.vault.db.graph_sql import graph_get_related_with_machine
        # Validate first (spec 2026-11-18 §2.3, closing the path-sanitizing
        # gap): MCP_POLICY runs L1 schema + L2 boundary + the privacy read
        # refusal (INVISIBLE_MSG) before anything touches the graph.
        error = validate_tool_call("get_related_docs", {"path": path, "direction": direction, "types": types}, MCP_POLICY)
        if error:
            return error
        direction, types, err = parse_related_filters(direction, types)
        if err:
            return err
        fp = vault_dir / path
        if not fp.is_file():
            return related_no_file(path)
        results = graph_get_related_with_machine(
            db_conn, get_ledger_conn(), vault_dir, path, hops=hops,
            privacy_dirs=privacy.dirs, direction=direction, types=types)
        if not results:
            return related_no_links(path, direction, types)
        # Two-layer output via the shared formatter (唯一构建源 — agent 工具
        # _execute 同款, 防文案漂移; spec §6.3-② layer order = demotion).
        return format_two_layer(path, results)
    
    @mcp.tool()
    async def read_doc(path: str, include_invalidated: bool = False) -> str:
        """Read the full content of a markdown document in the vault. include_invalidated: False (default) excludes documents marked invalidated_at with an error; True reads them with an invalidated notice line."""
        error = validate_tool_call("read_doc", {"path": path}, MCP_POLICY)
        if error:
            return error
        return _mcp_read(vault_dir, path, include_invalidated=include_invalidated)
    
    @mcp.tool()
    async def write_doc(path: str, content: str) -> str:
        """Create or overwrite a markdown document in the vault."""
        error = validate_tool_call("write_doc", {"path": path, "content": content}, MCP_POLICY)
        if error:
            return error
        return _mcp_write(vault_dir, db_conn, path, content)
    
    @mcp.tool()
    async def edit_doc(path: str, old_string: str, new_string: str) -> str:
        """Replace exact text in a document. The old_string must match exactly once in the file."""
        error = validate_tool_call("edit_doc", {"path": path, "old_string": old_string, "new_string": new_string}, MCP_POLICY)
        if error:
            return error
        return _mcp_edit(vault_dir, db_conn, path, old_string, new_string)
    
    @mcp.tool()
    async def propose(type: str, payload: dict, source_refs: list[str],
                      title: str, justification: str = "") -> str:
        """Create a proposal record — the only write path into the proposal channel (ledger records; zero file-landing). Types: entity_index {entity, attrs: {field: value}} | relatedness {target} | summary {form: 'cache'|'report', body, assertions?} | errata {target, section, section_revised, contradiction, rationale, excerpts: [{path, quote, label}]} | reminder {body}. errata: section is a required non-empty heading (document-level errata are no longer supported); section_revised is the full revised section text the executor applies directly to the document on adopt — clean final text only (干净终稿): no errata narration, date stamps, source disputes, or 「原记 X」 audit residue; route verbatim passages to excerpts ({path, quote, label}) and source narrative / reconciliation conclusions to justification (the proposal ledger's created_at + state transitions carry the audit); every excerpt carries a non-empty label; contradiction states the contradiction in one sentence; rationale gives the judgment basis; do NOT supply section_current — the server extracts the current section text from the target document at proposal time (the section must exist uniquely there or the proposal is rejected). title: short human-readable proposal title — pass a meaningful one-line summary of the proposal, NOT a file path or slug (one line, ≤80 chars; extra is auto-truncated). source_refs: vault-relative paths the proposal is based on. justification: human-readable reason (becomes the review material). Auto-channel types (entity_index, relatedness) merge on the next executor cycle; review-channel types (summary, errata, reminder) wait for a human decision."""
        return _mcp_propose(vault_dir, type, payload, source_refs, title,
                            justification,
                            privacy=privacy, db_conn=db_conn, ledger_conn=ledger_conn)
    
    @mcp.tool()
    async def list_proposals(status: StatusEnum | None = None, type: str | None = None,
                             actor: str | None = None, since: str | None = None) -> str:
        """查提案账本（只读）。何时用：查待人工裁决队列（status=awaiting_review）、查待仓库修订的镜像勘误（status=repo_pending，外部仓库 agent 工作流入口）、按 type/actor/since 收窄。何时不用：单个提案详情用 get_proposal；创建提案用 propose。副作用：只读零写。返回：紧凑 JSON 行（id/type/status/actor/created/reject_reason）+ by_status 计数，最新在前 20 条窗；空结果给明确提示。"""
        error = validate_tool_call("list_proposals", {"status": status}, MCP_POLICY)
        if error:
            return error
        # StatusEnum → 串（scan 收串；照 Task 2 _execute 的 .value 转换）
        return _mcp_list_proposals(
            ledger_conn, status.value if status is not None else None, type, actor, since)
    
    @mcp.tool()
    async def get_proposal(id: int) -> str:
        """读单个提案详情（只读）。何时用：拿到 list_proposals 的 id 后下钻完整 payload。errata 的 section_revised 是修订后全文——外部仓库 agent 据此用 archive.manifest.yaml（src→dst）映到仓库文件改镜像原文，再 md-archive 回流归档（巡检回流命中自动关单 merged）。何时不用：列表用 list_proposals；创建用 propose。副作用：只读零写。返回：完整 payload JSON（id/type/status/payload/justification/source_refs/reject_reason）；id 不存在给明确错。"""
        error = validate_tool_call("get_proposal", {"id": id}, MCP_POLICY)
        if error:
            return error
        return _mcp_get_proposal(ledger_conn, id)
    
    mcp.run(transport="stdio")

if __name__ == "__main__":
    main()
