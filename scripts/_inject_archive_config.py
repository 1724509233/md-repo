"""Archive 配置注入器（install.ps1 / install.sh 共用）。

文本插入式写入——保留 config.yaml / client.yaml 的注释与既有结构，绝不整文件重写。
只增不改：检测到已有配置即跳过，不覆盖已有 token。

角色分家（spec 2026-12-05 §6.1.B）：
- role=server：注入 config.yaml 的 ``server:`` 块下（原行为不变）。
- role=client：注入机器级 ``~/.config/md-repo/client.yaml``（扁平、无 client:
  外壳）。缺省 --config 时路径取 ``_machine_config_dir()``；复用 Task 2 的
  **写入机制**（``_atomic_write_yaml`` 原子写 + 输出再验 / ``register_repo``
  归一追加），定位逻辑另写：① ``archive:`` 节缺失 → 创建（激活态）；
  ② ``api_token`` 标量写入（已存在非空则跳过）；③ ``repos`` 追加（复用
  ``register_repo`` 的归一 + 原子 + 输出再验）。

用法：
  python scripts/_inject_archive_config.py --config config.yaml --role server [--token TOKEN]
  python scripts/_inject_archive_config.py --role client --token TOKEN [--repos PATH]

输出约定（installer 解析）：
  INJECTED:<描述>   成功注入
  SKIP:<描述>       已存在，未改动
  TOKEN:<token>     server 角色注入/复用时打印，供 installer 展示给用户复制到客户端
  ERROR:<消息>      失败（stderr）

退出码：0 = 注入成功或已存在跳过；1 = 错误。
"""
from __future__ import annotations

import argparse
import re
import secrets
import sys
from pathlib import Path

# scripts/ 不是包——直接运行时 sys.path[0] 是本目录；补仓库根才能 import
# client.config / client.archive_init（installer 从仓库根调用本脚本）。
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import yaml  # noqa: E402

from client.archive_init import (  # noqa: E402
    InitError,
    _atomic_write_yaml,
    _norm_path,
    register_repo,
)
from client.config import _machine_config_dir  # noqa: E402

# 顶层键判定：行首字母/下划线（注释 #、空行、缩进行都算父块内部）
_TOP_KEY = re.compile(r"^[A-Za-z_]")
_ARCHIVE_KEY = re.compile(r"^\s+archive:")
#: 扁平 client.yaml 的零列 ``archive:`` 节（Task 2 同款判定）。
_CLIENT_ARCHIVE_LINE = re.compile(r"^archive:\s*(#.*)?$")
#: ``api_token:`` 标量行——g1=前导+键名，g2=值（不含尾注释），g3=尾注释。
_TOKEN_LINE = re.compile(r"^(\s*api_token:\s*)(.*?)(\s+#.*)?$")


def find_block(lines: list[str], parent: str) -> tuple[int, int] | None:
    """返回 (父块行索引, 块结束索引[不含])。块结束 = 下一个顶层键或 EOF。"""
    pat = re.compile(rf"^{parent}:")
    start = next((i for i, ln in enumerate(lines) if pat.match(ln)), None)
    if start is None:
        return None
    end = start + 1
    while end < len(lines) and not _TOP_KEY.match(lines[end]):
        end += 1
    return start, end


def extract_token(lines: list[str], start: int, end: int) -> str | None:
    """在父块内定位 archive: 节下的 api_token 值（跳过时回显用）。"""
    in_archive = False
    for j in range(start + 1, end):
        ln = lines[j]
        if _ARCHIVE_KEY.match(ln):
            in_archive = True
            continue
        if in_archive:
            m = re.match(r"^\s+api_token:\s*(.+?)\s*$", ln)
            if m:
                return m.group(1).strip().strip("\"'")
            # archive 节结束（回到父块的二级键）
            if re.match(r"^\s{2}[A-Za-z_]", ln) and not re.match(r"^\s{4}", ln):
                break
    return None


def has_archive(lines: list[str], start: int, end: int) -> bool:
    return any(_ARCHIVE_KEY.match(lines[j]) for j in range(start + 1, end))


# ── server 角色（原行为，逐字保留） ───────────────────────────────────────


def _inject_server(cfg: Path, token: str | None) -> int:
    if not cfg.exists():
        print(f"ERROR:config not found: {cfg}", file=sys.stderr)
        return 1

    lines = cfg.read_text(encoding="utf-8").splitlines()
    found = find_block(lines, "server")
    if found is None:
        print(f"ERROR:no top-level 'server:' block in {cfg}", file=sys.stderr)
        return 1
    start, end = found

    # 已存在 → 跳过（回显现有 token 供复制）
    if has_archive(lines, start, end):
        print("SKIP:server.archive already present — not overwriting")
        tok = extract_token(lines, start, end)
        if tok:
            print(f"TOKEN:{tok}")
        return 0

    token = token or secrets.token_hex(16)
    block = [
        "  # 归档飞轮 API 门（spec 2026-12-01 §3.3.1）：空 token = /api/archive/* 恒 404",
        "  archive:",
        f'    api_token: "{token}"',
    ]
    cfg.write_text("\n".join(lines[:end] + block + lines[end:]) + "\n", encoding="utf-8")
    print("INJECTED:server.archive.api_token")
    print(f"TOKEN:{token}")
    return 0


# ── client 角色（扁平 client.yaml；§6.1.B.4 定位逻辑另写） ────────────────


def _client_archive_bounds(lines: list[str]) -> tuple[int, int] | None:
    """定位零列 ``archive:`` 节 → (起始行, 结束行[不含])。

    结束 = 下一个零列非空行（含注释——保守，防误扫后续节）或 EOF。"""
    start = next((i for i, ln in enumerate(lines)
                  if _CLIENT_ARCHIVE_LINE.match(ln)), None)
    if start is None:
        return None
    end = start + 1
    while end < len(lines):
        ln = lines[end]
        if ln.strip() and not ln.startswith((" ", "\t")):
            break
        end += 1
    return start, end


