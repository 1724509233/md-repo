"""Archive 配置注入器（install.ps1 / install.sh 共用）。

文本插入式写入——保留 config.yaml 的注释与既有结构，绝不整文件重写。
只增不改：检测到父块（server: / client:）下已有 archive: 节即跳过，不覆盖已有 token。

用法：
  python scripts/_inject_archive_config.py --config config.yaml --role server [--token TOKEN]
  python scripts/_inject_archive_config.py --config config.yaml --role client --token TOKEN [--repos PATH]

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

# 顶层键判定：行首字母/下划线（注释 #、空行、缩进行都算父块内部）
_TOP_KEY = re.compile(r"^[A-Za-z_]")
_ARCHIVE_KEY = re.compile(r"^\s+archive:")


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


def main() -> int:
    ap = argparse.ArgumentParser(description="注入 archive 配置（文本插入，保留注释）")
    ap.add_argument("--config", required=True, help="config.yaml 路径")
    ap.add_argument("--role", required=True, choices=["server", "client"])
    ap.add_argument("--token", help="archive token（server 缺省自动生成；client 必填）")
    ap.add_argument("--repos", help="client 角色：归档仓库路径（缺省 cwd）")
    args = ap.parse_args()

    cfg = Path(args.config)
    if not cfg.exists():
        print(f"ERROR:config not found: {cfg}", file=sys.stderr)
        return 1

    lines = cfg.read_text(encoding="utf-8").splitlines()
    found = find_block(lines, args.role)
    if found is None:
        print(f"ERROR:no top-level '{args.role}:' block in {cfg}", file=sys.stderr)
        return 1
    start, end = found

    # 已存在 → 跳过（server 角色回显现有 token 供复制）
    if has_archive(lines, start, end):
        print(f"SKIP:{args.role}.archive already present — not overwriting")
        if args.role == "server":
            tok = extract_token(lines, start, end)
            if tok:
                print(f"TOKEN:{tok}")
        return 0

    if args.role == "server":
        token = args.token or secrets.token_hex(16)
        block = [
            "  # 归档飞轮 API 门（spec 2026-12-01 §3.3.1）：空 token = /api/archive/* 恒 404",
            "  archive:",
            f'    api_token: "{token}"',
        ]
        cfg.write_text("\n".join(lines[:end] + block + lines[end:]) + "\n", encoding="utf-8")
        print("INJECTED:server.archive.api_token")
        print(f"TOKEN:{token}")
        return 0

    # client
    if not args.token:
        print("ERROR:--token required for client role", file=sys.stderr)
        return 1
    repos = args.repos or str(Path.cwd())
    block = [
        "  # 归档飞轮（spec 2026-12-01 §3.1）：enabled 仅控自动壳；手动 CLI 不受影响",
        "  archive:",
        "    enabled: false",
        "    interval_minutes: 15",
        f'    api_token: "{args.token}"',
        "    repos:",
        f"      - {repos}",
    ]
    cfg.write_text("\n".join(lines[:end] + block + lines[end:]) + "\n", encoding="utf-8")
    print(f"INJECTED:client.archive (token + repos={repos})")
    return 0


if __name__ == "__main__":
    sys.exit(main())