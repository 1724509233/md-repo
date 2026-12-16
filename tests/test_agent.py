"""Tests for agent tool schemas and safety guard."""
from __future__ import annotations

from pathlib import Path

import pytest

from server.agent import ToolContext, execute_tool
from server.vault.db.conn import init as register_db_conn


def test_validate_rejects_path_traversal(tmp_path: Path):
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    vault.mkdir()
    result = validate_tool_call("read_doc", {"path": "../etc/passwd"}, ChannelPolicy(vault))
    assert result is not None
    assert "outside vault" in result


def test_validate_rejects_absolute_path(tmp_path: Path):
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    vault.mkdir()
    result = validate_tool_call("read_doc", {"path": "/etc/passwd"}, ChannelPolicy(vault))
    assert result is not None
    assert "outside vault" in result


def test_validate_rejects_non_md(tmp_path: Path):
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    vault.mkdir()
    result = validate_tool_call("read_doc", {"path": "notes/file.txt"}, ChannelPolicy(vault))
    assert result is not None
    assert ".md" in result


def test_validate_rejects_sync_dir(tmp_path: Path):
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    vault.mkdir()
    result = validate_tool_call("write_doc", {"path": ".sync/index.db"}, ChannelPolicy(vault))
    assert result is not None
    assert ".sync" in result


def test_validate_rejects_sync_semantic_layer(tmp_path: Path):
    """spec §3.4: the syntax layer passes (recent_changes.path is an optional
    filter without the .md/.sync checks) — the semantic layer must reject a
    first-segment .sync path on its own, proving the authoritative boundary
    does not depend on the syntax layer."""
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    vault.mkdir()
    result = validate_tool_call(
        "recent_changes", {"path": ".sync/index.db"}, ChannelPolicy(vault))
    assert result is not None
    assert ".sync" in result


def test_validate_accepts_valid_path(tmp_path: Path):
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    vault.mkdir()
    result = validate_tool_call("read_doc", {"path": "notes/test.md"}, ChannelPolicy(vault))
    assert result is None


def test_validate_error_replays_input_and_type_hint(tmp_path: Path):
    """设计 §7：类型错误回放收到的原值 + int 正确写法提示。"""
    from server.agent.tools.read_doc import ReadDocTool

    tool = ReadDocTool()
    err = tool.validate({"path": "notes/test.md", "limit": "50 lines"})
    assert err is not None
    assert "got '50 lines'" in err
    assert "pass an integer, e.g. 50 (no quotes)" in err
    # call() 模板方法走同一条 validate 路径
    result = tool.call({"path": "notes/test.md", "limit": "50 lines"},
                       ToolContext(vault_dir=tmp_path))
    assert result == err


def test_tools_schema_has_twenty_tools():
    from server.agent import TOOLS

    names = {t["function"]["name"] for t in TOOLS}
    assert len(names) == 20
    assert names == {
        "read_doc", "search_docs", "list_files",
        "write_doc", "edit_doc", "delete_doc", "move_docs",
        "get_related_docs", "recent_changes", "recall_stats",
        "recall_feedback_stats",
        "propose_entity_index", "propose_relatedness", "propose_summary",
        "propose_errata", "propose_reminder",
        "list_proposals", "get_proposal", "adopt_proposal", "reject_proposal",
    }


def test_tool_permission_declarations():
    from server.agent.tools import TOOL_REGISTRY

    ask = {name for name, t in TOOL_REGISTRY.items() if t.permission == "ask"}
    allow = {name for name, t in TOOL_REGISTRY.items() if t.permission == "allow"}
    assert ask == {"write_doc", "edit_doc", "delete_doc", "move_docs",
                   "adopt_proposal", "reject_proposal"}  # adopt/reject = 人决策，红线 3 框架级 confirm 闸门（10-30 裁决）
    assert allow == {"read_doc", "search_docs", "list_files", "get_related_docs",
                     "recent_changes", "recall_stats", "recall_feedback_stats",
                     "propose_entity_index", "propose_relatedness",
                     "propose_summary", "propose_errata", "propose_reminder",
                     "list_proposals", "get_proposal"}
    assert ask.isdisjoint(allow)


def test_execute_get_related_docs(vault_dir, db_conn, ledger_conn):
    """get_related_docs returns linked documents."""
    from server.vault.db.graph_sql import init_graph
    from server.vault.orchestration.indexer import graph_extract_file

    init_graph(db_conn)
    # Create two linked docs at the vault root (bare wikilinks resolve relative to root).
    (vault_dir / "a.md").write_bytes(b"# A\n\nSee [[b]] for more.")
    (vault_dir / "b.md").write_bytes(b"# B\n\nBack to [[a]].")

    graph_extract_file(db_conn, vault_dir, "a.md")
    graph_extract_file(db_conn, vault_dir, "b.md")

    result = execute_tool("get_related_docs", {"path": "a.md"}, ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn))
    assert "b.md" in result


import hashlib


def test_execute_read_doc(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "test.md").write_bytes(b"# Hello\n\nWorld")

    result = execute_tool("read_doc", {"path": "notes/test.md"}, ToolContext(vault_dir=vault))
    assert "notes/test.md" in result
    assert "# Hello" in result
    assert "3 lines" in result


def test_execute_read_doc_offset_limit(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "big.md").write_bytes(b"line1\nline2\nline3\nline4\nline5\n")

    # Read lines 2-3
    result = execute_tool(
        "read_doc", {"path": "notes/big.md", "offset": 2, "limit": 2}, ToolContext(vault_dir=vault))
    assert "lines 2-3 of 5" in result
    assert "2: line2\n3: line3" in result
    assert "line1" not in result
    assert "line4" not in result

    # Read from line 4 to end
    result = execute_tool(
        "read_doc", {"path": "notes/big.md", "offset": 4}, ToolContext(vault_dir=vault))
    assert "lines 4-5 of 5" in result
    assert "4: line4\n5: line5" in result

    # Offset beyond file
    result = execute_tool(
        "read_doc", {"path": "notes/big.md", "offset": 99}, ToolContext(vault_dir=vault))
    assert "Error" in result
    assert "exceeds" in result


def test_execute_read_doc_truncation(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    # 200 lines of 50 chars each = 10000 chars total (> 8000 budget)
    lines = [f"line{i:03d} " + "x" * 42 + "\n" for i in range(1, 201)]
    (notes / "big.md").write_bytes("".join(lines).encode("utf-8"))

    result = execute_tool("read_doc", {"path": "notes/big.md"}, ToolContext(vault_dir=vault))
    assert "truncated" in result
    assert "more lines" in result
    assert "offset=" in result
    # Should show some lines but not all 200
    assert "line001" in result
    assert "line200" not in result
    # Extract the suggested offset
    import re
    m = re.search(r"offset=(\d+)", result)
    assert m, "should suggest next offset"
    next_offset = int(m.group(1))
    assert next_offset > 1

    # Continue reading from suggested offset
    result2 = execute_tool(
        "read_doc", {"path": "notes/big.md", "offset": next_offset}, ToolContext(vault_dir=vault))
    assert "line200" in result2 or "truncated" in result2


def test_execute_read_doc_small_no_truncation(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "small.md").write_bytes(b"hello\nworld\n")

    result = execute_tool("read_doc", {"path": "notes/small.md"}, ToolContext(vault_dir=vault))
    assert "truncated" not in result
    assert "1: hello\n2: world" in result


def test_execute_read_doc_numbered_format(tmp_path: Path):
    """read_doc numbers every line with its ABSOLUTE line number (`N: ` prefix)."""
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "big.md").write_bytes(b"line1\nline2\nline3\nline4\nline5\n")

    # Full read: numbering starts at 1.
    result = execute_tool("read_doc", {"path": "notes/big.md"}, ToolContext(vault_dir=vault))
    assert "1: line1\n" in result
    assert "5: line5" in result

    # Offset-aware: a read at offset=3 numbers lines 3, 4, 5 (not 1, 2, 3).
    result = execute_tool(
        "read_doc", {"path": "notes/big.md", "offset": 3}, ToolContext(vault_dir=vault))
    assert "3: line3\n4: line4\n5: line5" in result
    assert "1: line1" not in result
    assert "2: line2" not in result


def test_edit_doc_description_teaches_prefix_stripping():
    """edit_doc's schema tells the LLM to strip read_doc's `N: ` prefixes."""
    from server.agent.tools.edit_doc import EditDocArgs

    desc = EditDocArgs.model_fields["old_string"].description or ""
    assert "1: " in desc  # explicit example, OpenChamber-style clarity
    assert "raw" in desc.lower()


