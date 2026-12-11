# tests/test_errata_wiring.py
"""T11 退役形态接线钉：卡模型机器已退役，余下直改模型的接线面。

T11（spec 2026-12-09-errata-direct-edit）：errata_index 投影表 + 抽取/重建
机器（errata.py / errata_sql.py）随批退役；卡文件（``index/errata/*.md``）
是历史只读区，保留。旧 Task 1（db 层）/ Task 2（抽取/重建/接线）钉随函数
同批退役；本文件保留退役形态钉：executor 直改归因回环、读面退役形态、
base grounding、义务文档钉。
"""


# ── T11 退役钉：errata_index 表不再由 init_db 创建 ──────────────────────────

def test_errata_index_table_retired(db_conn):
    # R5 退役钉：init_db（db_conn fixture 走生产 schema-init）不再创建
    # errata_index——卡模型退役（抽取/重建/投影机器同批删除），读面数据源 =
    # proposals + change_log 权威双域。存量 index.db 的旧表随下次全量重建
    # 消亡（index.db 是可重建缓存，clear-first；显式 DROP 非必需）。
    tables = {r[0] for r in db_conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "errata_index" not in tables


def _w(vault, rel, text):
    (vault / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / rel).write_bytes(text.encode("utf-8"))   # 二进制写入（Windows 换行红线）


# ── Task 4 生产线接线钉：_apply_errata 直改 → change_log 归因回环 ──────────
# （ruling 9：旧「物化卡 → 抽取回环」钉随卡模型退役——_merge_errata 不再
# 存在；直改模型的接缝 = 节整换 + batch_id=proposal:<id> 归因。）

def test_production_errata_direct_edit_books_proposal_batch(vault_dir, db_conn,
                                                            ledger_conn):
    """生产线直改钉（spec 2026-12-09 §3.2 写纪律）：_apply_errata 新式
    payload → 目标节 [标题行, 最后命中行] 整换（逐字节，周围空行原样保留）
    + register 前置归因 batch_id=proposal:<id>——修订历史面（Task 14）以
    此键 join change_log；run_id 已在提案行上（裁决 4）。
    （_apply_errata 走 ledger_conn：snapshots 表在 ledger 侧；消费侧记账走
    db_conn：change_log 在 index 侧。）"""
    from server.bgagent.executor import _apply_errata

    _w(vault_dir, "notes/test.md", "# Test\n\n## A\n\nold body\n")
    out = _apply_errata(ledger_conn, vault_dir, {
        "id": 42,
        "payload": {"target": "notes/test.md", "section": "## A",
                    "section_current": "## A\n\nold body",
                    "section_revised": "## A\n\nnew body\n",
                    "contradiction": "两注矛盾",
                    "rationale": "日期冲突",
                    "excerpts": [{"path": "notes/test.md", "quote": "q1", "label": "甲"},
                                  {"path": "notes/test.md", "quote": "q2", "label": "乙"}]},
        "source_refs": ["notes/test.md"], "actor": "proofreader",
        "run_id": "batch-test",
    })
    assert out == "merged"
    # 逐字节：revised 自带尾换行 → 其空行元素插在周围空行之前（裁决 7）。
    assert (vault_dir / "notes/test.md").read_bytes() == (
        "# Test\n\n## A\n\nnew body\n\n".encode("utf-8"))
    # 归因回环：消费侧记账 = (executor, proposal:42)——batch_id 非 run_id。
    attribution = simulate_consumer(db_conn, vault_dir, "notes/test.md",
                                    "modified")
    assert attribution == ("executor", "proposal:42", False)


# ── Task 4（T10 退役）：read_doc 返回文档自身，无勘误注入 ──────────────────
#
# 勘误直改退役批（spec 2026-12-09）：文档自身即真相——propose → 人审 adopt →
# executor _apply_errata 直改目标节；read_doc 不再内联注入勘误 verdict。本节钉
# = 读面退役形态：卡文件（历史只读区）在盘也不进读面，read_doc 照旧返回文档
# 自身（无注入块、无锚降档标注、卡内容不进读面）；取代回显（横幅）不受扰；
# base grounding（meta["paths"] = [目标文档]）保留，勘误卡 lift 退役（Task 5
# 节）。T11 更新：errata_index 投影表已 drop——旧钉「勘误行在」前提消失，
# 种行调用同批移除（盘上卡文件保留：历史区只读且惰性）。

from server.agent.tools.read_doc import ReadDocTool
from server.agent.tools.tool import ToolContext
from server.vault.db.supersession_sql import insert_edge


def _card_file(vault, rel, target, section="## A", date="2026-12-08",
               candidate="现行值 Y", basis="[[notes/src.md]]"):
    """裁决书形态卡（_merge_errata 物化产物同形态）：frontmatter 法源 +
    裁决节（现行值 + 确权日期 + 依据）+ 矛盾摘录（证据附录，降档核对用）。"""
    _w(vault, rel,
       '---\ntarget: "%s"\nsection: "%s"\nerrata_on: %s\n---\n\n'
       "## 裁决\n\n"
       f"⚠️ 本节已过时。现行：{candidate}（确权于 {date}，依据 {basis}）\n\n"
       "## 矛盾\n矛盾描述\n\n"
       "摘录 A（notes/a.md）：q1\n摘录 B（notes/b.md）：q2\n"
       % (target, section, date))


def _read(vault_dir, db_conn, path, **kw):
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    return tool.call({"path": path, **kw}, ctx)


DOC_TWO_SECTIONS = "# Doc\n\n## A\n\nold wrong value\n\n## B\n\nother content\n"


def test_read_doc_returns_document_without_errata_injection(vault_dir, db_conn):
    # T10 退役钉：卡文件在盘（历史区）→ read_doc 返回文档自身照旧——无注入
    # 块（无「已确权勘误」声明行）、无锚降档标注、卡内容不进读面；<content>
    # 紧跟 File 头行（无取代声明 → 无横幅）。文档自身即真相。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    out = _read(vault_dir, db_conn, "notes/doc.md")
    lines = out.splitlines()
    assert lines[1] == "<content>"                    # 无横幅、无注入块
    assert "已确权勘误，效力先于正文" not in out       # 注入声明行不在
    assert "锚点未定位" not in out                    # 锚降档标注不在
    assert "现行：现行值 Y" not in out                # 卡内容不进读面
    assert "old wrong value" in out                  # 文档自身照旧返回


def test_read_doc_supersession_banner_survives_retirement(vault_dir, db_conn):
    # 取代回显（横幅）不受勘误退役影响：File 头行 → 横幅 → <content>（形态
    # 不变）；横幅内勘误计数标记已退役（T13——display = 路径 + 取代标记）；
    # 链上文档的勘误不再触发任何内联注入（T10——正文即文档自身）。
    _w(vault_dir, "notes/new.md", "# New\n")
    _w(vault_dir, "notes/old.md",
       '---\nsuperseded_by: ["[[new.md]]"]\nsupersession_on: 2026-12-01\n---\n'
       "# Old\n\n## A\n\nlegacy content\n")
    insert_edge(db_conn, "notes/old.md", "notes/new.md", "2026-12-01")
    _card_file(vault_dir, "index/errata/c1.md", "notes/old.md", "## A")
    out = _read(vault_dir, db_conn, "notes/old.md")
    lines = out.splitlines()
    assert lines[0].startswith("File: notes/old.md (")
    # 横幅逐字来自 helper（echo_line + resolve_chain display），位置与形态不动；
    # 计数标记已退役（T13）：链 display = 路径 + 取代端点标记，勘误不进横幅。
    assert lines[1] == ("[已被 notes/new.md 取代（2026-12-01）] "
                        "链：notes/old.md → notes/new.md（现行）")
    assert "携带" not in lines[1]            # 计数标记退役（卡文件在盘也不贴）
    assert lines[2] == "<content>"
    # 退役形态：正文无注入块（声明行/卡内容不进 body）
    assert "已确权勘误，效力先于正文" not in out
    assert "现行：现行值 Y" not in out
    assert "legacy content" in out          # 文档自身照旧返回


def test_read_doc_unwired_conn_reads_document(vault_dir):
    # conn 未接线 → 基础读不炸（取代回显 fail-open 同形态）；退役形态下
    # 读面本就不消费勘误——无注入块可言。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir)   # db_conn=None
    out = tool.call({"path": "notes/doc.md"}, ctx)
    assert "已确权勘误" not in out
    assert "old wrong value" in out


# ── Task 5（T10 退役）：base grounding 保留，勘误卡 lift 退役 ───────────────
#
# D9 base grounding（spec 2026-11-13 §5.2）：read_doc 上报 meta["paths"] =
# [目标文档] → 运行体既有一行 lift（runtime.py: meta.paths →
# agent.evidence_paths）收录——机制不动。勘误卡 lift（spec 2026-12-04
# §6.2）随内联注入退役：卡内容不再进上下文，卡路径不再随文档上报。


def test_read_doc_meta_paths_no_card_lift(vault_dir, db_conn):
    # T10 退役钉：卡文件在盘（历史区）→ meta.paths 仍 = [目标文档]——勘误卡
    # lift 已退（卡内容未进上下文 → 证据集不收）；base grounding（D9）保留。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    tool.call({"path": "notes/doc.md"}, ctx)
    assert ctx.last_meta["paths"] == ["notes/doc.md"]


def test_read_doc_no_errata_meta_paths_unchanged(vault_dir, db_conn):
    # 无勘误（conn 已接线但无卡）→ meta.paths 保持原形态 [目标文档]——
    # 既有钉（test_recall_feedback::test_read_doc_meta_paths 等）不得回归。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    tool.call({"path": "notes/doc.md"}, ctx)
    assert ctx.last_meta["paths"] == ["notes/doc.md"]


def test_read_doc_partial_read_meta_paths_base_only(vault_dir, db_conn):
    # 行段读（offset/limit）→ meta.paths 仍 = [目标文档]——base grounding 与
    # 读取范围无关；卡 lift 已退役（任何读段形态都无卡上报）。
    _w(vault_dir, "notes/doc.md",
       "# Doc\n\n## A\n\nold value\n\n## B\n\nother\n")
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    tool = ReadDocTool()
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn)
    out = tool.call({"path": "notes/doc.md", "offset": 7, "limit": 2}, ctx)
    assert "已确权勘误" not in out
    assert ctx.last_meta["paths"] == ["notes/doc.md"]


