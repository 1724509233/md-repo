"""TTS tee config (config.yaml 'tts_tee' section, spec 2026-11-29 §5)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

# tts-server voice 白名单（指南 §8）：注册名 [a-z0-9_-]{1,32}；null = 预置默认
_VOICE_RE = re.compile(r"^[a-z0-9_-]{1,32}$")


@dataclass
class TtsTeeConfig:
    """进程内 TTS tee（md-repo → 本机 tts-server）的开关与端点。

    Read from the top-level ``tts_tee:`` section of config.yaml. v1 是
    boot-only 配置（不进设置页热生效面，spec §5：改开关需重启）。Consumed by
    server/routes/agent.py 的装配点（RunHub 诞生处）via ``ctx.tts_tee``。
    """

    enabled: bool = False
    url: str = "ws://127.0.0.1:6006/ws"
    voice: str | None = None  # null = tts 预置默认音色


def load_tts(config_path: str) -> TtsTeeConfig:
    """Read the optional top-level 'tts_tee' section.

    Absent section (or absent keys) → defaults (off / 6006 / null).
    Fail-fast (loader = startup validation, spec 2026-11-22 §3.1 pattern
    per server/config/search.py): non-mapping section, a url not starting
    with ws:// or wss://, a voice that is neither null nor
    ``[a-z0-9_-]{1,32}``, or a non-bool enabled raise ValueError carrying
    the ``tts_tee`` locator so the settings route can localize the 422.
    """
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    raw = data.get("tts_tee")
    if raw is None:
        return TtsTeeConfig()
    if not isinstance(raw, dict):
        raise ValueError(
            f"Config file {config_path}: tts_tee. section must be a mapping, "
            f"got {type(raw).__name__}")

    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError(
            f"Config file {config_path}: tts_tee.enabled must be a bool, "
            f"got {enabled!r}")
    url = raw.get("url", "ws://127.0.0.1:6006/ws")
    if not isinstance(url, str) or not url.startswith(("ws://", "wss://")):
        raise ValueError(
            f"Config file {config_path}: tts_tee.url must start with ws:// or "
            f"wss://, got {url!r}")
    voice = raw.get("voice", None)
    if voice is not None and (not isinstance(voice, str)
                              or not _VOICE_RE.match(voice)):
        raise ValueError(
            f"Config file {config_path}: tts_tee.voice must be null or match "
            f"[a-z0-9_-]{{1,32}}, got {voice!r}")
    return TtsTeeConfig(enabled=enabled, url=url, voice=voice)