def test_execute_read_doc_not_found(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    vault.mkdir()
    result = execute_tool("read_doc", {"path": "missing.md"}, ToolContext(vault_dir=vault))
    assert "not found" in result


def test_execute_write_doc(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    vault.mkdir()
    ctx = ToolContext(vault_dir=vault)
    result = execute_tool(
        "write_doc", {"path": "notes/new.md", "content": "# New Doc"}, ctx)
    assert "Saved" in result
    # UI side-channel: structured char count, string contract unchanged.
    # paths = the written doc (D9 写侧证据集, 2026-12-16 用户裁: write_doc
    # only — runtime lifts it into the session evidence set).
    assert ctx.last_meta == {"chars": 9, "overwritten": False,
                             "paths": ["notes/new.md"]}
    fp = vault / "notes" / "new.md"
    assert fp.is_file()
    assert fp.read_bytes() == b"# New Doc"
    # Overwrite branch: meta distinguishes create vs overwrite.
    result2 = execute_tool(
        "write_doc", {"path": "notes/new.md", "content": "# v2"}, ctx)
    assert "overwritten" in result2
    assert ctx.last_meta == {"chars": 4, "overwritten": True,
                             "paths": ["notes/new.md"]}


def test_execute_edit_doc(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "edit.md").write_bytes(b"# Title\n\nOld text here.\n")

    result = execute_tool(
        "edit_doc",
        {"path": "notes/edit.md", "old_string": "Old text here.", "new_string": "New text here."}, ToolContext(vault_dir=vault))
    assert "Edited" in result
    assert (notes / "edit.md").read_bytes() == b"# Title\n\nNew text here.\n"


def test_execute_edit_doc_not_found(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "edit.md").write_bytes(b"# Title\n")

    result = execute_tool(
        "edit_doc",
        {"path": "notes/edit.md", "old_string": "nonexistent", "new_string": "x"}, ToolContext(vault_dir=vault))
    assert "Error" in result


def test_execute_edit_doc_multiple(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "edit.md").write_bytes(b"foo bar foo\n")

    result = execute_tool(
        "edit_doc",
        {"path": "notes/edit.md", "old_string": "foo", "new_string": "baz"}, ToolContext(vault_dir=vault))
    assert "Error" in result
    assert "2 times" in result


def test_execute_delete_doc(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "del.md").write_bytes(b"content")

    result = execute_tool("delete_doc", {"path": "notes/del.md"}, ToolContext(vault_dir=vault))
    assert "Moved to trash" in result
    assert not (vault / "notes" / "del.md").exists()
    # P4-4: deletion is a move into the trash (restorable), not an unlink.
    trashed = list((vault / ".trash").rglob("del.md"))
    assert len(trashed) == 1
    assert trashed[0].read_bytes() == b"content"


def test_execute_delete_doc_not_found(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    vault.mkdir()
    result = execute_tool("delete_doc", {"path": "missing.md"}, ToolContext(vault_dir=vault))
    assert "not found" in result


def test_execute_move_docs_batch(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "a.md").write_bytes(b"content a")
    (vault / "b.md").write_bytes(b"content b")
    (vault / "c.md").write_bytes(b"content c")

    result = execute_tool(
        "move_docs",
        {"moves": [
            {"from_path": "a.md", "to_path": "sub/a.md"},
            {"from_path": "b.md", "to_path": "sub/b.md"},
            {"from_path": "c.md", "to_path": "other/c.md"},
        ]}, ToolContext(vault_dir=vault))
    assert "Moved 3 file(s)" in result
    assert not (vault / "a.md").exists()
    assert not (vault / "b.md").exists()
    assert not (vault / "c.md").exists()
    assert (vault / "sub" / "a.md").read_bytes() == b"content a"
    assert (vault / "sub" / "b.md").read_bytes() == b"content b"
    assert (vault / "other" / "c.md").read_bytes() == b"content c"


def test_execute_move_docs_updates_references(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "old.md").write_bytes(b"# Old Doc")
    (vault / "linker.md").write_bytes(b"See [[old]] for details.\nAlso [[old|alias]].")

    result = execute_tool(
        "move_docs",
        {"moves": [{"from_path": "old.md", "to_path": "new.md"}]}, ToolContext(vault_dir=vault))
    assert "Moved 1 file(s)" in result
    # Reference should be updated in linker.md
    linker_content = (vault / "linker.md").read_bytes().decode()
    assert "[[new]]" in linker_content
    assert "[[new|alias]]" in linker_content
    assert "[[old]]" not in linker_content


def test_move_docs_dir_rename_rewrites_all_variants(tmp_path: Path):
    """Issue 2026-11-20 沙箱复现：目录改名（stem 不变）后 0/20 链接被改写。
    正文断言覆盖 issue 要求的链接变体；裸名链接因 stem 未变仍有效，保持。"""
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "disccussions").mkdir()
    (vault / "disccussions" / "MOC.md").write_bytes(b"# MOC")
    (vault / "ref.md").write_bytes(
        b"1:[[disccussions/MOC.md]]\n"
        b"2:[[disccussions/MOC|alias]]\n"
        b"3:[[disccussions/MOC.md#sec]]\n"
        b"4:[[disccussions/MOC.md\\|tbl]]\n"
        b"5:[[MOC]]\n")

    result = execute_tool(
        "move_docs",
        {"moves": [{"from_path": "disccussions/MOC.md",
                    "to_path": "discussions/MOC.md"}]},
        ToolContext(vault_dir=vault))
    assert "Updated references in 1 file(s)" in result
    text = (vault / "ref.md").read_bytes().decode()
    assert "[[discussions/MOC.md]]" in text
    assert "[[discussions/MOC|alias]]" in text
    assert "[[discussions/MOC.md#sec]]" in text
    assert "[[discussions/MOC.md\\|tbl]]" in text
    assert "[[MOC]]" in text  # 目录改名不改 stem，裸名链接依旧解析
    assert "disccussions" not in text


def test_move_docs_reports_zero_ref_updates(tmp_path: Path):
    """建议 1（可见事件）：无引用可改时也必须报告 refs_updated=0——
    静默与「pass 没跑」不可区分正是 22 条死链无人察觉的成因。"""
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "lonely.md").write_bytes(b"x")

    result = execute_tool(
        "move_docs",
        {"moves": [{"from_path": "lonely.md", "to_path": "sub/lonely.md"}]},
        ToolContext(vault_dir=vault))
    assert "Updated references in 0 file(s)" in result


def test_execute_move_docs_missing_source(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "a.md").write_bytes(b"a")

    result = execute_tool(
        "move_docs",
        {"moves": [
            {"from_path": "a.md", "to_path": "sub/a.md"},
            {"from_path": "missing.md", "to_path": "sub/missing.md"},
        ]}, ToolContext(vault_dir=vault))
    assert "not found" in result
    # No moves should have been performed
    assert (vault / "a.md").exists()


def test_execute_move_docs_dest_conflict(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "a.md").write_bytes(b"a")
    (vault / "b.md").write_bytes(b"existing b")

    result = execute_tool(
        "move_docs",
        {"moves": [{"from_path": "a.md", "to_path": "b.md"}]}, ToolContext(vault_dir=vault))
    assert "already exists" in result
    # No move should have been performed
    assert (vault / "a.md").exists()


def test_validate_move_docs_rejects_duplicate_from(tmp_path: Path):
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    vault.mkdir()
    result = validate_tool_call(
        "move_docs",
        {"moves": [
            {"from_path": "a.md", "to_path": "x.md"},
            {"from_path": "a.md", "to_path": "y.md"},
        ]},
        ChannelPolicy(vault),
    )
    assert result is not None
    assert "duplicate" in result


def test_validate_move_docs_rejects_conflict(tmp_path: Path):
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    vault.mkdir()
    # to_path of one move is from_path of another
    result = validate_tool_call(
        "move_docs",
        {"moves": [
            {"from_path": "a.md", "to_path": "b.md"},
            {"from_path": "b.md", "to_path": "c.md"},
        ]},
        ChannelPolicy(vault),
    )
    assert result is not None
    assert "conflicts" in result


def test_execute_list_files(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "a.md").write_bytes(b"a")
    (notes / "b.md").write_bytes(b"b")
    (vault / ".sync").mkdir()
    (vault / ".sync" / "skip.md").write_bytes(b"skip")

    result = execute_tool("list_files", {}, ToolContext(vault_dir=vault))
    assert "notes/a.md" in result
    assert "notes/b.md" in result
    assert ".sync" not in result


def test_execute_list_files_depth_and_cap(tmp_path: Path):
    """max_depth 按 base 以下路径分量计数；max_results 排序后截断并附注
    （backlog #16 scoped-down：仅参数面，输出仍为扁平排序路径列表）。"""
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    (vault / "notes").mkdir(parents=True)
    (vault / "notes" / "deep" / "deeper").mkdir(parents=True)
    (vault / "top.md").write_bytes(b"t")
    (vault / "notes" / "a.md").write_bytes(b"a")
    (vault / "notes" / "deep" / "b.md").write_bytes(b"b")
    (vault / "notes" / "deep" / "deeper" / "c.md").write_bytes(b"c")
    ctx = ToolContext(vault_dir=vault)

    # max_depth=1（dir=notes）：仅 notes 直属文件
    result = execute_tool("list_files", {"dir": "notes", "max_depth": 1}, ctx)
    assert result == "notes/a.md"

    # max_depth=2：+ 一层子目录；deeper/ 被排除
    result = execute_tool("list_files", {"dir": "notes", "max_depth": 2}, ctx)
    assert result == "notes/a.md\nnotes/deep/b.md"

    # max_depth 缺省 = 不限深（向后兼容）
    result = execute_tool("list_files", {"dir": "notes"}, ctx)
    assert result == "notes/a.md\nnotes/deep/b.md\nnotes/deep/deeper/c.md"

    # max_results 截断：排序后取前 2，附截断注记；count 仍报全量
    ctx.last_meta = None
    result = execute_tool("list_files", {"dir": "notes", "max_results": 2}, ctx)
    assert result == ("notes/a.md\nnotes/deep/b.md\n"
                      "... (truncated: showing 2 of 3 files)")
    assert ctx.last_meta == {"count": 3}

    # max_results 大于总数 → 无注记（字节等价旧输出）
    result = execute_tool("list_files", {"dir": "notes", "max_results": 50}, ctx)
    assert result == "notes/a.md\nnotes/deep/b.md\nnotes/deep/deeper/c.md"


def test_execute_search_docs(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "react.md").write_bytes(b"React component patterns")
    (notes / "vue.md").write_bytes(b"Vue reactivity system")

    result = execute_tool("search_docs", {"query": "react"}, ToolContext(vault_dir=vault))
    assert "react.md" in result


import asyncio
from unittest.mock import AsyncMock, MagicMock, patch


def _make_chunk(content=None, tool_calls=None, finish_reason=None,
                reasoning=None):
    """Build a mock streaming chunk. ``reasoning`` 走 provider 私有思考字段
    （reasoning_content，runtime chunk 循环第一优先键——通道二 r6 随行进 blob）。"""
    delta = MagicMock()
    delta.content = content
    delta.tool_calls = tool_calls
    delta.reasoning_content = reasoning
    choice = MagicMock()
    choice.delta = delta
    choice.finish_reason = finish_reason
    chunk = MagicMock()
    chunk.choices = [choice]
    return chunk


def _make_agent(tmp_path: Path, max_rounds: int = 15, auto_approve: bool = False,
                session_id: str = ""):
    """Build an Agent with a mock model config and an empty vault.

    ``session_id`` 非空 = 聊天 run（有锚环境，r8：interrupted 行盖 message_id
    身份戳的判据）；默认空 = bgagent 等同款的无锚形态。"""
    from server.agent import Agent, AgentSpec, ModelConfig

    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    spec = AgentSpec(
        system_prompt="test",
        model=ModelConfig(model_id="m", base_url="http://x", api_key="k"),
        tools=[],
        max_rounds=max_rounds,
        vault_dir=vault,
        auto_approve=auto_approve,
    )
    return Agent(spec, session_id=session_id), vault


def _sse(event) -> str:
    """Format an Event as an SSE line (same as the API layer)."""
    from server.agent import sse

    return sse(event.type, event.data)


def test_agent_empty_shared_list_seeded_in_place(tmp_path: Path):
    """回归钉（feedback 404，2026-11-20）：Agent(messages=[]) 必须就地播种、
    绝不换绑。空 list 的对象身份是与 SessionManager 的共享契约——
    routes/agent.py 的 _get_agent 传入的正是 manager 缓存里的那个 list，
    persist() 持久化 agent 手里的 list，feedback 等读路径再经
    get_or_create() 取回 manager 的 list。播种时换绑 = 两侧静默分家：
    库里写的是 agent 的新 list，读侧永远拿到旧空 list，新会话的终帧消息
    不可寻址（/api/agent/feedback 必 404）。"""
    from server.agent import Agent, AgentSpec, ModelConfig

    vault = tmp_path / "vault"
    vault.mkdir()
    spec = AgentSpec(
        system_prompt="test",
        model=ModelConfig(model_id="m", base_url="http://x", api_key="k"),
        tools=[],
        max_rounds=15,
        vault_dir=vault,
    )
    shared: list = []
    agent = Agent(spec, messages=shared)
    assert agent.messages is shared
    assert shared and shared[0]["role"] == "system"


def test_agent_loop_no_tools(tmp_path: Path):
    """LLM returns text only → done event."""
    agent, vault = _make_agent(tmp_path)

    chunk = _make_chunk(content="Hello!", finish_reason="stop")
    mock_stream = AsyncMock()
    mock_stream.__aiter__ = lambda s: _async_iter([chunk])

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=mock_stream)

    async def run():
        return [_sse(e) async for e in agent.chat("hi")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    assert any('"type": "token"' in e for e in events)
    assert any('"type": "done"' in e for e in events)


def test_agent_loop_token_usage(tmp_path: Path):
    """Final chunk carries usage → token_usage event with used=150."""
    agent, vault = _make_agent(tmp_path)

    # Content chunk
    content_chunk = _make_chunk(content="Hi!", finish_reason="stop")
    # Final usage chunk: empty choices, usage populated
    usage_chunk = MagicMock()
    usage_chunk.choices = []
    usage_chunk.usage = MagicMock(prompt_tokens=100, completion_tokens=50)

    mock_stream = AsyncMock()
    mock_stream.__aiter__ = lambda s: _async_iter([content_chunk, usage_chunk])

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=mock_stream)

    async def run():
        return [_sse(e) async for e in agent.chat("hi")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    usage_events = [e for e in events if '"type": "token_usage"' in e]
    assert len(usage_events) == 1
    import json as _json
    payload = _json.loads(usage_events[0].split("data: ", 1)[1])
    assert payload["used"] == 150
    assert payload["total"] == 16384
    # 增量键 prompt/completion（bgagent runner 口径用；used/total/percent 保留）
    assert payload["prompt"] == 100
    assert payload["completion"] == 50


def test_agent_loop_with_tool_call(tmp_path: Path):
    """LLM returns tool_call → execute → feed back → final text."""
    agent, vault = _make_agent(tmp_path)
    notes = vault / "notes"
    notes.mkdir(parents=True)
    (notes / "test.md").write_bytes(b"# Test")

    # Chunk 1: tool call
    tc = MagicMock()
    tc.index = 0
    tc.id = "call_1"
    tc.function = MagicMock()
    tc.function.name = "read_doc"
    tc.function.arguments = '{"path": "notes/test.md"}'
    chunk1 = _make_chunk(tool_calls=[tc], finish_reason="tool_calls")

    # Chunk 2: final text
    chunk2 = _make_chunk(content="Done reading.", finish_reason="stop")

    mock_stream1 = AsyncMock()
    mock_stream1.__aiter__ = lambda s: _async_iter([chunk1])
    mock_stream2 = AsyncMock()
    mock_stream2.__aiter__ = lambda s: _async_iter([chunk2])

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[mock_stream1, mock_stream2]
    )

    async def run():
        return [_sse(e) async for e in agent.chat("read test.md")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    assert any('"type": "tool_call"' in e for e in events)
    assert any('"type": "tool_result"' in e for e in events)
    assert any("notes/test.md" in e for e in events)
    assert any('"type": "done"' in e for e in events)


def test_agent_loop_write_requires_confirm(tmp_path: Path):
    """Write tool → confirm_request → user approves → execute."""
    agent, vault = _make_agent(tmp_path)

    tc = MagicMock()
    tc.index = 0
    tc.id = "call_w"
    tc.function = MagicMock()
    tc.function.name = "write_doc"
    tc.function.arguments = '{"path": "new.md", "content": "# New"}'
    chunk1 = _make_chunk(tool_calls=[tc], finish_reason="tool_calls")

    chunk2 = _make_chunk(content="Saved.", finish_reason="stop")

    mock_stream1 = AsyncMock()
    mock_stream1.__aiter__ = lambda s: _async_iter([chunk1])
    mock_stream2 = AsyncMock()
    mock_stream2.__aiter__ = lambda s: _async_iter([chunk2])

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[mock_stream1, mock_stream2]
    )

    async def run():
        events = []
        async for event in agent.chat("create new.md"):
            line = _sse(event)
            events.append(line)
            if '"type": "confirm_request"' in line and "call_w" in line:
                agent.confirm("call_w", True)
        return events

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    assert any('"type": "confirm_request"' in e for e in events)
    assert any('"type": "tool_result"' in e for e in events)
    assert (vault / "new.md").is_file()


