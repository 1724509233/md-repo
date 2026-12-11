"""Memory domain: proposal console + rollback + report channel (URL prefix ``/api/memory``).

Proposal routes are id-addressed (``{id}`` path parameter, int-validated
at the endpoint signature, spec 2026-12-07): it matches a single path
segment only — no greedy catchall swallows the adopt/revive/reject/
re-adopt/trail subpaths, so registration order is convention, not a
correctness requirement. Non-integer id → 422 (endpoint validation);
unknown id → 404 (the record lookup carries the not-found semantics).
"""
from __future__ import annotations

import time
from datetime import datetime

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from ..services import proposals
from ..services import ledger
from ..vault.db.file_index import get_file_mtime
from ..vault.fs.vault_ops import safe_rel_path as _safe_rel_path


# ── memory console helpers (proposals list / adopt / reject / pulse) ──────


def _source_state(ctx, rec: dict) -> list[dict]:
    """Per-ref source tri-state for the proposals page (spec 2026-11-25 §5).

    ``exists`` = file on disk now (presence never polled — the frontend
    refreshes on page enter/actions). ``drift`` = the files-table current
    mtime is newer than the proposal's ``created_at`` (doc-level soft
    annotation, never blocking); rowless paths → drift=False. ``privacy``
    hit → ref masked to "" (frontend renders a fixed 〔privacy〕placeholder
    — the real path never leaves the server, same non-naming discipline
    as the doc-path privacy channel); drift un-judged. Presence of a
    privacy path is the requester's own input — the exists bool alone
    leaks nothing beyond what they already submitted.
    Ruling (2026-11-26 终审 C1): the privacy check runs BEFORE and
    regardless of ``exists`` — inverting to "exists=false ⇒ privacy=false"
    would force the ref field to carry the live privacy path for deleted
    privacy docs. Masking-first is the load-bearing order.
    """
    from pathlib import Path

    from ..core.privacy import is_privacy

    out: list[dict] = []
    for raw in (rec.get("source_refs") or []):
        entry = {"ref": "", "privacy": False, "exists": False, "drift": False}
        if not isinstance(raw, str) or not raw.strip():
            out.append(entry)
            continue
        try:
            p = Path(raw.strip())
            if p.is_absolute() or ".." in p.parts:
                out.append(entry)
                continue
            posix = p.as_posix()
            entry["ref"] = posix
            entry["exists"] = (ctx.vault_dir / posix).is_file()
            if bool(ctx.privacy) and is_privacy(ctx.privacy.dirs, posix):
                entry["privacy"] = True
                entry["ref"] = ""          # 不落真路径
                out.append(entry)
                continue
            if entry["exists"]:
                mtime = get_file_mtime(ctx.db_conn, posix)
                created = rec.get("created_at")
                entry["drift"] = bool(mtime is not None and created
                                      and mtime > created)
        except (OSError, ValueError):
            pass  # malformed ref shape → the inert all-false entry above
        out.append(entry)
    return out


def _sort_key(item: dict) -> float:
    """created_at descending — pure time order, newest first (2026-11-26 user
    ruling; replaces the old (status rank, -age) queue grouping)."""
    return -item["created_ts"]


def _guard_report_relpath(relpath: str) -> str:
    """Validate a report relpath lives under the machine-zone report channel.

    The report channel is the advisory surface of the machine zone
    (``index/reports/<alias>/YYYY-MM-DD.md``, ADR-0004); the guard keeps the
    relpath inside that root (the proposal routes moved to id addressing —
    spec 2026-12-07; this path-shaped guard survives on its own).

    Returns the normalized posix relpath; raises HTTPException otherwise
    (unsafe path or outside the report channel → 400).
    """
    safe = _safe_rel_path(relpath)
    if safe is None:
        raise HTTPException(status_code=400, detail="invalid path")
    rel = safe.as_posix()
    if not rel.startswith("index/reports/"):
        raise HTTPException(status_code=400, detail="not a report path")
    return rel


