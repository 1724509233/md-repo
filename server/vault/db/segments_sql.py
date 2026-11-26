"""Segments table: schema init and FTS5 search (pure SQL, no disk I/O)."""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from itertools import product

from ...core.privacy import privacy_clause
from .fts_query import and_expr, exclude_code, group, near_expr, or_expr, phrase, prefix

#: near 档成员组合封顶（spec 2026-11-25 §5.2：FTS5 NEAR 参数只能是短语，
#: 组内 OR 只能在顶层以 NEAR 组合笛卡尔积展开——积过大即降回 heads）。
_NEAR_COMBO_CAP = 32


def init_segments(conn: sqlite3.Connection) -> None:
    """Create the segments table and FTS5 virtual table if they don't exist."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS segments(
            id INTEGER PRIMARY KEY,
            path TEXT NOT NULL,
            mtime REAL,
            seg_index INTEGER,
            heading_path TEXT,
            kind TEXT,
            content TEXT,
            body TEXT,
            meta TEXT,
            code TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_segments_path ON segments(path)")
    # 搜索域元数据（spec 2026-11-25 §3.3）：tokenizer_version 代际标记等。
    # 住在 index.db（可重建缓存）——内容随全库重建天然可再生产，非权威数据。
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS search_meta(
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
            body, meta, code,
            content='segments', content_rowid='id'
        )
        """
    )
    # Triggers on the content table keep segments_fts in sync incrementally,
    # transactionally, per row (FTS5 external-content pattern). Triggers must
    # live on `segments` — they cannot be created on virtual tables.
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS segments_fts_ai AFTER INSERT ON segments BEGIN
          INSERT INTO segments_fts(rowid, body, meta, code)
          VALUES (new.id, new.body, new.meta, new.code);
        END;
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS segments_fts_ad AFTER DELETE ON segments BEGIN
          INSERT INTO segments_fts(segments_fts, rowid, body, meta, code)
          VALUES ('delete', old.id, old.body, old.meta, old.code);
        END;
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS segments_fts_au AFTER UPDATE ON segments BEGIN
          INSERT INTO segments_fts(segments_fts, rowid, body, meta, code)
          VALUES ('delete', old.id, old.body, old.meta, old.code);
          INSERT INTO segments_fts(rowid, body, meta, code)
          VALUES (new.id, new.body, new.meta, new.code);
        END;
        """
    )
    conn.commit()


# Recall tiers (spec §3): token selection × combination operator × scope.
RECALL_TIERS = ("strict", "near", "relaxed", "fuzzy")

# NEAR distance for the `near` tier (spec D6: start at 5, A/B tunable).
NEAR_DISTANCE = 5

# Row budget for the `fuzzy` tier (spec R5: top_k*10, capped at 200).
_FUZZY_ROW_BUDGET_CAP = 200

# Pure ASCII word (lowercased): eligible for `*` prefix matching in fuzzy.
_ASCII_WORD_RE = re.compile(r"^[a-z0-9_]+$")


# ── write face (card 9 sink; callers may hold _db_lock — these are LOCK-FREE,
#    same discipline as log_change/upsert_file: never re-take the lock) ──────


def get_search_meta(conn: sqlite3.Connection, key: str) -> str | None:
    """Read one ``search_meta`` row (None when absent). No commit (read)."""
    row = conn.execute("SELECT value FROM search_meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_search_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Upsert one ``search_meta`` row. No commit: the CALLER owns commit
    ordering — spec §3.3 pins the tokenizer_version write to happen only
    AFTER ``rebuild_segments_all`` committed (crash-window direction is
    unique: fresh data + stale meta converges on next start)."""
    conn.execute(
        "INSERT INTO search_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def segments_insert(conn: sqlite3.Connection, rows: list[tuple]) -> None:
    """Bulk-insert segment rows (the 9-column shape of the ``segments``
    table; the caller produces the tokenized tuples — fs owns tokenizing,
    db owns the write). FTS stays row-consistent via the segments_fts_*
    triggers. No commit: callers batch (``index_segments`` commits per
    file; ``segments_replace_all`` owns its transaction)."""
    conn.executemany(
        "INSERT INTO segments (path, mtime, seg_index, heading_path, kind, content, body, meta, code) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


def segments_delete_path(conn: sqlite3.Connection, path: str) -> None:
    """Remove all segments for one path (FTS rows follow via the
    segments_fts_ad trigger). No commit — see :func:`segments_insert`."""
    conn.execute("DELETE FROM segments WHERE path = ?", (path,))


def segments_replace_all(conn: sqlite3.Connection, per_file_rows) -> int:
    """Full replace of the ``segments`` table in ONE explicit transaction
    (card 9 sink of the orchestrator's hand-rolled BEGIN/COMMIT/ROLLBACK —
    behavior-equivalent, lock-free: rebuild callers run outside _db_lock).

    ``per_file_rows`` yields ``(path, rows)`` pairs; ``rows=None`` skips a
    file that vanished mid-scan (uncounted). Disk I/O inside the generator
    interleaves with the transaction exactly like the old orchestrator
    loop. Returns the number of files whose rows were written."""
    count = 0
    try:
        conn.execute("BEGIN")
        conn.execute("DELETE FROM segments")
        for _path, rows in per_file_rows:
            if rows is None:
                continue
            segments_insert(conn, rows)
            count += 1
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return count


def rebuild_fts(conn: sqlite3.Connection) -> None:
    """Rebuild the segments FTS index from the segments table (commit
    cohesive, card 9 sink of indexer._rebuild_fts)."""
    conn.execute("INSERT INTO segments_fts(segments_fts) VALUES('rebuild')")
    conn.commit()


def fts_docsize_count(conn: sqlite3.Connection) -> int:
    """Row count of the ``segments_fts_docsize`` shadow table.

    Note: ``count(*) FROM segments_fts`` CANNOT detect FTS desync — on an
    external-content FTS5 table it scans the content table (segments), so
    it always equals the segments count. The docsize shadow table holds
    one row per indexed entry, so its count reflects the actual FTS index
    state (AGENTS.md gotcha, text moved here with the sink)."""
    return conn.execute("SELECT count(*) FROM segments_fts_docsize").fetchone()[0]


def _is_cjk_char(t: str) -> bool:
    """True if t is a single CJK unified ideograph (U+4E00–U+9FFF)."""
    return len(t) == 1 and "\u4e00" <= t <= "\u9fff"


def _query_tokens(query: str, keep_single_cjk: bool = False) -> list[str]:
    """Tokenize a raw query via the shared ``tokenize_normalized``.

    Delegates to the index-side single implementation point
    (``fs.segmenter.tokenize_normalized``, spec 2026-11-25 §3.1) — the
    query/index mirror is now true by construction (same jieba mode, same
    ASCII decomposition, same stopword list, same lowercasing, no dedup).
    ``keep_single_cjk`` retains single-char CJK tokens (fuzzy tier, spec
    R4). Empty query → ``[]``.
    """
    from ..fs.segmenter import tokenize_normalized

    return tokenize_normalized(query, keep_single_cjk=keep_single_cjk)


def _select_t2(tokens: list[str]) -> list[str]:
    """T2 (strict): drop tokens that are true substrings of another token.

    ``搜索引擎`` → [搜索引擎]; ``分层召回`` → [分层, 召回] (no token contains
    another, so it degrades to subword AND — never worse than T1).
    """
    return [t for t in tokens if not any(t != o and t in o for o in tokens)]


def _select_t3(tokens: list[str]) -> list[str]:
    """T3 (near/relaxed): drop the redundant full word(s), keep the subwords.

    A "full word" is a token that strictly contains another token — that is
    exactly the redundancy ``cut_for_search`` adds for dictionary words.
    ``搜索引擎`` → [搜索, 索引, 引擎]; ``分层召回`` → [分层, 召回] (no full
    word existed — the query was not a dictionary word — so all tokens are
    kept); ``YARA pattern`` → [yara, pattern] (independent keywords, neither
    contains the other — nothing is dropped). The dual of T2.

    B2 守卫（spec 2026-11-25 §5.3-1）：纯 ASCII 全形当且仅当真子串幸存数
    ≥2 才可被消——部件唯一时全形保留（``ios``/``os`` ⇒ ios 留），否则近档
    退化成裸片段查询（``os`` 搜遍全库的精度塌方形态）。
    """
    def keep(t: str) -> bool:
        contained = {o for o in tokens if o != t and o in t}
        if not contained:
            return True
        return t.isascii() and len(contained) < 2

    rest = [t for t in tokens if keep(t)]
    return rest if rest else list(tokens)


def _query_tokens_pairs(query: str, keep_single_cjk: bool = False
                        ) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """:func:`_query_tokens` plus the 分解血缘 pairs（spec §5.3-2 的 I3 依据）。

    lower 之后 ``swiftui`` 无法自证来自 ``SwiftUI``——血缘必须在分词时显式
    记录；裸子串判定（``ui`` ⊂ ``swiftui``）会把无关包含误当血缘并错族。
    """
    from ..fs.segmenter import tokenize_pairs

    return tokenize_pairs(query, keep_single_cjk=keep_single_cjk)


def expand_groups(selected: list[str], pairs: list[tuple[str, list[str]]],
                  families: tuple[frozenset[str], ...]) -> list[list[str]]:
    """Expand each selected token into a family OR-group (spec §5.1/§5.3-2).

    ``[head] + sorted(members)``；成员 = 命中 head 的族 ∪ 血缘并族——head 是
    某全形的幸存部件（``pairs`` 证明）时，全形所属族一并并入（**每个**部件组
    都并，spec §5.3-2 字面；表内全小写成员 ``swiftui`` 对带大小写查询
    ``SwiftUI`` 在 T3 档也能触发；否则档位决定别名生效且零表象）。
    ``families=()`` ⇒ 每组单成员（§5.5 字节等价前提）。

    （对计划接口 ``preselection`` 的实现期修正：以分词血缘替代子串溯源，
    理由见 :func:`_query_tokens_pairs` 文档。）
    """
    if not families:
        return [[t] for t in selected]
    term_fams: dict[str, set[str]] = {}
    for fam in families:
        for m in fam:
            term_fams.setdefault(m, set()).update(fam)
    groups: list[list[str]] = []
    for t in selected:
        members = set(term_fams.get(t, ()))
        for full, parts in pairs:
            if t in parts:
                members.update(term_fams.get(full, ()))
        members.discard(t)
        groups.append([t] + sorted(members))
    return groups


def query_token_groups(query: str, tier: str, *,
                       fuzzy_keep_single_cjk: bool = True,
                       families: tuple[frozenset[str], ...] = ()) -> list[list[str]]:
    """``query_tokens`` 的分组双生面：档位选词（口径逐字同）后过族展开。"""
    if tier not in RECALL_TIERS:
        raise ValueError(f"unknown recall tier: {tier!r} (expected one of {', '.join(RECALL_TIERS)})")
    if tier == "fuzzy":
        tokens, pairs = _query_tokens_pairs(query, keep_single_cjk=fuzzy_keep_single_cjk)
        selected = _select_t3(tokens)
    else:
        tokens, pairs = _query_tokens_pairs(query)
        selected = _select_t2(tokens) if tier == "strict" else _select_t3(tokens)
    return expand_groups(selected, pairs, families)


def query_tokens(query: str, tier: str, *, fuzzy_keep_single_cjk: bool = True,
                 families: tuple[frozenset[str], ...] = ()) -> list[str]:
    """The token list ``segments_search`` actually selects for ``query`` at ``tier``.

    Shared extraction of the query → jieba 分词 → 档位 → 选中词元 sequence from
    the :func:`segments_search` body (spec 2026-11-24-search-highlight-unification
    §2 — 防口径漂移: the ``/api/ai/search`` route mounts its response-level
    ``tokens`` key through THIS function, so no second tokenization rule set can
    drift into the route layer). Pure refactor — the returned lists are
    byte-identical to what the old inline body computed (the 档位/召回 pin family
    in tests/test_recall_tiers.py is its regression net):

    - ``strict``        → ``_select_t2(_query_tokens(query))`` (T2)
    - ``near``/``relaxed`` → ``_select_t3(_query_tokens(query))`` (T3)
    - ``fuzzy``         → ``_select_t3(_query_tokens(query, keep_single_cjk=True))``
      (T4 = T3 + 单字 CJK 保留, spec R4 — char* prefixing works around the
      index side dropping single chars). ``fuzzy_keep_single_cjk=False`` drops
      the retention (fuzzy then equals the near/relaxed token set); it exists
      for callers that want highlight tokens without single-char noise —
      :func:`segments_search` itself always takes the default (True).

    Tokens are lower-case canonical; stopword / single-char filtering and no
    dedup all mirror :func:`_query_tokens` verbatim (empty query → ``[]``).
    Raises ``ValueError`` for an unknown ``tier`` (same discipline as
    :func:`segments_search`).

    ``families``（spec 2026-11-25 §5.1a，唯一新增维度）：非空时 tokens 键 =
    各组 head 原序（**含重复**，与旧口径一致）+ 新增成员按组序去重追加。
    ``families=()`` ⇒ 逐字节等于无词表现状（§5.5 承重不变式的 tokens 半边）。
    """
    groups = query_token_groups(query, tier,
                                fuzzy_keep_single_cjk=fuzzy_keep_single_cjk,
                                families=families)
    out = [g[0] for g in groups]
    seen = set(out)
    for g in groups:
        for m in g[1:]:
            if m not in seen:
                seen.add(m)
                out.append(m)
    return out


def _fuzzy_part(t: str) -> str:
    """Fuzzy token shape (spec §3.4): prefix for ASCII words and single CJK
    chars, exact quoted phrase otherwise."""
    if _ASCII_WORD_RE.match(t) or _is_cjk_char(t):
        return prefix(t)
    return phrase(t)


# v2b② tie-break (spec §6.2 / D11): FTS scores within this absolute
# epsilon are treated as equal; the relatedness boost breaks the tie.
# Tie-break is NOT a weight change — it only reorders exact (epsilon)
# ties, never distorts the bm25 order.
_TIE_EPSILON = 1e-6


def _rank_boost(conn: sqlite3.Connection, paths: list[str]) -> dict[str, float]:
    """v2b② tie-break input: the relatedness boost for the candidate
    paths. The ledger conn is the module handle pair (lazy, same pattern
    as the agent tools); unregistered or a ledger error → ``{}`` = no
    tie-break, the legacy order stands (the boost never breaks a search).
    """
    if not paths:
        return {}
    from .conn import get_ledger_conn
    from .relatedness_rank import relatedness_boost

    ledger_conn = get_ledger_conn()
    if ledger_conn is None:
        return {}
    try:
        return relatedness_boost(ledger_conn, paths)
    except sqlite3.Error:
        return {}


def _tie_sort(items: list[tuple[str, float]], boost: dict[str, float]) -> list[tuple[str, float]]:
    """Sort (path, score) pairs by score desc; scores within
    ``_TIE_EPSILON`` of the group top form a tie group, ordered inside
    the group by relatedness boost desc, then path asc (deterministic).
    """
    items = sorted(items, key=lambda x: (-x[1], x[0]))
    out: list[tuple[str, float]] = []
    i, n = 0, len(items)
    while i < n:
        j = i
        top = items[i][1]
        while j + 1 < n and top - items[j + 1][1] <= _TIE_EPSILON:
            j += 1
        group = items[i:j + 1]
        group.sort(key=lambda x: (-boost.get(x[0], 0.0), x[0]))
        out.extend(group)
        i = j + 1
    return out


def _group_rows(rows, expand: bool, top_k: int,
                boost: dict[str, float] | None = None) -> list[dict]:
    """Group raw FTS rows into the standard result shape.

    Returns top_k files, each with up to 3 segments sorted by score desc;
    file score is the best segment score.

    ``boost`` (v2b②, fuzzy tier only): relatedness tie-break — file
    scores within epsilon reorder by boost desc. ``None`` (or an all-zero
    boost) keeps the legacy stable sort byte-identical (strict/near tiers
    never pass it — their bm25 single-MATCH order is FTS built-in).
    """
    files: dict[str, list[dict]] = defaultdict(list)
    for path, heading_path, kind, content, score in rows:
        files[path].append({
            "heading_path": heading_path,
            "kind": kind,
            "content": content if expand else None,
            "score": -score,
        })

    if boost is not None and any(v > 0 for v in boost.values()):
        items = [(p, max(s["score"] for s in segs)) for p, segs in files.items()]
        sorted_files = [(p, files[p]) for p, _s in _tie_sort(items, boost)]
    else:
        sorted_files = sorted(files.items(), key=lambda x: max(s["score"] for s in x[1]), reverse=True)
    results = []
    for path, segs in sorted_files[:top_k]:
        segs.sort(key=lambda s: s["score"], reverse=True)
        results.append({
            "path": path,
            "score": max(s["score"] for s in segs),
            "segments": segs[:3],
        })
    return results


def _search_single_match(conn: sqlite3.Connection, fts_expr: str, top_k: int, expand: bool, limit: int,
                         paths: list[str] | None = None,
                         tie_break: bool = False,
                         privacy_dirs: tuple[str, ...] = ()) -> list[dict]:
    """Run one segment-level (S1) MATCH query and group the rows.

    ``paths`` (optional) constrains the match to the given document paths
    via an ``AND s.path IN (...)`` clause — a hard SQL filter, not a
    post-filter (post-filtering would let the ``LIMIT``/top_k truncation
    squeeze in-set docs out of the result window).

    ``privacy_dirs`` (spec 2026-11-18 §2.3): a hard ``NOT (…LIKE… WHERE``
    filter on s.path (same truncation argument as ``paths``); empty = no
    clause at all (byte-identical SQL, §4-1).

    ``tie_break`` (v2b②, fuzzy tier only): the Python-side grouping sort
    breaks epsilon ties by relatedness boost (the ledger conn via the
    module handle; unregistered → legacy order). strict/near never pass
    it — their order is the FTS built-in bm25 single-MATCH sort.
    """
    where = "WHERE segments_fts MATCH ?"
    params: list = [fts_expr]
    if paths is not None:
        where += f" AND s.path IN ({','.join('?' * len(paths))})"
        params.extend(paths)
    clause, clause_params = privacy_clause(privacy_dirs, "s.path")
    if clause:
        where += f" AND {clause}"
        params.extend(clause_params)
    cursor = conn.execute(
        f"""SELECT s.path, s.heading_path, s.kind, s.content,
                   bm25(segments_fts, 1.0, 0.4, 0.1) as score
            FROM segments_fts f
            JOIN segments s ON s.id = f.rowid
            {where}
            ORDER BY score LIMIT ?""",
        (*params, limit),
    )
    rows = cursor.fetchall()
    boost = _rank_boost(conn, [r[0] for r in rows]) if tie_break else None
    return _group_rows(rows, expand, top_k, boost=boost)


def segments_search(
    conn: sqlite3.Connection,
    query: str,
    top_k: int = 5,
    expand: bool = True,
    recall: str = "strict",
    include_code: bool = False,
    paths: list[str] | None = None,
    privacy_dirs: tuple[str, ...] = (),
    families: tuple[frozenset[str], ...] = (),
) -> list[dict]:
    """Tiered FTS5 search over segments (spec: 2026-10-15-tiered-recall-design).

    ``query`` is the RAW query string; tokenization (jieba cut_for_search +
    stopword filter) happens here, per tier, through the shared
    :func:`query_tokens` (spec 2026-11-24 §2 — the route layer reads the very
    same selection for its response ``tokens`` key; 行为重构, 逐字等价):

    - ``strict``  (T2 × AND × segment-level, all columns): longest-word
      quoted phrases ANDed in a single MATCH. The legacy AND→OR zero-result
      fallback is gone (spec R2 — replaced by the explicit tiers).
    - ``near``    (T3 × NEAR(…, 5) × segment-level): subwords within a 5-token
      gap in one segment. Single-token queries degrade to strict semantics
      (NEAR needs ≥2 phrases).
    - ``relaxed`` (T3 × AND × document-level): one MATCH per token, intersected
      on path. score = Σ best(-bm25) × coverage, where coverage is the
      fraction of query tokens co-occurring in the path's densest segment.
      Code column excluded by default (``include_code`` re-enables it).
    - ``fuzzy``   (T4 × OR × document-level): single OR query with prefix
      shapes (ASCII word* / CJK char*), code column excluded by default.

    ``paths`` (optional) constrains the match to the given document paths —
    every tier applies the same ``s.path IN (...)`` SQL clause (spec
    2026-11-13-tag-fts-fusion-rerank: the tag-set filter). ``paths=None``
    leaves the query untouched; an empty list means "no docs allowed" and
    returns ``[]`` without touching the index. (A tag set with >999 paths
    would exceed SQLite's default variable limit — not applicable at the
    current vault scale; batch or use a temp table if it ever does.)

    ``privacy_dirs`` (spec 2026-11-18 §2.3): privacy-scoped first-segment
    dirs excluded by a hard SQL clause on every tier (same truncation
    rationale as ``paths``); empty = untouched query (§4-1 byte-equivalence).

    ``families`` (spec 2026-11-25 §5): 别名族（``fs.aliases.load_alias_families``
    产出）——每个选中词元展开为组内 OR（strict AND 骨架/near 组合 cap 32/
    relaxed 组覆盖/fuzzy 成员前缀），档位算子契约全部不动；``()`` ⇒ 四档
    表达式逐字节等于无词表现状（§5.5 承重不变式的表达式半边）。

    Returns list of {"path": str, "score": float,
    "segments": [{"heading_path", "kind", "content", "score"}]}, top_k files,
    3 segments each. Raises ValueError for an unknown ``recall`` tier.
    """
    if recall not in RECALL_TIERS:
        raise ValueError(f"unknown recall tier: {recall!r} (expected one of {', '.join(RECALL_TIERS)})")
    if paths is not None and not paths:
        return []

    # 「query→档位→选中词元（+别名族展开）」共享序列 (query_token_groups，
    # spec 2026-11-24 §2 + 2026-11-25 §5.1): fuzzy = T4 (单字 CJK 保留, char*
    # prefixing below), strict = T2, near/relaxed = T3 — empty selection
    # short-circuits exactly where the old inline body did. families=() ⇒
    # 每组单成员，四档表达式逐字节回到现状（§5.5）。
    groups = query_token_groups(query, recall, families=families)
    if not groups:
        return []

    if recall == "strict":
        expr = and_expr([group([phrase(m) for m in g]) for g in groups])
        return _search_single_match(conn, expr, top_k, expand, top_k * 3, paths,
                                    privacy_dirs=privacy_dirs)

    if recall == "near":
        if len(groups) == 1:
            # NEAR needs ≥2 phrases; a single group degrades to strict group
            # semantics (spec §5.2/S4: 成员顶层 OR，单成员裸 phrase)。
            expr = group([phrase(m) for m in groups[0]])
        else:
            # 扇出封界（S1 家族）：**乘法先判再物化**——词表合法上限
            # （10 成员 × 7 head）的全积是 10⁷ 元组，先物化即 DoS 面。
            total = 1
            for g in groups:
                total *= len(g)
            if total > _NEAR_COMBO_CAP:
                combos = [tuple(g[0] for g in groups)]  # 降回 heads = 无展开表达式
            else:
                combos = list(product(*groups))
            # 成员裸渲染（与 main 的 near 档逐字节同形态，§5.5；成员与选中
            # token 同一归一词汇表，裸形安全域一致）
            expr = or_expr([near_expr(list(combo), NEAR_DISTANCE)
                            for combo in combos])
        return _search_single_match(conn, expr, top_k, expand, top_k * 3, paths,
                                    privacy_dirs=privacy_dirs)

    if recall == "relaxed":
        # Document-level AND (C5): one MATCH per GROUP, intersect on path.
        # A path hits iff every group has ≥1 member row in it (别名族成员互为
        # 替代，spec §5.2 coverage 分母按组计)。
        privacy_sql, privacy_params = privacy_clause(privacy_dirs, "s.path")
        best: dict[str, float] = {}  # path -> best -bm25 over all its token hits
        seg_tokens: dict[str, dict[int, set]] = defaultdict(lambda: defaultdict(set))
        best_seg: dict[str, dict[int, tuple[int, str, str, str, float]]] = defaultdict(dict)
        for gi, g in enumerate(groups):
            expr = group([phrase(m) for m in g])
            if not include_code:
                expr = exclude_code(expr)
            where = "WHERE segments_fts MATCH ?"
            params: list = [expr]
            if paths is not None:
                where += f" AND s.path IN ({','.join('?' * len(paths))})"
                params.extend(paths)
            if privacy_sql:
                where += f" AND {privacy_sql}"
                params.extend(privacy_params)
            cursor = conn.execute(
                f"""SELECT f.rowid, s.path, s.heading_path, s.kind, s.content,
                          bm25(segments_fts, 1.0, 0.4, 0.1) as score
                   FROM segments_fts f
                   JOIN segments s ON s.id = f.rowid
                   {where}""",
                params,
            )
            for rowid, path, heading_path, kind, content, score in cursor.fetchall():
                if -score > best.get(path, float("-inf")):
                    best[path] = -score
                seg_tokens[path][rowid].add(gi)
                cur = best_seg[path].get(gi)
                if cur is None or score < cur[4]:
                    best_seg[path][gi] = (rowid, heading_path, kind, content, score)

        if not best:
            return []

        # Coverage factor (spec §3.3, "具体实现时定"): the fraction of query
        # GROUPS co-occurring in the path's densest segment (别名族成员互为
        # 替代——组是覆盖计数单位，spec 2026-11-25 §5.2). Under strict
        # doc-level AND every result path hits all tokens, so the literal
        # hit/total ratio would be a constant 1; this form keeps the same
        # shape (Σ best(-bm25) × coverage fraction) while actually ranking a
        # dense doc above a sparse high-score one (spec §7).
        total = len(groups)
        scored = []
        for path, s in best.items():
            coverage = max(len(ts) for ts in seg_tokens[path].values()) / total
            scored.append((path, s * coverage))
        # v2b② tie-break (D11): scores within epsilon reorder by
        # relatedness boost (ledger conn via the module handle; unregistered
        # or no live edges → the legacy stable sort stands, byte-identical).
        boost = _rank_boost(conn, list(best))
        if any(v > 0 for v in boost.values()):
            scored = _tie_sort(scored, boost)
        else:
            scored.sort(key=lambda x: x[1], reverse=True)

        results = []
        for path, score in scored[:top_k]:
            # Best hit segment per token, merged + deduped (by rowid), top 3.
            seen: set[int] = set()
            segs = []
            for rowid, hp, k, c, s in sorted(best_seg[path].values(), key=lambda r: r[4]):
                if rowid in seen:
                    continue
                seen.add(rowid)
                segs.append((hp, k, c, s))
                if len(segs) == 3:
                    break
            results.append({
                "path": path,
                "score": score,
                "segments": [
                    {
                        "heading_path": hp,
                        "kind": k,
                        "content": c if expand else None,
                        "score": -s,
                    }
                    for hp, k, c, s in segs
                ],
            })
        return results

    # fuzzy: single OR query with prefix shapes, document-level grouping.
    # v2b②: the Python-side grouping sort gets the relatedness tie-break
    # (strict/near above never pass it — their order is FTS built-in).
    expr = or_expr([_fuzzy_part(m) for g in groups for m in g])
    if not include_code:
        expr = exclude_code(expr)
    limit = min(top_k * 10, _FUZZY_ROW_BUDGET_CAP)
    return _search_single_match(conn, expr, top_k, expand, limit, paths,
                                tie_break=True, privacy_dirs=privacy_dirs)


def first_segments(conn: sqlite3.Connection, path: str, *,
                   include_code: bool = True,
                   limit: int = 3) -> list[sqlite3.Row]:
    """First ``limit`` segments of one doc in index order (frontmatter meta
    first, then the earliest body segments) — the tag-axis hit evidence
    (card 8 sink of ``ai/search._tag_segments``). The dynamic ``kind``
    filter is assembled HERE, the same discipline as
    :func:`segments_search`'s ``exclude_code`` FTS filter."""
    where = "path = ?"
    if not include_code:
        where += " AND kind != 'code'"
    return conn.execute(
        f"SELECT heading_path, kind, content FROM segments "
        f"WHERE {where} ORDER BY seg_index LIMIT ?",
        (path, limit),
    ).fetchall()


def count_segments(conn: sqlite3.Connection) -> int:
    """Total ``segments`` rows — the index-empty probe (boot checks and the
    ai search degrade gate, 案 A: empty index = explicit legacy fallback,
    NOT a lazy rebuild; card 8 sink)."""
    return conn.execute("SELECT count(*) FROM segments").fetchone()[0]