def test_agent_loop_confirm_no_stale_value(tmp_path: Path):
    """A confirm value left over from a previous request must NOT be consumed
    by the next tool_call. Each confirm is matched by tool_call_id."""
    agent, vault = _make_agent(tmp_path)

    # Round 1: write_doc tool call (will wait for confirm)
    tc1 = MagicMock()
    tc1.index = 0
    tc1.id = "call_1"
    tc1.function = MagicMock()
    tc1.function.name = "write_doc"
    tc1.function.arguments = '{"path": "a.md", "content": "# A"}'
    chunk1 = _make_chunk(tool_calls=[tc1], finish_reason="tool_calls")

    # Round 2: another write_doc tool call (must NOT consume stale confirm)
    tc2 = MagicMock()
    tc2.index = 0
    tc2.id = "call_2"
    tc2.function = MagicMock()
    tc2.function.name = "write_doc"
    tc2.function.arguments = '{"path": "b.md", "content": "# B"}'
    chunk2 = _make_chunk(tool_calls=[tc2], finish_reason="tool_calls")

    # Round 3: final text
    chunk3 = _make_chunk(content="Done.", finish_reason="stop")

    mock_stream1 = AsyncMock()
    mock_stream1.__aiter__ = lambda s: _async_iter([chunk1])
    mock_stream2 = AsyncMock()
    mock_stream2.__aiter__ = lambda s: _async_iter([chunk2])
    mock_stream3 = AsyncMock()
    mock_stream3.__aiter__ = lambda s: _async_iter([chunk3])

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[mock_stream1, mock_stream2, mock_stream3]
    )

    async def run():
        events = []
        async for event in agent.chat("write two files"):
            line = _sse(event)
            events.append(line)
            # After first confirm_request, simulate user approving call_1
            if '"type": "confirm_request"' in line and "call_1" in line:
                agent.confirm("call_1", True)
            # After second confirm_request, do NOT approve — task will be cancelled
        return events

    import asyncio as aio

    async def driver():
        task = aio.ensure_future(run())
        # Give the loop time to reach the first confirm and process it
        await aio.sleep(0.1)
        # Now approve call_1 if not already done (race-safe)
        entry = agent.pending_confirms.get("call_1")
        if entry is not None and not entry["event"].is_set():
            agent.confirm("call_1", True)
        await aio.sleep(0.1)
        # The loop should now be waiting on call_2's confirm.
        # Simulate: user does NOT click anything. Cancel the task (page refresh).
        task.cancel()
        try:
            await task
        except aio.CancelledError:
            pass

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        aio.run(driver())

    # call_1 was approved → a.md should exist
    assert (vault / "a.md").is_file()
    # call_2 was NOT approved → b.md should NOT exist
    assert not (vault / "b.md").exists()


def test_agent_loop_confirm_reject_by_id(tmp_path: Path):
    """Rejecting a specific tool_call by id does not affect other calls."""
    agent, vault = _make_agent(tmp_path)

    tc1 = MagicMock()
    tc1.index = 0
    tc1.id = "call_r"
    tc1.function = MagicMock()
    tc1.function.name = "write_doc"
    tc1.function.arguments = '{"path": "r.md", "content": "# R"}'
    chunk1 = _make_chunk(tool_calls=[tc1], finish_reason="tool_calls")

    chunk2 = _make_chunk(content="OK.", finish_reason="stop")

    mock_stream1 = AsyncMock()
    mock_stream1.__aiter__ = lambda s: _async_iter([chunk1])
    mock_stream2 = AsyncMock()
    mock_stream2.__aiter__ = lambda s: _async_iter([chunk2])

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[mock_stream1, mock_stream2]
    )

    async def run():
        events = []
        async for event in agent.chat("write r.md"):
            line = _sse(event)
            events.append(line)
            if '"type": "confirm_request"' in line and "call_r" in line:
                agent.confirm("call_r", False)  # reject
        return events

    import asyncio as aio
    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = aio.run(run())

    assert any('"type": "confirm_request"' in e for e in events)
    assert any('"rejected": true' in e for e in events)
    # 人工拒绝路径文案钉（backlog #15）：与超时自动拒文案互斥
    assert any('"type": "tool_result"' in e and '"rejected": true' in e
               and "User rejected this operation." in e for e in events)
    assert not (vault / "r.md").exists()


def _async_iter(items):
    """Create an async iterator from a list."""
    async def gen():
        for item in items:
            yield item
    return gen()


# ── recent_changes ──────────────────────────────────────────────

def test_parse_since_relative():
    from server.agent import parse_since
    import time

    now = time.time()
    assert abs(parse_since("5m") - (now - 300)) < 5
    assert abs(parse_since("1h") - (now - 3600)) < 5
    assert abs(parse_since("2d") - (now - 172800)) < 5


def test_parse_since_epoch():
    from server.agent import parse_since

    assert parse_since("1762108800") == 1762108800.0


def test_parse_since_iso():
    from server.agent import parse_since
    from datetime import datetime

    result = parse_since("2026-10-02T14:00:00")
    expected = datetime(2026, 10, 2, 14, 0, 0).timestamp()
    assert abs(result - expected) < 1


def test_parse_since_invalid():
    from server.agent import parse_since

    assert parse_since("garbage") == 0.0


def test_execute_recent_changes(tmp_path: Path):
    from server.agent import execute_tool
    from server.vault.db.schema import init_db
    from server.vault.orchestration.file_ops import apply_change

    vault = tmp_path / "vault"
    vault.mkdir()
    conn = init_db(vault / ".sync" / "index.db")
    register_db_conn(conn, None)

    # Create some changes
    (vault / "notes").mkdir()
    (vault / "notes" / "a.md").write_bytes(b"hello")
    apply_change(conn, vault, "notes/a.md", "created", source="web")
    apply_change(conn, vault, "notes/a.md", "modified", source="agent")
    (vault / "notes" / "b.md").write_bytes(b"world")
    apply_change(conn, vault, "notes/b.md", "created", source="mcp")

    result = execute_tool("recent_changes", {}, ToolContext(vault_dir=vault, db_conn=conn))
    assert "web" in result
    assert "agent" in result
    assert "mcp" in result
    assert "notes/a.md" in result
    assert "notes/b.md" in result


def test_execute_recent_changes_filter(tmp_path: Path):
    from server.agent import execute_tool
    from server.vault.db.schema import init_db
    from server.vault.orchestration.file_ops import apply_change

    vault = tmp_path / "vault"
    vault.mkdir()
    conn = init_db(vault / ".sync" / "index.db")
    register_db_conn(conn, None)

    (vault / "notes").mkdir()
    (vault / "notes" / "a.md").write_bytes(b"hello")
    apply_change(conn, vault, "notes/a.md", "created", source="web")
    (vault / "notes" / "b.md").write_bytes(b"world")
    apply_change(conn, vault, "notes/b.md", "created", source="agent")

    # Filter by path
    result = execute_tool(
        "recent_changes", {"path": "notes/a.md"}, ToolContext(vault_dir=vault, db_conn=conn)
    )
    assert "notes/a.md" in result
    assert "notes/b.md" not in result

    # Filter by source
    result = execute_tool(
        "recent_changes", {"source": "agent"}, ToolContext(vault_dir=vault, db_conn=conn)
    )
    assert "notes/b.md" in result
    assert "notes/a.md" not in result


def test_execute_recent_changes_empty(tmp_path: Path):
    from server.agent import execute_tool
    from server.vault.db.schema import init_db

    vault = tmp_path / "vault"
    vault.mkdir()
    conn = init_db(vault / ".sync" / "index.db")
    register_db_conn(conn, None)

    result = execute_tool("recent_changes", {}, ToolContext(vault_dir=vault, db_conn=conn))
    assert "No recent changes" in result


def test_execute_recent_changes_no_db(tmp_path: Path):
    from server.agent import execute_tool

    vault = tmp_path / "vault"
    vault.mkdir()
    result = execute_tool("recent_changes", {}, ToolContext(vault_dir=vault))
    assert "Error" in result


def test_execute_recent_changes_dir_prefix(tmp_path: Path):
    """path="test2" returns test2 itself + everything under test2/, not test3."""
    from server.agent import execute_tool
    from server.vault.db.changes import log_change
    from server.vault.db.schema import init_db
    from server.vault.orchestration.file_ops import apply_change

    vault = tmp_path / "vault"
    vault.mkdir()
    conn = init_db(vault / ".sync" / "index.db")
    register_db_conn(conn, None)

    (vault / "test2").mkdir()
    (vault / "test2" / "a.md").write_bytes(b"a")
    (vault / "test2" / "b.md").write_bytes(b"b")
    (vault / "test2" / "c.md").write_bytes(b"c")
    apply_change(conn, vault, "test2/a.md", "created", source="web")
    apply_change(conn, vault, "test2/b.md", "created", source="agent")
    apply_change(conn, vault, "test2/c.md", "created", source="mcp")
    # Folder-level row for test2 itself (e.g. a web folder delete)
    log_change(conn, "test2", "deleted", source="web")
    # Sibling directory that must NOT be matched
    (vault / "test3").mkdir()
    (vault / "test3" / "d.md").write_bytes(b"d")
    apply_change(conn, vault, "test3/d.md", "created", source="web")

    # Directory prefix: all of test2/* returned, test3 NOT returned
    result = execute_tool("recent_changes", {"path": "test2"}, ToolContext(vault_dir=vault, db_conn=conn))
    assert "test2/a.md" in result
    assert "test2/b.md" in result
    assert "test2/c.md" in result
    assert "test3" not in result

    # Exact file path still works
    result = execute_tool("recent_changes", {"path": "test2/a.md"}, ToolContext(vault_dir=vault, db_conn=conn))
    assert "test2/a.md" in result
    assert "test2/b.md" not in result


