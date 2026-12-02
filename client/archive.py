"""client-archiver: manifest-driven repo → vault archive mirror via server API (card ②).

法源: docs/superpowers/specs/2026-12-01-vault-archive-flywheel-design.md
§3.1 (client-archiver) / §3.3.1 (出入参契约) / §3.6 (manifest 格式).

设计公理（本模块强制）:
- **零 vault 读写**: 只读 repo 工作树 + 打 server ``/api/archive/*``。本模块
  绝不引用本地 vault 副本目录（tests/test_client_archive.py 静态钉：源码零
  副本目录属性字样 + 行为钉：vault 样本字节不变）。CLI 灾备直写路径
  （``--offline``）住在 client/archive_cli.py，不住这里。
- **try/isolate**: 归档任何异常都在本模块内吞掉并降级为日志，绝不影响 sync
  轮（client/main.py 以独立 daemon 线程挂载，sync lane 零感知）。
- **两步协议** (§3.3.1): /plan（只传 hashes）→ /apply（仅 verdict≠uptodate
  的项带全文，分批 ≤200）→ /heartbeat。uptodate 文件永不上传内容。
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import subprocess
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx
import yaml

LOG = logging.getLogger(__name__)

MANIFEST_NAME = "archive.manifest.yaml"
INTERVAL_MIN, INTERVAL_MAX = 5, 1440
DEFAULT_INTERVAL_MINUTES = 15
APPLY_BATCH_MAX = 200

# 归档专属每请求超时（[r5-P2-2]）：刻意不蹭 sync lane 的 60s，按归档载荷
# 自定值；/apply 按 items 分批（≤APPLY_BATCH_MAX）保证单请求远低于超时。
# **超时 ≠ 失败**：server 会照常写完当批（离环执行），client 下轮 replan
# 自动收敛——已写项回来 verdict=uptodate，幂等。
PLAN_TIMEOUT = 30.0
APPLY_TIMEOUT = 30.0
HEARTBEAT_TIMEOUT = 10.0

_VERDICTS = ("apply", "frontmatter_fill", "drifted", "tampered", "uptodate")
_OK_RESULTS = ("written", "skipped_uptodate")


def nfc(s: str) -> str:
    """Paths and text are NFC-normalized (D3′): macOS NFD / Windows NFC align."""
    return unicodedata.normalize("NFC", s)


# ── 归一化与哈希（D3′，独立纯函数；卡① 有对表钉） ──────────────────────


def normalize_text(raw: bytes) -> str:
    """归一化定义（D3′）：NFC + 行尾统一 LF + 去 BOM + 去行尾空白。"""
    text = raw.decode("utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return unicodedata.normalize("NFC", text)


def archive_sha(raw: bytes) -> str:
    """幂等键：归一化 UTF-8 字节的 sha256 前 12 位（小写 hex）。"""
    return hashlib.sha256(normalize_text(raw).encode("utf-8")).hexdigest()[:12]


# ── manifest（§3.6：映射与排除策略的唯一权威在仓库根） ──────────────────


class ArchiveError(Exception):
    """Hard planning error (flatten collision 等)——上报，不静默。"""


#: OS 垃圾文件硬编码跳过（不进 manifest exclude、不打 warning、不入库）。
_IGNORED_FILENAMES = {".ds_store", "thumbs.db", "desktop.ini"}


@dataclass
class Mapping:
    src: str
    dst: str
    flatten: bool = False


def load_manifest(repo_path: Path) -> dict | None:
    """读仓库根 archive.manifest.yaml。缺失/畸形 = 返回 None（该 repo 跳过+日志）。"""
    path = repo_path / MANIFEST_NAME
    if not path.is_file():
        LOG.info("archive: %s lacks %s — repo skipped", repo_path, MANIFEST_NAME)
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, UnicodeDecodeError) as e:
        LOG.warning("archive: malformed %s in %s (%s) — repo skipped",
                    MANIFEST_NAME, repo_path, e)
        return None
    err = _manifest_error(data)
    if err:
        LOG.warning("archive: malformed %s in %s (%s) — repo skipped",
                    MANIFEST_NAME, repo_path, err)
        return None
    return {
        "name": nfc(data["name"].strip()),
        "mappings": [
            Mapping(nfc(m["src"]), nfc(m["dst"]), bool(m.get("flatten")))
            for m in data["mappings"]
        ],
        "exclude": list(data.get("exclude") or []),
    }


def _manifest_error(data) -> str | None:
    if not isinstance(data, dict):
        return "not a mapping"
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        return "missing/blank 'name'"
    mappings = data.get("mappings")
    if not isinstance(mappings, list) or not mappings:
        return "missing/empty 'mappings'"
    for m in mappings:
        if (not isinstance(m, dict) or not isinstance(m.get("src"), str)
                or not isinstance(m.get("dst"), str)):
            return "mapping entries need string src/dst"
    exclude = data.get("exclude")
    if exclude is not None and (not isinstance(exclude, list)
                                or not all(isinstance(x, str) for x in exclude)):
        return "'exclude' must be a list of glob strings"
    return None


def dst_roots(manifest: dict) -> list[str]:
    """manifest 提炼的去重子树根集（§3.3.1：server 只收 dst_roots，不收 src）。"""
    return sorted({m.dst for m in manifest["mappings"]})


def _glob_to_regex(pattern: str) -> str:
    """Portable glob → regex over '/'-separated posix paths (stdlib glob.translate
    is 3.13+): '**/' spans zero or more segments, '*'/'?' never cross '/'."""
    regex, i, n = "", 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 2] == "**":
                if pattern[i + 2:i + 3] == "/":
                    regex += "(?:.*/)?"
                    i += 3
                else:
                    regex += ".*"
                    i += 2
            else:
                regex += "[^/]*"
                i += 1
        elif c == "?":
            regex += "[^/]"
            i += 1
        else:
            regex += re.escape(c)
            i += 1
    return regex


def _excluded(repo_rel: str, patterns: list[str]) -> bool:
    for pat in patterns:
        if re.fullmatch(_glob_to_regex(pat.rstrip("/")), repo_rel):
            return True
    return False


def collect_items(repo_path: Path, manifest: dict) -> list["Item"]:
    """扫 mappings 各 src 组清单 [{src, dst, sha}]（纯本地，零网络）。

    flatten 展平碰撞 = 硬错误（ArchiveError 上报）；exclude glob 过滤；
    非 UTF-8 文件跳过 + 日志（无法参与归一化判定链）。
    """
    exclude = manifest["exclude"]
    items: list[Item] = []
    seen: dict[str, str] = {}
    for m in manifest["mappings"]:
        src_abs = repo_path / m.src
        if src_abs.is_file():
            files = [(f, f.relative_to(src_abs)) for f in [src_abs]]
        elif src_abs.is_dir():
            files = [(f, f.relative_to(src_abs))
                     for f in sorted(src_abs.rglob("*")) if f.is_file()]
        else:
            LOG.warning("archive: src '%s' missing in %s — mapping skipped",
                        m.src, repo_path)
            continue
        for f, rel in files:
            if f.name.lower() in _IGNORED_FILENAMES:
                continue
            repo_rel = f.relative_to(repo_path).as_posix()
            if exclude and _excluded(repo_rel, exclude):
                continue
            if src_abs.is_file():
                dst = m.dst
            elif m.flatten:
                dst = f"{m.dst}/{f.name}"
            else:
                dst = f"{m.dst}/{rel.as_posix()}"
            if dst in seen:
                raise ArchiveError(
                    f"dst collision '{dst}': '{seen[dst]}' vs '{repo_rel}'")
            seen[dst] = repo_rel
            try:
                raw = f.read_bytes()
            except OSError as e:
                LOG.warning("archive: unreadable %s (%s) — skipped", repo_rel, e)
                continue
            try:
                sha = archive_sha(raw)
            except UnicodeDecodeError:
                LOG.warning("archive: non-UTF-8 file %s — skipped", repo_rel)
                continue
            items.append(Item(src=f, dst=dst, sha=sha))
    return items


@dataclass
class Item:
    src: Path
    dst: str
    sha: str


def git_rev(repo_path: Path) -> str:
    """`git rev-parse HEAD`；失败/非 git/非法形 = 'unknown'（§3.3.1 缺省）。"""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo_path,
            capture_output=True, text=True, timeout=10)
        rev = proc.stdout.strip()
        if proc.returncode == 0 and re.fullmatch(r"[0-9a-f]{7,40}", rev):
            return rev
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def git_dirty(repo_path: Path) -> bool | None:
    """脏树探测（CLI warn 用）；非 git 目录 = None。"""
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"], cwd=repo_path,
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(proc.stdout.strip())


# ── 两步协议（§3.3.1 逐字） ─────────────────────────────────────────────


@dataclass
class ArchiveSettings:
    server_url: str
    api_token: str
    interval_minutes: int
    repos: list[Path]


@dataclass
class Target:
    name: str
    repo_path: Path
    manifest: dict


def _batch_id() -> str:
    """client 生成的归因/对账键（ledger batch_id），形如 20261201T0930-a1b2。"""
    return datetime.now().strftime("%Y%m%dT%H%M-") + secrets.token_hex(2)


def run_repo_cycle(http: httpx.Client, settings: ArchiveSettings, target: Target) -> dict:
    """单仓库一轮：/plan → /apply（仅非 uptodate，分批 ≤200）→ /heartbeat。"""
    base = settings.server_url
    items = collect_items(target.repo_path, target.manifest)
    rev = git_rev(target.repo_path)

    plan_resp = http.post(
        f"{base}/api/archive/plan", timeout=PLAN_TIMEOUT,
        json={
            "target": target.name,
            "git_rev": rev,
            "dst_roots": dst_roots(target.manifest),
            "hashes": [{"dst": i.dst, "sha": i.sha} for i in items],
        })
    plan_resp.raise_for_status()
    plan = plan_resp.json()
    verdicts = {v.get("dst"): v.get("verdict") for v in plan.get("verdicts", [])}
    if plan.get("pin_drift"):
        LOG.warning("archive[%s]: server reports dst_roots pin drift", target.name)

    pending: list[Item] = []
    for i in items:
        v = verdicts.get(i.dst)
        if v is None:
            LOG.warning("archive[%s]: no verdict for %s — deferred to next replan",
                        target.name, i.dst)
        elif v != "uptodate":
            pending.append(i)

    batch_id = _batch_id()
    results: list[dict] = []
    ok = True
    for start in range(0, len(pending), APPLY_BATCH_MAX):
        batch = pending[start:start + APPLY_BATCH_MAX]
        payload_items = []
        for i in batch:
            try:
                content = i.src.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as e:
                LOG.warning("archive[%s]: cannot read %s (%s) — item dropped",
                            target.name, i.src, e)
                ok = False
                continue
            payload_items.append({"dst": i.dst, "content": content, "sha": i.sha})
        if not payload_items:
            continue
        resp = http.post(
            f"{base}/api/archive/apply", timeout=APPLY_TIMEOUT,
            json={"target": target.name, "git_rev": rev,
                  "batch_id": batch_id, "items": payload_items})
        resp.raise_for_status()
        body = resp.json()
        results.extend(body.get("results", []))
        if body.get("overwritten_vault_edits"):
            LOG.info("archive[%s]: batch %s overwrote %d vault-side edits",
                     target.name, batch_id, body["overwritten_vault_edits"])

    for r in results:
        status = r.get("status")
        if status not in _OK_RESULTS:
            ok = False
            LOG.warning("archive[%s]: %s → %s %s",
                        target.name, r.get("dst"), status, r.get("detail", ""))

    hb = http.post(
        f"{base}/api/archive/heartbeat", timeout=HEARTBEAT_TIMEOUT,
        json={"target": target.name, "batch_id": batch_id, "ok": ok})
    hb.raise_for_status()
    LOG.info("archive[%s]: %d hashed, %d applied, ok=%s",
             target.name, len(items), len(pending), ok)
    return {"target": target.name, "hashed": len(items),
            "applied": len(pending), "ok": ok, "results": results}


def run_archive_cycle(settings: ArchiveSettings, targets: list[Target]) -> None:
    """一轮全仓库归档。**每仓库 try/isolate**：单仓失败只日志，不传染他仓，
    更绝不触及 sync 轮。"""
    with httpx.Client(timeout=PLAN_TIMEOUT,
                      headers={"X-Archive-Token": settings.api_token}) as http:
        for t in targets:
            try:
                run_repo_cycle(http, settings, t)
            except ArchiveError as e:
                LOG.warning("archive[%s]: planning error — %s", t.name, e)
            except (httpx.HTTPError, OSError) as e:
                LOG.warning("archive[%s]: cycle failed (%s) — next cycle retries",
                            t.name, e)


def run_archive_loop(settings: ArchiveSettings, *, sleep=time.sleep,
                     max_cycles: int | None = None) -> None:
    """独立 interval 节拍主循环（daemon 线程宿主）。任何异常都被吞掉降级为
    日志——归档永不拖垮 sync 轮（try/isolate 行为钉的对象）。"""
    interval = settings.interval_minutes * 60
    targets = validate_targets(settings)
    if not targets:
        LOG.info("archive: no valid targets on this machine — loop exits idle")
        return
    cycles = 0
    while True:
        try:
            run_archive_cycle(settings, targets)
        except Exception as e:  # noqa: BLE001 — 隔离兜底：绝不让异常逃逸出归档步
            LOG.warning("archive: unexpected cycle error (%s) — continuing", e)
        cycles += 1
        sleep(interval)
        if max_cycles is not None and cycles >= max_cycles:
            return


# ── 配置装配与启动期校验（§3.1） ─────────────────────────────────────────


def archive_settings(config, *, honor_enabled: bool = True) -> ArchiveSettings | None:
    """从 ClientConfig 的 client.archive 节装配归档设置。

    无 archive 段 / enabled=false（自动壳门控；CLI 手动壳传
    honor_enabled=False 绕过——门控独立，r4-P1-3）→ None（零动作）。
    interval 越界 → None + 日志（不崩 client）。
    """
    section = getattr(config, "archive", None)
    if not isinstance(section, dict) or not section:
        return None
    if honor_enabled and not section.get("enabled"):
        return None
    raw_interval = section.get("interval_minutes", DEFAULT_INTERVAL_MINUTES)
    try:
        interval = int(raw_interval)
    except (TypeError, ValueError):
        interval = -1
    if not INTERVAL_MIN <= interval <= INTERVAL_MAX:
        LOG.warning("archive: interval_minutes=%r outside [%d, %d] — archiving disabled",
                    raw_interval, INTERVAL_MIN, INTERVAL_MAX)
        return None
    repos_raw = section.get("repos")
    if not isinstance(repos_raw, list):
        repos_raw = []
    repos = [Path(os.path.expanduser(str(r))) for r in repos_raw]
    return ArchiveSettings(
        server_url=config.server_url,
        api_token=str(section.get("api_token") or ""),
        interval_minutes=interval,
        repos=repos,
    )


def validate_targets(settings: ArchiveSettings) -> list[Target]:
    """启动期校验（本机可见面）：manifest 存在且可解析、本机多仓库 name 唯一。

    非法 target 跳过并日志（不崩 client）。dst 跨仓库重叠的全局执法在 server
    （client 启动期只有单机视野，§3.6）。
    """
    loaded: list[tuple[Path, dict]] = []
    for repo in settings.repos:
        manifest = load_manifest(repo)
        if manifest is not None:
            loaded.append((repo, manifest))
    counts: dict[str, int] = {}
    for _, m in loaded:
        counts[m["name"]] = counts.get(m["name"], 0) + 1
    targets: list[Target] = []
    for repo, m in loaded:
        if counts[m["name"]] > 1:
            LOG.warning("archive: duplicate manifest name '%s' among local repos — %s rejected",
                        m["name"], repo)
            continue
        targets.append(Target(name=m["name"], repo_path=repo, manifest=m))
    return targets
