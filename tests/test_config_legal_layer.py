"""v2.2 Q7/Q9: legal-layer fail-fast — undeclared tools / verbs are
start-time errors, not fail-open defaults. executor role is exempt.

Test matrix (Task 5 Step 1, each asserts ValueError + message substring):
1) LLM role missing tools → "tools is required"
2) tools contains propose (alias or any propose_* member), no verbs →
   "verbs is required"
3) tools contains propose (alias or any propose_* member) + write_doc →
   "no direct write" (ADR-0004 line)
4) is_executor: true and no tools → passes (exempt)
5) legal combination (reads + write_doc, no propose) → passes
"""
from __future__ import annotations

from pathlib import Path

import pytest

from server.config import load_background_agents


def _write_config(tmp_path: Path, body: str) -> Path:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(body, encoding="utf-8")
    return cfg


def _ensure_prompt(tmp_path: Path) -> None:
    prompts = tmp_path / "prompts"
    prompts.mkdir(exist_ok=True)
    (prompts / "p.md").write_text("p", encoding="utf-8")


def _agent_yaml(alias="role", target="notes", extra="") -> str:
    """One background agent; ``extra`` = additional indented YAML keys."""
    return (
        "background_agents:\n"
        f"  - alias: {alias}\n"
        "    cron: \"0 3 * * *\"\n"
        f"    target_dir: {target}\n"
        "    prompt: prompts/p.md\n"
        f"{extra}"
        "    model:\n      model_id: qwen\n      base_url: http://x\n"
    )


