"""Deterministic executor (memory-runtime v1, reversible-automation v2 P2).

The ONLY component allowed to translate ``status: adopted`` proposals into
vault changes (constitution iron rule 1). Pure determinism — no LLM.

One cycle (:func:`run_executor`):

1. Read ``status: adopted`` proposal records from the vault index DB and
   merge them through the per-type handlers (the record IS the state —
   proposals are ledger-only; no file projection is ever scanned).
2. Retired-type records (v1 ``link`` / ``correction`` / ``archive``) are
   parked in ``failed`` with an actionable reason — there is no v2 handler
   (the verbs were retired, spec §四 退役三件); human processes them
   (spec: 存量提案人工处理，不迁移).
3. Expire overdue ``awaiting_review`` records (14 days, created_at).
4. Patrol ``repo_pending`` records (the mirror revision queue): backflow-hit
   auto-close / sha-change-miss candidates / aging reminders — the queue
   never silently sinks (spec 2026-12-09 §3.2-2b/§3.6, Review Focus #5).
5. Return ``{"merged": n, "expired": n, "errors": [str, ...],
   "repo_pending_applied": n, "repo_pending_candidates": n,
   "repo_pending_aged": n}``. The ``repo_pending_applied`` key counts
   repo_pending→merged backflow closes — the key NAME is kept for the
   metrics consumers (applied merged into merged, spec 2026-12-11 §3.6;
   no rename).

Handler coverage (v2 verb table, spec §四):

- ``entity_index`` — upsert a ``## entity`` section into ``index/entities.md``
  (structured attrs, D7: fields not prose; machine zone).
- ``relatedness`` — insert/refresh one edge row in the ``relatedness`` table
  (DB-only, D9: zero file landing; the state transition ledger suffices).
- ``summary`` — dual form (D8): cache ``index/summaries/<stem>-summary.md``
  (slot, regenerable) / report ``index/summaries/<date>_summary_<slug>.md``
  (independent file, per-assertion refs validated for non-emptiness and
  existence, advisory title frame, never merged into user notes).
- ``errata`` — direct edit of the target document's section (spec
  2026-12-09-errata-direct-edit §3.2): the handler RETURNS the outcome
  status — ``merged`` (native hit + stable: section replaced whole,
  snapshot + register-before-write + finalize; applied merged into
  merged, spec 2026-12-11 §3.6 shared landed terminal) / ``repo_pending``
  (mirror zone — pin subtree ∪ frontmatter fallback: zero vault writes,
  repo-side revision queue) / ``conflict`` (miss / ambiguity / drifted
  section_current / TOCTOU / non-str section_revised: zero writes, human
  re-review). run_executor advances adopted → that status (two-stage
  mapping, §3.6). The card machinery (index/errata/ materialization, slot
  probe, frontmatter 法源) is retired with the model.
- ``reminder`` — no-op merge (D5, spec 2026-11-26 §3.5: adopt 即 merged).
  The console notification card IS the delivery — zero file landing; the
  handler exists only so the cycle advances the record to ``merged``.

Snapshot tiers (D12: machine-zone snapshots default OFF in v2b; LLM-unique
output forced ON in v2a — R2): the writing handlers run the forced capture
pattern (capture before write → finalize after) — the errata NATIVE path
captures the user doc's pre-image (op="update"); its mirror/conflict paths
write nothing (nothing to capture). v2b will gate the *regenerable*
handlers (``entity_index``) behind the config switch; no switch exists in
v2a (all forced on). Relatedness inserts no file, so it has nothing to
capture.

Merge handlers register the write as source="executor" (ledger.register);
the watcher consumer then ledgeres the file row via ``apply_change``
(exactly one row, correctly attributed — the writer never calls
``apply_change`` itself). batch_id: the machine-zone handlers key it by the
run's run_id; the errata direct edit keys it by ``proposal:<id>`` (the
revision-history surface joins change_log on that key — run_id already
rides the proposal row, 裁决 4). Relatedness lands zero files (D9 +
D25): no file write, no file ledger row — the advance() state-ledger row
(proposal_transitions) is this handler's state record.

Failure taxonomy:

- Handler return contract: a handler returning a NON-EMPTY STRING advances
  the record to THAT status (the errata direct-edit outcome — ``merged`` /
  ``repo_pending`` / ``conflict``, spec 2026-12-09 §3.2/§3.6; applied
  merged into merged, spec 2026-12-11 §3.6); every other handler returns
  ``None`` → ``merged``. The ``merged`` summary count books
  every record processed to a non-error outcome (the outcome status lives
  on the record; ``errors`` stays the anomaly channel).
- ``_MergeFailed`` (typed business failure) → the proposal is advanced to
  ``failed`` with the reason, NOT merged.
- No handler for the type (unknown future type) → recorded in ``errors``,
  the proposal stays ``adopted`` (never silently swallowed).
- ``ValueError`` (structural validation failure, e.g. missing payload or
  empty ``source_refs``) → the proposal itself is defective: advanced to
  ``failed`` with the reason, logged in detail.
- Other exceptions (environment/process level, e.g. disk or DB lock) →
  recorded in ``errors``, proposal stays ``adopted`` (retry on the next
  cycle), logged in detail.
"""
from __future__ import annotations

import contextlib
import functools
import logging
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from ..services import archive, ledger
from ..core.privacy import is_privacy
from ..services.proposals import RETIRED_TYPES, advance, expire_overdue, scan
from ..services.snapshots import capture, finalize, gc, hash_bytes
from ..vault.db import archive_state, egress_sql
from ..vault.db.conn import open_index_db
from ..vault.db.relatedness import merge_edge, pair_ignored
from ..vault.fs.vault_ops import atomic_write_bytes, safe_rel_path
from ..vault.orchestration.errata_span import (Ambiguous,
                                               extract_unique_section,
                                               normalize_doc,
                                               revised_carries_heading,
                                               replace_section, section_body_text,
                                               section_text)

logger = logging.getLogger("md-vault.bgagent")

_SECTION_RE = re.compile(r"(?m)^## ")


