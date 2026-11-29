"""Tool base class: template method for vault tool execution.

Subclasses declare ``name`` + ``args_model`` and implement ``_execute``.
``call()`` is the template: validate args, then execute.
"""
from __future__ import annotations

import inspect
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import openai
from pydantic import BaseModel, ValidationError

from ...core.privacy import PrivacyConfig


@dataclass
class ToolContext:
    """Runtime context passed to every tool call.

    DB access IS threaded here (card 11, 案 β 全显式): the channel assembly
    points (LoopRuntime from AgentSpec; the MCP stdio entry from its own
    registered pair) inject both connections, and tools read ``ctx.db_conn``
    / ``ctx.ledger_conn`` directly — lazy registry fetch is banned inside
    tools (R4). The None defaults exist for dataclass compatibility ONLY,
    never as a registry fallback: a conn-using tool run on an unwired ctx
    goes red at ``None.execute`` — that red is the enforcement design.
    """

    vault_dir: Path
    read_doc_max_chars: int = 4000
    last_read_ts: dict | None = None
    # UI side-channel: a tool's _execute stamps this from facts it already
    # computed; the web runtime reads it into the SSE tool_result payload.
    # It never enters the LLM channel (agent.messages carries only the string).
    last_meta: dict | None = None
    write_source: str = "agent"
    # Proposal channel (reversible-automation v2): trusted stamps for the
    # propose tool. ``run_id`` is the bgagent run's batch id (the model can
    # never set it — spec §三.3.1); ``verbs`` is the role's allowed proposal
    # types (None = unrestricted channel, e.g. the desktop agent).
    run_id: str = ""
    verbs: tuple[str, ...] | None = None
    # Session attribution (spec 2026-11-13 §3.3 F3): the agent session id,
    # injected by the route layer (the model never sets it). Threads into the
    # recall ledger (recall_queries / recall_log session_id column); empty for
    # the web/mcp channels (no session) and the bgagent (no UI session).
    session_id: str = ""
    # Privacy read boundary (spec 2026-11-18 §2.2): the shared mtime-cache
    # PrivacyConfig reference, injected by the channel entry (never model-
    # visible). Tools use ctx.privacy.dirs to filter their read surfaces;
    # None = channel not wired (lazy, behavior unchanged).
    privacy: PrivacyConfig | None = None
    # Dual connections (card 11): index.db / ledger.db handles injected by
    # the channel assembly point (trusted — tools never fetch them from the
    # registry). See class docstring: None defaults are compatibility-only;
    # conn-using tools go red on unwired ctx by design.
    db_conn: sqlite3.Connection | None = None
    ledger_conn: sqlite3.Connection | None = None


# ── Propose-family whitelist expansion (spec 2026-11-26 §3.3, D4) ────────

def expand_propose_family(tools, verbs=None) -> list[str]:
    """Expand the ``"propose"`` whitelist alias into the five ``propose_*``
    tool names (config-zero-migration, D4).

    Assembly-point rule (spec [r1 P0-1]): the whitelist validators may accept
    the alias, but only THIS function turns it into registered tool names —
    every consumer of ``tools`` (main-agent spec assembly, bgagent run) must
    run its list through here, or a valid alias config KeyErrors at assembly.

    - ``verbs`` non-None (bgagent run): the family narrows to
      ``verbs ∩ family`` — types outside the role's verbs are dropped from the
      model surface entirely (the in-tool verbs gate stays as the double
      insurance, spec §3.2).
    - alias coexisting with explicit members → deduplicated, config order
      preserved (non-family names pass through untouched).
    """
    from ...core.constants import PROPOSE_ALIAS, PROPOSE_FAMILY
    fam = set(PROPOSE_FAMILY)
    out: list[str] = []
    for name in tools:
        if name == PROPOSE_ALIAS:
            candidates = list(PROPOSE_FAMILY)
        elif name in fam and verbs is not None \
                and name[len("propose_"):] not in verbs:
            continue  # 交集外类型连模型面都不给
        else:
            candidates = [name]
        for cand in candidates:
            if verbs is not None and cand in fam \
                    and cand[len("propose_"):] not in verbs:
                continue
            if cand not in out:
                out.append(cand)
    return out


# ── Shared path validators ──────────────────────────────────────────────