def _setup(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    vault.mkdir()
    _ensure_prompt(tmp_path)
    return vault


def test_llm_role_missing_tools_rejected(tmp_path: Path):
    """1) LLM role without an explicit tools declaration → fail-fast.

    An undeclared whitelist would fail open to every registered tool —
    the v2 legal layer forbids that default (Q7).
    """
    vault = _setup(tmp_path)
    cfg = _write_config(tmp_path, _agent_yaml())  # no tools key
    with pytest.raises(ValueError, match="tools is required"):
        load_background_agents(str(cfg), vault)


def test_propose_without_verbs_rejected(tmp_path: Path):
    """2) tools contains propose but no verbs → fail-fast (Q9)."""
    vault = _setup(tmp_path)
    cfg = _write_config(tmp_path,
                        _agent_yaml(extra="    tools: [read_doc, propose]\n"))
    with pytest.raises(ValueError, match="verbs is required"):
        load_background_agents(str(cfg), vault)


def test_propose_and_write_doc_together_rejected(tmp_path: Path):
    """3) a role holding both propose and write_doc → ADR-0004 boundary line.

    Proposal roles have no direct write — the final-review gate must not
    be bypassable. verbs is declared so the check under test is #3.
    """
    vault = _setup(tmp_path)
    cfg = _write_config(tmp_path, _agent_yaml(
        extra="    tools: [read_doc, propose, write_doc]\n"
              "    verbs: [summary]\n"))
    with pytest.raises(ValueError, match="no direct write"):
        load_background_agents(str(cfg), vault)


def test_executor_exempt_from_tools_requirement(tmp_path: Path):
    """4) is_executor: true and no tools → passes (executors have no LLM
    tool surface — the framework runs the deterministic loop instead)."""
    vault = _setup(tmp_path)
    cfg = _write_config(tmp_path,
                        _agent_yaml(alias="executor", target=".",
                                    extra="    is_executor: true\n"))
    agents = load_background_agents(str(cfg), vault)
    assert [a.alias for a in agents] == ["executor"]
    assert agents[0].is_executor is True
    assert agents[0].tools is None


def test_legal_reads_plus_write_doc_allowed(tmp_path: Path):
    """5) legal combination: reads + write_doc, no propose → passes with
    the declared whitelist parsed verbatim (no propose → verbs N/A)."""
    vault = _setup(tmp_path)
    cfg = _write_config(tmp_path, _agent_yaml(
        extra=("    tools: [read_doc, search_docs, list_files, recent_changes, "
               "get_related_docs, recall_stats, write_doc]\n")))
    agents = load_background_agents(str(cfg), vault)
    a = agents[0]
    assert a.tools == ("read_doc", "search_docs", "list_files",
                       "recent_changes", "get_related_docs", "recall_stats",
                       "write_doc")
    assert a.verbs is None


# ── 家族感知（spec 2026-11-26 §3.3/§6-5）：别名与具体成员两形同判 ──────────
# 加载器错误文案字面不变（SettingsPage.js 的 422 定位正则依赖）。

@pytest.mark.parametrize("tool_entry", [
    "propose",                # 白名单兼容别名（D4）
    "propose_summary",        # 具体成员（分型拆分后注册名，D1）
    "propose_entity_index",   # auto 型成员同样触发 verbs 必填
])
def test_family_member_or_alias_without_verbs_rejected(tmp_path: Path,
                                                       tool_entry: str):
    """2') tools 含家族任一成员（或别名）而无 verbs → fail-fast。"""
    vault = _setup(tmp_path)
    cfg = _write_config(tmp_path, _agent_yaml(
        extra=f"    tools: [read_doc, {tool_entry}]\n"))
    with pytest.raises(ValueError, match="verbs is required"):
        load_background_agents(str(cfg), vault)


@pytest.mark.parametrize("tool_entry", [
    "propose",
    "propose_errata",
])
def test_family_member_plus_write_doc_rejected(tmp_path: Path,
                                               tool_entry: str):
    """3') 家族成员（或别名）+ write_doc 同持 → ADR-0004 分界线 fail-fast。"""
    vault = _setup(tmp_path)
    cfg = _write_config(tmp_path, _agent_yaml(
        extra=f"    tools: [read_doc, {tool_entry}, write_doc]\n"
              "    verbs: [summary]\n"))
    with pytest.raises(ValueError, match="no direct write"):
        load_background_agents(str(cfg), vault)


def test_family_member_with_verbs_legal(tmp_path: Path):
    """家族成员 + verbs 的合法组合 → 原样解析通过（零 config 迁移的另一形，
    raw 存储不受家族判定影响）。"""
    vault = _setup(tmp_path)
    cfg = _write_config(tmp_path, _agent_yaml(
        extra="    tools: [read_doc, propose_summary]\n"
              "    verbs: [summary]\n"))
    agents = load_background_agents(str(cfg), vault)
    assert agents[0].tools == ("read_doc", "propose_summary")
    assert agents[0].verbs == ("summary",)


# ── Task 6: real config.yaml migration (integration) ───────────────────────

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_real_config_yaml_v2_migration(tmp_path: Path):
    """Task 6 integration: the repo's real config.yaml loads under the v2
    legal layer — structural assertions only (review F14): the load call
    passing IS the legal-layer check (fail-fast, no ValueError), aliases
    are unique, and the three architecture roles are present
    (consolidator = proposal channel, sentinel = report channel,
    executor = exempt framework role).

    The exact alias set / per-agent tools / verbs / target_dirs are
    machine-local config state and may evolve — not pinned here.

    Vault = a temp dir: load_background_agents is pure path resolution
    (no vault filesystem access), so the real vault is not required.
    """
    cfg = REPO_ROOT / "config.yaml"
    if not cfg.is_file():
        pytest.skip("config.yaml not present in this checkout")
    if not any(line.startswith("background_agents:")
               for line in cfg.read_text(encoding="utf-8").splitlines()):
        pytest.skip("local config.yaml has no active background_agents "
                    "section (config.yaml is untracked user-local state)")
    vault = tmp_path / "vault"
    vault.mkdir()
    agents = load_background_agents(str(cfg), vault)   # legal layer 校验：非法即 raise
    by_alias = {a.alias: a for a in agents}
    assert len(by_alias) == len(agents)                # 别名唯一
    assert {"consolidator", "sentinel", "executor"} <= set(by_alias)  # 架构角色；不钉完整集合