def _child_indent(lines: list[str], start: int, end: int) -> int:
    """archive: 节内首个非注释子行的缩进（无则 2——模板惯例）。"""
    for i in range(start + 1, end):
        ln = lines[i]
        if ln.strip() and not ln.lstrip().startswith("#"):
            return len(ln) - len(ln.lstrip(" "))
    return 2


def _inject_client(cfg: Path, token: str, repos: str) -> int:
    if not cfg.exists():
        print(f"ERROR:config not found: {cfg}", file=sys.stderr)
        print("ERROR:client 角色配置 = 机器级 client.yaml——请先复制 "
              "client.yaml.example 到该位置并填写（或跑 install.ps1/install.sh "
              "-Role client 自动创建）", file=sys.stderr)
        return 1

    text = cfg.read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        print(f"ERROR:配置解析失败，拒绝注入（原文件未改动）：{e}", file=sys.stderr)
        return 1
    if not isinstance(data, dict):
        print(f"ERROR:配置不是 mapping，拒绝注入：{cfg}", file=sys.stderr)
        return 1
    if isinstance(data.get("client"), dict):
        print("ERROR:旧 client: 外壳配置——注入器只认扁平 client.yaml；"
              "请先迁移（把 client: 节内键移到顶层）", file=sys.stderr)
        return 1

    archive = data.get("archive")

    # ① archive: 节缺失 → 创建（激活态、非注释）——整块追加文件尾。
    if not isinstance(archive, dict):
        target = Path(repos).expanduser().resolve()
        block = [
            "# 归档飞轮（spec 2026-12-01 §3.1）：enabled 仅控自动壳；手动 CLI 不受影响",
            "archive:",
            "  enabled: false",
            "  interval_minutes: 15",
            f'  api_token: "{token}"',
            "  repos:",
            f"    - {target.as_posix()}",
        ]
        new_text = text.rstrip("\n") + "\n\n" + "\n".join(block) + "\n"
        try:
            _atomic_write_yaml(cfg, new_text)
        except InitError as e:
            print(f"ERROR:{e}", file=sys.stderr)
            return 1
        print(f"INJECTED:client.archive (token + repos={repos})")
        return 0

    lines = text.splitlines()
    bounds = _client_archive_bounds(lines)
    if bounds is None:
        # safe_load 见过 archive 键但文本定位失败（畸形排版）——引导手查。
        print("ERROR:archive: 节文本定位失败（畸形排版？）——请手查 client.yaml",
              file=sys.stderr)
        return 1
    start, end = bounds

    # ② api_token 标量写入（已存在非空则跳过，沿 :86-92 SKIP 语义）。
    token_written = False
    tok_idx = None
    for i in range(start + 1, end):
        if _TOKEN_LINE.match(lines[i]):
            tok_idx = i
            break
    existing = ""
    if tok_idx is not None:
        m = _TOKEN_LINE.match(lines[tok_idx])
        existing = m.group(2).strip().strip("\"'").strip()
    if existing:
        print("SKIP:client.archive.api_token already present — not overwriting")
    else:
        if tok_idx is not None:
            # 空占位（模板态）→ 原位写值，保留尾注释。
            m = _TOKEN_LINE.match(lines[tok_idx])
            lines[tok_idx] = m.group(1) + f'"{token}"' + (m.group(3) or "")
        else:
            # 键缺失 → 插入：优先 repos: 行前（保持引导顺序），否则 archive: 行后。
            insert_at = start + 1
            indent = _child_indent(lines, start, end)
            for i in range(start + 1, end):
                if re.match(r"^\s*repos:", lines[i]):
                    insert_at = i
                    break
            lines.insert(insert_at, " " * indent + f'api_token: "{token}"')
        try:
            _atomic_write_yaml(cfg, "\n".join(lines)
                               + ("\n" if text.endswith("\n") else ""))
        except InitError as e:
            print(f"ERROR:{e}", file=sys.stderr)
            return 1
        token_written = True
        print("INJECTED:client.archive.api_token")

    # ③ repos 追加——真正复用 Task 2 的 register_repo（归一/原子/输出再验）。
    target_norm = _norm_path(repos)
    already = any(_norm_path(str(r)) == target_norm
                  for r in (archive.get("repos") or []))
    try:
        register_repo(cfg, Path(repos))
    except InitError as e:
        print(f"ERROR:{e}", file=sys.stderr)
        return 1
    if already:
        print(f"SKIP:client.archive.repos already contains {repos}")
    else:
        print(f"INJECTED:client.archive.repos (path={repos})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="注入 archive 配置（文本插入，保留注释）")
    ap.add_argument("--config",
                    help="配置路径（role=server 必填；role=client 缺省指机器级 "
                         "_machine_config_dir()/client.yaml）")
    ap.add_argument("--role", required=True, choices=["server", "client"])
    ap.add_argument("--token", help="archive token（server 缺省自动生成；client 必填）")
    ap.add_argument("--repos", help="client 角色：归档仓库路径（缺省 cwd）")
    args = ap.parse_args()

    if args.role == "server":
        if not args.config:
            print("ERROR:--config required for server role", file=sys.stderr)
            return 1
        return _inject_server(Path(args.config), args.token)

    # client
    if not args.token:
        print("ERROR:--token required for client role", file=sys.stderr)
        return 1
    cfg = Path(args.config) if args.config else _machine_config_dir() / "client.yaml"
    return _inject_client(cfg, args.token, args.repos or str(Path.cwd()))


if __name__ == "__main__":
    sys.exit(main())
