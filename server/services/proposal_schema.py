"""Proposal payload schema — the single source for the five v2 verb shapes.

Spec 2026-11-26 §3.1 (proposal-tools-by-type split). Lives in the services
layer (NOT inside ``server.agent.tools``) because the MCP channel consumes it
directly (D2) and may not import the tool layer upward.

Dual-source note (spec §7.4, v2a §5.2): the executor's merge-time structural
re-validation (``server/bgagent/executor.py`` ``_merge_*``) is the *planned*
second layer of the two-layer design and is deliberately NOT merged into this
module in this phase. This module owns the write-entry validation only.

Pass-through contract [r1 P0-2, 违者必炸级]: on success ``parse_payload``
returns the **exact dict object passed in** — it never re-serializes through
``model_dump()``. Entry-level extra keys (abort-analyzer's per-entry fields,
see ``server/prompts/abort-analyzer.md`` 「校验器不拦多余键」) and the current
「原样 dict 落库」 behavior are load-bearing; every sub-model is
``extra="allow"`` and every scalar check is an isinstance-style validator with
the strict ``_scalar_error`` semantics (bool checked first; ``"42"`` is NOT
coerced to int, ``1`` is not a str — no lax conversion anywhere).

Error-message contract [r1 P2-1]: every error string is VERBATIM the current
``propose.py::_validate_payload`` wording. The only behavior change (备案 in
spec §3.1): the source_refs check moved uniformly ahead of payload
validation, so a multi-defect input may surface a different first error than
before (single-defect inputs — the pinned cases — are identical).
"""
from __future__ import annotations

from typing import Any

from pydantic import (BaseModel, ConfigDict, Field, ValidationError,
                      field_validator, model_validator)

# ── Title normalization (migrated verbatim from propose.py) ───────────────
#
# services/proposals.create() calls this on its ``title`` argument: the
# contract is now 「create 收原料并归一」 — with MCP bypassing the tool layer
# this is the single choke point covering both channels.

_TITLE_MAX = 80


def normalize_title(raw: str) -> str:
    """Soft title normalization (plan 2026-11-26), behavior unchanged.

    ``\\r\\n``/``\\r`` → ``\\n``, then the first line whose ``strip()`` is
    non-empty (else ``""``), stripped, hard-truncated to 80 chars — no
    ellipsis. Never raises, never rejects: a blank title lands as ``""``
    and the read-side display_title fallback chain covers it. The 80-char
    truncation is silent to the model (the Field description states it).
    """
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:_TITLE_MAX]
    return ""


# ── Retired-verb redirects (D6 / [r1 P0-3]) ───────────────────────────────
#
# Operational redirects for the three retired v1 verbs (spec §四 "退役三件"):
# checked BEFORE the envelope so the client learns the replacement, not just
# the ban. External MCP surface only: the internal tool family has no retired
# entry at all (D6 — the tool surface never references this dict).

RETIRED_REDIRECTS = {
    "link": (
        "The 'link' verb is retired (v2). Machine relations go to the relatedness "
        "ledger (DB), never into user files — the in-note 'related' block is "
        "obsolete. Use propose(type='relatedness', payload={'target': <note path>}) "
        "instead; the agent sees the suggestion layer, the user decides."
    ),
    "correction": (
        "The 'correction' verb is retired (v2). To surface a contradiction, "
        "use propose(type='errata', ...): a section-revision proposal "
        "{target, section, section_revised, contradiction, rationale, "
        "excerpts} that a human reviews; on adopt the executor directly "
        "edits the target document's section (spec 2026-12-09 §3.2). "
        "Free-form user-text rewriting outside the proposal channel remains "
        "the human-only 'rebase' operation."
    ),
    "archive": (
        "The 'archive' verb is retired (v2). Automation never moves user files — "
        "archiving is a human act (drag in Obsidian). The sentinel role reports "
        "read-only ('N docs untouched for 90d, suggest archiving'); it proposes "
        "nothing."
    ),
}


# ── Error-message constants (verbatim from the old _validate_payload,
#    stored WITHOUT the "Error: " prefix; parse_payload/check_source_refs
#    return the prefixed string) ──────────────────────────────────────────

