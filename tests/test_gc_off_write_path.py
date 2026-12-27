"""摘写路径 GC 触发钉（gc-off-write-path Task 3）：gc_after_capture 摘除 +
不变量 10（pre-image）保留。

静态钉（字符串级）+ 行为钉（覆写仍拍 pre-image）双保险：摘除面 = 4 agent
工具 + MCP 写；保留面 = 归档 / executor 环（spec §4.1/§8）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

# repo_root fixture 不存在（plan 自注）：直接定位仓库根。
REPO_ROOT = Path(__file__).resolve().parents[1]

# Review Focus #5：摘 gc 时不得误伤 capture/finalize（pre-image 回滚层）。
STRIPPED_FILES = [
    "server/agent/tools/write_doc.py",
    "server/agent/tools/edit_doc.py",
    "server/agent/tools/delete_doc.py",
    "server/agent/tools/move_docs.py",
    "server/mcp_server.py",
]
RETAINED_FILES = [
    "server/services/archive.py",
    "server/bgagent/executor.py",
]


@pytest.mark.parametrize("rel", STRIPPED_FILES)
def test_gc_after_capture_stripped(rel: str):
    src = (REPO_ROOT / rel).read_text(encoding="utf-8")
    assert "gc_after_capture" not in src  # import + 调用全摘


@pytest.mark.parametrize("rel", RETAINED_FILES)
def test_gc_retained_in_archive_and_executor(rel: str):
    src = (REPO_ROOT / rel).read_text(encoding="utf-8")
    assert "gc" in src  # 归档/executor 保留（archive 用 gc_after_capture、executor 用 gc）


def test_write_still_captures_preimage(vault_dir, db_conn, ledger_conn):
    """不变量 10：写覆仍拍 pre-image（摘 gc 没误伤 capture/finalize）。

    snapshots 表实际列为 blob_name（非 plan 草稿的 blob_hash——plan 自注
    要求核 schema）：update 类 capture 落全文 pre-image 字节 → blob_name
    非空即「旧内容可回滚」的存证。
    """
    from server.agent import ToolContext, execute_tool
    target = vault_dir / "notes" / "a.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes("# old\n".encode("utf-8"))  # Windows-safe（AGENTS.md 备忘）
    ctx = ToolContext(vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn,
                      write_source="agent", run_id="t1")
    result = execute_tool("write_doc", {"path": "notes/a.md", "content": "# new\n"}, ctx)
    assert result.startswith("Saved:")
    # pre-image 快照行存在且落盘了旧内容字节（覆写可回滚）
    rows = ledger_conn.execute(
        "SELECT path, blob_name FROM snapshots WHERE path='notes/a.md'").fetchall()
    assert rows, "覆写必须拍 pre-image（不变量 10）"
    assert any(r[1] for r in rows), "update 类 pre-image 字节必须落盘（blob_name 非空）"
    # 新内容已写盘（写本身成功，不是被摘除误伤）
    assert target.read_bytes() == b"# new\n"