def test_execute_recent_changes_prefix_boundary(tmp_path: Path):
    """path="test" must NOT match test2/a.md (the / boundary prevents sibling-prefix matches)."""
    from server.agent import execute_tool
    from server.vault.db.changes import log_change
    from server.vault.db.schema import init_db
    from server.vault.orchestration.file_ops import apply_change

    vault = tmp_path / "vault"
    vault.mkdir()
    conn = init_db(vault / ".sync" / "index.db")
    register_db_conn(conn, None)

    (vault / "test2").mkdir()
    (vault / "test2" / "a.md").write_bytes(b"a")
    apply_change(conn, vault, "test2/a.md", "created", source="web")
    # Folder-level row for "test" (a sibling prefix of "test2")
    log_change(conn, "test", "deleted", source="web")

    result = execute_tool("recent_changes", {"path": "test"}, ToolContext(vault_dir=vault, db_conn=conn))
    assert "test2/a.md" not in result


def test_execute_recent_changes_prefix_metachars(tmp_path: Path):
    """% and _ in the path param are treated as literal characters, not LIKE wildcards."""
    from server.agent import execute_tool
    from server.vault.db.schema import init_db
    from server.vault.orchestration.file_ops import apply_change

    vault = tmp_path / "vault"
    vault.mkdir()
    conn = init_db(vault / ".sync" / "index.db")
    register_db_conn(conn, None)

    # File with _ in name under test2/
    (vault / "test2").mkdir()
    (vault / "test2" / "a_b.md").write_bytes(b"ab")
    apply_change(conn, vault, "test2/a_b.md", "created", source="web")

    # File under a directory whose name contains %
    (vault / "100%").mkdir()
    (vault / "100%" / "x.md").write_bytes(b"x")
    apply_change(conn, vault, "100%/x.md", "created", source="web")
    # Sibling that % would match as a wildcard if not escaped
    (vault / "100X").mkdir()
    (vault / "100X" / "y.md").write_bytes(b"y")
    apply_change(conn, vault, "100X/y.md", "created", source="web")

    # "_" in path must be literal: test2 prefix returns test2/a_b.md
    result = execute_tool("recent_changes", {"path": "test2"}, ToolContext(vault_dir=vault, db_conn=conn))
    assert "test2/a_b.md" in result

    # "%" in path must be literal: 100% prefix returns 100%/x.md but NOT 100X/y.md
    result = execute_tool("recent_changes", {"path": "100%"}, ToolContext(vault_dir=vault, db_conn=conn))
    assert "100%/x.md" in result
    assert "100X/y.md" not in result


def test_agent_loop_max_rounds(tmp_path: Path):
    """Agent with max_rounds=3 stops after 3 rounds."""
    import asyncio

    call_count = 0

    async def fake_stream():
        nonlocal call_count
        call_count += 1
        # Return a chunk with no tool calls to end the loop
        chunk = MagicMock()
        chunk.choices = [MagicMock()]
        chunk.choices[0].delta.content = f"round {call_count}"
        chunk.choices[0].delta.tool_calls = None
        chunk.usage = None
        yield chunk

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=fake_stream())

    agent, vault = _make_agent(tmp_path, max_rounds=3)

    async def run():
        return [e async for e in agent.chat("test")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())
    # Should have stopped after 3 rounds (each round yields a token + done)
    assert call_count <= 3


def test_agent_loop_round_limit_reminder(tmp_path: Path):
    """In the last 3 rounds, a system reminder is injected into the LLM call."""
    import asyncio

    captured_messages = []

    # A tool-call chunk so the loop keeps going past round 0 (otherwise it
    # exits on the first "done" before reaching the reminder rounds).
    tc = MagicMock()
    tc.index = 0
    tc.id = "call_1"
    tc.function = MagicMock()
    tc.function.name = "list_files"
    tc.function.arguments = "{}"

    async def fake_stream():
        chunk = MagicMock()
        chunk.choices = [MagicMock()]
        chunk.choices[0].delta.content = None
        chunk.choices[0].delta.tool_calls = [tc]
        chunk.usage = None
        yield chunk

    async def capture_create(**kwargs):
        captured_messages.append(kwargs.get("messages"))
        return fake_stream()

    mock_client = MagicMock()
    mock_client.chat.completions.create = capture_create

    agent, vault = _make_agent(tmp_path, max_rounds=5)

    async def run():
        async for event in agent.chat("test"):
            pass

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        asyncio.run(run())
    # Check that in rounds 3,4,5 (0-indexed: 2,3,4), the messages include the reminder
    # The reminder should be present in at least one of the captured calls
    found_reminder = False
    for msgs in captured_messages:
        if msgs and msgs[-1].get("role") == "system" and "round limit" in msgs[-1].get("content", ""):
            found_reminder = True
            break
    assert found_reminder, f"Reminder not found in any of {len(captured_messages)} calls"


def test_read_doc_max_chars_truncation(vault_dir):
    """read_doc truncates at read_doc_max_chars."""
    from server.agent import execute_tool

    # Create a file with known content
    test_file = vault_dir / "test_trunc.md"
    test_file.write_text("A" * 10000)

    result = execute_tool("read_doc", {"path": "test_trunc.md"}, ToolContext(vault_dir=vault_dir, read_doc_max_chars=2000))
    # Should be truncated (content section should be ~2000 chars, not 10000)
    assert "truncated" in result.lower() or "[truncated" in result


def test_read_doc_max_chars_backward_compat(vault_dir):
    """read_doc with default 4000 chars works as before."""
    from server.agent import execute_tool

    test_file = vault_dir / "test_compat.md"
    test_file.write_text("B" * 3000)

    result = execute_tool("read_doc", {"path": "test_compat.md"}, ToolContext(vault_dir=vault_dir))
    # 3000 chars < 4000 default, so no truncation
    assert "truncated" not in result.lower()


def test_agent_loop_auto_approve_skips_confirm(tmp_path: Path):
    """auto_approve=True → write tool executes without confirm_request."""
    agent, vault = _make_agent(tmp_path, auto_approve=True)

    tc = MagicMock()
    tc.index = 0
    tc.id = "call_w"
    tc.function = MagicMock()
    tc.function.name = "write_doc"
    tc.function.arguments = '{"path": "auto.md", "content": "# Auto"}'
    chunk1 = _make_chunk(tool_calls=[tc], finish_reason="tool_calls")
    chunk2 = _make_chunk(content="Saved.", finish_reason="stop")

    mock_stream1 = AsyncMock()
    mock_stream1.__aiter__ = lambda s: _async_iter([chunk1])
    mock_stream2 = AsyncMock()
    mock_stream2.__aiter__ = lambda s: _async_iter([chunk2])

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[mock_stream1, mock_stream2]
    )

    async def run():
        return [_sse(e) async for e in agent.chat("write auto.md")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    assert not any('"type": "confirm_request"' in e for e in events)
    assert (vault / "auto.md").is_file()


def test_write_scope_allows_in_scope(tmp_path: Path):
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    scope = vault / "notes"
    assert validate_tool_call(
        "write_doc", {"path": "notes/a.md", "content": "x"},
        ChannelPolicy(vault, write_scope=scope)) is None


def test_write_scope_rejects_out_of_scope(tmp_path: Path):
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    scope = vault / "notes"
    result = validate_tool_call(
        "write_doc", {"path": "other/a.md", "content": "x"},
        ChannelPolicy(vault, write_scope=scope))
    assert result is not None
    assert "write scope" in result


def test_write_scope_rejects_move_docs_nested_cross_scope(tmp_path: Path):
    """move_docs 的 moves[] 嵌套路径必须逐个检查；任一项越界整批拒绝。"""
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    scope = vault / "notes"
    result = validate_tool_call(
        "move_docs",
        {"moves": [
            {"from_path": "notes/a.md", "to_path": "notes/sub/a.md"},
            {"from_path": "notes/b.md", "to_path": "topics/b.md"},
        ]},
        ChannelPolicy(vault, write_scope=scope))
    assert result is not None
    assert "topics/b.md" in result


def test_write_scope_ignores_allow_tools(tmp_path: Path):
    """read 类工具（permission=allow）不受 write_scope 限制。"""
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    scope = vault / "notes"
    assert validate_tool_call(
        "read_doc", {"path": "other/a.md"},
        ChannelPolicy(vault, write_scope=scope)) is None


def test_report_dir_guard_rejects_ask_tools(tmp_path: Path):
    """ask 工具路径落在 report_dir 下 → 拒绝（防 agent 摧毁自己的报告）。"""
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    scope = vault / "notes"
    report_dir = vault / "notes" / ".reports" / "notes-organizer"
    result = validate_tool_call(
        "delete_doc", {"path": "notes/.reports/notes-organizer/2026-10-11_0300.md"},
        ChannelPolicy(vault, write_scope=scope, report_dir=report_dir))
    assert result is not None
    assert "report" in result


def test_report_dir_guard_allows_reads(tmp_path: Path):
    """agent 需要读最近报告（开工前了解上次状态）——read 不受守卫限制。"""
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    report_dir = vault / "notes" / ".reports" / "notes-organizer"
    assert validate_tool_call(
        "read_doc", {"path": "notes/.reports/notes-organizer/2026-10-11_0300.md"},
        ChannelPolicy(vault, report_dir=report_dir)) is None


def test_vault_boundary_uses_is_relative_to(tmp_path: Path):
    """既有 startswith 前缀误判修复：/vault2 不得匹配 /vault。"""
    from server.agent import ChannelPolicy, validate_tool_call

    vault = tmp_path / "vault"
    vault.mkdir()
    result = validate_tool_call("read_doc", {"path": "../vault2/a.md"}, ChannelPolicy(vault))
    assert result is not None
    assert "outside vault" in result


def test_model_config_max_tokens_temperature_passthrough(tmp_path: Path):
    """max_tokens/temperature 透传给 chat.completions.create；None 时省略。"""
    import asyncio

    captured = {}

    async def fake_stream():
        chunk = MagicMock()
        chunk.choices = [MagicMock()]
        chunk.choices[0].delta.content = "ok"
        chunk.choices[0].delta.tool_calls = None
        chunk.usage = None
        yield chunk

    async def capture_create(**kwargs):
        captured.update(kwargs)
        return fake_stream()

    mock_client = MagicMock()
    mock_client.chat.completions.create = capture_create

    agent, vault = _make_agent(tmp_path)
    agent.spec.model.max_tokens = 1234
    agent.spec.model.temperature = 0.2

    async def run():
        async for _ in agent.chat("hi"):
            pass

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        asyncio.run(run())

    assert captured["max_tokens"] == 1234
    assert captured["temperature"] == 0.2


def test_model_config_none_omits_params(tmp_path: Path):
    """max_tokens/temperature 为 None 时不传给 SDK（现状不变）。"""
    import asyncio

    captured = {}

    async def fake_stream():
        chunk = MagicMock()
        chunk.choices = [MagicMock()]
        chunk.choices[0].delta.content = "ok"
        chunk.choices[0].delta.tool_calls = None
        chunk.usage = None
        yield chunk

    async def capture_create(**kwargs):
        captured.update(kwargs)
        return fake_stream()

    mock_client = MagicMock()
    mock_client.chat.completions.create = capture_create

    agent, vault = _make_agent(tmp_path)

    async def run():
        async for _ in agent.chat("hi"):
            pass

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        asyncio.run(run())

    assert "max_tokens" not in captured
    assert "temperature" not in captured


def _capturing_agent(tmp_path: Path):
    """(agent, captured) —— 假 client 捕获 create kwargs（同 max_tokens 透传钉形）。"""
    import asyncio  # noqa: F401  (调用方 run() 用)

    captured: dict = {}

    async def fake_stream():
        chunk = MagicMock()
        chunk.choices = [MagicMock()]
        chunk.choices[0].delta.content = "ok"
        chunk.choices[0].delta.tool_calls = None
        chunk.usage = None
        yield chunk

    async def capture_create(**kwargs):
        captured.update(kwargs)
        return fake_stream()

    mock_client = MagicMock()
    mock_client.chat.completions.create = capture_create
    agent, _vault = _make_agent(tmp_path)

    def call():
        async def run():
            async for _ in agent.chat("hi"):
                pass

        with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
            asyncio.run(run())

    return agent, captured, call


def test_model_config_sampling_passthrough(tmp_path: Path):
    """采样六键透传：SDK 标准 kwargs 直传 create；top_k / thinking_token_budget
    非 SDK 参数，收进 extra_body（且不得出现在顶层 kwargs）。"""
    agent, captured, call = _capturing_agent(tmp_path)
    m = agent.spec.model
    m.top_p = 0.9
    m.top_k = 40
    m.frequency_penalty = -0.5
    m.presence_penalty = 0.25
    m.reasoning_effort = "low"
    m.thinking_token_budget = 1024

    call()

    assert captured["top_p"] == 0.9
    assert captured["frequency_penalty"] == -0.5
    assert captured["presence_penalty"] == 0.25
    assert captured["reasoning_effort"] == "low"
    assert captured["extra_body"] == {"top_k": 40, "thinking_token_budget": 1024}
    assert "top_k" not in captured
    assert "thinking_token_budget" not in captured


def test_model_config_sampling_none_omits_keys_and_extra_body(tmp_path: Path):
    """None = 不下发：create kwargs 不含六键中任何一键，也不含空 extra_body；
    只配 top_p（两 extra_body 键均 None）时 extra_body 仍不构造。"""
    agent, captured, call = _capturing_agent(tmp_path)
    call()
    for k in ("top_p", "top_k", "frequency_penalty", "presence_penalty",
              "reasoning_effort", "thinking_token_budget", "extra_body"):
        assert k not in captured, k

    captured.clear()
    agent.spec.model.top_p = 0.3
    call()
    assert captured["top_p"] == 0.3
    assert "extra_body" not in captured


def test_async_openai_client_timeout_120(tmp_path: Path):
    """AsyncOpenAI 显式 timeout=120（防 SDK 默认 600s 挂起）。"""
    import asyncio

    async def fake_stream():
        chunk = MagicMock()
        chunk.choices = [MagicMock()]
        chunk.choices[0].delta.content = "ok"
        chunk.choices[0].delta.tool_calls = None
        chunk.usage = None
        yield chunk

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=fake_stream())

    agent, vault = _make_agent(tmp_path)

    async def run():
        async for _ in agent.chat("hi"):
            pass

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client) as m:
        asyncio.run(run())

    _, kwargs = m.call_args
    assert kwargs.get("timeout") == 120


