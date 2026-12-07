"""Tests for server.config and client.config."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from client.config import load_client_config, resolve_config_path
from server.config import load_background_agents, load_server_config


def test_load_server_config(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "server:\n"
        "  host: 0.0.0.0\n"
        "  port: 9888\n"
        "  vault_dir: ./vault\n",
        encoding="utf-8",
    )
    cfg = load_server_config(str(cfg_file))
    assert cfg.host == "0.0.0.0"
    assert cfg.port == 9888
    assert cfg.vault_dir == Path("./vault").resolve()


def test_load_server_config_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_server_config(str(tmp_path / "nope.yaml"))


def _server_cfg_file(tmp_path: Path, extra: str = "") -> Path:
    """Write a minimal server config with ``extra`` YAML lines appended."""
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "server:\n"
        "  host: 0.0.0.0\n"
        "  port: 9888\n"
        "  vault_dir: ./vault\n"
        f"{extra}",
        encoding="utf-8",
    )
    return cfg_file


def test_server_config_log_defaults(tmp_path: Path) -> None:
    cfg = load_server_config(str(_server_cfg_file(tmp_path)))
    assert cfg.log.level == "INFO"
    assert cfg.log.dir == ".sync/logs"
    assert cfg.log.retention_days == 30


def test_server_config_log_values_parse(tmp_path: Path) -> None:
    cfg = load_server_config(str(_server_cfg_file(tmp_path,
        "  log_level: debug\n"
        "  log_dir: /var/log/md-vault\n"
        "  log_retention_days: 7\n")))
    assert cfg.log.level == "DEBUG"
    assert cfg.log.dir == "/var/log/md-vault"
    assert cfg.log.retention_days == 7


def test_server_config_log_dir_relative(tmp_path: Path) -> None:
    cfg = load_server_config(str(_server_cfg_file(tmp_path,
        "  log_dir: logs/sub\n")))
    assert cfg.log.dir == "logs/sub"


@pytest.mark.parametrize("level", ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"])
def test_server_config_log_level_valid(tmp_path: Path, level: str) -> None:
    cfg = load_server_config(str(_server_cfg_file(tmp_path,
        f"  log_level: {level}\n")))
    assert cfg.log.level == level


@pytest.mark.parametrize("level", ["VERBOSE", "WARN", "TRACE", ""])
def test_server_config_log_level_invalid(tmp_path: Path, level: str) -> None:
    with pytest.raises(ValueError, match="log_level"):
        load_server_config(str(_server_cfg_file(tmp_path,
            f"  log_level: {level}\n")))


@pytest.mark.parametrize("days", [0, -1])
def test_server_config_retention_days_too_small(tmp_path: Path, days: int) -> None:
    with pytest.raises(ValueError, match="log_retention_days"):
        load_server_config(str(_server_cfg_file(tmp_path,
            f"  log_retention_days: {days}\n")))


def test_server_config_retention_days_non_numeric(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="log_retention_days"):
        load_server_config(str(_server_cfg_file(tmp_path,
            "  log_retention_days: a lot\n")))


def test_load_client_config(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "client:\n"
        "  server_url: http://192.168.1.100:9888\n"
        "  vault_dir: ./vault\n"
        "  device_name: mac\n"
        "  poll_interval: 300\n",
        encoding="utf-8",
    )
    cfg = load_client_config(str(cfg_file))
    assert cfg.server_url == "http://192.168.1.100:9888"
    # vault_dir is resolved to an absolute path (same as the server side).
    assert cfg.vault_dir == (tmp_path / "vault").resolve()
    assert cfg.device_name == "mac"
    assert cfg.poll_interval == 300


def test_load_client_config_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_client_config(str(tmp_path / "nope.yaml"))


# ── resolve_config_path: 五档查找链（spec 2026-12-05 §1.2 / D5）──────────
# 测试一律走缝：MD_REPO_HOME 指 tmp 子目录（conftest autouse 已兜底，
# 这里显式再设一遍以自足）；零真实 home 触碰。

def test_resolve_explicit_wins(tmp_path: Path, monkeypatch) -> None:
    # explicit 路径存在 → 直接返回，无视机器级/cwd
    machine = tmp_path / "machine-home"
    machine.mkdir()
    (machine / "client.yaml").write_text("server_url: http://m\n", encoding="utf-8")
    monkeypatch.setenv("MD_REPO_HOME", str(machine))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "client.yaml").write_text("server_url: http://cwd\n", encoding="utf-8")
    explicit = tmp_path / "custom.yaml"
    explicit.write_text("server_url: http://explicit\n", encoding="utf-8")
    assert resolve_config_path(str(explicit)) == explicit


def test_resolve_md_repo_config_env(tmp_path: Path, monkeypatch) -> None:
    # MD_REPO_CONFIG 直指文件 → 仅次于 explicit，压过机器级
    machine = tmp_path / "machine-home"
    machine.mkdir()
    (machine / "client.yaml").write_text("server_url: http://m\n", encoding="utf-8")
    monkeypatch.setenv("MD_REPO_HOME", str(machine))
    env_cfg = tmp_path / "env.yaml"
    env_cfg.write_text("server_url: http://env\n", encoding="utf-8")
    monkeypatch.setenv("MD_REPO_CONFIG", str(env_cfg))
    assert resolve_config_path(None) == env_cfg
    # explicit 仍压过 env
    explicit = tmp_path / "explicit.yaml"
    explicit.write_text("server_url: http://e\n", encoding="utf-8")
    assert resolve_config_path(str(explicit)) == explicit


def test_resolve_machine_level_default(tmp_path: Path, monkeypatch) -> None:
    # MD_REPO_HOME→tmp子目录；放入 client.yaml → 命中机器级（压过 cwd）
    machine = tmp_path / "machine-home"
    machine.mkdir()
    cfg = machine / "client.yaml"
    cfg.write_text("server_url: http://m\n", encoding="utf-8")
    monkeypatch.setenv("MD_REPO_HOME", str(machine))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "client.yaml").write_text("server_url: http://cwd\n", encoding="utf-8")
    assert resolve_config_path(None) == cfg


def test_resolve_cwd_client_yaml_fallback(tmp_path: Path, monkeypatch) -> None:
    # 机器级无、cwd 有 client.yaml → 命中 cwd
    monkeypatch.setenv("MD_REPO_HOME", str(tmp_path / "machine-home"))  # 不存在
    monkeypatch.chdir(tmp_path)
    cfg = tmp_path / "client.yaml"
    cfg.write_text("server_url: http://cwd\n", encoding="utf-8")
    assert resolve_config_path(None) == cfg


def test_resolve_cwd_config_yaml_legacy(tmp_path: Path, monkeypatch, capsys) -> None:
    # 机器级/cwd client.yaml 皆无、cwd 有 config.yaml → 命中 + 打迁移提示
    monkeypatch.setenv("MD_REPO_HOME", str(tmp_path / "machine-home"))
    monkeypatch.chdir(tmp_path)
    cfg = tmp_path / "config.yaml"
    cfg.write_text("client:\n  server_url: http://legacy\n", encoding="utf-8")
    assert resolve_config_path(None) == cfg
    out = capsys.readouterr().out
    assert "迁移" in out and "client.yaml" in out


def test_resolve_all_miss_raises(tmp_path: Path, monkeypatch) -> None:
    # 全 miss → 报错消息列出找过的全部路径
    monkeypatch.setenv("MD_REPO_HOME", str(tmp_path / "machine-home"))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(FileNotFoundError) as exc:
        resolve_config_path(None)
    msg = str(exc.value)
    assert str(tmp_path / "machine-home" / "client.yaml") in msg
    assert str(tmp_path / "client.yaml") in msg
    assert str(tmp_path / "config.yaml") in msg


# ── load_client_config: 扁平 + 旧外壳兼容 + D13（spec §1.3）───────────────

def test_load_client_config_flat(tmp_path: Path) -> None:
    # 顶层扁平键（无 client: 外壳）→ 读对全部键；签名收 Path
    cfg_file = tmp_path / "client.yaml"
    cfg_file.write_text(
        "server_url: http://192.168.1.100:9888/\n"
        f"vault_dir: {(tmp_path / 'vault').as_posix()}\n"
        "device_name: mac\n"
        "poll_interval: 600\n"
        "archive:\n"
        "  enabled: true\n",
        encoding="utf-8",
    )
    cfg = load_client_config(cfg_file)
    assert cfg.server_url == "http://192.168.1.100:9888"  # 尾斜杠剥掉
    assert cfg.vault_dir == (tmp_path / "vault").resolve()
    assert cfg.device_name == "mac"
    assert cfg.poll_interval == 600
    assert cfg.archive == {"enabled": True}


def test_load_client_config_legacy_client_section(tmp_path: Path) -> None:
    # 顶层是 client: mapping → 从其内读（兼容支；:97 旧钉的强化版）
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "client:\n"
        "  server_url: http://legacy.test\n"
        f"  vault_dir: {(tmp_path / 'vault').as_posix()}\n"
        "  device_name: old\n"
        "  poll_interval: 120\n",
        encoding="utf-8",
    )
    cfg = load_client_config(str(cfg_file))
    assert cfg.server_url == "http://legacy.test"
    assert cfg.vault_dir == (tmp_path / "vault").resolve()
    assert cfg.device_name == "old"
    assert cfg.poll_interval == 120
    assert cfg.archive is None


def test_load_client_config_machine_relative_vault_dir_raises(
        tmp_path: Path, monkeypatch) -> None:
    # 机器级来源 + 相对 vault_dir → 报错（D13：不静默漂移到 ~/.config）
    machine = tmp_path / "machine-home"
    machine.mkdir()
    monkeypatch.setenv("MD_REPO_HOME", str(machine))
    cfg_file = machine / "client.yaml"
    cfg_file.write_text(
        "server_url: http://m\n"
        "vault_dir: ./vault\n"
        "device_name: d\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="vault_dir"):
        load_client_config(cfg_file)


def test_load_client_config_no_client_surface_message(tmp_path: Path) -> None:
    # 文件压根无 client 面（如已删 client: 节的服务端 config.yaml）
    # → 报错消息区分形态（spec §1.3 r2-P2-a，非笼统 missing 'client'）
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "server:\n"
        "  host: 0.0.0.0\n"
        "  port: 9888\n"
        "  vault_dir: ./vault\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError) as exc:
        load_client_config(cfg_file)
    assert str(exc.value) == (
        "config.yaml 是服务端配置（无 client 节）；"
        "client 配置请放 ~/.config/md-repo/client.yaml"
    )


# ── background agent trigger source + escalation parsing ─────────────────

def _bg_cfg_file(tmp_path: Path, extra: str = "") -> Path:
    """Write a minimal background_agents config with ``extra`` YAML lines.

    The v2 legal layer requires an explicit tools whitelist on LLM roles —
    the fixture declares a read-only set (no propose → verbs N/A).
    """
    prompt = tmp_path / "prompt.md"
    prompt.write_text("p", encoding="utf-8")
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "background_agents:\n"
        "  - alias: test\n"
        "    cron: '0 3 * * *'\n"
        "    target_dir: notes\n"
        "    prompt: prompt.md\n"
        "    tools: [read_doc, search_docs, list_files, recent_changes]\n"
        "    model:\n"
        "      model_id: m\n"
        f"{extra}",
        encoding="utf-8",
    )
    return cfg_file


def test_trigger_recall_source_parses(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path,
        "    trigger:\n"
        "      source: recall\n"
        "      metric: failed_or_low\n"
        "      arm_count: 10\n"
        "      min_interval_h: 24\n")
    agents = load_background_agents(str(cfg_file), tmp_path)
    assert agents[0].trigger["source"] == "recall"
    assert agents[0].trigger["metric"] == "failed_or_low"
    assert agents[0].trigger["arm_count"] == 10
    assert agents[0].trigger["low_score"] == 0.2  # default


def test_trigger_recall_bad_metric_raises(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path,
        "    trigger:\n"
        "      source: recall\n"
        "      metric: wrong_metric\n")
    with pytest.raises(ValueError, match="metric"):
        load_background_agents(str(cfg_file), tmp_path)


def test_trigger_recall_missing_metric_raises(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path,
        "    trigger:\n"
        "      source: recall\n")
    with pytest.raises(ValueError, match="metric"):
        load_background_agents(str(cfg_file), tmp_path)


def test_trigger_bad_source_raises(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path,
        "    trigger:\n"
        "      source: bogus\n")
    with pytest.raises(ValueError, match="source"):
        load_background_agents(str(cfg_file), tmp_path)


def test_trigger_recall_bad_low_score_raises(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path,
        "    trigger:\n"
        "      source: recall\n"
        "      metric: failed_or_low\n"
        "      low_score: 1.5\n")
    with pytest.raises(ValueError, match="low_score"):
        load_background_agents(str(cfg_file), tmp_path)


def test_trigger_recall_low_score_zero_raises(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path,
        "    trigger:\n"
        "      source: recall\n"
        "      metric: failed_or_low\n"
        "      low_score: 0\n")
    with pytest.raises(ValueError, match="low_score"):
        load_background_agents(str(cfg_file), tmp_path)


def test_trigger_recall_valid_low_score(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path,
        "    trigger:\n"
        "      source: recall\n"
        "      metric: failed_or_low\n"
        "      low_score: 0.5\n")
    agents = load_background_agents(str(cfg_file), tmp_path)
    assert agents[0].trigger["low_score"] == 0.5


def test_trigger_change_source_default(tmp_path: Path):
    """source omitted → defaults to 'change'; events required."""
    cfg_file = _bg_cfg_file(tmp_path,
        "    trigger:\n"
        "      events: [create]\n")
    agents = load_background_agents(str(cfg_file), tmp_path)
    assert agents[0].trigger["source"] == "change"
    assert agents[0].trigger["events"] == ["create"]


def test_trigger_recall_events_ignored(tmp_path: Path):
    """events in a recall trigger is ignored (no error, no crash)."""
    cfg_file = _bg_cfg_file(tmp_path,
        "    trigger:\n"
        "      source: recall\n"
        "      metric: failed_or_low\n"
        "      events: [create]\n")
    agents = load_background_agents(str(cfg_file), tmp_path)
    assert "events" not in agents[0].trigger


def test_escalation_valid(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path,
        "    escalation:\n"
        "      zero_recall_candidate: notify\n"
        "      query_gap_detected: report\n")
    agents = load_background_agents(str(cfg_file), tmp_path)
    assert agents[0].escalation == {
        "zero_recall_candidate": "notify",
        "query_gap_detected": "report",
    }


def test_escalation_absent_is_none(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path)
    agents = load_background_agents(str(cfg_file), tmp_path)
    assert agents[0].escalation is None


def test_escalation_unknown_key_raises(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path,
        "    escalation:\n"
        "      bad_key: notify\n")
    with pytest.raises(ValueError, match="unknown"):
        load_background_agents(str(cfg_file), tmp_path)


def test_escalation_unknown_action_raises(tmp_path: Path):
    cfg_file = _bg_cfg_file(tmp_path,
        "    escalation:\n"
        "      zero_recall_candidate: bad_action\n")
    with pytest.raises(ValueError, match="action"):
        load_background_agents(str(cfg_file), tmp_path)


def test_two_agents_same_target_dir_machine_zone_passes(tmp_path: Path):
    """Two agents sharing the machine-zone scope (both ``target_dir: index``)
    are exempt from the scope-overlap check and both load clean（共享写者面
    豁免；旧提案区豁免随区退役删除，spec 2026-12-07）."""
    (tmp_path / "prompt_a.md").write_text("a", encoding="utf-8")
    (tmp_path / "prompt_b.md").write_text("b", encoding="utf-8")
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "background_agents:\n"
        "  - alias: a\n"
        "    cron: '0 3 * * *'\n"
        "    target_dir: index\n"
        "    prompt: prompt_a.md\n"
        "    report_dir: .reports/a\n"
        "    tools: [read_doc, propose]\n"
        "    verbs: [summary]\n"
        "    model:\n"
        "      model_id: m\n"
        "  - alias: b\n"
        "    cron: '0 4 * * *'\n"
        "    target_dir: index\n"
        "    prompt: prompt_b.md\n"
        "    report_dir: .reports/b\n"
        "    tools: [read_doc, propose]\n"
        "    verbs: [summary]\n"
        "    model:\n"
        "      model_id: m\n",
        encoding="utf-8",
    )
    agents = load_background_agents(str(cfg_file), tmp_path)
    assert len(agents) == 2


def test_five_role_config_loads_clean(tmp_path: Path):
    """A 5-role memory-runtime config (consolidator + proofreader sharing
    the ``index/`` machine zone — nominal scope for propose-only roles,
    spec 2026-12-07 区退役; executor, sentinel, narrator) loads clean. The
    executor role (``is_executor: true``) is exempt from the tools/verbs
    legal layer, so it declares neither."""
    for name in ("consolidator", "proofreader", "executor", "sentinel", "narrator"):
        (tmp_path / f"prompt_{name}.md").write_text(name, encoding="utf-8")
    cfg_file = tmp_path / "config.yaml"
    # 家族两形并存（spec 2026-11-26 D3/D4 零迁移）：consolidator 走 propose
    # 别名，proofreader 写具体成员 propose_summary——加载器都原样存 raw。
    cfg_file.write_text(
        "background_agents:\n"
        "  - alias: consolidator\n"
        "    cron: '0 2 * * *'\n"
        "    target_dir: index\n"
        "    prompt: prompt_consolidator.md\n"
        "    report_dir: .reports/consolidator\n"
        "    tools: [read_doc, search_docs, list_files, recent_changes, get_related_docs, propose]\n"
        "    verbs: [entity_index, relatedness, summary]\n"
        "    model:\n"
        "      model_id: m\n"
        "  - alias: proofreader\n"
        "    cron: '30 3 * * *'\n"
        "    target_dir: index\n"
        "    prompt: prompt_proofreader.md\n"
        "    report_dir: .reports/proofreader\n"
        "    tools: [read_doc, search_docs, list_files, get_related_docs, propose_errata]\n"
        "    verbs: [errata]\n"
        "    model:\n"
        "      model_id: m\n"
        "  - alias: executor\n"
        "    cron: '*/30 * * * *'\n"
        "    target_dir: .\n"
        "    prompt: prompt_executor.md\n"
        "    report_dir: .reports/executor\n"
        "    is_executor: true\n"
        "    model:\n"
        "      model_id: m\n"
        "  - alias: sentinel\n"
        "    cron: '0 9 * * 1'\n"
        "    target_dir: index/reports/sentinel\n"
        "    prompt: prompt_sentinel.md\n"
        "    report_dir: .reports/sentinel\n"
        "    tools: [read_doc, search_docs, list_files, recent_changes, get_related_docs, recall_stats, write_doc]\n"
        "    model:\n"
        "      model_id: m\n"
        "  - alias: narrator\n"
        "    cron: '0 10 * * 0'\n"
        "    target_dir: weekly\n"
        "    prompt: prompt_narrator.md\n"
        "    report_dir: .reports/narrator\n"
        "    tools: [read_doc, search_docs, list_files, recent_changes, get_related_docs, recall_stats, write_doc]\n"
        "    model:\n"
        "      model_id: m\n",
        encoding="utf-8",
    )
    agents = load_background_agents(str(cfg_file), tmp_path)
    assert len(agents) == 5
    assert {a.alias for a in agents} == {
        "consolidator", "proofreader", "executor", "sentinel", "narrator"}
    assert [a for a in agents if a.is_executor][0].alias == "executor"


# ── ai.tools whitelist (main agent tool surface; todo b4620a26) ──────────

def _ai_cfg_file(tmp_path: Path, extra: str = "") -> Path:
    """Write a minimal server config with an ``ai`` section.

    ``extra`` = additional indented keys under ``ai:``.
    """
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_bytes((
        "server:\n"
        "  host: 0.0.0.0\n"
        "  port: 9888\n"
        "  vault_dir: ./vault\n"
        "ai:\n"
        "  base_url: http://localhost:11434/v1\n"
        f"{extra}"
    ).encode("utf-8"))
    return cfg_file


def test_ai_tools_subset_accepted(tmp_path: Path):
    """Explicit whitelist of valid names loads and is preserved as-is."""
    cfg = load_server_config(str(_ai_cfg_file(tmp_path,
        "  tools: [\"read_doc\", \"search_docs\"]\n")))
    assert cfg.ai is not None
    assert cfg.ai.tools == ["read_doc", "search_docs"]


def test_ai_tools_unknown_name_fails_fast(tmp_path: Path):
    """Unknown tool name → ValueError from the registry-owner validator
    (card 13: membership lives in agent.tools, run by the assembly point
    right after load — startup fail-fast preserved), with the bad name plus
    at least one valid name so the typo is fixable."""
    cfg_file = _ai_cfg_file(tmp_path,
        "  tools: [\"read_doc\", \"nope_tool\"]\n")
    cfg = load_server_config(str(cfg_file))
    from server.agent.tools import validate_tool_whitelists
    with pytest.raises(ValueError) as exc:
        validate_tool_whitelists(cfg)
    msg = str(exc.value)
    assert "nope_tool" in msg
    from server.agent.tools import TOOL_REGISTRY
    assert any(name in msg for name in TOOL_REGISTRY)


def test_ai_tools_absent_defaults_none(tmp_path: Path):
    """No tools key → None (= all tools; behavior unchanged)."""
    cfg = load_server_config(str(_ai_cfg_file(tmp_path)))
    assert cfg.ai is not None
    assert cfg.ai.tools is None


def test_ai_tools_empty_list_fails_fast(tmp_path: Path):
    """An explicitly empty whitelist fails fast instead of silently
    falling back to the full toolset (fail-open footgun)."""
    cfg_file = _ai_cfg_file(tmp_path, "  tools: []\n")
    with pytest.raises(ValueError) as exc:
        load_server_config(str(cfg_file))
    assert "empty" in str(exc.value).lower()


# ── mcp.write_token (MCP write-channel auth; user decision 2026-11-17) ────

def test_server_config_mcp_write_token_parses(tmp_path: Path) -> None:
    cfg = load_server_config(str(_server_cfg_file(tmp_path,
        "mcp:\n"
        "  write_token: s3cret\n")))
    assert cfg.mcp_write_token == "s3cret"


def test_server_config_mcp_section_absent_token_empty(tmp_path: Path) -> None:
    """No mcp: section → write channel closed (empty token = unauthenticated)."""
    cfg = load_server_config(str(_server_cfg_file(tmp_path)))
    assert cfg.mcp_write_token == ""


def test_server_config_mcp_write_token_empty_is_empty(tmp_path: Path) -> None:
    """An explicitly empty write_token is the closed state, not a value."""
    cfg = load_server_config(str(_server_cfg_file(tmp_path,
        "mcp:\n"
        "  write_token: \"\"\n")))
    assert cfg.mcp_write_token == ""


# ── server.lan_exposure (LAN hard gate, redline 6; spec §1) ───────────────

def test_server_config_lan_exposure_default_false(tmp_path: Path) -> None:
    """Absent lan_exposure → False (safe default: 默认保守, 放开显式)."""
    cfg = load_server_config(str(_server_cfg_file(tmp_path)))
    assert cfg.lan_exposure is False


def test_server_config_lan_exposure_true(tmp_path: Path) -> None:
    cfg = load_server_config(str(_server_cfg_file(tmp_path,
        "  lan_exposure: true\n")))
    assert cfg.lan_exposure is True


def test_server_config_lan_exposure_explicit_false(tmp_path: Path) -> None:
    """显式 ``lan_exposure: false``（YAML 原生 bool）→ False。"""
    cfg = load_server_config(str(_server_cfg_file(tmp_path,
        "  lan_exposure: false\n")))
    assert cfg.lan_exposure is False


@pytest.mark.parametrize("raw", ['"false"', '"no"', "1", "0", "~", "[true]"])
def test_server_config_lan_exposure_rejects_non_bool(tmp_path: Path,
                                                      raw: str) -> None:
    """评审 P2a：非 bool 值不得被 ``bool()`` 静默吞掉（"false" 是真值陷阱）
    ——配置写错必须炸在加载时，而不是炸成「没开」或「误开」。"""
    with pytest.raises(ValueError, match=r"lan_exposure.*true.*false"):
        load_server_config(str(_server_cfg_file(tmp_path,
            f"  lan_exposure: {raw}\n")))


def test_server_config_nonloopback_host_loads_ungated(tmp_path: Path) -> None:
    """MCP-mis-kill pin (spec §1 闸门落点钉死): the loader performs NO LAN
    gate judgement — a legacy ``host: 0.0.0.0`` config with no flag must
    load clean through load_server_config. MCP stdio shares this loader and
    listens on nothing; only server/main.py's startup path enforces the
    gate (tests/test_lan_gate.py)."""
    cfg = load_server_config(str(_server_cfg_file(tmp_path)))
    assert cfg.host == "0.0.0.0"
    assert cfg.lan_exposure is False


# ── privacy.dirs (model-surface read boundary; spec §2.1) ─────────────────

def _privacy_extra(dirs_entries: list[str]) -> str:
    """Top-level ``privacy: dirs:`` YAML block (JSON quoting = valid YAML)."""
    lines = "".join(f"    - {json.dumps(e)}\n" for e in dirs_entries)
    return f"privacy:\n  dirs:\n{lines}"


def test_privacy_dirs_absent_default_empty(tmp_path: Path) -> None:
    """缺省 [] = 机制惰性（安全默认范式）."""
    cfg = load_server_config(str(_server_cfg_file(tmp_path)))
    assert cfg.privacy_dirs == ()


def test_privacy_dirs_parses_and_dedupes(tmp_path: Path) -> None:
    cfg = load_server_config(str(_server_cfg_file(
        tmp_path, _privacy_extra(["日记", "finance", "日记"]))))
    assert cfg.privacy_dirs == ("日记", "finance")


@pytest.mark.parametrize("entry", [
    "/abs/dir",          # 绝对路径（posix，含 '/'）
    "C:\\vault",         # 绝对路径（Windows 盘符形）
    "..",                # 父目录穿越
    "../x",
    "notes/x",           # 含 '/'（只支持首段目录级）
    "",                  # 空串
    ".sync",             # 系统目录首段
    ".trash",
    ".sync\\x",          # 反斜杠形（首段 .sync）
    # 区退役（spec 2026-12-07）：提案区不再是保留首段——"suggestions" 条目
    # 放行钉在 test_privacy_gates.py::test_privacy_dirs_no_longer_reserve_suggestions。
])
def test_privacy_dirs_invalid_entry_rejected(tmp_path: Path, entry: str) -> None:
    """config 校验拒绝清单（每个非法形态一个 parametrize；spec §2.1）。"""
    with pytest.raises(ValueError, match="privacy.dirs"):
        load_server_config(str(_server_cfg_file(
            tmp_path, _privacy_extra([entry]))))
