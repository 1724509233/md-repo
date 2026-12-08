"""Supersession 声明抽取与读面：frontmatter 法源 → 规范边表（写面）+ 读面共享
helper（链推导/回显/降档/过滤，三通道唯一 import 源）。

Spec 2026-12-04-doc-supersession-lifecycle-design §3：frontmatter 是法源，
``supersession`` 表是投影。两拼法归一进同一边表（``supersedes:`` 写在新文档
侧，方向**翻转**为 source=旧→target=新；``superseded_by:`` 写在旧文档侧，
方向不变）；``(source_path, target_path)`` 去重合并；缺省/非法日期 → NULL
（**绝不造日期**——缺省取索引日会在每个重建周期改写历史）；解析失败/缺日期/
日期冲突一律 warn（可见性纪律，logger.warning + 钉测试）。

邻域重建——表无 declared_by 列，增量正确性靠「删除集 ⊆ 重建能力集」维持
（spec §3「归一化进同一边表」的实现形态）。单文件重抽**不能**只清自己端点
的边：跨侧声明（X 声明 ``superseded_by: [F]``，F 随后被无关编辑重抽）会被
误杀（Review Focus #2）；但删除面也不能铺满单跳邻域——两跳链边的声明文件
距 path 两跳，删了却无重建能力，链静默截断（C1，A1 病复发）。算法：

1. 解析 path 当前 frontmatter（首部 ``---``…``---`` 块 ``yaml.safe_load``；
   无块 → 无声明；解析炸 → warn + 视为无声明）；
2. 邻域 ``P = {path} ∪ {当前声明的可解析目标}``，再沿「触及 P 成员的边」做
   **传递闭包**至不动点（每成员查一次 ``edges_touching``，新端点回炉）。
   不动点保证：任一触及边双端都在 P——被删边的声明文件（必为某端点）必在
   重建集内（C1 修复的承重论证）；
3. 清**双端点都在盘 P** 的边（``delete_edges_within``）。含死端点的边跳过
   不删（I1/D18：边留表、读面死端点过滤 +「后继已删除」标注——删之会让
   frontmatter 仍宣称取代的文档被判现行权威）；
4. P 中每个**在盘**文件重解析声明 → ``_canonicalize``（拼法翻转/解析/日期）
   → 按 (source, target) 分组 ``_merge_and_store``（合并规则逐字照 Global
   Constraints；日期冲突 warn 一次）。全量重存的健全性：被 REPLACE 重算的边
   若原有行，该行必把声明方与目标方连通 → 双端都在 P → 双侧声明同批重抽，
   合并日期不被覆写成单侧值；
5. ``invalidated_at`` 存在 → ``files.invalidated=1``，否则 ``=0``（files 无行
   → UPDATE no-op，不建占位行）；
6. ``invalidated_at`` 与取代字段共存 → 标记照落 + warn（§2.1 冲突裁决：
   invalidated 胜——读面硬过滤消费；抽取面边照常落——边表是投影，不做
   语义裁决）。

删除路径**不清** supersession 边（D18 死端点先例——读面处理）。读面共享 helper
（链推导/回显/降档/过滤）在模块末尾：spec §3 链读时派生 / §5 消费面，search_docs
/ read_doc / MCP 三通道唯一 import 源（禁止各写一份）。

全量重建批 ``supersession_rebuild_all`` 在读面 helper 之前：spec §3 重建面纪律——
supersession 是 index.db 投影，全库重建/恢复演练须同批重建。
"""
from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import yaml

from ..db.errata_sql import count_errata_for_target
from ..db.file_index import get_invalidated_flags
from ..db.supersession_sql import (
    count_edges,
    delete_edges_within,
    edges_touching,
    insert_edge,
    set_invalidated,
    successors_of,
)
from ..fs.link_parser import _clear_wikilink_cache, _resolve_wikilink
from ..fs.vault_ops import _iter_vault_md