class _MergeFailed(Exception):
    """Typed merge failure: the proposal is advanced to ``failed``."""


def _vault_path(vault: Path, rel: str) -> Path:
    """Resolve a vault-relative path; refuse escapes.

    Raises _MergeFailed (not ValueError): a permanent bad path must park
    the proposal in ``failed`` with an actionable reject_reason, not stay
    ``adopted`` and re-error every executor cycle.
    """
    safe = safe_rel_path(str(rel or ""))
    if safe is None:
        raise _MergeFailed(f"illegal vault path: {str(rel)[:120]!r}")
    return vault / safe


def _slugify(stem: str, fallback: str = "report") -> str:
    """Filesystem-safe slug from a stem (CJK-safe); ``fallback`` when empty."""
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", stem, flags=re.UNICODE).strip("-")
    return s[:40] or fallback


# ── entity_index: upsert a markdown section into index/entities.md ───────
# R2 tier: regenerable machine-zone write (LLM 否 — 上游产出). v2a: capture
# forced on (no switch); v2b: the config switch lands here (D12: 机器区快照
# 默认关 — but the switch does not exist in v2a; all handlers forced on).

def _parse_sections(text: str) -> list[tuple[str, str]]:
    """Split a markdown doc into (## heading, body) pairs (order preserved)."""
    sections = []
    for part in _SECTION_RE.split(text)[1:]:
        nl = part.find("\n")
        if nl == -1:
            sections.append((part.strip(), ""))
        else:
            sections.append((part[:nl].strip(), part[nl + 1:].strip("\n")))
    return sections


def _render_entities(sections: list[tuple[str, str]]) -> str:
    lines = ["# Entity Index", ""]
    for heading, body in sections:
        lines.append(f"## {heading}")
        lines.append(body.rstrip("\n"))
        lines.append("")
    return "\n".join(lines)


def _merge_entity_index(conn: sqlite3.Connection, vault: Path, p: dict,
                        privacy_dirs: tuple[str, ...] = ()) -> None:
    """Upsert payload {entity, attrs: {field: scalar}} as a ``## entity``
    section in ``index/entities.md`` (replace existing section, append if
    absent). D7: attrs are fields, not narrative — the v1 prose shape
    ``{entity, value}`` is rejected structurally (parked as failed).

    Privacy guard (spec 2026-11-18 §2.3): ``source_refs`` render verbatim
    as ``- source: <ref>`` lines into the machine zone — a privacy-scoped
    ref would leak a private path through the auto track (no human gate),
    the same exposure class as a relatedness edge. Privacy refs are
    dropped line-wise; if every ref is dropped the section would carry
    zero provenance → typed failure parks the proposal.
    """
    payload = p.get("payload") or {}
    key = str(payload.get("entity") or "").strip()
    if not key:
        raise ValueError("entity_index payload requires an 'entity' key")
    if "value" in payload and "attrs" not in payload:
        raise ValueError(
            "entity_index payload must use the structured shape {entity, attrs} — "
            "the v1 prose shape {entity, value} is retired (D7: attrs are fields, not narrative)"
        )
    attrs = payload.get("attrs")
    if not isinstance(attrs, dict) or not attrs:
        raise ValueError("entity_index payload requires a non-empty 'attrs' dict {field: value}")

    # D7 structural re-validation at merge time (spec §5.2 v2a 复算 = 结构校验):
    # attrs values must be scalars; nested structures / empty values refuse.
    for k, v in attrs.items():
        if isinstance(v, (dict, list)):
            raise ValueError(f"entity_index attrs['{k}'] must be a scalar value, got {type(v).__name__}")
        if isinstance(v, str) and not v.strip():
            raise ValueError(f"entity_index attrs['{k}'] must be a non-empty value")

    body_lines = [f"- {k}: {v}" for k, v in attrs.items()]
    refs = [str(r) for r in (p.get("source_refs") or [])]
    kept_refs = [r for r in refs if not is_privacy(privacy_dirs, r)]
    if refs and not kept_refs:
        raise _MergeFailed("source_refs all privacy-scoped")
    for ref in kept_refs:
        body_lines.append(f"- source: {ref}")
    section_body = "\n".join(body_lines)

    rel = "index/entities.md"
    fp = vault / rel
    existed = fp.is_file()
    sections = _parse_sections(fp.read_bytes().decode("utf-8")) if existed else []
    replaced = False
    out: list[tuple[str, str]] = []
    for heading, body in sections:
        if heading == key:
            out.append((heading, section_body))
            replaced = True
        else:
            out.append((heading, body))
    if not replaced:
        out.append((key, section_body))

    fp.parent.mkdir(parents=True, exist_ok=True)
    new_bytes = _render_entities(out).encode("utf-8")
    # 可逆层（P1）：执行器落地强制 pre-image（不变量 10）；v2b 才配开关（R2）。
    snap = capture(conn, vault, rel, "update" if existed else "create", "executor",
                   run_id=str(p.get("run_id") or ""))
    # The file row is ledgered by the watcher consumer (ledger.consume →
    # apply_change) with this registration: exactly one row, attributed to
    # the run.
    ledger.register(rel, "executor", vault, batch_id=str(p.get("run_id") or ""))
    atomic_write_bytes(fp, new_bytes)
    if snap is not None:
        finalize(conn, snap, hash_bytes(new_bytes))


# ── relatedness: one DB edge row, zero file landing (D9 + D25) ────────────
# No file write → no file ledger row; the advance() state-ledger row
# (proposal_transitions) is this handler's state record. Nothing to
# snapshot (no file).