# 控制字符（含 null/换行/制表）：路径参数的模型生成错误几乎必经此形
# （\x00 直穿校验到 FS 调用才炸 "embedded null byte"，炸成无上下文错误帧——
# 2026-11-28 MCP fuzz 审计；守卫前置在共享闸口，agent/MCP 两面同治）。
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _check_path_control_chars(v: str) -> None:
    if _CONTROL_CHARS.search(v):
        raise ValueError(f"path contains invalid control characters: {v!r}")


def _check_md_path(v: str) -> str:
    """Validate a required .md file path (boundary + extension + .sync/.trash).

    Boundary checks run on the backslash-normalized form so UNC
    (``\\\\server\\share.md``) and extended-length (``\\\\?\\C:\\x.md``)
    shapes hit the leading-``/`` rejection like ``safe_rel_path`` does.
    """
    _check_path_control_chars(v)
    vn = v.replace("\\", "/")
    if ".." in vn or vn.startswith("/"):
        raise ValueError(f"path outside vault: '{v}'")
    if re.match(r"^[A-Za-z]:", vn):
        # OS-accurate drive test: pathlib 3.12 also parses single-char+colon
        # shapes like '1:' as drives, but those are OS-invalid → inert.
        raise ValueError(f"path outside vault: '{v}'")
    if not v.endswith(".md"):
        raise ValueError(f"only .md files are supported, got '{v}'")
    if ".sync" in v:
        raise ValueError("cannot access .sync/ internal files")
    if ".trash" in v:
        raise ValueError("cannot access .trash/ (trash is managed via the trash UI)")
    return v


def _check_optional_path(v: str | None) -> str | None:
    """Validate an optional path (boundary only, no .md requirement).

    Same backslash-normalized boundary checks as :func:`_check_md_path`."""
    if v is None:
        return v
    _check_path_control_chars(v)
    vn = v.replace("\\", "/")
    if ".." in vn or vn.startswith("/"):
        raise ValueError(f"path outside vault: '{v}'")
    if re.match(r"^[A-Za-z]:", vn):
        # OS-accurate drive test — see _check_md_path.
        raise ValueError(f"path outside vault: '{v}'")
    return v


def _tool(model: type[BaseModel], name: str) -> dict:
    t = openai.pydantic_function_tool(model, name=name)
    t["function"].pop("strict", None)
    # The model docstring lands twice (function.description AND
    # parameters.description — token waste on every request) and keeps the
    # class-body indentation on continuation lines. Keep one dedented copy.
    params = t["function"]["parameters"]
    params.pop("description", None)
    desc = t["function"].get("description")
    if desc:
        t["function"]["description"] = inspect.cleandoc(desc)
    return t


# Sentinel: change-log history could not be queried (no db_conn / lookup error).
_UNAVAILABLE = object()

# pydantic 校验错误类型 → 给模型的正确写法提示（int/float 字段最常见）
_TYPE_HINTS = {
    "int_parsing": "pass an integer, e.g. 50 (no quotes)",
    "float_parsing": "pass a number, e.g. 1.5 (no quotes)",
}


class Tool:
    """Base class for vault tools (template method)."""

    name: ClassVar[str]
    args_model: ClassVar[type[BaseModel]]
    permission: ClassVar[str] = "allow"

    def validate(self, args: dict) -> str | None:
        """Validate raw args against the pydantic model. Returns an error string or None.

        每个错误项回放收到的原值（``err['input']``）并按类型提示正确写法，
        帮助模型下一轮自我纠正（如 limit="50 lines" → pass an integer, e.g. 50）。
        """
        try:
            self.args_model.model_validate(args)
        except ValidationError as e:
            parts = []
            for err in e.errors():
                loc = ".".join(str(x) for x in err["loc"]) if err["loc"] else ""
                if loc:
                    # 类型错误时附带收到的原值 + 类型示例提示
                    tip = _TYPE_HINTS.get(err.get("type", ""))
                    got = f", got {err['input']!r}" if tip else ""
                    parts.append(f"{loc}: {err['msg']}{got}" + (f" — {tip}" if tip else ""))
                else:
                    parts.append(err["msg"])
            return f"Error: {'; '.join(parts)}"
        return None

    def call(self, args: dict, ctx: ToolContext) -> str:
        """Template method: validate → execute. Returns the result string for the LLM."""
        error = self.validate(args)
        if error is not None:
            return error
        return self._execute(self.args_model.model_validate(args), ctx)

    def _execute(self, args, ctx: ToolContext) -> str:
        raise NotImplementedError

    def precheck(self, args: dict, ctx: ToolContext) -> str | None:
        """Optional pre-execution check (e.g. file existence before a
        confirm prompt). Returns an error string to short-circuit, or None."""
        return None

    def on_success(self, args, result: str, ctx: ToolContext) -> None:
        """Optional post-success hook (e.g. read tracking). No-op by default."""

    def to_openai_tool(self) -> dict:
        return _tool(self.args_model, self.name)

