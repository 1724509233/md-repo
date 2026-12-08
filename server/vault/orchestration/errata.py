"""勘误卡抽取：frontmatter 法源 → errata_index 投影（写面）。

Spec 2026-12-04-doc-supersession-lifecycle-design §6.1：勘误卡 frontmatter
（``target`` / ``section`` / ``errata_on``）是法源，``errata_index`` 表是
投影。卡居机器区 ``index/errata/*.md``——该区在 ``EXCLUDED_INDEX_DIRS``
排除面内（segments/graph 写面不处理），故本模块**直接扫卡区**
（``_iter_vault_md`` 不遍历 index/），file_ops 钩子必须挂排除守卫**之外**
（守卫内卡事件永不可达）。

target 归一化援引 v3 先例（§3，与 supersession target 同解析规则）：
``_resolve_wikilink`` 全路径优先 / 唯一短名兜底（含 ``.md`` 补齐）；
解析不到 → warn + skip（未关联卡可见，§9-4 补齐面——边不静默蒸发）。
``errata_on`` 同 supersession 规则：YAML 裸日期 / ISO 串 → 规范串；
缺失/非法 → NULL + warn（**绝不造日期**——缺省取抽取日会在每个重建
周期改写历史）。``section`` 原样落表（缺省/非串 → ""，文档级勘误）。
frontmatter 解析复用 ``supersession._frontmatter``（房规同款正则 +
yaml.safe_load，不另起炉灶）。

删除面：卡死 = 行死（``delete_errata_for_cards``——卡是法源实体；与
supersession D18 死端点留表相异：目标消亡不减卡账（§6.4），卡消亡必须
销行）。单文件重抽 delete-first（改 target/删 frontmatter 后旧行不残留）；
全量重建批 clear-first（投影 = 在盘卡可推导集，``graph_rebuild_all``
先例）。
"""
from __future__ import annotations

import logging
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

from ..db.errata_sql import (
    clear_errata,
    count_errata,
    delete_errata_for_cards,
    upsert_errata,
)
from ..fs.link_parser import _clear_wikilink_cache, _resolve_wikilink
from .supersession import _frontmatter

logger = logging.getLogger(__name__)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_errata_card(path: str) -> bool:
    """path → 是否 ``index/errata/`` 下的卡文件。

    顶层 ``index`` 与 ``EXCLUDED_INDEX_DIRS`` 同口径（大小写不敏感——
    ``_is_index_excluded`` / ``_iter_vault_md`` 同款）；``errata/`` 字面
    （机器区名无常量源）；深层同名目录是用户内容（房规）。非 ``.md``
    不入卡集。
    """
    parts = Path(path).parts
    return (len(parts) > 2 and parts[0].lower() == "index"
            and parts[1] == "errata" and path.lower().endswith(".md"))


def _normalize_date(value, card_path: str) -> str | None:
    """``errata_on`` 原始值 → 规范日期串；缺失/非法 → NULL + warn。

    合法形态：YAML 裸日期解析出的 date/datetime（``2026-12-08``）、ISO 串
    （``"2026-12-08"``，``fromisoformat`` 语义校验挡 ``2026-02-30`` 这类
    形似合法）。**绝不造日期**（与 supersession ``_normalize_date`` 同规则）。
    """
    if value is None:
        logger.warning("errata: %s has no errata_on — date NULL", card_path)
        return None
    if isinstance(value, datetime):          # datetime 是 date 子类，先判
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and _ISO_DATE_RE.match(value.strip()):
        try:
            return date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            pass
    logger.warning("errata: %s has invalid errata_on %r — date NULL",
                   card_path, value)
    return None