def _merge_relatedness(conn: sqlite3.Connection, vault: Path, p: dict,
                       privacy_dirs: tuple[str, ...] = ()) -> None:
    """Insert/refresh one (source, target) edge in the ``relatedness`` table.

    source = source_refs[0], target = payload['target'], basis = the record
    justification. Both files must exist (spec §5.2 v2a 结构校验: drift →
    surface, 不盲落; D18: a deleted endpoint parks the proposal as failed
    — the row is never written).

    D12 mechanical filter (v2b②, spec §6.3-①, layer 2): before landing,
    check the pair for ``ignored = 1`` rows — BIDIRECTIONALLY (D13: the
    edge is a document-level relation; the human's dismissal must not be
    bypassed by a reversed re-propose). A hit does NOT land: the proposal
    is parked in ``failed`` with the reason (there is no ``filtered``
    terminal state — adding one is a state-machine change, out of scope);
    the failed row + reason stay in the readback injection, so the agent
    sees "human dismissed, stop proposing" next run. This supersedes the
    in-package ``upsert_edge`` re-propose branch (a fresh live row for an
    ignored pair) — that branch is kept (in-package interface) but is
    unreachable through the executor; the test anchor lives here.
    """
    refs = p.get("source_refs") or []
    if not refs:
        raise ValueError("relatedness proposal has no source_refs")
    payload = p.get("payload") or {}
    target = str(payload.get("target") or "").strip()
    if not target:
        raise ValueError("relatedness payload requires a 'target'")

    source = str(refs[0])

    # Privacy guard (spec 2026-11-18 §2.3): a privacy-scoped endpoint must
    # never land as a visible edge (the relatedness table feeds the model
    # surface — same exposure class as the entity_index source refs).
    # Refuses BEFORE the existence probe: a private path's liveness is not
    # for the proposal channel to learn either.
    if privacy_dirs and (is_privacy(privacy_dirs, source)
                         or is_privacy(privacy_dirs, target)):
        raise _MergeFailed("relatedness endpoint privacy-scoped")

    for rel in (source, target):
        fp = _vault_path(vault, rel)
        if not fp.is_file():
            raise ValueError(f"relatedness file not found: {rel}")

    # D12: ignored-pair mechanical filter — both directions (D13).
    if pair_ignored(conn, source, target):
        raise _MergeFailed(
            "ignored pair — mechanical filter (human dismissed)"
        )

    # The DB half of this compound op runs under the shared lock inside
    # merge_edge (card 5: outside server/vault the lock is no longer
    # importable — the named function is the interface).
    merge_edge(
        conn, source, target,
        basis=str(p.get("justification") or ""),
        actor=str(p.get("actor") or ""),
        run_id=str(p.get("run_id") or ""),
    )


# ── summary: dual form, machine zone (D8, spec §4.2) ──────────────────────
# R2 tier: LLM 是（上游）→ LLM-unique output → forced pre-image (invariant
# 10) in v2a; v2b 开关同样不触及 LLM 独一产出侧。

def _merge_summary(conn: sqlite3.Connection, vault: Path, p: dict) -> None:
    """Land the summary in the machine zone (spec §四: 机器区).

    - ``form: "cache"`` — ``index/summaries/<stem>-summary.md``: one slot per
      source doc, slot-overwrite (旧全文 = 该调用 pre-image, regenerable).
    - ``form: "report"`` — ``index/summaries/<date>_summary_<slug>.md``:
      independent file; per-assertion refs (non-empty + files exist, D8
      执行器结构校验); advisory title frame (「分析认为…」); never merged
      into user notes (记忆化 = 人的复制动作, §10 拍板记录).

    The v1 placement (next to the source doc in the user area) is retired:
    landing there would violate the user-area zero-write constraint.
    """
    refs = p.get("source_refs") or []
    if not refs:
        raise ValueError("summary proposal has no source_refs")
    src_rel = str(refs[0])
    src_fp = _vault_path(vault, src_rel)
    if not src_fp.is_file():
        raise ValueError(f"summary source file not found: {src_rel}")

    payload = p.get("payload") or {}
    form = payload.get("form")
    body = str(payload.get("body") or "").strip()
    stem = Path(src_rel).stem

    if form == "cache":
        if not body:
            raise ValueError("summary cache form requires a non-empty 'body'")
        out_rel = f"index/summaries/{stem}-summary.md"
        text = f"# {stem} summary\n\n{body}\n"
    elif form == "report":
        if not body:
            raise ValueError("summary report form requires a non-empty 'body'")
        assertions = payload.get("assertions")
        if not isinstance(assertions, list) or not assertions:
            raise ValueError("summary report form requires a non-empty 'assertions' list [{text, refs}]")
        # D8 执行器结构校验：refs 非空 + 文件存在（语义性支持度校验 = v2b 候选）。
        for i, a in enumerate(assertions):
            if not isinstance(a, dict):
                raise ValueError(f"summary assertion #{i} must be a dict {{text, refs}}")
            refs_i = a.get("refs")
            if not isinstance(refs_i, list) or not refs_i:
                raise ValueError(
                    f"summary assertion #{i} has empty refs — a report assertion "
                    "without source refs is rejected (D8)"
                )
            for r in refs_i:
                fp = _vault_path(vault, str(r))
                if not fp.is_file():
                    raise ValueError(
                        f"summary assertion #{i} refs a missing file: {r}"
                    )
        date = datetime.fromtimestamp(float(p.get("created_at") or 0)).strftime("%Y-%m-%d")
        out_rel = f"index/summaries/{date}_summary_{_slugify(stem)}.md"
        # Advisory 框架：标题固定，机器生成的新因果判断只以「假设」面目出现。
        text = f"# 分析认为\n\n{body}\n"
    else:
        raise ValueError(
            "summary payload requires 'form': 'cache' or 'report' "
            "(the v1 shape {body} without form is retired — D8 双形态)"
        )

    out_fp = vault / out_rel
    existed = out_fp.is_file()
    out_fp.parent.mkdir(parents=True, exist_ok=True)
    new_bytes = text.encode("utf-8")
    # 可逆层（P1）：summary = LLM 独一产出，槽覆盖强制 pre-image（不变量 10：
    # 旧全文即此 pre-image；报告型点态不可再生，pre-image 是唯一存档）。
    snap = capture(conn, vault, out_rel, "update" if existed else "create", "executor",
                   run_id=str(p.get("run_id") or ""))
    ledger.register(out_rel, "executor", vault, batch_id=str(p.get("run_id") or ""))
    atomic_write_bytes(out_fp, new_bytes)
    if snap is not None:
        finalize(conn, snap, hash_bytes(new_bytes))


