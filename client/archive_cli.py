"""md-archive CLI（手动壳，永远 API 客户端；``--offline`` 灾备直写例外）。

法源: spec §3.2 + 零上下文易用性评审修复轮（确认分级/离线销毁闸门/退出码 10/
人话化输出/连接提示）。planner 本地跑；写全 POST ``--server``（默认 config 的
client.server_url）；token 从 config 的 client.archive.api_token 读。

- ``--status``（别名 ``--stale``）= 打印 /plan 分类表（人机同源的观测投影）。
- ``--all``   = /plan → 分级确认 → /apply → /heartbeat（``--yes`` 跳批次确认）。
- ``--offline`` = 灾备：完整判定链本地照跑；**销毁性覆盖（tampered/drifted）
  即使 --yes 也逐项确认**（离线无快照兜底）；豁免仅限记账/快照/归因。
- 退出码：0=无事/成功 / 3=错误 / 10=有待处理未执行（argparse usage error 恒占 2）。
- 服务器不可达 = 硬失败（退出 3，带 URL 与 --offline 提示）。
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yaml

from .archive import (
    APPLY_TIMEOUT,
    DEFAULT_INTERVAL_MINUTES,
    HEARTBEAT_TIMEOUT,
    MANIFEST_NAME,
    PLAN_TIMEOUT,
    ArchiveError,
    ArchiveSettings,
    Item,
    Target,
    _batch_id,
    archive_sha,
    archive_settings,
    collect_items,
    dst_roots,
    git_dirty,
    git_rev,
    load_manifest,
    normalize_text,
    validate_targets,
)
from .archive_init import (
    MISSING_REPOS_GUIDE,
    build_manifest,
    register_repo,
    scan_auto,
    scan_common,
    skeleton_manifest,
)
from .config import load_client_config, resolve_config_path

LOG = logging.getLogger("md-archive")

# 退出码：2 恒归 argparse usage error——pending 用 10，脚本消费者可区分。
EXIT_OK, EXIT_ERROR, EXIT_PENDING, EXIT_USAGE = 0, 3, 10, 2

#: 销毁性覆盖（vault 侧编辑蒸发）——离线模式即使 --yes 也逐项确认。
DESTRUCTIVE_VERDICTS = ("tampered", "drifted")

#: 表尾图例（每个出现的 verdict 词一句话；在线/离线同一套词汇）。
_LEGEND_ORDER = ("apply", "outdated", "frontmatter_fill", "drifted", "tampered")
_LEGEND = {
    "apply": "新文件将入库",
    "outdated": "仓库已更新将覆盖",
    "frontmatter_fill": "内容相同仅补归档戳",
    "drifted": "来源不明的差异将覆盖",
    "tampered": "vault 手改将被仓库内容覆盖",
}

_EPILOG = """\
示例：
  md-archive                     看状态（分类表，零写入；任意目录可敲）
  md-archive --all               归档（按风险分级确认后执行；--yes 跳批次确认）
  md-archive --offline --all     灾备：服务器不可达时本地检查 + 直写 vault
  md-archive --show              看配置（哪些仓库、各自归档到哪里）
  md-archive init [PATH]         初始化新仓库归档配置（扫描/骨架 + 注册 + manifest）

退出码：0=无事/成功 · 3=错误 · 10=有待归档未执行（参数用法错误恒为 2）
"""


#: 裸词误用（md-archive status 之类不带横杠的词）→ 建议旗标；退出码恒 2。
_BARE_WORD_HINTS = {
    "status": "--status", "stale": "--status", "plan": "--status",
    "show": "--show",
    "all": "--all", "archive": "--all", "sync": "--all", "run": "--all",
    "apply": "--all",
}

#: init 旗标白名单（P2-c，自维护）：只接受这些 dest；其余 dest 被显式置位
#: → usage 2。遍历 ``parser._actions`` 自省——将来加旗标自动覆盖
#: （``--status``/``--stale`` 共享 ``dest="stale"`` 亦自动覆盖）。
_INIT_ALLOWED_DESTS = {"config", "name", "yes", "help"}

#: 扫不到时的 manifest 格式示例（§3.3 步骤 4：不写半截无效 manifest）。
_MANIFEST_EXAMPLE = """\
name: my-project
mappings:
  - {src: docs, dst: 1-项目/my-project/docs}
