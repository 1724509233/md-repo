"""Knowledge graph tables: entities/edges schema, queries, and referrer lookup.

Most functions are pure SQL (no disk I/O). The one exception is
``_find_referrers``, whose fallback path (when conn is None or the edges table
is empty) performs disk I/O via ``_iter_vault_md`` — a documented, accepted
db→fs dependency.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from ...core.privacy import is_privacy
from ..fs.vault_ops import _iter_vault_md


def init_graph(conn: sqlite3.Connection) -> None:
    """Create graph tables if they don't exist."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('doc', 'tag', 'concept')),
            path TEXT DEFAULT ''
        )
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_entities ON entities(name, type)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS edges (
            src_id INTEGER NOT NULL,
            dst_id INTEGER NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('wikilink', 'tag', 'related')),
            path TEXT DEFAULT '',
            PRIMARY KEY (src_id, dst_id, type)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_id)")
    conn.commit()


def graph_upsert_entity(conn: sqlite3.Connection, name: str, type: str, path: str = "") -> int:
    """Insert or get entity ID."""
    conn.execute(
        "INSERT OR IGNORE INTO entities (name, type, path) VALUES (?, ?, ?)",
        (name, type, path),
    )
    cursor = conn.execute("SELECT id FROM entities WHERE name = ? AND type = ?", (name, type))
    row = cursor.fetchone()
    return row[0] if row else 0


def graph_add_edge(conn: sqlite3.Connection, src_id: int, dst_id: int, type: str, path: str = "") -> None:
    """Add an edge if it doesn't exist."""
    conn.execute(
        "INSERT OR IGNORE INTO edges (src_id, dst_id, type, path) VALUES (?, ?, ?, ?)",
        (src_id, dst_id, type, path),
    )


def graph_delete_file(conn: sqlite3.Connection, path: str) -> None:
    """Remove all edges where this document is src or dst, and the entity itself."""
    cursor = conn.execute("SELECT id FROM entities WHERE name = ? AND type = 'doc'", (path,))
    row = cursor.fetchone()
    if row:
        doc_id = row[0]
        conn.execute("DELETE FROM edges WHERE src_id = ? OR dst_id = ?", (doc_id, doc_id))
        conn.execute("DELETE FROM entities WHERE id = ?", (doc_id,))
    conn.commit()


def graph_delete_edges_from(conn: sqlite3.Connection, src_id: int) -> None:
    """Clear one entity's OUTGOING edges (idempotent re-extraction: the
    extractor re-adds live edges after this). No commit — runs inside
    ``graph_extract_file``'s commit, and that whole path is reachable
    under _db_lock, so this stays lock-free (card 9)."""
    conn.execute("DELETE FROM edges WHERE src_id = ?", (src_id,))


def graph_clear(conn: sqlite3.Connection) -> None:
    """Wipe edges + entities (both full-rebuild order matters: edges before
    entities). No commit — ``graph_rebuild_all`` keeps its per-file commit
    cadence (真事务化 = separate behavior card, card 9 kept the sink
    equivalent). Lock-free: rebuild callers run outside _db_lock."""
    conn.execute("DELETE FROM edges")
    conn.execute("DELETE FROM entities")


def graph_get_backlinks(conn: sqlite3.Connection, path: str) -> list[dict]:
    """Get documents that link TO the given path."""
    cursor = conn.execute(
        """
        SELECT src.name, ed.type FROM edges ed
        JOIN entities src ON src.id = ed.src_id
        JOIN entities dst ON dst.id = ed.dst_id
        WHERE dst.name = ? AND src.type = 'doc'
        """,
        (path,),
    )
    return [{"path": row[0], "type": row[1]} for row in cursor.fetchall()]


def graph_docs_for_tags(conn: sqlite3.Connection, tags: list[str]) -> dict[str, int]:
    """Documents that have an edge to any of the given canonical tag names.

    ``tags`` must already be normalized with the ADR-0003 canonical form
    (``normalize_tag`` in fs/tags.py) — entity names are
    matched exactly. Returns ``{doc_path: number of matched tags}`` (a doc
    carrying two of the requested tags counts twice), or ``{}`` when no tags
    are given. Pure SQL over the graph tables (no disk I/O).
    """
    if not tags:
        return {}
    ph = ",".join("?" * len(tags))
    rows = conn.execute(
        f"""
        SELECT src.name, count(*) FROM edges ed
        JOIN entities src ON src.id = ed.src_id
        JOIN entities dst ON dst.id = ed.dst_id
        WHERE dst.name IN ({ph}) AND dst.type = 'tag' AND src.type = 'doc'
        GROUP BY src.name
        """,
        tags,
    ).fetchall()
    return {name: n for name, n in rows}