# ── errata: direct edit of the target document's section ───────────────────
# (spec 2026-12-09-errata-direct-edit §3.2 adopt 直改分支——取代已退役的
# _merge_errata 卡物化。) adopt = 直改授权（人审闸门权重升级，§2-5）：修订
# 落进目标文档本身——全部读面（read_doc / web / 搜索 / MCP / FTS）落地即见
# 真，零注入层 / 零投影层 / 零面板依赖。卡机器（index/errata/ 物化、槽位
# 探针、frontmatter 法源）随模型退役。
#
# 三路路由（§3.2-0）：镜像区（pin 子树 ∪ 归档 frontmatter 兜底）→
# repo_pending（vault 侧零写——镜像现文会被下个归档周期蒸发，修订排队仓库
# 侧）；原生 → 直改路。原生路纪律（§3.2-1）：读 → 归一（normalize_doc，
# archive applier 单一源）→ 节级命中校验（section_current 仍唯一命中且现文
# 未漂移？miss/多命中/漂移 → conflict 零写）→ TOCTOU 复核（声明值重算，循
# archive.py rejected_toctou 先例）→ capture(op="update") pre-image →
# replace_section 替换（2026-12-22 契约双形态：带标题整换 / body-only 保留
# 标题行换正文——§3.3 修订记录）→ ledger.register 前置归因（batch_id=
# proposal:<id>）→ atomic_write 全文 → finalize。宁可不换不可错换（§3.3）：
# 任何校验失败 = 零写 + conflict，待人复审（re-adopt / reject / rebase，§3.6）。

def _mirror_by_pin(rel: str, vault: Path) -> str | None:
    """Pin-subtree mirror detection (spec §2-4 first member — 机械且权威):
    the target path sits inside some archive target's pinned dst subtree →
    mirror. Returns that pin's target (repo) name — the best-effort hint's
    repo half; None when no pin claims the path.

    archive_pins lives in index.db (observation state, rebuildable) while
    the executor's conn is the LEDGER connection — the pin read therefore
    opens index.db out-of-registry, closing-wrapped (R7 zero-tolerance
    shape). A missing index.db (fresh vault) simply has no pins yet."""
    idx_fp = vault / ".sync" / "index.db"
    if not idx_fp.is_file():
        return None
    with contextlib.closing(open_index_db(idx_fp)) as idx_conn:
        pins = archive_state.list_pins(idx_conn)
    for repo, roots in pins.items():
        if archive.dst_in_pin(rel, roots):
            return repo
    return None


def _mirror_by_frontmatter(raw: bytes) -> str | None:
    """Archive-frontmatter fallback (spec §2-4 second member — 保守路由):
    the doc carries the archive stamp (``archive_frozen`` or ``archive_repo``
    key present) but no pin claimed it → still a mirror. Returns the
    ``archive_repo`` name ('' when absent — the hint degrades to dst-only,
    best-effort); None when the doc is native (no stamp)."""
    fm, _body = archive.parse_frontmatter(raw.decode("utf-8", errors="replace"))
    if fm is None:
        return None
    if "archive_frozen" in fm or "archive_repo" in fm:
        return str(fm.get("archive_repo") or "")
    return None


