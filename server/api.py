"""FastAPI application factory (wiring only).

The route domains live in server/routes/ — one module per URL-prefix
domain, each registering thin dispatcher closures over the WebContext.
create_app builds the context, mounts /static, and registers the routes
in ROUTE_MODULES order. The route table (paths, methods, order) is
pinned by tests/test_routes_order.py.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .routes import SettingsDeps, WebContext, register_all
from .core.sync_lock import SyncLock


class CachedStatic(StaticFiles):
    """StaticFiles + explicit Cache-Control (ETag/Last-Modified/304 are built in).

    ``vendor/`` holds version-pinned third-party assets → one day of
    freshness, so the 4.6 MB set revalidates at most daily; everything else
    (app js/css, editable) always revalidates against its ETag (free 304).
    """

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers.setdefault(
            "Cache-Control",
            "public, max-age=86400" if path.startswith("vendor/") else "no-cache",
        )
        return response


def create_app(vault_dir: Path, db_conn, ledger_conn=None, ai_config=None,
               bg_targets: dict[str, dict] | None = None,
               privacy=None, settings: SettingsDeps | None = None,
               search_cfg=None, tts_tee=None,
               archive_token: str = "") -> FastAPI:
    """Create the FastAPI application.

    ``db_conn``: the index/file-ledger connection (``.sync/index.db``).
    ``ledger_conn``: the authoritative-state connection (``.sync/ledger.db``)
    for the four no-rebuild-source tables (2026-10-31 ledger-file split, L4).
    When ``ledger_conn`` is None it falls back to ``db_conn`` — backward
    compat for callers predating the split, in whose single pre-split file
    the four tables still live in index.db (post-split fresh vaults have
    them only in ledger.db).

    ``bg_targets``: optional per-alias caps from the background-agent
    config, ``{alias: {"armed_target": int | None, "runs_cap": int | None}}``
    (wired in main.py from BackgroundAgentConfig: trigger.arm_count /
    budget_runs_per_day). None → the status endpoint reports the
    config-derived caps as null (pre-memory-console shape, backward
    compatible).

    ``privacy``: the process-wide ``PrivacyConfig`` live view (spec
    2026-11-18 §2.2/§2.5), shared with the scheduler chain from main.py.
    The web surface reads it only for display annotations (``/api/docs``
    ``privacy_dirs``, save ``privacy_refs``); None = unconfigured (keys
    still present, empty).

    ``settings``: the ``/api/settings`` wiring (spec 2026-11-22 §4.3) —
    config path + the mutable runtime slot. None = unwired → the route
    answers 503 (the conftest ``app`` fixture covers that path).

    ``search_cfg``: the loaded ``SearchConfig`` (plan 2026-11-23 T8) —
    global default layer for /api/ai/search. None = unwired → the route
    falls back to ``SearchConfig()`` defaults.
    """
    app = FastAPI(title="md-sync server")
    app.mount("/static", CachedStatic(directory=str(Path(__file__).parent / "templates")), name="static")
    ctx = WebContext(
        db_conn=db_conn,
        ledger_conn=ledger_conn if ledger_conn is not None else db_conn,
        vault_dir=vault_dir,
        ai_config=ai_config,
        sync_lock=SyncLock(vault_dir / ".sync" / "sync.lock"),
        bg_targets=bg_targets,
        privacy=privacy,
        settings=settings,
        search_cfg=search_cfg,
        tts_tee=tts_tee,
        archive_token=archive_token,
    )
    app.state.ctx = ctx
    register_all(app, ctx)
    return app
