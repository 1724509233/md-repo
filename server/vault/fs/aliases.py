"""手工别名族表（``index/aliases.md``）的解析与装载（spec 2026-11-25 §4）。

解析器是纯函数、**永不抛**（fail-open：检索面绝不因词表笔误 500——与
sync_lock「不可读按 stale」同族纪律）。每族 = 一个概念的多词形登记，成员
必须经索引侧同一 token 化链（``tokenize_normalized``）归一后恰 1 个 token
——对称性 by construction，复合场景归轨 1 管。

消费模型（§5.4，用户裁决 D5）：**每查询全量读、无缓存层**——封顶规模
（200 族）解析成本 <1ms，买断整个陈旧缓存病族（MCP 长驻 / 代际竞争）。
"""
from __future__ import annotations

import logging
from pathlib import Path

from .segmenter import tokenize_normalized

logger = logging.getLogger(__name__)

#: 词表在 vault 内的固定相对路径。**只认这一个路径**——md 冲突副本
#: （``aliases.conflict-<device>.md``）天然不被读取（跨设备分叉属既有意志，
#: spec §4.5），全库 glob 禁止在此出现。
ALIASES_REL_PATH = "index/aliases.md"

#: 全表族数硬上限（超限尾部忽略 + warn；spec §4.3）。
ALIASES_MAX_FAMILIES = 200

#: 每族成员数区间（归一去重后；越界整族忽略 + warn）。
_MIN_MEMBERS, _MAX_MEMBERS = 2, 10

#: 词表缺失 warn-once 旗标（每进程）：缺失 ⇒ ()+warn（含路径）是计划契约，
#: 但每查询全量读的消费模型下无表用户不得刷屏；warn-once 保留「登记了却
#: 路径拼错（如 index/Aliases.md）」的首次可辨性。
_warned_missing = False


def _member_products(members: list[str]) -> str:
    """成员 → 归一产物对照串（warn 用；I5：两种病要可分辨）。"""
    return ", ".join(f"{m}→{tokenize_normalized(m)}" for m in members)


def parse_alias_families(text: str) -> list[frozenset[str]]:
    """解析词表文本为族列表（纯函数，永不抛）。

    族行 = ``- 词形1, 词形2[, 词形3 …]``；其余行（标题/引用/空行/非列表
    行）忽略。忽略路径全部 warn（原文行 + 各成员归一产物）。
    """
    families: list[frozenset[str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped.startswith("- "):
            continue
        members = [m.strip() for m in stripped[2:].split(",") if m.strip()]
        terms: list[str] = []
        for m in members:
            toks = tokenize_normalized(m)
            if len(toks) != 1:
                logger.warning(
                    "aliases line %d 整族忽略（成员须归一为恰 1 token）: %s",
                    lineno, _member_products(members))
                break
            terms.append(toks[0])
        else:
            uniq = set(terms)
            if len(uniq) < _MIN_MEMBERS:
                logger.warning(
                    "aliases line %d 整族忽略（去重后成员 <2）: %s",
                    lineno, _member_products(members))
                continue
            if len(uniq) > _MAX_MEMBERS:
                logger.warning(
                    "aliases line %d 整族忽略（成员 >%d）: %s",
                    lineno, _MAX_MEMBERS, _member_products(members))
                continue
            families.append(frozenset(uniq))
    if len(families) > ALIASES_MAX_FAMILIES:
        logger.warning(
            "aliases 族数 %d 超上限 %d，尾部族被忽略（请盘点收敛）",
            len(families), ALIASES_MAX_FAMILIES)
        families = families[:ALIASES_MAX_FAMILIES]
    return families


def load_alias_families(vault_dir: Path | str) -> tuple[frozenset[str], ...]:
    """读 ``vault/index/aliases.md`` 并解析（每查询调用，无缓存，永不抛）。

    缺失/IO 错/解码错 ⇒ ``()`` + warn（含路径）。BOM 剥离 + CRLF 由
    ``splitlines``/``utf-8-sig`` 兜住（Windows 同步面必现）。
    """
    path = Path(vault_dir) / ALIASES_REL_PATH
    global _warned_missing
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        # 任何 IO/解码错都 fail-open（词表笔误不得击穿检索面）；缺失是
        # 常态（多数用户无表）⇒ warn-once，其余错误每次都 warn（含路径）。
        if isinstance(exc, FileNotFoundError):
            if not _warned_missing:
                _warned_missing = True
                # POSIX 正典化（同 c485215 先例）：Path 对象在 Windows 渲染
                # 反斜杠，「登记请用此路径」的契约形态是 vault 相对正典路径。
                logger.warning("aliases 词表缺失（按空表降级；登记请用此路径）: %s",
                               path.as_posix())
        else:
            logger.warning("aliases 读取失败（按空表降级）: %s — %s",
                           path.as_posix(), exc)
        return ()
    return tuple(parse_alias_families(text))
