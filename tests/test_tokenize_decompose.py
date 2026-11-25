"""轨 1 词形归一规则测试（spec 2026-11-25 §3/§5.3）。

覆盖：decompose 细则、tokenize_normalized 镜像口径、T3 退化形守卫（B2）、
search_meta、tokenizer_version 重建门（后写序/busy 重读）、strict 覆盖矩阵。
"""
from __future__ import annotations

import logging

import pytest

from server.vault.fs.segmenter import (
    TOKENIZER_VERSION,
    decompose_ascii,
    tokenize_normalized,
)
from server.vault.db.segments_sql import (
    _query_tokens,
    _select_t3,
    get_search_meta,
    segments_search,
    set_search_meta,
)
from server.vault.orchestration.indexer import ensure_indexed, index_segments


# ── 分解细则（§3.1）───────────────────────────────────────────────

def test_decompose_camel_and_digit():
    assert decompose_ascii("macStudio") == ["macStudio", "mac", "Studio"]
    # 部件经 len>1 过滤：单字母 G 不成为件
    assert decompose_ascii("macStudio128G") == ["macStudio128G", "mac", "Studio", "128"]
    assert decompose_ascii("SwiftUI") == ["SwiftUI", "Swift", "UI"]


def test_decompose_non_decomposable():
    assert decompose_ascii("swift") == ["swift"]     # 无边界
    assert decompose_ascii("128G") == ["128G"]       # 件数<2（G 被 len 过滤）
    assert decompose_ascii("iOS") == ["iOS"]         # i 单字母 ⇒ 件<2，不分解（B2 首道防线）
    assert decompose_ascii("丢链") == ["丢链"]        # 非纯 ASCII
    assert decompose_ascii("a-b") == ["a-b"]         # 非纯 ASCII（含连字符）


# ── 镜像口径（§3.1：lower 前分解，索引/查询同一函数）───────────────

def test_tokenize_normalized_matrix():
    assert tokenize_normalized("macStudio 128G") == ["macstudio", "mac", "studio", "128g"]
    assert tokenize_normalized("SwiftUI") == ["swiftui", "swift", "ui"]


def test_tokenize_query_index_mirror():
    q = "swiftUI动效指导"
    assert tokenize_normalized(q) == _query_tokens(q)
    # fuzzy 口径：单字 CJK 保留不受分解影响
    assert "iOS" not in [t for t in tokenize_normalized("iOS") if len(t) == 1]


# ── T3 退化形守卫（B2，§5.3-1）────────────────────────────────────

def test_select_t3_guard_ascii_single_survivor():
    # 纯 ASCII 全形，真子串幸存数 <2 ⇒ 全形保留（ios 不再被消成 os）
    assert _select_t3(["ios", "os"]) == ["ios", "os"]


def test_select_t3_multi_survivor_still_drops_full():
    assert _select_t3(["macstudio", "mac", "studio"]) == ["mac", "studio"]


def test_select_t3_cjk_untouched():
    assert _select_t3(["搜索引擎", "搜索", "索引", "引擎"]) == ["搜索", "索引", "引擎"]


# ── search_meta 表 ───────────────────────────────────────────────

def test_search_meta_roundtrip(db_conn):
    assert get_search_meta(db_conn, "tokenizer_version") is None
    set_search_meta(db_conn, "tokenizer_version", "x")
    db_conn.commit()
    assert get_search_meta(db_conn, "tokenizer_version") == "x"


# ── tokenizer_version 重建门（§3.3）──────────────────────────────

def _seed_old_shape_row(conn, vault_dir, path, body_tokens):
    """手工插一行「旧口径」segments（不含部件 token），绕过现行分词。"""
    from server.vault.db.segments_sql import segments_delete_path, segments_insert
    segments_delete_path(conn, path)
    segments_insert(conn, [(path, 0.0, 0, "", "text", "swiftui 旧行", body_tokens, "", "")])
    conn.commit()


