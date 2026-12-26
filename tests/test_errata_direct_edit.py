"""勘误直改管道钉——Task 3（提案期抽取）+ Task 4（adopt 期直改五路）。

法源 spec 2026-12-09-errata-direct-edit §3.1（开问 6 裁——服务端抽取）+
§4 闸①（结构闸：节标识可机械抽取）；Task 4 段追加 §3.2（adopt 直改伪
代码）+ §3.3（归一/拼接边界）+ §3.6（两段式状态机）。钉面：

Task 3（提案期）：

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

Task 4（adopt 期直改，``_apply_errata``）五路（控制器裁决 11）：

- ① 原生·唯一命中·稳定 → ``merged`` + 文档逐字节 = replace_section 结果
  （§3.3 拼接边界：[标题行, 最后命中行] 整换，周围空行原样保留；applied
  已并入 merged——spec 2026-12-11 §3.6 共享落地终态）。
- ② 原生·miss（含文档漂移 / 节现行文漂移 / 标题级别漂移）→ 零写 +
  ``conflict``。
- ③ 原生·多命中（歧义）→ 零写 + ``conflict``。
- ④ TOCTOU（校验后写前文档被并发修改，声明值不符）→ 零写 + ``conflict``
  （循 archive.py rejected_toctou 先例——Review Focus #1）。
- ⑤ 镜像（pin 子树 ∪ frontmatter 兜底）→ 零写 + ``repo_pending`` +
  best-effort 提示（repo 名 + dst）；adopt 期零命中校验（§2-3）。
- 写纪律：register（batch_id=``proposal:<id>``，非 run_id——裁决 4）前置
  + snapshot op="update"（裁决 5）+ finalize；卡机器零物化（裁决 10）。
- 结构缺陷（旧形态 payload / 缺 section_current / 非法路径）→ ValueError /
  _MergeFailed（框架 park failed——§3.5 期 0 drain 语义）；非串
  section_revised → conflict（裁决 6：schema _nonblank 类型宽，executor
  自检，绝不盲改）。

Task 6（repo_pending 混合关单 + 哨兵账龄 + 人工关单，§3.2-2b/§3.6）：

- ① 回流文命中 section_revised（仓库侧修订落地 + 回流进镜像）→ 自动关单
  ``merged``（repo_pending→merged，actor executor；巡检零写——关单只动
  状态）。
- 替换处理契约（2026-12-22 用户裁定，spec §3.3 修订记录）：revised = 节
  正文（不含标题行）——直改保留标题行 + 标题后空行结构只换正文（#138
  教训：整换吞标题）；回流比对两侧剥标题行后比正文（带标题旧载荷兼容；
  body-only 旧比对永不命中 → repo_pending 沉没的缺陷随钉闭合）。
- ② 镜像 archive_sha 变更（回流——戳自洽 = applier 写入，classify() tamper
  同纪律）而 section_revised miss（人改写措辞/改标题）→ 哨兵候选：不自动
  关单，浮出待人确认；vault 侧手改（戳不自洽 = tampered）非落地信号。
- ③ 人工关单出口：reject 必附理由——缺理由 ValueError 零写（reject_reason
  账本缺口〔5 条全 None〕同形修复，评审 must-fix #5）；附理由 → rejected +
  理由落账（proposals 行 + proposal_transitions 行）。
- ④ 长龄 repo_pending（无落地信号）→ 账龄提醒浮出（Review Focus #5——不
  静默沉没）；TTL 不走窗：不自动关单，态留 repo_pending（§3.6 开问 7）。
- repo 再导出（裁决 4：提示 log-only 不落提案——巡检从 pins/frontmatter
  再导出 repo 名进提醒）。
- run_executor 接线钉：巡检随周期跑（回流命中同周期自动关 + summary 计数）。

Task 7（conflict 动作集，§3.6 开问 5 裁决——reject / re-adopt / rebase 全留）：

- re-adopt = 重跑直改（非裸 advance——须产副作用）：命中 → conflict→merged
  + 文档逐字节改 + snapshot pre-image（副作用证明）；仍 miss → 留 conflict，
  零写（记录全 dict 不变）；repo_pending（conflict 期间目标变镜像——pin
  在途植入）→ **映射回 conflict**（conflict→repo_pending 非合法边，Task 4
  Minor ③ 陷阱），绝不 raise。
- reject（web 路由接线，Task 6 ⚠️ #1 缺口）：conflict / repo_pending 源态
  可达 rejected + 理由非 None 落账；理由恒必填；终态（merged 等）→ 400。
- rebase = 人另起新提案（真 propose 面产新 id）；旧 conflict 记录不可变
  （status/payload/updated_at 全不动，Q5 不可变原则）。
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

from server.agent.tools.propose_tools import ProposeErrataTool
from server.agent.tools.tool import ToolContext
from server.mcp_server import _mcp_propose
from server.services import proposals
from server.services.proposal_schema import parse_payload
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
    """完整合法的 ErrataPayload 形态（R2 新字段集，spec 2026-12-11 §3.1：
    candidate 已删出字段集；excerpts[].label 必填非空）。"""
    p = {
        "target": target,
        "section": section,
        "section_revised": "## 背景\n\n修订后文本。\n",
        "contradiction": "两注矛盾",
        "excerpts": [{"path": "notes/doc.md", "quote": "q1", "label": "甲"},
                     {"path": "notes/other.md", "quote": "q2", "label": "乙"}],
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


# ── Task 4: adopt 期直改（_apply_errata）——五路钉 ────────────────────────
#
# 法源 spec 2026-12-09-errata-direct-edit §3.2（adopt 直改伪代码）：目标
# 探测（镜像 → repo_pending 零写；原生 → 直改路）→ 归一 → 节级命中校验
# （miss/多命中 → conflict）→ TOCTOU 复核 → capture(op="update") → 整节
# 替换 → register 前置（batch_id=proposal:<id>）→ atomic_write → finalize。
# 宁可不换不可错换（§3.3）：任何校验失败 = 零写 + conflict，待人复审。

import server.bgagent.executor as _ex
from server.bgagent.executor import _apply_errata
from server.services import ledger as _ledger_mod
from server.services.snapshots import hash_bytes, live_preimage
from server.vault.db import archive_state
from tests.conftest import simulate_consumer

# 直改目标文档：与抽取钉同形态（frontmatter + ## 背景 / ## 其他）。
# 「## 背景」span = 行 [6, 9]（标题行起、最后内容行止；周围空行不入）。
APPLY_REVISED = "## 背景\n\n修订后文本。\n"
# 逐字节期望（§3.3 拼接边界独立推导——非调 replace_section 的循环论证）：
# 原文以 [标题行, 最后命中行] 替换为 section_revised，其余字节不变；
# revised 自带尾换行 → 其 split 末元素（空行）插在周围空行之前（裁决 7：
# 修订后文本。 与 ## 其他 之间两个空行）。
APPLY_EXPECTED_DOC = (
    "---\ntitle: t\n---\n\n# Doc\n\n## 背景\n\n修订后文本。\n"
    "\n\n## 其他\n\n其他内容。\n"
)


def _apply_p(target=TARGET_REL, section="## 背景",
             section_current=EXPECTED_CURRENT,
             section_revised=APPLY_REVISED, prop_id=7, **payload_over):
    """完整合法 ErrataPayload 形态（R2 新字段集 + 服务端抽取的
    section_current）+ 记录骨架（id → batch_id=proposal:<id>，裁决 4）。"""
    payload = {
        "target": target,
        "section": section,
        "section_current": section_current,
        "section_revised": section_revised,
        "contradiction": "两注矛盾",
        "rationale": "dates",
        "excerpts": [{"path": "notes/doc.md", "quote": "q1", "label": "甲"},
                     {"path": "notes/other.md", "quote": "q2", "label": "乙"}],
    }
    payload.update(payload_over)
    return {"id": prop_id, "payload": payload,
            "source_refs": [TARGET_REL], "actor": "proofreader",
            "run_id": "batch-test"}


def _n_snapshots(ledger_conn) -> int:
    return ledger_conn.execute(
        "SELECT COUNT(*) FROM snapshots").fetchone()[0]


# ── ① 原生·唯一命中·稳定 → merged（逐字节 + 写纪律） ─────────────────────


def test_apply_errata_native_unique_hit_merged_byte_exact(
        vault_dir, ledger_conn):
    # ① 命中且稳定 → merged（applied 已并入——spec 2026-12-11 §3.6）：
    # 文档新文 = 原文以 section_revised 替换 [标题行, 最后命中行]，
    # 其余字节不变（§3.3 逐字节钉）。
    _write_target(vault_dir)
    out = _apply_errata(ledger_conn, vault_dir, _apply_p())
    assert out == "merged"
    assert (vault_dir / TARGET_REL).read_bytes() == \
        APPLY_EXPECTED_DOC.encode("utf-8")
    # 卡机器退役（裁决 10）：零物化 index/errata/。
    assert not (vault_dir / "index" / "errata").exists()


def test_apply_errata_native_merged_write_discipline(vault_dir, db_conn,
                                                      ledger_conn):
    # 写纪律钉（裁决 11）：snapshot op="update"（直改 = 改既有文档，裁决 5）
    # pre-image = 旧全文（可回滚）+ finalize post_hash = 新全文 hash +
    # change_log 归因 = (executor, proposal:<id>)——修订历史面（Task 14）
    # 的 join 键；batch_id 非 run_id（裁决 4：run_id 已在提案行上）。
    _write_target(vault_dir)
    before = (vault_dir / TARGET_REL).read_bytes()
    out = _apply_errata(ledger_conn, vault_dir, _apply_p(prop_id=7))
    assert out == "merged"
    live = live_preimage(ledger_conn, TARGET_REL)
    assert live is not None
    assert live["op"] == "update"
    assert live["actor"] == "executor"
    assert live["run_id"] == "batch-test"
    blob = (vault_dir / ".sync" / "snapshots" / live["blob_name"]).read_bytes()
    assert blob == before  # pre-image = 旧全文
    assert live["post_hash"] == hash_bytes(APPLY_EXPECTED_DOC.encode("utf-8"))
    # 消费侧记账归因：register 的 (executor, proposal:7) 被 watcher 弹走。
    attribution = simulate_consumer(db_conn, vault_dir, TARGET_REL, "modified")
    assert attribution == ("executor", "proposal:7", False)
    rows = db_conn.execute(
        "SELECT source, batch_id FROM change_log WHERE path = ?",
        (TARGET_REL,)).fetchall()
    assert [(r["source"], r["batch_id"]) for r in rows] == \
        [("executor", "proposal:7")]


def test_apply_errata_registers_before_write(vault_dir, ledger_conn,
                                              monkeypatch):
    # register 前置钉（AGENTS.md「写入与审计」）：atomic_write 时刻账本
    # registry 已携本路径 (executor, proposal:<id>) 标记——watcher 恰一行
    # 记账依赖此顺序（register-before-write）。
    _write_target(vault_dir)
    seen: list = []
    real_write = _ex.atomic_write_bytes

    def spy(fp, data):
        entry = _ledger_mod._registry.get(TARGET_REL)
        seen.append(entry[0] if entry else None)
        return real_write(fp, data)

    monkeypatch.setattr(_ex, "atomic_write_bytes", spy)
    out = _ex._apply_errata(ledger_conn, vault_dir, _apply_p(prop_id=9))
    assert out == "merged"
    assert seen == [("executor", "proposal:9", False)]


def test_apply_errata_body_only_revised_keeps_heading_merged(
        vault_dir, ledger_conn):
    # 2026-12-22 用户裁定契约面（spec §3.3 修订记录）：revised = 节正文
    # （不含标题行——section 字段已锁定标题）→ 直改保留标题行 + 标题后紧邻
    # 空行结构，只换正文（#138 教训：整换吞掉无标题 revised 的「## 索引」）。
    # 逐字节独立推导：span [6, 9] → lines[:7] + 空行结构 + revised +
    # lines[10:]（周围空行原样）。
    _write_target(vault_dir)
    out = _apply_errata(ledger_conn, vault_dir,
                        _apply_p(section_revised="修订后文本。\n更新行。"))
    assert out == "merged"
    expected = ("---\ntitle: t\n---\n\n# Doc\n\n## 背景\n\n修订后文本。\n更新行。\n"
                "\n## 其他\n\n其他内容。\n")
    assert (vault_dir / TARGET_REL).read_bytes() == expected.encode("utf-8")
    text = (vault_dir / TARGET_REL).read_text(encoding="utf-8")
    assert text.count("## 背景") == 1  # 标题恰一：不吞不双
    assert "第一行现行文本。" not in text  # 旧正文被换掉


# ── ② 原生·miss → 零写 + conflict ─────────────────────────────────────────


def test_apply_errata_native_miss_conflicts_zero_writes(vault_dir,
                                                        ledger_conn):
    # ② 节不存在（文档已漂移）→ 零写 + conflict（宁可不换不可错换）。
    _write_target(vault_dir)
    before = (vault_dir / TARGET_REL).read_bytes()
    out = _apply_errata(ledger_conn, vault_dir,
                        _apply_p(section="## 不存在",
                                 section_current="## 不存在\n\nx"))
    assert out == "conflict"
    assert (vault_dir / TARGET_REL).read_bytes() == before
    assert _n_snapshots(ledger_conn) == 0
    assert not _ledger_mod._registry.get(TARGET_REL)
    assert not (vault_dir / "index" / "errata").exists()


def test_apply_errata_native_content_drift_conflicts(vault_dir,
                                                     ledger_conn):
    # 命中校验边界：标题仍命中但节现行文与 section_current 不符（提案后
    # 文档被改）→ conflict（§2-3：现行全文仍唯一命中才整换）。
    _write_target(vault_dir)
    drifted = TARGET_DOC.replace("第一行现行文本。", "第一行已被改过。")
    (vault_dir / TARGET_REL).write_bytes(drifted.encode("utf-8"))
    out = _apply_errata(ledger_conn, vault_dir, _apply_p())
    assert out == "conflict"
    assert (vault_dir / TARGET_REL).read_bytes() == drifted.encode("utf-8")
    assert _n_snapshots(ledger_conn) == 0


def test_apply_errata_heading_level_drift_conflicts(vault_dir,
                                                    ledger_conn):
    # 标题级别漂移（## 背景 → ### 背景）= miss = conflict（§3.3 有意行为：
    # 标题行是节标识的一部分；heading 前缀形态级别严格）。
    doc = TARGET_DOC.replace("## 背景", "### 背景")
    (vault_dir / TARGET_REL).write_bytes(doc.encode("utf-8"))
    out = _apply_errata(ledger_conn, vault_dir, _apply_p())
    assert out == "conflict"
    assert _n_snapshots(ledger_conn) == 0


def test_apply_errata_target_missing_conflicts(vault_dir, ledger_conn):
    # 目标文档缺失（提案后被删）→ 文档漂移族 → conflict（零写；非 native
    # 可改——人复审：文档回来再 re-adopt 或 reject/rebase）。
    out = _apply_errata(ledger_conn, vault_dir, _apply_p())
    assert out == "conflict"
    assert _n_snapshots(ledger_conn) == 0
    assert not (vault_dir / "notes" / "doc.md").exists()


# ── ③ 原生·多命中 → 零写 + conflict ───────────────────────────────────────


def test_apply_errata_native_multi_hit_conflicts(vault_dir, ledger_conn):
    # ③ 同文档两个「## 背景」= 歧义 → 零写 + conflict（§3.3 宁可不换不可
    # 错换——非首命中即止）。
    dup = "# T\n\n## 背景\n\nfirst\n\n## B\n\n## 背景\n\nsecond\n"
    (vault_dir / "notes/dup.md").write_bytes(dup.encode("utf-8"))
    out = _apply_errata(ledger_conn, vault_dir,
                        _apply_p(target="notes/dup.md",
                                 section_current="## 背景\n\nfirst"))
    assert out == "conflict"
    assert (vault_dir / "notes/dup.md").read_bytes() == dup.encode("utf-8")
    assert _n_snapshots(ledger_conn) == 0


# ── ④ TOCTOU → 零写 + conflict（Review Focus #1） ─────────────────────────


def test_apply_errata_toctou_conflicts_zero_writes(vault_dir, ledger_conn,
                                                    monkeypatch):
    # ④ 命中校验后、写前文档被并发修改（声明值不符）→ 零写 + conflict——
    # 循 archive.py:537 rejected_toctou 先例（声明值重算）。注入缝 = span
    # 抽取之后（读→写窗口内的合法注入点）：真实 race 的确定性模拟。
    _write_target(vault_dir)
    real_extract = _ex.extract_unique_section

    def race(content, section):
        hit = real_extract(content, section)
        fp = vault_dir / TARGET_REL
        fp.write_bytes(fp.read_bytes() + "\n并发修改。\n".encode("utf-8"))
        return hit

    monkeypatch.setattr(_ex, "extract_unique_section", race)
    out = _apply_errata(ledger_conn, vault_dir, _apply_p())
    assert out == "conflict"
    # 并发版本原样保留（未被覆写）；修订文未落盘。
    after = (vault_dir / TARGET_REL).read_bytes()
    assert after.endswith("并发修改。\n".encode("utf-8"))
    assert "修订后文本".encode("utf-8") not in after
    assert _n_snapshots(ledger_conn) == 0
    assert not _ledger_mod._registry.get(TARGET_REL)


def test_apply_errata_toctou_deleted_between_read_and_write(vault_dir,
                                                             ledger_conn,
                                                             monkeypatch):
    # TOCTOU 边界：读后写前文档被删 → 声明值无法复核 → conflict（零写）。
    _write_target(vault_dir)
    real_extract = _ex.extract_unique_section

    def race(content, section):
        hit = real_extract(content, section)
        (vault_dir / TARGET_REL).unlink()
        return hit

    monkeypatch.setattr(_ex, "extract_unique_section", race)
    out = _apply_errata(ledger_conn, vault_dir, _apply_p())
    assert out == "conflict"
    assert not (vault_dir / TARGET_REL).exists()
    assert _n_snapshots(ledger_conn) == 0


# ── ⑤ 镜像（pin ∪ frontmatter 兜底）→ 零写 + repo_pending + 提示 ─────────


def test_apply_errata_mirror_pin_hit_repo_pending(vault_dir, db_conn,
                                                  ledger_conn, caplog):
    # ⑤ 镜像·pin 子树成员（机械且权威——裁决 2）→ 零写 + repo_pending +
    # best-effort 提示（repo 名 + dst）。adopt 期零命中校验（§2-3 明示）：
    # section_current 故意与文档不符——镜像路不校验现文。
    archive_state.set_pin(db_conn, "repo-x", ["1-项目"], time.time())
    rel = "1-项目/repo-x/notes/mirror.md"
    doc = "# Mirror\n\n## A\n\nvault 侧旧文。\n"
    (vault_dir / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault_dir / rel).write_bytes(doc.encode("utf-8"))
    before = (vault_dir / rel).read_bytes()
    with caplog.at_level(logging.INFO):
        out = _apply_errata(ledger_conn, vault_dir,
                            _apply_p(target=rel, section="## A",
                                     section_current="## A\n\ndrifted"))
    assert out == "repo_pending"
    assert (vault_dir / rel).read_bytes() == before  # 零写
    assert _n_snapshots(ledger_conn) == 0
    assert not _ledger_mod._registry.get(rel)
    assert not (vault_dir / "index" / "errata").exists()
    # best-effort 提示：repo 名 + vault dst 日志可见。
    msgs = [r.getMessage() for r in caplog.records]
    assert any("repo-x" in m and rel in m for m in msgs), msgs


def test_apply_errata_mirror_frontmatter_fallback_repo_pending(
        vault_dir, ledger_conn, caplog):
    # ⑤ 镜像·frontmatter 兜底（有 archive_frozen/archive_repo 而未命中 pin
    # → 保守路由，§2-4）→ 零写 + repo_pending + 提示（archive_repo 名 +
    # dst）。无 pin 在场（兜底独立于 pin 表）。
    rel = "notes/mirror.md"
    doc = ('---\narchive_sha: "abc123def456"\narchive_repo: "repo-y"\n'
           'archive_git: "789abc"\narchive_date: "2026-12-01"\n'
           'archive_frozen: true\n---\n\n# Mirror\n\n## A\n\nbody\n')
    (vault_dir / rel).write_bytes(doc.encode("utf-8"))
    before = (vault_dir / rel).read_bytes()
    with caplog.at_level(logging.INFO):
        out = _apply_errata(ledger_conn, vault_dir,
                            _apply_p(target=rel,
                                     section_current="## A\n\nbody"))
    assert out == "repo_pending"
    assert (vault_dir / rel).read_bytes() == before  # 零写（frontmatter 未动）
    assert _n_snapshots(ledger_conn) == 0
    msgs = [r.getMessage() for r in caplog.records]
    assert any("repo-y" in m and rel in m for m in msgs), msgs


def test_apply_errata_mirror_frontmatter_frozen_only_still_mirror(
        vault_dir, ledger_conn):
    # 兜底边界形态：仅 archive_frozen（无 archive_repo）→ 仍镜像（保守路
    # 由）；提示降级（repo 名未知）——best-effort 的 best-effort。
    rel = "notes/mirror2.md"
    doc = "---\narchive_frozen: true\n---\n\n# M\n\n## A\n\nbody\n"
    (vault_dir / rel).write_bytes(doc.encode("utf-8"))
    out = _apply_errata(ledger_conn, vault_dir, _apply_p(target=rel))
    assert out == "repo_pending"
    assert (vault_dir / rel).read_bytes() == doc.encode("utf-8")


def test_apply_errata_native_doc_without_frontmatter_is_native(
        vault_dir, ledger_conn):
    # 反向钉：普通文档（无归档 frontmatter、无 pin）= 原生路——兜底不误伤。
    # （① 的文档即此形态；此钉显式钉「无 stamp → 直改」分支。）
    _write_target(vault_dir)
    out = _apply_errata(ledger_conn, vault_dir, _apply_p())
    assert out == "merged"


# ── 结构缺陷（ValueError/_MergeFailed → 框架 park failed） ────────────────


def test_apply_errata_old_form_payload_raises_structural(vault_dir,
                                                         ledger_conn):
    # 旧形态 payload（无 section/section_revised）→ 结构 ValueError——
    # run_executor park failed（§3.5 期 0 drain：在途旧提案切换前清零，
    # 防御分支兜住漏网者）。
    _write_target(vault_dir)
    with pytest.raises(ValueError, match="section"):
        _apply_errata(ledger_conn, vault_dir, {
            "id": 1,
            "payload": {"target": TARGET_REL,
                        "contradiction": "c", "candidate": "k",
                        "rationale": "r",
                        "excerpts": [{"path": "a", "quote": "q1"},
                                     {"path": "b", "quote": "q2"}]},
            "source_refs": [TARGET_REL], "actor": "x", "run_id": "r",
        })


def test_apply_errata_missing_section_current_raises_structural(
        vault_dir, ledger_conn):
    # section_current 缺失（绕过工具直写的记录）→ 结构 ValueError——无命中
    # 校验锚的提案绝不盲改（Review Focus #4 陷阱的 executor 侧）。
    _write_target(vault_dir)
    with pytest.raises(ValueError, match="section_current"):
        _apply_errata(ledger_conn, vault_dir, _apply_p(section_current=None))


def test_apply_errata_non_str_section_revised_conflicts(vault_dir,
                                                        ledger_conn):
    # 裁决 6：schema _nonblank 类型宽（123/["x"] 可过非空闸）——executor
    # 类型自检：非串 section_revised → conflict（零写），绝不盲改。
    _write_target(vault_dir)
    before = (vault_dir / TARGET_REL).read_bytes()
    for bad in (123, ["## 背景\n\nx"], {"text": "x"}, True):
        out = _apply_errata(ledger_conn, vault_dir,
                            _apply_p(section_revised=bad))
        assert out == "conflict", bad
    assert (vault_dir / TARGET_REL).read_bytes() == before
    assert _n_snapshots(ledger_conn) == 0


def test_apply_errata_unsafe_target_parks(vault_dir, ledger_conn):
    # 路径守卫：target 走 safe_rel_path——越界路径 → _MergeFailed（park
    # failed，绝不写 vault 外；写边界防御：target 是提案载荷串）。
    from server.bgagent.executor import _MergeFailed
    with pytest.raises(_MergeFailed, match="illegal vault path"):
        _apply_errata(ledger_conn, vault_dir, _apply_p(target="../escape.md"))
    assert _n_snapshots(ledger_conn) == 0


# ── R2 旧载荷兼容裁决（spec 2026-12-11 §3.1：candidate 删出字段集） ────────
#
# 裁决核验（读面不炸的双保险）：① 读路径（scan/record）是 JSON 透传，绝
# 不对存储 payload 重验 ErrataPayload；② schema 面 extra="allow"——携带
# candidate 的旧载荷仍过闸（容忍是 candidate 专属：缺 section_revised 的
# 卡时代载荷仍拒，有意断裂 spec §7——另钉于 audit 文件网格）；③ executor
# 证据校验不再要 candidate——adopt 按命中路由，绝不因缺 candidate failed。


def test_stored_payload_with_candidate_reads_and_applies_without_blowup(
        vault_dir, ledger_conn):
    _write_target(vault_dir)
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-legacy-c", source_refs=[TARGET_REL], justification="j",
        payload={"target": TARGET_REL, "section": "## 背景",
                 "section_current": EXPECTED_CURRENT,
                 "section_revised": APPLY_REVISED,
                 "contradiction": "两注矛盾",
                 "candidate": "reading A",  # 旧键（卡时代残留）
                 "rationale": "dates",
                 "excerpts": [{"path": "notes/a.md", "quote": "q1", "label": "甲"},
                              {"path": "notes/b.md", "quote": "q2", "label": "乙"}]},
        title="legacy candidate pin")
    # ① 读面：JSON 透传——candidate 原样回读，无任何重验（list_proposals /
    #    get_proposal / scan 同经 _row_to_record 透传契约）。
    stored = proposals.record(ledger_conn, rec["id"])["payload"]
    assert stored["candidate"] == "reading A"
    # ② schema 面（读回容忍）：extra="allow"——携带 candidate 仍过闸。
    parsed, err = parse_payload("errata", stored)
    assert err is None, err
    # ③ executor 面：candidate 不再required——adopt 按命中路由（原生唯一
    #    命中 → merged），绝不因 candidate 缺失/在场而 failed。
    out = _apply_errata(ledger_conn, vault_dir,
                        proposals.record(ledger_conn, rec["id"]))
    assert out == "merged"
    assert (vault_dir / TARGET_REL).read_bytes() == \
        APPLY_EXPECTED_DOC.encode("utf-8")


# ── Task 6: repo_pending 混合关单 + 哨兵账龄 + 人工关单 ───────────────────
#
# 法源 spec 2026-12-09 §3.2-2b/§3.6（混合关单：回流命中 → 自动 merged；
# sha 变 + miss → 哨兵候选；长龄无动静 → 账龄提醒；人工关单 → rejected
# 附理由）+ Review Focus #5（repo_pending 不得静默沉没）。控制器裁决：
# 1（混合关单逻辑）/ 2（archive_sha 落地信号）/ 3（reject_reason 必填）/
# 4（repo 再导出——提示 log-only 不落提案）。


def _write_mirror(vault_dir: Path, rel: str, body: str,
                  repo: str = "repo-x") -> str:
    """回流形态的镜像文档：独立归档戳（自洽——archive_sha ==
    content_sha(body)，applier 回流写入的形状）+ body。二进制写入
    （Windows 换行纪律，AGENTS.md）。返回写入全文。"""
    from server.services.archive import content_sha, render_frontmatter
    text = (render_frontmatter(content_sha(body), repo, "abc1234",
                               "2026-12-10") + body)
    fp = vault_dir / rel
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(text.encode("utf-8"))
    return text


def _repo_pending_rec(ledger_conn, vault_dir, *, target, section_current,
                      section_revised, section: str = "## A"):
    """errata 提案驱动至 repo_pending（两段式：pending → processing →
    adopted → repo_pending——巡检消费的输入态；记录骨架直建，不经
    _apply_errata——巡检的输入是记录 + vault 文档，路由已由 T4 钉）。"""
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-patrol", source_refs=[target], justification="j",
        payload={"target": target, "section": section,
                 "section_current": section_current,
                 "section_revised": section_revised,
                 "contradiction": "两注矛盾",
                 "rationale": "dates",
                 "excerpts": [{"path": "notes/a.md", "quote": "q1", "label": "甲"},
                              {"path": "notes/b.md", "quote": "q2", "label": "乙"}]},
        title="errata patrol pin")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing",
                      actor="t")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "adopted",
                      actor="t")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "repo_pending",
                      actor="executor")
    return proposals.record(ledger_conn, rec["id"])


_MIRROR_REL = "1-项目/repo-x/mirror.md"
_MIRROR_OLD_BODY = "# Mirror\n\n## A\n\nvault 侧旧文。\n"
_CUR_OLD = "## A\n\nvault 侧旧文。"
_REV = "## A\n\n仓库修订文。\n"


def test_patrol_repo_pending_backflow_hit_auto_merged(vault_dir,
                                                      ledger_conn):
    # ① 回流文命中 section_revised（仓库侧修订落地 + 回流进镜像，戳自洽）
    # → 自动关单 merged（§3.2-2b 首条；repo_pending→merged，actor
    # executor——applied 已并入 merged，spec 2026-12-11 §3.6）。巡检零写：
    # 关单只动状态，vault 字节不变。
    # _REV 带标题行（旧载荷形态）→ 剥标题后比正文仍命中（2026-12-22 裁定
    # 兼容面——与 body-only 钉成对，两形态同关）。
    rec = _repo_pending_rec(ledger_conn, vault_dir, target=_MIRROR_REL,
                            section_current=_CUR_OLD, section_revised=_REV)
    _write_mirror(vault_dir, _MIRROR_REL,
                  "# Mirror\n\n## A\n\n仓库修订文。\n")
    before = (vault_dir / _MIRROR_REL).read_bytes()
    out = _ex._patrol_repo_pending(ledger_conn, vault_dir)
    assert out["closed"] == [rec["id"]]
    assert out["candidates"] == [] and out["aged"] == []
    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "merged"
    assert (vault_dir / _MIRROR_REL).read_bytes() == before  # 零写


def test_patrol_repo_pending_body_only_revised_backflow_hit_auto_merged(
        vault_dir, ledger_conn):
    # 2026-12-22 用户裁定契约面（spec §3.3 修订记录）：revised = 节正文
    # （不含标题行）→ 回流比对两侧剥标题行后比正文——body-only revised
    # 命中 → 自动关单。缺陷面：旧比对「节文（含标题行）== revised 归一」
    # 对 body-only revised 永不命中 → repo_pending 永不自动关单（沉没）。
    rec = _repo_pending_rec(ledger_conn, vault_dir, target=_MIRROR_REL,
                            section_current=_CUR_OLD,
                            section_revised="仓库修订文。")
    _write_mirror(vault_dir, _MIRROR_REL,
                  "# Mirror\n\n## A\n\n仓库修订文。\n")
    before = (vault_dir / _MIRROR_REL).read_bytes()
    out = _ex._patrol_repo_pending(ledger_conn, vault_dir)
    assert out["closed"] == [rec["id"]]
    assert proposals.record(ledger_conn, rec["id"])["status"] == "merged"
    assert (vault_dir / _MIRROR_REL).read_bytes() == before  # 零写


def test_patrol_repo_pending_body_drift_not_hit_surfaces_candidate(
        vault_dir, ledger_conn):
    # 回流比对判别力钉（body-only 形态）：镜像正文与 revised 正文不符
    # （人改写措辞）→ 不命中不自动关单；戳自洽 + section_current 不再命中
    # → 哨兵候选浮出（② 路照旧——落地信号但修订被改写）。
    rec = _repo_pending_rec(ledger_conn, vault_dir, target=_MIRROR_REL,
                            section_current=_CUR_OLD,
                            section_revised="仓库修订文。")
    _write_mirror(vault_dir, _MIRROR_REL,
                  "# Mirror\n\n## A\n\n仓库改写文。\n")
    out = _ex._patrol_repo_pending(ledger_conn, vault_dir)
    assert out["closed"] == []
    assert [c["id"] for c in out["candidates"]] == [rec["id"]]
    assert proposals.record(ledger_conn, rec["id"])["status"] == "repo_pending"


def test_patrol_repo_pending_body_starting_with_subheading_not_stripped(
        vault_dir, ledger_conn):
    # 剥标题判别力钉：正文自身以子标题开头（### 级、归一后不等于 span 标题）
    # → revised 首行标题形态**不**误剥（否则正文被截掉子标题行 → 假 miss）。
    # 两侧同剥 span 标题行后整段正文比对 → 命中关单。
    rec = _repo_pending_rec(ledger_conn, vault_dir, target=_MIRROR_REL,
                            section_current="## A\n\n### A1\n\ndeep text.",
                            section_revised="### A1\n\ndeep text.")
    _write_mirror(vault_dir, _MIRROR_REL,
                  "# Mirror\n\n## A\n\n### A1\n\ndeep text.\n")
    out = _ex._patrol_repo_pending(ledger_conn, vault_dir)
    assert out["closed"] == [rec["id"]]


def test_patrol_repo_pending_sha_change_miss_surfaces_candidate(
        vault_dir, ledger_conn, caplog):
    # ② 镜像 archive_sha 变更（回流——戳自洽）而 section_revised miss
    # （人改写措辞）→ 哨兵候选：不自动关单，浮出待人确认（§3.2-2b 次条）。
    # repo 名经 frontmatter 再导出（裁决 4——提示 log-only 不落提案）。
    rec = _repo_pending_rec(ledger_conn, vault_dir, target=_MIRROR_REL,
                            section_current=_CUR_OLD, section_revised=_REV)
    # 回流的修订被人改写了措辞（≠ section_revised 逐字）。
    _write_mirror(vault_dir, _MIRROR_REL,
                  "# Mirror\n\n## A\n\n仓库改写文。\n")
    before = (vault_dir / _MIRROR_REL).read_bytes()
    with caplog.at_level(logging.WARNING):
        out = _ex._patrol_repo_pending(ledger_conn, vault_dir)
    assert out["closed"] == []  # 不自动关单
    assert [c["id"] for c in out["candidates"]] == [rec["id"]]
    assert out["candidates"][0]["repo"] == "repo-x"  # 裁决 4 再导出
    assert proposals.record(ledger_conn, rec["id"])["status"] == "repo_pending"
    assert (vault_dir / _MIRROR_REL).read_bytes() == before  # 零写
    msgs = [r.getMessage() for r in caplog.records
            if r.levelno >= logging.WARNING]
    assert any(str(rec["id"]) in m for m in msgs), msgs  # 浮出（非静默）


def test_patrol_repo_pending_manual_vault_edit_is_not_landing_signal(
        vault_dir, ledger_conn):
    # ② 边界：vault 侧手改（戳不自洽 = tampered，classify() 同纪律）——
    # 非落地信号（手改下个归档周期蒸发），不建候选；落账龄路（此处未长龄
    # → 无浮出，态留 repo_pending）。宁可不关不可错关（§3.3 纪律延伸）。
    rec = _repo_pending_rec(ledger_conn, vault_dir, target=_MIRROR_REL,
                            section_current=_CUR_OLD, section_revised=_REV)
    _write_mirror(vault_dir, _MIRROR_REL, _MIRROR_OLD_BODY)
    fp = vault_dir / _MIRROR_REL
    fp.write_bytes(fp.read_bytes().replace(
        "vault 侧旧文。".encode("utf-8"), "手改文本。".encode("utf-8")))
    out = _ex._patrol_repo_pending(ledger_conn, vault_dir)
    assert out == {"closed": [], "candidates": [], "aged": []}
    assert proposals.record(ledger_conn, rec["id"])["status"] == "repo_pending"


def test_manual_close_repo_pending_rejected_reason_mandatory(
        vault_dir, ledger_conn):
    # ③ 人工关单出口（评审 must-fix #5 / 裁决 3）：reject 必附理由——
    # reject_reason 账本缺口〔5 条全 None〕同形修复。缺理由 → ValueError
    # 零写（态不动）；附理由 → rejected + 理由落账（proposals 行 +
    # proposal_transitions 行，非 None）。
    rec = _repo_pending_rec(ledger_conn, vault_dir, target=_MIRROR_REL,
                            section_current=_CUR_OLD, section_revised=_REV)
    for bad in ("", "   "):
        with pytest.raises(ValueError, match="reject_reason"):
            proposals.advance(ledger_conn, vault_dir, rec["id"], "rejected",
                              actor="human", reject_reason=bad)
    assert proposals.record(ledger_conn, rec["id"])["status"] == "repo_pending"
    out = proposals.advance(ledger_conn, vault_dir, rec["id"], "rejected",
                            actor="human", reject_reason="仓库侧不修")
    assert out["status"] == "rejected"
    assert out["reject_reason"] == "仓库侧不修"  # 非 None，落账
    rows = ledger_conn.execute(
        "SELECT reason FROM proposal_transitions WHERE proposal_id = ? "
        "AND to_status = 'rejected'", (rec["id"],)).fetchall()
    assert [r["reason"] for r in rows] == ["仓库侧不修"]  # 状态账同落


def test_patrol_repo_pending_long_age_surfaces_aging_reminder(
        vault_dir, ledger_conn, caplog):
    # ④ 长龄 repo_pending（无落地信号——文档仍提案期现文）→ 账龄提醒浮出
    # （Review Focus #5——不静默沉没）。TTL 不走窗（开问 7）：不自动关单，
    # 态留 repo_pending。未长龄（默认 now）→ 无浮出（静默待下周期）。
    rec = _repo_pending_rec(ledger_conn, vault_dir, target=_MIRROR_REL,
                            section_current=_CUR_OLD, section_revised=_REV)
    _write_mirror(vault_dir, _MIRROR_REL, _MIRROR_OLD_BODY)
    fresh = _ex._patrol_repo_pending(ledger_conn, vault_dir)
    assert fresh == {"closed": [], "candidates": [], "aged": []}
    with caplog.at_level(logging.WARNING):
        out = _ex._patrol_repo_pending(
            ledger_conn, vault_dir, now_ts=time.time() + 8 * 86400)
    assert out["closed"] == [] and out["candidates"] == []
    assert [a["id"] for a in out["aged"]] == [rec["id"]]
    assert out["aged"][0]["age_days"] == 8
    assert proposals.record(ledger_conn, rec["id"])["status"] == "repo_pending"
    msgs = [r.getMessage() for r in caplog.records
            if r.levelno >= logging.WARNING]
    assert any(str(rec["id"]) in m for m in msgs), msgs  # 浮出（非静默）


def test_repo_pending_patrol_runs_within_executor_cycle(vault_dir,
                                                        ledger_conn):
    # run_executor 接线钉：巡检随周期跑——回流命中同周期自动关单 +
    # summary 计数键（scheduler 对未知键无感，merged/expired/errors 形态不变）。
    from server.bgagent.executor import run_executor
    rec = _repo_pending_rec(ledger_conn, vault_dir, target=_MIRROR_REL,
                            section_current=_CUR_OLD, section_revised=_REV)
    _write_mirror(vault_dir, _MIRROR_REL,
                  "# Mirror\n\n## A\n\n仓库修订文。\n")
    summary = run_executor(vault_dir, ledger_conn)
    assert summary["repo_pending_applied"] == 1  # 计数键名沿用（metrics 消费者）
    assert summary["repo_pending_candidates"] == 0
    assert summary["repo_pending_aged"] == 0
    assert proposals.record(ledger_conn, rec["id"])["status"] == "merged"


def test_sentinel_prompt_carries_repo_pending_aging_section():
    # 哨兵提示词新内容钉（裁决 5）：repo_pending 账龄提醒段在场。§6.3 勘误
    # 保鲜巡检随卡模型退役于 T16（spec 2026-12-09 §3.4-7/§3.4-8 连带）——
    # 本段是 repo_pending 队列 concern，不受该退役影响（闸②链回显计数已随
    # Task 13 退役）。
    from pathlib import Path as _P
    text = (_P(__file__).resolve().parents[1]
            / "server" / "prompts" / "sentinel.md").read_text(encoding="utf-8")
    assert "repo_pending" in text  # 新 concern 段在场
    assert "勘误保鲜巡检" not in text  # §6.3 节已随卡模型撤回（T16 退役）


# ── Task 7: conflict 动作集（re-adopt / reject / rebase，§3.6 开问 5 裁决） ─
#
# 法源 spec 2026-12-09 §3.6（conflict 三动作全留）+ 控制器裁决 1-5：
# re-adopt = 重跑 _apply_errata（非裸 advance——须产副作用），merged →
# conflict→merged；conflict → 留 conflict 零写；repo_pending → 映射回
# conflict（conflict→repo_pending 非合法边——Task 4 Minor ③ 陷阱）。
# reject web 路由接线 conflict/repo_pending 源态（Task 6 ⚠️ #1 缺口）。
# rebase = 人另起新提案（无新代码——旧记录不可变，Q5）。


def _drifted_doc() -> bytes:
    """提案期后文档漂移形（节标题仍命中、现行文不符）——命中校验必 miss
    的最短路径（与 test_apply_errata_native_content_drift_conflicts 同形）。"""
    return TARGET_DOC.replace(
        "第一行现行文本。", "第一行已被改过。").encode("utf-8")


def _drive_to_conflict(vault_dir, ledger_conn, *, target=TARGET_REL,
                       section="## 背景", section_current=EXPECTED_CURRENT,
                       section_revised=APPLY_REVISED):
    """errata 提案经真实链驱动至 conflict：create → processing →
    awaiting_review → adopted → **真跑 _apply_errata**（文档须已漂移/缺失，
    命中校验才真 miss）→ advance adopted→conflict（executor 两段式同款）。
    返回 conflict 记录（真态，非强转）。"""
    rec = proposals.create(
        ledger_conn, vault_dir, "errata", actor="proofreader",
        run_id="r-t7", source_refs=[target], justification="j",
        payload={"target": target, "section": section,
                 "section_current": section_current,
                 "section_revised": section_revised,
                 "contradiction": "两注矛盾",
                 "rationale": "dates",
                 "excerpts": [{"path": "notes/a.md", "quote": "q1", "label": "甲"},
                              {"path": "notes/b.md", "quote": "q2", "label": "乙"}]},
        title="errata t7 pin")
    for to in ("processing", "awaiting_review", "adopted"):
        proposals.advance(ledger_conn, vault_dir, rec["id"], to, actor="t")
    outcome = _apply_errata(ledger_conn, vault_dir,
                            proposals.record(ledger_conn, rec["id"]))
    proposals.advance(ledger_conn, vault_dir, rec["id"], outcome,
                      actor="executor")
    return proposals.record(ledger_conn, rec["id"])


def _n_transitions(ledger_conn, proposal_id: int) -> int:
    return ledger_conn.execute(
        "SELECT COUNT(*) FROM proposal_transitions WHERE proposal_id = ?",
        (proposal_id,)).fetchone()[0]


# ── re-adopt：重跑直改（命中 → merged；仍 miss → 留 conflict 零写；
#    repo_pending → 映射 conflict） ─────────────────────────────────────────


def test_re_adopt_hit_merged_and_edits_doc_byte_exact(
        client, vault_dir, ledger_conn):
    # re-adopt 命中钉（裁决 1）：文档漂回后重跑直改 → conflict→merged +
    # 文档逐字节 = replace_section 结果 + snapshot pre-image 落账（副作用
    # 证明——裸 advance 只动状态不动文档，此钉杀之）。
    (vault_dir / TARGET_REL).write_bytes(_drifted_doc())
    rec = _drive_to_conflict(vault_dir, ledger_conn)
    assert rec["status"] == "conflict"  # 真 miss 驱动（非强转）
    # 人修复漂移（文档漂回提案期现文）→ re-adopt。
    _write_target(vault_dir)
    resp = client.post(f"/api/memory/proposals/{rec['id']}/re-adopt")
    assert resp.status_code == 200
    assert resp.json() == {"id": rec["id"], "status": "merged"}
    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "merged"
    # 副作用钉：文档逐字节改（§3.3 拼接边界独立推导值，非调 replace_section）。
    assert (vault_dir / TARGET_REL).read_bytes() == \
        APPLY_EXPECTED_DOC.encode("utf-8")
    # 直改写纪律随行：snapshot pre-image 一份（op=update）。
    assert _n_snapshots(ledger_conn) == 1
    # 状态账：conflict→merged 落 proposal_transitions，actor=human（console
    # 是人的面）。
    rows = ledger_conn.execute(
        "SELECT actor, to_status FROM proposal_transitions "
        "WHERE proposal_id = ? AND to_status = 'merged'",
        (rec["id"],)).fetchall()
    assert [(r["actor"], r["to_status"]) for r in rows] == \
        [("human", "merged")]


def test_re_adopt_still_miss_stays_conflict_zero_writes(
        client, vault_dir, ledger_conn):
    # 仍 miss 钉（TDD pin 2）：文档未修复 → 重跑仍 conflict → 留 conflict，
    # 零写——记录全 dict 不变（status/updated_at 都不动）、转移行零新增、
    # 文档字节不变、零 snapshot（no-op 重查，不产状态账噪音）。
    (vault_dir / TARGET_REL).write_bytes(_drifted_doc())
    rec = _drive_to_conflict(vault_dir, ledger_conn)
    before = proposals.record(ledger_conn, rec["id"])
    n_tr = _n_transitions(ledger_conn, rec["id"])
    doc_before = (vault_dir / TARGET_REL).read_bytes()
    resp = client.post(f"/api/memory/proposals/{rec['id']}/re-adopt")
    assert resp.status_code == 200
    assert resp.json() == {"id": rec["id"], "status": "conflict"}
    after = proposals.record(ledger_conn, rec["id"])
    assert after == before  # 全 dict 不变（含 updated_at——零写最强钉）
    assert _n_transitions(ledger_conn, rec["id"]) == n_tr
    assert (vault_dir / TARGET_REL).read_bytes() == doc_before
    assert _n_snapshots(ledger_conn) == 0


def test_re_adopt_repo_pending_maps_to_conflict_no_raise(
        client, vault_dir, db_conn, ledger_conn):
    # Task 4 Minor ③ 陷阱钉（裁决 1）：conflict 期间目标变镜像（pin 在途
    # 植入）→ _apply_errata 返 repo_pending——conflict→repo_pending 非合法
    # 边（TRANSITIONS conflict: {merged, conflict, rejected}），advance 必
    # raise。路由必须把 repo_pending 映射回 conflict：留 conflict，绝不炸。
    (vault_dir / TARGET_REL).write_bytes(_drifted_doc())
    rec = _drive_to_conflict(vault_dir, ledger_conn)
    assert rec["status"] == "conflict"
    # pin 在 conflict 期间植入 → notes/ 入镜像区（_mirror_by_pin 认领）。
    archive_state.set_pin(db_conn, "repo-x", ["notes"], time.time())
    doc_before = (vault_dir / TARGET_REL).read_bytes()
    resp = client.post(f"/api/memory/proposals/{rec['id']}/re-adopt")
    assert resp.status_code == 200  # 绝不 raise（映射回 conflict）
    assert resp.json() == {"id": rec["id"], "status": "conflict"}
    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "conflict"  # 留 conflict（镜像路零写）
    assert (vault_dir / TARGET_REL).read_bytes() == doc_before
    assert _n_snapshots(ledger_conn) == 0


def test_re_adopt_guards_404_422_wrong_status(client, vault_dir,
                                              ledger_conn):
    # 路由守卫钉（与 adopt/revive/reject 同构）：未知 id → 404；非整 id →
    # 422；非 conflict 源态 → 400（点名 must be conflict）。
    assert client.post(
        "/api/memory/proposals/999999/re-adopt").status_code == 404
    assert client.post(
        "/api/memory/proposals/abc/re-adopt").status_code == 422
    rec = proposals.create(
        ledger_conn, vault_dir, "summary", actor="consolidator",
        run_id="r-t7", source_refs=["notes/test.md"], justification="j")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "processing",
                      actor="t")
    proposals.advance(ledger_conn, vault_dir, rec["id"], "awaiting_review",
                      actor="t")
    resp = client.post(f"/api/memory/proposals/{rec['id']}/re-adopt")
    assert resp.status_code == 400
    assert "must be conflict" in resp.json()["detail"]
    assert proposals.record(ledger_conn, rec["id"])["status"] == \
        "awaiting_review"  # 守卫零写


# ── reject：web 路由接线 conflict / repo_pending 源态（Task 6 ⚠️ #1） ──────


def test_console_reject_accepts_conflict_with_reason(
        client, vault_dir, ledger_conn):
    # 裁决 2 钉：web reject 路由接受 conflict 源态（此前硬检 awaiting_review
    # ——哨兵「close manually」建议无 web 出口 = 缺口）。理由必填 + 落账。
    (vault_dir / TARGET_REL).write_bytes(_drifted_doc())
    rec = _drive_to_conflict(vault_dir, ledger_conn)
    resp = client.post(
        f"/api/memory/proposals/{rec['id']}/reject",
        json={"reason": "  文档已自愈，不再需要  "})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "rejected"
    assert body["reject_reason"] == "文档已自愈，不再需要"  # strip 照旧
    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "rejected"
    assert p["reject_reason"] == "文档已自愈，不再需要"  # 非 None 落账
    rows = ledger_conn.execute(
        "SELECT reason FROM proposal_transitions WHERE proposal_id = ? "
        "AND to_status = 'rejected'", (rec["id"],)).fetchall()
    assert [r["reason"] for r in rows] == ["文档已自愈，不再需要"]


def test_console_reject_accepts_repo_pending_with_reason(
        client, vault_dir, ledger_conn):
    # 裁决 2 钉（repo_pending 侧）：哨兵账龄提醒的人工出口在 web 面可达
    # （Task 6 只通了 advance() 闸——路由硬检 awaiting_review 是缺口）。
    rec = _repo_pending_rec(ledger_conn, vault_dir, target=_MIRROR_REL,
                            section_current=_CUR_OLD, section_revised=_REV)
    resp = client.post(
        f"/api/memory/proposals/{rec['id']}/reject",
        json={"reason": "仓库侧不修"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "rejected"
    p = proposals.record(ledger_conn, rec["id"])
    assert p["status"] == "rejected"
    assert p["reject_reason"] == "仓库侧不修"


def test_console_reject_conflict_requires_reason(
        client, vault_dir, ledger_conn):
    # 理由恒必填（路由级，先于源态判定）：conflict 记录缺理由/空白理由 →
    # 400，态不动。
    (vault_dir / TARGET_REL).write_bytes(_drifted_doc())
    rec = _drive_to_conflict(vault_dir, ledger_conn)
    assert client.post(
        f"/api/memory/proposals/{rec['id']}/reject", json={}
    ).status_code == 400
    assert client.post(
        f"/api/memory/proposals/{rec['id']}/reject", json={"reason": "  "}
    ).status_code == 400
    assert proposals.record(ledger_conn, rec["id"])["status"] == "conflict"


def test_console_reject_terminal_state_400(client, vault_dir, ledger_conn):
    # 终态不可关：merged（终态——applied 已并入）→ 400（源态集之外）。
    rec = proposals.create(
        ledger_conn, vault_dir, "summary", actor="consolidator",
        run_id="r-t7", source_refs=["notes/test.md"], justification="j")
    for to in ("processing", "awaiting_review", "adopted", "merged"):
        proposals.advance(ledger_conn, vault_dir, rec["id"], to, actor="t")
    resp = client.post(
        f"/api/memory/proposals/{rec['id']}/reject", json={"reason": "x"})
    assert resp.status_code == 400
    assert "merged" in resp.json()["detail"]


# ── rebase：人另起新提案（无新代码——旧 conflict 记录不可变，Q5；
#    2026-12-26 查重闸修订：conflict 在活跃集内——rebase 先关旧件
#    （conflict→rejected，状态机自带关闭边）再提新案，spec 2026-12-09
#    §3.1 修订记录）────────────────────────────────────────────────────────


def test_rebase_rejects_old_conflict_then_proposes_new(
        vault_dir, ledger_conn):
    # 裁决 3 钉（2026-12-26 查重闸修订版）：rebase = 人经既有 propose 面
    # 另起提案（真工具通道）→ 新提案 id；旧记录不可变（终态化后全 dict
    # 对比不再有任何迁移）。查重闸把 conflict 列入活跃集——旧件活跃期间
    # 同节新提案被拒（错误串含既有 #id）；人先 reject 旧件（rebase 的
    # 前置动作），再提新案即放行。
    (vault_dir / TARGET_REL).write_bytes(_drifted_doc())
    old = _drive_to_conflict(vault_dir, ledger_conn)
    # 闸前置钉：旧 conflict 件活跃 → 同 (target, section) 新提案被拒。
    blocked = _tool_call(vault_dir, ledger_conn, _payload())
    assert blocked.startswith("Error:"), blocked
    assert f"#{old['id']}" in blocked
    # 人关旧件（conflict→rejected，关闭边自带理由）——rebase 前置。
    proposals.advance(ledger_conn, vault_dir, old["id"], "rejected",
                      actor="human", reject_reason="rebase：修复文档后另起")
    before = proposals.record(ledger_conn, old["id"])
    # 人修复文档后经真 propose 面另起新提案（rebase 的全部动作）。
    _write_target(vault_dir)
    out = _tool_call(vault_dir, ledger_conn, _payload())
    assert out.startswith("proposal #"), out
    new = [p for p in proposals.scan(ledger_conn) if p["id"] != old["id"]]
    assert len(new) == 1
    assert new[0]["status"] == "awaiting_review"  # 新提案走正常审查闸
    # 旧记录不可变钉（Q5）：rebase 动作不触碰旧记录——全 dict 逐键不变。
    assert proposals.record(ledger_conn, old["id"]) == before
    assert before["status"] == "rejected"