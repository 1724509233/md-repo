"""提示词↔实现↔配置口径一致性回归钉（2026-11-24 审计修复，法源 issues/2026-11-24-agent-prompt-tool-audit.md）。

钉的是「语义锚」短语（删了用户会立刻察觉的关键陈述），不是整篇文案——
未来正常润色允许，但把 v2a 事实改回 v1 残骸即红。
"""
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return (_REPO / rel).read_text(encoding="utf-8")


# ── Task 3：abort-analyzer payload 契约 + 截断 workaround 摘除（审计 #7 #14）──

def test_abort_analyzer_summary_payload_contract():
    t = read("server/prompts/abort-analyzer.md")
    assert '"form"' in t                       # summary 标准信封在场（写入口硬要求）
    assert "body" in t


def test_abort_analyzer_no_truncation_workaround():
    """旧句「工具按 id 序只回最早 20 条…」是工具缺陷的 prompt 侧义务化，
    list_proposals 改最新在前（Task 1）后必须摘除。"""
    t = read("server/prompts/abort-analyzer.md")
    assert "最早 20 条" not in t
