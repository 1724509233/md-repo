"""Archive flywheel API: /api/archive/{plan,apply,heartbeat} (spec 2026-12-01 §3.3).

Token gate: ``X-Archive-Token`` (constant-time compare via hmac.compare_digest);
an EMPTY server token (``server.archive.api_token``) makes all three endpoints
answer 404 — the surface does not exist (门控独立: availability is decided by
the token alone, never by the client-side ``enabled`` flag).

Quota domains (§3.3 [v12-r5-P1-3]): the 200-item cap governs /apply items
ONLY; /plan hashes get their own big cap (5000); an hourly byte budget
across the three endpoints answers 429. Schema failures answer 400 (pydantic).

Item-level receipts: a bad item (rejected_sha / rejected_pin /
rejected_toctou) never rejects the batch (不连坐) — the batch always
processes every item and answers per-item results.

No SQL here (R2): all persistence goes through ``server/services/archive.py``
and its ``vault.db.archive_state`` face.
"""
from __future__ import annotations

import hmac
import json
import re
import threading
import time

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field, ValidationError, field_validator

from ..services import archive as archive_core

# ── Quota knobs (module constants; tests monkeypatch) ─────────────────────

APPLY_MAX_ITEMS = 200          # /apply items cap (ONLY /apply)
PLAN_MAX_HASHES = 5000         # /plan hashes cap (separate big cap)
ARCHIVE_HOURLY_BYTE_QUOTA = 8 * 1024 * 1024  # 8 MiB / rolling clock-hour

_quota_lock = threading.Lock()
_quota_hour = -1
_quota_bytes = 0


def _reset_quota() -> None:
    """Test hook: clear the hourly byte-window accumulator."""
    global _quota_hour, _quota_bytes
    with _quota_lock:
        _quota_hour, _quota_bytes = -1, 0


def _charge_bytes(n: int) -> None:
    """Fixed clock-hour byte window; over-spend → 429 (the whole request is
    refused, nothing partially charged)."""
    global _quota_hour, _quota_bytes
    hour = int(time.time() // 3600)
    with _quota_lock:
        if hour != _quota_hour:
            _quota_hour, _quota_bytes = hour, 0
        if _quota_bytes + n > ARCHIVE_HOURLY_BYTE_QUOTA:
            raise HTTPException(status_code=429,
                                detail="hourly archive byte quota exceeded")
        _quota_bytes += n


# ── Request schemas (§3.3.1 verbatim shapes) ──────────────────────────────

_SHA_RE = re.compile(r"^[0-9a-f]{12}$")
_GIT_RE = re.compile(r"^([0-9a-f]{7,40}|unknown)$")


class _HashItem(BaseModel):
    dst: str = Field(min_length=1)
    sha: str

    @field_validator("sha")
    @classmethod
    def _sha12(cls, v: str) -> str:
        if not _SHA_RE.match(v):
            raise ValueError("sha must be 12 lowercase hex chars")
        return v


class _PlanRequest(BaseModel):
    target: str = Field(min_length=1)
    git_rev: str = "unknown"
    dst_roots: list[str] = Field(min_length=1)
    hashes: list[_HashItem] = Field(min_length=1)

    @field_validator("git_rev")
    @classmethod
    def _gitrev(cls, v: str) -> str:
        if not _GIT_RE.match(v):
            raise ValueError('git_rev must match ^[0-9a-f]{7,40}$ or "unknown"')
        return v


class _ApplyItem(BaseModel):
    dst: str = Field(min_length=1)
    content: str
    sha: str
    # Optional client-echoed /plan classification (API five-state vocabulary).
    # When present, the in-lock verdict recompute compares against it —
    # mismatch = rejected_toctou (client self-heals via next-cycle replan).
    verdict: str | None = None

    @field_validator("sha")
    @classmethod
    def _sha12(cls, v: str) -> str:
        if not _SHA_RE.match(v):
            raise ValueError("sha must be 12 lowercase hex chars")
        return v


class _ApplyRequest(BaseModel):
    target: str = Field(min_length=1)
    git_rev: str = "unknown"
    batch_id: str = Field(min_length=1)
    items: list[_ApplyItem] = Field(min_length=1)

    @field_validator("git_rev")
    @classmethod
    def _gitrev(cls, v: str) -> str:
        if not _GIT_RE.match(v):
            raise ValueError('git_rev must match ^[0-9a-f]{7,40}$ or "unknown"')
        return v


class _HeartbeatRequest(BaseModel):
    target: str = Field(min_length=1)
    batch_id: str = ""
    ok: bool


# ── Auth + payload plumbing ───────────────────────────────────────────────

def _check_token(ctx, request: Request) -> None:
    """Empty server token → 404 on ALL three endpoints (surface absent);
    mismatch → 401. Constant-time compare (hmac.compare_digest)."""
    token = getattr(ctx, "archive_token", "") or ""
    if not token:
        raise HTTPException(status_code=404, detail="not found")
    supplied = request.headers.get("X-Archive-Token", "")
    if not hmac.compare_digest(token.encode("utf-8"),
                               supplied.encode("utf-8", errors="surrogateescape")):
        raise HTTPException(status_code=401, detail="invalid archive token")


async def _validated(ctx, request: Request, model: type[BaseModel]):
    """Token → raw-body byte quota → JSON parse → pydantic schema (400)."""
    _check_token(ctx, request)
    body = await request.body()
    _charge_bytes(len(body))
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="invalid JSON body")
    try:
        return model.model_validate(payload)
    except ValidationError as e:
        raise HTTPException(status_code=400,
                            detail=f"schema error: {e.errors()}")


# ── Endpoints ─────────────────────────────────────────────────────────────

async def _plan(ctx, request: Request) -> dict:
    req = await _validated(ctx, request, _PlanRequest)
    try:
        return await archive_core.plan(
            ctx.db_conn, ctx.vault_dir, req.target, req.dst_roots,
            [h.model_dump() for h in req.hashes])
    except archive_core.PinConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except archive_core.BadDstRoot as e:
        raise HTTPException(status_code=400, detail=str(e))


async def _apply(ctx, request: Request) -> dict:
    req = await _validated(ctx, request, _ApplyRequest)
    if len(req.items) > APPLY_MAX_ITEMS:
        raise HTTPException(
            status_code=429,
            detail=f"/apply items exceeds the {APPLY_MAX_ITEMS}-item cap")
    return await archive_core.apply_batch(
        ctx.db_conn, ctx.ledger_conn, ctx.vault_dir, req.target, req.git_rev,
        req.batch_id, [i.model_dump() for i in req.items])


async def _heartbeat(ctx, request: Request) -> dict:
    req = await _validated(ctx, request, _HeartbeatRequest)
    return await archive_core.heartbeat(
        ctx.db_conn, req.target, req.batch_id, req.ok)


def register(app, ctx) -> None:
    @app.post("/api/archive/plan")
    async def post_plan(request: Request) -> dict:
        return await _plan(ctx, request)

    @app.post("/api/archive/apply")
    async def post_apply(request: Request) -> dict:
        return await _apply(ctx, request)

    @app.post("/api/archive/heartbeat")
    async def post_heartbeat(request: Request) -> dict:
        return await _heartbeat(ctx, request)