def _apply_errata(conn: sqlite3.Connection, vault: Path, p: dict) -> str:
    """Direct-edit branch (spec 2026-12-09 §3.2) — replaces the retired
    ``_merge_errata`` card materialization.

    Returns the outcome status the executor framework advances ``adopted``
    to (two-stage mapping, §3.6):

    - ``merged`` — native hit: section_current still uniquely matches the
      document, the file is stable (TOCTOU clean), the section replaced per
      the 2026-12-22 contract (spec §3.3 revision note): heading-carrying
      revised → whole [标题行, 最后命中行] swap; body-only revised (the
      contract form — no heading line) → heading line + adjacent blank
      structure kept, body replaced (surrounding blanks preserved, §3.3).
      (applied merged into merged — spec 2026-12-11 §3.6 shared landed
      terminal.) Write sequence = snapshot pre-image (op="update" —
      direct edit modifies an EXISTING doc) → register-before-write
      (batch_id=``proposal:<id>`` — the revision-history surface joins
      change_log on that key; run_id already rides the proposal row) →
      atomic_write → finalize.
    - ``repo_pending`` — mirror zone (pin subtree ∪ frontmatter fallback):
      ZERO vault writes; the revision queues repo-side (best-effort hint:
      repo name + vault dst, logged). NO adopt-time hit-check (§2-3 — the
      mirror's current text is irrelevant to routing; vault-side edits would
      evaporate within one archive cycle).
    - ``conflict`` — miss / ambiguity / drifted section_current / TOCTOU
      mismatch / non-str section_revised: ZERO writes, human re-review
      (re-adopt / reject / rebase, §3.6). 宁可不换不可错换.

    Structural defects raise (framework taxonomy: ValueError / _MergeFailed
    → ``failed`` with reject_reason; old-form payloads without the new
    fields park per the §3.5 period-0 drain semantics)."""
    payload = p.get("payload") or {}
    target = str(payload.get("target") or "").strip()
    if not target:
        # 槽键法源缺失 = 结构畸形（旧记录无 target 字段——park 附可行动
        # 原因；绝不拿 refs[0] 猜 target：refs 是「矛盾双方」，哪方是被
        # 勘误文档是猜测，猜错 = 改错文档）。
        raise ValueError(
            "errata payload requires a non-empty 'target' "
            "(the document this erratum revises)"
        )
    section = payload.get("section")
    if not isinstance(section, str) or not section.strip():
        raise ValueError(
            "errata payload requires a non-empty string 'section' "
            "(document-level errata are no longer supported — spec "
            "2026-12-09 §3.1 开问 9; old-form payloads park per the §3.5 "
            "period-0 drain)"
        )
    if payload.get("section_revised") is None:
        raise ValueError(
            "errata payload requires 'section_revised' (the full revised "
            "section text applied on approval — pre-direct-edit payloads "
            "are retired)"
        )
    section_revised = payload["section_revised"]
    if not isinstance(section_revised, str) or not section_revised.strip():
        # 裁决 6（Task 2 carry）：schema 的 _nonblank 是类型宽的——123/
        # ["x"] 可过非空闸；空白串更是会整节抹除（错换）。executor 类型
        # + 内容自检：非串/空白绝不盲改，零写 + conflict（人复审；
        # conflict 留出口，failed 是终态死路）。
        logger.warning(
            "[executor] errata #%s section_revised unusable (%s) — "
            "conflict (zero writes; the schema's non-blank gate is "
            "type-lax)", p.get("id"), type(section_revised).__name__)
        return "conflict"
    section_current = payload.get("section_current")
    if not isinstance(section_current, str) or not section_current.strip():
        raise ValueError(
            "errata payload requires server-extracted 'section_current' "
            "(the proposal-time extraction is the hit-check anchor — a "
            "proposal without it must never blind-edit; re-propose)"
        )
    # 证据字段：写边界防御（schema 闸在提案期已验；触到用户内容前的最后一
    # 道闸复算——提案通道自身的闸纪律同形）。candidate 已退役（spec
    # 2026-12-11 §3.1）——不再读取；旧载荷携带的 candidate 是 extra 键，
    # 透传无感知。
    contradiction = str(payload.get("contradiction") or "").strip()
    rationale = str(payload.get("rationale") or "").strip()
    if not contradiction or not rationale:
        raise ValueError(
            "errata payload requires non-empty "
            "{contradiction, rationale}")
    excerpts = payload.get("excerpts")
    if not isinstance(excerpts, list) or len(excerpts) < 2:
        raise ValueError(
            "errata payload requires at least 2 excerpts "
            "[(path, quote, label)] — a single excerpt is a claim, not a "
            "contradiction"
        )
    for i, e in enumerate(excerpts):
        if not isinstance(e, dict):
            raise ValueError(
                f"errata excerpt #{i} must be a dict {{path, quote, label}}")
        if not str(e.get("path") or "").strip() or not str(e.get("quote") or "").strip():
            raise ValueError(
                f"errata excerpt #{i} requires non-empty 'path' and 'quote'")
        if not str(e.get("label") or "").strip():
            raise ValueError(
                f"errata excerpt #{i} requires a non-empty 'label'")

    refs = p.get("source_refs") or []
    if not refs:
        raise ValueError("errata proposal has no source_refs")

    # 路径守卫（写边界防御：target 是提案载荷串——模型可影响，成为写路径
    # 前必过共享 vault 路径守卫；越界 → typed park，绝不写 vault 外）。
    safe = safe_rel_path(target)
    if safe is None:
        raise _MergeFailed(f"illegal vault path: {target[:120]!r}")
    rel = safe.as_posix()
    fp = vault / safe

    # ── 目标探测（§3.2-0）：镜像区在前（零写），原生在后（直改）。 ──
    repo = _mirror_by_pin(rel, vault)
    raw: bytes | None = None
    if repo is None:
        try:
            raw = fp.read_bytes()
        except FileNotFoundError:
            raw = None  # 文档缺失：pin 未认领 → 原生 miss 路（下方）
        if raw is not None:
            fm_repo = _mirror_by_frontmatter(raw)
            if fm_repo is not None:
                repo = fm_repo
    if repo is not None:
        # ── repo_pending 路（§3.2-2）：vault 侧零写；修订排队仓库侧。
        # best-effort 提示 = repo 名 + vault dst（仓库相对路径 = 演进位，
        # 需 client 在 plan/apply 携带 src——新工作非既有能力，§2-4）。
        where = (f"repo '{repo}'" if repo
                 else "repo unknown (no archive_repo stamp)")
        logger.info(
            "[executor] errata #%s → repo_pending: mirror — %s, vault dst "
            "'%s'; revise repo-side, backflow auto-closes (spec §3.2-2)",
            p.get("id"), where, rel)
        return "repo_pending"

    # ── 原生路（§3.2-1）：读 → 归一 → 命中校验 → TOCTOU → capture →
    # 整节替换 → register 前置 → atomic_write → finalize。 ──
    if raw is None:
        logger.info(
            "[executor] errata #%s conflict: target document missing '%s' "
            "(drifted since proposal) — zero writes", p.get("id"), rel)
        return "conflict"
    try:
        content = raw.decode("utf-8")  # strict（F10 纪律：非 UTF-8 不得
        # 混入 span 抽取——与提案期抽取同纪律）
    except UnicodeDecodeError:
        logger.info(
            "[executor] errata #%s conflict: target '%s' is not UTF-8 "
            "(drifted since proposal) — zero writes", p.get("id"), rel)
        return "conflict"
    normalized = normalize_doc(content)

    hit = extract_unique_section(normalized, section)
    if hit is None:
        logger.info(
            "[executor] errata #%s conflict: section '%s' not found in '%s' "
            "(document drifted / heading-level drift) — zero writes",
            p.get("id"), section, rel)
        return "conflict"
    if isinstance(hit, Ambiguous):
        logger.info(
            "[executor] errata #%s conflict: section '%s' ambiguous in '%s' "
            "(multiple matches — better to leave it unreplaced than replace "
            "wrongly) — zero writes", p.get("id"), section, rel)
        return "conflict"
    current = section_text(normalized, hit)
    if current != normalize_doc(section_current):
        logger.info(
            "[executor] errata #%s conflict: section '%s' current text "
            "drifted since proposal in '%s' — zero writes",
            p.get("id"), section, rel)
        return "conflict"

    # TOCTOU 复核（循 rejected_toctou 先例，archive.py:537——声明值重算）：
    # 声明值 = 命中校验所读字节的 hash；写序列前重读比对——读与写之间文档
    # 被并发修改 → conflict 零写。窗口不可约零（复核后仍有 capture/register
    # 微窗）——snapshot pre-image 使任何损失可回滚，archive applier 同形。
    declared = hash_bytes(raw)
    try:
        current_bytes = fp.read_bytes()
    except FileNotFoundError:
        logger.info(
            "[executor] errata #%s conflict: target '%s' deleted between "
            "read and write — zero writes", p.get("id"), rel)
        return "conflict"
    if hash_bytes(current_bytes) != declared:
        logger.info(
            "[executor] errata #%s conflict: target '%s' modified between "
            "read and write (TOCTOU) — zero writes", p.get("id"), rel)
        return "conflict"

    # 写序列（§3.2-1d + 写纪律）：pre-image 先行（op="update"——直改改既有
    # 文档，裁决 5）→ register 前置（watcher 恰一行记账，归因到提案）→
    # atomic_write 全文 → finalize。batch_id=proposal:<id>（裁决 4：修订
    # 历史面 join 键；run_id 已在提案行上）。
    snap = capture(conn, vault, rel, "update", "executor",
                   run_id=str(p.get("run_id") or ""))
    new_text = replace_section(normalized, hit, section_revised)
    new_bytes = new_text.encode("utf-8")
    ledger.register(rel, "executor", vault, batch_id=f"proposal:{p['id']}")
    atomic_write_bytes(fp, new_bytes)
    if snap is not None:
        finalize(conn, snap, hash_bytes(new_bytes))
    return "merged"