def graph_tags_for_docs(conn: sqlite3.Connection, paths: list[str]) -> dict[str, list[str]]:
    """Canonical tag names carried by each of the given doc paths
    (spec 2026-11-24 §2, the search tag-badge reverse lookup).

    doc→tag edges (src=doc, dst=tag — the mirror of
    :func:`graph_docs_for_tags`'s direction over the same tables). Returns
    ``{doc_path: [tag, ...]}`` with tags in ascending ``dst.name`` order
    (stable badge order for the UI); docs without tags are ABSENT from the
    dict (the caller defaults them to ``[]``). ``paths`` empty → ``{}``
    without touching SQL. The IN-list is placeholder-bound (path count ≤
    top_k_max(50), far below the variable limit). No sqlite3 guard here —
    the caller owns the degrade (same split as ``graph_docs_for_tags``).
    Pure SQL over edges/entities (no disk I/O).
    """
    if not paths:
        return {}
    ph = ",".join("?" * len(paths))
    rows = conn.execute(
        f"""
        SELECT src.name, dst.name FROM edges ed
        JOIN entities src ON src.id = ed.src_id
        JOIN entities dst ON dst.id = ed.dst_id
        WHERE src.type = 'doc' AND dst.type = 'tag'
          AND src.name IN ({ph})
        ORDER BY src.name, dst.name
        """,
        paths,
    ).fetchall()
    out: dict[str, list[str]] = {}
    for path, tag in rows:
        if not tag:
            continue  # 空串 tag 理论不存在（normalize_tag 产非空 canonical 名），归组防御
        out.setdefault(path, []).append(tag)
    return out


