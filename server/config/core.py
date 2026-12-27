"""Server config loading."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .ai import AIConfig, parse_sampling
from .log import LogConfig
from ..core.privacy import parse_privacy_dirs


@dataclass
class ServerConfig:
    host: str
    port: int
    vault_dir: Path
    ai: AIConfig | None = None
    log: LogConfig = field(default_factory=LogConfig)
    mcp_write_token: str = ""
    lan_exposure: bool = False
    privacy_dirs: tuple[str, ...] = ()
    # 归档飞轮 API 门（spec 2026-12-01 §3.3.1）：server.archive.api_token；
    # 空 = /api/archive/* 三端点恒 404（默认保守，红线 6：写通道默认关）。
    archive_token: str = ""
    # GC cron（gc-off-write-path §4.2/§5）：maintenance.gc_cron，默认每天
    # 凌晨 3 点低峰；无热生效（重启应用）。校验不在 load（宽容惯例），
    # fail-fast 在 build_runtime 首行（spec §4.2/§6）。
    gc_cron: str = "0 3 * * *"


def is_loopback(host: str) -> bool:
    """Loopback bind hosts: localhost, ::1, and the 127.0.0.0/8 block.

    Single definition shared by the LAN gate (server/main.py startup) and
    the egress endpoint classifier (spec §1/§4-2). Anything else —
    including the wildcard 0.0.0.0 and "" — is non-loopback.
    """
    return host == "localhost" or host == "::1" or host.startswith("127.")


def lan_gate_check(host: str, lan_exposure: bool) -> None:
    """Hard LAN gate (redline 6: 默认保守、放开显式).

    A non-loopback bind host without the explicit ``lan_exposure: true``
    opt-in raises ValueError. Called ONLY from server/main.py's startup
    path — deliberately NOT from load_server_config: MCP stdio shares that
    loader and listens on nothing, so legacy ``host: 0.0.0.0`` configs must
    keep loading there (spec §1 闸门落点钉死).
    """
    if lan_exposure or is_loopback(host):
        return
    raise ValueError(
        f"server.host '{host}' 绑定非回环地址且 lan_exposure 未开启，拒绝启动。"
        "非回环监听意味着局域网内任何人可读写 vault、批准提案（无鉴权面）。"
        "如确需局域网访问，请在 config.yaml 的 server: 节显式加一行 "
        "lan_exposure: true。"
    )


def _parse_ai_tools(tools_raw) -> list[str] | None:
    """Parse the ``ai.tools`` whitelist (main agent tool surface) — shape only.

    Shape: a list of tool names. Absent/None → None (all tools, backward
    compatible — the default has always been the full registry). Explicitly
    empty or malformed lists raise ValueError at load (fail-fast — no
    fail-open default; an empty whitelist must not silently grant every
    tool).

    Membership (each name must exist in the agent tool registry) is NOT
    checked here: config may not import the registry upward (R5 pinned
    ``server/config`` source, card 13). The registry owner validates —
    ``agent.tools.validate_tool_whitelists`` runs at every assembly point
    right after ``load_server_config`` (startup fail-fast preserved).
    """
    if tools_raw is None:
        return None
    if not isinstance(tools_raw, list):
        raise ValueError(
            f"ai.tools must be a list of tool names, got {type(tools_raw).__name__}")
    if not tools_raw:
        raise ValueError(
            "ai.tools must not be empty (omit the key to enable all tools)")
    if not all(isinstance(t, str) and t for t in tools_raw):
        raise ValueError(
            f"ai.tools must be a list of non-empty strings")
    return tools_raw


def load_server_config(config_path: str) -> ServerConfig:
    """Read a YAML config file and extract the 'server' section.

    Raises FileNotFoundError if the config file does not exist.
    Log settings are parsed and validated by LogConfig.from_raw (fail-fast).
    """
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    server = data.get("server")
    if not isinstance(server, dict):
        raise ValueError(f"Config file {config_path} missing 'server' section")

    ai_raw = data.get("ai")
    ai_cfg = None
    if isinstance(ai_raw, dict) and "base_url" in ai_raw:
        # context_docs 两档注入开关（spec 2026-12-04 context-docs-injection
        # Task 1）：值域 {off, live}，缺省 live；大小写/空白宽容（strip+lower），
        # 值域外 fail-fast——消息 ai.context_docs 前缀 = 设置页段名锚
        # （照 parse_sampling 契约；校验留在此处，不进采样六键专用的 parse_sampling）。
        # YAML 1.1 裸 off 被 PyYAML 解析为 bool False（布尔词表含 off/Off/OFF/no），
        # False 是唯一有意义映射 → off；on/True 无对应档，落值域校验炸。设置页
        # ruamel 写回同样把字符串 "off" dump 成裸 off（实测），此宽容是设置面
        # round-trip 的必要条件（task-1-report §偏离）。
        cd_raw = ai_raw.get("context_docs", "live")
        if cd_raw is False:
            context_docs = "off"
        else:
            context_docs = str(cd_raw).strip().lower()
        if context_docs not in {"off", "live"}:
            raise ValueError(
                f"ai.context_docs must be one of off/live, got {cd_raw!r}")
        ai_cfg = AIConfig(
            base_url=ai_raw["base_url"],
            api_key=ai_raw.get("api_key", ""),
            model=ai_raw.get("model", "qwen2.5:14b"),
            max_tokens=int(ai_raw.get("max_tokens", 4096)),
            temperature=float(ai_raw.get("temperature", 0.7)),
            context_window=int(ai_raw.get("context_window", 16384)),
            max_rounds=int(ai_raw.get("max_rounds", 15)),
            read_doc_max_chars=int(ai_raw.get("read_doc_max_chars", 4000)),
            confirm_timeout=float(ai_raw.get("confirm_timeout", 300.0)),
            tools=_parse_ai_tools(ai_raw.get("tools")),
            context_docs=context_docs,
            # 采样六键（2026-11-30）：仅在存在且非 None 时 float()/int()/str 化，
            # 缺省 None = 不下发该参数（跟随服务端缺省）。键名与 AIConfig 字段同名，
            # 故直接 ** 展开；越界 fail-fast（消息 ai.<key> 前缀 = 设置页段名锚）。
            **parse_sampling(ai_raw, "ai"),
        )

    # MCP write-channel auth (user decision 2026-11-17): top-level `mcp:`
    # section, same lenient convention as `ai:` — absent section/empty
    # token = "" (the write channel stays closed; the MCP stdio process
    # then runs unauthenticated: main area read-only + propose).
    mcp_raw = data.get("mcp")
    mcp_write_token = ""
    if isinstance(mcp_raw, dict):
        mcp_write_token = str(mcp_raw.get("write_token", "") or "")

    # Privacy read boundary (spec 2026-11-18 §2.1): top-level `privacy:`
    # section, dirs list validated fail-fast (same lenient-section
    # convention as `mcp:` — absent section = () = mechanism lazy).
    privacy_raw = data.get("privacy")
    privacy_dirs: tuple[str, ...] = ()
    if isinstance(privacy_raw, dict):
        privacy_dirs = parse_privacy_dirs(privacy_raw.get("dirs"))

    # lan_exposure 严格 bool（评审 P2a）：bool() 会把 "false"（非空字符串）
    # 吞成 True——写错的显式拒绝必须炸在加载时，不得静默变成误开/没开。
    lan_raw = server.get("lan_exposure", False)
    if not isinstance(lan_raw, bool):
        raise ValueError(
            f"server.lan_exposure must be a bool (true/false), "
            f"got {lan_raw!r} ({type(lan_raw).__name__})")

    # 归档飞轮 API 门（spec 2026-12-01 §3.3.1）：server 节下的 `archive:`
    # 子段，同 `mcp:` 的宽容惯例——缺段/空值 = ""（三端点恒 404，默认关）。
    archive_raw = server.get("archive")
    archive_token = ""
    if isinstance(archive_raw, dict):
        archive_token = str(archive_raw.get("api_token", "") or "")

    # GC cron（gc-off-write-path §4.2/§5）：顶层 `maintenance:` 段，同
    # `mcp:`/`privacy:` 的宽容惯例——缺段/缺键 = 默认 "0 3 * * *"。
    # **不在此校验**：非法表达式的 fail-fast 在 build_runtime 首行
    # （spec §4.2/§6——加载器保持宽容，服务启动才拒病配置）。
    maint_raw = data.get("maintenance")
    gc_cron = "0 3 * * *"
    if isinstance(maint_raw, dict) and maint_raw.get("gc_cron") is not None:
        gc_cron = str(maint_raw["gc_cron"])

    return ServerConfig(
        host=server["host"],
        port=int(server["port"]),
        vault_dir=Path(os.path.expanduser(server["vault_dir"])).resolve(),
        ai=ai_cfg,
        log=LogConfig.from_raw(server, str(path)),
        mcp_write_token=mcp_write_token,
        lan_exposure=lan_raw,
        privacy_dirs=privacy_dirs,
        archive_token=archive_token,
        gc_cron=gc_cron,
    )