logger = logging.getLogger(__name__)

# frontmatter 块 = 文件首部 ---\n...\n---\n（与 indexer.py 同款正则，房规一致）。
_FM_RE = re.compile(r"^---\s*\n(.*?)\n---", flags=re.DOTALL)
# wikilink 形态：[[target]] / [[target|alias]]（alias 剥除）；组 1 已排除 |。
_WIKILINK_RE = re.compile(r"^\[\[([^\]|]+)(?:\|[^\]]+)?\]\]$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# frontmatter 取代声明的两拼法（同名日期键 supersession_on）。
_SUPERSESSION_KEYS = ("supersedes", "superseded_by")


def _frontmatter(content: str) -> dict | None:
    """首部 frontmatter 块 → yaml dict；无块 → None；解析炸 → warn + None。

    非法 YAML 跳过不崩、不成日志风暴（indexer.py 同纪律）；非 dict 形态
    （列表/标量）视为无 frontmatter。
    """
    m = _FM_RE.match(content)
    if not m:
        return None
    try:
        data = yaml.safe_load(m.group(1))
    except Exception:
        logger.warning("supersession: frontmatter YAML parse failed — "
                       "treated as no declarations")
        return None
    return data if isinstance(data, dict) else None


def _parse_declarations(content: str) -> list[dict]:
    """frontmatter → 取代声明条目（每拼法键一条）。

    每条 dict：``notation``（拼法）、``targets``（原始 target 值——str/list/
    其他，形态归一在 ``_canonicalize``）、``date``（原始 ``supersession_on``
    值）、``invalidated_at``（文件级值，随条携带供标记步消费）。
    """
    fm = _frontmatter(content)
    if fm is None:
        return []
    inv = fm.get("invalidated_at")
    dt = fm.get("supersession_on")
    return [
        {"notation": key, "targets": fm[key], "date": dt, "invalidated_at": inv}
        for key in _SUPERSESSION_KEYS
        if key in fm
    ]


def _wikilink_target(raw) -> str | None:
    """wikilink 形态 → 内层 target（剥 ``|alias``）；非 wikilink 形态 → None。"""
    if not isinstance(raw, str):
        return None
    m = _WIKILINK_RE.match(raw.strip())
    return m.group(1).strip() if m else None


def _normalize_date(value, declaring_file: str) -> str | None:
    """``supersession_on`` 原始值 → 规范日期串；缺失/非法 → NULL + warn。

    合法形态：YAML 裸日期解析出的 date/datetime（``2026-12-08``）、ISO 串
    （``"2026-12-08"``，``fromisoformat`` 语义校验挡 ``2026-02-30`` 这类
    形似合法）。**绝不造日期**（Global Constraints）。
    """
    if value is None:
        logger.warning(
            "supersession: %s declares supersession without supersession_on "
            "— date NULL", declaring_file)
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
    logger.warning(
        "supersession: %s has invalid supersession_on %r — date NULL",
        declaring_file, value)
    return None


def _canonicalize(
    conn: sqlite3.Connection,
    vault_dir: Path,
    decls: list[dict],
    declaring_file: str,
) -> list[tuple[str, str, str | None]]:
    """声明 → 规范边 ``(source, target, date|None)``。

    方向钉死：``supersedes`` 写在新文档侧 → **翻转**（source=解析出的旧，
    target=声明方新）；``superseded_by`` 写在旧文档侧 → 不变（source=声明方
    旧，target=解析出的新）。目标经 ``_resolve_wikilink``（全路径优先/唯一
    短名兜底）解析，None → warn+skip（Review Focus #1——边不静默蒸发）。
    日期每文件至多 warn 一次（法源是文件级 ``supersession_on``）。

    ``conn`` 是抽取家族签名的对称成员（与 ``supersession_extract_file`` /
    ``_merge_and_store`` 同族）——解析全在 fs 面，本函数不触 db。
    """
    if not decls:
        return []
    dt = _normalize_date(decls[0]["date"], declaring_file)
    edges: list[tuple[str, str, str | None]] = []
    for decl in decls:
        targets = decl["targets"]
        if isinstance(targets, str):
            targets = [targets]              # 单值字符串包成列表
        if not isinstance(targets, (list, tuple)):
            logger.warning(
                "supersession: %s in %s is not a list/scalar — skipped",
                decl["notation"], declaring_file)
            continue
        for raw in targets:
            target = _wikilink_target(raw)
            if target is None:
                logger.warning(
                    "supersession: non-wikilink target %r in %s (%s) — skipped",
                    raw, declaring_file, decl["notation"])
                continue
            resolved = _resolve_wikilink(vault_dir, target)
            if resolved is None:
                logger.warning(
                    "supersession: cannot resolve target %r declared in %s "
                    "— skipped", raw, declaring_file)
                continue
            if decl["notation"] == "supersedes":
                edges.append((resolved, declaring_file, dt))   # 翻转
            else:
                edges.append((declaring_file, resolved, dt))   # 不变
    return edges


def _merge_and_store(
    conn: sqlite3.Connection,
    edges: list[tuple[str, str, str | None]],
) -> None:
    """按 (source, target) 分组 → 合并 → 入库。

    合并规则逐字照 Global Constraints / spec §3：任一侧非 NULL 取非 NULL 值；
    两侧均非 NULL 且不同才取**较早** + warn（每对至多一次）；两侧均 NULL 维持
    NULL（缺省已在索引期 warn，合并不重复 warn）。
    """
    groups: dict[tuple[str, str], list[str | None]] = {}
    for source, target, dt in edges:
        groups.setdefault((source, target), []).append(dt)
    for (source, target), dates in groups.items():
        dated = [d for d in dates if d is not None]
        if not dated:
            merged = None
        elif len(set(dated)) > 1:
            earliest = min(dated)
            logger.warning(
                "supersession: conflicting supersession dates for %s → %s "
                "(%s) — keeping earliest %s",
                source, target, ", ".join(sorted(set(dated))), earliest)
            merged = earliest
        else:
            merged = dated[0]
        insert_edge(conn, source, target, merged)


def _neighborhood_targets(vault_dir: Path, decls: list[dict]) -> list[str]:
    """当前声明的可解析目标（邻域 P 构建用）。

    解析失败**静默**跳过——warn 的归属是 ``_canonicalize``（步骤⑤），此处
    双 warn 即日志风暴。形态归一与 ``_canonicalize`` 同规则。
    """
    out: list[str] = []
    for decl in decls:
        targets = decl["targets"]
        if isinstance(targets, str):
            targets = [targets]
        if not isinstance(targets, (list, tuple)):
            continue
        for raw in targets:
            target = _wikilink_target(raw)
            if target is None:
                continue
            resolved = _resolve_wikilink(vault_dir, target)
            if resolved is not None:
                out.append(resolved)
    return out


def supersession_extract_file(
    conn: sqlite3.Connection, vault_dir: Path, path: str
) -> None:
    """单文件幂等抽取（邻域重建，算法见模块 docstring）。

    四处 ``graph_extract_file`` 调用点的 sibling 接线：file_ops.apply_change
    的 created/modified 与 moved 分支（均在 ``index_write`` 临界区内，同锁域）、
    trash 还原的 referrer 重抽、snapshots 回滚的 referrer 重抽。删除路径不调
    本函数也不清边（D18 死端点先例——读面处理）。
    """
    fp = vault_dir / path
    if not fp.is_file():
        return   # 无文件可抽；不清边（删除路径纪律同上）
    content = fp.read_bytes().decode("utf-8", errors="replace")

    # ② 当前 frontmatter + 声明（解析炸 → warn + 视为无声明，_frontmatter 内）
    fm = _frontmatter(content)
    decls = _parse_declarations(content)

    # ①③ 邻域 P = {path} ∪ 声明可解析目标，再沿触边做传递闭包至不动点
    # （C1：单跳邻域的删除集 > 重建能力集——两跳链边的声明文件距 path 两跳，
    # 删了建不回，链静默截断。闭包不动点保证任一触边双端都在 P。）
    P = {path}
    seeds = _neighborhood_targets(vault_dir, decls)
    P.update(seeds)
    frontier = [path, *seeds]
    while frontier:
        member = frontier.pop()
        for row in edges_touching(conn, member):
            for endpoint in (row[0], row[1]):
                if endpoint not in P:
                    P.add(endpoint)
                    frontier.append(endpoint)

    # ④ 清双端点都在盘 P 的边。含死端点的边跳过不删（D18：边留表、读面
    # 死端点过滤 +「后继已删除」标注——I1：删之会让 frontmatter 仍宣称取代
    # 的文档被判现行权威）。被删边的声明文件必为端点、双端在盘 ∈ P → ⑤ 必
    # 重建（删除集 ⊆ 重建能力集）。
    live = {p for p in P if (vault_dir / p).is_file()}
    delete_edges_within(conn, live)

    # ⑤ 邻域逐在盘文件重解析声明 → 规范化 → 分组合并入库。全量重存健全性：
    # 被 REPLACE 重算的边若原有行，该行必连通声明方与目标方 → 双端都在 P →
    # 双侧声明同批重抽，合并日期不被覆写成单侧值。
    all_edges: list[tuple[str, str, str | None]] = []
    for p in sorted(P):
        nfp = vault_dir / p
        if not nfp.is_file():
            continue   # 死端点：其边 ④ 已跳过（D18 留表），无声明可抽
        try:
            ncontent = nfp.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            continue   # 竞态读失败：本文件本轮无声明可抽，下轮重建兜底
        all_edges.extend(
            _canonicalize(conn, vault_dir, _parse_declarations(ncontent), p))
    _merge_and_store(conn, all_edges)

    # ⑥ invalidated 标记（files 无行 → UPDATE no-op，不建占位行）
    invalidated = fm is not None and fm.get("invalidated_at") is not None
    set_invalidated(conn, path, invalidated)

    # ⑦ 共存冲突（§2.1）：invalidated 胜 + warn——标记照落，边照常抽
    if invalidated and fm is not None and any(
            fm.get(key) is not None for key in _SUPERSESSION_KEYS):
        logger.warning(
            "supersession: %s carries invalidated_at alongside supersession "
            "field(s) — invalidated wins (§2.1); mark kept, edge still "
            "extracted", path)

    conn.commit()


def supersession_rebuild_all(conn: sqlite3.Connection, vault_dir: Path) -> int:
    """全量重建边表（``graph_rebuild_all`` 同形态）。返回重建后的边数。

    Spec §3 重建面纪律：supersession 是 index.db 投影，全库重建/恢复演练须
    同批重建。形态仿 ``graph_rebuild_all``：清 wikilink 缓存 → 遍历每个
    ``_iter_vault_md`` → 逐文件 ``supersession_extract_file``。不做整表
    clear——extract 自管删除与重建（邻域闭包 + ``delete_edges_within``
    限定删除面，删除集 ⊆ 重建能力集），死端点边照 D18 留表。

    幂等：重复跑结果不变（每文件的邻域重建自身幂等）。

    ``files.invalidated`` 标记同批落（extract 步⑥），但**只落在已存在的
    files 行上**（无行 → UPDATE no-op）：先播种 files 再调用本函数的消费方
    （恢复演练的 ``_rebuild_files_table``）须在播种后**再跑一遍**本函数，
    否则标记丢失——顺序承重（Review Focus #3）。
    """
    _clear_wikilink_cache()
    for md_file in _iter_vault_md(vault_dir):
        rel = md_file.relative_to(vault_dir).as_posix()
        supersession_extract_file(conn, vault_dir, rel)
    return count_edges(conn)


# ── 读面共享 helper（spec §3 链读时派生 / §5 消费面；三通道唯一 import 源）──

@dataclass
class PathState:
    """单路径取代状态（读面消费面输入）。

    ``successors`` 按法源序（文件自身 frontmatter ``superseded_by`` 书写序，
    见 ``_ordered_successors``）——表不承诺次序，呈现期重读法源。
    """

    superseded: bool
    successors: list[tuple[str, str | None]]   # (继承人, 日期|None)
    invalidated: bool


_CHAIN_DEPTH_CAP = 10          # 链节点数上限（含起点）；第 11 节点触发 depth_cap
_NODE_SEP = " → "
_BRANCH_SEP = " ｜ "
_MARK_CURRENT = "（现行）"
# spec §3 逐字核心串（控制器裁定 2026-12-08：计划 Interfaces 行的破折号变体作废，
# 照 Global Constraints = spec 落地）；链尾追加形态以冒号相连（display 标点）。
_MARK_INVALID_END = "无现行权威（末端已失效）"
_MARK_DELETED = "（后继已删除）"
_MARK_DEPTH = "…（取代链超过深度上限，已截断）"
_ECHO_DATE_UNKNOWN = "日期未知"
_CYCLE_DISPLAY = "取代链成环（声明错误）"


def _ordered_successors(
    conn: sqlite3.Connection, vault_dir: Path, path: str
) -> list[tuple[str, str | None]]:
    """``path`` 的出边按法源序（自身 frontmatter ``superseded_by`` 列表书写序）。

    表不承诺次序（Global Constraints）——分叉回显主次序 = frontmatter 书写序，
    呈现期重读法源：单文件 ``superseded_by`` 列表序；不在法源里的后继（由其他
    文档 ``supersedes`` 声明，跨文档分叉）无法源序 → path 升序确定性兜底。
    文件不在盘/无 frontmatter/读取炸 → 全 path 升序（确定性兜底，不 warn——
    warn 的归属是抽取面）。
    """
    succ = successors_of(conn, path)
    if len(succ) <= 1:
        return succ
    rank: dict[str, int] = {}
    fp = vault_dir / path
    if fp.is_file():
        try:
            content = fp.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            content = ""
        fm = _frontmatter(content)
        raw = fm.get("superseded_by") if fm is not None else None
        if isinstance(raw, str):
            raw = [raw]                    # 单值字符串包成列表（与 _canonicalize 同规则）
        if isinstance(raw, (list, tuple)):
            for item in raw:
                target = _wikilink_target(item)
                if target is None:
                    continue
                resolved = _resolve_wikilink(vault_dir, target)
                if resolved is not None:
                    rank.setdefault(resolved, len(rank))   # 首现位=主次序
    return sorted(succ, key=lambda s: (rank.get(s[0], len(rank)), s[0]))


def supersession_states(
    conn: sqlite3.Connection, vault_dir: Path, paths: list[str]
) -> dict[str, PathState]:
    """批量状态查询（search/曝光账用）。

    ``invalidated`` 取 ``files.invalidated``（索引侧投影）；**files 无行 →
    False（fail-open）**——批量面信索引，盘上法源重读是单路径面的事
    （``invalidated_on_disk`` fallback，read_doc/MCP read）。无出边路径
    ``successors=[]`` 且 ``superseded=False``。
    """
    flags = get_invalidated_flags(conn, paths)
    out: dict[str, PathState] = {}
    for p in paths:
        succ = _ordered_successors(conn, vault_dir, p)
        out[p] = PathState(
            superseded=bool(succ),
            successors=succ,
            invalidated=bool(flags.get(p, False)),
        )
    return out


def invalidated_on_disk(vault_dir: Path, path: str) -> bool:
    """单路径盘上法源重读：frontmatter 是否携带 ``invalidated_at``。

    files 无行时的前线 fallback（read_doc/MCP read 消费——读面不信缓存）。
    文件不在盘/读取炸 → False（无失效证据）。
    """
    fp = vault_dir / path
    if not fp.is_file():
        return False
    try:
        content = fp.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return False
    fm = _frontmatter(content)
    return fm is not None and fm.get("invalidated_at") is not None


def _is_invalidated(
    conn: sqlite3.Connection, vault_dir: Path, path: str
) -> bool:
    """单路径失效裁决：db 先（``files.invalidated`` 投影），files 无行 → 盘上法源重读。"""
    flags = get_invalidated_flags(conn, [path])
    if path in flags:
        return flags[path]
    return invalidated_on_disk(vault_dir, path)


def _node_label(
    conn: sqlite3.Connection, node: str, superseded: bool
) -> str:
    """节点显示标签 = 路径 + 旧节点已确权勘误计数标记（§6.4 消费面）。

    仅被取代节点（边源，``superseded=True``）计数：口径 =
    ``count_errata_for_target(node)``——含死端点卡（卡是独立实体、挂旧路径，
    目标文档消亡不减卡账，D18 死端点纪律的勘误侧镜像）；计数纯 SQL 不看盘。
    现行权威节点（无出边）不标——现行文档自身的勘误由 read_doc 内联注入
    （§6.2）承载，链回显不混同两机制。无勘误 → 空标记（回显形态不变）。
    """
    if not superseded:
        return node
    n = count_errata_for_target(conn, node)
    return f"{node}（携带 {n} 条已确权勘误）" if n else node


def resolve_chain(
    conn: sqlite3.Connection, vault_dir: Path, path: str
) -> dict:
    """从 ``path`` 顺出边行走推导取代链（spec §3 链读时派生）。

    返回 ``{"status": "ok"|"cycle"|"depth_cap", "display": str,
    "current": list[str]}``：

    - ``display``：每分支全路径（`` → `` 连节点），分支以 `` ｜ `` 连接
      （分支序 = 法源序，``_ordered_successors``）；端点标记三闭合——
      ``（现行）`` / ``：无现行权威（末端已失效）``（spec §3 逐字，控制器裁定
      2026-12-08）/ ``（后继已删除）``
      （D18 死端点：边留表、分支止于死端点标注，不继续行走）。成环收
      ``取代链成环（声明错误）``；深度上限收已走 trail + 截断标记。
      链上被取代节点携已确权勘误计数（``（携带 N 条已确权勘误）``，§6.4
      消费面——继承人可能恰带被推翻的错误，读者见取代即见卡账；口径与
      死端点纪律见 ``_node_label``）。
    - ``current``：现行权威路径（有效终点，按分支序去重）；cycle/depth_cap
      → ``[]``（未达确定终点，不猜）。**原始路径**（计数标记只施于
      ``display``，不污染消费面路径口径）。
    - 环检测按**分支祖先集**（菱形收敛非环）；深度上限 10 = 节点数含起点
      （第 11 节点触发）。
    - 终点失效裁决 db 先、files 无行盘上法源重读（``_is_invalidated``）。
    - 起点路径默认在盘（消费面不变量：read_doc/MCP read 读在盘文件，search
      结果来自索引面）；删除标注只施于后继端点（「后继已删除」措辞语义）。
    """
    fragments: list[str] = []
    current: list[str] = []
    status = "ok"
    cap_trail: list[str] | None = None

    def walk(node: str, ancestors: set[str], depth: int, trail: list[str]) -> None:
        # trail = 本分支祖先节点的显示标签（不含 node）；node 自己的标签
        # 在下方算出后随 cur_trail 传递/拼装（§6.4 计数标记只施于 display）。
        nonlocal status, cap_trail
        succ = _ordered_successors(conn, vault_dir, node)
        my_label = _node_label(conn, node, bool(succ))
        cur_trail = [*trail, my_label]
        if not succ:
            # 无出边节点 = 现行权威候选（三闭合①：终点失效则不标现行）
            if _is_invalidated(conn, vault_dir, node):
                # 三闭合①：spec §3 逐字「无现行权威（末端已失效）」链尾追加
                fragments.append(
                    _NODE_SEP.join(cur_trail) + "：" + _MARK_INVALID_END)
            else:
                fragments.append(_NODE_SEP.join(cur_trail) + _MARK_CURRENT)
                if node not in current:
                    current.append(node)
            return
        for target, _date in succ:
            if target in ancestors:
                status = "cycle"
                return
            if depth + 2 > _CHAIN_DEPTH_CAP:
                status = "depth_cap"
                cap_trail = cur_trail
                return
            if not (vault_dir / target).is_file():
                # D18 死端点：边留表、回显可见标注、分支止于此（死端点非
                # 在链继承人，不施勘误计数标记——§6.4 口径只及被取代节点）
                fragments.append(
                    _NODE_SEP.join([*cur_trail, target]) + _MARK_DELETED)
                continue
            walk(target, ancestors | {target}, depth + 1, cur_trail)
            if status != "ok":
                return

    walk(path, {path}, 0, [])

    if status == "cycle":
        return {"status": "cycle", "display": _CYCLE_DISPLAY, "current": []}
    if status == "depth_cap":
        return {
            "status": "depth_cap",
            "display": _NODE_SEP.join(cap_trail or []) + _MARK_DEPTH,
            "current": [],
        }
    return {
        "status": "ok",
        "display": _BRANCH_SEP.join(fragments),
        "current": current,
    }


def echo_line(state: PathState) -> str:
    """取代回显（spec §5，措辞照抄）：单继承 ``已被 X 取代（日期）``；多继承
    ``已被 X（日期）、Y（日期）取代``；日期 NULL → ``日期未知``（可见降级，
    不阻塞取代与降档）。无继承人 → 空串（未被取代，无可回显）。

    多继承序 = ``state.successors`` 序（法源书写序，``supersession_states``
    构建期已排）。
    """
    if not state.successors:
        return ""
    if len(state.successors) == 1:
        target, dt = state.successors[0]
        return f"已被 {target} 取代（{dt or _ECHO_DATE_UNKNOWN}）"
    parts = "、".join(
        f"{t}（{d or _ECHO_DATE_UNKNOWN}）" for t, d in state.successors)
    return f"已被 {parts}取代"


def demote_results(
    results: list[dict], states: dict[str, PathState]
) -> list[dict]:
    """确定性降档：被取代者沉底，组内保持原序（score 序）不变。

    与 relatedness_rank 的 derived-never-outrank 同哲学（结构分区，不改分数）：
    取代 ≠ 假（裁决④）——降档不剔除，唯一细节仍可达。路径不在 states →
    fail-open 保留（视为未被取代）。输入列表不被变异。
    """
    keep: list[dict] = []
    demoted: list[dict] = []
    for r in results:
        st = states.get(r["path"])
        if st is not None and st.superseded:
            demoted.append(r)
        else:
            keep.append(r)
    return keep + demoted


def filter_invalidated(
    results: list[dict], states: dict[str, PathState], include: bool
) -> list[dict]:
    """invalidated 硬过滤（spec §5 / 红线 4 正解——工具层过滤，不靠提示词）。

    ``include=False`` 剔除 invalidated 结果；**过滤后为空由调用方走 no-match
    文案**（本 helper 不产文案）。``include=True`` 原样返回。路径不在 states
    → fail-open 保留。
    """
    if include:
        return results
    out: list[dict] = []
    for r in results:
        st = states.get(r["path"])
        if st is not None and st.invalidated:
            continue
        out.append(r)
    return out
