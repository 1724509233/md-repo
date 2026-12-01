"""Client configuration loading."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
import os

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


def load_client_config(config_path: str) -> ClientConfig:
    """Read a YAML config file and extract the 'client' section.

    Raises FileNotFoundError if the config file does not exist.
    """
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    client = data.get("client")
    if not isinstance(client, dict):
        raise ValueError(f"Config file {config_path} missing 'client' section")

    vault = Path(os.path.expanduser(client["vault_dir"]))
    if not vault.is_absolute():
        # Relative vault_dir resolves against the config file's directory,
        # not the process cwd (mirrors the server-side resolution contract).
        vault = path.parent / vault

    return ClientConfig(
        server_url=client["server_url"].rstrip("/"),
        vault_dir=vault.resolve(),
        device_name=client["device_name"],
        poll_interval=int(client.get("poll_interval", 300)),
        archive=client.get("archive") if isinstance(client.get("archive"), dict) else None,
    )
