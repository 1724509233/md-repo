"""勘误直改管道钉——Task 3: 提案期服务端抽取 section_current。

法源 spec 2026-12-09-errata-direct-edit §3.1（开问 6 裁——服务端抽取）+
§4 闸①（结构闸：节标识可机械抽取）。钉面：

- 抽取成功 → 存储 payload 含 section_current = 目标节现行全文（归一后，
  含标题行；agent 不转录——开问 6 裁的落地点）。
- 节找不到 / 歧义多命中 / 目标文档缺失 → **结构拒**（错误串，零提案行，
  零落盘）——绝不静默产无 section_current 的提案（executor 盲改陷阱，
  Review Focus #4）。
- MCP 分支与 agent 工具通道**同款拒形**（同一 ``prepare_errata_payload``
  单实现——拒串逐字一致；成功形态一致）。
- agent 供给的 section_current 被服务端抽取**覆盖**（extra="allow" 挡不住
  的键，服务端不信任，重抽覆写——控制器裁决 3）。
- 存储的是归一后文本（CRLF/行尾空白文档 → section_current 归一形，
  与 Task 4 命中校验同侧归一对齐——控制器裁决 4）。

Task 4（adopt 期命中校验/直改）的钉后续追加在本文件。
"""
from __future__ import annotations

from pathlib import Path

from server.agent.tools.propose_tools import ProposeErrataTool
from server.agent.tools.tool import ToolContext
from server.mcp_server import _mcp_propose
from server.services import proposals
from server.vault.orchestration.errata_span import prepare_errata_payload

# 目标文档：frontmatter + 两节（## 背景 / ## 其他）。节「背景」span =
# [标题行, "第二行现行文本。"]（周围空行不入 span，§3.3）。
TARGET_REL = "notes/doc.md"
TARGET_DOC = (
    "---\n"
    "title: t\n"
    "---\n"
    "\n"
    "# Doc\n"
    "\n"
    "## 背景\n"
    "\n"
    "第一行现行文本。\n"
    "第二行现行文本。\n"
    "\n"
    "## 其他\n"
    "\n"
    "其他内容。\n"
)
# 期望 section_current（「## 背景」节现行全文，含标题行，无周围空行）：
EXPECTED_CURRENT = "## 背景\n\n第一行现行文本。\n第二行现行文本。"


def _write_target(vault_dir: Path) -> None:
    (vault_dir / TARGET_REL).write_bytes(TARGET_DOC.encode("utf-8"))


def _payload(target: str = TARGET_REL, section: str = "## 背景", **over):
    """完整合法的 ErrataPayload 形态（Task 2 schema）。"""
    p = {
        "target": target,
        "section": section,
        "section_revised": "## 背景\n\n修订后文本。\n",
        "contradiction": "两注矛盾",
        "excerpts": [{"path": "notes/doc.md", "quote": "q1"},
                     {"path": "notes/other.md", "quote": "q2"}],
        "candidate": "reading A",
        "rationale": "dates",
    }
    p.update(over)
    return p


def _tool_ctx(vault_dir: Path, ledger_conn):
    return ToolContext(vault_dir=vault_dir, write_source="agent",
                       ledger_conn=ledger_conn)


def _tool_call(vault_dir: Path, ledger_conn, payload) -> str:
    return ProposeErrataTool().call(
        {"title": "勘误钉", "payload": payload,
         "source_refs": [TARGET_REL], "justification": "j"},
        _tool_ctx(vault_dir, ledger_conn))


def _mcp_call(vault_dir: Path, ledger_conn, payload) -> str:
    return _mcp_propose(vault_dir, "errata", payload, [TARGET_REL],
                        "勘误钉", "j", db_conn=None, ledger_conn=ledger_conn)


def _n_rows(ledger_conn) -> int:
    return ledger_conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0]


def _n_files(vault_dir: Path) -> int:
    return sum(1 for p in vault_dir.rglob("*") if p.is_file())


# ── 共享助手 prepare_errata_payload（单实现，两通道共用） ─────────────────


def test_prepare_helper_success_returns_payload_with_section_current(
        vault_dir, ledger_conn):
    # 抽取成功 → 返回 dict（非错误串），section_current = 节现行全文
    # （归一形，含标题行）；其余键原样携带。
    _write_target(vault_dir)
    payload = _payload()
    out = prepare_errata_payload(vault_dir, payload)
    assert isinstance(out, dict), out
    assert out["section_current"] == EXPECTED_CURRENT
    assert out["target"] == TARGET_REL and out["section"] == "## 背景"
    assert out["section_revised"] == payload["section_revised"]
    # 纯函数契约：入参 dict 不被改动（返回的是并入后的新 dict）。
    assert "section_current" not in payload


def test_prepare_helper_defensive_missing_keys_returns_error_not_raise(
        vault_dir, ledger_conn):
    # 防御面：助手收未校验 dict 不得 KeyError——缺 target/section 的裸
    # dict 落结构拒错误串（两通道经 pydantic 先行，此为助手自身契约）。
    for payload in ({}, {"section": "## 背景"}, {"target": TARGET_REL}):
        out = prepare_errata_payload(vault_dir, payload)
        assert isinstance(out, str) and out.startswith("Error:"), payload


# ── agent 工具通道（ProposeErrataTool 抽取钩子） ─────────────────────────


