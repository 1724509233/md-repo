"""Vault archive flywheel kernel: planner library + applier (spec 2026-12-01).

ONE module, two halves, strictly one implementation each (D1 — 严禁双实现):

- **Planner** (位置自由): normalization hashing (D3′), the frozen five-field
  traceability frontmatter (§3.5), the six-state verdict chain (the
  three-hash triangle: repo_sha / base_sha / vault_sha), and the repo-side
  manifest scan (src walk + flatten-collision hard error). Pure functions,
  no DB, no ctx — client, CLI and the server's ``/plan`` all import THIS.
- **Applier** (唯一家 = server 进程, 唯一写者 = D15 全局单写者锁): path
  guard → sha recompute strong-equality → verdict-chain recompute (TOCTOU)
  → snapshot on overwrite classes → ``ledger.register("archive", batch_id)``
  → tmp + ``os.replace`` (same dir) → finalize/gc fail-open (mirrors
  ``server/mcp_server.py::_mcp_write``) → MOC dedupe-upsert. The whole
  register→write span (MOC RMW included) runs under one ``asyncio.Lock``
  (D15 — the ``_registry`` per-path single slot in ledger.py is why the
  lock exists: two concurrent writers on one path would drop a watchdog
  booking). Batch sync IO runs via ``asyncio.to_thread`` (r4-P1-4, keeps
  the SSE/agent streams off the blocking path).

The applier NEVER deletes vault files (A4′/D19 删除不传播 — user cleanup
goes through the regular delete/trash surface, never the archive pipe).

Verdict vocabulary: the internal chain is SIX states (§3.5 table, verbatim);
the API surface folds the two plain-apply states into ``"apply"`` per the
§3.3.1 jsonc (``missing``/``outdated`` → ``apply``; the full state rides in
``reason``). Clients never need the distinction — everything but uptodate
goes to /apply.
"""
from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import json
import logging
import time
import unicodedata
from datetime import date
from pathlib import Path

from ..vault.db import archive_state
from ..vault.fs.vault_ops import atomic_write_bytes, safe_rel_path
from . import ledger, snapshots

logger = logging.getLogger(__name__)

# ── Frozen vocabulary ─────────────────────────────────────────────────────

#: The five traceability fields, frozen (D2′/§3.5 — YAML parsed, zero regex).
FRONTMATTER_FIELDS = (
    "archive_sha", "archive_repo", "archive_git", "archive_date",
    "archive_frozen",
)

#: Internal verdict chain, mutually exclusive & exhaustive in this order.
VERDICT_MISSING = "missing"
VERDICT_FRONTMATTER_FILL = "frontmatter_fill"
VERDICT_DRIFTED = "drifted"
VERDICT_TAMPERED = "tampered"
VERDICT_OUTDATED = "outdated"
VERDICT_UPTODATE = "uptodate"
VERDICTS = (
    VERDICT_MISSING, VERDICT_FRONTMATTER_FILL, VERDICT_DRIFTED,
    VERDICT_TAMPERED, VERDICT_OUTDATED, VERDICT_UPTODATE,
)

#: API-surface fold (§3.3.1 jsonc: five verdicts, "apply" carries the two
#: plain-apply states). Everything else passes through.
API_VERDICT_OF = {
    VERDICT_MISSING: "apply",
    VERDICT_OUTDATED: "apply",
    VERDICT_FRONTMATTER_FILL: VERDICT_FRONTMATTER_FILL,
    VERDICT_DRIFTED: VERDICT_DRIFTED,
    VERDICT_TAMPERED: VERDICT_TAMPERED,
    VERDICT_UPTODATE: VERDICT_UPTODATE,
}
API_VERDICTS = ("apply", VERDICT_FRONTMATTER_FILL, VERDICT_DRIFTED,
                VERDICT_TAMPERED, VERDICT_UPTODATE)

#: Overwrite classes that MUST capture a pre-image (the vault-side edit's
#: only regret pill — §3.4; frontmatter_fill and create are exempt).
SNAPSHOT_VERDICTS = (VERDICT_DRIFTED, VERDICT_TAMPERED, VERDICT_OUTDATED)