def graph_tag_counts(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    """All tags with their document counts, for the tag selector.

    Single SQL over edges/entities: ``count(DISTINCT src.name)`` is the
    doc_count (a doc holding the same tag twice counts once); ordered
    doc_count desc, then name asc (deterministic). A legacy vault without
    graph tables → ``[]`` (the route answers 200 with an empty list,
    not 500). Pure SQL (no disk I/O).
    """
    try:
        rows = conn.execute(
            """
            SELECT dst.name, count(DISTINCT src.name) AS doc_count FROM edges ed
            JOIN entities src ON src.id = ed.src_id
            JOIN entities dst ON dst.id = ed.dst_id
            WHERE dst.type = 'tag' AND src.type = 'doc'
            GROUP BY dst.name
            ORDER BY doc_count DESC, dst.name ASC
            """
        ).fetchall()
    except sqlite3.Error:
        return []
    return [(name, count) for name, count in rows]


# Relevance weights and via-type priority for tie-breaking (10-01 spec §3.3).
# A tag hop is the weakest signal; on a score tie we prefer the stronger
# relation type and the shorter (fewer-step) path.
_WEIGHT = {"wikilink": 0.8, "related": 0.7, "tag": 0.5}
_VIA_PRIORITY = {"wikilink": 0, "related": 1, "tag": 2}


def _better(cand: dict, cur: dict) -> bool:
    """True if path ``cand`` beats ``cur``: higher score, then fewer relations,
    then the stronger via-type (wikilink > related > tag)."""
    if cand["score"] != cur["score"]:
        return cand["score"] > cur["score"]
    if cand["relations"] != cur["relations"]:
        return cand["relations"] < cur["relations"]
    return _VIA_PRIORITY[cand["via"]] < _VIA_PRIORITY[cur["via"]]


def _record(best: dict, name: str, via: str, relations: int) -> None:
    """Record a path to ``name``; keep the best per the _better rule."""
    entry = {
        "score": _WEIGHT[via] * (0.8 ** (relations - 1)),
        "relations": relations,
        "via": via,
    }
    cur = best.get(name)
    if cur is None or _better(entry, cur):
        best[name] = entry


def graph_get_related(conn: sqlite3.Connection, path: str, hops: int = 1,
                      privacy_dirs: tuple[str, ...] = (),
                      direction: str | None = None) -> list[dict]:
    """Get related documents within N hops (capped at 3), with relevance scores.

    ``privacy_dirs`` (spec 2026-11-18 §2.3): privacy-hit neighbours are
    NEITHER recorded NOR pushed into the BFS frontier — a privacy middle
    node can never relay a result (indirect leak blocked); empty =
    untouched (§4-1).

    ``direction`` (user ruling 2026-12-23): narrows the doc↔doc expansion —
    ``"out"`` = only edges leaving a frontier doc, ``"in"`` = only edges
    arriving at it (the backlink side, ``graph_get_backlinks`` semantics with
    the same scoring/privacy mechanics); ``None`` (default) = both directions,
    byte-identical to the legacy query. The tag-hub expansion below is an
    OUTBOUND act of the frontier doc: it runs for None/"out" and is SKIPPED
    for "in" (a co-tagged doc does not reference the frontier doc). Scoring,
    privacy skip and frontier mechanics are unchanged — direction only
    narrows the edge set explored. An unknown value raises (the tool face
    validates before calling; the graph face never silently swallows).

    The BFS frontier holds ``(doc_name, depth)`` where depth is the doc-step
    level from the start doc (start = depth 0). Each hop expands a frontier
    doc at depth d over two relations, both yielding results at
    ``relations = d + 1``:
      * direct doc neighbours via doc↔doc edges (via = that edge type);
      * docs sharing a tag: each doc→tag edge of the frontier doc leads to a
        tag, and every other doc with an edge to that same tag is a result
        (via "tag"). The tag is an in-hop intermediary, so a doc→tag→doc
        chain is 1 step (relations 1 → score 0.5) and completes within a
        single hop — the tag is never carried into the next frontier.

    score = weight(via) * 0.8 ** (relations - 1). A direct doc neighbour is
    relations 1; a doc reached through a tag hub is relations 1; an A→X→B doc
    chain is relations 2. Every path-candidate to a doc is recorded and the
    max score is kept (see _better); each doc is expanded at most once so
    cycles terminate. Output is round(score, 2), one row per doc, sorted by
    score desc then path asc.
    """
    hops = min(hops, 3)
    if hops < 1:
        return []
    if direction is not None and direction not in ("in", "out"):
        raise ValueError(f"unknown direction: {direction!r}")

    # Edge set per direction (user ruling 2026-12-23): None = both directions
    # (the legacy UNION), "out" = src-side only, "in" = dst-side only. The
    # direction filter lives in the QUERY face (not a post-filter on mixed
    # rows): _record keeps one best entry per path and drops direction, so a
    # post-filter would lose the mutual-link case (A↔B must appear under both
    # in and out) — see tests/test_related_filters.py.
    if direction == "out":
        neighbor_sql = """
            SELECT dst.name, ed.type FROM edges ed
            JOIN entities src ON src.id = ed.src_id
            JOIN entities dst ON dst.id = ed.dst_id
            WHERE src.name = ? AND src.type = 'doc' AND dst.type = 'doc'
        """
    elif direction == "in":
        neighbor_sql = """
            SELECT src.name, ed.type FROM edges ed
            JOIN entities src ON src.id = ed.src_id
            JOIN entities dst ON dst.id = ed.dst_id
            WHERE dst.name = ? AND dst.type = 'doc' AND src.type = 'doc'
        """
    else:
        neighbor_sql = """
            SELECT dst.name, ed.type FROM edges ed
            JOIN entities src ON src.id = ed.src_id
            JOIN entities dst ON dst.id = ed.dst_id
            WHERE src.name = ? AND src.type = 'doc' AND dst.type = 'doc'
            UNION
            SELECT src.name, ed.type FROM edges ed
            JOIN entities src ON src.id = ed.src_id
            JOIN entities dst ON dst.id = ed.dst_id
            WHERE dst.name = ? AND dst.type = 'doc' AND src.type = 'doc'
        """

    best: dict[str, dict] = {}
    seen: set[str] = {path}
    frontier: list[tuple[str, int]] = [(path, 0)]

    for _ in range(hops):
        next_frontier: list[tuple[str, int]] = []

        for doc, depth in frontier:
            rel = depth + 1

            # Direct doc neighbours (doc→doc); direction narrows the UNION.
            rows = conn.execute(
                neighbor_sql,
                (doc, doc) if direction is None else (doc,),
            ).fetchall()
            for neighbor, etype in rows:
                if neighbor == path:
                    continue
                if is_privacy(privacy_dirs, neighbor):
                    continue  # 隐私邻居：不记录、不进前沿（§2.3）
                if neighbor not in seen:
                    seen.add(neighbor)
                    next_frontier.append((neighbor, depth + 1))
                _record(best, neighbor, etype, rel)

            # Docs sharing a tag: doc→tag of this doc, then every other doc
            # with an edge to one of those tags (via "tag"). Outbound act of
            # the frontier doc — skipped for direction="in" (a co-tagged doc
            # does not reference the frontier doc).
            tag_names = [] if direction == "in" else [
                r[0]
                for r in conn.execute(
                    """
                    SELECT dst.name FROM edges ed
                    JOIN entities src ON src.id = ed.src_id
                    JOIN entities dst ON dst.id = ed.dst_id
                    WHERE src.name = ? AND src.type = 'doc' AND dst.type = 'tag'
                    """,
                    (doc,),
                ).fetchall()
            ]
            if tag_names:
                ph = ",".join("?" * len(tag_names))
                hub_rows = conn.execute(
                    f"""
                    SELECT DISTINCT src.name FROM edges ed
                    JOIN entities src ON src.id = ed.src_id
                    JOIN entities dst ON dst.id = ed.dst_id
                    WHERE dst.name IN ({ph}) AND dst.type = 'tag' AND src.type = 'doc'
                    """,
                    tag_names,
                ).fetchall()
                for (neighbor,) in hub_rows:
                    if neighbor == path or neighbor == doc:
                        continue
                    if is_privacy(privacy_dirs, neighbor):
                        continue  # 隐私邻居：不记录、不进前沿（§2.3）
                    if neighbor not in seen:
                        seen.add(neighbor)
                        next_frontier.append((neighbor, depth + 1))
                    _record(best, neighbor, "tag", rel)

        frontier = next_frontier
        if not frontier:
            break

    return [
        {"path": name, "type": entry["via"], "score": round(entry["score"], 2)}
        for name, entry in sorted(
            best.items(), key=lambda kv: (-round(kv[1]["score"], 2), kv[0])
        )
    ]


def graph_shared_tags(conn: sqlite3.Connection, path: str) -> dict[str, list[str]]:
    """Tag names shared between ``path`` and each co-tagged doc.

    Returns ``{related_doc_path: [tag_name, ...]}`` (tag names sorted asc —
    stable chip order); the start doc is never a key. Same entity-name口径
    as :func:`graph_get_related`'s BFS (exact ``entities.name`` match on the
    doc path, tag edges doc→tag). Pure SQL over edges/entities (no disk I/O);
    a legacy vault without graph tables is not special-cased here — the
    caller has already run the BFS on the same tables.

    PRIVACY CONTRACT (spec 2026-11-18 §2.3): this helper is ENRICHMENT-ONLY —
    it never surfaces new paths. The caller (the doc-face route) applies it
    to link rows that already survived the BFS privacy skip, so a privacy-dir
    doc can neither gain a row nor have its tag names revealed here.
    """
    rows = conn.execute(
        """
        SELECT other.name, tag.name FROM edges e1
        JOIN entities src ON src.id = e1.src_id AND src.type = 'doc' AND src.name = ?
        JOIN entities tag ON tag.id = e1.dst_id AND tag.type = 'tag' AND e1.type = 'tag'
        JOIN edges e2 ON e2.dst_id = tag.id AND e2.type = 'tag'
        JOIN entities other ON other.id = e2.src_id AND other.type = 'doc'
        WHERE other.name != src.name
        ORDER BY other.name ASC, tag.name ASC
        """,
        (path,),
    ).fetchall()
    out: dict[str, list[str]] = {}
    for doc, tag in rows:
        # edges PK + entities (name,type) UNIQUE keep (doc, tag) single —
        # the guard below is belt-and-braces for the aggregation contract.
        tags = out.setdefault(doc, [])
        if tag not in tags:
            tags.append(tag)
    return out


def graph_get_related_with_machine(
    conn: sqlite3.Connection,
    ledger_conn: sqlite3.Connection | None,
    vault_dir: Path,
    path: str,
    hops: int = 1,
    privacy_dirs: tuple[str, ...] = (),
    direction: str | None = None,
    types: frozenset[str] | None = None,
) -> list[dict]:
    """Two-layer related-docs output (v2b②, spec §6 — 裁决 D16).

    Layer 1 (user): :func:`graph_get_related` unchanged — the wikilink /
    tag / frontmatter edges extracted from the user's own content.
    Layer 2 (machine): the agent's discovery ledger (``relatedness``,
    ledger.db) — live edges where ``path`` is an endpoint, marked
    ``via relatedness``.

    ``direction`` / ``types`` (user ruling 2026-12-23 — tool-face display
    filters; the console doc face passes neither, output byte-identical):
    ``direction`` narrows the user layer's edge expansion (see
    :func:`graph_get_related`); the machine layer is UNORDERED pairs —
    direction does not apply to it and its rows are ALWAYS returned.
    ``types`` (a validated non-empty set upstream) post-filters the combined
    rows by their ``type`` field — ``"relatedness"`` selects the machine
    layer, the user types (wikilink/tag/related) select the user layer.
    D20 dedup runs against the FULL user layer BEFORE the types filter
    (adoption into content is a fact independent of display filters — a
    drained suggestion stays drained even when its user-layer row is
    filtered out of view). Both default None = byte-identical legacy output.

    Machine-layer rules:

    - D20 read-time dedup: a machine suggestion is excluded when the
      UNORDERED pair {path, other} already exists in the user layer —
      the user adopted the relation into content (drained from the
      suggestion layer); zero writes, zero schema, the relatedness row
      stays live (provenance). Deleting the content link revives the
      suggestion (the pair leaves the user layer).
    - D18 dead-endpoint filter: ``live_edges`` keeps only edges whose
      both endpoints exist on disk.
    - invariant 6 (derived demotion): derived targets sort LAST within
      the machine layer — layer order IS the demotion (the whole machine
      layer sits after the user layer).

    ``ledger_conn`` may be None (no ledger registered) → the machine
    layer is empty (user layer byte-identical to the legacy output).
    ``privacy_dirs`` (spec 2026-11-18 §2.3): both layers filtered — the
    user layer via the BFS skip in :func:`graph_get_related`, the machine
    layer here (privacy-endpoint suggestions are never surfaced); empty
    = byte-identical (§4-1).
    User rows carry ``layer="user"``; machine rows carry
    ``layer="machine"``, ``type="relatedness"``, the edge ``basis``,
    the edge ``edge_id`` (the console doc face's ignore button, spec
    §6.4) and a 0.0 score (the machine layer has no relevance score —
    its order is the demotion order).
    """
    # D20 dedup pairs come from the FULL user layer (direction=None): adoption
    # into content is a fact independent of the display direction filter — a
    # drained suggestion stays drained even when its user-layer row sits
    # outside the requested direction (else the machine layer would surface a
    # "not yet in the document" row for a pair the content already carries).
    # direction=None reuses this single BFS for display (zero overhead,
    # byte-identical to the legacy call).
    user_full = graph_get_related(conn, path, hops=hops, privacy_dirs=privacy_dirs)
    user_pairs = {frozenset((path, r["path"])) for r in user_full}
    user = user_full if direction is None else graph_get_related(
        conn, path, hops=hops, privacy_dirs=privacy_dirs, direction=direction)

    machine: list[dict] = []
    if ledger_conn is not None:
        from .relatedness_rank import is_derived, live_edges

        for e in live_edges(ledger_conn, vault_dir, path=path):
            other = e["target"] if e["source"] == path else e["source"]
            if is_privacy(privacy_dirs, other):
                continue  # machine 层隐私端点剔除（§2.3 双层过滤）
            if frozenset((path, other)) in user_pairs:
                continue  # D20: adopted into content — drained
            machine.append({
                "path": other,
                "type": "relatedness",
                "score": 0.0,
                "basis": e["basis"],
                "edge_id": e["id"],
                "layer": "machine",
                "_derived": is_derived(vault_dir, other),
            })
        # invariant 6: derived targets last within the machine layer
        # (stable sort keeps the DB order — generated_at/insertion —
        # among equals).
        machine.sort(key=lambda r: r["_derived"])

    out = [
        {"path": r["path"], "type": r["type"], "score": r["score"], "layer": "user"}
        for r in user
    ]
    for r in machine:
        r.pop("_derived", None)
        out.append(r)
    if types:
        # Post-filter on the combined rows (row data already carries type);
        # runs AFTER D20 dedup (see above) — empty set never reaches here
        # (the tool faces error on garbage and normalize "" → None).
        out = [r for r in out if r["type"] in types]
    return out


def _find_referrers(conn: sqlite3.Connection | None, vault_dir: Path, target_path: str) -> list[str]:
    """Find all src paths that have a wikilink edge to target_path.

    Resolution: builds candidate names (full path, without .md, short-name
    via rglob) then queries edges for matching dst entities.

    Falls back to full-vault scan if conn is None or the edges table is empty.

    Note: fallback path (when conn is None or edges table is empty) performs disk I/O via _iter_vault_md.
    """
    # Fallback: full scan (no db, or graph not yet built)
    if conn is None:
        return [
            f.relative_to(vault_dir).as_posix()
            for f in _iter_vault_md(vault_dir)
        ]

    edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
    if edge_count == 0:
        return [
            f.relative_to(vault_dir).as_posix()
            for f in _iter_vault_md(vault_dir)
        ]

    # Build candidate names for the target
    candidates: set[str] = set()
    if target_path.endswith(".md"):
        candidates.add(target_path)
        candidates.add(target_path[:-3])  # without .md
    else:
        candidates.add(target_path + ".md")
        candidates.add(target_path)

    # Short-name resolution: rglob by filename or stem, if unique
    # (.trash/ copies are not live files — P4-4)
    tp = Path(target_path)
    for name in {tp.name, tp.stem + ".md"}:
        matches = [
            f for f in vault_dir.rglob(name)
            if ".sync" not in f.parts and ".obsidian" not in f.parts
            and ".trash" not in f.parts and f.is_file()
        ]
        if len(matches) == 1:
            candidates.add(matches[0].relative_to(vault_dir).as_posix())

    # Query edges for src paths that link to any candidate
    placeholders = ",".join("?" * len(candidates))
    rows = conn.execute(
        f"""
        SELECT DISTINCT src.name FROM edges ed
        JOIN entities dst ON dst.id = ed.dst_id
        JOIN entities src ON src.id = ed.src_id
        WHERE dst.name IN ({placeholders}) AND dst.type = 'doc'
        """,
        list(candidates),
    ).fetchall()

    return [row[0] for row in rows]


def batched_edge_referrers(conn: sqlite3.Connection,
                           candidate_names: list[str],
                           ) -> tuple[int, list[tuple[str, str]]]:
    """Batched form of ``_find_referrers``' edges JOIN (confirm-lag,
    adjudication 2026-12-26).

    ``_find_referrers`` resolves ONE target's referrers per call — the GC
    expiry boundary ran it per expired delete path (each miss then fell
    through to a full-vault content scan). The batch cleanup in
    services/snapshots collects every target's candidate names first and
    asks once: same JOIN, same ``dst.type = 'doc'`` filter, chunked IN
    queries (param-limit safe).

    Returns ``(edge_count, pairs)`` — ``pairs`` are ``(dst_name, src_name)``
    rows the caller groups back to targets via its own candidate→target
    map. ``edge_count == 0`` mirrors ``_find_referrers``' empty-graph
    signal (its caller falls back to the all-md-files source set).
    """
    edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
    pairs: list[tuple[str, str]] = []
    names = sorted(set(candidate_names))
    for i in range(0, len(names), 500):
        chunk = names[i:i + 500]
        ph = ",".join("?" * len(chunk))
        rows = conn.execute(
            "SELECT DISTINCT dst.name, src.name FROM edges ed"
            " JOIN entities dst ON dst.id = ed.dst_id"
            " JOIN entities src ON src.id = ed.src_id"
            " WHERE dst.name IN (" + ph + ") AND dst.type = 'doc'",
            chunk,
        ).fetchall()
        pairs.extend((r[0], r[1]) for r in rows)
    return edge_count, pairs
