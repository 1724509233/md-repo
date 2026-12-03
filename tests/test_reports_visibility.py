"""Machine-zone visibility unification: .reports/ hidden on every surface.

Audit finding: index/ and suggestions/ were hidden from the index/listing
surfaces (EXCLUDED_INDEX_DIRS) but .reports/ (bgagent framework run reports —
the body carries full tidy-report text) was in NO backend exclusion set: its
text entered segments/FTS (agent search_docs + web /api/ai/search leaks),
list_files listed it, and /api/docs shipped it in the files array (hiding was
frontend-only, vaultLinks.js). Degraded search (_legacy_rag_search, index.db
missing/empty/broken) additionally leaked index/ and suggestions/ too.

Fix: single source of truth is_hidden_content(parts) in
server/vault/fs/vault_ops.py — segment-level dot-prefix rule (any segment
starting with "." is hidden), at ANY depth, unlike the top-level-only
EXCLUDED_INDEX_DIRS. Pins below cover the five application points:
_iter_vault_md (full index walk), _is_index_excluded (incremental), the
list_files tool, _legacy_rag_search (degraded scan), /api/docs files array.

Deliberately NOT hidden (by design, pinned in sibling suites): read_doc exact
path (intentional read-back channel), files/change_log rows (fs/README.md),
/api/memory/reports* (intentional channel).

Files are written in binary mode (Windows newline translation — AGENTS.md).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from server.agent import execute_tool
from server.agent.tools.list_files import _index_excluded
from server.agent.tools.tool import ToolContext
from server.ai.search import _legacy_rag_search
from server.vault.fs.vault_ops import _iter_vault_md, is_hidden_content
from server.vault.orchestration.file_ops import _is_index_excluded

REPORT = b"# Tidy report\n\nquokka report body secret\n"
LIVE = b"# Live\n\nquokka live content\n"


def _lines(result: str) -> list[str]:
    if result.startswith("No markdown files"):
        return []
    return [ln for ln in result.splitlines() if ln]


# ── predicate itself (single source of truth) ───────────────────────────────


def test_predicate_matches_any_depth_only_reports():
    assert is_hidden_content(Path("notes/.reports/org/r.md").parts)
    assert is_hidden_content(Path(".reports/x.md").parts)
    assert is_hidden_content(Path("a/.reports/b/c/.reports/d.md").parts)
    # not hidden: no .reports segment; a file merely NAMED like the dir
    assert not is_hidden_content(Path("notes/reports/r.md").parts)
    assert not is_hidden_content(Path("notes/my.reports.md").parts)


def test_dot_segment_rule_any_depth_and_new_dirs():
    # 段级点前缀：任意深度的任意点目录隐藏；名单制废止
    assert is_hidden_content((".obsidian", "plugins", "x.md"))
    assert is_hidden_content(("notes", ".secrets", "a.md"))
    assert is_hidden_content((".reports", "sentinel", "s.md"))
    assert not is_hidden_content(("notes", "a.md"))
    assert not is_hidden_content(("index", "entities.md"))  # index/ 归独立规则


def test_hidden_content_dirs_constant_retired():
    import server.vault.fs.vault_ops as vo
    assert not hasattr(vo, "HIDDEN_CONTENT_DIRS")


# ── _iter_vault_md (full index walk) ────────────────────────────────────────


def test_iter_vault_md_skips_reports_at_any_depth(tmp_path: Path):
    vault = tmp_path / "vault"
    (vault / ".sync").mkdir(parents=True)
    (vault / "notes").mkdir()
    (vault / "notes" / "live.md").write_bytes(LIVE)
    (vault / ".reports" / "org").mkdir(parents=True)          # root-level
    (vault / ".reports" / "org" / "r1.md").write_bytes(REPORT)
    (vault / "notes" / ".reports" / "org").mkdir(parents=True)  # nested
    (vault / "notes" / ".reports" / "org" / "r2.md").write_bytes(REPORT)

    rels = sorted(f.relative_to(vault).as_posix() for f in _iter_vault_md(vault))
    assert rels == ["notes/live.md"], f".reports leaked into the index walk: {rels}"


def test_iter_vault_md_skips_wrong_case_top_level_index(tmp_path: Path):
    """.lower() pin: top-level Index/ (wrong-case) was yielded pre-fix —
    the walker compared rel.parts[0] case-sensitively while every sibling
    surface (list_files / file_ops / console) lowercases."""
    vault = tmp_path / "vault"
    (vault / ".sync").mkdir(parents=True)
    # One wrong-case variant per dir name: APFS is case-insensitive, so
    # Index/ and INDEX/ would collide on the default dev platform.
    for name in ("Index", "Suggestions"):
        d = vault / name
        d.mkdir()
        (d / "seed.md").write_bytes(LIVE)
    (vault / "root.md").write_bytes(LIVE)

    rels = sorted(f.relative_to(vault).as_posix() for f in _iter_vault_md(vault))
    assert rels == ["root.md"], f"wrong-case system dir leaked into walk: {rels}"


# ── _is_index_excluded (incremental index / graph extraction) ───────────────


def test_is_index_excluded_covers_reports():
    assert _is_index_excluded("notes/.reports/org/r.md")
    assert _is_index_excluded(".reports/org/r.md")
    assert _is_index_excluded("index/entities.md")      # pre-existing behavior
    assert not _is_index_excluded("notes/live.md")       # user content untouched
    assert not _is_index_excluded("notes/reports/r.md")  # non-dot dir stays user


# ── list_files tool ─────────────────────────────────────────────────────────


def test_list_files_hides_reports_root_and_nested(tmp_path: Path):
    vault = tmp_path / "vault"
    (vault / ".sync").mkdir(parents=True)
    (vault / ".reports" / "org").mkdir(parents=True)
    (vault / ".reports" / "org" / "r1.md").write_bytes(REPORT)
    (vault / "notes" / ".reports" / "org").mkdir(parents=True)
    (vault / "notes" / ".reports" / "org" / "r2.md").write_bytes(REPORT)
    (vault / "notes" / "live.md").write_bytes(LIVE)

    ctx = ToolContext(vault_dir=vault)
    lines = _lines(execute_tool("list_files", {}, ctx))
    assert lines == ["notes/live.md"], f".reports leaked into list_files: {lines}"
    assert ctx.last_meta == {"count": 1}

    # Direct dir query into a report zone also comes up empty.
    ctx2 = ToolContext(vault_dir=vault)
    assert _index_excluded(vault / ".reports" / "org" / "r1.md", vault)
    assert _lines(execute_tool("list_files", {"dir": "notes/.reports"}, ctx2)) == []


# ── _legacy_rag_search (degraded scan) — three-way parity with the FTS face ─


def test_legacy_rag_search_hides_index_suggestions_reports(tmp_path: Path):
    vault = tmp_path / "vault"
    (vault / "notes").mkdir(parents=True)
    (vault / "notes" / "live.md").write_bytes(LIVE)
    for leak in ("index/summaries/x.md", "suggestions/p.md",
                 ".reports/org/r.md", "notes/.reports/org/r.md"):
        p = vault / leak
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"quokka machine-zone secret\n")

    hits = _legacy_rag_search(str(vault), "quokka", top_k=10)
    paths = [h["path"] for h in hits]
    assert paths == ["notes/live.md"], f"degraded scan leaked machine zone: {paths}"


# ── /api/docs files array (backend authoritative, not frontend hiding) ──────


def test_api_docs_files_array_hides_reports(client, vault_dir, db_conn):
    for leak in (".reports/org/r.md", "notes/.reports/org/r.md"):
        p = vault_dir / leak
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(REPORT)
        # Seed the files table (the indexing pipeline keeps machine-zone rows
        # by design — the API filter is what hides them).
        digest = hashlib.sha256(REPORT).hexdigest()
        db_conn.execute(
            "INSERT INTO files (path, hash, mtime) VALUES (?, ?, ?)",
            (leak, digest, p.stat().st_mtime),
        )
    r = client.get("/api/docs")
    assert r.status_code == 200
    file_paths = [f["path"] for f in r.json()["files"]]
    assert "notes/test.md" in file_paths  # sanity: user content present
    leaked = [p for p in file_paths if ".reports" in p.split("/")]
    assert leaked == [], f".reports leaked into /api/docs files: {leaked}"
