"""md-archive CLI（手动壳，永远 API 客户端；``--offline`` 灾备直写例外）。

法源: spec §3.2。planner 本地跑；写全 POST ``--server``（默认 config 的
client.server_url）；token 从 config 的 client.archive.api_token 读。

- ``--stale`` = 打印 ``/plan`` 分类表（人机同源的观测投影，无独立端点）。
- ``--all``   = ``/plan`` → 确认 → ``/apply`` → ``/heartbeat``（``--yes`` 跳确认）。
- ``--offline`` = 灾备：完整判定链（六态含 tampered）本地照跑，守卫与在线
  等同（分歧态同样自动覆盖）；**豁免仅限记账/快照/归因**——直写 vault 产
  watchdog 行、无 pre-image、不计新鲜度。
- 退出码：0=无变化或成功 / 2=有待处理未执行 / 3=错误。脏树 warn。
- 服务器不可达 = 硬失败（退出 3）。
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
    load_manifest,
    collect_items,
    dst_roots,
    git_dirty,
    git_rev,
    normalize_text,
    validate_targets,
)
from .config import load_client_config

LOG = logging.getLogger("md-archive")

EXIT_OK, EXIT_PENDING, EXIT_ERROR = 0, 2, 3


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
    """--offline 灾备判定链：读本地 vault 副本现状，与仓库申报哈希跑六态。"""
    rows: list[dict] = []
    for i in items:
        vp = vault_dir / i.dst
        if not vp.is_file():
            verdict, vault_sha = "missing", None
        else:
            try:
                text = normalize_text(vp.read_bytes())
            except (OSError, UnicodeDecodeError):
                verdict, vault_sha = "drifted", None
            else:
                fm, body = split_frontmatter(text)
                vault_sha = archive_sha(body.encode("utf-8"))
                verdict = classify(i.sha, fm, vault_sha)
        rows.append({"dst": i.dst, "verdict": verdict, "sha": i.sha,
                     "vault_sha": vault_sha})
    return rows


def offline_apply(target: Target, items: list[Item], vault_dir: Path,
                  rows: list[dict], rev: str) -> int:
    """--offline 直写：豁免仅限记账/快照/归因（watchdog 兜底记账、无
    pre-image、不计新鲜度）；守卫与在线等同（分歧态自动覆盖）。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    by_dst = {i.dst: i for i in items}
    failures = 0
    for r in rows:
        if r["verdict"] == "uptodate":
            continue
        item = by_dst[r["dst"]]
        vp = vault_dir / item.dst
        try:
            body = item.src.read_text(encoding="utf-8")
            vp.parent.mkdir(parents=True, exist_ok=True)
            vp.write_text(build_frontmatter(item.sha, target.name, rev, today) + body,
                          encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            print(f"  WRITE-ERROR {item.dst}: {e}", file=sys.stderr)
            failures += 1
    print(f"offline apply: {len(rows) - sum(1 for r in rows if r['verdict'] == 'uptodate')} "
          f"written (watchdog-booked, no snapshot/attribution)")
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
                 items: list[Item], verdicts: dict) -> tuple[int, int]:
    """仅 /plan 中 verdict≠uptodate 的项进 /apply；分批 ≤200（APPLY_BATCH_MAX
    在 core 钉）。返回 (失败项数, 批次数)。"""
    from .archive import APPLY_BATCH_MAX

    base = settings.server_url
    rev = git_rev(target.repo_path)
    batch_id = _batch_id()
    pending = [i for i in items if verdicts.get(i.dst) not in (None, "uptodate")]
    failures = batches = 0
    for start in range(0, len(pending), APPLY_BATCH_MAX):
        batch = pending[start:start + APPLY_BATCH_MAX]
        payload = []
        for i in batch:
            try:
                content = i.src.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as e:
                print(f"  READ-ERROR {i.dst}: {e}", file=sys.stderr)
                failures += 1
                continue
            payload.append({"dst": i.dst, "content": content, "sha": i.sha})
        if not payload:
            continue
        batches += 1
        resp = http.post(
            f"{base}/api/archive/apply", timeout=APPLY_TIMEOUT,
            json={"target": target.name, "git_rev": rev,
                  "batch_id": batch_id, "items": payload})
        resp.raise_for_status()
        for r in resp.json().get("results", []):
            if r.get("status") not in ("written", "skipped_uptodate"):
                failures += 1
                print(f"  {r.get('status').upper()} {r.get('dst')}: {r.get('detail', '')}",
                      file=sys.stderr)
    http.post(f"{base}/api/archive/heartbeat", timeout=HEARTBEAT_TIMEOUT,
              json={"target": target.name, "batch_id": batch_id,
                    "ok": failures == 0})
    return failures, batches


# ── CLI ──────────────────────────────────────────────────────────────────


def _print_table(plan: dict) -> int:
    """打印 /plan 分类表（--stale 的观测投影 = /plan 同源数据）。返回非 uptodate 数。"""
    pending = 0
    for v in plan.get("verdicts", []):
        if v.get("verdict") != "uptodate":
            pending += 1
            print(f"  {v.get('verdict'):16s} {v.get('dst')}  {v.get('reason', '')}")
    counts = plan.get("counts") or {}
    print(f"counts: {counts or '—'}")
    if plan.get("pin_drift"):
        print("WARNING: server reports dst_roots pin drift")
    return pending


