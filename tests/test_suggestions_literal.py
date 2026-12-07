"""Retirement-wave pin: no bare ``"suggestions"`` string literals in server/.

spec 2026-12-07 区退役后本钉的语义收口：提案区常量 ``PROPOSALS_DIR`` 已随
区删除（Task 7），提案通道 ledger-only——唯一的合法残留 = ``routes/memory.py``
的响应 JSON 键（前端契约，英语用法保留，不动清单）。扫描面不变：
``server/**/*.py`` 中等于 ``"suggestions"`` 的字符串字面量（equality only:
error/guidance prose like "…is the proposal channel…" and path prefixes are
legitimate substrings and must NOT be flagged）。

Whitelist is per-file with an expected hit-count — it never grows silently
(adding a file or raising a count requires forced review, same discipline as
the architecture baseline). The JS mirror in ``templates/js/utils/vaultLinks.js``
lives outside this scan surface.
"""
from __future__ import annotations

import ast
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent / "server"

LITERAL = "suggestions"

# relpath (posix, under server/) → expected exact-equality hit count
WHITELIST = {
    "routes/memory.py": 1,    # response JSON key (frontend contract, not a path)
}


def _equal_literal_lines(tree: ast.AST) -> list[int]:
    """Exact-equality detector — the function the meta-tests inject into."""
    return sorted(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value == LITERAL
    )


def _scan_server() -> dict[str, list[int]]:
    hits: dict[str, list[int]] = {}
    for py in sorted(SERVER.rglob("*.py")):
        lines = _equal_literal_lines(
            ast.parse(py.read_text(encoding="utf-8"), filename=str(py)))
        if lines:
            hits[py.relative_to(SERVER).as_posix()] = lines
    return hits


def test_server_literals_match_whitelist() -> None:
    """现场终态：server/**/*.py 的等值字面量 = 白名单逐文件计数，不多不少。"""
    hits = _scan_server()
    assert set(hits) <= set(WHITELIST), (
        f"new bare '{LITERAL}' literals outside the whitelist: "
        f"{ {f: hits[f] for f in hits if f not in WHITELIST} } — "
        f"the zone is retired (spec 2026-12-07): no new literal, no revival")
    for rel, expected in WHITELIST.items():
        assert len(hits.get(rel, [])) == expected, (
            f"{rel}: expected {expected} whitelist hit(s), "
            f"got {hits.get(rel, [])}")


def test_synthetic_literal_is_flagged() -> None:
    """合成注入元测试：植入等值字面量必红（探测器不失明）。"""
    tree = ast.parse(f"ZONE = \"{LITERAL}\"\nX = ('{LITERAL}',)\n")
    assert _equal_literal_lines(tree) == [1, 2]


def test_substring_mention_not_flagged() -> None:
    """报错/指引长文案与路径前缀是合法 substring，逐字不命中。"""
    tree = ast.parse(
        'raise ValueError("Error: suggestions/ is the proposal channel — …")\n'
        'rel = "suggestions/2026-01-01_summary_p1.md"\n'
        'f = f"suggestions/{x}"\n'
    )
    assert _equal_literal_lines(tree) == []