# ── repo_pending 混合关单巡检（spec 2026-12-09 §3.2-2b/§3.6） ─────────────
#
# repo_pending 队列（镜像勘误：vault 侧零写，修订排队仓库侧）不得静默沉没
# （Review Focus #5）——本巡检是队列的落地信号 + 账龄面，三种出口：
#
# ① 回流命中：镜像现文唯一命中 section 且节文 == section_revised（归一后，
#    周围空行剥除参与匹配——§3.3 span 纪律）→ 仓库侧修订已落地回流 → 自动
#    关单 merged（repo_pending→merged，actor executor；零 vault 写——关单
#    只动状态。applied 已并入 merged，spec 2026-12-11 §3.6）。
# ② 落地信号（sha 变 + miss）：归档戳自洽（content_sha(剥离体) == frontmatter
#    archive_sha——applier tamper 不变量的同款判定：自洽 = 上次写入经归档
#    applier，无 vault 侧手改）且提案期 section_current 不再命中 = 文档在建
#    单后被 applier 重写过（回流，仓库动过）而修订文非逐字命中（人改写措辞/
#    改标题）→ 哨兵候选：不自动关单，WARNING 浮出待人确认。手改（戳不自洽 =
#    tampered）非落地信号——手改下个归档周期蒸发，落账龄路（宁可不关不可
#    错关，§3.3 纪律延伸）。
# ③ 账龄提醒：长龄（> REPO_PENDING_AGE_S 无 updated_at 起算）无落地信号 →
#    WARNING 浮出（TTL 不走窗——开问 7：真勘误不应静默消失，提醒不自动关单）。
#
# 人工关单出口（③ 的出口侧）在状态层：advance(repo_pending→rejected) 理由
# 必填（proposals.py 守卫——reject_reason 账本缺口同形修复，评审 must-fix
# #5）。repo 名经 pins/frontmatter 再导出（裁决 4：best-effort 提示 log-only
# 不落提案——巡检消费时再导出，不期待持久化提示字段）。


#: 账龄提醒阈值（秒）。7 天：哨兵心跳为每周（config 示例 cron 0 9 * * 1），
#: 一周无落地信号 = 首次提醒；阈值是提醒面不是关单方面（TTL 不走窗）。
REPO_PENDING_AGE_S = 7 * 86400