# 运行体级钉的假流式客户端（pattern：tests/test_egress_runtime.py）

import asyncio
from types import SimpleNamespace

from server.agent.agent import Agent
from server.agent.runtime import LoopRuntime
from server.agent.spec import AgentSpec
from server.agent.tools import TOOL_REGISTRY
from server.core.types import ModelConfig


def _chunk(content=None, tool_calls=None):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(delta=delta)
    return SimpleNamespace(usage=None, choices=[choice])


def _tc(index, id, name, arguments):
    return SimpleNamespace(
        index=index, id=id,
        function=SimpleNamespace(name=name, arguments=arguments))


def _astream(chunks):
    async def gen():
        for c in chunks:
            yield c
    return gen()


def _install_fake_client(monkeypatch, streams):
    state = {"i": 0}

    class _Completions:
        async def create(self, **kwargs):
            item = streams[state["i"]]
            state["i"] += 1
            return item

    class _Client:
        def __init__(self, **kw):
            self.chat = SimpleNamespace(completions=_Completions())

    monkeypatch.setattr("server.agent.runtime.AsyncOpenAI", _Client)


def test_read_doc_base_grounding_preserved_card_not_lifted(vault_dir, db_conn, monkeypatch):
    # 端到端钉（T10 退役形态）：read_doc 把目标文档路径 lift 进
    # agent.evidence_paths（D9 base grounding，既有机制不动）→ 文档引用
    # grounded == in_evidence。勘误卡 lift 已退役：卡文件在盘（历史区），卡
    # 路径不进证据集，引卡 ungrounded（卡内容未进上下文——诚实 grounding）。
    # 对照钉：未读文档仍 ungrounded（grounding 有判别力，非全过 vacuous）。
    _w(vault_dir, "notes/doc.md", DOC_TWO_SECTIONS)
    _w(vault_dir, "notes/other.md", "# Other\n\nunread content\n")
    _card_file(vault_dir, "index/errata/c1.md", "notes/doc.md", "## A")
    streams = [
        _astream([_chunk(tool_calls=[
            _tc(0, id="c1", name="read_doc",
                arguments='{"path": "notes/doc.md"}')])]),
        _astream([_chunk(content=(
            "现行值以勘误卡为准：[[index/errata/c1]]。"
            "原文见 [[notes/doc]]。对照 [[notes/other]] 未读。"))]),
    ]
    _install_fake_client(monkeypatch, streams)
    spec = AgentSpec(
        system_prompt="test",
        model=ModelConfig(model_id="m", base_url="http://x"),
        tools=[TOOL_REGISTRY["read_doc"]],
        max_rounds=3,
        vault_dir=vault_dir,
        db_conn=db_conn,
    )
    agent = Agent(spec, runtime=LoopRuntime())

    async def go():
        return [e async for e in agent.chat("go")]
    events = asyncio.run(go())

    # 运行体 lift：目标文档进会话证据集（既有 meta.paths → evidence 机制不回归）
    assert "notes/doc.md" in agent.evidence_paths
    # 勘误卡 lift 退役：卡路径不进证据集
    assert "index/errata/c1.md" not in agent.evidence_paths
    done = [e for e in events if e.type == "done"][-1]
    cites = {c["path"]: c for c in done.data["citations"]}
    # 目标文档引用 → in_evidence（D9 base grounding 保留）
    assert cites["notes/doc.md"]["grounded"] == "in_evidence"
    # 勘误卡引用 → ungrounded（卡内容未进上下文——诚实 grounding；卡文件在盘）
    assert cites["index/errata/c1.md"]["grounded"] == "ungrounded"
    assert cites["index/errata/c1.md"]["exists"] == "ok"
    # 对照：未读文档 → ungrounded（判别力钉）
    assert cites["notes/other.md"]["grounded"] == "ungrounded"


