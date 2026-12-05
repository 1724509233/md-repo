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

退出码：0=无事/成功 · 3=错误 · 10=有待归档未执行（参数用法错误恒为 2）
"""


#: 裸词误用（md-archive status 之类不带横杠的词）→ 建议旗标；退出码恒 2。
_BARE_WORD_HINTS = {
    "status": "--status", "stale": "--status", "plan": "--status",
    "show": "--show",
    "all": "--all", "archive": "--all", "sync": "--all", "run": "--all",
    "apply": "--all",
}


# ── 判定链（§3.5 三哈希三角；--offline 灾备本地执行） ────────────────────


def split_frontmatter(text: str) -> tuple[dict | None, str]:
    """剥离 archive frontmatter 块（§3.5 五字段）。

    仅当首块是合法 YAML mapping 且含 ``archive_sha`` 键才判为归档块并剥除；
    其余情形（无块/非归档块/解析失败）原样返回。tags 机插行按 applier 现行
    形态落在 frontmatter 块内，随块一并剥除（剥离集 = frontmatter 块 +
    tags 机插行）。
    """
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            try:
                data = yaml.safe_load("\n".join(lines[1:i]))
            except yaml.YAMLError:
                return None, text
            if isinstance(data, dict) and "archive_sha" in data:
                return data, "\n".join(lines[i + 1:])
            return None, text
    return None, text  # unterminated block → treat as body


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
            vp.write_text(build_frontmatter(item.sha, target.name, rev, today) + body,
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
        print("client.archive: <未配置>（归档关闭）")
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
                    "写入需 --all 确认；--offline 为服务器不可达时的灾备直写。",
        epilog=_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-c", "--config", default=None,
                        help="配置文件路径（缺省走解析器，机器级 ~/.config/md-repo/client.yaml 优先）")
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
    if extras:
        for word in extras:
            hint = _BARE_WORD_HINTS.get(word.lower().lstrip("-"))
            if hint:
                print(f"md-archive: 不认识参数 '{word}'；是不是想用 {hint}？",
                      file=sys.stderr)
            else:
                print(f"md-archive: 未识别的参数 '{word}'；命令都用 --旗标形式，见 --help",
                      file=sys.stderr)
        return EXIT_USAGE

    logging.basicConfig(level=logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")

    if args.yes and not args.all:
        LOG.warning("--yes 仅在 --all/--offline 写批次时生效，本次无作用")

    try:
        config = load_client_config(resolve_config_path(args.config))
    except Exception as e:
        print(f"md-archive: config error: {e}", file=sys.stderr)
        return EXIT_ERROR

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
