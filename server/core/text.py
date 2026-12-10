"""Shared pure text utilities — ``server/core`` 跨层真汇（R5: core ⊄ anything）。

``normalize_text`` 自 ``server/services/archive.py`` 迁入（勘误直改批 · Task 1，
裁决 C）：归一单一源同时被 archive applier（hash 输入 + 落盘文形，D3′）与勘误
直改管道消费（``errata_span.normalize_doc``——命中校验归一必须与 applier 一致，
否则语义相同的修订文也可能不命中，评审 Q2 归一不对称）。orchestration ⊄
services（R5 ratchet 零容忍），core 是共享纯工具的应然层（move_pairing 卡 14a
同先例：纯叶子模块下迁 core 供跨层消费）。纯搬迁：函数体逐字不动，archive_sha
逐字节恒同（archive 面再导出，公共 API 不变）。
"""
from __future__ import annotations

import unicodedata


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