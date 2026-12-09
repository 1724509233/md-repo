"""勘误卡：frontmatter 法源 → errata_index 投影（写面抽取）+ 读面共享底座。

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

读面共享底座（模块末尾，Plan 2 errata-wiring 提取——supersession 读面
helper 同站位先例）：``errata_verdict_lines``（卡「## 裁决」节非空行，
现行值法源）+ ``errata_card_body`` / ``errata_card_view``（卡全文——剥首
个 frontmatter 块；view 为同卡同读合并面，端点消费）+ heading 归一双件
（``HEADING_RE`` / ``norm_heading_text``，原 read_doc.py 本地——彼处注释
「届时上提 orchestration」即此）。消费方：read_doc 内联注入（§6.2）与
web ``GET /api/errata`` 定向端点（§7，Plan 3 折叠面板措辞底座）。层序：
routes/agent 同 import 本模块（routes 不得 import agent.tools）；名字公开
（R3 禁跨目录 import 私有名）。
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


# ── 读面共享底座（supersession 读面 helper 同站位——模块末尾）───────────────
#
# heading 双件 + 裁决节读取 + 卡全文（body）读取，read_doc 内联注入（spec
# §6.2）与 web GET /api/errata 定向端点（§7）共用。公开名（R3：跨目录禁
# import 私有名）。verdict/body 同卡同读（``_read_card_content`` 单读点）
# ——端点经 ``errata_card_view`` 一次读取取两值，杜绝一卡两读的竞态半行。

# ATX heading（与 segmenter.segment_markdown 同款 `^(#{1,6})\s+(.+)$`）——
# 勘误锚扫描（read_doc 注入点定位）与裁决节扫描共用。
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")


def norm_heading_text(raw: str) -> str:
    """heading 行 / section 值 → 归一 heading 文本（机械精确比对，不模糊）。

    section 字段自由形态（ErrataPayload 只约束 str）：heading 行形态 ``"## A"``、
    裸文本 ``"A"``、面包屑 ``"A > B"``（segments heading_path 形态，spec §6.1）
    → 先剥 heading 前缀、再取最深段。两侧经同一函数归一，形态收敛同串
    （heading 名自带 " > " 时两侧同取最深段，亦收敛）。"""
    text = raw.strip()
    m = HEADING_RE.match(text)
    if m:
        text = m.group(2).strip()
    return text.rsplit(" > ", 1)[-1].strip()


def _read_card_content(vault_dir: Path, card_path: str) -> str | None:
    """卡文件 → 全文；不在盘/不可读 → None（verdict/body 底座共用读点）。

    读法与写面 ``errata_extract_file`` 同款（``read_bytes`` + UTF-8 replace
    解码——坏字节不炸读面）；``is_file`` 门 + OSError 竞态兜底。"""
    fp = vault_dir / card_path
    if not fp.is_file():
        return None
    try:
        return fp.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None


def _verdict_lines(content: str) -> list[str]:
    """全文 → 「## 裁决」节非空行（无裁决节 → ``[]``）。纯函数（读点外置）。

    止于下一个同级/更高级 heading；更深子节的行属本节——照收。"""
    lines = content.splitlines()
    start = -1
    level = 0
    for i, ln in enumerate(lines):
        m = HEADING_RE.match(ln)
        if m and norm_heading_text(ln) == "裁决":
            start = i
            level = len(m.group(1))
            break
    if start < 0:
        return []
    out: list[str] = []
    for ln in lines[start + 1:]:
        m = HEADING_RE.match(ln)
        if m and len(m.group(1)) <= level:
            break
        if ln.strip():
            out.append(ln.strip())
    return out


def errata_verdict_lines(vault_dir: Path, card_path: str) -> list[str] | None:
    """卡 ``## 裁决`` 节的非空行（现行值法源——卡正文人所有，照读不加工）。

    卡不在盘/不可读 → None（调用方跳过该卡——投影行可能陈旧，fail-open）；
    无裁决节 → ``[]``（块降为声明+卡指针，卡本体仍可达）。"""
    content = _read_card_content(vault_dir, card_path)
    if content is None:
        return None
    return _verdict_lines(content)


def _strip_frontmatter(content: str) -> str:
    """全文 → 剥首个 frontmatter 块后的正文；无（完整）frontmatter 块 → 全文。

    机械精确剥离，边界三钉：
    ① 闸门 = 写面同款 ``_frontmatter``（YAML dict 才算 frontmatter 块——
       「什么是 frontmatter」单一来源纪律）。首行 ``---`` hr + 后文再一个
       ``---`` hr 的无 frontmatter 卡：块内文非 mapping → 闸门拒剥，全文
       保全（位置剥离在此形态会把 hr 间正文误吞为块）。
    ② 只剥**首个**块：自首行 ``---`` 起扫首个裸 ``---`` 闭合行（行首列、
       尾随空白可——CRLF 的 ``\\r`` 经 rstrip 容忍），其后全文即 body；
       正文中的 ``---`` hr 在闭合行之后，原样不动。
    ③ 闸门过但无裸 ``---`` 闭合行（``--- xxx`` 形态——写面 ``_FM_RE`` 前缀
       匹配会认闭合，读面位置剥离只认裸行）→ 全文兜底，绝不吞正文。
    闭合行后的首空白行剥离（物化卡 ``---\\n\\n## 裁决`` 形态——前导空行是
    块尾伪影非正文语义；只吃 CR/LF，不碰 ``---``/代码栅栏）。"""
    if _frontmatter(content) is None:
        return content
    lines = content.split("\n")
    for i in range(1, len(lines)):
        if lines[i].rstrip() == "---":
            return "\n".join(lines[i + 1:]).lstrip("\r\n")
    return content


def errata_card_body(vault_dir: Path, card_path: str) -> str | None:
    """卡全文（剥首个 frontmatter 块——``_strip_frontmatter`` 边界见彼）。

    卡不在盘/不可读 → None（与 ``errata_verdict_lines`` 同 fail-open 语义：
    投影行可能陈旧，调用方整行跳过）。"""
    content = _read_card_content(vault_dir, card_path)
    if content is None:
        return None
    return _strip_frontmatter(content)


def errata_card_view(vault_dir: Path, card_path: str) -> dict | None:
    """同卡同读合并面：``{"verdict": [str, ...], "body": str}``。

    卡不在盘/不可读 → None（verdict/body 同缺——端点整行跳过，无「verdict
    有值 body None」半行：两值出自同一次读取的同一份内容，读间竞态下同
    None 同跳）。端点（web ``GET /api/errata``）消费；read_doc 注入路径
    仍走 ``errata_verdict_lines``（零扰动）。"""
    content = _read_card_content(vault_dir, card_path)
    if content is None:
        return None
    return {"verdict": _verdict_lines(content),
            "body": _strip_frontmatter(content)}