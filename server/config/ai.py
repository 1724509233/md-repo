"""AI model config (config.yaml 'ai' section)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# key → (kind, low, high, 人读约束)。kind: num = 闭区间浮点、int = ≥low 整数、
# effort = 闭集枚举字符串。范围与前端预检（SettingsPage MSG_RANGE_* / min）同一契约。
_SAMPLING_SPEC: tuple[tuple[str, str, float, float, str], ...] = (
    ("top_p", "num", 0.0, 1.0, "in [0, 1]"),
    ("top_k", "int", 1.0, 0.0, ">= 1"),
    ("frequency_penalty", "num", -2.0, 2.0, "in [-2, 2]"),
    ("presence_penalty", "num", -2.0, 2.0, "in [-2, 2]"),
    ("reasoning_effort", "effort", 0.0, 0.0, "one of none/low/medium/xhigh"),
    ("thinking_token_budget", "int", 1.0, 0.0, ">= 1"),
)

# 采样参数键名单源（前端 SettingsPage 的 SAMPLE_KEYS 是它的镜像；两处必须逐字同）。
SAMPLING_KEYS: tuple[str, ...] = tuple(spec[0] for spec in _SAMPLING_SPEC)

_REASONING_EFFORTS = frozenset({"none", "low", "medium", "xhigh"})


@dataclass
class AIConfig:
    base_url: str
    api_key: str = ""
    model: str = "qwen2.5:14b"
    max_tokens: int = 4096
    temperature: float = 0.7
    context_window: int = 16384
    max_rounds: int = 15
    read_doc_max_chars: int = 4000
    confirm_timeout: float = 300.0  # ask 确认超时（秒），超时自动拒绝（spec 2026-11-20 §2）
    tools: list[str] | None = None   # 主 agent 工具白名单；None = 未配置 = 全量（未知名启动报错）
    # context_docs 两档注入开关（spec 2026-12-04 context-docs-injection Task 1）：
    # off = 不注入 vault 文档指针；live = 会话内热更新（文档变化才追注）。默认 live。
    context_docs: str = "live"
    # 采样参数（2026-11-30）。None / 缺省 = 不下发该参数（跟随 LLM 服务端缺省），
    # 与 bgagent max_tokens 同语义。top_k 与 thinking_token_budget 非 openai SDK
    # 具名参数，runtime 侧走 extra_body（见 server/agent/runtime.py）。
    top_p: float | None = None
    top_k: int | None = None
    frequency_penalty: float | None = None
    presence_penalty: float | None = None
    reasoning_effort: str | None = None
    thinking_token_budget: int | None = None


def parse_sampling(raw: dict[str, Any], prefix: str) -> dict[str, Any]:
    """解析六个可选采样键（ai 段与 bgagent model 段共用，同一契约单一真相）。

    宽松度仿 temperature：键缺省 / 显式 null / 空串 → None（= 不下发该参数）。
    其余按类型与范围收敛：num = 闭区间浮点、int = 整数（拒绝截断小数的静默
    吞并）、effort = 闭集枚举（大小写不敏感，出域逐字小写）。bool 不当数字。
    违规 fail-fast：ValueError 消息以 ``{prefix}.{key}`` 开头——``ai.`` 前缀
    命中设置页段名启发式（routes/settings.py ``_section_of``），bgagent 前缀
    自带条目定位（spec 2026-11-22 §4.2 前端高亮契约）。
    """
    out: dict[str, Any] = {}
    for key, kind, low, high, req in _SAMPLING_SPEC:
        rawv = raw.get(key)
        if rawv is None or (isinstance(rawv, str) and not rawv.strip()):
            out[key] = None
            continue
        where = f"{prefix}.{key}"
        if kind == "effort":
            effort = str(rawv).strip().lower()
            if effort not in _REASONING_EFFORTS:
                raise ValueError(f"{where} must be {req}, got {rawv!r}")
            out[key] = effort
            continue
        if isinstance(rawv, bool):
            raise ValueError(f"{where} must be a number {req}, got {rawv!r}")
        try:
            num = float(rawv)
        except (TypeError, ValueError):
            raise ValueError(f"{where} must be a number {req}, got {rawv!r}")
        if kind == "num":
            if not (low <= num <= high):
                raise ValueError(f"{where} must be a number {req}, got {rawv!r}")
            out[key] = num
        else:
            if not num.is_integer() or num < low:
                raise ValueError(f"{where} must be an integer {req}, got {rawv!r}")
            out[key] = int(num)
    return out