def _show_config(config) -> int:
    """`--show`：本地配置一览（零网络零写入）。token 只显有无，不落明文。"""
    section = getattr(config, "archive", None)
    print(f"server_url: {getattr(config, 'server_url', '?')}")
    if not isinstance(section, dict) or not section:
        print("client.archive: <未配置>（归档关闭）")
        return 0
    print(f"enabled: {bool(section.get('enabled'))}（自动壳门控；手动 CLI 不受限）")
    print(f"interval_minutes: {section.get('interval_minutes', DEFAULT_INTERVAL_MINUTES)}")
    print(f"api_token: {'已配置' if section.get('api_token') else '<空——API 面不存在>'}")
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
            flat = " flatten" if m.flatten else ""
            print(f"  {m.src}  →  {m.dst}{flat}")
        if manifest["exclude"]:
            print(f"  exclude: {', '.join(manifest['exclude'])}")
    return 0


def cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="md-archive",
        description="vault 归档飞轮手动壳（永远 API 客户端；--offline 灾备）")
    parser.add_argument("-c", "--config", default="config.yaml")
    parser.add_argument("--target", metavar="NAME",
                        help="manifest.name；缺省 = cwd 归属自动选定")
    parser.add_argument("--server", metavar="URL",
                        help="缺省 = config 的 client.server_url")
    parser.add_argument("--offline", action="store_true",
                        help="灾备：本地完整判定链 + 直写 vault（豁免仅记账/快照/归因）")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--stale", action="store_true",
                        help="打印 /plan 分类表（人机同源）")
    parser.add_argument("--all", action="store_true",
                        help="plan → 确认 → apply（--yes 跳确认）")
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--show", action="store_true",
                        help="打印归档配置（repos/manifest 映射/门控状态），零网络零写入")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")

    try:
        config = load_client_config(args.config)
    except Exception as e:
        print(f"md-archive: config error: {e}", file=sys.stderr)
        return EXIT_ERROR

    if args.show:
        return _show_config(config)

    # 门控独立（r4-P1-3）：enabled 只关自动壳；手动 CLI 绕过。
    settings = archive_settings(config, honor_enabled=False)
    if settings is None or not settings.repos:
        print("md-archive: no client.archive.repos configured", file=sys.stderr)
        return EXIT_ERROR
    if args.server:
        settings.server_url = args.server.rstrip("/")

    targets = validate_targets(settings)
    if not targets:
        print("md-archive: no valid archive targets on this machine", file=sys.stderr)
        return EXIT_ERROR

    if args.target:
        matches = [t for t in targets if t.name == args.target]
    else:
        cwd = Path.cwd().resolve()
        matches = [t for t in targets
                   if cwd == t.repo_path.resolve() or t.repo_path.resolve() in cwd.parents]
    if len(matches) != 1:
        print(f"md-archive: target not uniquely selectable "
              f"(have {[t.name for t in targets]})", file=sys.stderr)
        return EXIT_ERROR
    target = matches[0]

    try:
        items = collect_items(target.repo_path, target.manifest)
    except ArchiveError as e:
        print(f"md-archive: {e}", file=sys.stderr)
        return EXIT_ERROR

    if git_dirty(target.repo_path):
        print(f"warning: working tree of {target.repo_path} is dirty", file=sys.stderr)

    observe_only = args.stale or args.dry_run or not args.all

    # ── --offline 灾备 ────────────────────────────────────────────────────
    if args.offline:
        vault_dir = config.vault_dir
        rows = offline_plan(target, items, vault_dir)
        pending = 0
        for r in rows:
            if r["verdict"] != "uptodate":
                pending += 1
                print(f"  {r['verdict']:16s} {r['dst']}")
        print(f"counts: offline, {pending} pending of {len(rows)}")
        if pending == 0:
            return EXIT_OK
        if observe_only:
            return EXIT_PENDING
        if not args.yes:
            try:
                answer = input(f"apply {pending} items to vault (offline)? [y/N] ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in ("y", "yes"):
                print("declined — pending items not executed")
                return EXIT_PENDING
        failures = offline_apply(target, items, vault_dir, rows,
                                 git_rev(target.repo_path))
        return EXIT_OK if failures == 0 else EXIT_ERROR

    # ── 在线：永远 API 客户端；服务器不可达 = 硬失败 ──────────────────────
    try:
        with httpx.Client(timeout=PLAN_TIMEOUT,
                          headers={"X-Archive-Token": settings.api_token}) as http:
            plan = online_plan(http, settings, target, items)
            pending = _print_table(plan)
            if pending == 0:
                return EXIT_OK
            if observe_only:
                return EXIT_PENDING
            if not args.yes:
                try:
                    answer = input(f"apply {pending} items? [y/N] ")
                except EOFError:
                    answer = ""
                if answer.strip().lower() not in ("y", "yes"):
                    print("declined — pending items not executed")
                    return EXIT_PENDING
            verdicts = {v.get("dst"): v.get("verdict") for v in plan.get("verdicts", [])}
            failures, _ = online_apply(http, settings, target, items, verdicts)
    except (httpx.HTTPError, OSError) as e:
        print(f"md-archive: server error: {e}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK if failures == 0 else EXIT_ERROR


def main() -> None:  # pragma: no cover — console-script shim
    sys.exit(cli_main())