# ── Task 12（T12 退役）：§6.3 move 保鲜钩子退役 ───────────────────────────────
#
# 勘误直改退役批（spec 2026-12-09 §3.4-7）：卡退役后钩子读冻结表行、改写盘上
# 历史卡 frontmatter = 死代码变活雷 → 钩子函数与 apply_change moved 分支调用点
# 同批退役。Task 6 七钉（核心改写/正文保全/register 归因/递归安全/降格①②/
# docstring 钉）随钩子退役。哨兵 §6.3 保鲜巡检兜底行与其钉留置 T16
# （sentinel.md 退役）。注意区分：apply_change moved 分支「卡改名 → 新路径
# 重抽」（errata_extract_file）是抽取触发器，T11 已随批退役（函数随 errata.py
# 删除）——非本钩子站位。

from tests.conftest import simulate_consumer


# ── Task 7（T13 退役改述）：§6.4 勘误与取代链的交界（计数退役 + 义务文档）──
#
# 消费侧：取代链回显（resolve_chain display——三通道唯一 import 源）曾聚合旧
# 节点勘误数（「携带 N 条已确权勘误」标记）——已随勘误卡退役（spec 2026-12-09
# 直改退役批 §3.4-8）：display = 节点路径 + 取代端点标记，链回显只显路径。
# 计数函数 count_errata_for_target 与其单测已随函数在 T11（errata_index drop）
# 同批退役；链回显形态钉留 test_supersession_readside.py。生产侧 = 闸②吸收
# 核对义务文档化（义务存活、手段退役——sentinel.md:47 同批改述「新文档处理」）。

