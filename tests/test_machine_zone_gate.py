"""MachineZoneGate: machine-zone write gate + machine-zone enumeration echo.

2026-12-03 待办的两个 harness bug 同族落地（spec-2 机器区契约）：

1. 写面——运行时生成区未拦截写入：agent 写工具（write/edit/delete/move，
   permission="ask"）此前可直写 index/、.reports/、.obsidian/ 等（路径
   校验链只拦 .. / 前导 / / 盘符 / 非 .md / .sync / .trash 子串）。
   MachineZoneGate（VAULT_GATES 不变量，通道不可关闭）现拒 ask 工具路径
   **首段**命中机器区的调用：顶层 EXCLUDED_INDEX_DIRS（现仅 index/，
   lower 归一）或点前缀首段（.reports/.obsidian/.sync/.trash 等，
   is_hidden_content 词表的首段投影）。只判首段——更深层同名目录是用户
   内容（AGENTS 路径红线，勿误伤深路径）。
   显式授权例外（契约）：通道配置了 report_dir 且路径落在其中 → gate
   放行（bgagent 报告面既有授权；L2「protected report directory」仍是
   该面的收口仲裁者，行为不变——见 test_report_dir_stays_l2_arbiter）。
   框架直写（executor entities.md、runner 报告落盘）不经
   validate_tool_call，天然不受影响；propose 家族无路径参数，通用扫描
   恒空转；MCP 认证通道共用 validate_tool_call（MCP_POLICY 无
   write_scope/report_dir）→ 自动覆盖。

2. 读面——机器区枚举裸空误导：list_files 请求 dir 首段命中排除区时返回
   「No markdown files … Tip: use list_files with dir=""」，agent 误判
   「目录为空」（sentinel 连误判两轮，把受保护长尾判冷）。现改回显排除
   声明；search_docs 零命中文案补机器区盲区声明（index/ 与点前缀目录
   不入索引、不可搜），其余字符串保持稳定。

Files are written in binary mode (Windows newline translation — AGENTS.md).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from server.agent import execute_tool
from server.agent.policy import (
    ChannelPolicy,
    MachineZoneGate,
    VAULT_GATES,
    validate_tool_call,
)
from server.agent.tools.list_files import ListFilesTool
from server.agent.tools.search_docs import SearchDocsTool
from server.agent.tools.tool import ToolContext


# ── 写面：ask 工具首段命中机器区 → 拒 ──────────────────────────────────────

@pytest.mark.parametrize("path", [
    "index/x.md",
    "index/entities.md",                    # 执行器槽位的真实形态
    "index/sub/deep/nested.md",             # 机器区任意深度仍拒（首段命中）
    ".reports/x.md",
    ".reports/org/r.md",
    ".obsidian/x.md",
    ".obsidian/plugins/p/README.md",
])
def test_ask_write_into_machine_zone_rejected(vault_dir, path):
    err = validate_tool_call("write_doc", {"path": path, "content": "x"},
                             ChannelPolicy(vault_dir))
    assert err is not None
    assert err.startswith("Error:")
    # 文案明示：机器区/运行时生成区不对 agent 写面开放 + 未执行
    assert "machine zone" in err
    assert "not open to agent writes" in err
    assert "NOT performed" in err


@pytest.mark.parametrize("path", ["INDEX/x.md", "Index/entities.md", "InDeX/y.md"])
def test_first_segment_case_variant_rejected(vault_dir, path):
    """首段 lower 归一（list_files._index_excluded 同口径）：大小写变体同拒。"""
    err = validate_tool_call("write_doc", {"path": path, "content": "x"},
                             ChannelPolicy(vault_dir))
    assert err is not None
    assert "machine zone" in err


@pytest.mark.parametrize("tool,extra", [
    ("edit_doc", {"old_string": "a", "new_string": "b"}),
    ("delete_doc", {}),
])
@pytest.mark.parametrize("path", ["index/x.md", ".reports/x.md", ".obsidian/x.md"])
def test_edit_delete_machine_zone_rejected(vault_dir, tool, extra, path):
    err = validate_tool_call(tool, {"path": path, **extra},
                             ChannelPolicy(vault_dir))
    assert err is not None
    assert "machine zone" in err


@pytest.mark.parametrize("moves", [
    # to 侧命中（写进机器区）
    [{"from_path": "notes/a.md", "to_path": "index/entities.md"}],
    # from 侧命中（移出机器区）
    [{"from_path": "index/entities.md", "to_path": "notes/a.md"}],
    # 区内移动
    [{"from_path": "index/a.md", "to_path": "index/b.md"}],
    # 点前缀区
    [{"from_path": "notes/a.md", "to_path": ".obsidian/x.md"}],
    # moves[] 列表形态，第二项命中
    [{"from_path": "notes/a.md", "to_path": "notes/b.md"},
     {"from_path": ".reports/x.md", "to_path": "notes/c.md"}],
])
def test_move_docs_machine_zone_side_rejected(vault_dir, moves):
    err = validate_tool_call("move_docs", {"moves": moves},
                             ChannelPolicy(vault_dir))
    assert err is not None
    assert "machine zone" in err


# ── 写面：普通路径与深路径不误伤 ────────────────────────────────────────────

def test_normal_write_passes(vault_dir):
    assert validate_tool_call(
        "write_doc", {"path": "notes/x.md", "content": "x"},
        ChannelPolicy(vault_dir)) is None


@pytest.mark.parametrize("path", [
    "notes/index/x.md",       # 深层同名 = 用户内容（只判首段红线）
    "notes/.drafts/x.md",     # 深层点段 = 用户内容（同上）
    "my_index/x.md",
    "index2/x.md",
])
def test_deep_or_similar_names_pass(vault_dir, path):
    assert validate_tool_call(
        "write_doc", {"path": path, "content": "x"},
        ChannelPolicy(vault_dir)) is None


def test_read_tools_noop(vault_dir):
    """读面刻意全库：read_doc 读 index/ 仍允许（gate 只约束 ask 工具）。"""
    assert validate_tool_call(
        "read_doc", {"path": "index/entities.md"},
        ChannelPolicy(vault_dir)) is None
    assert validate_tool_call(
        "list_files", {"dir": "index"}, ChannelPolicy(vault_dir)) is None
    assert validate_tool_call(
        "search_docs", {"query": "x"}, ChannelPolicy(vault_dir)) is None


def test_pathless_ask_tools_unaffected(vault_dir):
    """adopt/reject_proposal 是 ask 工具但无路径参数——通用扫描恒空转。"""
    assert validate_tool_call(
        "adopt_proposal", {"id": 1}, ChannelPolicy(vault_dir)) is None
    assert validate_tool_call(
        "reject_proposal", {"id": 1, "reason": "no"},
        ChannelPolicy(vault_dir)) is None


def test_mcp_authenticated_channel_covered(vault_dir):
    """MCP 认证通道共用 validate_tool_call → 自动覆盖：MCP_POLICY 形态
    （无 write_scope/report_dir，仅通道 gate）下机器区照拒——VAULT_GATES
    无条件生效，认证态的主区可写不延伸到机器区。"""
    from server.mcp_server import McpExternalGate

    policy = ChannelPolicy(vault_dir,
                           gates=(McpExternalGate(authenticated=True),))
    err = validate_tool_call("write_doc", {"path": "index/x.md", "content": "x"},
                             policy)
    assert err is not None
    assert "machine zone" in err
    # 认证态普通路径照常（主区可写是认证的意义，机器区除外）
    assert validate_tool_call(
        "write_doc", {"path": "notes/x.md", "content": "x"}, policy) is None


def test_gate_unit_read_tools_noop(vault_dir):
    gate = MachineZoneGate()
    policy = ChannelPolicy(vault_dir)
    assert gate.check("read_doc", {"path": "index/x.md"}, policy) is None
    assert gate.check("search_docs", {"query": "x"}, policy) is None


# ── report_dir 显式授权例外（契约）──────────────────────────────────────────

def test_report_dir_exception_gate_unit(vault_dir):
    """report_dir 已配置且路径落在其中 → gate 放行（授权面不重复拦截）。
    报告面可位于机器区内（sentinel/narrator 形态：index/reports/<alias>）。"""
    gate = MachineZoneGate()
    report_dir = vault_dir / "index" / "reports" / "sentinel"
    policy = ChannelPolicy(vault_dir, report_dir=report_dir)
    assert gate.check("write_doc",
                      {"path": "index/reports/sentinel/2026-12-09.md"},
                      policy) is None
    # 同在机器区但 report_dir 之外 → 仍拒
    assert gate.check("write_doc", {"path": "index/entities.md"},
                      policy) is not None
    assert gate.check("write_doc", {"path": "index/reports/other/x.md"},
                      policy) is not None


def test_report_dir_exception_requires_configured_dir(vault_dir):
    """report_dir=None（桌面 agent 形态）→ 无例外，机器区照拒。"""
    gate = MachineZoneGate()
    assert gate.check("write_doc", {"path": "index/reports/x/y.md"},
                      ChannelPolicy(vault_dir)) is not None


def test_report_dir_stays_l2_arbiter(vault_dir):
    """经 validate_tool_call：ask 写路径落在 report_dir 内仍被 L2
    「protected report directory」拒绝（既有行为不变——gate 例外只保证
    gate 自身不叠加机器区拒绝，不推翻 L2 收口）。"""
    report_dir = vault_dir / "notes" / ".reports" / "notes-organizer"
    err = validate_tool_call(
        "write_doc",
        {"path": "notes/.reports/notes-organizer/r.md", "content": "x"},
        ChannelPolicy(vault_dir, write_scope=vault_dir / "notes",
                      report_dir=report_dir))
    assert err is not None
    assert "protected report directory" in err


# ── 注册钉 ───────────────────────────────────────────────────────────────────

def test_machine_zone_gate_registered():
    assert any(isinstance(g, MachineZoneGate) for g in VAULT_GATES)


# ── 读面：list_files 机器区回显 ─────────────────────────────────────────────

@pytest.mark.parametrize("dir_", ["index", "INDEX", "Index", ".reports",
                                  ".obsidian", ".sync"])
def test_list_files_machine_zone_dir_echoes_exclusion(vault_dir, dir_):
    """请求 dir 首段命中排除区 → 排除声明回显（不再返回裸空 + 误导 tip）。"""
    ctx = ToolContext(vault_dir=vault_dir)
    result = execute_tool("list_files", {"dir": dir_}, ctx)
    assert result == ListFilesTool.list_empty_excluded(dir_)
    assert "machine zone" in result
    assert "not visible through this tool" in result
    assert ctx.last_meta == {"count": 0}


def test_list_files_machine_zone_echo_with_seeded_index(tmp_path: Path):
    """index/ 实际有文件也不回显内容（按设计排除），回显排除声明。"""
    vault = tmp_path / "vault"
    (vault / ".sync").mkdir(parents=True)
    (vault / "index").mkdir()
    (vault / "index" / "entities.md").write_bytes(b"# entities\n")
    ctx = ToolContext(vault_dir=vault)
    result = execute_tool("list_files", {"dir": "index"}, ctx)
    assert result == ListFilesTool.list_empty_excluded("index")
    assert "entities.md" not in result


def test_list_files_plain_empty_dir_keeps_original_tip(tmp_path: Path):
    """普通空目录保留原 tip（排除声明不误伤用户区）。"""
    vault = tmp_path / "vault"
    (vault / ".sync").mkdir(parents=True)
    (vault / "emptydir").mkdir()
    ctx = ToolContext(vault_dir=vault)
    result = execute_tool("list_files", {"dir": "emptydir"}, ctx)
    assert result == ListFilesTool.list_empty("emptydir")
    assert 'Tip: use list_files with dir=""' in result


def test_list_files_deep_same_name_keeps_original_tip(tmp_path: Path):
    """深层同名 index/ 是用户内容：空结果保留原文案（只判首段）。"""
    vault = tmp_path / "vault"
    (vault / ".sync").mkdir(parents=True)
    (vault / "notes" / "index").mkdir(parents=True)
    ctx = ToolContext(vault_dir=vault)
    result = execute_tool("list_files", {"dir": "notes/index"}, ctx)
    assert result == ListFilesTool.list_empty("notes/index")


def test_list_files_root_empty_unchanged(tmp_path: Path):
    """dir="" 根空 → 原文案不变。"""
    vault = tmp_path / "vault"
    (vault / ".sync").mkdir(parents=True)
    ctx = ToolContext(vault_dir=vault)
    result = execute_tool("list_files", {}, ctx)
    assert result == ListFilesTool.list_empty("")


# ── 读面：search_docs 零命中盲区声明 ────────────────────────────────────────

def test_search_no_match_declares_machine_zone_blindspot():
    msg = SearchDocsTool.search_no_match("zzz-nope")
    # 盲区声明：index/ 与点前缀目录不入索引、不可搜
    assert "machine zone" in msg
    assert "index/" in msg
    assert "not" in msg and "indexed" in msg and "searched" in msg
    # 其余字符串保持稳定（既有钉：test_responses 的子串断言）
    assert 'No match for "zzz-nope"' in msg
    assert "remove one keyword" in msg
    assert "list_files" in msg


def test_search_no_match_stable_prefix():
    """前两句逐字稳定（MCP 面 alias 同函数，文案漂移防护）。"""
    msg = SearchDocsTool.search_no_match("q")
    assert msg.startswith(
        'No match for "q". Try recall="fuzzy" for partial/prefix matching, '
        'remove one keyword at a time, or use list_files to browse. ')