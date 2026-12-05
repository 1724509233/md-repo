"""Client configuration loading.

配置载体分家（spec 2026-12-05 §1）：client/CLI 配置默认在机器级
``~/.config/md-repo/client.yaml``（扁平顶层键，无 ``client:`` 外壳）；
旧形态 ``config.yaml`` 的 ``client:`` 节走兼容支（承重，非死支——
解析器第 ⑤ 档兜底与显式 ``-c config.yaml`` 均可达）。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
import os

#: 扁平 client.yaml 的顶层键（旧 ``client:`` 节内的同名键）。
_FLAT_KEYS = ("server_url", "vault_dir", "device_name", "poll_interval", "archive")


@dataclass
class ClientConfig:
    server_url: str
    vault_dir: Path
    device_name: str
    poll_interval: int
    # Raw `client.archive` section (archive-flywheel, spec 2026-12-01 §3.1).
    # None = section absent = archiving off (pure-replica machines: zero
    # config, zero actions). Parsing/validation lives in client/archive.py.
    archive: dict | None = None


def _machine_config_dir() -> Path:
    """机器级配置目录：默认 ``~/.config/md-repo``（跨平台惯例，不引
    platformdirs）；env ``MD_REPO_HOME`` 非空则覆盖（测试缝 + 部署旋钮，
    与 ``MD_VAULT_MCP_WRITE_TOKEN`` 同构）。"""
    override = os.environ.get("MD_REPO_HOME")
    if override:
        return Path(override)
    return Path.home() / ".config" / "md-repo"


def resolve_config_path(explicit: str | None) -> Path:
    """client.main 与 md-archive 共用的五档查找链（spec §1.2 / D5）。

    ① ``explicit``（-c/argv）非空 → 用（不存在 → 报错）
    ② env ``MD_REPO_CONFIG`` 非空 → 用（直指完整文件路径）
    ③ 机器级 ``_machine_config_dir()/client.yaml`` 存在 → 用
    ④ ``cwd/client.yaml`` 存在 → 用（开发兜底）
    ⑤ ``cwd/config.yaml`` 存在 → 用（旧形态兜底 + 打一行迁移提示）
    ⑥ 全 miss → 报错，消息列出找过的全部路径。
    """
    if explicit:
        path = Path(explicit)
        if not path.exists():
            raise FileNotFoundError(f"Config file not found: {explicit}")
        return path

    env_cfg = os.environ.get("MD_REPO_CONFIG")
    if env_cfg:
        return Path(env_cfg)

    machine = _machine_config_dir() / "client.yaml"
    if machine.exists():
        return machine

    cwd_client = Path.cwd() / "client.yaml"
    if cwd_client.exists():
        return cwd_client

    cwd_legacy = Path.cwd() / "config.yaml"
    if cwd_legacy.exists():
        print("读到旧版 config.yaml，建议迁移到 ~/.config/md-repo/client.yaml")
        return cwd_legacy

    raise FileNotFoundError(
        "未找到 client 配置；已查找：\n"
        f"  - {machine}\n"
        f"  - {cwd_client}\n"
        f"  - {cwd_legacy}"
    )


def load_client_config(config_path: str | Path) -> ClientConfig:
    """Read a client config file: flat top-level keys, or the legacy
    ``client:`` shell (backward compat — reachable via resolver tier ⑤ or
    explicit ``-c config.yaml``).

    Raises FileNotFoundError if the config file does not exist.
    """
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    client = data.get("client")
    if isinstance(client, dict):
        # 旧形态（config.yaml 的 ``client:`` 外壳）——兼容支。
        section = client
    elif any(key in data for key in _FLAT_KEYS):
        # 扁平 client.yaml：顶层键直读。
        section = data
    else:
        # 压根没有 client 面（如已删 client: 节的服务端 config.yaml）——
        # 报错区分形态，而非笼统 missing 'client' section（spec §1.3）。
        raise ValueError(
            "config.yaml 是服务端配置（无 client 节）；"
            "client 配置请放 ~/.config/md-repo/client.yaml"
        )

    vault = Path(os.path.expanduser(section["vault_dir"]))
    if not vault.is_absolute():
        if path.parent == _machine_config_dir():
            # D13：机器级配置必须绝对路径——相对值会漂到
            # ~/.config/md-repo/vault，错得安静。
            raise ValueError(
                f"机器级配置的 vault_dir 必须为绝对路径（相对路径会漂移到 "
                f"{_machine_config_dir()}）：{section['vault_dir']!r}"
            )
        # Relative vault_dir resolves against the config file's directory,
        # not the process cwd (mirrors the server-side resolution contract).
        vault = path.parent / vault

    return ClientConfig(
        server_url=section["server_url"].rstrip("/"),
        vault_dir=vault.resolve(),
        device_name=section["device_name"],
        poll_interval=int(section.get("poll_interval", 300)),
        archive=section.get("archive") if isinstance(section.get("archive"), dict) else None,
    )