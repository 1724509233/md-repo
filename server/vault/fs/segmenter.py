"""Markdown segmentation: pure text processing (no DB, no file I/O).

Splits markdown into segments and tokenizes them for FTS indexing.
"""
from __future__ import annotations

import re as _re

import jieba

# 分词器代际标记（spec 2026-11-25 §3.3）：任何改变 token 产出的规则变更
# （含 jieba 库版本升级——词面变化会静默改部件集，Review Focus-2 立法）
# 必须 bump 本常量；ensure_indexed 门检不匹配即全库重建。
TOKENIZER_VERSION = "2"

# 50-100 most common Chinese function words for stopword filtering
_STOPWORDS = frozenset(
    "的 了 在 是 我 有 和 就 不 人 都 一 一个 上 也 很 到 说 要 去 你 会 着 没有 看 好 "
    "自己 这 他 她 它 们 那 些 什么 怎么 可以 这个 那个 但是 因为 所以 如果 虽然 "
    "然后 还是 或者 而且 以及 对于 关于 通过 根据 按照 由于 除了".split()
)

_ASCII_PART_RE = _re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|[0-9]+")


def decompose_ascii(raw: str) -> list[str]:
    """词形归一规则（spec §3.1）：ASCII 连串按驼峰/字母↔数字边界分解。

    返回 ``[原形, *部件]``（原形恒在首位）；非纯 ASCII、无边界、或部件
    （经 ``len>1`` 过滤后）不足 2 件的输入恒返回 ``[raw]``——后者是 B2
    守卫的第一道防线（``iOS`` 的 ``i`` 被过滤后仅剩 ``OS`` 一件 ⇒ 不分解，
    永不产出裸 ``os``）。**必须在 lower 之前调用**（大小写边界是分解信息，
    lower 后永久丢失，探针见 spec §1.2）。
    """
    if not _re.fullmatch(r"[A-Za-z0-9]+", raw):
        return [raw]
    parts = [p for p in _ASCII_PART_RE.findall(raw) if len(p) > 1]
    if len(parts) < 2:
        return [raw]
    return [raw, *parts]


def _is_single_cjk(t: str) -> bool:
    return len(t) == 1 and "\u4e00" <= t <= "\u9fff"


def tokenize_pairs(text: str, *, keep_single_cjk: bool = False
                   ) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """分词单一实现点，额外产出**分解血缘**（spec §5.3-2 的 I3 依据）。

    返回 ``(tokens, pairs)``：tokens 与 :func:`tokenize_normalized` 逐字同序；
    ``pairs = [(全形 lower, [部件 lower…])]`` 仅含真正发生了分解的 raw token
    （两侧都被过滤链丢弃的件不入 pair）。血缘必须在这里显式记录——lower 之后
    ``swiftui`` 无法自证来自 ``SwiftUI``，裸子串判定会把 ``ui`` ⊂ ``swiftui``
    这类无关包含误当血缘（族被并错）。
    """
    def keep(t: str) -> bool:
        if not t or t in _STOPWORDS:
            return False
        return len(t) > 1 or (keep_single_cjk and _is_single_cjk(t))

    tokens: list[str] = []
    pairs: list[tuple[str, list[str]]] = []
    for raw in jieba.cut_for_search(text):
        raw = raw.strip()
        if not raw:
            continue
        toks = decompose_ascii(raw)
        full = toks[0].lower()
        parts = [t.lower() for t in toks[1:]]
        if keep(full):
            tokens.append(full)
        kept_parts = [p for p in parts if keep(p)]
        tokens.extend(kept_parts)
        if len(toks) > 1 and keep(full) and kept_parts:
            pairs.append((full, kept_parts))
    return tokens, pairs


def tokenize_normalized(text: str, *, keep_single_cjk: bool = False) -> list[str]:
    """索引/查询双侧共享的分词入口（镜像口径 by construction）。

    jieba ``cut_for_search`` → 逐 raw token ``decompose_ascii``（lower 前）
    → lower → 停用词/``len>1`` 过滤；``keep_single_cjk`` 保留单字 CJK
    （fuzzy 档口径，与旧 ``_query_tokens`` 逐字同构）。不去重（两侧同口径）。
    """
    return tokenize_pairs(text, keep_single_cjk=keep_single_cjk)[0]


def _tokenize_for_index(text: str) -> str:
    """Tokenize text with jieba cut_for_search, filter stopwords, return space-joined."""
    return " ".join(tokenize_normalized(text))


def segment_markdown(content: str) -> list[dict]:
    """Split markdown content into segments.

    Returns list of {"kind": str, "content": str, "heading_path": str}
    - kind: "meta" (frontmatter), "code" (code blocks), "text" (body)
    - heading_path: full breadcrumb like "Python 异步编程 > 事件循环"
    """
    segments = []

    fm_match = _re.match(r'^---\n(.*?)\n---\n', content, _re.DOTALL)
    body = content
    if fm_match:
        segments.append({"kind": "meta", "content": fm_match.group(1), "heading_path": ""})
        body = content[fm_match.end():]

    heading_stack: list[str] = []
    parts = _re.split(r'^(#{1,6})\s+(.+)$', body, flags=_re.MULTILINE)

    i = 0
    while i < len(parts):
        if i == 0:
            text = parts[0].strip()
            if text:
                _split_long_text(text, "", segments)
            i = 1
        else:
            level = len(parts[i])
            title = parts[i + 1].strip()
            content_block = parts[i + 2] if i + 2 < len(parts) else ""

            while len(heading_stack) >= level:
                heading_stack.pop()
            heading_stack.append(title)
            current_heading_path = " > ".join(heading_stack)

            code_pattern = _re.compile(r'```[\s\S]*?```')
            code_blocks = code_pattern.findall(content_block)
            text_parts = code_pattern.split(content_block)

            for j, text in enumerate(text_parts):
                text = text.strip()
                if text:
                    _split_long_text(text, current_heading_path, segments)
                if j < len(code_blocks):
                    segments.append({
                        "kind": "code",
                        "content": code_blocks[j],
                        "heading_path": current_heading_path
                    })
            i += 3

    return segments


def _split_long_text(text: str, heading_path: str, segments: list[dict], max_len: int = 400) -> None:
    """Split long text by blank lines if it exceeds max_len."""
    if len(text) <= max_len:
        segments.append({"kind": "text", "content": text, "heading_path": heading_path})
        return

    paragraphs = _re.split(r'\n\s*\n', text)
    current = ""
    for para in paragraphs:
        if len(current) + len(para) + 2 > max_len and current:
            segments.append({"kind": "text", "content": current.strip(), "heading_path": heading_path})
            current = para
        else:
            current = current + "\n\n" + para if current else para
    if current.strip():
        segments.append({"kind": "text", "content": current.strip(), "heading_path": heading_path})
