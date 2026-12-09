"""list_files tool."""
from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from ...vault.fs.vault_ops import EXCLUDED_INDEX_DIRS, is_hidden_content
from .tool import Tool, ToolContext


def _index_excluded(f: Path, vault: Path) -> bool:
    """Hidden from listing: the vault top-level index/ system dir
    (memory-runtime v1) plus any dot-prefixed segment at any depth
    (segment-level dot-prefix rule, see is_hidden_content)."""
    try:
        rel = f.relative_to(vault)
    except ValueError:
        return False
    if is_hidden_content(rel.parts):
        return True
    return len(rel.parts) > 1 and rel.parts[0].lower() in EXCLUDED_INDEX_DIRS


def _dir_in_excluded_zone(dir: str) -> bool:
    """True when the requested listing dir's FIRST segment lands in an
    excluded machine zone: EXCLUDED_INDEX_DIRS (lower-normalized, same
    vocabulary as _index_excluded) or a dot-prefixed first segment
    (is_hidden_content's first-segment projection). First-segment only —
    deeper same-named dirs are user content (the write-gate red line
    applies to the echo face too: ``notes/index`` / ``notes/.drafts``
    keep the plain empty hint)."""
    parts = [p for p in dir.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts:
        return False
    first = parts[0]
    return first.lower() in EXCLUDED_INDEX_DIRS or is_hidden_content((first,))


def _resolve_dir_case_insensitive(vault: Path, rel: str) -> Path:
    """Resolve ``rel`` against the vault, matching each path component
    case-insensitively against the directory entries actually on disk.

    The on-disk case is authoritative: querying ``index``, ``INDEX`` or
    ``Index`` all resolve to the same directory (bug e774d7a0 — on
    case-sensitive volumes the plain ``vault / rel`` join silently
    misses a directory whose on-disk case differs, and ``rglob`` then
    yields zero files without any error).

    Falls back to the historical plain ``vault / rel`` join when the path
    cannot be resolved (missing component, absolute path, or ``..``),
    preserving prior behavior for those inputs.
    """
    if not rel:
        return vault
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        return vault / rel
    current = vault
    for part in p.parts:
        if part in (".", ""):
            continue
        try:
            names = sorted((e.name for e in current.iterdir()), key=str.lower)
        except (OSError, ValueError):
            return vault / rel
        name = next((n for n in names if n == part), None)
        if name is None:
            name = next((n for n in names if n.lower() == part.lower()), None)
        if name is None or not (current / name).is_dir():
            return vault / rel
        current = current / name
    return current


class ListFilesArgs(BaseModel):
    """List all .md files in the vault. Returns relative paths only (no size or date metadata)."""
    dir: str = Field(default="", description="Subdirectory path, defaults to root")
    max_results: int = Field(
        default=500,
        description="Cap on returned files (sorted order); non-positive = no cap. "
                    "A truncation note is appended when the cap bites.")
    max_depth: int | None = Field(
        default=None,
        description="Limit recursion depth relative to dir, counted in path "
                    "components below it (1 = files directly in dir, 2 = one "
                    "subdirectory deep); None = unlimited.")


class ListFilesTool(Tool):
    name = "list_files"
    args_model = ListFilesArgs

    @staticmethod
    def list_empty(dir: str) -> str:
        if dir:
            return f'No markdown files in "{dir}". Tip: use list_files with dir="" to list from vault root.'
        return "No markdown files found in the vault."

    @staticmethod
    def list_empty_excluded(dir: str) -> str:
        """Empty-result echo for a dir whose first segment lands in an
        excluded machine zone (2026-12-03 待办缺口 2): the zone is excluded
        from the index/listing surfaces BY DESIGN, so the empty result must
        not be read as "the directory is empty" (the sentinel misread two
        rounds on exactly this shape). The plain tip is withheld — root
        listing excludes the zone too."""
        return (f'"{dir}" is in an excluded machine zone (runtime-generated '
                f'area): index/ and dot-prefixed top-level dirs are kept out '
                f'of the index and listing surfaces by design, and their '
                f'content is not visible through this tool. An empty result '
                f'here does NOT mean the directory is empty — read a known '
                f'path with read_doc, or list the user-visible vault with '
                f'list_files dir="".')

    def _execute(self, args, ctx: ToolContext) -> str:
        from ...core.privacy import is_privacy

        base = _resolve_dir_case_insensitive(ctx.vault_dir, args.dir)
        files = [
            f.relative_to(ctx.vault_dir).as_posix()
            for f in base.rglob("*.md")
            if ".sync" not in f.parts and ".trash" not in f.parts
            and ".obsidian" not in f.parts and not _index_excluded(f, ctx.vault_dir)
            and (args.max_depth is None
                 or len(f.relative_to(base).parts) <= args.max_depth)
        ]
        # 隐私读边界（spec 2026-11-18 §2.3）：磁盘扫描循环过滤首段命中；
        # 空名单原样返回（字节等价）。
        privacy_dirs = ctx.privacy.dirs if ctx.privacy is not None else ()
        if privacy_dirs:
            files = [p for p in files if not is_privacy(privacy_dirs, p)]
        ordered = sorted(files)
        total = len(ordered)
        if args.max_results > 0 and total > args.max_results:
            ordered = ordered[:args.max_results]
        ctx.last_meta = {"count": total}
        if not ordered:
            # 机器区回显（2026-12-03 待办缺口 2）：请求 dir 首段落在排除区
            # （index/ 或点前缀顶层目录）时，裸空 + 「dir="" 重试」tip 是误导
            # （该区按设计排除，空 ≠ 无内容）——改回显排除声明；普通空目录
            # 保留原 tip。
            if _dir_in_excluded_zone(args.dir):
                return self.list_empty_excluded(args.dir)
            return self.list_empty(args.dir)
        out = "\n".join(ordered)
        if len(ordered) < total:
            out += f"\n... (truncated: showing {len(ordered)} of {total} files)"
        return out
