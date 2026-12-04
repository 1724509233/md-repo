"""Tests for ``ai.context_docs`` 两档注入开关（context-docs-injection Task 1）.

值域 {off, live}，默认 live；非法值 fail-fast，ValueError 消息以
``ai.context_docs`` 开头（设置页段名锚，照 parse_sampling 契约）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from server.config import load_server_config


def _ai_cfg(tmp_path: Path, ai_extra: str = "") -> Path:
    """Write a minimal server config with an ``ai`` section.

    ``ai_extra`` = additional indented keys under ``ai:``（照 test_config.py
    的 ``_ai_cfg_file`` 模式；ai 段必须有 base_url 才会构造 AIConfig）。
    """
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_bytes((
        "server:\n"
        "  host: 0.0.0.0\n"
        "  port: 9888\n"
        "  vault_dir: ./vault\n"
        "ai:\n"
        "  base_url: http://localhost:11434/v1\n"
        f"{ai_extra}"
    ).encode("utf-8"))
    return cfg_file


def test_context_docs_default_live(tmp_path: Path):
    """ai 段不带 context_docs → 默认 live。"""
    cfg = load_server_config(str(_ai_cfg(tmp_path)))
    assert cfg.ai is not None
    assert cfg.ai.context_docs == "live"


def test_context_docs_off_passes(tmp_path: Path):
    """显式 off → 原样收下面。

    裸 ``off`` 被 YAML 1.1 解析为 bool False（PyYAML 布尔词表），加载器对
    False 做 off 映射（task-1-report §偏离）；引号形 ``"off"`` 走字符串路径，
    两形同效。
    """
    cfg = load_server_config(str(_ai_cfg(tmp_path, "  context_docs: off\n")))
    assert cfg.ai is not None
    assert cfg.ai.context_docs == "off"


def test_context_docs_invalid_raises(tmp_path: Path):
    """值域外（once）→ ValueError，消息前缀 = 设置页段名锚。"""
    with pytest.raises(ValueError, match=r"^ai\.context_docs"):
        load_server_config(str(_ai_cfg(tmp_path, "  context_docs: once\n")))