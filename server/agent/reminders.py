"""Reminder injection: two classes with different injection timing.

- :class:`SystemReminder` — rendered at agent/session initialization into the
  second system prompt, wrapped in ``<system-reminder>...</system-reminder>``.
- :class:`UserReminder` — rendered at chat initialization (and on change) into
  a user message; append-only: a reminder is skipped when its rendered content
  equals ``last_injected()`` and appended only on change — previously injected
  messages are never removed or rewritten, so the conversation prefix stays
  stable and implicit prefix caches can hit.

Custom reminders subclass either base and are declared in the AgentSpec.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path


class SystemReminder(ABC):
    """Injected once at agent initialization as a system message.

    ``render()`` returns the reminder body, or ``None``/empty to skip
    injection (the agent wraps a non-empty body in ``<system-reminder>``).
    """

    @abstractmethod
    def render(self) -> str | None:
        """Return the reminder body, or None/empty to skip injection."""


class UserReminder(ABC):
    """Injected as a user message at chat initialization / on change."""

    def last_injected(self, messages: list[dict]) -> str | None:
        """Content of the most recently injected instance of this reminder,
        or None. Default: never injected (no dedup)."""
        return None

    @abstractmethod
    def render(self, agent, ctx: dict) -> str | None:
        """Return the user message content, or None to skip injection.

        ``ctx`` carries per-chat-call extras (e.g. ``doc_path``).
        """


class TimeSystemReminder(SystemReminder):
    """Current date/time block (second system prompt)."""

    def render(self) -> str:
        from .prompts import _build_time_block

        return _build_time_block()


class DocPathUserReminder(UserReminder):
    """``[当前打开: path]`` user message.

    Injected when the open doc changes (变化时追加、不变跳过 — append-only,
    保前缀缓存): :meth:`last_injected` recognizes the previously injected
    instance by prefix, and a re-render with identical content is skipped.
    Carries a change warning when the doc was modified since the agent last
    read it (that flips the content, so the updated reminder is appended).
    """

    _PREFIX = "[当前打开:"

    def last_injected(self, messages: list[dict]) -> str | None:
        for m in reversed(messages):
            if m.get("role") == "user" and str(m.get("content", "")).startswith(self._PREFIX):
                return str(m.get("content", ""))
        return None

    def render(self, agent, ctx: dict) -> str | None:
        rel = ctx.get("doc_path")
        if not rel:
            if ctx.get("privacy_doc"):
                # 隐私打开文档（spec 2026-11-18 语义升级）：路径不进上下文，
                # 注入逐字引导文案（前缀同族 → last_injected() 按前缀识别，
                # 内容不变即跳过、变化才追加，不堆叠）。
                from ..core.privacy import DOC_PRIVACY_NOTICE

                return DOC_PRIVACY_NOTICE
            return None
        warning = ""
        last_read_ts = agent.last_read_ts.get(rel, 0)
        if last_read_ts > 0:
            from ..vault.db.conn import get_index_conn

            conn = get_index_conn()
            if conn is not None:
                from ..vault.db.changes import get_changes

                try:
                    changes = get_changes(conn, since=last_read_ts, path=rel, limit=1)
                except Exception:
                    changes = []
                if changes:
                    warning = " ⚠ 自上次读取后有修改"
        return f"{self._PREFIX} {rel}{warning}]"


class ProposalUserReminder(UserReminder):
    """Co-review reminder: ``chat(proposal_id)`` lets the human point the
    butler at one proposal record without pasting its body (spec
    2026-11-25 §6). Meta-only line — the proposal's justification/payload
    never travel; source refs arrive decorated: privacy hits are replaced
    with the ``[隐私]`` placeholder (existence never leaked for them),
    missing docs carry the ``（已删）`` tail (privacy filter runs FIRST,
    so a redacted path can never gain an existence marker).

    Same prefix-family dedup as DocPathUserReminder: identical content is
    skipped, changed content (revalidated dequeue state) appends a fresh
    line — never stacks duplicates."""

    _PREFIX = "[当前共审:"

    _STATUS_ZH = {
        "awaiting_review": "待审",
        "adopted": "已采纳",
        "merged": "已落地",
        "rejected": "已驳回",
        "failed": "失败",
        "expired": "已过期",
        "pending": "处理中",
        "processing": "处理中",
    }

    def last_injected(self, messages: list[dict]) -> str | None:
        for m in reversed(messages):
            if m.get("role") == "user" and str(m.get("content", "")).startswith(self._PREFIX):
                return str(m.get("content", ""))
        return None

    def render(self, agent, ctx: dict) -> str | None:
        prop = ctx.get("proposal")
        if not prop:
            return None
        refs = ", ".join(prop.get("refs") or []) or "无"
        status = self._STATUS_ZH.get(prop.get("status", ""), prop.get("status", ""))
        return (f"{self._PREFIX} #{prop['id']} · {prop['type']} · {prop['actor']} · "
                f"{prop['title']} · refs: {refs} · 状态: {status}]")


# ── context docs injection (context-docs-injection Task 2) ──────────────────

#: (label, filename) pairs of the context docs injected at chat init
#: (context-docs-injection; Task 3 assembles one reminder per entry).
CONTEXT_DOC_SPECS: tuple[tuple[str, str], ...] = (
    ("个人记忆", "个人记忆.md"),
    ("维护指南", "AGENTS.md"),
)

_TRUNCATION_TAIL = "\n…（截断）"


def _strip_frontmatter(content: str) -> str:
    """Drop a leading ``---\\n ... \\n---\\n`` block; anything else verbatim.

    Unterminated opening (no closing ``\\n---\\n``) → the content is kept
    as-is (malformed frontmatter is not stripped).
    """
    if content.startswith("---\n"):
        end = content.find("\n---\n", 4)
        if end != -1:
            return content[end + len("\n---\n"):]
    return content


def render_context_doc(vault_dir: Path, filename: str, label: str, max_chars: int,
                       privacy_dirs: tuple[str, ...] | None) -> str | None:
    """Render one context doc as ``[{label}]\\n{body}``, or None to skip.

    Skip conditions: privacy hit (predicate runs FIRST — a private doc is
    never named or read), missing/unreadable file, no vault dir. Frontmatter
    is stripped; bodies over ``max_chars`` are truncated with a tail marker.
    """
    from ..core.privacy import is_privacy

    if privacy_dirs and is_privacy(privacy_dirs, filename):
        return None
    if vault_dir is None:
        return None
    fp = vault_dir / filename
    if not fp.is_file():
        return None
    try:
        content = fp.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        # UnicodeDecodeError (ValueError subclass, NOT OSError): a
        # non-UTF-8 context doc must skip injection, never crash every
        # chat() turn (reminders render unguarded in agent.chat).
        return None
    body = _strip_frontmatter(content)
    if len(body) > max_chars:
        body = body[:max_chars] + _TRUNCATION_TAIL
    return f"[{label}]\n{body}"


class ContextDocsUserReminder(UserReminder):
    """``[{label}]`` user message carrying one context doc's body.

    Rendered from ``agent.spec`` (vault_dir / read_doc_max_chars / privacy —
    privacy None → dirs None → no filtering). Same prefix-family dedup as
    DocPathUserReminder: :meth:`last_injected` recognizes the previously
    injected instance by prefix; identical content is skipped, changed
    content appends (append-only, prefix-cache friendly).
    """

    def __init__(self, label: str, filename: str):
        self.label = label
        self.filename = filename
        self.prefix = f"[{label}]"

    def last_injected(self, messages: list[dict]) -> str | None:
        for m in reversed(messages):
            if m.get("role") == "user" and str(m.get("content", "")).startswith(self.prefix):
                return str(m.get("content", ""))
        return None

    def render(self, agent, ctx: dict) -> str | None:
        spec = agent.spec
        privacy = spec.privacy
        return render_context_doc(
            spec.vault_dir, self.filename, self.label,
            spec.read_doc_max_chars,
            privacy.dirs if privacy is not None else None,
        )
