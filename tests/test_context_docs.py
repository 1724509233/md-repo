"""Tests for ``ai.context_docs`` 两档注入开关（context-docs-injection Task 1）.

值域 {off, live}，默认 live；非法值 fail-fast，ValueError 消息以
``ai.context_docs`` 开头（设置页段名锚，照 parse_sampling 契约）。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from server.agent.reminders import (
    CONTEXT_DOC_SPECS,
    ContextDocsUserReminder,
    render_context_doc,
)
from server.config import load_server_config
from server.core.privacy import PrivacyConfig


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


# ── Task 2: 渲染 helper + ContextDocsUserReminder ───────────────────────────

def _write(vault: Path, rel: str, content: str) -> None:
    """Binary write (Windows-safe hash convention per AGENTS.md gotcha)."""
    fp = vault / rel
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(content.encode("utf-8"))


@pytest.fixture
def tmp_vault(tmp_path: Path) -> Path:
    """临时 vault：两篇 context 文档（个人记忆带 frontmatter）。"""
    vault = tmp_path / "vault"
    _write(vault, "个人记忆.md", "---\ntitle: 记忆\n---\n记得每周日复盘。\n")
    _write(vault, "AGENTS.md", "# 维护指南\n\n保持简洁。\n")
    return vault


def _stub_agent(vault: Path, *, privacy=None, read_doc_max_chars: int = 4000):
    """最小 agent stub：render() 只读 spec 的 vault_dir/read_doc_max_chars/privacy。"""
    return SimpleNamespace(spec=SimpleNamespace(
        vault_dir=vault,
        read_doc_max_chars=read_doc_max_chars,
        privacy=privacy,
    ))


def _privacy_cfg(tmp_path: Path, dirs_yaml: str) -> PrivacyConfig:
    """照 test_privacy_docpath_injection._pcfg 模式：真 PrivacyConfig。"""
    cfg = tmp_path / "privacy-config.yaml"
    cfg.write_text(f"server:\n  host: localhost\nprivacy:\n  dirs: {dirs_yaml}\n",
                   encoding="utf-8")
    return PrivacyConfig(cfg)


def test_context_doc_specs_verbatim():
    """规格表逐字钉（Task 3 按它装配，值不得漂移）。"""
    assert CONTEXT_DOC_SPECS == (("个人记忆", "个人记忆.md"), ("维护指南", "AGENTS.md"))


def test_render_strips_frontmatter_and_marks(tmp_vault: Path):
    """载荷首行 == "[个人记忆]"，frontmatter 剥净（无 "---"）。"""
    out = render_context_doc(tmp_vault, "个人记忆.md", "个人记忆", 4000, None)
    assert out is not None
    lines = out.split("\n")
    assert lines[0] == "[个人记忆]"
    assert "---" not in out
    assert "title: 记忆" not in out
    assert "记得每周日复盘。" in out


def test_render_missing_file_returns_none(tmp_vault: Path):
    """缺失文件 → None（跳过注入）。"""
    assert render_context_doc(tmp_vault, "不存在.md", "个人记忆", 4000, None) is None


def test_render_non_utf8_file_returns_none(tmp_vault: Path):
    """非 UTF-8 字节 → None（I-1 修复钉）：UnicodeDecodeError 是 ValueError
    子类而非 OSError，不捕获会穿透 render 崩掉每一轮 chat()。"""
    fp = tmp_vault / "坏档.md"
    fp.write_bytes(b"\xff\xfe\x00\x80\xb1\xbe\xc2\xeb\xb2\xbb\xb2\xbb\n")  # 非法 UTF-8
    assert render_context_doc(tmp_vault, "坏档.md", "坏档", 4000, None) is None


def test_render_truncates_with_tail_marker(tmp_vault: Path):
    """超 max_chars → 截断加尾标；恰等于 max_chars → 不截断。"""
    body = "x" * 100
    _write(tmp_vault, "长文.md", body)
    max_chars = 40
    out = render_context_doc(tmp_vault, "长文.md", "长文", max_chars, None)
    assert out is not None
    rendered = out[len("[长文]\n"):]
    assert rendered == body[:max_chars] + "\n…（截断）"
    assert len(rendered) == max_chars + len("\n…（截断）")

    _write(tmp_vault, "临界.md", "y" * max_chars)
    out2 = render_context_doc(tmp_vault, "临界.md", "临界", max_chars, None)
    assert out2 == f"[临界]\n{'y' * max_chars}"


def test_render_privacy_hit_returns_none(tmp_vault: Path, tmp_path: Path):
    """privacy_dirs 命中文件首段 → None；privacy None → dirs None → 不命中。"""
    _write(tmp_vault, "0-隐私/个人记忆.md", "私密记忆。\n")
    privacy = _privacy_cfg(tmp_path, "[0-隐私]")
    assert privacy.dirs == ("0-隐私",)
    assert render_context_doc(tmp_vault, "0-隐私/个人记忆.md", "个人记忆", 4000,
                              privacy.dirs) is None
    # privacy None → dirs None → 不命中（同一文件照常渲染）
    assert render_context_doc(tmp_vault, "0-隐私/个人记忆.md", "个人记忆", 4000,
                              None) is not None


def test_last_injected_dedup(tmp_vault: Path):
    """前缀识别去重：相同 → 命中；变化 → 返回旧内容（≠新渲染）；无前缀 → None。"""
    reminder = ContextDocsUserReminder("个人记忆", "个人记忆.md")
    assert reminder.prefix == "[个人记忆]"
    rendered = reminder.render(_stub_agent(tmp_vault), {})
    assert rendered is not None

    # 相同 → 命中（去重依据：last_injected == 新渲染 → 调用方跳过）
    msgs = [{"role": "user", "content": rendered}]
    assert reminder.last_injected(msgs) == rendered

    # 变化 → 不命中（返回旧内容，与新渲染不同 → 调用方追加）
    old = "[个人记忆]\n旧版记忆"
    msgs = [{"role": "user", "content": old}]
    assert reminder.last_injected(msgs) == old
    assert reminder.last_injected(msgs) != rendered

    # 反向扫取最近一条
    newer = "[个人记忆]\n新版记忆"
    msgs = [{"role": "user", "content": old}, {"role": "user", "content": newer}]
    assert reminder.last_injected(msgs) == newer

    # 无前缀行 → None（assistant 同前缀也不算）
    msgs = [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": rendered},
    ]
    assert reminder.last_injected(msgs) is None


def test_reminder_render_reads_agent_spec(tmp_vault: Path, tmp_path: Path):
    """render() 从 agent.spec 取 vault_dir/read_doc_max_chars/privacy；
    privacy None → dirs None → 不命中。"""
    reminder = ContextDocsUserReminder("个人记忆", "个人记忆.md")
    out = reminder.render(_stub_agent(tmp_vault), {})
    assert out is not None and out.startswith("[个人记忆]\n")

    # spec.read_doc_max_chars 生效
    _write(tmp_vault, "长文.md", "z" * 50)
    long_reminder = ContextDocsUserReminder("长文", "长文.md")
    out = long_reminder.render(_stub_agent(tmp_vault, read_doc_max_chars=10), {})
    assert out == "[长文]\n" + "z" * 10 + "\n…（截断）"

    # privacy 命中 → None（PrivacyConfig.dirs 经 spec 流入）
    _write(tmp_vault, "0-隐私/个人记忆.md", "私密记忆。\n")
    privacy = _privacy_cfg(tmp_path, "[0-隐私]")
    secret_reminder = ContextDocsUserReminder("个人记忆", "0-隐私/个人记忆.md")
    assert secret_reminder.render(_stub_agent(tmp_vault, privacy=privacy), {}) is None


# ── Task 3: 装配分派 + context_inject 帧 ─────────────────────────────────────

def _ctx_stub(tmp_path: Path, *, context_docs: str):
    """最小 ctx stub：_build_agent_spec 只读 ai_config / vault_dir / privacy /
    db_conn / ledger_conn（loopback base_url → egress None，无需 DB）。"""
    from server.config.ai import AIConfig

    return SimpleNamespace(
        ai_config=AIConfig(base_url="http://localhost:11434/v1",
                           context_docs=context_docs),
        vault_dir=tmp_path / "vault",
        privacy=None,
        db_conn=None,
        ledger_conn=None,
    )


def test_build_spec_off_has_no_context_reminders(tmp_path: Path):
    """off 档 → user_reminders 无 ContextDocsUserReminder（既有提醒守恒）。"""
    from server.routes.agent import _build_agent_spec

    spec = _build_agent_spec(_ctx_stub(tmp_path, context_docs="off"))
    assert not any(isinstance(r, ContextDocsUserReminder)
                   for r in spec.user_reminders)
    assert [type(r).__name__ for r in spec.user_reminders] == [
        "DocPathUserReminder", "ProposalUserReminder"]


def test_build_spec_live_appends_two_after_proposal(tmp_path: Path):
    """live 档 → user_reminders 末尾追加两条（DocPath/Proposal 之后），
    (label, filename) 序与 CONTEXT_DOC_SPECS 逐字一致。"""
    from server.routes.agent import _build_agent_spec

    spec = _build_agent_spec(_ctx_stub(tmp_path, context_docs="live"))
    assert [type(r).__name__ for r in spec.user_reminders] == [
        "DocPathUserReminder", "ProposalUserReminder",
        "ContextDocsUserReminder", "ContextDocsUserReminder"]
    ctx_docs = [r for r in spec.user_reminders
                if isinstance(r, ContextDocsUserReminder)]
    assert [(r.label, r.filename) for r in ctx_docs] == list(CONTEXT_DOC_SPECS)


class _StubRuntime:
    """最小 Runtime stub：不吐任何事件——context_inject 帧由 chat() 的
    reminder 循环发出，与 runtime 无关（chat 驱动模式照
    test_privacy_docpath_injection，runtime 换 stub）。"""

    async def run(self, agent):
        return
        yield  # pragma: no cover


def _frame_agent(vault: Path):
    """按 live 档装配的 Agent：两条 ContextDocsUserReminder + stub runtime。"""
    from server.agent import Agent, AgentSpec, ModelConfig

    spec = AgentSpec(
        system_prompt="test",
        model=ModelConfig(model_id="m", base_url="http://x", api_key="k"),
        user_reminders=[ContextDocsUserReminder(label, fn)
                        for label, fn in CONTEXT_DOC_SPECS],
        vault_dir=vault,
    )
    return Agent(spec, runtime=_StubRuntime())


def _chat_events(agent, message: str):
    import asyncio

    async def run():
        return [e async for e in agent.chat(message)]

    return asyncio.run(run())


def test_chat_yields_frame_only_on_actual_injection(tmp_vault: Path):
    """帧发射钉：首轮实际追注两条 → context_inject ×2（label/content 与渲染
    逐字一致）；同文二轮去重跳过 → 无帧；三轮改 个人记忆.md → 仅该条再发
    （维护指南未变无帧），历史 append-only（新旧 [个人记忆] 行并存）。"""
    agent = _frame_agent(tmp_vault)

    events = _chat_events(agent, "one")
    frames = [e for e in events if e.type == "context_inject"]
    assert [f.data["label"] for f in frames] == ["个人记忆", "维护指南"]
    assert frames[0].data["content"].startswith("[个人记忆]\n")
    assert "记得每周日复盘。" in frames[0].data["content"]
    assert frames[1].data["content"].startswith("[维护指南]\n")

    # 同文二轮 → 去重跳过，无帧
    events = _chat_events(agent, "two")
    assert not [e for e in events if e.type == "context_inject"]

    # 三轮改 个人记忆.md → 仅该条再发
    _write(tmp_vault, "个人记忆.md", "记得每周日复盘。（更新）\n")
    events = _chat_events(agent, "three")
    frames = [e for e in events if e.type == "context_inject"]
    assert [f.data["label"] for f in frames] == ["个人记忆"]
    assert "（更新）" in frames[0].data["content"]

    # append-only：历史保留新旧两条 [个人记忆] 行
    mem_lines = [m for m in agent.messages
                 if m.get("role") == "user"
                 and str(m.get("content", "")).startswith("[个人记忆]")]
    assert len(mem_lines) == 2