exclude: []
"""


# ── 判定链（§3.5 三哈希三角；--offline 灾备本地执行） ────────────────────


#: 归档五字段（冻结词表）——server ``FRONTMATTER_FIELDS`` 的 client 镜像。
#: 双实现各一份是架构约束（client 不 import server），parity 靠对表钉。
FM_FIELDS = ("archive_sha", "archive_repo", "archive_git", "archive_date",
             "archive_frozen")


def _split_leading_block(text: str):
    """定位首部 frontmatter 块：返回 ``(lines, close_idx) | None``。
    围栏行等值判定（零正则）；BOM 对围栏不可见（与 server 同款口径）。"""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            return lines, i
    return None  # unterminated fence → treat as body


def _is_machine_line(line: str) -> bool:
    """顶层冻结字段行（``archive_sha: ...`` 形）。缩进（嵌套）行是用户内容；
    键 = 首个冒号前的文本去空白，精确匹配——零正则、无前缀含糊。"""
    if line[:1] in (" ", "\t"):
        return False
    head, sep, _ = line.partition(":")
    return bool(sep) and head.strip() in FM_FIELDS


def split_frontmatter(text: str) -> tuple[dict | None, str]:
    """剥离 archive 戳（§3.5 五字段）——认两形态，字节保真是承重约束：

    - **独立戳块**（legacy 形态 / 源文档无 frontmatter）：块内全是机插行 →
      整块（含围栏）剥除；
    - **合并块**（2026-12-08 合并语义）：只逐行摘除归档五字段行，用户行与
      双围栏字节保留 → 余下文本 ≡ 仓库源（含其 frontmatter 块）→ 未编辑
      副本的 vault_sha ≡ repo_sha。

    无 ``archive_sha`` 的首块是用户自有内容，非机插：整体留在 body。
    tags 机插行按 applier 现行形态落在 frontmatter 块内，随块一并剥除。
    """
    located = _split_leading_block(text)
    if located is None:
        return None, text
    lines, close = located
    try:
        data = yaml.safe_load("\n".join(lines[1:close]))
    except yaml.YAMLError:
        return None, text
    if not isinstance(data, dict) or "archive_sha" not in data:
        return None, text
    machine = [i for i in range(1, close) if _is_machine_line(lines[i])]
    user = [i for i in range(1, close)
            if not _is_machine_line(lines[i]) and lines[i].strip()]
    if user:
        # 合并块：只摘机插行，用户字节保留
        drop = set(machine)
        return data, "\n".join(ln for i, ln in enumerate(lines) if i not in drop)
    # 独立戳块（legacy 形态）：整块剥除
    return data, "\n".join(lines[close + 1:])


def merge_frontmatter(text: str, stamp_block: str) -> str:
    """写面合并入口（2026-12-08 用户裁决）：归档戳不得另起一块挤占文档既有
    frontmatter——有合法首块 → 戳字段行插入**闭合围栏之前**（用户行与双围栏
    字节不动；YAML 同名键后值优先，戳字段压得住用户撞名键）；无块/畸形块 →
    戳块原样前置（独立块形态）。字节保真承重：``split_frontmatter`` 只摘五
    字段行即还原 ``text`` → 未编辑副本 vault_sha ≡ repo_sha。"""
    bom = ""
    body = text
    if body.startswith("\ufeff"):
        bom, body = "\ufeff", body[1:]
    lines = body.split("\n")
    stamp_lines = stamp_block.split("\n")
    s_open = next((i for i, ln in enumerate(stamp_lines)
                   if ln.rstrip() == "---"), None)
    s_close = (next((i for i in range(s_open + 1, len(stamp_lines))
                     if stamp_lines[i].rstrip() in ("---", "...")), None)
               if s_open is not None else None)
    fields = stamp_lines[s_open + 1:s_close] if (s_open is not None
                                                 and s_close is not None) else []
    if lines and lines[0].strip() == "---" and fields:
        close = next((i for i in range(1, len(lines))
                      if lines[i].strip() in ("---", "...")), None)
        if close is not None:
            try:
                data = yaml.safe_load("\n".join(lines[1:close]))
            except yaml.YAMLError:
                data = None
            if isinstance(data, dict):
                merged = lines[:1] + fields + lines[1:close] + lines[close:]
                return bom + "\n".join(merged)
    # 无可用首块 → 独立戳块原样前置（BOM 保持在首位：归一化只剥首位 BOM）
    return bom + stamp_block + body


def classify(repo_sha: str, fm: dict | None, vault_sha: str | None) -> str:
    """六态判定链（互斥完备按序，§3.5）：missing → frontmatter_fill/drifted
    → tampered（先于 outdated）→ uptodate → outdated。"""
    if vault_sha is None:
        return "missing"
    base = fm.get("archive_sha") if fm else None
    if base is None:
        return "frontmatter_fill" if vault_sha == repo_sha else "drifted"
    if vault_sha != base:
        return "tampered"
    if vault_sha == repo_sha:
        return "uptodate"
    return "outdated"


def build_frontmatter(sha: str, repo: str, rev: str, date: str) -> str:
    return (
        "---\n"
        f"archive_sha: {sha}\n"
        f"archive_repo: {repo}\n"
        f"archive_git: {rev}\n"
        f"archive_date: {date}\n"
        "archive_frozen: true\n"
        "---\n"
    )


def offline_plan(target: Target, items: list[Item], vault_dir: Path) -> list[dict]:
    """--offline 灾备判定链：读本地 vault 副本现状，与仓库申报哈希跑六态。

    显示词汇与在线 /plan 同一套（API 五态名：missing 折进 apply，outdated
    保留——由 vault_sha 有无区分新建与更新，与 server 投影一致）。
    """
    rows: list[dict] = []
    for i in items:
        vp = vault_dir / i.dst
        if not vp.is_file():
            verdict, vault_sha, reason = "missing", None, _offline_reason("missing")
        else:
            try:
                text = normalize_text(vp.read_bytes())
            except (OSError, UnicodeDecodeError):
                verdict, vault_sha, reason = "drifted", None, "vault 文件不可读"
            else:
                fm, body = split_frontmatter(text)
                vault_sha = archive_sha(body.encode("utf-8"))
                verdict = classify(i.sha, fm, vault_sha)
                reason = _offline_reason(verdict)
        rows.append({"dst": i.dst,
                     "verdict": "apply" if verdict == "missing" else verdict,
                     "reason": reason, "sha": i.sha, "repo_sha": i.sha,
                     "vault_sha": vault_sha})
    return rows


def _offline_reason(internal: str) -> str:
    """与 server ``_verdict_reason`` 逐字同措辞（人机同源；对钉在测试里）。
    哈希对不进 reason——走结构化字段 + ``--verbose`` 投影。"""
    if internal == "missing":
        return "vault 无此文件"
    if internal == "frontmatter_fill":
        return "内容一致，仅缺归档标记"
    if internal == "drifted":
        return "无归档基线且 vault 内容与仓库不一致"
    if internal == "tampered":
        return "vault 正文与上次归档基线不符（疑似手改）"
    if internal == "outdated":
        return "仓库已更新"
    return "三方一致"


def offline_apply(target: Target, items: list[Item], vault_dir: Path,
                  approved: list[dict], rev: str) -> int:
    """--offline 直写已批准的行：豁免仅限记账/快照/归因（watchdog 兜底记账、
    无 pre-image、不计新鲜度）；守卫与在线等同（分歧态自动覆盖）。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    by_dst = {i.dst: i for i in items}
    failures = 0
    for r in approved:
        item = by_dst[r["dst"]]
        vp = vault_dir / item.dst
        try:
            body = item.src.read_text(encoding="utf-8")
            vp.parent.mkdir(parents=True, exist_ok=True)
            # 戳并入仓库源自带 frontmatter（2026-12-08 用户裁决：不挤占成
            # 第二块）；源无块 → 戳块原样前置（现状形态）。
            vp.write_text(
                merge_frontmatter(
                    body, build_frontmatter(item.sha, target.name, rev, today)),
                encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            LOG.warning("离线写入失败 %s：%s", item.dst, e)
            failures += 1
    print(f"离线执行：已写入 {len(approved) - failures} 项"
          "（未经服务器：无快照备份，变更将由服务器自动补记）")
    return failures


# ── 在线路径（/plan /apply /heartbeat，契约 §3.3.1 逐字） ────────────────


def online_plan(http: httpx.Client, settings: ArchiveSettings, target: Target,
                items: list[Item]) -> dict:
    resp = http.post(
        f"{settings.server_url}/api/archive/plan", timeout=PLAN_TIMEOUT,
        json={"target": target.name, "git_rev": git_rev(target.repo_path),
              "dst_roots": dst_roots(target.manifest),
              "hashes": [{"dst": i.dst, "sha": i.sha} for i in items]})
    resp.raise_for_status()
    return resp.json()


def online_apply(http: httpx.Client, settings: ArchiveSettings, target: Target,
                 items: list[Item], verdicts: dict) -> int:
    """仅 /plan 中 verdict≠uptodate 的项进 /apply；分批 ≤200（APPLY_BATCH_MAX
    在 core 钉）。返回失败项数。"""
    from .archive import APPLY_BATCH_MAX

    base = settings.server_url
    rev = git_rev(target.repo_path)
    batch_id = _batch_id()
    pending = [i for i in items if verdicts.get(i.dst) not in (None, "uptodate")]
    failures = 0
    for start in range(0, len(pending), APPLY_BATCH_MAX):
        batch = pending[start:start + APPLY_BATCH_MAX]
        payload = []
        for i in batch:
            try:
                content = i.src.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as e:
                LOG.warning("读取失败 %s：%s", i.dst, e)
                failures += 1
                continue
            payload.append({"dst": i.dst, "content": content, "sha": i.sha})
        if not payload:
            continue
        resp = http.post(
            f"{base}/api/archive/apply", timeout=APPLY_TIMEOUT,
            json={"target": target.name, "git_rev": rev,
                  "batch_id": batch_id, "items": payload})
        resp.raise_for_status()
        for r in resp.json().get("results", []):
            if r.get("status") not in ("written", "skipped_uptodate"):
                failures += 1
                LOG.warning("server 拒项 %s：%s %s",
                            r.get("dst"), r.get("status"), r.get("detail", ""))
    http.post(f"{base}/api/archive/heartbeat", timeout=HEARTBEAT_TIMEOUT,
              json={"target": target.name, "batch_id": batch_id,
                    "ok": failures == 0})
    return failures


# ── 展示层（在线/离线同一套词汇与格式） ──────────────────────────────────


def _online_rows(plan: dict, sha_map: dict[str, str]) -> tuple[list[dict], int]:
    """/plan 响应 → 显示行（apply 按 vault_sha 有无细化为 outdated，与离线
    同一词汇）。repo_sha 取 client 侧申报值（哈希对的结构化来源，不解析
    reason 字符串）。返回 (非 uptodate 行, uptodate 数)。"""
    rows, up = [], 0
    for v in plan.get("verdicts", []):
        verdict = v.get("verdict")
        if verdict == "uptodate":
            up += 1
            continue
        vault_sha = v.get("vault_sha")
        dst = v.get("dst")
        rows.append({
            "dst": dst,
            "verdict": "outdated" if verdict == "apply" and vault_sha else verdict,
            "reason": v.get("reason", ""),
            "vault_sha": vault_sha,
            "repo_sha": sha_map.get(dst, ""),
        })
    return rows, up


def _count_buckets(rows: list[dict], up: int) -> dict:
    """风险分级：新建 / 仓库更新覆盖（含补戳，vault 侧编辑零蒸发）/
    覆盖 vault 侧编辑（销毁性：tampered+drifted）。"""
    b = {"up": up, "create": 0, "repo": 0, "destroy": 0}
    for r in rows:
        v, has_vault = r["verdict"], r.get("vault_sha") is not None
        if v == "apply":
            b["create" if not has_vault else "repo"] += 1
        elif v in ("outdated", "frontmatter_fill"):
            b["repo"] += 1
        elif v in DESTRUCTIVE_VERDICTS:
            b["destroy"] += 1
    b["pending"] = b["create"] + b["repo"] + b["destroy"]
    return b


def _counts_line(b: dict) -> str:
    if b["pending"] == 0:
        return f"✓ {b['up']} 已是最新 · 待归档 0"
    return (f"✓ {b['up']} 已是最新 · 待归档 {b['pending']}："
            f"新建 {b['create']} / 覆盖 {b['repo']} / 销毁性覆盖 {b['destroy']}")


def _render_plan(rows: list[dict], up: int, *, verbose: bool = False,
                 pin_drift: bool = False) -> dict:
    """分类表 + counts 人话行 + 图例行（只列出现的 verdict 词）。
    ``--verbose``：outdated 行的 reason 追加哈希对（值取结构化字段）。"""
    for r in rows:
        reason = r.get("reason", "")
        if verbose and r["verdict"] == "outdated" and r.get("vault_sha") and r.get("repo_sha"):
            reason += f"（vault {r['vault_sha']} ≠ 仓库 {r['repo_sha']}）"
        print(f"  {r['verdict']:16s} {r['dst']}  {reason}")
    b = _count_buckets(rows, up)
    print(_counts_line(b))
    seen = {r["verdict"] for r in rows}
    legend = " · ".join(f"{v}={_LEGEND[v]}" for v in _LEGEND_ORDER if v in seen)
    if legend:
        print(f"图例：{legend}")
    if pin_drift:
        LOG.warning("server 报告 dst 命名空间漂移（旧集/新集与处置详见 server 日志）")
    return b


def _confirm_summary(b: dict, offline: bool) -> str:
    tail = "（离线：无快照备份！）" if offline else ""
    return (f"待应用 {b['pending']} 项：新建 {b['create']} / "
            f"仓库更新覆盖 {b['repo']} / 覆盖 vault 侧编辑 {b['destroy']}{tail}")


def _ask(prompt: str) -> bool:
    try:
        return input(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _print_table(plan: dict, sha_map: dict[str, str], verbose: bool = False) -> dict:
    """--status 的观测投影 = /plan 同源数据。返回 buckets。"""
    rows, up = _online_rows(plan, sha_map)
    return _render_plan(rows, up, verbose=verbose,
                        pin_drift=bool(plan.get("pin_drift")))


def _show_config(config) -> int:
    """`--show`：本地配置一览（零网络零写入）。token 只显有无，不落明文。"""
    section = getattr(config, "archive", None)
    print(f"server_url: {getattr(config, 'server_url', '?')}")
    if not isinstance(section, dict) or not section:
        # 扁平 client.yaml 语义：archive 是 client.yaml 顶层节（无 client: 外壳）。
        print("archive: <未配置>（归档关闭；配置在 client.yaml 顶层 archive: 节，"
              "可用 md-archive init 初始化仓库）")
        return 0
    print(f"enabled: {bool(section.get('enabled'))}（仅控制自动定时归档；手动命令不受影响）")
    print(f"interval_minutes: {section.get('interval_minutes', DEFAULT_INTERVAL_MINUTES)}")
    print(f"api_token: {'已配置' if section.get('api_token') else '<空——写入 API 未启用；配置 server.archive.api_token 后开启>'}")
    repos = section.get("repos") or []
    if not repos:
        print("repos: <空>")
        return 0
    for raw in repos:
        repo = Path(os.path.expanduser(str(raw)))
        print(f"\nrepo: {repo}{'  [不存在]' if not repo.is_dir() else ''}")
        manifest = load_manifest(repo)
        if manifest is None:
            print("  manifest: <缺失或畸形——该 repo 跳过>")
            continue
        print(f"  name: {manifest['name']}")
        for m in manifest["mappings"]:
            flat = " flatten（子目录摊平进目标目录）" if m.flatten else ""
            print(f"  {m.src}  →  {m.dst}{flat}")
        if manifest["exclude"]:
            print(f"  exclude: {', '.join(manifest['exclude'])}")
    return 0


# ── init 真命令（spec §3；CLI I/O 编排——纯逻辑在 client/archive_init.py） ──


def _init_choose_mode() -> int | None:
    """菜单选方式（1/2/3）。EOF → None（调用方中止 exit 3，fail-safe：
    不写）；非法输入 → 重问，上限 3 次后 None（§3.3 步骤 5）。"""
    print("请选择初始化方式：")
    print("  1) 自动扫描：顶层目录子树含 .md 者成为映射")
    print("  2) 轻量扫描：匹配常用文档目录名（docs/doc/wiki/manual/手册/文档/说明）")
    print("  3) 基础示例：生成骨架，自己填映射")
    for _ in range(3):
        try:
            raw = input("方式 [1/2/3]：").strip()
        except EOFError:
            return None
        if raw in ("1", "2", "3"):
            return int(raw)
        print("输入无效，请输入 1/2/3")
    return None


def _init_confirm_write() -> bool | None:
    """写入确认。EOF → None（中止，fail-safe：不写）。P2-g：N 分支会写
    骨架 + 改全局 client.yaml，提示语须预告。"""
    try:
        raw = input("写入？[y/N]（N = 改生成基础骨架，仍会注册并修改 client.yaml）：")
    except EOFError:
        return None
    return raw.strip().lower() in ("y", "yes")


def _init_write(repo: Path, cfg_path: Path, name: str, mappings: list[dict],
                *, skeleton: bool) -> int:
    """写序铁律（D11）：先注册（原子）、后写 manifest。注册成功而 manifest
    写失败 → 该 repo 被优雅跳过（load_manifest 返回 None）+ 重跑 init 自愈；
    报错明确报哪步成哪步没成。"""
    try:
        register_repo(cfg_path, repo)
    except Exception as e:
        print(f"md-archive: init 失败——注册未成功：{e}", file=sys.stderr)
        return EXIT_ERROR
    text = yaml.safe_dump(build_manifest(name, mappings),
                          allow_unicode=True, sort_keys=False)
    if skeleton:
        # P2-9：骨架头部注释点明分区惯例（safe_dump 不发注释，手工前置）。
        text = ("# 骨架 manifest（md-archive init 生成）：1-项目/ 是本 vault 的\n"
                "# 分区惯例，分区不同请手改 dst。请自行填写 mappings：\n"
                "# src = 仓库内路径（相对仓库根），dst = vault 内路径。\n" + text)
    try:
        (repo / MANIFEST_NAME).write_text(text, encoding="utf-8")
    except OSError as e:
        print(f"md-archive: init 失败——注册已成功（{cfg_path}），"
              f"manifest 写入未成功：{e}", file=sys.stderr)
        print("该仓库暂会被优雅跳过；重跑 md-archive init 可自愈", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


def _run_init(config, cfg_path: Path, args, path_token: str | None) -> int:
    """``md-archive init`` 编排：守卫全部前置（动第一个字节之前，§3.3 步骤
    1）→ 菜单选方式 → 扫描/骨架 → 确认 → 先注册后写 manifest。纯本地零网络。
    """
    repo = Path(path_token or Path.cwd()).expanduser().resolve()
    # 守卫①：PATH 是目录。
    if not repo.is_dir():
        print(f"md-archive: init 失败——路径不是目录：{repo}", file=sys.stderr)
        return EXIT_ERROR
    # 守卫②：manifest 不存在（已存在不覆盖，§3.6）。
    if (repo / MANIFEST_NAME).exists():
        print(f"md-archive: {MANIFEST_NAME} 已存在——如需重建请先删除/改名",
              file=sys.stderr)
        return EXIT_ERROR
    # 守卫③⑥：client.yaml 可解析 + 扁平形态（旧 client: 外壳 → 先迁移，P2-6）。
    try:
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        print(f"md-archive: init 失败——配置解析不成功：{e}", file=sys.stderr)
        return EXIT_ERROR
    if isinstance(data, dict) and isinstance(data.get("client"), dict):
        print("md-archive: init 失败——旧 client: 外壳配置，请先迁移"
              "（把 client: 节内键移到顶层，参照 ~/.config/md-repo/client.yaml）",
              file=sys.stderr)
        return EXIT_ERROR
    # 守卫④：archive.repos 节存在（缺节 → 引导，P2-k 内容定死）。
    archive = data.get("archive") if isinstance(data, dict) else None
    repos = archive.get("repos") if isinstance(archive, dict) else None
    if (not isinstance(archive, dict) or "repos" not in archive
            or not (repos is None or isinstance(repos, list))):
        print("md-archive: init 失败——缺 archive.repos 节。"
              "请先在 client.yaml 添加（可直接粘贴）：\n" + MISSING_REPOS_GUIDE,
              file=sys.stderr)
        return EXIT_ERROR
    # 守卫⑤：name 不撞（P2-8：重名会让 validate_targets 双双拒绝）。
    name = (args.name or repo.name).strip()
    if not name:
        print("md-archive: init 失败——name 为空（请用 --name 指定）", file=sys.stderr)
        return EXIT_ERROR
    for raw in repos or []:
        existing = load_manifest(Path(os.path.expanduser(str(raw))))
        if existing is not None and existing["name"] == name:
            print(f"md-archive: init 失败——name '{name}' 与已注册仓库撞名"
                  "（重名会被双双拒绝）；请改目录名或用 --name 指定其他名字",
                  file=sys.stderr)
            return EXIT_ERROR
    # 菜单选方式（EOF → 中止 exit 3，fail-safe：绝不因没人应答而写）。
    mode = _init_choose_mode()
    if mode is None:
        print("md-archive: init 中止——非交互环境请加 --yes 显式确认",
              file=sys.stderr)
        return EXIT_ERROR
    if mode == 3:
        # 方式 3：骨架 → 注册（先）→ 写 manifest（后）→ 提示填映射（不再多问）。
        rc = _init_write(repo, cfg_path, name,
                         skeleton_manifest(name)["mappings"], skeleton=True)
        if rc == EXIT_OK:
            print(f"初始化完成：骨架已写入 {repo / MANIFEST_NAME}，请自己填映射")
            print(f"已注册：{cfg_path}")
        return rc
    # 方式 1/2：扫描 → 预览 → 确认 → 写。
    mappings = scan_auto(repo, name) if mode == 1 else scan_common(repo, name)
    if not mappings:
        # 扫不到 → 不写半截无效 manifest（想要骨架改用方式 3）。
        print("md-archive: 未检测到可归档目录", file=sys.stderr)
        print("manifest 格式示例：\n" + _MANIFEST_EXAMPLE
              + "（想要骨架请改用方式 3）", file=sys.stderr)
        return EXIT_ERROR
    print(f"name: {name}")
    for m in mappings:
        print(f"  {m['src']}  →  {m['dst']}")
    print("exclude: []")
    # P2-j：dst 分区提示。
    print("提示：1-项目/ 是本 vault 分区惯例，分区不同请手改 dst")
    if not args.yes:
        ans = _init_confirm_write()
        if ans is None:
            print("md-archive: init 中止——非交互环境请加 --yes 显式确认",
                  file=sys.stderr)
            return EXIT_ERROR
        if not ans:
            # N → 改写基础骨架 + 注册（= 方式 3 产物，不重跑）。
            rc = _init_write(repo, cfg_path, name,
                             skeleton_manifest(name)["mappings"], skeleton=True)
            if rc == EXIT_OK:
                print(f"已生成骨架，请自己填映射：{repo / MANIFEST_NAME}")
            return rc
    rc = _init_write(repo, cfg_path, name, mappings, skeleton=False)
    if rc == EXIT_OK:
        print(f"初始化完成：manifest 已写入 {repo / MANIFEST_NAME}，"
              f"已注册：{cfg_path}")
        # P2-i：推荐的下一步要联网，挨着说清。
        print("下一步：md-archive --status 预览归档状态（需联网） / "
              "md-archive --all 执行归档（需联网）")
    return rc


# ── CLI ──────────────────────────────────────────────────────────────────


def cli_main(argv: list[str] | None = None) -> int:
    # Windows GBK 控制台打不出 ✓ 等 Unicode 字符会 UnicodeEncodeError 崩溃；
    # 保留控制台原生编码、不可编字符降级为 ?（不强制 UTF-8——那会让 GBK 控制台中文全乱码）。
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(errors="replace")
        except (AttributeError, OSError):
            pass
    parser = argparse.ArgumentParser(
        prog="md-archive",
        description="把 git 仓库里的 markdown 文档单向归档进知识库（vault）："
                    "仓库是唯一权威，知识库只是归档副本。默认只读检查，"
                    "写入需 --all 确认；--offline 为服务器不可达时的灾备直写。"
                    "新仓库用 md-archive init 初始化归档配置。",
        epilog=_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-c", "--config", default=None,
                        help="配置文件路径（缺省走解析器，机器级 ~/.config/md-repo/client.yaml 优先）")
    parser.add_argument("--name", metavar="NAME", default=None,
                        help="manifest 名字（仅 init 用；缺省取目标目录 basename）")
    parser.add_argument("--target", metavar="NAME",
                        help="只处理指定仓库（名字见 --show；缺省自动选定）")
    parser.add_argument("--server", metavar="URL",
                        help="服务器地址（缺省取配置里的 client.server_url）")
    parser.add_argument("--offline", action="store_true",
                        help="灾备：服务器不参与，本地检查并直接写入 vault"
                             "（无快照备份；覆盖 vault 侧手改必须逐项确认）")
    parser.add_argument("--dry-run", action="store_true",
                        help=argparse.SUPPRESS)  # 保留功能；观测入口收敛到裸跑/--status
    parser.add_argument("--status", dest="stale", action="store_true",
                        help="打印归档状态分类表（只读，零写入；裸跑亦为此）")
    parser.add_argument("--stale", dest="stale", action="store_true",
                        help=argparse.SUPPRESS)  # 旧名兼容别名，不再宣传
    parser.add_argument("--all", action="store_true",
                        help="执行归档：检查 → 按风险分级确认 → 写入")
    parser.add_argument("--yes", action="store_true",
                        help="跳过批次确认；灾备模式下覆盖 vault 手改仍需逐项确认")
    parser.add_argument("--verbose", action="store_true",
                        help="表格 reason 列追加哈希对（outdated 行，排查用）")
    parser.add_argument("--show", action="store_true",
                        help="打印归档配置（仓库清单/归档映射/开关状态），零网络零写入")
    # 裸词误用不再只吐 usage：按词给建议（Did-you-mean），退出码仍 2。
    args, extras = parser.parse_known_args(argv)

    # init 真命令（§3.1/D14）：extras[0] 归一（.lower().lstrip("-")）== "init"
    # 触发真执行；废弃的 --init 亦宽容分发。不进 _BARE_WORD_HINTS。
    is_init = bool(extras) and extras[0].lower().lstrip("-") == "init"
    path_token: str | None = None
    if extras and not is_init:
        for word in extras:
            norm = word.lower().lstrip("-")
            hint = _BARE_WORD_HINTS.get(norm)
            if hint:
                print(f"md-archive: 不认识参数 '{word}'；是不是想用 {hint}？",
                      file=sys.stderr)
            elif norm == "init":
                # r3-P2-e：init 不在首位（如 md-archive foo init）——不得说
                # 「命令都用 --旗标形式」（说反话）。
                print(f"md-archive: '{word}'——init 是命令不是旗标，"
                      "且必须紧跟 md-archive（如 md-archive init [PATH]）",
                      file=sys.stderr)
            else:
                print(f"md-archive: 未识别的参数 '{word}'；命令都用 --旗标形式，见 --help",
                      file=sys.stderr)
        return EXIT_USAGE

    if is_init:
        # extras[1:]：至多一个 token 作 PATH，且不得以 - 开头（§3.1）。
        rest = extras[1:]
        if len(rest) > 1 or (rest and rest[0].startswith("-")):
            print("md-archive: init 至多接一个路径参数；路径含空格请加引号",
                  file=sys.stderr)
            return EXIT_USAGE
        path_token = rest[0] if rest else None
        # 旗标白名单（P2-c，自维护）：parser._actions 自省——init 只接受
        # -c/--config、--name、--yes；其余 dest 被显式置位 → usage 2。
        for action in parser._actions:
            if action.dest in _INIT_ALLOWED_DESTS:
                continue
            if getattr(args, action.dest, None):
                flag = (action.option_strings[0] if action.option_strings
                        else action.dest)
                print(f"md-archive: init 不支持 {flag}"
                      "（init 只接受 -c/--config、--name、--yes）",
                      file=sys.stderr)
                return EXIT_USAGE
    elif args.name:
        # --name 单独用（无 init）→ usage 2。
        print("md-archive: --name 仅与 init 搭配使用"
              "（如 md-archive init [PATH] --name NAME）", file=sys.stderr)
        return EXIT_USAGE

    logging.basicConfig(level=logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")

    if args.yes and not args.all and not is_init:
        # P2-3：init 的 --yes 是配套跳确认，合法——不吃误导告警。
        LOG.warning("--yes 仅在 --all/--offline 写批次时生效，本次无作用")

    try:
        cfg_path = resolve_config_path(args.config)
        config = load_client_config(cfg_path)
    except Exception as e:
        print(f"md-archive: config error: {e}", file=sys.stderr)
        return EXIT_ERROR

    # init 执行落点（§3.3 步骤 0）：load_client_config 之后、archive_settings
    # 门控与 target 选定之前——新机器（client.yaml 还没 archive 节）也能进 init。
    if is_init:
        return _run_init(config, cfg_path, args, path_token)

    if args.show:
        return _show_config(config)

    # 门控独立（r4-P1-3）：enabled 只关自动壳；手动 CLI 绕过。
    settings = archive_settings(config, honor_enabled=False)
    if settings is None or not settings.repos:
        print("md-archive: 未配置 client.archive.repos", file=sys.stderr)
        return EXIT_ERROR
    if args.server:
        settings.server_url = args.server.rstrip("/")

    targets = validate_targets(settings)
    if not targets:
        print("md-archive: 本机没有任何可归档仓库（manifest 缺失/畸形/重名）",
              file=sys.stderr)
        return EXIT_ERROR

    names = "、".join(t.name for t in targets)
    if args.target:
        matches = [t for t in targets if t.name == args.target]
        if not matches:
            print(f"md-archive: 未找到名为 '{args.target}' 的仓库；"
                  f"用 --target NAME 指定（可用：{names}）", file=sys.stderr)
            return EXIT_ERROR
    else:
        cwd = Path.cwd().resolve()
        matches = [t for t in targets
                   if cwd == t.repo_path.resolve() or t.repo_path.resolve() in cwd.parents]
        if not matches and len(targets) == 1:
            matches = list(targets)  # 唯一候选无歧义：不要求 cwd 归属（单仓库零摩擦）
        if not matches:
            print(f"md-archive: 当前目录不属于任何已配置仓库；"
                  f"用 --target NAME 指定（可用：{names}）", file=sys.stderr)
            return EXIT_ERROR
        if len(matches) > 1:
            cand = "、".join(t.name for t in matches)
            print(f"md-archive: 当前目录命中多个仓库（{cand}）；"
                  f"用 --target NAME 指定其一", file=sys.stderr)
            return EXIT_ERROR
    target = matches[0]

    try:
        items = collect_items(target.repo_path, target.manifest)
    except ArchiveError as e:
        print(f"md-archive: {e}", file=sys.stderr)
        return EXIT_ERROR

    if git_dirty(target.repo_path):
        LOG.warning("工作区有未提交改动：%s", target.repo_path)

    observe_only = args.stale or args.dry_run or not args.all

    # ── --offline 灾备 ────────────────────────────────────────────────────
    if args.offline:
        vault_dir = config.vault_dir
        rows = offline_plan(target, items, vault_dir)
        pending_rows = [r for r in rows if r["verdict"] != "uptodate"]
        up = len(rows) - len(pending_rows)
        b = _render_plan(pending_rows, up, verbose=args.verbose)
        if b["pending"] == 0:
            return EXIT_OK
        if observe_only:
            return EXIT_PENDING
        if not args.yes and not _ask(_confirm_summary(b, offline=True) + "\n确认？[y/N] "):
            print("已取消——待处理项未执行")
            return EXIT_PENDING
        # 离线销毁闸门：tampered/drifted 即使 --yes 也逐项目视确认。
        approved: list[dict] = []
        skipped = 0
        for r in pending_rows:
            if r["verdict"] in DESTRUCTIVE_VERDICTS:
                print(f"  ⚠ 销毁性覆盖 {r['dst']} — {r['reason']}")
                if not _ask("    写入？[y/N] "):
                    skipped += 1
                    continue
            approved.append(r)
        failures = offline_apply(target, items, vault_dir, approved,
                                 git_rev(target.repo_path))
        if failures:
            return EXIT_ERROR
        return EXIT_PENDING if skipped else EXIT_OK

    # ── 在线：永远 API 客户端；服务器不可达 = 硬失败 ──────────────────────
    try:
        with httpx.Client(timeout=PLAN_TIMEOUT,
                          headers={"X-Archive-Token": settings.api_token}) as http:
            plan = online_plan(http, settings, target, items)
            b = _print_table(plan, {i.dst: i.sha for i in items},
                             verbose=args.verbose)
            if b["pending"] == 0:
                return EXIT_OK
            if observe_only:
                return EXIT_PENDING
            if not args.yes and not _ask(_confirm_summary(b, offline=False) + "\n确认？[y/N] "):
                print("已取消——待处理项未执行")
                return EXIT_PENDING
            verdicts = {v.get("dst"): v.get("verdict") for v in plan.get("verdicts", [])}
            failures = online_apply(http, settings, target, items, verdicts)
    except httpx.ConnectError:
        print(f"md-archive: 无法连接服务器 {settings.server_url}", file=sys.stderr)
        print("服务器没起？可试 --offline 灾备", file=sys.stderr)
        return EXIT_ERROR
    except httpx.HTTPStatusError as e:
        print(f"md-archive: 服务器返回 HTTP {e.response.status_code}"
              f"（{e.request.url.path}）", file=sys.stderr)
        return EXIT_ERROR
    except (httpx.TransportError, OSError) as e:
        print(f"md-archive: 与服务器通信失败（{settings.server_url}）：{e}",
              file=sys.stderr)
        print("服务器没起？可试 --offline 灾备", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK if failures == 0 else EXIT_ERROR


def main() -> None:  # pragma: no cover — console-script shim
    sys.exit(cli_main())