def _normalize_target(vault_dir: Path, raw, card_path: str) -> str | None:
    """frontmatter ``target`` 原始值 → vault 相对路径；非法/解析不到 → None + warn。

    法源形态 = 目标文档路径串（spec §6.1 ``target: "<目标文档路径>"``）。
    解析规则与 supersession target 同（v3 先例 §3）：``_resolve_wikilink``
    全路径优先 / 唯一短名兜底（含 ``.md`` 补齐）。非串形态（list/数字/
    dict）→ warn + skip（不静默）。
    """
    if raw is None:
        logger.warning("errata: %s has no target — skipped "
                       "(unassociated card)", card_path)
        return None
    if not isinstance(raw, str) or not raw.strip():
        logger.warning("errata: %s target %r is not a path string — skipped",
                       card_path, raw)
        return None
    resolved = _resolve_wikilink(vault_dir, raw.strip())
    if resolved is None:
        logger.warning("errata: cannot resolve target %r declared in %s "
                       "— skipped", raw.strip(), card_path)
    return resolved


def errata_extract_file(
    conn: sqlite3.Connection, vault_dir: Path, path: str
) -> None:
    """单文件幂等抽取（watcher 事件：卡 create/modify → upsert；delete → 行删）。

    门控 = 卡路径（``index/errata/`` 下 ``.md``）；非卡路径立即返回（no-op
    ——与 ``supersession_extract_file`` 同批同站位，file_ops 三action 分支
    挂排除守卫之外）。重抽 delete-first：先清本卡旧行再重插（改 target /
    删 frontmatter 后旧行不残留——投影恒随法源可再推导）。卡不在盘 = 卡死
    → ``delete_errata_for_cards`` 删其全部行（与 supersession D18 死端点
    留表相异——卡是法源实体，目标消亡不减卡账、卡消亡必须销行）。

    读取炸（竞态 OSError）→ 本轮不抽不清行（法源不可读时保留最后已知投影，
    下轮全量重建批兜底）。
    """
    if not _is_errata_card(path):
        return
    fp = vault_dir / path
    if not fp.is_file():
        delete_errata_for_cards(conn, {path})   # 卡死 = 行死
        conn.commit()
        return
    try:
        content = fp.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return   # 竞态读失败：本轮无抽取，下轮重建批兜底
    delete_errata_for_cards(conn, {path})       # delete-first（见 docstring）
    fm = _frontmatter(content)                  # 无块/解析炸 → None（炸内已 warn）
    if fm is None:
        logger.warning("errata: %s has no parseable frontmatter — skipped "
                       "(unassociated card)", path)
        conn.commit()
        return
    target = _normalize_target(vault_dir, fm.get("target"), path)
    if target is None:
        conn.commit()
        return
    section = fm.get("section")
    section = section.strip() if isinstance(section, str) else ""
    upsert_errata(
        conn, target, section, path,
        _normalize_date(fm.get("errata_on"), path),
    )
    conn.commit()


def errata_rebuild_all(conn: sqlite3.Connection, vault_dir: Path) -> int:
    """全量重建 errata_index（``graph_rebuild_all`` 同形态）。返回重建后的行数。

    Spec §6.1 重建面纪律：errata_index 是 index.db 投影，全库重建/恢复演练
    须同批重建（与 supersession 表同纪律）。卡区在 ``index/`` 排除面内
    （``_iter_vault_md`` 不遍历）→ 直接扫 ``index/errata/*.md``。
    clear-first：投影 = 在盘卡可推导集——离线删除的卡行（删除事件未达）
    同批清掉（``graph_clear`` 先例；删除事件是增量面，本批是全量兜底）。

    幂等：重复跑结果不变（clear + 逐卡重抽）。
    """
    _clear_wikilink_cache()
    clear_errata(conn)
    card_dir = vault_dir / "index" / "errata"
    for card in sorted(card_dir.glob("*.md")):
        rel = card.relative_to(vault_dir).as_posix()
        errata_extract_file(conn, vault_dir, rel)
    conn.commit()   # 零卡批兜底（clear 无内部 commit——graph_clear 房规）
    return count_errata(conn)