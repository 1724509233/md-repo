"""``fts_query.group()``——组内 OR 组合子（spec 2026-11-25 §5.1/S1）。

FTS5 中 AND 绑定紧于 OR：``"a" OR "a₂" AND "b"`` 会静默解析成
``"a" OR ("a₂" AND "b")``——组内 OR 必须显式括号。单成员组恒渲染裸子式
（不破 families=() 的字节等价不变式，spec §5.5）。
"""
from __future__ import annotations

import pytest

from server.vault.db.fts_query import group, phrase


def test_group_single_renders_bare():
    assert group([phrase("swift")]) == '"swift"'


def test_group_multi_wraps_or_in_parens():
    assert group([phrase("a"), phrase("b")]) == '("a" OR "b")'


def test_group_empty_raises():
    with pytest.raises(ValueError):
        group([])
