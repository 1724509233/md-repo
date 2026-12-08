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
4. Return ``{"merged": n, "expired": n, "errors": [str, ...]}``.

Handler coverage (v2 verb table, spec §四):

- ``entity_index`` — upsert a ``## entity`` section into ``index/entities.md``
  (structured attrs, D7: fields not prose; machine zone).
- ``relatedness`` — insert/refresh one edge row in the ``relatedness`` table
  (DB-only, D9: zero file landing; the state transition ledger suffices).
- ``summary`` — dual form (D8): cache ``index/summaries/<stem>-summary.md``
  (slot, regenerable) / report ``index/summaries/<date>_summary_<slug>.md``
  (independent file, per-assertion refs validated for non-emptiness and
  existence, advisory title frame, never merged into user notes).
- ``errata`` — 裁决书 card ``index/errata/<stem>[--<section-slug>].md``
  (D6 + spec 2026-12-04 §6.1/§6.2: slot key (target, section) — 同节拒 /
  异节并存; frontmatter target/section/errata_on = 抽取法源; 裁决先行,
  the original text is never touched, no pointer added).
- ``reminder`` — no-op merge (D5, spec 2026-11-26 §3.5: adopt 即 merged).
  The console notification card IS the delivery — zero file landing; the
  handler exists only so the cycle advances the record to ``merged``.

Snapshot tiers (D12: machine-zone snapshots default OFF in v2b; LLM-unique
output forced ON in v2a — R2): every handler here runs the forced capture
pattern (capture before write → finalize after). v2b will gate the
*regenerable* handlers (``entity_index``) behind the config switch; no
switch exists in v2a (all forced on). Relatedness inserts no file, so it
has nothing to capture.

Merge handlers register the write as source="executor" with the run's
batch_id (ledger.register); the watcher consumer then ledgeres the file row
via ``apply_change`` (exactly one row, correctly attributed — the writer
never calls ``apply_change`` itself). Relatedness lands zero files (D9 +
D25): no file write, no file ledger row — the advance() state-ledger row
(proposal_transitions) is this handler's state record.

Failure taxonomy:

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

import functools
import logging
import re
import sqlite3
import time
from datetime import date, datetime
from pathlib import Path

import yaml

from ..services import ledger
from ..core.privacy import is_privacy
from ..services.proposals import RETIRED_TYPES, advance, expire_overdue, scan
from ..services.snapshots import capture, finalize, gc, hash_bytes
from ..vault.db import egress_sql
from ..vault.db.relatedness import merge_edge, pair_ignored
from ..vault.fs.vault_ops import atomic_write_bytes, safe_rel_path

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


# ── errata: 裁决书 card, machine zone (D6 + spec 2026-12-04 §6.1/§6.2) ────
# 单闸门：人 adopt = 确认，卡才落地（物化 = 确权）。落地后系统对该卡只读：
# merged 记录永不重跑 handler，所以「不重合并」即「只读」。原文永不改、
# 不加指针（D6：机器指出伤口，缝合线由人画）。槽键 (target, section)：
# 同节重复裁决拒收（v2a 原始意图保住），不同节并存（部分失效常态化）。

