"""``md-archive init`` 的纯逻辑（spec 2026-12-05 §3 / plan Task 2）。

CLI I/O（菜单/预览/确认）在 ``client/archive_cli.py::_run_init``；本模块只放
纯函数：扫描启发式 / manifest 生成 / ``archive.repos`` 注册追加器 / 原子 YAML
写。零网络、零真实 home（测试走 ``MD_REPO_HOME`` 缝）。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

#: 垃圾目录（封闭常量，spec §3.2:103 逐字）——一律不作映射候选、探测时跳过；
#: 外加：点开头条目（.foo）一律跳过；不跟随符号链接（防环）。
JUNK_DIRS = frozenset({
    ".git", "node_modules", "dist", "build", "cache", ".venv", "venv",
    "__pycache__", ".pytest_cache", "vendor", "target", "site-packages",
    "coverage", "htmlcov", ".idea", ".vscode", ".sync", ".trash",
    ".obsidian", ".github", ".circleci",
})

#: 常用文档目录名（封闭常量，spec §3.2:104 逐字）——方式 2 匹配 + 方式 1
#: 优先排序。
COMMON_DOC_DIRS = frozenset({
    "docs", "doc", "documentation", "wiki", "guide", "guides",
    "manual", "manuals", "手册", "文档", "说明",
})

#: dst 分区惯例（P2-j：``1-项目/`` 是本 vault 惯例，分区不同请手改）。
_DST_PARTITION = "1-项目"

#: 缺节引导的可粘贴 YAML 块（P2-k 内容定死：含 api_token 占位与 enabled 关）。
MISSING_REPOS_GUIDE = (
    "archive:\n"
    "  enabled: false\n"
    "  interval_minutes: 15\n"
    '  api_token: ""\n'
    "  repos: []\n"
)

#: 旧外壳拒绝提示（P2-6：追加器只认扁平 archive.repos）。
_LEGACY_SHELL_HINT = ("旧 client: 外壳配置——init 只认扁平 client.yaml；"
                      "请先迁移（把 client: 节内键移到顶层，"
                      "参照 ~/.config/md-repo/client.yaml）")


class InitError(Exception):
    """init 守卫/追加器失败（调用方转 exit 3；原文件零改动）。"""


# ── 路径归一（幂等比较） ──────────────────────────────────────────────────


def _norm_path(p: str | Path) -> str:
    """幂等归一（P1-4b）：``expanduser`` + ``resolve``；Windows 再叠
    ``os.path.normcase``（大小写不敏感）。``D:/x``、``D:\\x``、``~/x``
    归一为同一条——字面串比会把同一路径当多条 → validate_targets 对重名
    全拒 → 归档静默死。"""
    return os.path.normcase(str(Path(p).expanduser().resolve()))


# ── 扫描启发式（方式 1/2） ────────────────────────────────────────────────


def _subtree_has_markdown(d: Path) -> bool:
    """子树递归探测 ≥1 个 ``.md``（``os.walk`` followlinks=False、跳
    JUNK_DIRS + 点开头条目、不跟随符号链接——防环）。"""
    for dirpath, dirnames, filenames in os.walk(d, followlinks=False):
        dirnames[:] = [n for n in dirnames
                       if n not in JUNK_DIRS and not n.startswith(".")
                       and not (Path(dirpath) / n).is_symlink()]
        for fn in filenames:
            if fn.lower().endswith(".md"):
                return True
    return False


def _top_level_dirs(repo: Path) -> list[Path]:
    """顶层一层目录条目（候选面）：跳点开头条目/JUNK_DIRS/符号链接
    （不跟随，防环）与非目录。按名排序保证确定性。"""
    out = []
    for entry in sorted(repo.iterdir()):
        if entry.name.startswith(".") or entry.name in JUNK_DIRS:
            continue
        if entry.is_symlink() or not entry.is_dir():
            continue
        out.append(entry)
    return out


def _mapping(src_name: str, name: str) -> dict:
    """一条映射：src=顶层目录名，dst=``1-项目/<name>/<srcdir>``（posix）。"""
    return {"src": src_name, "dst": f"{_DST_PARTITION}/{name}/{src_name}"}


def scan_auto(repo: Path, name: str | None = None) -> list[dict]:
    """方式 1（D10/P1-6）：只看顶层一层目录作映射候选；候选的子树含 ≥1 个
    ``.md``（递归探测）即入选；docs 类名（COMMON_DOC_DIRS）优先排序；嵌套
    目录不另成映射（杜绝双份入库）。每项 ``{"src", "dst"}``（posix）。"""
    name = name or repo.name
    qualifying = [d for d in _top_level_dirs(repo) if _subtree_has_markdown(d)]
    qualifying.sort(key=lambda d: (0 if d.name.lower() in COMMON_DOC_DIRS else 1,
                                   d.name.lower()))
    return [_mapping(d.name, name) for d in qualifying]


def scan_common(repo: Path, name: str | None = None) -> list[dict]:
    """方式 2：仅按 COMMON_DOC_DIRS 封闭清单匹配顶层目录，存在哪些提议哪些；
    不探测内容（快而干净）。"""
    name = name or repo.name
    return [_mapping(d.name, name) for d in _top_level_dirs(repo)
            if d.name.lower() in COMMON_DOC_DIRS]


# ── manifest 生成（方式 3 / 组装） ────────────────────────────────────────


def build_manifest(name: str, mappings: list[dict]) -> dict:
    """``{name, mappings, exclude: []}``；src/dst 已 posix（扫描侧保证）。
    发射走 ``yaml.safe_dump``（歧义标量自动引号——basename ``2.0``/``on``/
    ``yes`` 裸写会被解析成 float/bool → _manifest_error 拒整个 manifest）。"""
    return {"name": name, "mappings": list(mappings), "exclude": []}


def skeleton_manifest(name: str) -> dict:
    """方式 3：骨架——name + 一条示例映射 ``docs → 1-项目/<name>/docs``
    + ``exclude: []``（用户自己填）。"""
    return build_manifest(name, [_mapping("docs", name)])


# ── 注册追加器（client.yaml 扁平 archive.repos） ──────────────────────────

_ARCHIVE_LINE = re.compile(r"^archive:\s*(#.*)?$")
#: ``repos:`` 行——rest 捕获冒号后全部（含 flow 形态 ``['a','b']``/``[]``），
#: flow 非空形态也须被找到并尝试追加（输出再验负责拦坏，r2-P1-2）。
_REPOS_LINE = re.compile(r"^(\s*)repos:(.*)$")
_FLOW_EMPTY = re.compile(r"^\s*\[\s*\]\s*(#.*)?$")
_ITEM_LINE = re.compile(r"^(\s*)-(\s|$)")


def _find_repos_line(lines: list[str]) -> tuple[int, int, str] | None:
    """定位零列 ``archive:`` 节下的 ``repos:`` 行 → (行号, 缩进, 冒号后余部)。

    扁平 client.yaml 的 ``archive:`` 在零列——旧注入器
    ``_inject_archive_config.py`` 的正则要求前置缩进（``^\\s+archive:``），
    在扁平文件上恒 miss → 会再插一个带缩进的 archive: 块 → YAML 炸
    （spec §3.5:135），故新写本追加器。"""
    archive_idx = None
    for i, line in enumerate(lines):
        if _ARCHIVE_LINE.match(line):
            archive_idx = i
            break
    if archive_idx is None:
        return None
    for j in range(archive_idx + 1, len(lines)):
        line = lines[j]
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            break  # archive 节结束
        m = _REPOS_LINE.match(line)
        if m:
            return j, len(m.group(1)), m.group(2)
    return None


def _last_item_under(lines: list[str], start: int,
                     repos_indent: int) -> tuple[int, int] | None:
    """``repos:`` 下最后一个已有项行 → (行号, 缩进)。扫到缩进 ≤ repos_indent
    的非空行为止（列表结束）；注释/空行不改变锚点。"""
    last = None
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= repos_indent:
            break
        if _ITEM_LINE.match(line):
            last = (i, indent)
    return last


def _atomic_write_yaml(path: Path, text: str) -> None:
    """tmp + ``os.replace`` 原子写（P1-4c）；replace 前对完整文本再过一次
    ``yaml.safe_load``（输出再验，r2-P1-2）——解析失败 → 丢弃 tmp、raise、
    原文件零改动。防「原子地装上坏 YAML」（如 flow-style repos 追加块式项）。
    供 ``register_repo`` 与 Task 3 注入器复用。"""
    path = Path(path)
    try:
        yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise InitError(f"输出再验失败（原文件未改动）：{e}") from e
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def register_repo(config_path: Path, repo: Path) -> None:
    """把 repo 追加进扁平 client.yaml 的 ``archive.repos``（P1-4a：新追加器，
    不复用旧注入器正则）。

    幂等归一（P1-4b）/ 保注释只增（P2-h 空列表插首项）/ 原子写 + 输出再验
    （P1-4c/r2-P1-2）/ 缺节引导（P2-k）/ 旧外壳拒绝（P2-6）。失败 raise
    InitError——调用方转 exit 3，原文件零改动。已在册 → 静默跳过（零写入）。
    """
    config_path = Path(config_path)
    if not config_path.is_file():
        raise InitError(f"配置不存在：{config_path}")
    text = config_path.read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise InitError(f"配置解析失败，拒绝追加（原文件未改动）：{e}") from e
    if not isinstance(data, dict):
        raise InitError(f"配置不是 mapping，拒绝追加：{config_path}")
    if isinstance(data.get("client"), dict):
        raise InitError(_LEGACY_SHELL_HINT)
    archive = data.get("archive")
    if not isinstance(archive, dict) or "repos" not in archive:
        raise InitError("缺 archive.repos 节——init 只往现有清单追加。"
                        "请先在 client.yaml 添加（可直接粘贴）：\n"
                        + MISSING_REPOS_GUIDE)
    repos = archive.get("repos")
    if repos is not None and not isinstance(repos, list):
        raise InitError(f"archive.repos 必须是列表（当前 "
                        f"{type(repos).__name__}），拒绝追加")

    target = Path(repo).expanduser().resolve()
    target_norm = os.path.normcase(str(target))
    for existing in (repos or []):
        if _norm_path(existing) == target_norm:
            return  # 幂等：已在册，跳过（零写入）

    lines = text.splitlines()
    trailing_nl = text.endswith("\n")
    found = _find_repos_line(lines)
    if found is None:
        # safe_load 见过 repos 键但文本定位失败（畸形排版）——同样引导。
        raise InitError("缺 archive.repos 节（文本定位失败）——init 只往现有"
                        "清单追加。请先在 client.yaml 添加（可直接粘贴）：\n"
                        + MISSING_REPOS_GUIDE)
    repos_idx, repos_indent, rest = found

    flow_empty = _FLOW_EMPTY.match(rest)
    if flow_empty:
        # `repos: []` → 行改写为 `repos:`（保留尾注释），项插其后作首项。
        comment = flow_empty.group(1) or ""
        lines[repos_idx] = (" " * repos_indent + "repos:"
                            + (("  " + comment) if comment else ""))
        insert_at = repos_idx + 1
        item_indent = repos_indent + 2
    else:
        last = _last_item_under(lines, repos_idx, repos_indent)
        if last is None:
            # P2-h：空列表无「尾」可追——插在 repos: 行之后作首项。
            insert_at = repos_idx + 1
            item_indent = repos_indent + 2
        else:
            insert_at = last[0] + 1
            item_indent = last[1]  # 新项缩进取自最后一个已有项
    lines.insert(insert_at, " " * item_indent + "- " + target.as_posix())

    new_text = "\n".join(lines) + ("\n" if trailing_nl else "")
    _atomic_write_yaml(config_path, new_text)
