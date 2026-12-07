"""Shared pytest fixtures for the md-sync test suite."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-arch-baseline",
        action="store_true",
        default=False,
        help="Rewrite tests/architecture_baseline.json with the current "
             "architecture violation sets, then pass.",
    )

from server.api import create_app
from server.services import ledger
from server.services.ledger import consume
from server.vault.db.file_index import upsert_file
from server.vault.db import conn as db_handle
from server.vault.db.schema import init_db, init_ledger_db


def simulate_consumer(conn, vault_dir, path: str, action: str = "modified",
                      from_path: str = "", *, ledger_conn=None):
    """Drive the production watcher-consumer path
    (``consume`` in server/services/ledger.py — the same one server/main.py's four
    _on_* callbacks call) once for ``path``. Returns the popped
    ``(source, batch_id, skip)`` attribution.

    Writers register before writing and never call the row mutators
    themselves (AGENTS.md "Change ledger discipline"); unit tests that
    assert on the ledger rows must drive this consumer path explicitly.
    ``action`` must be the watcher event that would have fired ("created"
    for a first write, "modified" for a rewrite, "deleted", "moved" with
    from_path). move 路径要驱动 relatedness 改写时显式传 ``ledger_conn``
    （A4, card 10c — 与生产 on_moved 同构）。
    """
    return consume(conn, vault_dir, path, action, from_path=from_path,
                   ledger_conn=ledger_conn)


SAMPLE_CONTENT = b"# Test note\n\nSample content.\n"


@pytest.fixture(autouse=True)
def _db_handle_isolation():
    """Reset the module-level DB handle pair around every test.

    Tools resolve the connections lazily via ``db_handle.get_index_conn()``
    / ``get_ledger_conn()`` (2026-10-31 ledger-file split, L4); this prevents
    one test's registered connections leaking into the next.
    """
    db_handle.init(None, None)
    yield
    db_handle.init(None, None)


@pytest.fixture(autouse=True)
def _ledger_registry_clean():
    """Neutralize cross-test residue in the ledger write registry (card 11a,
    gate3 ④.1 — the fixture card 11's test surface is the second residue peak).

    ``ledger.record()`` leaves a skip mark keyed by the RELATIVE path with a
    10s TTL (server/services/ledger.py:_REGISTRY_TTL). A test that records a
    path without consuming the mark leaves it alive for the next test: a
    same-path ``consume`` there pops the stale mark and books NOTHING
    silently — no red signal. This fixture performs the registry clear that
    belongs at every test boundary; self-pinned by
    ``test_registry_residue_neutralized_between_boundaries`` in test_ledger.py.
    """
    ledger._registry.clear()
    yield
    ledger._registry.clear()


@pytest.fixture(autouse=True)
def _machine_home_isolation(tmp_path: Path, monkeypatch):
    """Point ``MD_REPO_HOME`` at a tmp SUBDIRECTORY for every test
    (spec 2026-12-05 §1.2 测试缝 / D12): 零真实 home 触碰——任何测试都
    不得读写开发者的真实 ``~/.config/md-repo``。子目录（而非 tmp_path
    本身）避免与直接往 tmp_path 放 config 的测试撞 D13 机器级判定
    （``path.parent == _machine_config_dir()``）。
    """
    monkeypatch.setenv("MD_REPO_HOME", str(tmp_path / "machine-home"))


@pytest.fixture
def vault_dir(tmp_path: Path) -> Path:
    """Temp vault dir with .sync/ subdir and a sample notes/test.md file.

    Written in binary mode so the on-disk bytes are exactly SAMPLE_CONTENT
    (no platform newline translation).
    """
    vault = tmp_path / "vault"
    (vault / ".sync").mkdir(parents=True)
    notes = vault / "notes"
    notes.mkdir()
    (notes / "test.md").write_bytes(SAMPLE_CONTENT)
    return vault


@pytest.fixture
def db_conn(vault_dir: Path):
    """SQLite db at vault_dir/.sync/index.db, pre-populated with the sample file.

    The index/file-ledger side of the pair (2026-10-31 ledger-file split,
    L4): rebuildable tables + change_log.
    """
    conn = init_db(vault_dir / ".sync" / "index.db")
    content = (vault_dir / "notes" / "test.md").read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    mtime = (vault_dir / "notes" / "test.md").stat().st_mtime
    upsert_file(conn, "notes/test.md", digest, mtime)
    db_handle.init(conn, None)
    yield conn
    conn.close()


@pytest.fixture
def ledger_conn(vault_dir: Path, db_conn):
    """SQLite db at vault_dir/.sync/ledger.db — the authoritative-state
    side of the pair (proposals / proposal_transitions / snapshots /
    relatedness; 2026-10-31 ledger-file split, L4).

    Depends on ``db_conn`` so tests requesting both get the fully wired
    pair in the module handle.
    """
    conn = init_ledger_db(vault_dir / ".sync" / "ledger.db")
    db_handle.init(db_conn, conn)
    yield conn
    conn.close()


@pytest.fixture
def app(vault_dir: Path, db_conn, ledger_conn):
    """FastAPI app wired to the temp vault and both DB connections."""
    return create_app(
        vault_dir=vault_dir, db_conn=db_conn, ledger_conn=ledger_conn
    )


@pytest.fixture
def client(app):
    """TestClient for the FastAPI app."""
    return TestClient(app)


@pytest.fixture
def ai_config():
    """Mock AI config for agent endpoint tests."""
    from server.config import AIConfig

    return AIConfig(
        base_url="http://localhost:11434/v1",
        api_key="test",
        model="qwen2.5:14b",
    )