def register(app, ctx) -> None:
    # ── memory console (read-only list + one-click review + pulse) ────────
    # Constitution: the console only moves proposal state via the state
    # machine (ledgered with actor "human"); the executor — not the API —
    # applies adopted proposals on its next cycle.

    @app.get("/api/memory/proposals")
    async def memory_proposals() -> dict:
        """List every proposal record (DB = the state source of truth — the
        proposal zone is retired, records are ledger-only). Response shape
        is stable vs the v1 frontmatter list: ``reversible`` derives from
        the authorization tier, ``title`` from source_refs/type."""
        from ..services import proposals

        now = time.time()
        items: list[dict] = []
        for p in proposals.scan(ctx.ledger_conn):
            created_iso = datetime.fromtimestamp(p["created_at"]).strftime("%Y-%m-%d")
            age_days = int((now - p["created_at"]) // 86400)
            items.append({
                "id": p["id"], "type": p["type"], "actor": p["actor"],
                "run_id": p["run_id"], "status": p["status"],
                "reversible": p["type"] in proposals.AUTO_TYPES,
                "source_refs": p["source_refs"],
                "reject_reason": p["reject_reason"], "merged_at": p["merged_at"],
                "title": proposals.title(p), "short_title": proposals.display_title(p),
                "created": created_iso, "created_ts": p["created_at"],
                "age_days": age_days,
            })

        items.sort(key=_sort_key)
        # Trail summary on each row (the design's anomaly card shows a one-line
        # trail without a drill): latest 3 trail rows per proposal (state
        # transitions + executor rows), same match as the /trail endpoint;
        # one query per source for the whole list.
        trails = proposals.list_trails(ctx.ledger_conn, ctx.db_conn, items)
        for it, tr in zip(items, trails):
            it["trail"] = tr[:3]
            it["trail_count"] = len(tr)
        return {"proposals": items}

    @app.post("/api/memory/proposals/{id}/adopt")
    async def memory_proposal_adopt(id: int) -> dict:
        """Move an awaiting_review proposal to adopted (actor "human").

        The API never applies the change; the executor merges adopted
        proposals on its next cycle.
        """
        from ..services import proposals

        rec = proposals.record(ctx.ledger_conn, id)
        if rec is None:
            raise HTTPException(status_code=404, detail="proposal not found")
        if rec["status"] != "awaiting_review":
            raise HTTPException(
                status_code=400,
                detail=f"status is {rec['status']!r}, must be awaiting_review")
        try:
            proposals.advance(ctx.ledger_conn, ctx.vault_dir, id, "adopted", actor="human")
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="proposal not found")
        return {"id": id, "status": "adopted"}

    @app.post("/api/memory/proposals/{id}/revive")
    async def memory_proposal_revive(id: int) -> dict:
        """Revive an expired proposal back into the review queue (invariant
        12: expired → awaiting_review is human-only — the agent tool surface
        has no revive entry; proposals.revive seals it at the state layer).

        The TTL window re-arms on revive (Q5): ``created_at`` is the expiry
        window base and ``proposals.revive`` sets it to now — the original
        creation moment stays in the state ledger (no audit loss).
        """
        from ..services import proposals

        rec = proposals.record(ctx.ledger_conn, id)
        if rec is None:
            raise HTTPException(status_code=404, detail="proposal not found")
        if rec["status"] != "expired":
            raise HTTPException(
                status_code=400,
                detail=f"status is {rec['status']!r}, must be expired")
        try:
            proposals.revive(ctx.ledger_conn, ctx.vault_dir, id)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="proposal not found")
        return {"id": id, "status": "awaiting_review"}

    @app.post("/api/memory/proposals/{id}/reject")
    async def memory_proposal_reject(id: int, request: Request) -> dict:
        """Move a human-decidable proposal to rejected, threading the reason
        into reject_reason (the trust-upgrade data source).

        Source states (spec 2026-12-09 §3.6): awaiting_review (the review
        queue) plus conflict / repo_pending (the needs-human states — the
        conflict reject closes the re-review queue entry; the repo_pending
        manual close is the sentinel's aging exit, reason mandatory via the
        advance() guard). The reason is required on every reject (route
        check precedes the status check). Terminal states (merged etc.)
        raise 400."""
        from ..services import proposals

        rec = proposals.record(ctx.ledger_conn, id)
        if rec is None:
            raise HTTPException(status_code=404, detail="proposal not found")
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid JSON body")
        reason = body.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise HTTPException(status_code=400, detail="reason is required")
        reason = reason.strip()
        if rec["status"] not in ("awaiting_review", "conflict",
                                 "repo_pending"):
            raise HTTPException(
                status_code=400,
                detail=(f"status is {rec['status']!r}, must be "
                        "awaiting_review/conflict/repo_pending"))
        try:
            proposals.advance(ctx.ledger_conn, ctx.vault_dir, id, "rejected",
                              actor="human", reject_reason=reason)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="proposal not found")
        return {"id": id, "status": "rejected", "reject_reason": reason}

    @app.post("/api/memory/proposals/{id}/re-adopt")
    async def memory_proposal_re_adopt(id: int) -> dict:
        """Re-run a conflict proposal's direct edit (spec 2026-12-09 §3.6,
        Q5 ruling: the conflict action set keeps all three — re-adopt /
        reject / rebase; this is the re-adopt entry).

        NOT a bare advance — re-adopt RE-RUNS the executor's direct-edit
        logic (``_apply_errata``), so a hit produces the real side effects
        (byte-exact section edit + snapshot pre-image + change_log
        attribution) before the state moves:

        - outcome ``merged`` → advance conflict→merged (the edit landed;
          applied merged into merged, spec 2026-12-11 §3.6).
        - outcome ``conflict`` → stays conflict, ZERO writes (the edit
          still doesn't fit — a no-op re-check, no state-ledger noise).
        - outcome ``repo_pending`` → MAPPED to conflict: conflict→
          repo_pending is NOT a legal edge (TRANSITIONS: {merged,
          conflict, rejected}); a target that became a mirror while in
          conflict (pin planted en route) stays conflict for the human.

        rebase is deliberately NOT here: a human starts a separate new
        proposal through the propose surface; the old conflict record stays
        conflict (immutability, Q5). Structural defects (ValueError /
        _MergeFailed) raise 400 — the record can't be fixed by re-running;
        the human exits via reject/rebase."""
        from ..bgagent.executor import _MergeFailed, _apply_errata
        from ..services import proposals

        rec = proposals.record(ctx.ledger_conn, id)
        if rec is None:
            raise HTTPException(status_code=404, detail="proposal not found")
        if rec["status"] != "conflict":
            raise HTTPException(
                status_code=400,
                detail=f"status is {rec['status']!r}, must be conflict")
        try:
            outcome = _apply_errata(ctx.ledger_conn, ctx.vault_dir, rec)
        except (_MergeFailed, ValueError) as e:
            raise HTTPException(status_code=400, detail=str(e))
        if outcome == "merged":
            try:
                proposals.advance(ctx.ledger_conn, ctx.vault_dir, id,
                                  "merged", actor="human")
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            except FileNotFoundError:
                raise HTTPException(status_code=404,
                                    detail="proposal not found")
            return {"id": id, "status": "merged"}
        # conflict (still miss — zero writes) and repo_pending (mirror —
        # mapped to conflict: conflict→repo_pending is not a legal edge)
        # both keep the record in conflict.
        return {"id": id, "status": "conflict"}

    @app.get("/api/memory/proposals/{id}/trail")
    async def memory_proposal_trail(id: int) -> dict:
        """Read-only trail for one proposal (newest first, max 12 rows).

        Delegates to ``proposals.trail`` (the state ledger + batch row
        match, D25); this route adds the 404 check (the record lookup
        carries the not-found semantics — trail() itself returns [] for a
        missing record) and the 12-row cap."""
        rec = proposals.record(ctx.ledger_conn, id)
        if rec is None:
            raise HTTPException(status_code=404, detail="proposal not found")
        rows = proposals.trail(ctx.ledger_conn, ctx.db_conn, id)
        return {"id": id, "trail": rows[:12]}

    @app.get("/api/memory/proposals/{id}")
    async def memory_proposal_detail(id: int) -> dict:
        """Read one proposal record — the console detail pane's content
        excerpt data source (D25: the projections/ files are gone; the
        excerpt body is the record's ``justification`` — byte-identical
        to the v1 projection's body paragraph).

        ``payload`` is the JSON-parsed object (empty column → None);
        ``created`` / ``updated`` are ISO dates (the list endpoint's
        style); ``merged_at`` passes the ledger's ISO timestamp through.
        """
        from ..services import proposals

        rec = proposals.record(ctx.ledger_conn, id)
        if rec is None:
            raise HTTPException(status_code=404, detail="proposal not found")
        return {
            "id": rec["id"],
            "type": rec["type"],
            "status": rec["status"], "actor": rec["actor"],
            "run_id": rec["run_id"], "payload": rec["payload"],
            "justification": rec["justification"],
            # 已知边界备案（2026-11-26 终审 C2，main 既有）：source_refs 原样出域——
            # source_state 的掩码是展示层纪律，不是全 payload 出域保证；前端两键只渲染
            # source_state。2026-11-26 用户拍板保持现状（闸门审计全景见 spec 状态行备案）。
            "source_refs": rec["source_refs"],
            "reject_reason": rec["reject_reason"],
            "merged_at": rec["merged_at"],
            "short_title": proposals.display_title(rec),
            "source_state": _source_state(ctx, rec),
            "created": datetime.fromtimestamp(rec["created_at"]).strftime("%Y-%m-%d"),
            "updated": datetime.fromtimestamp(rec["updated_at"]).strftime("%Y-%m-%d"),
        }

    @app.post("/api/memory/rollback")
    async def memory_rollback(request: Request) -> JSONResponse:
        """Roll one tool call back — human-triggered only (spec §3.1, D2).

        Verify-all-then-write-all: every file in the call batch must still
        match the call's post-state on disk (hash == post_hash; absent for
        deletes). Any mismatch = a later write overwrote the call → the
        whole batch is refused (no blind writes) and the conflicting files
        are surfaced for the human to decide. Only when every file verifies
        are the pre-image bytes restored, one file at a time.

        Deliberately NOT an agent tool and NOT exposed to bgagent: rollback
        and rebase are human-exclusive verbs (spec §四 unmerge 行).
        """
        from ..services import snapshots as snap_mod

        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid JSON body")
        call_id = body.get("call_id")
        if not isinstance(call_id, str) or not call_id:
            raise HTTPException(status_code=400, detail="call_id is required")
        result = snap_mod.rollback(ctx.ledger_conn, ctx.vault_dir, call_id)
        if not result["ok"]:
            content = {"ok": False, "conflicts": result["conflicts"]}
            if result.get("restored"):
                # Phase 2 half-state (disk error mid-restore): surface what
                # was already restored so the human sees the mixed state.
                content["restored"] = result["restored"]
            return JSONResponse(status_code=409, content=content)
        if result["ok"]:
            # F7 (review 2026-11-16): book per REAL op — create-rollback is an
            # unlink ('delete' rows need no disk file), move-rollback is a
            # pair (restore the old path, delete the new), delete/update
            # rollback is a content restore ('restore'). The old blanket
            # 'restore' booked zero rows for create/move-restore (apply_change
            # requires the file on disk) while the skip mark suppressed the
            # watcher — ghost rows until the periodic reconcile. All rows go
            # through record() (NOT "created" — the arm surface watches
            # ops=("create",) and must not see human restores; record() marks
            # skip so the watcher books nothing).
            for s in snap_mod.by_call(ctx.ledger_conn, call_id):
                if s["op"] == "create":
                    # F-2 (final review): the pre-delete hash is the rolled-
                    # back content's hash (== the finalized snapshot's
                    # post_hash, guaranteed non-empty by verify) — spec §2
                    # requires EVERY deletion entry point to book it, or the
                    # sync gate treats a client's rewritten copy as an
                    # external delete and pulls over the user's edit.
                    ledger.record(ctx.db_conn, ctx.vault_dir, s["path"], "deleted",
                                  "web", pre_hash=s["post_hash"])
                elif s["op"] == "move":
                    ledger.record(ctx.db_conn, ctx.vault_dir, s["path"], "restore", "web")
                    ledger.record(ctx.db_conn, ctx.vault_dir, s["new_path"], "deleted",
                                  "web", pre_hash=s["post_hash"])
                else:
                    ledger.record(ctx.db_conn, ctx.vault_dir, s["path"], "restore", "web")
        return {"ok": True, "restored": result["restored"]}

    @app.get("/api/memory/rollback-calls")
    async def memory_rollback_calls(limit: int = 50) -> dict:
        """The human's rollback entry (spec §3.1): recent call groups.

        The rollback unit is the tool call; this list is how a human finds
        the call_id to POST to /api/memory/rollback. Human-readable surface
        only — not an agent tool (rollback stays human-exclusive).
        """
        from ..services import snapshots as snap_mod

        calls = snap_mod.recent_calls(ctx.ledger_conn, limit=limit)
        for c in calls:
            c["files"] = c["files"].split("\n") if c["files"] else []
        return {"calls": calls}

    # ── memory console: report channel (read-only advisory, ADR-0004) ──────
    # The report channel lands under the machine zone (index/reports/<alias>/
    # YYYY-MM-DD.md); the console lists them and reads one. Advisory only —
    # never a write path, never a proposal-state change.

    @app.get("/api/memory/reports")
    async def memory_reports() -> dict:
        """List the report channel: index/reports/<alias>/*.md (two levels).

        Directory absent → empty list (never 500). Each item carries the
        file's first ``# `` heading as its title (absent/unreadable → ""),
        its size and mtime (epoch int). Sorted by mtime descending (newest
        report first).
        """
        reports = []
        root = ctx.vault_dir / "index" / "reports"
        if root.is_dir():
            for alias_dir in root.iterdir():
                if not alias_dir.is_dir():
                    continue
                for fp in alias_dir.iterdir():
                    if not (fp.is_file() and fp.suffix == ".md"):
                        continue
                    title = ""
                    try:
                        for line in fp.read_bytes().decode("utf-8", errors="replace").splitlines():
                            if line.startswith("# "):
                                title = line[2:].strip()
                                break
                    except OSError:
                        title = ""
                    rel = fp.relative_to(ctx.vault_dir).as_posix()
                    st = fp.stat()
                    reports.append({
                        "relpath": rel, "alias": alias_dir.name,
                        "date": fp.stem, "title": title,
                        "size": st.st_size, "mtime": int(st.st_mtime),
                    })
        reports.sort(key=lambda r: r["mtime"], reverse=True)
        return {"reports": reports}

    @app.get("/api/memory/reports/{relpath:path}")
    async def memory_report_detail(relpath: str) -> dict:
        """Read one report's markdown (the console detail face's content)."""
        rel = _guard_report_relpath(relpath)
        fp = ctx.vault_dir / rel
        if not fp.is_file():
            raise HTTPException(status_code=404, detail="report not found")
        try:
            content = fp.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            raise HTTPException(status_code=500, detail="failed to read report")
        return {"relpath": rel, "content": content}

    # ── relatedness console (v2b②, spec §6.4): the doc face — the
    #    console's two-block read surface (「你的链接」/「机器建议」) — and
    #    the human's one-click dismissal, the human-side entry of the
    #    ignored mechanical filter (D12). The ledger row is kept as
    #    telemetry (never deleted); the executor then refuses to land the
    #    pair in either direction (D13), and the read surfaces
    #    (live_edges / machine layer) drop it. ────────────────────────────

    @app.get("/api/memory/doc/{relpath:path}")
    async def memory_doc_related(relpath: str) -> dict:
        """The console doc face's read (spec §6.4): one doc's two-layer
        related view — the user's own links (graph edges extracted from
        the doc's content) first, the machine suggestions (live
        relatedness edges) after. Same predicates as the agent tool
        surface: D18 dead-endpoint filter + D20 drained-pair dedup, both
        inside ``graph_get_related_with_machine``. Pure read (index +
        ledger conns), no lock — the ledger domain's read discipline.
        404 = the doc is gone (the face renders its dead-doc state); the
        suggestions carry ``edge_id`` for the ignore button.
        """
        from ..vault.db.graph_sql import graph_get_related_with_machine, graph_shared_tags

        rel = _safe_rel_path(relpath)
        if rel is None:
            raise HTTPException(status_code=400, detail="invalid path")
        fp = ctx.vault_dir / rel
        if not fp.is_file():
            raise HTTPException(status_code=404, detail="document not found")
        rows = graph_get_related_with_machine(
            ctx.db_conn, ctx.ledger_conn, ctx.vault_dir, rel.as_posix())
        links = [r for r in rows if r["layer"] == "user"]
        # Tag-mediated rows carry the shared tag names (doc-face chips).
        # Privacy-safe by construction: graph_shared_tags is enrichment-only
        # — it annotates rows the BFS already privacy-filtered upstream
        # (privacy-dir docs never reach ``links``), never adds new rows.
        shared = graph_shared_tags(ctx.db_conn, rel.as_posix())
        for l in links:
            if l["type"] == "tag":
                l["tags"] = shared.get(l["path"], [])
        return {
            "path": rel.as_posix(),
            "links": links,
            "suggestions": [r for r in rows if r["layer"] == "machine"],
        }

    @app.post("/api/memory/relatedness/{edge_id}/ignore")
    async def memory_relatedness_ignore(edge_id: int) -> dict:
        """Mark one relatedness edge as ignored by the human.

        The row stays (provenance + telemetry); ``ignored = 1`` is the
        verdict. 404 when the id is unknown or the row is already
        ignored (the flag is one-way per row — re-proposing through the
        executor would land a fresh live row, which the human can then
        ignore again)."""
        from ..vault.db import relatedness as rel

        if not rel.mark_ignored_edge(ctx.ledger_conn, edge_id):
            raise HTTPException(
                status_code=404, detail="edge not found or already ignored")
        return {"edge_id": edge_id, "ignored": True}

    @app.get("/api/memory/status")
    async def memory_status() -> dict:
        """The 30-second scan target: proposal counts + review queue, the
        background-agent trigger state, and recall demand over 7/30 days."""
        from ..services import proposals
        from ..services import snapshots
        from ..vault.db import changes as changes_db
        from ..vault.db import notifications as notifications_db
        from ..vault.db import recall as recall_db
        from ..vault.db import trigger_state as trigger_state_db

        # proposals: by_status counts + the awaiting_review review queue.
        # DB records are the source (the proposal zone is retired — ledger-only).
        now = time.time()
        prop = proposals.status_summary(ctx.ledger_conn, now)

        # agents: read trigger_state directly; the config-derived caps
        # (armed_target = trigger.arm_count, runs_cap = budget_runs_per_day)
        # arrive via bg_targets (wired in main.py) and are looked up per
        # alias — aliases absent from the config keep null.
        today = datetime.now().strftime("%Y-%m-%d")
        agents = []
        rows = trigger_state_db.list_states(ctx.db_conn)
        # Run health per alias (the newest notifications row = the newest
        # finished run): last_status / last_status_ts / last_summary /
        # last_report_path + failed_7d (error-row count over 7d) — the
        # monitor page's failed-run face (bug b621b5b4: previously a failed
        # run was only a feed row, with no status/space on the monitor).
        latest_runs = {
            r["alias"]: r
            for r in notifications_db.latest_run_per_alias_rows(ctx.db_conn)
        }
        failed_7d = {
            r["alias"]: r["c"]
            for r in notifications_db.error_count_rows_by_alias(
                ctx.db_conn, time.time() - 7 * 86400)
        }
        for r in rows:
            runs_today = r["runs_count"] or 0 if r["runs_date"] == today else 0
            caps = (ctx.bg_targets or {}).get(r["agent"]) or {}
            lr = latest_runs.get(r["agent"])
            agents.append({
                "alias": r["agent"], "armed": r["armed"] or 0,
                "armed_target": caps.get("armed_target"),
                "last_run": r["last_run_ts"] or 0, "runs_today": runs_today,
                "runs_cap": caps.get("runs_cap"),
                "last_status": lr["status"] if lr else None,
                "last_status_ts": int(lr["ts"]) if lr else 0,
                "last_summary": (lr["summary"] or "")[:200] if lr else "",
                "last_report_path": (lr["report_path"] or "") if lr else "",
                "failed_7d": failed_7d.get(r["agent"], 0),
            })

        # recall: demand over 7d (failed) + 30d (top docs). Old DBs may lack
        # the recall tables → zeros + recall_error, never a 500.
        recall_out: dict = {}
        try:
            all_traffic = recall_db.doc_traffic(ctx.db_conn, time.time() - 30 * 86400)
            # by_source_7d: recall_queries rows per source over 7d (P0 L5:
            # the unified recall ledger records all three channels — web /
            # agent / mcp — so the poll face can tell them apart).
            by_source_7d = {
                r["source"] or "": r["c"]
                for r in recall_db.query_count_rows_by_source(
                    ctx.db_conn, time.time() - 7 * 86400)
            }
            recall_out = {
                "failed_7d": len(recall_db.failed_queries(ctx.db_conn, time.time() - 7 * 86400)),
                "docs_tracked": len(all_traffic),
                "top": [{"path": t["path"], "weighted": t["weighted"],
                         "last_hit": t["last_hit"]} for t in all_traffic[:5]],
                "by_source_7d": by_source_7d,
            }
        except Exception as e:
            recall_out = {
                "failed_7d": 0, "docs_tracked": 0, "top": [],
                "by_source_7d": {}, "recall_error": str(e),
            }

        # executor: the deterministic 30-minute loop is a framework role, not
        # an LLM agent — it has no trigger_state row. Its activity is the
        # change_log rows it ledgered (source='executor', batch_id = the
        # merged proposal's run_id): last_op_ts = newest such row (0 when it
        # never ran), ops_today = the local-day window (same date basis as
        # runs_today), last_batch = that row's run_id (null when unrecorded).
        midnight = datetime.now().replace(
            hour=0, minute=0, second=0, microsecond=0).timestamp()
        exec_row = changes_db.last_change_by_source(ctx.db_conn, "executor")
        exec_ops_today = changes_db.count_changes_by_source_since(
            ctx.db_conn, "executor", midnight)
        if exec_row is None:
            executor_out = {"last_op_ts": 0, "ops_today": 0, "last_batch": None}
        else:
            executor_out = {
                "last_op_ts": int(exec_row["ts"]),
                "ops_today": exec_ops_today,
                "last_batch": exec_row["batch_id"] or None,
            }

        return {"proposals": prop,
                "agents": agents, "executor": executor_out, "recall": recall_out,
                "snapshot": {"degraded": snapshots.degraded_count()}}
