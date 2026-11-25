#!/usr/bin/env python3
"""别名族进料盘点（spec 2026-11-25 §6 通道④，只读——不写表、不改 vault）。

输入：TAGS.md 词表 + index/entities.md 实体名 + 全库标题（frontmatter
``title:`` / 首 ``# `` 行）+ ``recall_queries`` 零命中台账（hits=0，
synthetic 流量剔除）。输出：(a) 受控面同形碰撞对（normalized_shape 相等
而字面不同）；(b) 零命中查询词与受控面词的归一化包含/相等近碰撞；外加
``index/aliases.md`` 死行自检（成员归一 ≠1 token 的行——fail-open 的
静默丢弃在离线面显形）。人审后手入词表。

用法：python scripts/alias_candidates.py [--vault ~/md-vault]
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.vault.fs.aliases import ALIASES_REL_PATH, parse_alias_families  # noqa: E402

_SHAPE_STRIP = re.compile(r"[-_ ]+")


def normalized_shape(s: str) -> str:
    """同形判定归一：lower + 去连字符/下划线/空格（大小写与分隔符变体碰撞）。"""
    return _SHAPE_STRIP.sub("", s.strip().lower())


def collect_vocab(vault_dir: Path) -> list[tuple[str, str]]:
    """受控面词表 (term, source)：TAGS.md 词表行 + entities.md 实体名 + 全库标题。"""
    out: list[tuple[str, str]] = []

    tags = vault_dir / "TAGS.md"
    if tags.is_file():
        for line in tags.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\s*[-*]\s+(.+?)\s*$", line)
            if m and "`" not in line[:2]:
                out.append((m.group(1).strip("`"), "TAGS.md"))

    ent = vault_dir / "index" / "entities.md"
    if ent.is_file():
        for line in ent.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                out.append((line[3:].strip(), "index/entities.md"))

    for f in vault_dir.rglob("*.md"):
        parts = set(f.relative_to(vault_dir).parts)
        if {".sync", ".trash", ".obsidian", "index"} & parts:
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r"^title:\s*(.+?)\s*$", text[:2000], re.MULTILINE)
        if m:
            out.append((m.group(1).strip('"\''), f"{f.relative_to(vault_dir)} (title)"))
        else:
            m = re.search(r"^# (.+?)\s*$", text, re.MULTILINE)
            if m:
                out.append((m.group(1).strip(), f"{f.relative_to(vault_dir)} (H1)"))
    return out


def zero_hit_queries(index_db: Path) -> list[str]:
    """零命中且非 synthetic 的查询串（只读打开）。"""
    uri = f"file:{index_db}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return []
    try:
        return [r[0] for r in conn.execute(
            "SELECT query FROM recall_queries "
            "WHERE hits = 0 AND COALESCE(traffic, '') != 'synthetic' "
            "ORDER BY query")]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def dead_lines(aliases_text: str) -> list[tuple[int, str, str]]:
    """词表死行报告 (行号, 原文, 原因)——与 parse 同一判定（fail-open 显形）。"""
    out: list[tuple[int, str, str]] = []
    # 逐行独立判定（与 parse 同规则，但定位到行）：
    for lineno, line in enumerate(aliases_text.splitlines(), 1):
        stripped = line.strip()
        if not stripped.startswith("- "):
            continue
        members = [m.strip() for m in stripped[2:].split(",") if m.strip()]
        if parse_alias_families(line) == []:
            reason = "成员归一≠1 token 或去重后<2（族整体忽略）"
            if len(members) > 10:
                reason = "成员 >10（族整体忽略）"
            out.append((lineno, line.rstrip(), reason))
    return out


def shape_collisions(vocab: list[tuple[str, str]]) -> list[tuple[str, list[tuple[str, str]]]]:
    """(a) 归一化同形碰撞：同 shape 多个字面（如 swift-ui vs SwiftUI）。"""
    by_shape: dict[str, list[tuple[str, str]]] = {}
    for term, src in vocab:
        by_shape.setdefault(normalized_shape(term), []).append((term, src))
    return [(shape, sorted(set(pairs)))
            for shape, pairs in by_shape.items()
            if len({t for t, _ in pairs}) > 1]


def near_collisions(zero_hits: list[str], vocab: list[tuple[str, str]]
                    ) -> list[tuple[str, tuple[str, str]]]:
    """(b) 零命中词 × 受控面词 的归一化包含/相等近碰撞（swift ⊂ swiftui）。"""
    hits: list[tuple[str, tuple[str, str]]] = []
    for q in dict.fromkeys(zero_hits):  # 去重保序
        q_shape = normalized_shape(q)
        if not q_shape:
            continue
        for term, src in vocab:
            t_shape = normalized_shape(term)
            if q_shape == t_shape or (len(q_shape) >= 3 and q_shape in t_shape):
                hits.append((q, (term, src)))
    return hits


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--vault", default="~/md-vault")
    args = ap.parse_args(argv)
    vault = Path(args.vault).expanduser()
    if not vault.is_dir():
        print(f"vault 不存在: {vault}", file=sys.stderr)
        return 2

    vocab = collect_vocab(vault)
    zero_hits = zero_hit_queries(vault / ".sync" / "index.db")

    print(f"# 别名族候选（受控面 {len(vocab)} 词 · 零命中查询 {len(zero_hits)} 条）")
    print("\n## (a) 受控面同形碰撞对（候选词形族）")
    for shape, pairs in sorted(shape_collisions(vocab)):
        print(f"- {shape}: " + " | ".join(f"`{t}`←{s}" for t, s in pairs))

    print("\n## (b) 零命中词 × 受控面近碰撞（候选登记/轨 1 已覆盖对复核）")
    for q, (term, src) in near_collisions(zero_hits, vocab):
        print(f"- query `{q}` ⊂≈ `{term}`←{src}")

    print("\n## 词表死行自检（index/aliases.md）")
    aliases = vault / ALIASES_REL_PATH
    if aliases.is_file():
        dl = dead_lines(aliases.read_text(encoding="utf-8-sig"))
        for lineno, line, reason in dl:
            print(f"- L{lineno}: {line}  ⇒ {reason}")
        if not dl:
            print("- （无死行）")
    else:
        print(f"- （词表尚不存在：{aliases}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