class DocTool(Tool):
    """Base for document/file tools that share the 'file not found' messaging.

    Non-document tools (search_docs, list_files, ...) inherit ``Tool`` directly.
    """

    @staticmethod
    def file_not_found(path: str) -> str:
        return f"Error: file not found: {path}. Use list_files to find the correct path."

    @staticmethod
    def file_moved(path: str, new_path: str) -> str:
        return f"Error: file not found: {path}. Hint: file was moved to {new_path}."

    @staticmethod
    def file_deleted(path: str, ago: str = "") -> str:
        suffix = f" ({ago})" if ago else ""
        return f"Error: file not found: {path}. Hint: file was previously deleted{suffix}."

    @staticmethod
    def edit_not_found_no_history(path: str) -> str:
        return f"Error: file not found: {path}. Use list_files to find the correct path."

    @staticmethod
    def edit_not_found_moved(path: str, new_path: str) -> str:
        return (f"Error: file not found: {path}. Hint: file was moved to {new_path}. "
                f"Your edit target no longer exists at the original path — do NOT create a new file at {path}. "
                f"Use read_doc(\"{new_path}\") to verify current content, then edit the correct path.")

    @staticmethod
    def edit_not_found_deleted(path: str, ago: str = "") -> str:
        suffix = f" ({ago})" if ago else ""
        return (f"Error: file not found: {path}. Hint: file was deleted{suffix}. "
                f"The content you intended to edit no longer exists. "
                f"Do NOT recreate it from memory — your context may be stale. "
                f"Use list_files to check what exists, or ask the user whether the file should be restored.")

    @staticmethod
    def _relative_time(ts: float) -> str:
        delta = time.time() - ts
        if delta < 3600:
            return f"{max(1, int(delta // 60))}m ago"
        elif delta < 86400:
            return f"{int(delta // 3600)}h ago"
        elif delta < 7 * 86400:
            return f"{int(delta // 86400)}d ago"
        else:
            return time.strftime("%Y-%m-%d", time.localtime(ts))

    @staticmethod
    def _missing_lookup(db_conn, path: str):
        """Shared change-log lookup: why is this file missing?

        ``db_conn`` is the channel-injected index conn (card 11 案 (a) chain
        — the lookup never fetches the registry itself).
        Returns ``("moved", new_path)`` / ``("deleted", ts)`` / ``None`` (no history).
        Returns the ``_UNAVAILABLE`` sentinel when history cannot be queried
        (no conn wired or lookup error) — the template maps that to a plain
        ``file_not_found`` regardless of subclass. No message logic here.
        """
        if db_conn is None:
            return _UNAVAILABLE
        from ...vault.db.changes import get_changes
        try:
            all_changes = get_changes(db_conn, limit=50)
        except Exception:
            return _UNAVAILABLE
        moved_to = None
        deleted_ts = None
        for c in all_changes:
            if c.get("from_path") == path and c["action"] in ("moved", "move"):
                moved_to = c["path"]
                break
            if c["path"] == path and c["action"] in ("deleted", "delete"):
                deleted_ts = c.get("ts")
        if moved_to:
            return ("moved", moved_to)
        if deleted_ts:
            return ("deleted", deleted_ts)
        return None

    def _missing_message(self, path: str, lookup) -> str:
        """Map a lookup result to this tool's non-success-path message.

        Default = navigation hints. Subclasses (e.g. EditDocTool) override to
        return their own wording.
        """
        if lookup is None:
            return DocTool.file_not_found(path)
        kind, value = lookup
        if kind == "moved":
            return DocTool.file_moved(path, value)
        return DocTool.file_deleted(path, DocTool._relative_time(value))

    def _file_not_found_hint(self, path: str, db_conn=None) -> str:
        """Template: shared lookup → this tool's message (polymorphic, no tool arg).

        ``db_conn`` = the channel-injected index conn (card 11 案 (a) chain);
        None (unwired ctx) keeps the sentinel path — a missing-history query
        never crashes the tool."""
        lookup = DocTool._missing_lookup(db_conn, path)
        if lookup is _UNAVAILABLE:
            return DocTool.file_not_found(path)
        return self._missing_message(path, lookup)