def test_tool_channel_success_stores_server_extracted_section_current(
        vault_dir, ledger_conn):
    # 端到端钉：抽取成功 → 提案落账，存储 payload 的 section_current =
    # 服务端抽取的节现行全文（agent 未转录任何现行文）。
    _write_target(vault_dir)
    out = _tool_call(vault_dir, ledger_conn, _payload())
    assert out.startswith("proposal #"), out
    rec = proposals.scan(ledger_conn)[0]
    assert rec["payload"]["section_current"] == EXPECTED_CURRENT
    assert rec["status"] == "awaiting_review"


def test_tool_channel_section_not_found_structural_reject(
        vault_dir, ledger_conn):
    # 节找不到 → 结构拒：错误串点名问题，零提案行，零落盘（绝不静默产
    # 无 section_current 的提案——Review Focus #4 陷阱）。
    _write_target(vault_dir)
    before = _n_files(vault_dir)
    out = _tool_call(vault_dir, ledger_conn, _payload(section="## 不存在"))
    assert out.startswith("Error:"), out
    assert "not found" in out and "## 不存在" in out
    assert _n_rows(ledger_conn) == 0
    assert _n_files(vault_dir) == before


def test_tool_channel_ambiguous_section_structural_reject(
        vault_dir, ledger_conn):
    # 歧义多命中 → 结构拒（宁可不换不可错换，§3.3）：错误串给出可行动
    # 出路（heading 前缀限定级别），零提案行。
    _write_target(vault_dir)
    (vault_dir / "notes/dup.md").write_bytes(
        "# T\n\n## 重复\n\nfirst\n\n## B\n\n## 重复\n\nsecond\n".encode("utf-8"))
    out = _tool_call(vault_dir, ledger_conn,
                     _payload(target="notes/dup.md", section="## 重复"))
    assert out.startswith("Error:"), out
    assert "multiple" in out, out
    assert _n_rows(ledger_conn) == 0


def test_tool_channel_target_document_missing_structural_reject(
        vault_dir, ledger_conn):
    # 目标文档不存在 → 无法抽取 → 结构拒（同一族失败：无 section_current
    # 的提案不得产生）。
    out = _tool_call(vault_dir, ledger_conn, _payload(target="notes/nope.md"))
    assert out.startswith("Error:"), out
    assert "not found" in out
    assert _n_rows(ledger_conn) == 0


def test_tool_channel_unsafe_target_path_rejected(
        vault_dir, ledger_conn):
    # 路径安全钉：target 走 safe_rel_path 守卫——越界路径结构拒，零行。
    out = _tool_call(vault_dir, ledger_conn, _payload(target="../escape.md"))
    assert out.startswith("Error:"), out
    assert _n_rows(ledger_conn) == 0


# ── MCP 通道 parity（_mcp_propose errata 分支，单实现同拒形） ────────────


def test_mcp_channel_success_stores_section_current(
        vault_dir, ledger_conn):
    _write_target(vault_dir)
    out = _mcp_call(vault_dir, ledger_conn, _payload())
    assert out.startswith("proposal #"), out
    rec = proposals.scan(ledger_conn)[0]
    assert rec["payload"]["section_current"] == EXPECTED_CURRENT
    assert rec["actor"] == "mcp"


def test_mcp_channel_rejects_identically_to_tool_channel(
        vault_dir, ledger_conn):
    # 同款拒形钉（Review Focus #4）：同一缺陷两通道的错误串逐字一致——
    # 单实现（prepare_errata_payload）的机械证据。
    _write_target(vault_dir)
    (vault_dir / "notes/dup.md").write_bytes(
        "# T\n\n## 重复\n\nfirst\n\n## B\n\n## 重复\n\nsecond\n".encode("utf-8"))
    cases = [
        _payload(section="## 不存在"),   # 节找不到
        _payload(target="notes/dup.md", section="## 重复"),  # 歧义多命中
        _payload(target="notes/nope.md"),  # 文档缺失
    ]
    for payload in cases:
        tool_out = _tool_call(vault_dir, ledger_conn, payload)
        mcp_out = _mcp_call(vault_dir, ledger_conn, payload)
        assert tool_out == mcp_out, payload
        assert tool_out.startswith("Error:"), payload
    assert _n_rows(ledger_conn) == 0


# ── 覆盖与归一（控制器裁决 3/4） ─────────────────────────────────────────


def test_agent_supplied_section_current_overridden_by_server(
        vault_dir, ledger_conn):
    # 裁决 3 钉：extra="allow" 挡不住 agent 供给 section_current——服务端
    # 不信任，重抽覆盖。存储值 = 文档抽取形，非 agent 转录值。
    _write_target(vault_dir)
    fabricated = "## 背景\n\nagent 转录的漂移文本。\n"
    out = _tool_call(vault_dir, ledger_conn,
                     _payload(section_current=fabricated))
    assert out.startswith("proposal #"), out
    stored = proposals.scan(ledger_conn)[0]["payload"]
    assert stored["section_current"] == EXPECTED_CURRENT
    assert stored["section_current"] != fabricated


def test_section_current_stored_normalized_not_raw(vault_dir, ledger_conn):
    # 裁决 4 钉：CRLF + 行尾空白文档 → 存储 section_current 为归一形
    # （LF、逐行 rstrip）——与 Task 4 命中校验同侧归一，两侧对齐。
    (vault_dir / "notes/crlf.md").write_bytes(
        b"# T\r\n\r\n## A\r\n\r\nline one.   \r\nline two.\r\n")
    out = _tool_call(vault_dir, ledger_conn,
                     _payload(target="notes/crlf.md", section="## A"))
    assert out.startswith("proposal #"), out
    stored = proposals.scan(ledger_conn)[0]["payload"]["section_current"]
    assert stored == "## A\n\nline one.\nline two."
    assert "\r" not in stored