#: Coarse whitelist bottom line (§3.3 路径白名单): the user archive zone +
#: the machine zone. The pin subtree set is the fine gate; this is the
#: always-on floor under it (system dirs stay unreachable via safe_rel_path).
COARSE_WHITELIST_PREFIXES = ("1-项目/", "index/")


class ArchiveError(Exception):
    """Base: planner/applier contract violation (hard error, spec-pinned)."""


class FlattenCollision(ArchiveError):
    """flatten mapping produced two src files landing on one dst (硬错误)."""


class BadDstRoot(ArchiveError):
    """A declared dst_root failed the path guard (400 at the route)."""


class PinConflict(ArchiveError):
    """dst_roots collide with ANOTHER target's pin (409 at the route)."""


# ── Planner half: normalization (D3′) ─────────────────────────────────────

def normalize_text(text: str) -> str:
    """The D3′ normalization: NFC + line endings LF + strip BOM + rstrip
    trailing whitespace per line. The hash input AND the written body form
    (writing the normalized form keeps the mirror canonically hash-equal to
    the repo regardless of the editor that touched it)."""
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFC", text)
    return "\n".join(line.rstrip() for line in text.split("\n"))


def normalize_path(path: str) -> str:
    """Path strings get the same NFC treatment (macOS NFD / Windows NFC
    alignment, D3′), plus backslash → slash (vault-relative POSIX)."""
    return unicodedata.normalize("NFC", str(path).replace("\\", "/"))


def content_sha(text: str) -> str:
    """Idempotency key: sha256 of the normalized text, lower-case, 12 hex."""
    return hashlib.sha256(
        normalize_text(text).encode("utf-8", errors="replace")
    ).hexdigest()[:12]


# ── Planner half: traceability frontmatter (§3.5, zero regex) ─────────────

def render_frontmatter(sha: str, repo: str, git: str, day: str,
                       frozen: bool = True) -> str:
    """Render the frozen five-field block. String values are JSON-quoted
    (a JSON string is a YAML double-quoted scalar): an all-digit sha/git_rev
    or an ISO date must never round-trip through YAML as int/date objects —
    the insert/parse symmetry pin depends on it."""
    values = {
        "archive_sha": sha, "archive_repo": repo, "archive_git": git,
        "archive_date": day, "archive_frozen": frozen,
    }
    lines = ["---"]
    for field in FRONTMATTER_FIELDS:
        v = values[field]
        lines.append(f"{field}: {'true' if v is True else 'false' if v is False else json.dumps(v)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def parse_frontmatter(text: str) -> tuple[dict | None, str]:
    """Split ``(frontmatter_dict | None, body)``. Fence detection is line
    equality (no regex); the block parses via ``yaml.safe_load`` — a
    malformed / non-mapping / unterminated block is NOT frontmatter (the
    whole text is the body). Leading BOM is invisible to the fence (the
    normalization strips it anyway)."""
    import yaml

    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].rstrip() in ("---", "..."):
            try:
                data = yaml.safe_load("\n".join(lines[1:i]))
            except yaml.YAMLError:
                return None, text
            if not isinstance(data, dict):
                return None, text
            return data, "\n".join(lines[i + 1:])
    return None, text  # unterminated fence: not frontmatter


def insert_frontmatter(body: str, fm_block: str) -> str:
    """Prepend the rendered block (insert/parse symmetry: the body comes
    back verbatim from :func:`parse_frontmatter`)."""
    return fm_block + body