def test_round_events_emitted(tmp_path: Path):
    """每轮开始发 round 事件（n 从 1 起）。"""
    import asyncio

    async def fake_stream():
        chunk = MagicMock()
        chunk.choices = [MagicMock()]
        chunk.choices[0].delta.content = "done"
        chunk.choices[0].delta.tool_calls = None
        chunk.usage = None
        yield chunk

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=fake_stream())

    agent, vault = _make_agent(tmp_path)

    async def run():
        return [e async for e in agent.chat("hi")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    round_events = [e for e in events if e.type == "round"]
    assert [e.data["n"] for e in round_events] == [1]


def test_done_reason_final_vs_round_limit(tmp_path: Path):
    """正常结束 reason=final；轮次耗尽 reason=round_limit。"""
    import asyncio

    # 场景 1：第一轮就给出最终文本 → final
    async def text_stream():
        chunk = MagicMock()
        chunk.choices = [MagicMock()]
        chunk.choices[0].delta.content = "final"
        chunk.choices[0].delta.tool_calls = None
        chunk.usage = None
        yield chunk

    mock_client1 = MagicMock()
    mock_client1.chat.completions.create = AsyncMock(return_value=text_stream())

    agent, vault = _make_agent(tmp_path)
    async def run1():
        return [e async for e in agent.chat("hi")]
    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client1):
        events = asyncio.run(run1())
    done = [e for e in events if e.type == "done"]
    assert done and done[0].data.get("reason") == "final"

    # 场景 2：每轮都发 tool_call（list_files 可重复执行）→ 耗尽 max_rounds
    tc = MagicMock()
    tc.index = 0
    tc.id = "call_x"
    tc.function = MagicMock()
    tc.function.name = "list_files"
    tc.function.arguments = "{}"

    async def tool_stream():
        chunk = MagicMock()
        chunk.choices = [MagicMock()]
        chunk.choices[0].delta.content = None
        chunk.choices[0].delta.tool_calls = [tc]
        chunk.usage = None
        yield chunk

    mock_client2 = MagicMock()
    mock_client2.chat.completions.create = AsyncMock(
        side_effect=[tool_stream() for _ in range(3)]
    )

    agent2, _ = _make_agent(tmp_path, max_rounds=3)
    async def run2():
        return [e async for e in agent2.chat("hi")]
    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client2):
        events2 = asyncio.run(run2())
    done2 = [e for e in events2 if e.type == "done"]
    assert done2 and done2[0].data.get("reason") == "round_limit"


def test_write_source_attribution(tmp_path: Path):
    """写归因：agent 写工具同步 ledger.record（旧口径 ledger.register →
    watcher 消费），source 用 ctx.write_source（默认 "agent"，后台 agent
    传 alias），run_id → batch_id。record 是同步记账，需要 index conn 已
    注册才会走到（None 守卫，与工具内现有模式一致）。"""
    from unittest.mock import ANY

    from server.agent import execute_tool, ToolContext
    from server.vault.db.schema import init_db

    vault = tmp_path / "vault"
    vault.mkdir()
    conn = init_db(vault / ".sync" / "index.db")
    register_db_conn(conn, None)

    with patch("server.services.ledger.record") as m:
        execute_tool("write_doc", {"path": "a.md", "content": "x"},
                     ToolContext(vault_dir=vault, write_source="notes-organizer",
                                 db_conn=conn))
    # Interactive run: run_id "" → batch_id stays empty (behavior unchanged).
    m.assert_called_once_with(conn, vault, "a.md", "created", "notes-organizer",
                              new_hash=ANY, batch_id="")

    with patch("server.services.ledger.record") as m:
        execute_tool("write_doc", {"path": "b.md", "content": "x"},
                     ToolContext(vault_dir=vault, db_conn=conn))
    m.assert_called_once_with(conn, vault, "b.md", "created", "agent",
                              new_hash=ANY, batch_id="")

    with patch("server.services.ledger.record") as m:
        execute_tool("write_doc", {"path": "c.md", "content": "x"},
                     ToolContext(vault_dir=vault, run_id="run-9", db_conn=conn))
    # Bgagent run: the run_id is stamped as batch_id (ledger run attribution).
    m.assert_called_once_with(conn, vault, "c.md", "created", "agent",
                              new_hash=ANY, batch_id="run-9")


# ── _build_agent_spec: ai.tools whitelist filtering (todo b4620a26) ──────

def _spec_ctx(tmp_path: Path, tools):
    """Minimal ctx stub with every field _build_agent_spec reads."""
    from types import SimpleNamespace

    from server.config.ai import AIConfig

    return SimpleNamespace(
        vault_dir=tmp_path,
        privacy=None,  # T9: _build_agent_spec 现读 ctx.privacy（机械跟补）
        db_conn=None,
        ledger_conn=None,
        ai_config=AIConfig(
            base_url="http://x",
            model="m",
            context_window=16384,
            max_rounds=15,
            read_doc_max_chars=4000,
            tools=tools,
        ),
    )


def test_build_agent_spec_wires_sampling_and_limits(tmp_path: Path):
    """交互通道接线钉（2026-11-30）：ai: 段 max_tokens/temperature 与采样六键
    必须经 _build_agent_spec 流入 ModelConfig——主聊天通道从此吃 ai 配置。"""
    from server.routes.agent import _build_agent_spec

    ctx = _spec_ctx(tmp_path, None)
    cfg = ctx.ai_config
    cfg.max_tokens = 2048
    cfg.temperature = 0.2
    cfg.top_p = 0.9
    cfg.top_k = 40
    cfg.frequency_penalty = 0.3
    cfg.presence_penalty = -0.5
    cfg.reasoning_effort = "low"
    cfg.thinking_token_budget = 512
    model = _build_agent_spec(ctx).model
    assert (model.max_tokens, model.temperature) == (2048, 0.2)
    assert (model.top_p, model.top_k) == (0.9, 40)
    assert (model.frequency_penalty, model.presence_penalty) == (0.3, -0.5)
    assert (model.reasoning_effort, model.thinking_token_budget) == ("low", 512)


def test_build_agent_spec_sampling_none_passthrough(tmp_path: Path):
    """六键缺省 None → ModelConfig 同 None（不下发，跟随服务端缺省）。"""
    from server.routes.agent import _build_agent_spec

    model = _build_agent_spec(_spec_ctx(tmp_path, None)).model
    assert model.top_p is None and model.top_k is None
    assert model.frequency_penalty is None and model.presence_penalty is None
    assert model.reasoning_effort is None and model.thinking_token_budget is None


def test_build_agent_spec_filters_tools(tmp_path: Path):
    """ai.tools whitelist → spec.tools = registry subset, in config order."""
    from server.agent.tools import TOOL_REGISTRY
    from server.routes.agent import _build_agent_spec

    ctx = _spec_ctx(tmp_path, ["read_doc"])
    spec = _build_agent_spec(ctx)
    assert spec.tools == [TOOL_REGISTRY["read_doc"]]


def test_build_agent_spec_default_all_tools(tmp_path: Path):
    """tools=None (unset) → all tools, registry order (behavior unchanged)."""
    from server.agent.tools import TOOL_REGISTRY
    from server.routes.agent import _build_agent_spec

    ctx = _spec_ctx(tmp_path, None)
    spec = _build_agent_spec(ctx)
    assert set(spec.tools) == set(TOOL_REGISTRY.values())


def test_build_agent_spec_expands_propose_alias(tmp_path: Path):
    """家族别名装配钉（spec 2026-11-26 §3.3 [r1 P0-1]，违者必炸）：
    ai.tools 含字面 "propose" 时装配出的工具面恒含 5 个 propose_*——
    校验器认 alias 而装配器不认识 = 加载绿、聊天 KeyError。"""
    from server.core.constants import PROPOSE_FAMILY
    from server.routes.agent import _build_agent_spec

    ctx = _spec_ctx(tmp_path, ["read_doc", "propose"])
    spec = _build_agent_spec(ctx)
    names = {t.name for t in spec.tools}
    assert set(PROPOSE_FAMILY) <= names
    assert "propose" not in names          # 别名不是注册名，绝不漏进工具面
    assert "read_doc" in names

    # 具体成员与别名并存 → 去重（[r1 P2-2]），不重复注册、不重复下发
    ctx2 = _spec_ctx(tmp_path, ["propose_summary", "propose"])
    names2 = [t.name for t in _build_agent_spec(ctx2).tools]
    assert names2.count("propose_summary") == 1
    assert set(names2) == set(PROPOSE_FAMILY)