_E_EI_NOT_DICT = "entity_index requires a payload dict {entity, attrs}"
_E_EI_ENTITY = "entity_index payload requires a non-empty 'entity' field"
_E_EI_V1_SHAPE = (
    "entity_index payload must use the structured shape "
    "{entity, attrs: {field: value}} — the v1 prose shape "
    "{entity, value} is rejected (D7: values are fields, not narrative)"
)
_E_EI_ATTRS = "entity_index payload requires a non-empty 'attrs' dict {field: scalar value}"

_E_REL_TARGET = "relatedness requires a payload with a non-empty 'target' (the note this one relates to)"

_E_SUM_NOT_DICT = "summary requires a payload dict with 'form' and 'body'"
_E_SUM_CACHE_BODY = "summary cache form requires a non-empty 'body' (the summary text)"
_E_SUM_REPORT_BODY = "summary report form requires a non-empty 'body'"
_E_SUM_ASSERTIONS = (
    "summary report form requires a non-empty 'assertions' list "
    "[{text, refs}] — every assertion carries its own source refs (D8)"
)
_E_SUM_FORM = "summary payload requires 'form': 'cache' or 'report'"

_E_ERR_NOT_DICT = ("errata requires a payload dict "
                   "{target, contradiction, excerpts: [{path, quote, label}], "
                   "rationale}")
_E_ERR_EXCERPTS = (
    "errata payload requires 'excerpts': a list of at least 2 "
    "entries [{path, quote, label}] — one per contradicting passage "
    "(a single excerpt is a claim, not a contradiction)"
)

_E_REM_BODY = "reminder requires a payload with a non-empty 'body' (the reminder text)"

_SR_MSGS = {
    "entity_index": "entity_index requires at least one source_ref (the user note the entity is drawn from)",
    "relatedness": "relatedness requires at least one source_ref (the note the relation is observed from)",
    "summary": "summary requires at least one source_ref (the note being summarized)",
    "errata": ("errata requires at least one source_ref (both sides of the "
               "contradiction — a contradiction card without provenance cannot be reviewed)"),
}

# reminder is the sole verb that does not require source_refs (spec §3.1).
SOURCE_REF_REQUIRED = frozenset({"entity_index", "relatedness", "summary", "errata"})


def _nonblank(v) -> bool:
    """Original truthiness shape: ``str(v or "").strip()``.

    Reproduces the old ``str(payload.get(k) or "").strip()`` gate exactly —
    a check, never a coercion (the raw value is what lands).
    """
    return bool(str(v or "").strip())


def _scalar_error(k: str, v) -> str | None:
    """D7: entity attrs values must be scalars (field: value), never prose.

    Strict isinstance semantics (bool BEFORE int — bool is an int subclass):
    ``"42"`` is a str, not an int; nested structures are named by their type.
    Returns the prefixless message or None.
    """
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return None
    if isinstance(v, str):
        if not v.strip():
            return (f"entity_index payload attrs['{k}'] must be a non-empty scalar "
                    "(prose values are forbidden — attrs are fields, not narrative)")
        return None
    return (
        f"entity_index payload attrs['{k}'] must be a scalar "
        f"(str/int/float/bool), got {type(v).__name__} — nested structures and "
        "prose are forbidden (D7: attrs are fields, not narrative)"
    )


# ── Payload sub-models (extra="allow": unknown keys pass through to the DB) ─

class EntityIndexPayload(BaseModel):
    """``{entity, attrs: {field: scalar}}``; the v1 prose shape {entity,
    value} is rejected (D7)."""
    model_config = ConfigDict(extra="allow")

    entity: Any = Field(default=None, validate_default=True)
    attrs: Any = Field(default=None, validate_default=True)

    @model_validator(mode="before")
    @classmethod
    def _reject_v1_prose_shape(cls, data):
        if isinstance(data, dict) and "value" in data and "attrs" not in data:
            raise ValueError(_E_EI_V1_SHAPE)
        return data

    @field_validator("entity", mode="before")
    @classmethod
    def _check_entity(cls, v):
        if not _nonblank(v):
            raise ValueError(_E_EI_ENTITY)
        return v

    @field_validator("attrs", mode="before")
    @classmethod
    def _check_attrs(cls, v):
        if not isinstance(v, dict) or not v:
            raise ValueError(_E_EI_ATTRS)
        for k, val in v.items():
            err = _scalar_error(str(k), val)
            if err is not None:
                raise ValueError(err)
        return v


