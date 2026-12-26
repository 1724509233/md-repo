"""The propose tool family: the agent's only write path into the proposal
channel (v2a), split by proposal type (spec 2026-11-26, D1).

One strongly typed tool per verb — ``propose_entity_index`` /
``propose_relatedness`` / ``propose_summary`` / ``propose_errata`` /
``propose_reminder``. The old single ``propose`` tool is gone (D1, no
redirect stub); the retired-verb redirects moved to
``services/proposal_schema.RETIRED_REDIRECTS`` for the MCP channel only —
this surface never references them (D6).

Each tool's ``payload`` argument is the type's pydantic sub-model from
``services/proposal_schema`` — malformed payloads are caught at the L1
pydantic layer. ``actor`` and ``run_id`` stay *trusted stamps* injected via
ToolContext by the runner (spec §三.3.1): the model can neither claim an
identity nor forge a batch id.

``_execute`` sequence (identical across the family):

1. privilege — when the context carries a role verb whitelist (``ctx.verbs``,
   from the bgagent config ``verbs:`` field), this tool's type must be in it;
   the error lists the allowed verbs so the model can self-correct. (The
   bgagent registration pre-filters tools by verbs ∩ family, so this gate
   only backs up direct-call surfaces — double insurance, spec §3.2.)
2. source_refs gate (``check_source_refs`` — per-type wording, verbatim).
3. payload preparation (``_prepare_payload`` hook) — default pass-through;
   the errata override extracts ``section_current`` server-side from the
   target document (spec 2026-12-09 §3.1 开问 6: the agent never transcribes
   it). A ``str`` return is a structural reject: verbatim to the caller,
   zero DB/disk.
4. success — insert the record (pending) → process (processing →
   adopted/awaiting_review per the authorization tier). v2a (D25): the
   proposal channel lands no file — the DB record + proposal_transitions
   rows are the whole state.

Payload pass-through: the model_dump() of a validated sub-model equals the
input dict key-for-key (every sub-model is ``extra="allow"`` with strict
isinstance-style scalar validators — nothing is coerced), so entry-level
extra keys (abort-analyzer's per-entry fields) land unchanged. Title
normalization moved into ``services.proposals.create`` (spec §3.1) — the
tool passes the raw argument.
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from ...services.proposal_schema import (ErrataPayload, EntityIndexPayload,
                                         RelatednessPayload, ReminderPayload,
                                         SummaryPayload)
from .tool import Tool, ToolContext


class _ProposeArgsBase(BaseModel):
    """Common arguments (payload is declared per type). title 必填:
    归一由 create() 兜（services/proposal_schema.normalize_title）."""
    title: str = Field(
        description=(
            "Short human-readable title for the proposal card: one line, "
            "≤80 chars (extra is silently truncated); blank/multi-line input "
            "is soft-normalized (first non-empty line, stripped) — never "
            "rejected"
        ),
    )
    source_refs: list[str] = Field(
        default_factory=list,
        description="Vault-relative paths of the notes this proposal is based on",
    )
    justification: str = Field(
        default="", description="Why this proposal is warranted (card body; human-readable)"
    )


class ProposeEntityIndexArgs(_ProposeArgsBase):
    """Propose an entity-index entry (auto tier: lands in index/entities.md)."""
    payload: EntityIndexPayload = Field(
        description="{entity: <name>, attrs: {field: scalar value}} — attrs "
                    "values are scalars (str/int/float/bool), never prose or "
                    "nested data (D7)",
    )


class ProposeRelatednessArgs(_ProposeArgsBase):
    """Propose a machine relation (auto tier: lands as a relatedness DB edge)."""
    payload: RelatednessPayload = Field(
        description="{target: <note path>} — the note this one relates to",
    )


class ProposeSummaryArgs(_ProposeArgsBase):
    """Propose a summary (review tier: a human adopts it)."""
    payload: SummaryPayload = Field(
        description=(
            "{form: 'cache'|'report', body: <summary text>, "
            "assertions?: [{text, refs: [vault paths]}] for form='report' "
            "(every report assertion carries its own source refs, D8)}"
        ),
    )


class ProposeErrataArgs(_ProposeArgsBase):
    """Propose a section revision (review tier; the revised text is applied
    to the document on approval)."""
    payload: ErrataPayload = Field(
        description=(
            "{target: <document path this erratum revises>, section: <heading "
            "within the document — required non-empty; document-level errata "
            "are no longer supported>, section_revised: <full revised text "
            "applied on approval>, contradiction, excerpts: [{path, quote, "
            "label}] (at least 2, one per contradicting passage — every "
            "excerpt carries its own non-empty label), rationale} — do NOT "
            "supply section_current: the server extracts the current section "
            "text from the document at proposal time (any supplied value is "
            "overridden); the section must exist uniquely in the target or "
            "the proposal is rejected. "
            "section_revised = 干净终稿 (clean final text): the full revised "
            "section text exactly as it should read in the document — the "
            "executor applies it verbatim on adopt, so it must contain NO "
            "audit residue: no errata narration, no date stamps (日期戳), no "
            "source disputes, no 「原记 X」-style traces of the correction "
            "process. Route provenance by shape instead: verbatim passages "
            "go to excerpts ({path, quote, label}); source narrative / "
            "reconciliation conclusions go to justification (the top-level "
            "parameter — the review body). contradiction = the contradiction "
            "in one sentence; rationale = the judgment basis. Date stamps "
            "and errata meta-narrative belong in NO field — the proposal "
            "ledger (created_at + state transitions) carries the audit "
            "itself."
        ),
    )


class ProposeReminderArgs(_ProposeArgsBase):
    """Propose a reminder (review tier: an addition to the person's life)."""
    payload: ReminderPayload = Field(
        description="{body: <reminder text>}",
    )


class _ProposeToolBase(Tool):
    """Shared propose-tool skeleton: verbs gate → source_refs gate → payload
    preparation → create + process. Subclasses declare ``name =
    'propose_<type>'`` + the matching ``proposal_type`` + their args model."""

    proposal_type: str
    permission = "allow"

    def _prepare_payload(self, args, ctx: ToolContext) -> dict | str:
        """Hook between the gates and create(): type-specific payload prep.

        Default = pass-through (the validated payload dict via model_dump —
        extra keys land unchanged). A ``str`` return is a structural reject:
        verbatim to the caller, zero DB/disk. The errata subclass overrides
        for server-side section_current extraction (spec 2026-12-09 §3.1).
        """
        return args.payload.model_dump()

    def _execute(self, args, ctx: ToolContext) -> str:
        # 1. privilege (role verb whitelist; None = unrestricted channel)
        if ctx.verbs is not None and self.proposal_type not in ctx.verbs:
            return (f"Error: your role cannot propose '{self.proposal_type}'. "
                    f"Allowed proposal types for this role: {', '.join(ctx.verbs)}. "
                    f"Propose only within your role's verbs.")

        # 2. source_refs gate (per-type wording, verbatim contract)
        from ...services.proposal_schema import check_source_refs
        err = check_source_refs(self.proposal_type, list(args.source_refs))
        if err is not None:
            return err

        # 3. payload preparation (type hook; the errata override extracts
        #    section_current server-side — a reject string short-circuits
        #    before any DB touch)
        prepared = self._prepare_payload(args, ctx)
        if isinstance(prepared, str):
            return prepared

        # 4. Success path: DB unavailable → error, nothing on disk.
        from ...services.proposals import create, process_proposal

        conn = ctx.ledger_conn
        if conn is None:
            return "Error: proposal database unavailable (server DB not initialized)"

        actor = ctx.write_source or "agent"
        try:
            rec = create(
                conn, ctx.vault_dir, self.proposal_type, actor, ctx.run_id,
                list(args.source_refs), args.justification,
                prepared, title=args.title,
            )
            final = process_proposal(conn, ctx.vault_dir, rec["id"], actor=actor)
        except ValueError as e:
            return f"Error: {e}"

        ctx.last_meta = {"id": rec["id"], "status": final["status"]}
        # id 寻址（spec 2026-12-07 退役：relpath 列已删——结果串无路径，
        # 卡片经控制台列表/通知深链按 id 可达）
        return f"proposal #{rec['id']} created (status: {final['status']})"


# ── The five family members (registration order = verb-table order) ──────

class ProposeEntityIndexTool(_ProposeToolBase):
    name = "propose_entity_index"
    proposal_type = "entity_index"
    args_model = ProposeEntityIndexArgs


class ProposeRelatednessTool(_ProposeToolBase):
    name = "propose_relatedness"
    proposal_type = "relatedness"
    args_model = ProposeRelatednessArgs


class ProposeSummaryTool(_ProposeToolBase):
    name = "propose_summary"
    proposal_type = "summary"
    args_model = ProposeSummaryArgs


class ProposeErrataTool(_ProposeToolBase):
    name = "propose_errata"
    proposal_type = "errata"
    args_model = ProposeErrataArgs

    def _prepare_payload(self, args, ctx: ToolContext) -> dict | str:
        """Server-side section_current extraction (spec 2026-12-09 §3.1 开问 6):
        the stored payload's current-section text comes from the target
        document via the shared ``prepare_errata_payload`` (the same single
        implementation the MCP channel uses — identical reject shape), never
        from the model. A structural reject (section missing/ambiguous/target
        unreadable) short-circuits before create() — no proposal without
        section_current is ever created."""
        from ...vault.orchestration.errata_span import prepare_errata_payload
        return prepare_errata_payload(ctx.vault_dir, args.payload.model_dump())


class ProposeReminderTool(_ProposeToolBase):
    name = "propose_reminder"
    proposal_type = "reminder"
    args_model = ProposeReminderArgs