from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]


def test_absorption_obligation_documented():
    # 生产侧义务文档钉（Open Decision #3 默认落地 = 文档，非代码辅助）：
    # 闸②吸收核对义务在 sentinel 取代候选出口与 GLOSSARY 取代边词条在案。
    sentinel = (_REPO_ROOT / "server" / "prompts" / "sentinel.md").read_text(
        encoding="utf-8")
    assert "吸收核对" in sentinel
    assert "是否吸收" in sentinel
    glossary = (_REPO_ROOT / "GLOSSARY.md").read_text(encoding="utf-8")
    assert "吸收核对" in glossary


# ── T12 退役注记：register seam 钉 + 非 UTF-8 卡跳过钉随 move 钩子退役 ────────
#
# record()/consume() 两枚 seam 归因钉与非 UTF-8 卡跳过钉原为 §6.3 move 保鲜
# 钩子的卡改写归因路径而设——钩子随勘误直改退役批退役（spec 2026-12-09
# §3.4-7），钉随退役。ledger.record/consume 的 register 接线保留（apply_change
# 参数签名稳定保留，现未用）。哨兵 §6.3 保鲜巡检随 T16 批退役（sentinel.md
# §6.3 节整节作废——卡模型退役、无卡可保鲜），钉反转为退役负向钉。


def test_sentinel_errata_freshness_patrol_retired():
    # §6.3 保鲜巡检退役钉（T16，spec 2026-12-09 §3.4-7/§3.4-8 连带）：勘误卡
    # 模型退役后无卡可保鲜——哨兵保鲜巡检节与报告项随卡撤回（move 保鲜钩子
    # 已退役，两类不保鲜盲区随之失去对象）；repo_pending 账龄可见性另段承载
    # （钉在 test_errata_direct_edit.py::test_sentinel_prompt_carries_repo_pending_aging_section）。
    sentinel = (_REPO_ROOT / "server" / "prompts" / "sentinel.md").read_text(
        encoding="utf-8")
    assert "勘误保鲜巡检" not in sentinel  # §6.3 节已撤回（防卡时代兜底回流）
    assert "保鲜" not in sentinel          # 保鲜词汇整体退出哨兵提示词
