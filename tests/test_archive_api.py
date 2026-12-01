"""Archive API surface tests (spec 2026-12-01 §3.3.1, 卡① API pins).

Token gate (empty = 404 on all three; mismatch = 401; constant-time compare
is an implementation property — the path exists, timing is not measured),
quota domains (/apply items ≤ 200 → 429, /plan hashes ≤ 5000, hourly byte
budget → 429), item-level receipts without collective punishment, pin
conflict 409 / drift flag, heartbeat persistence, TOCTOU item-level, and
the route-position pin (archive routes last, mirrors test_routes_order).
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from server.api import create_app
from server.routes import archive as archive_routes
from server.services import archive as ac

TOKEN = "sekrit-token"
HDRS = {"X-Archive-Token": TOKEN}
BODY = "# Spec\n\nhello\n"
TARGET = "md-repo"
ROOTS = ["1-项目/md-repo/specs"]
DST = "1-项目/md-repo/specs/x.md"


@pytest.fixture(autouse=True)
def _isolate():
    ac._writer_lock = asyncio.Lock()
    archive_routes._reset_quota()
    yield
    ac._writer_lock = asyncio.Lock()
    archive_routes._reset_quota()


@pytest.fixture
def token_app(vault_dir, db_conn, ledger_conn):
    return create_app(vault_dir=vault_dir, db_conn=db_conn,
                      ledger_conn=ledger_conn, archive_token=TOKEN)


@pytest.fixture
def tclient(token_app):
    return TestClient(token_app)


def _sha(text=BODY):
    return ac.content_sha(text)


def _plan(client, target=TARGET, roots=ROOTS, hashes=None, git="3fa8c2d"):
    return client.post("/api/archive/plan", headers=HDRS, json={
        "target": target, "git_rev": git, "dst_roots": roots,
        "hashes": hashes if hashes is not None else
        [{"dst": DST, "sha": _sha()}],
    })


def _apply(client, items, target=TARGET, batch="b1", git="3fa8c2d"):
    return client.post("/api/archive/apply", headers=HDRS, json={
        "target": target, "git_rev": git, "batch_id": batch, "items": items,
    })


# ── token gate ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/api/archive/plan", "/api/archive/apply",
                                  "/api/archive/heartbeat"])
def test_empty_token_endpoints_are_404(client, path):
    """conftest app has no archive token → the surface does not exist."""
    r = client.post(path, json={})
    assert r.status_code == 404


@pytest.mark.parametrize("path", ["/api/archive/plan", "/api/archive/apply",
                                  "/api/archive/heartbeat"])
def test_missing_or_wrong_token_401(tclient, path):
    assert tclient.post(path, json={}).status_code == 401
    assert tclient.post(path, headers={"X-Archive-Token": "nope"},
                        json={}).status_code == 401


def test_constant_time_compare_path_exists():
    """The guard uses hmac.compare_digest (timing-safe by construction;
    the pin is the code path, not a measurement)."""
    import hmac
    import inspect
    src = inspect.getsource(archive_routes._check_token)
    assert "hmac.compare_digest" in src
    assert hmac  # import survival


# ── plan ──────────────────────────────────────────────────────────────────

def test_plan_verdicts_and_pin(tclient, db_conn):
    r = _plan(tclient)
    assert r.status_code == 200
    data = r.json()
    assert data["target"] == TARGET
    assert data["pin_drift"] is False
    v = data["verdicts"][0]
    assert v["dst"] == DST and v["verdict"] == "apply" and v["vault_sha"] is None
    assert data["counts"]["apply"] == 1
    # first sight pinned the namespace
    from server.vault.db import archive_state
    assert archive_state.get_pin(db_conn, TARGET) == ROOTS


def test_plan_schema_errors_400(tclient):
    assert _plan(tclient, hashes=[{"dst": DST, "sha": "ZZZZ"}]).status_code == 400
    assert _plan(tclient, git="XYZ").status_code == 400
    assert _plan(tclient, roots=[]).status_code == 400


def test_plan_bad_dst_root_400(tclient):
    assert _plan(tclient, roots=["../escape"]).status_code == 400


# ── quotas (domain-split) ─────────────────────────────────────────────────

def test_apply_item_cap_429(tclient):
    _plan(tclient)
    items = [{"dst": f"1-项目/md-repo/specs/f{i}.md", "content": "x",
              "sha": _sha("x")} for i in range(archive_routes.APPLY_MAX_ITEMS + 1)]
    r = _apply(tclient, items)
    assert r.status_code == 429


def test_plan_hashes_over_200_not_429(tclient):
    """The 200-cap governs /apply ONLY; /plan has its own 5000 cap."""
    hashes = [{"dst": f"1-项目/md-repo/specs/f{i}.md", "sha": _sha(f"c{i}")}
              for i in range(archive_routes.APPLY_MAX_ITEMS + 1)]
    r = _plan(tclient, hashes=hashes)
    assert r.status_code == 200
    assert len(r.json()["verdicts"]) == archive_routes.APPLY_MAX_ITEMS + 1


def test_hourly_byte_quota_429(tclient, monkeypatch):
    monkeypatch.setattr(archive_routes, "ARCHIVE_HOURLY_BYTE_QUOTA", 400)
    assert _plan(tclient).status_code == 200
    big = [{"dst": f"1-项目/md-repo/specs/f{i}.md", "sha": _sha(f"c{i}")}
           for i in range(20)]
    assert _plan(tclient, hashes=big).status_code == 429


# ── pins via the API ──────────────────────────────────────────────────────

def test_pin_conflict_409(tclient):
    assert _plan(tclient, target="t1", roots=["1-项目/t1"]).status_code == 200
    r = _plan(tclient, target="t2", roots=["1-项目/t1/sub"])
    assert r.status_code == 409
    # disjoint sibling target still fine
    assert _plan(tclient, target="t2",
                 roots=["1-项目/t2"]).status_code == 200


def test_pin_drift_flag_not_refused(tclient):
    assert _plan(tclient).status_code == 200
    r = _plan(tclient, roots=["1-项目/md-repo/plans"])
    assert r.status_code == 200
    assert r.json()["pin_drift"] is True


# ── apply: item-level receipts, no collective punishment ─────────────────

def test_apply_receipts_no_collective_punishment(tclient, vault_dir, db_conn,
                                                 ledger_conn):
    from server.services import ledger, snapshots
    _plan(tclient)
    # seed a tampered file for the third item
    (vault_dir / "1-项目/md-repo/specs").mkdir(parents=True)
    base = _sha()
    (vault_dir / "1-项目/md-repo/specs/t.md").write_bytes(
        (ac.render_frontmatter(base, TARGET, "unknown", "2026-12-01")
         + "hand edited\n").encode())
    r = _apply(tclient, [
        {"dst": DST, "content": BODY, "sha": base},                      # ok
        {"dst": "1-项目/md-repo/specs/bad.md", "content": BODY,
         "sha": "000000000000"},                                          # rejected_sha
        {"dst": "1-项目/outside/x.md", "content": BODY, "sha": base},    # rejected_pin
        {"dst": "1-项目/md-repo/specs/t.md", "content": BODY, "sha": base,
         "verdict": "apply"},                                             # rejected_toctou
    ])
    assert r.status_code == 200
    data = r.json()
    by = {x["dst"]: x for x in data["results"]}
    assert by[DST]["status"] == "written"
    assert by["1-项目/md-repo/specs/bad.md"]["status"] == "rejected_sha"
    assert by["1-项目/outside/x.md"]["status"] == "rejected_pin"
    assert by["1-项目/md-repo/specs/t.md"]["status"] == "rejected_toctou"
    assert (vault_dir / DST).is_file()
    assert not (vault_dir / "1-项目/md-repo/specs/bad.md").exists()
    assert b"hand edited" in (vault_dir / "1-项目/md-repo/specs/t.md").read_bytes()
    assert data["overwritten_vault_edits"] == 0
    # the written item carries a pre-write archive register mark (single-
    # state attribution: exactly one, batch-stamped)
    assert ledger._registry[DST][0] == ("archive", "b1", False)
    # tampered rejection → no snapshot claimed for it; the written new file
    # (missing class) took none either
    assert snapshots.live_preimage(ledger_conn, DST) is None


def test_apply_skipped_uptodate_repeat_delivery(tclient, vault_dir):
    _plan(tclient)
    assert _apply(tclient, [{"dst": DST, "content": BODY,
                             "sha": _sha()}]).json()["results"][0]["status"] \
        == "written"
    r = _apply(tclient, [{"dst": DST, "content": BODY, "sha": _sha()}],
               batch="b2")
    assert r.json()["results"][0]["status"] == "skipped_uptodate"


def test_apply_git_rev_lands_and_default_unknown(tclient, vault_dir):
    _plan(tclient)
    _apply(tclient, [{"dst": DST, "content": BODY, "sha": _sha()}],
           git="abcdef1234567")
    fm, _ = ac.parse_frontmatter((vault_dir / DST).read_bytes().decode())
    assert fm["archive_git"] == "abcdef1234567"
    assert fm["archive_repo"] == TARGET
    _apply(tclient, [{"dst": "1-项目/md-repo/specs/y.md", "content": "z\n",
                      "sha": _sha("z\n")}], git="unknown", batch="b2")
    fm, _ = ac.parse_frontmatter(
        (vault_dir / "1-项目/md-repo/specs/y.md").read_bytes().decode())
    assert fm["archive_git"] == "unknown"


def test_apply_batch_id_echo(tclient):
    _plan(tclient)
    r = _apply(tclient, [{"dst": DST, "content": BODY, "sha": _sha()}],
               batch="20261201T0930-a1b2")
    assert r.json()["batch_id"] == "20261201T0930-a1b2"


# ── heartbeat ─────────────────────────────────────────────────────────────

def test_heartbeat_persisted(tclient, db_conn):
    from server.vault.db import archive_state
    r = tclient.post("/api/archive/heartbeat", headers=HDRS,
                     json={"target": TARGET, "batch_id": "b1", "ok": False})
    assert r.status_code == 200
    assert r.json() == {"stored": True, "last_ok": None}
    r = tclient.post("/api/archive/heartbeat", headers=HDRS,
                     json={"target": TARGET, "batch_id": "b2", "ok": True})
    assert r.json()["last_ok"] is not None
    row = archive_state.get_heartbeat(db_conn, TARGET)
    assert row["last_ok"] == r.json()["last_ok"]
    assert row["last_batch_id"] == "b2"
    # a later failure never rewinds the freshness anchor
    tclient.post("/api/archive/heartbeat", headers=HDRS,
                 json={"target": TARGET, "batch_id": "b3", "ok": False})
    assert archive_state.get_heartbeat(db_conn, TARGET)["last_ok"] \
        == row["last_ok"]


def test_heartbeat_schema_400(tclient):
    assert tclient.post("/api/archive/heartbeat", headers=HDRS,
                        json={"target": TARGET}).status_code == 400


# ── route position pin (mirrors test_routes_order) ───────────────────────

def test_archive_routes_registered_last(token_app):
    from fastapi.routing import APIRoute
    paths = [r.path for r in token_app.router.routes if isinstance(r, APIRoute)]
    assert paths[-3:] == ["/api/archive/plan", "/api/archive/apply",
                          "/api/archive/heartbeat"]