def test_ensure_indexed_rebuilds_on_version_bump(tmp_path, db_conn):
    (tmp_path / "d.md").write_bytes(b"SwiftUI guide\n")
    index_segments(db_conn, tmp_path, "d.md")
    set_search_meta(db_conn, "tokenizer_version", "1")  # 假装旧代
    db_conn.commit()
    ensure_indexed(db_conn, tmp_path)
    body = db_conn.execute(
        "SELECT body FROM segments WHERE path='d.md'").fetchone()[0]
    assert {"swiftui", "swift", "ui"} <= set(body.split())
    assert get_search_meta(db_conn, "tokenizer_version") == TOKENIZER_VERSION


def test_ensure_indexed_meta_written_after_rebuild(tmp_path, db_conn, monkeypatch):
    """后写序铁律：重建函数运行中，meta 仍是旧值（spec §3.3/S3）。"""
    from server.vault.orchestration import indexer
    (tmp_path / "d.md").write_bytes(b"macStudio 128G\n")
    index_segments(db_conn, tmp_path, "d.md")
    set_search_meta(db_conn, "tokenizer_version", "1")
    db_conn.commit()
    seen = []
    real = indexer.rebuild_segments_all

    def spy(conn, vault_dir):
        seen.append(get_search_meta(conn, "tokenizer_version"))
        return real(conn, vault_dir)

    monkeypatch.setattr(indexer, "rebuild_segments_all", spy)
    ensure_indexed(db_conn, tmp_path)
    assert seen == ["1"]  # 进重建时 meta 尚未写新值
    assert get_search_meta(db_conn, "tokenizer_version") == TOKENIZER_VERSION


def test_ensure_indexed_busy_rereads_meta(tmp_path, db_conn, monkeypatch):
    """双进程竞争（S2）：重建撞 busy，重读 meta 发现对端已完成 ⇒ 不抛。"""
    import sqlite3
    from server.vault.orchestration import indexer
    (tmp_path / "d.md").write_bytes(b"macStudio 128G\n")
    index_segments(db_conn, tmp_path, "d.md")
    set_search_meta(db_conn, "tokenizer_version", "1")
    db_conn.commit()
    real = indexer.rebuild_segments_all

    def peer_finished_then_busy(conn, vault_dir):
        real(conn, vault_dir)  # 模拟对端完成重建
        set_search_meta(conn, "tokenizer_version", TOKENIZER_VERSION)  # 对端 bump
        conn.commit()
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(indexer, "rebuild_segments_all", peer_finished_then_busy)
    ensure_indexed(db_conn, tmp_path)  # 不得抛
    assert get_search_meta(db_conn, "tokenizer_version") == TOKENIZER_VERSION


def test_ensure_indexed_busy_reraises_when_peer_absent(tmp_path, db_conn, monkeypatch):
    import sqlite3
    from server.vault.orchestration import indexer
    (tmp_path / "d.md").write_bytes(b"macStudio 128G\n")
    index_segments(db_conn, tmp_path, "d.md")
    set_search_meta(db_conn, "tokenizer_version", "1")
    db_conn.commit()

    def always_busy(conn, vault_dir):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(indexer, "rebuild_segments_all", always_busy)
    with pytest.raises(sqlite3.OperationalError):
        ensure_indexed(db_conn, tmp_path)


# ── 端到端覆盖矩阵（§3.2，strict 档）─────────────────────────────

@pytest.fixture()
def matrix_doc(tmp_path, db_conn):
    (tmp_path / "guide.md").write_bytes(
        "macStudio 128G 与 SwiftUI 动效指导\n".encode("utf-8"))
    index_segments(db_conn, tmp_path, "guide.md")
    return db_conn


@pytest.mark.parametrize("q", [
    "mac 128G", "mac studio", "macStudio", "macstudio",
    "swift", "swift-ui", "SwiftUI",
])
def test_matrix_strict_hits(matrix_doc, q):
    hits = segments_search(matrix_doc, q, top_k=5, expand=False, recall="strict")
    assert [h["path"] for h in hits] == ["guide.md"], q


def test_near_ios_fullform_survives(tmp_path, db_conn):
    (tmp_path / "a.md").write_bytes("iOS 17 适配要点\n".encode())
    (tmp_path / "b.md").write_bytes("操作系统内核 os 调参\n".encode())
    index_segments(db_conn, tmp_path, "a.md")
    index_segments(db_conn, tmp_path, "b.md")
    hits = segments_search(db_conn, "iOS", top_k=5, expand=False, recall="near")
    assert [h["path"] for h in hits] == ["a.md"]
