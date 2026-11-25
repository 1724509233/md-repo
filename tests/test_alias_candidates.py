"""盘点 lint 脚本的纯函数测试（spec 2026-11-25 §6 通道④）。"""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "alias_candidates",
    Path(__file__).resolve().parent.parent / "scripts" / "alias_candidates.py")
ac = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ac)


def test_normalized_shape():
    assert ac.normalized_shape("Swift-UI") == "swiftui"
    assert ac.normalized_shape(" swift_ui ") == "swiftui"
    assert ac.normalized_shape("SwiftUI") == "swiftui"


def test_shape_collisions_groups_variants():
    vocab = [("SwiftUI", "TAGS.md"), ("swift-ui", "x.md (title)"), ("知识", "TAGS.md")]
    out = ac.shape_collisions(vocab)
    assert len(out) == 1
    shape, pairs = out[0]
    assert shape == "swiftui" and {t for t, _ in pairs} == {"SwiftUI", "swift-ui"}


def test_near_collisions_contains_and_equals():
    got = ac.near_collisions(["swift", "丢链"],
                             [("SwiftUI", "TAGS.md"), ("断链", "y.md (H1)")])
    assert ("swift", ("SwiftUI", "TAGS.md")) in got
    # 短于 3 的 shape 不做包含匹配（防单字噪声），相等仍算
    assert not any(q == "丢链" for q, _ in got)


def test_zero_hit_queries_filters_synthetic(tmp_path):
    db = tmp_path / "index.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE recall_queries(traffic TEXT, query TEXT, hits INTEGER)")
    conn.executemany("INSERT INTO recall_queries VALUES (?,?,?)",
                     [("human", "swift", 0), ("synthetic", "zhishi", 0),
                      ("on_demand", "丢链", 0), ("human", "mac", 3),
                      (None, "nulltraffic", 0)])  # NULL traffic 不得漏（<> 语义洞）
    conn.commit()
    conn.close()
    assert ac.zero_hit_queries(db) == ["nulltraffic", "swift", "丢链"]
    assert ac.zero_hit_queries(tmp_path / "missing.db") == []  # 缺失不抛


def test_dead_lines_reports_member_blindspots(tmp_path):
    text = "# 别名族表\n\n- 丢链, 断链\n- 知识, 热更\n"  # 热更归一 0 token
    dl = ac.dead_lines(text)
    assert len(dl) == 1
    lineno, line, reason = dl[0]
    assert lineno == 4 and "热更" in line and "≠1 token" in reason


def test_collect_vocab_sources(tmp_path):
    (tmp_path / "index").mkdir()
    (tmp_path / "TAGS.md").write_text("# t\n- SwiftUI\n- 知识\n", encoding="utf-8")
    (tmp_path / "index" / "entities.md").write_text("## Mac Studio\n- x\n", encoding="utf-8")
    doc = tmp_path / "notes"
    doc.mkdir()
    (doc / "a.md").write_text("---\ntitle: Splash Bar\n---\n正文\n", encoding="utf-8")
    (doc / "b.md").write_text("# 动效指导\n正文\n", encoding="utf-8")
    vocab = ac.collect_vocab(tmp_path)
    terms = {t for t, _ in vocab}
    assert {"SwiftUI", "知识", "Mac Studio", "Splash Bar", "动效指导"} <= terms