def test_tool_result_meta_in_sse_not_in_llm_channel(tmp_path: Path):
    """meta (UI side-channel) rides the SSE tool_result event but never enters
    agent.messages (the LLM channel). The tool stamps ctx.last_meta in _execute;
    the runtime lifts it into the payload, while the LLM append stays a string."""
    agent, vault = _make_agent(tmp_path)

    (vault / "notes").mkdir()
    (vault / "notes" / "a.md").write_bytes(b"# A\n")

    tc = MagicMock()
    tc.index = 0
    tc.id = "call_ls"
    tc.function = MagicMock()
    tc.function.name = "list_files"
    tc.function.arguments = '{"dir": ""}'
    chunk1 = _make_chunk(tool_calls=[tc], finish_reason="tool_calls")
    chunk2 = _make_chunk(content="ok", finish_reason="stop")

    mock_stream1 = AsyncMock()
    mock_stream1.__aiter__ = lambda s: _async_iter([chunk1])
    mock_stream2 = AsyncMock()
    mock_stream2.__aiter__ = lambda s: _async_iter([chunk2])
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(side_effect=[mock_stream1, mock_stream2])

    async def run():
        events = []
        async for event in agent.chat("list files"):
            events.append((event.type, event.data))
        return events

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    # 1. The SSE tool_result carries the structured meta.
    tool_results = [d for (t, d) in events if t == "tool_result"]
    assert tool_results, "expected a tool_result SSE event"
    assert tool_results[0].get("meta") == {"count": 1}, f"meta missing/wrong: {tool_results[0]}"

    # 2. The LLM channel (agent.messages) holds only the plain string — no meta.
    tool_msgs = [m for m in agent.messages if m.get("role") == "tool"]
    assert tool_msgs, "expected a tool message in agent.messages"
    assert tool_msgs[0].get("content") == "notes/a.md"
    assert "meta" not in tool_msgs[0], "meta must not leak into the LLM channel"


def test_system_reminder_none_and_empty_skipped(tmp_path: Path):
    """R4: a SystemReminder whose render() returns None or '' is NOT injected
    (no <system-reminder>None</system-reminder> / empty message); a non-empty
    one (TimeSystemReminder) still injects exactly one reminder message."""
    from server.agent import Agent, AgentSpec, ModelConfig
    from server.agent.reminders import SystemReminder, TimeSystemReminder

    class NoneReminder(SystemReminder):
        def render(self) -> str | None:
            return None

    class EmptyReminder(SystemReminder):
        def render(self) -> str | None:
            return ""

    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    spec = AgentSpec(
        system_prompt="base",
        model=ModelConfig(model_id="m", base_url="http://x", api_key="k"),
        tools=[],
        system_reminders=[NoneReminder(), EmptyReminder(), TimeSystemReminder()],
        vault_dir=vault,
    )
    agent = Agent(spec)
    reminder_msgs = [m for m in agent.messages
                     if m["role"] == "system"
                     and m["content"].startswith("<system-reminder>")]
    assert len(reminder_msgs) == 1  # only TimeSystemReminder; None + '' skipped


def test_check_md_path_rejects_drive_qualified():
    from server.agent.tools.tool import _check_md_path, _check_optional_path

    for bad in ("C:/Users/x/evil.md", "c:\\x.md", "C:", "c:x.md",
                "\\\\server\\share.md", "\\\\?\\C:\\x.md"):  # 反斜杠 UNC/扩展长度：归一后才落到 "/" 检查
        with pytest.raises(ValueError, match="outside vault"):
            _check_md_path(bad)
        with pytest.raises(ValueError, match="outside vault"):
            _check_optional_path(bad)
    # 中间冒号不误伤
    assert _check_md_path("notes/c:x.md") == "notes/c:x.md"
    assert _check_optional_path("notes/c:x.md") == "notes/c:x.md"


def test_check_md_path_rejects_control_chars():
    """MCP fuzz 审计回归 2026-11-28：null 字节路径曾直穿校验到 FS 调用才炸
    （ValueError "embedded null byte" → 无上下文 "Error executing tool" 帧）。
    守卫在共享闸口前置，agent/MCP 四面（read/related/write/edit）同治。"""
    from server.agent.tools.tool import _check_md_path, _check_optional_path

    for bad in ("x\x00y.md", "a\nb.md", "a\tb.md", "\x00.md", "x\x7f.md"):
        with pytest.raises(ValueError, match="control characters"):
            _check_md_path(bad)
        with pytest.raises(ValueError, match="control characters"):
            _check_optional_path(bad)
    # 中文名/普通字符不误伤
    assert _check_md_path("1-项目/fairy/MOC.md") == "1-项目/fairy/MOC.md"


# ── routes/agent.py: agent-cache TTL eviction (review F15b) ──────────────────
# The route's agent_cache had no TTL of its own (session_mgr.cleanup() evicts
# session messages, not cached Agents) — the module-level helper is wired into
# agent_chat next to cleanup(). Here: the helper's own semantics.


def test_evict_stale_agents_removes_idle_unlocked():
    from server.routes.agent import _evict_stale_agents

    cache = {"a": (object(), 0), "b": (object(), 0)}
    last_active = {"a": 0.0, "b": 0.0}
    evicted = _evict_stale_agents(cache, last_active, {}, ttl=1800, now=2000.0)
    assert evicted == ["a", "b"]
    assert cache == {}
    assert last_active == {}


def test_evict_stale_agents_keeps_fresh_and_locked():
    import asyncio

    from server.routes.agent import _evict_stale_agents

    fresh, locked = object(), object()
    cache = {"fresh": (fresh, 0), "locked": (locked, 0), "gone": (object(), 0)}
    last_active = {"fresh": 1900.0, "locked": 0.0, "gone": 0.0}

    lock = asyncio.Lock()

    async def hold():
        await lock.acquire()

    asyncio.run(hold())          # stays locked after the loop closes

    evicted = _evict_stale_agents(cache, last_active, {"locked": lock},
                                  ttl=1800, now=2000.0)
    assert evicted == ["gone"]
    assert cache == {"fresh": (fresh, 0), "locked": (locked, 0)}
    assert "gone" not in last_active
    # kept entries stay in last_active too
    assert "fresh" in last_active and "locked" in last_active


def test_evict_stale_agents_ttl_boundary():
    """idle == ttl is kept — eviction is strictly idle > ttl."""
    from server.routes.agent import _evict_stale_agents

    cache = {"edge": (object(), 0), "over": (object(), 0)}
    last_active = {"edge": 200.0, "over": 100.0}
    evicted = _evict_stale_agents(cache, last_active, {}, ttl=100, now=300.0)
    assert evicted == ["over"]
    assert "edge" in cache


def test_evict_stale_agents_missing_last_active_counts_stale():
    """No last_active entry = no recorded activity = maximally stale (the
    lock check is what protects in-flight work, not the timestamp)."""
    from server.routes.agent import _evict_stale_agents

    cache = {"orphan": (object(), 0)}
    evicted = _evict_stale_agents(cache, {}, {}, ttl=1800, now=5000.0)
    assert evicted == ["orphan"]
    assert cache == {}


def test_evict_stale_agents_default_ttl_and_now():
    """Defaults per the route wiring: ttl=1800, now=time.time()."""
    import time

    from server.routes.agent import _evict_stale_agents

    cache = {"old": (object(), 0), "new": (object(), 0)}
    last_active = {"old": time.time() - 3601, "new": time.time()}
    evicted = _evict_stale_agents(cache, last_active, {})
    assert evicted == ["old"]
    assert "new" in cache


def test_evict_stale_agents_keeps_pending_confirms():
    # 终审 F-R1：挂起的 ask 确认只活在内存（_pending_confirms 不随会话
    # 持久化重建）——带 pending 确认的 Agent 不得被 TTL 淘汰，否则用户
    # 30 分钟后回来 confirm 直接 404，必须重新下发指令。
    from types import SimpleNamespace

    from server.routes.agent import _evict_stale_agents

    pending = SimpleNamespace(pending_confirms={"tc1": {}})
    plain = object()
    cache = {"pending": (pending, 0), "plain": (plain, 0)}
    last_active = {"pending": 0.0, "plain": 0.0}
    evicted = _evict_stale_agents(cache, last_active, {}, ttl=1800, now=2000.0)
    assert evicted == ["plain"]
    assert cache == {"pending": (pending, 0)}
    assert "pending" in last_active


# ── ask 确认超时（spec 2026-11-20 §2，评审 M2）─────────────────────────

def _timeout_confirm_agent(tmp_path: Path, confirm_timeout: float):
    """Agent + mock LLM 脚本（write_doc 一轮 → 最终文本一轮），确认超时压小。

    仿 :605 起 confirm 家族的 mock 模式；tool_call id 固定 ``call_x``。"""
    agent, vault = _make_agent(tmp_path)
    agent.spec.confirm_timeout = confirm_timeout

    tc = MagicMock()
    tc.index = 0
    tc.id = "call_x"
    tc.function = MagicMock()
    tc.function.name = "write_doc"
    tc.function.arguments = '{"path": "x.md", "content": "# X"}'
    chunk1 = _make_chunk(tool_calls=[tc], finish_reason="tool_calls")
    chunk2 = _make_chunk(content="OK.", finish_reason="stop")

    mock_stream1 = AsyncMock()
    mock_stream1.__aiter__ = lambda s: _async_iter([chunk1])
    mock_stream2 = AsyncMock()
    mock_stream2.__aiter__ = lambda s: _async_iter([chunk2])

    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[mock_stream1, mock_stream2]
    )
    return agent, vault, mock_client


async def _collect_chat(agent, on_line=None) -> list[str]:
    """驱动 agent.chat 收全量 SSE 行；on_line 对每行回调（同帧 confirm 用）。"""
    events = []
    async for event in agent.chat("write x.md"):
        line = _sse(event)
        events.append(line)
        if on_line is not None:
            on_line(line)
    return events


def test_confirm_timeout_auto_rejects(tmp_path: Path):
    """无人应答 → confirm_timeout 后自动落 rejected，注入文案为超时专用
    「Operation auto-rejected: …」（backlog #15：与人工拒绝区分；M2 ③ 的
    rejected 旗标/单条 tool_result/done 收尾语义不变），随后正常 done；
    pending_confirms 不残留（M2 ①）。"""
    agent, vault, mock_client = _timeout_confirm_agent(tmp_path, 0.05)

    async def main():
        # 测试体内不得裸挂起：无超时实现时 wait_for 兜底判红
        return await asyncio.wait_for(_collect_chat(agent), timeout=5.0)

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(main())

    assert any('"type": "confirm_request"' in e and "call_x" in e for e in events)
    assert any('"type": "tool_result"' in e and '"rejected": true' in e
               and "Operation auto-rejected: no confirmation within" in e
               for e in events)
    # 超时路径绝不得吐人工拒绝文案（两路文案互斥 = #15 的区分本体）
    assert not any("User rejected this operation." in e for e in events)
    assert any('"type": "done"' in e for e in events)
    assert agent.pending_confirms == {}
    assert not (vault / "x.md").exists()  # 超时≠批准


def test_confirm_no_zombie_after_timeout(tmp_path: Path):
    """超时落定后条目必须已出表（finally pop，M2 ①）：迟到 confirm 返回
    False，假 200 面关闭。"""
    agent, vault, mock_client = _timeout_confirm_agent(tmp_path, 0.05)

    async def main():
        return await asyncio.wait_for(_collect_chat(agent), timeout=5.0)

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        asyncio.run(main())

    assert agent.pending_confirms == {}
    assert agent.confirm("call_x", True) is False
    assert agent.confirm("call_x", False) is False


