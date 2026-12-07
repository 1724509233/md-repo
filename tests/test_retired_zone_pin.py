"""Retired-zone pin — zero residue of the retired suggestions zone (spec 2026-12-07).

Replaces the old card-15 literal pin (``tests/test_suggestions_literal.py``,
deleted by this change): after the zone retirement the server text surface is
clean, and this pin turns that zero into a permanent expectation via two probes:

- **Probe A** (AST equality, old card-15 discipline): string literals in
  ``server/**/*.py`` exactly equal to ``"suggestions"`` (equality only —
  error/guidance prose and path prefixes are legitimate substrings and must
  NOT be flagged). Sole legal residue = the DocRelated response JSON key in
  ``routes/memory.py`` (frontend contract, English usage kept).
- **Probe B** (substring, slash included): ``"suggestions/"`` anywhere in
  ``server/`` text files (suffix set .py/.js/.md/.yaml/.yml/.html/.css, incl.
  ``templates/js``). Expected state = zero hits; the slash-including caliber
  naturally avoids the English usage. Migration code only touches old column
  names, never the path prefix (spec §7) → empty whitelist.

``tests/`` and ``docs/`` are deliberately outside both scan surfaces
(migration pins legally hold old column names; historical archives are not
corrected).

Whitelist discipline (same as the old pin): per-file expected hit counts — a
whitelist entry never grows silently; adding a file or raising a count
requires forced review.
"""
from __future__ import annotations

import ast
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent / "server"

LITERAL = "suggestions"      # probe A target — exact equality, not substring
SLASHED = "suggestions/"     # probe B target — substring, slash included

TEXT_SUFFIXES = {".py", ".js", ".md", ".yaml", ".yml", ".html", ".css"}

# Probe A whitelist: relpath (posix, under server/) → expected hit count.
WHITELIST_A = {
    "routes/memory.py": 1,  # DocRelated response JSON key (frontend contract)
}

# Probe B whitelist: expected zero residue → empty set, no entries.
WHITELIST_B: dict[str, int] = {}


def _equal_literal_lines(tree: ast.AST) -> list[int]:
    """Probe A detector — exact-equality literals; meta-tests inject into this."""
    return sorted(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value == LITERAL
    )


def _scan_probe_a() -> dict[str, int]:
    """relpath → hit count across ``server/**/*.py``."""
    hits: dict[str, int] = {}
    for py in sorted(SERVER.rglob("*.py")):
        lines = _equal_literal_lines(
            ast.parse(py.read_text(encoding="utf-8"), filename=str(py)))
        if lines:
            hits[py.relative_to(SERVER).as_posix()] = len(lines)
    return hits


def _slash_substring_count(text: str) -> int:
    """Probe B detector — slash-including substring counter; meta-tests inject into this."""
    return text.count(SLASHED)


def _scan_probe_b() -> dict[str, int]:
    """relpath → hit count across ``server/`` text files (suffix set)."""
    hits: dict[str, int] = {}
    for f in sorted(SERVER.rglob("*")):
        if not f.is_file() or f.suffix not in TEXT_SUFFIXES:
            continue
        count = _slash_substring_count(
            f.read_text(encoding="utf-8", errors="replace"))
        if count:
            hits[f.relative_to(SERVER).as_posix()] = count
    return hits


def test_probe_a_literal_hits_match_whitelist() -> None:
    """现场终态：等值字面量 = 白名单逐文件计数，不多不少。"""
    hits = _scan_probe_a()
    assert set(hits) <= set(WHITELIST_A), (
        f"probe A: new bare '{LITERAL}' literals outside the whitelist: "
        f"{ {f: hits[f] for f in hits if f not in WHITELIST_A} } — "
        f"the zone is retired (spec 2026-12-07): no new literal, no revival")
    for rel, expected in WHITELIST_A.items():
        assert hits.get(rel, 0) == expected, (
            f"probe A {rel}: expected {expected} whitelist hit(s), "
            f"got {hits.get(rel, 0)}")


def test_probe_b_slash_substring_is_zero_residue() -> None:
    """现场终态：server/ 全部文本文件 'suggestions/' 零命中（白名单空集）。"""
    hits = _scan_probe_b()
    assert hits == WHITELIST_B, (
        f"probe B: '{SLASHED}' residue outside the (empty) whitelist: {hits} — "
        f"the zone is retired (spec 2026-12-07): migration code only touches "
        f"column names, never the path prefix (spec §7)")


def test_probe_a_synthetic_injection_is_flagged() -> None:
    """合成注入元测试：植入等值字面量必红（探测器不失明）。"""
    tree = ast.parse(f"ZONE = \"{LITERAL}\"\nX = ('{LITERAL}',)\n")
    assert _equal_literal_lines(tree) == [1, 2]


def test_probe_a_substring_mention_not_flagged() -> None:
    """报错/指引长文案与路径前缀是合法 substring，逐字不命中。"""
    tree = ast.parse(
        f'raise ValueError("Error: {SLASHED} is the proposal channel — …")\n'
        f'rel = "{SLASHED}2026-01-01_summary_p1.md"\n'
        f'f = f"{SLASHED}{{x}}"\n'
    )
    assert _equal_literal_lines(tree) == []


def test_probe_b_synthetic_injection_is_counted() -> None:
    """合成注入元测试：植入带斜杠子串必被计数（探测器不失明）。"""
    text = f"see {SLASHED}2026-01-01_summary_p1.md and {SLASHED} again"
    assert _slash_substring_count(text) == 2


def test_probe_b_english_usage_not_flagged() -> None:
    """带斜杠口径天然避开英语用法：无斜杠 = 不命中。"""
    text = 'suggestions: [r for r in rows], "Any suggestions?"'
    assert _slash_substring_count(text) == 0