class RelatednessPayload(BaseModel):
    """``{target}`` — the note this one relates to."""
    model_config = ConfigDict(extra="allow")

    target: Any = Field(default=None, validate_default=True)

    @field_validator("target", mode="before")
    @classmethod
    def _check_target(cls, v):
        if not _nonblank(v):
            raise ValueError(_E_REL_TARGET)
        return v


class SummaryPayload(BaseModel):
    """``{form: 'cache'|'report', body, assertions?}``. The form discrimination
    lives in ONE model_validator (spec [r1 P2-4]: not a discriminated union —
    pydantic is a transitive dep, no union machinery for it)."""
    model_config = ConfigDict(extra="allow")

    form: Any = None
    body: Any = None

    @model_validator(mode="before")
    @classmethod
    def _check_form(cls, data):
        if not isinstance(data, dict):
            return data  # non-dict handled by parse_payload / pydantic's own check
        form = data.get("form")
        if form == "cache":
            if not _nonblank(data.get("body")):
                raise ValueError(_E_SUM_CACHE_BODY)
        elif form == "report":
            if not _nonblank(data.get("body")):
                raise ValueError(_E_SUM_REPORT_BODY)
            assertions = data.get("assertions")
            if not isinstance(assertions, list) or not assertions:
                raise ValueError(_E_SUM_ASSERTIONS)
            for i, a in enumerate(assertions):
                if not isinstance(a, dict):
                    raise ValueError(f"summary assertion #{i} must be a dict {{text, refs}}")
                if not _nonblank(a.get("text")):
                    raise ValueError(f"summary assertion #{i} requires a non-empty 'text'")
                refs = a.get("refs")
                if (not isinstance(refs, list) or not refs
                        or not all(isinstance(r, str) and r.strip() for r in refs)):
                    raise ValueError(
                        f"summary assertion #{i} requires non-empty 'refs' "
                        "(vault-relative paths supporting this assertion — a report "
                        "assertion without refs is rejected, D8)")
        else:
            raise ValueError(_E_SUM_FORM)
        return data


class ErrataPayload(BaseModel):
    """``{target, section, section_revised, contradiction, rationale,
    excerpts: [{path, quote, label}] x ≥2}`` — a section-level revision
    proposal (spec 2026-12-09 §3.1; field set reworked by spec
    2026-12-11 §3.1). ``target`` = the document this erratum revises;
    ``section`` = the heading within it — together the section-revision
    locator (the card-era slot-key semantics are retired: no card is
    materialized, the revision lands in the document itself on approval).
    ``section`` is a required non-empty string — document-level errata are
    no longer supported (empty/omitted section is rejected at proposal
    time; route document-level corrections to the supersession/rewrite
    channel). ``section_revised`` = the full revised text applied on
    approval. ``contradiction`` = one sentence — a PROMPT-SOFT constraint
    (the schema does NOT validate sentence count; the guidance lives in the
    role prompts). ``excerpts[].label`` is mandatory non-empty (each
    excerpt carries its own identity annotation). ``candidate`` is RETIRED
    (card-era residue) — legacy stored payloads carrying it still validate
    via ``extra="allow"`` (read-side compat; the tolerance is candidate-
    specific — pre-direct-edit payloads lacking ``section_revised`` are
    still rejected, spec 2026-12-11 §7). ``section_current`` is NOT an
    input field — the server extracts it at proposal time (the same span
    logic as hit-validation) and merges it into the stored payload."""
    model_config = ConfigDict(extra="allow")

    target: Any = Field(default=None, validate_default=True)
    section: Any = Field(default=None, validate_default=True)
    section_revised: Any = Field(default=None, validate_default=True)
    contradiction: Any = Field(default=None, validate_default=True)
    rationale: Any = Field(default=None, validate_default=True)
    excerpts: Any = Field(default=None, validate_default=True)

    @field_validator("target", "contradiction", "rationale",
                     "section_revised", mode="before")
    @classmethod
    def _check_fields(cls, v, info):
        if not _nonblank(v):
            raise ValueError(f"errata payload requires a non-empty '{info.field_name}' field")
        return v

    @field_validator("section", mode="before")
    @classmethod
    def _check_section(cls, v):
        # section 必填非空串（spec 2026-12-09 §3.1 开问 9 裁决：文档级勘误
        # 不支持——空/缺省 section 提案期拒，转取代/重写通道）；在场必须是
        # 串——无 lax 强转（房规标量纪律；list/dict 形态拒收）。
        if not isinstance(v, str) or not v.strip():
            raise ValueError(
                "errata payload requires a non-empty string 'section' "
                "(document-level erratum is no longer supported — empty or "
                "omitted section is rejected at proposal time; route "
                "document-level corrections to the supersession/rewrite "
                "channel)")
        return v

    @field_validator("excerpts", mode="before")
    @classmethod
    def _check_excerpts(cls, v):
        if not isinstance(v, list) or len(v) < 2:
            raise ValueError(_E_ERR_EXCERPTS)
        for i, e in enumerate(v):
            if not isinstance(e, dict):
                raise ValueError(f"errata excerpt #{i} must be a dict {{path, quote, label}}")
            if not _nonblank(e.get("path")):
                raise ValueError(f"errata excerpt #{i} requires a non-empty 'path'")
            if not _nonblank(e.get("quote")):
                raise ValueError(f"errata excerpt #{i} requires a non-empty 'quote' (the verbatim passage)")
            if not _nonblank(e.get("label")):
                raise ValueError(f"errata excerpt #{i} requires a non-empty 'label'")
        return v