def test_confirm_and_timeout_single_verdict(tmp_path: Path):
    """确认与超时不可双裁决（M2 ②）：~半程超时时 confirm(True) 落定 →
    该 tc 的 tool_result 恰好一条，且按批准值走（不双发、不误拒）。"""
    agent, vault, mock_client = _timeout_confirm_agent(tmp_path, 0.1)

    async def drive():
        task = asyncio.ensure_future(_collect_chat(agent))
        while not agent.pending_confirms:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)  # ~半程超时处确认
        assert agent.confirm("call_x", True)
        return await asyncio.wait_for(task, timeout=5.0)

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(asyncio.wait_for(drive(), timeout=10.0))

    results = [e for e in events if '"type": "tool_result"' in e and "call_x" in e]
    assert len(results) == 1, events
    assert '"rejected": true' not in results[0]
    assert (vault / "x.md").is_file()  # 批准的裁决权不被超时夺走
    assert agent.pending_confirms == {}


# ── 通道一：中断半截文本持久化（spec 2026-11-20，r8 修订重做）───────────────────
#
# 行形态：{"role": "assistant", "content": <累积原文>, "interrupted": True}
# + r8 message_id 身份戳（有锚环境=agent.session_id 在场；uuid4 hex12 与 done 行
# 同形态，双职=反馈键 + 通道二 join 锚）+ r6 reasoning（本次调用已累计的思考，
# 可空）。无 tool_calls/id/ts/citations 键（b621b5b4 不变式：扩为
# content+reasoning+message_id，仍无半交付 tool call）；2026-11-21 修订：双空白
# （content 与 reasoning 皆空白）才不 append——content 空白 + reasoning 非空也
# 产行（content 归一 ""）；reasoning 仍条件键（空白思考不落）；
# interrupted/message_id/reasoning 全被 LLM_FIELDS 白名单挡在出域 payload 外；
# 空正文 interrupted 行另在边界投影被 _is_blank_assistant_turn 结构性滤除
# （重放排除：模型永不见空轮，采集/UI/join 不受影响）。


def _openai_api_error():
    """b621b5b4 家族同形的 openai.APIError（流中 endpoint abort）。"""
    import httpx2
    import openai

    return openai.APIError("mid-stream boom",
                           httpx2.Request("POST", "http://x/v1/chat/completions"),
                           body=None)


def _async_iter_exc(items, exc):
    """流完 items 后抛 exc（流中 endpoint abort 的 mock 形态）。"""
    async def gen():
        for item in items:
            yield item
        raise exc
    return gen()


def _async_iter_blocked(items, blocker):
    """流完 items 后挂在 blocker 上（cancel 落点：stream await 点）。"""
    async def gen():
        for item in items:
            yield item
        await blocker.wait()
        yield _make_chunk(content="不可达")
    return gen()


def test_partial_text_persisted_on_cancel(tmp_path: Path):
    """§2 落点 1 / §5-1：流中途 cancel（stop 路数）→ content 半截以 interrupted
    行入 agent.messages，CancelledError 照常上抛（取消语义不变）。"""
    agent, vault = _make_agent(tmp_path)
    blocker: asyncio.Event = asyncio.Event()  # 永不释放

    stream = AsyncMock()
    stream.__aiter__ = lambda s: _async_iter_blocked(
        [_make_chunk(content="说到一半")], blocker)
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=stream)

    seen: list = []

    async def consume():
        async for e in agent.chat("hi"):
            seen.append(e)

    async def main():
        task = asyncio.ensure_future(consume())
        for _ in range(300):
            await asyncio.sleep(0.01)
            if seen:
                break
        assert seen, "token 事件未达消费者（流未开）"
        task.cancel()
        try:
            await task
            return False  # CancelledError 未上抛 = 红
        except asyncio.CancelledError:
            return True

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        cancelled = asyncio.run(main())

    assert cancelled, "CancelledError 必须原样上抛"
    assert any(getattr(e, "type", None) == "token" for e in seen)
    # 行形态逐字（dict 相等即钉死键集恰为三键；本测试环境无会话身份
    # （session_id 空）——r8 无锚缺席形态，bgagent 等同款）
    assert agent.messages[-1] == {"role": "assistant", "content": "说到一半",
                                  "interrupted": True}


def test_partial_message_id_anchor_present_and_absent():
    """r8 修订重做（原补丁卡 chat_run_id 锚整体替换）：agent.session_id 在场
    （聊天 run，有锚环境）→ interrupted 行盖 message_id（uuid4 hex12，与 done 行
    同形态；双职 = 反馈键 + 通道二 chat_abort_log join 锚），并留痕
    agent.last_partial_message_id（供后续 RunHub stop 写点读取注入）；
    无锚（bgagent 等）→ 键缺席、留痕不产、行回三键形态。"""
    import re as _re
    from server.agent.runtime import _append_partial

    class _A:
        messages: list = []
        session_id = "ses_anchor"

    a = _A()
    _append_partial(a, "半句")
    row = a.messages[-1]
    mid = row["message_id"]
    assert _re.fullmatch(r"[0-9a-f]{12}", mid), mid
    row = dict(row)
    del row["message_id"]
    assert row == {"role": "assistant", "content": "半句", "interrupted": True}
    assert "id" not in a.messages[-1]        # b621b5b4：身份戳是 message_id，非 id
    assert a.last_partial_message_id == mid  # 留痕（通道二 §3 供 RunHub 注入）

    class _B:
        messages: list = []

    b = _B()
    _append_partial(b, "半句")
    assert b.messages[-1] == {"role": "assistant", "content": "半句",
                              "interrupted": True}
    assert not hasattr(b, "last_partial_message_id")


def test_partial_blank_not_persisted(tmp_path: Path):
    """§2 规则前提 / §5-2：累积仅纯空白 → 零 append（三路径共用收口，抽 APIError
    分支取样；error 事件 + 正常收流语义零回归）。"""
    agent, vault = _make_agent(tmp_path)

    stream = AsyncMock()
    stream.__aiter__ = lambda s: _async_iter_exc(
        [_make_chunk(content="  \n \t ")], _openai_api_error())
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=stream)

    async def run():
        return [(e.type, e.data) async for e in agent.chat("hi")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    assert any(t == "error" for t, _ in events)          # 收流照旧
    assert [d for t, d in events if t == "done"] == [{"reason": "error"}]
    assert [m["role"] for m in agent.messages] == ["system", "user"]  # 零 append

    # 双空白含「reasoning 为纯空白」半边：同样零 append（守卫双条件）
    agent_b, _ = _make_agent(tmp_path)
    stream_b = AsyncMock()
    stream_b.__aiter__ = lambda s: _async_iter_exc(
        [_make_chunk(content=None, reasoning="   ")], _openai_api_error())
    client_b = MagicMock()
    client_b.chat.completions.create = AsyncMock(return_value=stream_b)

    async def run_b():
        return [(e.type, e.data) async for e in agent_b.chat("hi")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=client_b):
        events_b = asyncio.run(run_b())
    assert any(t == "error" for t, _ in events_b)
    assert [m["role"] for m in agent_b.messages] == ["system", "user"]  # 零 append


def test_partial_blank_content_reasoning_kept_on_cancel(tmp_path: Path):
    """2026-11-21 修订产行条件：content 纯空白 + 本轮 reasoning 非空 → cancel
    仍产行——content 归一 ""（纯空白正文绝不原样入库）、reasoning 键在且原样、
    message_id 盖戳并留痕（采集面保留；重放排除另在边界投影钉）。"""
    import re as _re
    agent, vault = _make_agent(tmp_path, session_id="ses_blanks")
    blocker: asyncio.Event = asyncio.Event()  # 永不释放

    stream = AsyncMock()
    stream.__aiter__ = lambda s: _async_iter_blocked(
        [_make_chunk(reasoning="只想了一句"), _make_chunk(content="  \n\t ")],
        blocker)
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=stream)

    seen: list = []

    async def consume():
        async for e in agent.chat("hi"):
            seen.append(e)

    async def main():
        task = asyncio.ensure_future(consume())
        for _ in range(300):
            await asyncio.sleep(0.01)
            if seen:
                break
        assert seen, "token 事件未达消费者（流未开）"
        task.cancel()
        try:
            await task
            return False  # CancelledError 未上抛 = 红
        except asyncio.CancelledError:
            return True

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        cancelled = asyncio.run(main())

    assert cancelled, "CancelledError 必须原样上抛"
    row = agent.messages[-1]
    mid = row["message_id"]
    assert _re.fullmatch(r"[0-9a-f]{12}", mid), mid
    rest = {k: v for k, v in row.items() if k != "message_id"}
    assert rest == {"role": "assistant", "content": "",
                    "interrupted": True, "reasoning": "只想了一句"}
    assert agent.last_partial_message_id == mid