def merge_frontmatter(text: str, stamp_block: str) -> str:
    """Write-side merge entry (2026-12-08 用户裁决): the archive stamp must
    NOT squeeze the document's own frontmatter into a second block.

    - ``text`` has a leading well-formed frontmatter block (same acceptance
      as :func:`parse_frontmatter`: BOM invisible, fence line-equality, YAML
      mapping, terminated) → the stamp's field lines are inserted **before
      the closing fence**; user lines and both fences keep their bytes, and
      YAML last-wins keeps the stamp authoritative even against colliding
      user keys.
    - no block / malformed block → prepend the stamp block verbatim (the
      standalone shape — docs without frontmatter, and the legacy form).

    Byte fidelity is load-bearing (§3.5): :func:`strip_archive_layer` removes
    exactly the frozen field lines from the merged block, so the remainder is
    byte-equal to ``text`` → an unedited copy's vault_sha ≡ repo_sha.
    ``stamp_block`` must be :func:`render_frontmatter` output (LF, ``---``
    fences) — internal coupling, same module.
    """
    bom = ""
    body = text
    if body.startswith("\ufeff"):
        bom, body = "\ufeff", body[1:]
    lines = body.split("\n")
    stamp_lines = stamp_block.split("\n")
    s_open = next((i for i, ln in enumerate(stamp_lines)
                   if ln.rstrip() == "---"), None)
    s_close = (next((i for i in range(s_open + 1, len(stamp_lines))
                     if stamp_lines[i].rstrip() in ("---", "...")), None)
               if s_open is not None else None)
    fields = stamp_lines[s_open + 1:s_close] if (s_open is not None
                                                 and s_close is not None) else []
    if lines and lines[0].rstrip() == "---" and fields:
        close = next((i for i in range(1, len(lines))
                      if lines[i].rstrip() in ("---", "...")), None)
        if close is not None:
            import yaml
            try:
                data = yaml.safe_load("\n".join(lines[1:close]))
            except yaml.YAMLError:
                data = None
            if isinstance(data, dict):
                merged = lines[:1] + fields + lines[1:close] + lines[close:]
                return bom + "\n".join(merged)
    # no usable leading block → standalone stamp block, verbatim prepend
    # (BOM stays leading: normalization strips it only at position 0)
    return bom + stamp_block + body


def _is_machine_line(line: str) -> bool:
    """True for a top-level frozen-field line (``archive_sha: ...`` shape).
    Indented (nested) lines are user content; the key is the exact text
    before the first colon, whitespace-stripped — zero regex, no prefix
    slop (``archive_shafoo:`` is NOT a machine line)."""
    if line[:1] in (" ", "\t"):
        return False
    head, sep, _ = line.partition(":")
    return bool(sep) and head.strip() in FRONTMATTER_FIELDS


def strip_archive_layer(text: str) -> tuple[dict | None, str]:
    """Strip the archive stamp (§3.5 剥离集) — BOTH shapes, byte fidelity is
    load-bearing (§3.5 哈希不变量):

    - **standalone stamp block** (legacy shape, and docs without their own
      frontmatter): every interior line is a machine line → the whole block
      (fences included) goes away;
    - **merged block** (2026-12-08 merge semantics): only the frozen field
      lines are removed, line by line; user lines and both fences keep their
      bytes → the remainder ≡ the repo source *including* its frontmatter
      block → an unedited copy's vault_sha ≡ repo_sha.

    A frontmatter block WITHOUT ``archive_sha`` is the user's own content,
    NOT machine-inserted: it stays part of the body. (Tags machine-lines: the
    v15 conveyor inserts none, so the tags term of the strip set is vacuously
    satisfied here.)"""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        return None, text
    close = next((i for i in range(1, len(lines))
                  if lines[i].rstrip() in ("---", "...")), None)
    if close is None:
        return None, text  # unterminated fence: not frontmatter
    import yaml
    try:
        fm = yaml.safe_load("\n".join(lines[1:close]))
    except yaml.YAMLError:
        return None, text
    if not isinstance(fm, dict) or "archive_sha" not in fm:
        return None, text
    machine = [i for i in range(1, close) if _is_machine_line(lines[i])]
    user = [i for i in range(1, close)
            if not _is_machine_line(lines[i]) and lines[i].strip()]
    if user:
        # merged block: drop ONLY the machine lines, keep user bytes
        drop = set(machine)
        return fm, "\n".join(ln for i, ln in enumerate(lines) if i not in drop)
    # standalone stamp block (legacy shape): whole block goes
    return fm, "\n".join(lines[close + 1:])