def _patrol_repo_pending(conn: sqlite3.Connection, vault: Path,
                         now_ts: float | None = None) -> dict:
    """repo_pending 混合关单巡检（spec §3.2-2b/§3.6；见段头注释三出口）。

    返回 ``{"closed": [id...], "candidates": [{id, repo, target}...],
    "aged": [{id, repo, target, age_days}...]}``——closed = 回流命中自动关单
    （已 advance merged）；candidates/aged = 浮出面（WARNING 日志 + 计数入
    summary，态留 repo_pending 待人）。``now_ts`` 可注入（账龄测试）。

    零 vault 写：巡检只读文档 + 动状态（与 repo_pending 路的零写纪律同侧）。
    单条记录的并发裁决失败（invariant 11——记录在扫描与关单间被人工移走）
    跳过不连坐；整段异常由 run_executor 的 fail-open 括号兜住（gc/egress
    同形）。"""
    now = now_ts if now_ts is not None else time.time()
    closed: list[int] = []
    candidates: list[dict] = []
    aged: list[dict] = []

    for p in scan(conn, status="repo_pending"):
        rec_id = p["id"]
        payload = p.get("payload") or {}
        target = str(payload.get("target") or "").strip()
        section = payload.get("section")
        section_revised = payload.get("section_revised")
        section_current = payload.get("section_current")

        # 文档读取 + repo 再导出（裁决 4——best-effort：pin 先、归档
        # frontmatter 兜底；读不到不阻塞账龄路）。
        repo: str | None = None
        content: str | None = None
        safe = safe_rel_path(target) if target else None
        if safe is not None:
            repo = _mirror_by_pin(safe.as_posix(), vault)
            try:
                raw = (vault / safe).read_bytes()
            except OSError:
                raw = None
            if raw is not None:
                if repo is None:
                    repo = _mirror_by_frontmatter(raw)
                try:
                    content = raw.decode("utf-8")  # strict（F10 纪律同侧）
                except UnicodeDecodeError:
                    content = None

        landing_closed = False
        landing_candidate = False
        if (content is not None and isinstance(section, str)
                and section.strip()):
            normalized = normalize_doc(content)
            # ① 回流命中（section_revised 可用才可判命中/落地——不可用的
            # 畸形记录不建候选：候选语义 = 「修订落地但被改写」，畸形记录
            # 走账龄路）。
            if isinstance(section_revised, str) and section_revised.strip():
                hit = extract_unique_section(normalized, section)
                # 命中判定（2026-12-22 用户裁定：revised = 节正文、不含
                # 标题行——spec §3.3 修订记录）：两侧剥标题行后比正文——
                # 节侧机械剥标题行（section_body_text；周围空行剥除参与
                # 匹配，§3.3 span 纪律）；revised 侧仅当首行是标题行且归一
                # 后等于 span 标题才剥标题行（带标题旧载荷兼容——与
                # replace_section 整换分支同一判定 revised_carries_heading，
                # adopt 落什么回流比什么；正文自身子标题不误剥）。旧比对
                # （节文含标题行 == revised 归一）对 body-only revised 永不
                # 命中 → repo_pending 永不自动关单，缺陷在此闭合。
                rev_body = None
                if hit is not None and not isinstance(hit, Ambiguous):
                    rev = normalize_doc(section_revised)
                    if revised_carries_heading(rev, hit.heading):
                        rev = "\n".join(rev.split("\n")[1:])
                    rev_body = rev.strip("\n")
                if (rev_body is not None
                        and section_body_text(normalized, hit) == rev_body):
                    try:
                        advance(conn, vault, rec_id, "merged",
                                actor="executor")
                    except ValueError as e:
                        # 并发裁决（invariant 11）：记录已被人工移走——人
                        # 赢，跳过本条（②/③ 也不再评估：候选/账龄语义以
                        # 在场 repo_pending 为前提）。
                        logger.info(
                            "[executor] repo_pending #%s auto-close skipped: "
                            "%s", rec_id, e)
                        continue
                    closed.append(rec_id)
                    landing_closed = True
                    logger.info(
                        "[executor] repo_pending #%s → merged: "
                        "backflow hit — repo-side revision landed verbatim "
                        "(auto-close, spec §3.2-2b; mirror '%s', repo '%s')",
                        rec_id, target, repo or "unknown")
                # ② 落地信号（sha 变 + miss → 候选，不自动关）。戳自洽 =
                # applier 写入（classify() tamper 不变量同款）；section_current
                # 不再命中 = 建单后文档被重写过（回流）→ 仓库动过而修订文
                # 非逐字命中 → 候选浮出。
                if not landing_closed:
                    fm, body = archive.strip_archive_layer(content)
                    base_sha = str((fm or {}).get("archive_sha") or "")
                    self_consistent = (
                        bool(fm) and bool(base_sha)
                        and archive.content_sha(body) == base_sha)
                    cur_usable = (isinstance(section_current, str)
                                  and section_current.strip())
                    if self_consistent and cur_usable:
                        cur_hit = extract_unique_section(normalized, section)
                        cur_still = (
                            cur_hit is not None
                            and not isinstance(cur_hit, Ambiguous)
                            and section_text(normalized, cur_hit)
                            == normalize_doc(section_current))
                        if not cur_still:
                            landing_candidate = True
                            candidates.append({"id": rec_id,
                                               "repo": repo or "",
                                               "target": target})
                            logger.warning(
                                "[executor] repo_pending candidate #%s: mirror "
                                "'%s' (repo '%s') backflowed but the revised "
                                "section misses — repo-side revision was "
                                "reworded/retitled; confirm or close manually "
                                "(NO auto-close, spec §3.2-2b)",
                                rec_id, target, repo or "unknown")

        # ③ 账龄提醒（无落地信号 + 长龄 → 浮出；TTL 不走窗——不自动关单，
        # 人工关单出口附理由，proposals.py 守卫）。
        if not landing_closed and not landing_candidate:
            age_s = now - (p.get("updated_at") or now)
            if age_s > REPO_PENDING_AGE_S:
                aged.append({"id": rec_id, "repo": repo or "",
                             "target": target,
                             "age_days": int(age_s // 86400)})
                logger.warning(
                    "[executor] repo_pending aged #%s: '%s' (repo '%s') "
                    "pending %sd with no landing signal — needs human attention "
                    "(close manually with reason, or let the revision land; "
                    "Review Focus #5 — never silently sink)",
                    rec_id, target, repo or "unknown",
                    int(age_s // 86400))

    return {"closed": closed, "candidates": candidates, "aged": aged}


# ── reminder: no-op merge, adopt 即 merged (D5, spec 2026-11-26 §3.5) ──────
# The delivery surface = the console notification card: the adopt action
# (human gate) IS the delivery moment. The executor's only job is to close
# the loop — run_executor's advance() to ``merged`` books the
# proposal_transitions state-ledger row. Zero file landing, zero DB writes
# by this handler; outside the privacy-aware table (surfaces no refs).

def _merge_reminder(conn: sqlite3.Connection, vault: Path, p: dict) -> None:
    """No-op merge (D5): the console notification card IS the delivery —
    the adopt action is the human gate and the delivery, so this handler
    lands nothing (docstring is the whole body). Its existence turns the
    old closed-loop break (adopted reminders stuck, re-erroring every
    cycle) into: adopted reminder → merged on the next cycle, booked by
    advance() in proposal_transitions."""


_HANDLERS = {
    "entity_index": _merge_entity_index,
    "relatedness": _merge_relatedness,
    "summary": _merge_summary,
    "errata": _apply_errata,
    "reminder": _merge_reminder,
}

# Handlers that render proposal refs into the machine zone (spec
# 2026-11-18 §2.3): only these receive ``privacy_dirs``.
_PRIVACY_AWARE = frozenset({"entity_index", "relatedness"})


# ── Entry point ──────────────────────────────────────────────────────────

def run_executor(vault_dir, conn: sqlite3.Connection,
                 privacy_dirs: tuple[str, ...] = ()) -> dict:
    """One executor cycle. Returns {"merged": n, "expired": n, "errors": [...],
    "repo_pending_applied": n, "repo_pending_candidates": n,
    "repo_pending_aged": n}. The ``repo_pending_applied`` key counts
    repo_pending→merged backflow closes — key NAME kept for the metrics
    consumers (applied merged into merged, spec 2026-12-11 §3.6).

    See the module docstring for the failure taxonomy. Handler return
    contract: a handler returning a NON-EMPTY STRING advances the record to
    THAT status (the errata direct-edit outcome — ``merged`` /
    ``repo_pending`` / ``conflict``, spec 2026-12-09 §3.2/§3.6); every other
    handler returns ``None`` → ``merged``. The ``merged`` count books every
    record processed to a non-error outcome (the outcome status lives on the
    record; ``errors`` stays the anomaly channel). ``reminder`` merges as a
    no-op (D5, spec 2026-11-26 §3.5: adopt 即 merged — the console
    notification card IS the delivery, zero landing). Retired v1 types
    (link / correction / archive) have no v2 handler: their adopted records
    are parked in ``failed`` with an actionable reason (human processes
    存量, no migration — spec §四).

    ``privacy_dirs`` (spec 2026-11-18 §2.3): the privacy dir list, passed
    to the merge handlers that surface refs into the machine zone
    (entity_index / relatedness). Empty tuple (default) = every handler
    behaves exactly as before the guard existed.
    """
    vault = Path(vault_dir)
    merged = 0
    errors: list[str] = []

    for p in scan(conn, status="adopted"):
        rec_id = p["id"]

        # Retired v1 verbs: no v2 handler. Park in failed (actionable reason)
        # instead of re-erroring every cycle — the human's queue, not ours.
        if p["type"] in RETIRED_TYPES:
            logger.warning(
                "[executor] retired type parked as failed #%s: type '%s' has no v2 handler",
                rec_id, p["type"],
            )
            advance(
                conn, vault, rec_id, "failed", actor="executor",
                reject_reason=(
                    f"type '{p['type']}' is retired in v2 (no executor handler) — "
                    "process manually: link → relatedness ledger; correction → "
                    "errata + human rebase; archive → human move"
                ),
            )
            continue

        handler = _HANDLERS.get(p["type"])
        try:
            if handler is None:
                # Unknown type: never silently swallowed (reminder now has
                # a no-op handler — this branch guards future verb additions).
                errors.append(f"proposal #{rec_id}: no handler for type '{p['type']}'")
                continue
            if privacy_dirs and p["type"] in _PRIVACY_AWARE:
                # Spec 2026-11-18 §2.3: bind the privacy list into the two
                # handlers that surface refs into the machine zone
                # (entity_index / relatedness); summary/errata are outside
                # the guard table and keep the 3-arg call.
                handler = functools.partial(handler, privacy_dirs=privacy_dirs)
            # Handler return contract (spec 2026-12-09 §3.2/§3.6): a
            # non-empty string return = the record's outcome status (the
            # errata direct-edit branch — merged / repo_pending /
            # conflict); None = the legacy single outcome (merged).
            result = handler(conn, vault, p)
            new_status = result if isinstance(result, str) and result else "merged"
            advance(conn, vault, rec_id, new_status, actor="executor")
            merged += 1
        except _MergeFailed as e:            # 已有：内容状态问题（old 缺失/多义等）
            logger.warning("[executor] merge failed #%s: %s: %s", rec_id, type(e).__name__, e)
            advance(conn, vault, rec_id, "failed", actor="executor", reject_reason=str(e)[:200])
        except Exception as e:
            if isinstance(e, ValueError):
                # 结构性校验错误 = 提案本身畸形（payload 缺失 / source_refs 空），非进程级崩溃
                logger.warning("[executor] merge failed (structural) #%s: %s: %s", rec_id, type(e).__name__, e)
                advance(conn, vault, rec_id, "failed", actor="executor", reject_reason=str(e)[:200])
            else:
                # 环境/进程级（磁盘、DB 锁）：提案无辜，留 adopted 重试
                logger.warning("[executor] merge error #%s: %s: %s", rec_id, type(e).__name__, e)
                errors.append(f"proposal #{rec_id}: {type(e).__name__}: {e}")

    # repo_pending 混合关单巡检（spec 2026-12-09 §3.2-2b/§3.6）：回流命中
    # 自动关单 / sha 变 miss 候选 / 长龄账龄提醒——队列不得静默沉没（Review
    # Focus #5）。fail-open 括号（gc/egress 同形）：巡检异常不砸合并周期，
    # 入 errors 异常通道。
    try:
        patrol = _patrol_repo_pending(conn, vault)
    except Exception as e:
        logger.warning("[executor] repo_pending patrol error: %s: %s",
                       type(e).__name__, e)
        errors.append(f"repo_pending patrol: {type(e).__name__}: {e}")
        patrol = {"closed": [], "candidates": [], "aged": []}

    expired = expire_overdue(conn, vault)

    # Retention sweep (P1, spec D18): reclaim superseded pre-images (and
    # delete-class rows past the 30-day window); never the live slot of a
    # file (spec invariant 2). Best-effort: a GC failure must not break the
    # merge cycle — gc() itself guards, this keeps the belt on the braces.
    try:
        gc(conn, vault)
    except Exception:
        logger.warning("[executor] snapshot gc failed", exc_info=True)

    # Egress retention (spec 2026-11-18 §3.6): 90-day rolling window, swept
    # on the same station as the snapshot GC (both are ledger.db housekeeping
    # on this connection). Best-effort, same brace: a failed prune must never
    # dent the merge summary — the audit feed is not the merge cycle's
    # dependency (fail-open, redline-7 ledger discipline).
    try:
        egress_sql.prune(conn, time.time() - 90 * 86400)
    except Exception:
        logger.warning("[executor] egress prune failed", exc_info=True)

    # repo_pending_applied = repo_pending→merged 回流关单计数——键名沿用
    # （metrics 消费者不动；applied 已并入 merged，spec 2026-12-11 §3.6）。
    return {"merged": merged, "expired": expired, "errors": errors,
            "repo_pending_applied": len(patrol["closed"]),
            "repo_pending_candidates": len(patrol["candidates"]),
            "repo_pending_aged": len(patrol["aged"])}
