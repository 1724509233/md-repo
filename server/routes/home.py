"""Home route domain: 首页·管家日报（spec 2026-11-22-home-butler-landing）。

``GET /api/home`` —— 缺席窗聚合：system_groups（非 web 行按 §4.2 三桶，
config 别名集为分桶唯一判据）+ my_days（固定 3d 足迹窗，与请求 since
解耦）+ actions（Task 2 填实）。事实全部来自 change_log 行，LLM 无渲染权
（§4.1）。``POST /api/home/summary``（§5.2）在同文件 Task 3 落地。
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi.responses import JSONResponse
from openai import AsyncOpenAI

from ..agent.prompts import HOME_SUMMARY_SYSTEM
from ..core.privacy import is_privacy
from ..services.egress import EgressTarget, flush_touches, parse_endpoint, should_record

logger = logging.getLogger("md-vault.api")
from ..vault.db.changes import get_changes, get_changes_sources
from ..vault.db.file_index import get_all_files

SYSTEM_WINDOW_DAYS = 7   # 系统活动窗下界（§5.1 钳制）
MY_WINDOW_DAYS = 3       # 足迹窗固定值（§3-G3，与缺席窗解耦）
ACTIVITY_WINDOW_DAYS = 7  # E 区「活跃」条窗（书房网格 2026-12-25，与系统窗同值）

_OP_KEYS = ("seq", "ts", "action", "path", "from_path")  # ops 行形（seq 只做同 ts 平手稳定序）


def _effective_since(since: float | None, now: float) -> float:
    """双向钳制 ``[now − SYSTEM_WINDOW_DAYS, now]``（§5.1；上界防未来窗）。"""
    lo = now - SYSTEM_WINDOW_DAYS * 86400
    if since is None:
        return lo
    return max(lo, min(float(since), now))


def _bucket(source: str, aliases: frozenset[str]) -> tuple[str, str | None]:
    """§4.2：agent 自桶；config 别名集成员成 bgagent 桶；其余一切值
    （watchdog/unknown/reconcile/未来新值）归外部桶——绝不按「非保留词
    即别名」推断（否则渲染「我让 reconcile 办的」）。"""
    if source == "agent":
        return ("agent", None)
    if source in aliases:
        return ("bgagent", source)
    return ("external", None)


def _ops_of(rows: list[dict]) -> list[dict]:
    return [{k: r[k] for k in _OP_KEYS} for r in rows]


def _iso_age(iso, now: float) -> tuple[int | None, str | None]:
    """回收站批次 ``deleted_at`` → (账龄天数, 服务器本地删除日)。

    形态 ``YYYY-MM-DDTHH:MM:SS[Z]``（trash ``_now_iso`` 为 UTC；测试/历史形态
    可无 Z——一律按 UTC 解）。账龄 = floor 日差（与 proposals age_days 同口径）；
    日期转服务器本地日（与 my_days 分组同约定，「含 MM-DD 删的」展示用）。
    None/不可解析 → (None, None)（宁缺勿错，前端账龄槽留空）。
    """
    if not iso:
        return None, None
    try:
        dt = datetime.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S").replace(
            tzinfo=timezone.utc)
    except ValueError:
        return None, None
    ts = dt.timestamp()
    return max(0, int((now - ts) // 86400)), time.strftime("%Y-%m-%d", time.localtime(ts))


def _study_payload(db_conn, vault_dir: Path, now: float,
                   all_files: list[dict]) -> dict:
    """E 区「您的书房」数据（书房网格 2026-12-25）：语料规模 + 标签 top5 +
    近 7 天活跃。三面全部复用既有端点同口径聚合（/api/docs 可见面、/api/tags、
    change_log 按日），不新增端点、不新增 SQL 面（按日聚合在 vault/db/changes）。
    """
    from ..vault.fs.vault_ops import EXCLUDED_INDEX_DIRS, is_hidden_content
    from ..vault.db.graph_sql import graph_tag_counts
    from ..vault.db.changes import daily_change_counts

    # 语料规模——与 /api/docs 同一可见面（is_hidden_content 段级点前缀 + 顶层
    # index/ 机器区排除；口径源 = routes/console.py list_docs，漂移即改两处）。
    # dirs = os.walk 同剪枝（点目录不 descend + 机器区根不 descend）。
    files = 0
    for f in all_files:
        parts = f["path"].split("/")
        if is_hidden_content(parts):
            continue
        if len(parts) > 1 and parts[0].lower() in EXCLUDED_INDEX_DIRS:
            continue
        files += 1
    dirs = 0
    for root, dirnames, _ in os.walk(vault_dir):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        rel_root = Path(root).relative_to(vault_dir)
        if rel_root == Path("."):
            dirnames[:] = [d for d in dirnames if d.lower() not in EXCLUDED_INDEX_DIRS]
        dirs += len(dirnames)

    # 标签 top5——与 /api/tags 同一 SQL（graph_tag_counts：doc_count 降序、name
    # 升序）；legacy vault 无 graph 表 → []（优雅降级，不 500）。
    try:
        tags = [{"name": n, "count": c} for n, c in graph_tag_counts(db_conn)[:5]]
    except Exception:
        logger.warning("home study tag probe failed", exc_info=True)
        tags = []

    # 活跃——change_log 按服务器本地日聚合（全 source 全 op = 书房整体脉搏）。
    # SQL 分组无 limit 截断；since 取窗下界超集，只读 7 个展示日的计数（窗外
    # 日行自然弃——「近 7 天」= 7 根柱之和，展示即事实）。
    counts = daily_change_counts(db_conn, now - ACTIVITY_WINDOW_DAYS * 86400)
    days = []
    for i in range(ACTIVITY_WINDOW_DAYS - 1, -1, -1):
        date = time.strftime("%Y-%m-%d", time.localtime(now - i * 86400))
        days.append({"date": date, "count": counts.get(date, 0)})
    total = sum(d["count"] for d in days)
    return {"corpus": {"files": files, "dirs": dirs}, "tags": tags,
            "activity": {"days": days, "total": total}}


def build_home_payload(db_conn, *, vault_dir, aliases: frozenset[str],
                       since: float | None, seen_ts: float | None,
                       ledger_conn=None, now: float | None = None,
                       confirm_queue=None) -> dict:
    now = time.time() if now is None else now
    eff = _effective_since(since, now)

    # ── system_groups：缺席窗内非 web 行 → 三桶，组 last_ts 降序、组内 ts 降序
    rows = get_changes_sources(db_conn, since=eff, exclude_sources={"web"}, limit=2000)
    groups: dict[tuple, dict] = {}
    for r in rows:
        actor, alias = _bucket(r["source"], aliases)
        g = groups.setdefault((actor, alias),
                              {"actor": actor, "alias": alias, "last_ts": r["ts"], "ops": []})
        g["ops"].append({k: r[k] for k in _OP_KEYS})
        g["last_ts"] = max(g["last_ts"], r["ts"])
    for g in groups.values():
        # ts 主序（组内行序 = 时间降序，spec 语义）；seq 只做同 ts 平手的
        # 稳定序——seq 是插入序不是时间序，越窗造数/补记场景两序可不一致。
        g["ops"].sort(key=lambda op: (op["ts"], op["seq"]), reverse=True)
    system_groups = sorted(groups.values(), key=lambda g: g["last_ts"], reverse=True)

    # ── my_days：source=web，固定近 3d（服务器本地日期分组；单机 LAN 单时区）
    my_rows = get_changes(db_conn, since=now - MY_WINDOW_DAYS * 86400,
                          source="web", limit=500)
    days: dict[str, dict] = {}
    for r in my_rows:
        date = time.strftime("%Y-%m-%d", time.localtime(r["ts"]))
        d = days.setdefault(date, {"date": date, "counts": {}, "ops": []})
        d["counts"][r["op"]] = d["counts"].get(r["op"], 0) + 1
        d["ops"].append({k: r[k] for k in _OP_KEYS})
    for d in days.values():
        d["ops"].sort(key=lambda op: (op["ts"], op["seq"]), reverse=True)
    my_days = sorted(days.values(), key=lambda d: d["date"], reverse=True)

    # ── actions（§3-G4 / §5.1）：proposals 走 ledger 域；unseen = 窗内 ∧
    # ts > seen_ts ∧ 别名 allow-filter 三合一（2026-11-23 游标 seq→ts 换尺，
    # 直接复用上面 system_groups 的窗内行集，不再另查 seq 游标）——
    # watchdog（含用户自己的 Obsidian 编辑与 MCP 直写）恒不计，违者即违
    # §4.1 真账铁律（oracle 送审 B2）。计数单位 = distinct path「篇」。
    # 书房网格扩面（2026-12-25，C 区）：账龄（最老待审提案 / 最老回收批）+
    # confirm 队列——全部增量键，旧前端忽略未知键即向后兼容。
    actions = {"pending_proposals": 0, "unseen_agent_docs": 0,
               "conflicts": 0, "conflict_path": None, "trash_batches": 0,
               "proposal_oldest_age_days": None,
               "trash_oldest_age_days": None, "trash_oldest_deleted": None,
               "confirms": []}
    if ledger_conn is not None:
        from ..services.proposals import status_summary
        # now 注入（可测性）：age_days 基准与 payload.window.until 同时钟。
        summ = status_summary(ledger_conn, now)
        actions["pending_proposals"] = summ["by_status"]["awaiting_review"]
        # awaiting_review 已按 age_days 降序 → 首元素即最老（账龄槽用）。
        awaiting = summ["awaiting_review"]
        actions["proposal_oldest_age_days"] = (
            awaiting[0]["age_days"] if awaiting else None)
    # conflict_path：计数同一次扫描里取第一个冲突路径——前端点击只扫 /api/docs
    # 可见面，机器区（如 index/）被树排除会永远找不到，故由服务端给出可开路径。
    # all_files 一次扫描两用：冲突路径 + E 区语料规模（_study_payload）。
    all_files = get_all_files(db_conn)
    conflict_paths = [f["path"] for f in all_files if ".conflict-" in f["path"]]
    actions["conflicts"] = len(conflict_paths)
    actions["conflict_path"] = conflict_paths[0] if conflict_paths else None
    from ..services.trash import list_trash
    batches = list_trash(vault_dir)
    actions["trash_batches"] = len(batches)
    if batches:
        # list_trash 按 deleted_at 降序 → 末元素即最老批次（账龄 + 删除日）。
        age, date = _iso_age(batches[-1].get("deleted_at"), now)
        actions["trash_oldest_age_days"] = age
        actions["trash_oldest_deleted"] = date
    # confirm 队列（C 区行 02）：ctx 槽注入的 runhub.pending_confirms 句柄；
    # 未接线 / 探测失败 → 空列表（降级不拖垮整页，fail-open + 日志）。
    if confirm_queue is not None:
        try:
            actions["confirms"] = list(confirm_queue())
        except Exception:
            logger.warning("home confirm queue probe failed", exc_info=True)
            actions["confirms"] = []
    # seen_ts 缺席（旧 seq 游标键退役的迁移态）→ 恒 0：本次全不算未看，
    # 前端渲染后游标即落 window.until，下次起正常计。
    if seen_ts is not None:
        actions["unseen_agent_docs"] = len({
            r["path"] for r in rows
            if (r["source"] == "agent" or r["source"] in aliases)
            and r["ts"] > seen_ts
        })

    return {"window": {"since": eff, "until": now},
            "system_groups": system_groups,
            "my_days": my_days,
            "actions": actions,
            "study": _study_payload(db_conn, vault_dir, now, all_files)}


# ── POST /api/home/summary（§5.2）：按需一句话 + 成本面防护 + 行级出域台账 ──

SUMMARY_COOLDOWN_S = 300
# 200→2048（2026-11-23）：思考型模型 reasoning 长度抖动实测 100→650+，小预算被思考吃光
# （finish_reason=length, content=None）→ 空摘要 502 + 300s 冷却。chat_template_kwargs
# thinking:false 实测被 Splash 代理无视，不可依赖；放大预算 provider 无关，每日一次封顶。
SUMMARY_MAX_TOKENS = 2048
_GROUP_LABELS = {"agent": "我自己动手的", "external": "我眼皮子底下的外部改动"}


class SummaryError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


class SummaryCtl:
    """进程内当日缓存 + 单飞 + 失败退避（uvicorn 单进程假设，spec §5.2 备案）。"""

    def __init__(self) -> None:
        self.cache: dict[str, str] = {}
        self._inflight: asyncio.Task | None = None
        self._last_fail: float = 0.0


def assemble_home_digest(payload: dict, *, privacy_dirs: tuple[str, ...],
                         personal_profile: dict | None = None) -> tuple[str, dict[str, str]]:
    """digest 文本 + touched 映射。只含组头/动作/计数/路径，零正文（§5.2）。

    privacy 命中路径在文本里打码为〈私密〉（文件名本身可能泄漏含义）；
    touched 只收**真实非隐私**路径——flush_touches 的隐私双保险依赖真实
    路径判定，占位符既泄漏不了什么也查不了（oracle 送审 M5）。
    personal_profile 恒 None：个人记忆注入点（spec §10 演进位）。
    """
    lines: list[str] = []
    touched: dict[str, str] = {}

    def _mask(path: str) -> str:
        real = privacy_dirs and is_privacy(privacy_dirs, path)
        if not real:
            touched[path] = "digest"
            return path
        return "〈私密〉"

    if payload["system_groups"]:
        for g in payload["system_groups"]:
            label = (f"我让{g['alias']}办的" if g["actor"] == "bgagent"
                     else _GROUP_LABELS[g["actor"]])
            lines.append(f"{label}:")
            for op in g["ops"][:10]:
                hm = time.strftime("%H:%M", time.localtime(op["ts"]))
                lines.append(f"  {hm} {op['action']} {_mask(op['path'])}")
    else:
        lines.append("这段时间没有动静")

    if payload["my_days"]:
        lines.append("用户本人的近期足迹:")
        for d in payload["my_days"]:
            counts = " · ".join(f"{k}{v}" for k, v in sorted(d["counts"].items()))
            lines.append(f"  {d['date']} {counts}")

    a = payload["actions"]
    lines.append(f"待办计数: 待审提案{a['pending_proposals']} 冲突{a['conflicts']} "
                 f"回收站批次{a['trash_batches']}")
    return "\n".join(lines), touched


async def generate_summary(ctx, ctl: SummaryCtl) -> str:
    if ctx.ai_config is None:
        raise SummaryError(400, "model_not_configured")
    today = time.strftime("%Y-%m-%d")
    if today in ctl.cache:
        return ctl.cache[today]
    if time.time() - ctl._last_fail < SUMMARY_COOLDOWN_S:
        raise SummaryError(429, "cooldown")
    if ctl._inflight is not None and not ctl._inflight.done():
        return await ctl._inflight          # 单飞：并发双发共用一次真实调用
    task = asyncio.create_task(_generate_once(ctx, ctl))
    ctl._inflight = task
    return await task


async def _generate_once(ctx, ctl: SummaryCtl) -> str:
    aliases = frozenset((ctx.bg_targets or {}).keys())
    payload = build_home_payload(ctx.db_conn, vault_dir=ctx.vault_dir,
                                 aliases=aliases, since=None, seen_ts=None,
                                 ledger_conn=ctx.ledger_conn)
    pdirs = tuple(ctx.privacy.dirs) if ctx.privacy is not None else ()
    digest, touched = assemble_home_digest(payload, privacy_dirs=pdirs,
                                           personal_profile=None)
    ai = ctx.ai_config
    # 身份由通道注入（红线 3）：全部取自服务端 config，请求参数不含身份。
    target = EgressTarget("home", "agent", "", parse_endpoint(ai.base_url), ai.model)
    record = should_record(target) and bool(touched)
    try:
        client = AsyncOpenAI(base_url=ai.base_url, api_key=ai.api_key, timeout=120)
        resp = await client.chat.completions.create(
            model=ai.model,
            messages=[{"role": "system", "content": HOME_SUMMARY_SYSTEM},
                      {"role": "user", "content": digest}],
            temperature=ai.temperature,
            max_tokens=SUMMARY_MAX_TOKENS)
        text = (resp.choices[0].message.content or "").strip()
        if not text:
            raise RuntimeError("empty summary")
    except Exception:
        logger.warning("home summary generate failed", exc_info=True)
        if record:  # 失败也先落账：payload 已出域，红线 7 要的是事实不是体面
            flush_touches(ctx.ledger_conn, pdirs, target, touched)
        ctl._last_fail = time.time()
        raise SummaryError(502, "summary_failed")
    if record:
        flush_touches(ctx.ledger_conn, pdirs, target, touched)
    ctl.cache[time.strftime("%Y-%m-%d")] = text
    return text


def register(app, ctx) -> None:
    ctl = SummaryCtl()          # 测试 seam：app.state.home_summary
    app.state.home_summary = ctl

    @app.get("/api/home")
    async def home(since: float | None = None, seen_ts: float | None = None) -> dict:
        aliases = frozenset((ctx.bg_targets or {}).keys())
        return build_home_payload(
            ctx.db_conn, vault_dir=ctx.vault_dir, aliases=aliases,
            since=since, seen_ts=seen_ts, ledger_conn=ctx.ledger_conn,
            confirm_queue=ctx.confirm_queue)

    @app.post("/api/home/summary")
    async def home_summary():
        try:
            text = await generate_summary(ctx, ctl)
        except SummaryError as e:
            return JSONResponse(status_code=e.status, content={"error": e.code})
        return {"text": text}