# ── Planner half: the verdict chain (§3.5 three-hash triangle) ────────────

def classify(repo_sha: str, vault_text: str | None) -> tuple[str, str | None]:
    """Six-state chain over ``repo_sha`` (client-declared, recomputed at the
    applier) / ``base_sha`` (frontmatter ``archive_sha``) / ``vault_sha``
    (server-computed current stripped hash). Mutually exclusive & complete
    in this order; ``tampered`` is evaluated BEFORE ``outdated`` (承重:
    base_sha is the only mediator between "the repo moved" and "the vault
    moved"). Returns ``(verdict, vault_sha)`` — vault_sha None iff missing.
    """
    if vault_text is None:
        return VERDICT_MISSING, None
    fm, body = strip_archive_layer(vault_text)
    vault_sha = content_sha(body)
    if fm is None:
        return (VERDICT_FRONTMATTER_FILL if vault_sha == repo_sha
                else VERDICT_DRIFTED), vault_sha
    base_sha = str(fm.get("archive_sha", ""))
    if vault_sha != base_sha:
        return VERDICT_TAMPERED, vault_sha  # proven vault-side edit
    if vault_sha == repo_sha:
        return VERDICT_UPTODATE, vault_sha  # triangle agrees
    return VERDICT_OUTDATED, vault_sha      # vault innocent, repo moved


# ── Planner half: repo-side manifest scan (client / CLI / offline host) ───

def scan_repo(repo_root: Path, mappings: list[dict],
              exclude: tuple[str, ...] = ()) -> list[dict]:
    """Walk each mapping's src, assemble ``[{src, dst, sha}]`` (normalized
    hashes only — uptodate files never ship content, §3.3). flatten=True
    collapses a subtree's basenames into dst; two srcs landing on one dst
    is a hard error (FlattenCollision). Missing src = hard error (the
    manifest lies). Excludes fnmatch over both the src-relative and the
    repo-relative POSIX path."""
    repo_root = Path(repo_root)
    out: list[dict] = []
    seen: dict[str, str] = {}
    for m in mappings:
        src = normalize_path(str(m.get("src", "")))
        dst = normalize_path(str(m.get("dst", "")))
        flatten = bool(m.get("flatten"))
        if not src or not dst:
            raise ArchiveError(f"mapping missing src/dst: {m!r}")
        sp = repo_root / src
        if not sp.exists():
            raise ArchiveError(f"mapping src missing: {src}")
        files = [sp] if sp.is_file() else sorted(
            p for p in sp.rglob("*") if p.is_file())
        for f in files:
            rel = f.relative_to(sp).as_posix()
            repo_rel = f.relative_to(repo_root).as_posix()
            if any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(repo_rel, g)
                   for g in exclude):
                continue
            leaf = Path(rel).name if flatten else rel
            d = normalize_path(f"{dst}/{leaf}")
            if d in seen:
                raise FlattenCollision(
                    f"flatten collision: {d} claimed by {seen[d]} and {repo_rel}")
            seen[d] = repo_rel
            text = f.read_bytes().decode("utf-8", errors="replace")
            out.append({"src": repo_rel, "dst": d, "sha": content_sha(text)})
    return out


# ── Namespace invariants (dst_roots pin, D17) ─────────────────────────────