class ReminderPayload(BaseModel):
    """``{body}`` — the reminder text."""
    model_config = ConfigDict(extra="allow")

    body: Any = Field(default=None, validate_default=True)

    @field_validator("body", mode="before")
    @classmethod
    def _check_body(cls, v):
        if not _nonblank(v):
            raise ValueError(_E_REM_BODY)
        return v


PAYLOAD_MODELS: dict[str, type[BaseModel]] = {
    "entity_index": EntityIndexPayload,
    "relatedness": RelatednessPayload,
    "summary": SummaryPayload,
    "errata": ErrataPayload,
    "reminder": ReminderPayload,
}

# Non-dict payload message per verb (verbatim: relatedness/reminder share the
# target/body wording, entity_index/summary/errata get the dict-shape wording).
_NOT_DICT_MSGS = {
    "entity_index": _E_EI_NOT_DICT,
    "relatedness": _E_REL_TARGET,
    "summary": _E_SUM_NOT_DICT,
    "errata": _E_ERR_NOT_DICT,
    "reminder": _E_REM_BODY,
}


# ── Public validation face ────────────────────────────────────────────────

def parse_payload(type_: str, payload: object) -> tuple[dict | None, str | None]:
    """Validate a raw payload dict against the type's model.

    Success → ``(payload, None)`` where the returned dict IS the object
    passed in (pass-through contract [r1 P0-2] — never a model_dump copy).
    Failure → ``(None, "Error: …")`` with the verbatim
    ``_validate_payload`` wording.

    ``type_`` must already be in VALID_TYPES (the envelope check runs first,
    every channel and tool family member guarantees it); an unknown type is a
    caller bug and raises instead of silently passing.
    """
    model = PAYLOAD_MODELS.get(type_)
    if model is None:
        raise ValueError(
            f"parse_payload: unknown proposal type {type_!r} — the envelope "
            "(VALID_TYPES) check must run first")
    if not isinstance(payload, dict):
        return None, f"Error: {_NOT_DICT_MSGS[type_]}"
    try:
        model.model_validate(payload)
    except ValidationError as e:
        msg = e.errors()[0]["msg"]
        if msg.startswith("Value error, "):
            msg = msg[len("Value error, "):]
        return None, f"Error: {msg}"
    return payload, None


def check_source_refs(type_: str, refs: list[str]) -> str | None:
    """Per-type source_refs gate (verbatim wording). None = ok.

    reminder carries no provenance requirement (SOURCE_REF_REQUIRED).
    """
    if type_ in SOURCE_REF_REQUIRED and not refs:
        return f"Error: {_SR_MSGS[type_]}"
    return None