def _merge_errata(conn: sqlite3.Connection, vault: Path, p: dict) -> None:
    """Render the §6.2 裁决书 card into ``index/errata/``.

    Slot key = ``(target, section)`` (spec §6.1): the card lands at
    ``<stem>.md`` (document-level, section empty) or
    ``<stem>--<section-slug>.md`` (section-level) — same stem different
    sections don't collide; different sections coexist, 同节重复裁决拒绝.
    The slot pre-check is a FILESYSTEM probe (the card file itself is the
    法源 — the ``errata_index`` projection can lag the write, and a stale
    projection row must not block the delete-the-old-card exit).

    The materialized card carries frontmatter (``target`` / ``section`` /
    ``errata_on`` — the extraction 法源, spec §6.1; ``errata_on`` = 物化日,
    the real date the materialization runs — never an invented one) and the
    裁决书 body: 裁决先行 (现行值 + 确权日期 + 依据), the original
    contradiction excerpts demoted to evidence appendix. The candidate is
    annotated ``candidate, by: <actor>`` (invariant 7: 候选是待人署名的
    草稿) — never a silent assertion."""
    payload = p.get("payload") or {}
    target = str(payload.get("target") or "").strip()
    if not target:
        # 槽键法源缺失 = 结构畸形（旧记录无 target 字段——park 附可行动
        # 原因；绝不拿 refs[0] 猜 target：refs 是「矛盾双方」，哪方是被
        # 勘误文档是猜测，猜错 = 卡挂错文档）。
        raise ValueError(
            "errata payload requires a non-empty 'target' "
            "(the document this erratum adjudicates)"
        )
    section = payload.get("section")
    section = section.strip() if isinstance(section, str) else ""
    contradiction = str(payload.get("contradiction") or "").strip()
    candidate = str(payload.get("candidate") or "").strip()
    rationale = str(payload.get("rationale") or "").strip()
    if not contradiction or not candidate or not rationale:
        raise ValueError("errata payload requires non-empty {contradiction, candidate, rationale}")
    excerpts = payload.get("excerpts")
    if not isinstance(excerpts, list) or len(excerpts) < 2:
        raise ValueError(
            "errata payload requires at least 2 excerpts "
            "[(path, quote, label?)] — a single excerpt is a claim, not a contradiction"
        )
    for i, e in enumerate(excerpts):
        if not isinstance(e, dict):
            raise ValueError(f"errata excerpt #{i} must be a dict {{path, quote, label?}}")
        if not str(e.get("path") or "").strip() or not str(e.get("quote") or "").strip():
            raise ValueError(f"errata excerpt #{i} requires non-empty 'path' and 'quote'")

    refs = p.get("source_refs") or []
    if not refs:
        raise ValueError("errata proposal has no source_refs")
    actor = str(p.get("actor") or "")
    # errata_on = 物化日：唯一法源是物化时刻（真实日期，绝不造——与抽取
    # 面「缺 errata_on → NULL」同哲学：日期只来自事实）。
    errata_on = date.today().isoformat()

    stem = Path(target).stem
    # M4b 防御（memory-pipeline spec §3 errata 契约，评审 M4）：target 含
    # Windows/POSIX 非法文件名字符（典型：abort_log 章误居 target 位 →
    # "abort_log:123"）→ _MergeFailed park。无此防御则 atomic_write 抛
    # OSError 走「环境/进程级」分支 → 提案永驻 adopted 每周期重报错（毒环）。
    # Task 3 起文件名源自 target（槽键法源）——防御随 target 走。
    if re.search(r'[:\\/?*"><|"]', stem):
        raise _MergeFailed(
            f"errata stem {stem!r} contains illegal filename chars — "
            "target must be a real vault path (the abort_log "
            "provenance stamp is never the target)"
        )

    # 槽键 (target, section)（spec §6.1）：文件名 = <stem>.md（文档级）/
    # <stem>--<section-slug>.md（节级）。D23/#C1 (debt #2, invariant 7 —
    # 生成类动词合规): a materialized errata card is confirmed content
    # (adopted = 确权) — system read-only after materialization.
    # Re-adopting into the occupied slot would silently destroy confirmed
    # content; reject instead. The raise goes BEFORE capture(): no
    # pre-image slot consumed, no file write, no snapshots row (the
    # occupied card's pre-image stays the recovery credential).
    # run_executor's ValueError branch then parks the record in failed
    # with reject_reason = this message; it stays ≤200 chars so the human
    # exit (delete the old card → re-materialize) survives str(e)[:200].
    rel = (f"index/errata/{stem}.md" if not section
           else f"index/errata/{stem}--{_slugify(section, 'section')}.md")
    fp = vault / rel
    if fp.is_file():
        raise ValueError(
            f"errata slot occupied: {rel} is a materialized card "
            "(read-only after adoption). Exit: delete the old card, "
            "then re-adopt to re-materialize. v2b unique names "
            "auto-resolve (D23)."
        )
    fp.parent.mkdir(parents=True, exist_ok=True)

    # 裁决书模板（§6.2）：裁决先行——现行值（candidate）+ 确权日期 +
    # 依据（source_refs wikilink，去重保序——矛盾双方的溯源全携带）在
    # 矛盾摘录之前；原摘录降为证据附录（保留供人工核对锚漂移，§6.2）。
    # 提案卡形态（surface 矛盾+候选值）不变，物化时收敛于此。
    basis = "、".join(f"[[{r}]]" for r in dict.fromkeys(str(r) for r in refs))
    lines = [
        "## 裁决",
        "",
        f"⚠️ 本节已过时。现行：{candidate}（确权于 {errata_on}，依据 {basis}）",
        "",
        "## 矛盾", contradiction, "",
    ]
    letters = "ABCDEFGH"
    for i, e in enumerate(excerpts):
        path = str(e["path"]).strip()
        label = str(e.get("label") or "").strip()
        quote = str(e["quote"]).strip()
        where = f"{path} {label}" if label else path
        # 摘录编号：前八条 A–H；第 9 条起数字兜底（9、10、…）——裸
        # letters[i] 会越界 IndexError，压垮合法（虽冗长）矛盾的物化。
        tag = letters[i] if i < len(letters) else str(i + 1)
        lines.append(f"摘录 {tag}（{where}）：{quote}")
    lines += ["", f"## 候选读法（candidate, by: {actor}）", candidate, "",
              "## 理由", rationale, ""]

    # frontmatter（spec §6.1 法源形态）：target/section/errata_on——写面与
    # 抽取面（Task 2，``supersession._frontmatter`` 同款块）同一约定；
    # yaml.safe_dump 房规（runner 报告卡先例：allow_unicode + 保序；
    # ISO 日期串被引号携带——抽取面 str/date 两形态同归一）。
    fm = {"target": target, "section": section, "errata_on": errata_on}
    new_bytes = (f"---\n{yaml.safe_dump(fm, allow_unicode=True, sort_keys=False)}---\n\n"
                 + "\n".join(lines)).encode("utf-8")
    # 可逆层（P1）：勘误卡 = LLM 独一产出（矛盾措辞/候选读法），强制
    # pre-image（不变量 10）。槽位空由上面的 pre-check 保证 → op "create"。
    snap = capture(conn, vault, rel, "create", "executor",
                   run_id=str(p.get("run_id") or ""))
    ledger.register(rel, "executor", vault, batch_id=str(p.get("run_id") or ""))
    atomic_write_bytes(fp, new_bytes)
    if snap is not None:
        finalize(conn, snap, hash_bytes(new_bytes))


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
    "errata": _merge_errata,
    "reminder": _merge_reminder,
}

# Handlers that render proposal refs into the machine zone (spec
# 2026-11-18 §2.3): only these receive ``privacy_dirs``.
_PRIVACY_AWARE = frozenset({"entity_index", "relatedness"})


# ── Entry point ──────────────────────────────────────────────────────────

def run_executor(vault_dir, conn: sqlite3.Connection,
                 privacy_dirs: tuple[str, ...] = ()) -> dict:
    """One executor cycle. Returns {"merged": n, "expired": n, "errors": [...]}.

    See the module docstring for the failure taxonomy. ``reminder`` merges
    as a no-op (D5, spec 2026-11-26 §3.5: adopt 即 merged — the console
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
            handler(conn, vault, p)
            advance(conn, vault, rec_id, "merged", actor="executor")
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

    return {"merged": merged, "expired": expired, "errors": errors}