def _roots_overlap(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def ensure_pin(index_conn, target: str, dst_roots: list[str]) -> bool:
    """First-seen pin / cross-target overlap refusal / drift flag (§3.3).

    Returns ``pin_drift``: True when the declared set differs from this
    target's pin (warned, NOT refused — 「dst 集变更 = 旗标+告警不拒」).
    Raises :class:`PinConflict` when a root overlaps ANOTHER target's pin
    (the cross-machine dst-overlap enforcement — the server is the only
    global observer), and :class:`BadDstRoot` on a guard-failing root.
    """
    roots: list[str] = []
    for r in dst_roots:
        nr = normalize_path(r)
        if safe_rel_path(nr) is None:
            raise BadDstRoot(f"unsafe dst_root: {r!r}")
        roots.append(nr)
    roots = sorted(set(roots))
    if not roots:
        raise BadDstRoot("dst_roots must be non-empty")
    pins = archive_state.list_pins(index_conn)
    for other, other_roots in pins.items():
        if other == target:
            continue
        for a in roots:
            for b in other_roots:
                if _roots_overlap(a, b):
                    raise PinConflict(
                        f"dst_root '{a}' of target '{target}' overlaps pin of "
                        f"target '{other}' ('{b}')")
    mine = pins.get(target)
    if mine is None:
        archive_state.set_pin(index_conn, target, roots, time.time())
        return False
    if set(roots) != set(mine):
        logger.warning(
            "归档命名空间漂移（target '%s'）：server 已记录的 dst 子树集 %s "
            "与本次申报 %s 不一致。后果：本次照常分类、不拒写，pin_drift 旗标已置"
            "（新鲜度灯可见）。出路：若这是有意的映射变更，请按 reseed runbook "
            "重新钉 pin；若非有意，请检查仓库 archive.manifest.yaml 的 dst 改动",
            target, mine, roots)
        return True
    return False


def dst_in_pin(dst: str, pin_roots: list[str]) -> bool:
    """apply-side fine gate: dst must sit inside this target's pinned
    namespace (file root included: dst == root)."""
    return any(dst == r or dst.startswith(r + "/") for r in pin_roots)


def _coarse_allow(dst: str) -> bool:
    return dst.startswith(COARSE_WHITELIST_PREFIXES)


# ── Applier half: the D15 global single-writer lock ───────────────────────

_writer_lock = asyncio.Lock()


def writer_lock() -> asyncio.Lock:
    """The process-wide applier lock (D15): register→write, MOC RMW, all
    applier vault mutations serialize here — the precondition of D4′
    single-state attribution (ledger._registry is a per-path single slot)."""
    return _writer_lock


def _read_vault_text(vault_dir: Path, dst: str) -> str | None:
    fp = vault_dir / dst
    if not fp.is_file():
        return None
    return fp.read_bytes().decode("utf-8", errors="replace")


# ── Applier half: /plan (server-side authoritative classification) ────────

def _plan_sync(index_conn, vault_dir: Path, target: str,
               dst_roots: list[str], hashes: list[dict]) -> dict:
    pin_drift = ensure_pin(index_conn, target, dst_roots)
    verdicts = []
    counts = {v: 0 for v in API_VERDICTS}
    for h in hashes:
        dst = normalize_path(h["dst"])
        repo_sha = h["sha"]
        verdict, vault_sha = classify(repo_sha, _read_vault_text(vault_dir, dst))
        api_v = API_VERDICT_OF[verdict]
        counts[api_v] += 1
        verdicts.append({
            "dst": dst,
            "verdict": api_v,
            "reason": _verdict_reason(verdict),
            "vault_sha": vault_sha,
        })
    return {"target": target, "verdicts": verdicts, "counts": counts,
            "pin_drift": pin_drift}


def _verdict_reason(internal: str) -> str:
    """人话 reason（评审抛光轮：零内部字段名；哈希对走结构化字段 + CLI
    ``--verbose``，不进 reason 字符串）。client 离线链逐字同措辞（对钉）。"""
    if internal == VERDICT_MISSING:
        return "vault 无此文件"
    if internal == VERDICT_FRONTMATTER_FILL:
        return "内容一致，仅缺归档标记"
    if internal == VERDICT_DRIFTED:
        return "无归档基线且 vault 内容与仓库不一致"
    if internal == VERDICT_TAMPERED:
        return "vault 正文与上次归档基线不符（疑似手改）"
    if internal == VERDICT_OUTDATED:
        return "仓库已更新"
    return "三方一致"


async def plan(index_conn, vault_dir: Path, target: str, dst_roots: list[str],
               hashes: list[dict]) -> dict:
    """Async entry: pin + authoritative classification off the event loop."""
    return await asyncio.to_thread(
        _plan_sync, index_conn, Path(vault_dir), target, dst_roots, hashes)


# ── Applier half: /apply (the single-writer write sequence, §3.4) ─────────

def _result(dst: str, status: str, detail: str = "",
            snapshot: str | None = None,
            verdict: str | None = None) -> dict:
    """Item receipt. ``_verdict`` (internal six-state) is a private carrier
    for the batch tally — stripped before the response (the §3.3.1 receipt
    shape is exactly dst/status/detail/snapshot)."""
    return {"dst": dst, "status": status, "detail": detail,
            "snapshot": snapshot, "_verdict": verdict}


def _moc_update(vault_dir: Path, dst: str, batch_id: str) -> None:
    """Per-directory MOC upsert with dedupe (§3.6 MOC 查重): one wikilink
    line per archived doc, appended only when absent. The RMW runs inside
    the D15 lock and books through ledger.register (随 batch 归因)."""
    moc = (vault_dir / dst).parent / "MOC.md"
    entry = f"- [[{Path(dst).name}]]"
    try:
        if moc.is_file():
            existing = moc.read_bytes().decode("utf-8", errors="replace")
            if any(line.strip() == entry for line in existing.split("\n")):
                return  # 查重: already listed, zero write
            new_text = existing.rstrip("\n") + "\n" + entry + "\n"
        else:
            new_text = "# MOC\n\n" + entry + "\n"
        moc_rel = moc.relative_to(vault_dir).as_posix()
        ledger.register(moc_rel, "archive", vault_dir, batch_id)
        atomic_write_bytes(moc, new_text.encode("utf-8"))
    except OSError as e:  # MOC is best-effort; the doc write already stands
        logger.warning("MOC update failed for %s: %s", dst, e)


def _apply_item(index_conn, ledger_conn, vault_dir: Path, target: str,
                git_rev: str, batch_id: str, item: dict) -> dict:
    """One item, full §3.4 write sequence. Runs inside the D15 lock, off
    the event loop (asyncio.to_thread). Never raises: every failure is an
    item-level receipt (不连坐)."""
    dst = normalize_path(str(item.get("dst", "")))
    # 1. guards: same-family path guard + coarse whitelist bottom line.
    if safe_rel_path(dst) is None:
        return _result(dst, "rejected_pin", "path guard: unsafe dst")
    if not _coarse_allow(dst):
        return _result(dst, "rejected_pin",
                       "dst outside coarse whitelist (1-项目/** + machine zone)")
    # 2. pin gate: dst inside this target's pinned namespace.
    pin = archive_state.get_pin(index_conn, target)
    if pin is None:
        return _result(dst, "rejected_pin",
                       "target has no pin (run /plan first)")
    if not dst_in_pin(dst, pin):
        return _result(dst, "rejected_pin", "dst outside pinned subtree set")
    # 3. sha strong equality on the SERVER recompute (r4-P0-2).
    content = str(item.get("content", ""))
    declared_sha = str(item.get("sha", ""))
    computed = content_sha(content)
    if computed != declared_sha:
        return _result(dst, "rejected_sha",
                       f"declared {declared_sha} != recomputed {computed}")
    # 4. verdict-chain recompute — TOCTOU revalidation on the computed value.
    verdict, _vault_sha = classify(computed, _read_vault_text(vault_dir, dst))
    declared_verdict = item.get("verdict")
    if declared_verdict and API_VERDICT_OF.get(str(declared_verdict),
                                               str(declared_verdict)) \
            != API_VERDICT_OF[verdict]:
        return _result(dst, "rejected_toctou",
                       f"declared {declared_verdict} != recomputed "
                       f"{API_VERDICT_OF[verdict]} (replan next cycle)")
    if verdict == VERDICT_UPTODATE:
        return _result(dst, "skipped_uptodate", verdict=verdict)
    # 5. pre-image for the overwrite classes (frontmatter_fill/create exempt).
    snap = None
    snap_ptr: str | None = None
    if verdict in SNAPSHOT_VERDICTS and ledger_conn is not None:
        snap = snapshots.capture(ledger_conn, vault_dir, dst, "update",
                                 "archive", run_id=batch_id)
        if snap is not None:
            snap_ptr = f".sync/snapshots/{snap['blob_name']}"
    # 6. register BEFORE the write (watcher books exactly one archive row).
    ledger.register(dst, "archive", vault_dir, batch_id)
    # 7. tmp + os.replace, same directory (atomic_write_bytes).
    fm_block = render_frontmatter(
        computed, target, git_rev or "unknown", date.today().isoformat(),
    )
    if verdict == VERDICT_FRONTMATTER_FILL:
        # 正文零改动: the stamp MERGES into the vault copy's existing
        # frontmatter block when it has one (2026-12-08 用户裁决 — 不挤占成
        # 第二块), no block → verbatim prepend. The user content's bytes
        # (line endings / BOM) are NOT touched.
        new_text = merge_frontmatter(_read_vault_text(vault_dir, dst) or "",
                                     fm_block)
    else:
        # overwrite classes: the mirror body is the normalized form (the
        # canonical shape the hash is defined over → idempotent uptodate);
        # a repo source carrying its own frontmatter gets the stamp merged
        # into THAT block (single leading block, body bytes preserved).
        new_text = merge_frontmatter(normalize_text(content), fm_block)
    new_bytes = new_text.encode("utf-8")
    fp = vault_dir / dst
    try:
        fp.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(fp, new_bytes)
    except OSError as e:
        if snap is not None and ledger_conn is not None:
            snapshots.discard(ledger_conn, vault_dir, snap)
        return _result(dst, "error", f"write failed: {e}")
    # 8. finalize/gc fail-open (mirrors _mcp_write: the write already stands).
    if snap is not None and ledger_conn is not None:
        try:
            snapshots.finalize(ledger_conn, snap, snapshots.hash_bytes(new_bytes))
            snapshots.gc_after_capture(ledger_conn, vault_dir)
        except Exception as e:
            logger.warning(
                "snapshot finalize failed after archive write %s: %s "
                "(write stands; pre-image stays rollback-able in-flight)",
                dst, e, exc_info=True)
    # 9. MOC dedupe-upsert (same lock, same batch attribution).
    _moc_update(vault_dir, dst, batch_id)
    return _result(dst, "written", snapshot=snap_ptr, verdict=verdict)


async def apply_batch(index_conn, ledger_conn, vault_dir: Path, target: str,
                      git_rev: str, batch_id: str, items: list[dict]) -> dict:
    """The /apply entry: D15 lock spans the batch (register→write serial,
    MOC RMW same lock); each item's sync IO runs via to_thread. Item-level
    receipts — one rejection never touches the others (不连坐).

    ``overwritten_vault_edits`` = this batch's tampered/drifted overwrites
    (the 覆盖摘要 count; outdated is excluded — the vault was innocent,
    §3.5 口径).
    """
    vault_dir = Path(vault_dir)
    results: list[dict] = []
    overwritten = 0
    async with writer_lock():
        for item in items:
            res = await asyncio.to_thread(
                _apply_item, index_conn, ledger_conn, vault_dir, target,
                git_rev, batch_id, item)
            verdict = res.pop("_verdict")
            if res["status"] == "written" and verdict in (
                    VERDICT_DRIFTED, VERDICT_TAMPERED):
                overwritten += 1
            results.append(res)
    return {"batch_id": batch_id, "results": results,
            "overwritten_vault_edits": overwritten}


# ── Applier half: /heartbeat ──────────────────────────────────────────────

async def heartbeat(index_conn, target: str, batch_id: str, ok: bool) -> dict:
    ts = time.time()
    iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
    await asyncio.to_thread(
        archive_state.record_heartbeat, index_conn, target, batch_id, ok, ts, iso)
    row = archive_state.get_heartbeat(index_conn, target)
    return {"stored": True, "last_ok": (row or {}).get("last_ok")}