def test_partial_persisted_on_api_error_branch(tmp_path: Path):
    """§2 落点 2 / §5-3：mid-stream APIError → append 发生，且既有 error 事件 +
    干净收流 + 不重试零回归；b621b5b4 不变式：半截 tool_calls 碎片丢弃，
    历史永不持半交付 tool call。"""
    from server.agent.runtime import _ensure_tool_results

    agent, vault = _make_agent(tmp_path)

    tc = MagicMock()
    tc.index = 0
    tc.id = "call_half"
    tc.function = MagicMock()
    tc.function.name = "read_doc"
    tc.function.arguments = '{"path": "a.md"}'

    stream = AsyncMock()
    stream.__aiter__ = lambda s: _async_iter_exc(
        [_make_chunk(content="正文前半"), _make_chunk(tool_calls=[tc])],
        _openai_api_error())
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=stream)

    async def run():
        return [(e.type, e.data) async for e in agent.chat("hi")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    types = [t for t, _ in events]
    assert any(d.get("text") == "正文前半" for t, d in events if t == "token")
    err = next(d for t, d in events if t == "error")
    assert "APIError" in err["error"]
    assert [d for t, d in events if t == "done"] == [{"reason": "error"}]  # 干净收流
    assert mock_client.chat.completions.create.await_count == 1           # 不重试
    assert "tool_call" not in types                                        # 未派发
    # append 发生且行形态逐字（无 tool_calls/id/ts/citations）
    assert agent.messages[-1] == {"role": "assistant", "content": "正文前半",
                                  "interrupted": True}
    # b621b5b4 不变式：无半交付 tool call，补全守卫无活可干
    assert all(not m.get("tool_calls") for m in agent.messages
               if m.get("role") == "assistant")
    n = len(agent.messages)
    _ensure_tool_results(agent)
    assert len(agent.messages) == n


def _partial_then_continue(tmp_path: Path) -> list:
    """§5-4/5 共用体：首轮 mid-stream APIError（content 已累积）→ 次轮 user
    「继续」正常 final。返回次轮出域 messages（create 捕获）。"""
    agent, vault = _make_agent(tmp_path, session_id="anchor0001")
    # r8：盖 message_id 身份戳的有锚环境——同时证明该键被白名单挡在出域外

    stream1 = AsyncMock()
    stream1.__aiter__ = lambda s: _async_iter_exc(
        [_make_chunk(content="说到一半")], _openai_api_error())
    stream2 = AsyncMock()
    stream2.__aiter__ = lambda s: _async_iter([_make_chunk(content="继续完成")])
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(side_effect=[stream1, stream2])

    async def run():
        async for _ in agent.chat("写点什么"):
            pass
        async for _ in agent.chat("继续"):
            pass

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        asyncio.run(run())

    assert mock_client.chat.completions.create.await_count == 2
    return mock_client.chat.completions.create.call_args_list[1].kwargs["messages"]


def test_partial_not_in_llm_request(tmp_path: Path):
    """§5-4：interrupted 行在场历史，但 interrupted 键被 LLM_FIELDS 白名单挡在
    出域外（telemetry 排除同族钉；白名单代码零改动）。r8：身份戳同理——
    message_id 与 interrupted 同机制出不了域（模型不可见）。"""
    sent = _partial_then_continue(tmp_path)
    assert any(m.get("content") == "说到一半" for m in sent)  # 行在场
    for m in sent:
        assert "interrupted" not in m, "interrupted 不得出域"
        assert "message_id" not in m, "message_id 身份戳不得出域（r8）"
        assert "chat_run_id" not in m, "chat_run_id 已废弃（r8），绝不得复活"
        assert set(m) <= {"role", "content", "tool_calls", "tool_call_id"}


def test_partial_then_continue(tmp_path: Path):
    """§5-5：续跑锚点在域内——次轮出域 payload 含半截 content（模型看得见自己
    说到哪），且半截行紧随其后才是用户「继续」。"""
    sent = _partial_then_continue(tmp_path)
    idx = [i for i, m in enumerate(sent) if m.get("content") == "说到一半"]
    assert idx, "半截行必须出现在次轮出域 payload"
    assert sent[idx[0] + 1] == {"role": "user", "content": "继续"}


def test_blank_interrupted_row_excluded_from_llm_request(tmp_path: Path):
    """2026-11-21 重放排除条款（边界投影滤空正文轮）：首轮 cancel 产空白
    interrupted 行（content 归一 ""）→ 第二轮出域无该空正文 assistant 行、
    其余行原样；带 tool_calls 的 content=None 中间行绝不被滤
    （assistant+tool_calls ↔ tool 行配对完整是协议面）。"""
    agent, vault = _make_agent(tmp_path, session_id="anchor0002")
    notes = vault / "notes"
    notes.mkdir()
    (notes / "a.md").write_bytes(b"# A\n")
    blocker: asyncio.Event = asyncio.Event()  # 永不释放

    stream1 = AsyncMock()
    stream1.__aiter__ = lambda s: _async_iter_blocked(
        [_make_chunk(reasoning="空白中断轮的思考"), _make_chunk(content="   ")],
        blocker)
    tc = MagicMock()
    tc.index = 0
    tc.id = "call_r"
    tc.function = MagicMock()
    tc.function.name = "read_doc"
    tc.function.arguments = '{"path": "notes/a.md"}'
    stream2 = AsyncMock()
    stream2.__aiter__ = lambda s: _async_iter([_make_chunk(tool_calls=[tc])])
    stream3 = AsyncMock()
    stream3.__aiter__ = lambda s: _async_iter([_make_chunk(content="终答")])
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(side_effect=[stream1, stream2, stream3])

    seen: list = []

    async def consume():
        async for e in agent.chat("hi"):
            seen.append(e)

    async def first():
        task = asyncio.ensure_future(consume())
        for _ in range(300):
            await asyncio.sleep(0.01)
            if seen:
                break
        assert seen, "token 事件未达消费者（流未开）"
        task.cancel()
        try:
            await task
            return False
        except asyncio.CancelledError:
            return True

    async def second():
        async for _ in agent.chat("继续"):
            pass

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        cancelled = asyncio.run(first())
        assert cancelled, "CancelledError 必须原样上抛"
        asyncio.run(second())

    # blob 侧空白 interrupted 行在场（否则出域零滤是空断言）
    blank = [m for m in agent.messages if m.get("interrupted")]
    assert len(blank) == 1 and blank[0]["content"] == ""

    assert mock_client.chat.completions.create.await_count == 3
    sent = mock_client.chat.completions.create.call_args_list[2].kwargs["messages"]
    # 空正文 assistant 行不在出域 payload
    assert not any(
        m.get("role") == "assistant" and not m.get("tool_calls")
        and not (isinstance(m.get("content"), str) and m.get("content").strip())
        for m in sent), "空正文 interrupted 行不得回喂 LLM"
    # 带 tool_calls 的 content=None 中间行不被滤
    assert any(m.get("role") == "assistant" and m.get("tool_calls")
               and m.get("content") is None for m in sent), \
        "带 tool_calls 的 None-content 中间行绝不可滤（协议配对面）"
    # 其余行原样：空行被滤 → 「继续」紧随「hi」，tool 行在场
    assert [m.get("role") for m in sent] == ["system", "user", "user", "assistant", "tool"]
    assert sent[2] == {"role": "user", "content": "继续"}


# ── 通道二 r6：reasoning 随消息落 blob（spec 2026-11-20 §1 目标 2 / §8-8）────────
#
# 契约：chunk 循环把思考片段攒进正在构造的 assistant 行——每次 LLM 调用落盘自己
# 那行时附 reasoning 全文（done 行、interrupted 行、带 tool_calls 的中间行都附，
# 各带本次调用的）；blob-only 字段——LLM 出域由 LLM_FIELDS 白名单结构性阻断
# （唯一防线，interrupted/message_id 同机制，1948 家族模式扩展钉死）；
# restore 回环（save→load→再出域）零泄漏。


def test_reasoning_attaches_to_done_row(tmp_path: Path):
    """§8-8：done 行附 reasoning 全文（不截断、多片段拼接）；live reasoning
    事件照旧 emit（零回归）。"""
    agent, vault = _make_agent(tmp_path)
    stream = AsyncMock()
    stream.__aiter__ = lambda s: _async_iter(
        [_make_chunk(reasoning="想了"), _make_chunk(reasoning="又想"),
         _make_chunk(content="答")])
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=stream)

    async def run():
        return [(e.type, e.data) async for e in agent.chat("hi")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    assert [d["text"] for t, d in events if t == "reasoning"] == ["想了", "又想"]
    row = agent.messages[-1]
    assert row["role"] == "assistant" and row.get("id")
    assert row["reasoning"] == "想了又想"  # 全文拼接，不截断


def test_reasoning_per_call_on_multi_round(tmp_path: Path):
    """§8-8 各带本次调用：多调用轮（tool_calls 中间行 + final done 行）每行只带
    本次调用的 reasoning，互不串扰。"""
    agent, vault = _make_agent(tmp_path)
    notes = vault / "notes"
    notes.mkdir()
    (notes / "a.md").write_bytes(b"# A\n")

    tc = MagicMock()
    tc.index = 0
    tc.id = "call_r"
    tc.function = MagicMock()
    tc.function.name = "read_doc"
    tc.function.arguments = '{"path": "notes/a.md"}'

    s1 = AsyncMock()
    s1.__aiter__ = lambda s: _async_iter(
        [_make_chunk(reasoning="一轮的思考", tool_calls=[tc])])
    s2 = AsyncMock()
    s2.__aiter__ = lambda s: _async_iter(
        [_make_chunk(reasoning="二轮的思考", content="终答")])
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(side_effect=[s1, s2])

    async def run():
        return [e async for e in agent.chat("查 a 然后总结")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())

    assert [e.data["reason"] for e in events if e.type == "done"] == ["final"]
    rows = [m for m in agent.messages if m.get("role") == "assistant"]
    assert len(rows) == 2
    assert rows[0].get("tool_calls"), "中间行必须带 tool_calls"
    assert rows[0]["reasoning"] == "一轮的思考"
    assert rows[1].get("id"), "done 行"
    assert rows[1]["reasoning"] == "二轮的思考"


def test_reasoning_attaches_to_interrupted_row(tmp_path: Path):
    """r6 × r8 合流：中断行形态 = content + interrupted + reasoning（本次已
    累计思考全文）+ message_id 身份戳；b621b5b4 不变式——仍无 tool_calls/id/
    ts/citations；留痕 agent.last_partial_message_id。"""
    import re as _re
    agent, vault = _make_agent(tmp_path, session_id="ses_i")

    stream = AsyncMock()
    stream.__aiter__ = lambda s: _async_iter_exc(
        [_make_chunk(reasoning="想了又想"), _make_chunk(content="半截正文")],
        _openai_api_error())
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=stream)

    async def run():
        return [(e.type, e.data) async for e in agent.chat("hi")]

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        events = asyncio.run(run())
    assert [d for t, d in events if t == "done"] == [{"reason": "error"}]

    row = agent.messages[-1]
    mid = row["message_id"]
    assert _re.fullmatch(r"[0-9a-f]{12}", mid), mid
    rest = {k: v for k, v in row.items() if k != "message_id"}
    assert rest == {"role": "assistant", "content": "半截正文",
                    "interrupted": True, "reasoning": "想了又想"}
    assert "id" not in row and "ts" not in row and "citations" not in row
    assert not row.get("tool_calls")  # b621b5b4 不变式
    assert agent.last_partial_message_id == mid


def test_reasoning_never_in_llm_request(tmp_path: Path):
    """§8-8 唯一防线钉（test_partial_not_in_llm_request 同族模式）：reasoning
    随行入 blob 后，任何出站请求体不含 reasoning——白名单投影是结构性阻断。"""
    agent, vault = _make_agent(tmp_path, session_id="anchor0001")

    stream1 = AsyncMock()
    stream1.__aiter__ = lambda s: _async_iter_exc(
        [_make_chunk(reasoning="半截思考", content="说到一半")],
        _openai_api_error())
    stream2 = AsyncMock()
    stream2.__aiter__ = lambda s: _async_iter(
        [_make_chunk(reasoning="再想", content="继续完成")])
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(side_effect=[stream1, stream2])

    async def run():
        async for _ in agent.chat("写点什么"):
            pass
        async for _ in agent.chat("继续"):
            pass

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        asyncio.run(run())

    # blob 侧确实带 reasoning（否则出域零泄漏是空断言）
    assert any(m.get("reasoning") for m in agent.messages)

    for call in mock_client.chat.completions.create.call_args_list:
        for m in call.kwargs["messages"]:
            assert "reasoning" not in m, "reasoning 是 blob-only 字段，绝不出域"
            assert "interrupted" not in m and "message_id" not in m
            assert set(m) <= {"role", "content", "tool_calls", "tool_call_id"}


def test_reasoning_restore_roundtrip_zero_leak(tmp_path: Path, ledger_conn):
    """§8-8 restore 回环：save→load→再出域零泄漏——blob 里 reasoning 全文与
    message_id 身份戳经 JSON 往返存活（save→load 段），载回驱动的下一次 LLM
    调用出域 payload 无 reasoning/message_id/interrupted（再出域段）。"""
    from server.vault.db.sessions import load_session, save_session

    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    seed = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "终答", "id": "m_done000001",
         "ts": 1763020800.5, "citations": [], "reasoning": "done 轮思考全文"},
        {"role": "user", "content": "再问"},
        {"role": "assistant", "content": "半截", "interrupted": True,
         "message_id": "m_int0000001", "reasoning": "中断轮思考全文"},
    ]
    save_session(ledger_conn, "s_rt", seed)

    loaded = load_session(ledger_conn, "s_rt")["messages"]
    # save→load 段：blob 全文存活（本地盘，不截断）
    assert loaded[1]["reasoning"] == "done 轮思考全文"
    assert loaded[3]["reasoning"] == "中断轮思考全文"
    assert loaded[3]["message_id"] == "m_int0000001"

    from server.agent import Agent, AgentSpec, ModelConfig
    spec = AgentSpec(
        system_prompt="test",
        model=ModelConfig(model_id="m", base_url="http://x", api_key="k"),
        tools=[], max_rounds=5, vault_dir=vault,
    )
    agent = Agent(spec, messages=loaded, session_id="s_rt")

    stream = AsyncMock()
    stream.__aiter__ = lambda s: _async_iter([_make_chunk(content="续答")])
    mock_client = MagicMock()
    mock_client.chat.completions.create = AsyncMock(return_value=stream)

    async def run():
        async for _ in agent.chat("继续"):
            pass

    with patch("server.agent.runtime.AsyncOpenAI", return_value=mock_client):
        asyncio.run(run())

    # 再出域段：全量历史投影，四键零泄漏
    sent = mock_client.chat.completions.create.call_args_list[0].kwargs["messages"]
    assert any(m.get("content") == "半截" for m in sent)  # 行在场（连续性不丢）
    for m in sent:
        assert "reasoning" not in m, "restore 回环后 reasoning 仍不出域"
        assert "interrupted" not in m and "message_id" not in m
        assert set(m) <= {"role", "content", "tool_calls", "tool_call_id"}
