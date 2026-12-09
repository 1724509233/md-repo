"""Web 写面收口 + 机器区清单端点（/api/index-files）。

agent 工具面的机器区写门（MachineZoneGate / VAULT_GATES）不经 web 路由——
index/ 与点前缀顶层写入此前在 web API 敞开（safe_rel_path 只拦 .trash/.sync
首段）。本线收口该缺口，词表单一来源 ``vault_ops.is_machine_zone_first``
（gate 与 web 共用同一谓词，gate 46 例不动全绿）：

1. 谓词抽取 + gate 委托钉（大小写归一 / 点前缀 / 首段语义——谓词只收单段，
   深层判定在调用方的首段提取处）。
2. web 写路由拒机器区首段 → 403 + 零落盘：manage 四动作（create_file /
   create_folder / move(rename) / delete——move 的 from 与 to 双向判：移出
   机器区 = 写机器区）、upload（POST /api/docs/{path}）、save（PUT
   /api/docs/{path}）、trash restore 的目标路径（meta 记录的原始路径——
   用户自选批次/文件，目标非自由输入）。深路径放行（notes/index/x.md、
   notes/.drafts/x.md——只判首段）。web 面无 report_dir 例外（bgagent
   通道配置，web 无角色）。
3. 框架写面刻意不判（自有治理，范围外）：memory rollback 照常工作（代表钉）；
   trash purge/empty 是回收站框架机制（只触 .trash/ + 引用链接清理），
   机器区原路径的批次也照 purge，不 403。
4. GET /api/index-files：顶层 index/ 下 .md 平铺清单（fs 现扫、无 ETag；
   缺失/空 → 空列表；非 .md 排除；按路径排序；顶层匹配 lower 归一）。

Files are written in binary mode (Windows newline translation — AGENTS.md).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from server.agent.policy import MachineZoneGate
from server.services import snapshots
from server.vault.fs.vault_ops import is_machine_zone_first

SAMPLE = b"# Test note\n\nSample content.\n"

# 机器区首段形态（与 test_machine_zone_gate.py 同口径）：顶层排除区大小写
# 变体 + 点前缀区。
MACHINE_ZONE_PATHS = [
    "index/x.md",
    "INDEX/x.md",
    ".reports/x.md",
    ".obsidian/x.md",
]


# ── 谓词单元钉（任务 1：词表单一来源）──────────────────────────────────────

@pytest.mark.parametrize("first", ["index", "INDEX", "Index", "iNdEx"])
def test_predicate_index_variants(first):
    """顶层排除区命中，lower 归一（list_files._index_excluded 同口径）。"""
    assert is_machine_zone_first(first)


@pytest.mark.parametrize("first", [
    ".reports", ".obsidian", ".sync", ".trash", ".drafts", ".",
])
def test_predicate_dot_prefix(first):
    """点前缀首段命中（is_hidden_content 的首段投影，同词表）。"""
    assert is_machine_zone_first(first)


@pytest.mark.parametrize("first", [
    "notes", "my_index", "index2", "reports", "INDEXES", "",
])
def test_predicate_passes(first):
    """非机器区首段放行（相似名不误伤）。"""
    assert not is_machine_zone_first(first)


def test_predicate_first_segment_semantics_only():
    """谓词只收首段语义——它不切分路径。深层判定在调用方的首段提取处
    （路由传 parts[0]）：整条深路径当单段传入不构成命中。"""
    assert not is_machine_zone_first("notes/index")
    assert not is_machine_zone_first("notes/.drafts/x.md")


def test_gate_delegates_shared_predicate():
    """MachineZoneGate._in_machine_zone 委托共享谓词——行为逐字节等价
    （test_machine_zone_gate.py 46 例不动全绿的前提）。"""
    gate = MachineZoneGate()
    corpus = ["index", "INDEX", "Index", ".reports", ".obsidian", ".sync",
              ".trash", "notes", "", "my_index", "index2"]
    for first in corpus:
        assert gate._in_machine_zone(first) == is_machine_zone_first(first)


# ── web 写路由：机器区首段 → 403 + 零落盘 ──────────────────────────────────

@pytest.mark.parametrize("path", MACHINE_ZONE_PATHS)
def test_manage_create_file_machine_zone_rejected(client, vault_dir, path):
    r = client.post("/api/docs/manage",
                    json={"action": "create_file", "path": path, "content": "x"})
    assert r.status_code == 403
    assert "machine zone" in r.json()["detail"]
    # 零落盘：连目录都不建（守卫先于任何 mkdir/write/ledger 触点）。
    assert not (vault_dir / path.split("/")[0]).exists()


@pytest.mark.parametrize("path", MACHINE_ZONE_PATHS)
def test_manage_create_folder_machine_zone_rejected(client, vault_dir, path):
    r = client.post("/api/docs/manage",
                    json={"action": "create_folder", "path": path})
    assert r.status_code == 403
    assert not (vault_dir / path.split("/")[0]).exists()


def test_manage_delete_machine_zone_rejected(client, vault_dir):
    (vault_dir / "index").mkdir()
    (vault_dir / "index" / "entities.md").write_bytes(b"# entities\n")
    r = client.post("/api/docs/manage",
                    json={"action": "delete", "path": "index/entities.md"})
    assert r.status_code == 403
    # 零落盘：文件原处，回收站未触。
    assert (vault_dir / "index" / "entities.md").read_bytes() == b"# entities\n"
    assert not (vault_dir / ".trash").exists()


def test_move_into_machine_zone_rejected(client, vault_dir):
    """to 侧命中（写进机器区）→ 拒，源文件未动。"""
    r = client.post("/api/docs/manage", json={
        "action": "move", "from_path": "notes/test.md",
        "to_path": "index/entities.md"})
    assert r.status_code == 403
    assert (vault_dir / "notes" / "test.md").read_bytes() == SAMPLE
    assert not (vault_dir / "index").exists()


def test_move_out_of_machine_zone_rejected(client, vault_dir):
    """from 侧命中（移出机器区 = 写机器区）同样拒——与 MachineZoneGate
    的 from/to 双向口径一致。"""
    (vault_dir / "index").mkdir()
    (vault_dir / "index" / "entities.md").write_bytes(b"# entities\n")
    r = client.post("/api/docs/manage", json={
        "action": "rename", "from_path": "index/entities.md",
        "to_path": "notes/x.md"})
    assert r.status_code == 403
    assert (vault_dir / "index" / "entities.md").is_file()
    assert not (vault_dir / "notes" / "x.md").exists()


def test_move_within_machine_zone_rejected(client, vault_dir):
    (vault_dir / "index").mkdir()
    (vault_dir / "index" / "a.md").write_bytes(b"# a\n")
    r = client.post("/api/docs/manage", json={
        "action": "move", "from_path": "index/a.md", "to_path": "index/b.md"})
    assert r.status_code == 403
    assert (vault_dir / "index" / "a.md").is_file()
    assert not (vault_dir / "index" / "b.md").exists()


@pytest.mark.parametrize("path", MACHINE_ZONE_PATHS)
def test_upload_machine_zone_rejected(client, vault_dir, path):
    r = client.post(f"/api/docs/{path}",
                    files={"file": ("x.md", b"pwn", "text/markdown")})
    assert r.status_code == 403
    assert "machine zone" in r.json()["detail"]
    # 零落盘（守卫先于 ledger.register + write）：目录/文件/暂存皆无。
    assert not (vault_dir / path.split("/")[0]).exists()


@pytest.mark.parametrize("path", MACHINE_ZONE_PATHS)
def test_save_machine_zone_rejected(client, vault_dir, path):
    r = client.put(f"/api/docs/{path}", content=b"pwn")
    assert r.status_code == 403
    assert not (vault_dir / path.split("/")[0]).exists()


# ── 深路径放行（只判首段红线）───────────────────────────────────────────────

@pytest.mark.parametrize("path", [
    "notes/index/x.md",       # 深层同名 = 用户内容
    "notes/.drafts/x.md",     # 深层点段 = 用户内容
    "my_index/x.md",
    "index2/x.md",
])
def test_deep_or_similar_paths_create_pass(client, vault_dir, path):
    r = client.post("/api/docs/manage",
                    json={"action": "create_file", "path": path, "content": "# x"})
    assert r.status_code == 200
    assert (vault_dir / path).is_file()


def test_deep_paths_save_upload_move_delete_pass(client, vault_dir):
    # save（PUT）
    r = client.put("/api/docs/notes/index/x.md", content=b"# deep save\n")
    assert r.status_code == 200
    assert (vault_dir / "notes" / "index" / "x.md").read_bytes() == b"# deep save\n"
    # upload（POST）
    r = client.post("/api/docs/notes/.drafts/y.md",
                    files={"file": ("y.md", b"# deep upload\n", "text/markdown")})
    assert r.status_code == 200
    assert (vault_dir / "notes" / ".drafts" / "y.md").is_file()
    # move 进深层同名目录
    r = client.post("/api/docs/manage", json={
        "action": "move", "from_path": "notes/test.md",
        "to_path": "notes/index/moved.md"})
    assert r.status_code == 200
    assert (vault_dir / "notes" / "index" / "moved.md").is_file()
    # delete 深层文件
    r = client.post("/api/docs/manage",
                    json={"action": "delete", "path": "notes/index/moved.md"})
    assert r.status_code == 200
    assert not (vault_dir / "notes" / "index" / "moved.md").exists()


# ── 框架写面不拦（自有治理，范围外——代表钉）───────────────────────────────

def test_framework_rollback_route_not_guarded(client, vault_dir, ledger_conn):
    """快照回滚是框架写面（memory.py rollback）——刻意不受机器区门约束，
    照常工作（本线收口面仅 web 用户文档写面）。"""
    call_id = snapshots.new_call_id()
    snap = snapshots.capture(ledger_conn, vault_dir, "notes/test.md",
                             "update", "agent", run_id="mz", call_id=call_id)
    assert snap is not None
    (vault_dir / "notes" / "test.md").write_bytes(b"changed")
    snapshots.finalize(ledger_conn, snap, snapshots.hash_bytes(b"changed"))
    r = client.post("/api/memory/rollback", json={"call_id": call_id})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert (vault_dir / "notes" / "test.md").read_bytes() == SAMPLE


# ── trash restore 目标判 / purge+empty 不判 ─────────────────────────────────

def _seed_batch(vault_dir: Path, files: list[tuple[str, bytes]]) -> str:
    """手工构造一个 .trash 批次（meta.json + 文件原位）——原始路径落在
    机器区的批次形态只能经收口前的旧批次 / 其他通道到达，web 删除路由
    现已拒收，故此处直接铺盘。"""
    batch = "20261209T000000Z-deadbeef"
    bdir = vault_dir / ".trash" / batch
    meta_files = []
    for rel, content in files:
        fp = bdir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(content)
        meta_files.append({"path": rel, "size": len(content),
                           "hash": hashlib.sha256(content).hexdigest()})
    meta = {"batch": batch, "deleted_at": "2026-12-09T00:00:00Z",
            "source": "web", "files": meta_files}
    (bdir / "meta.json").write_text(json.dumps(meta), "utf-8")
    return batch


def test_restore_machine_zone_target_rejected(client, vault_dir):
    """restore 写回的是 meta 记录的原始路径（用户自选批次/文件，目标非
    自由输入）——机器区原路径 → 整批拒，零落盘。"""
    batch = _seed_batch(vault_dir, [("index/entities.md", b"# entities\n")])
    r = client.post("/api/trash", json={"action": "restore", "batch": batch})
    assert r.status_code == 403
    assert "machine zone" in r.json()["detail"]
    assert not (vault_dir / "index").exists()
    # 文件仍在回收站（未恢复、未销毁）。
    assert (vault_dir / ".trash" / batch / "index" / "entities.md").is_file()


def test_restore_single_file_machine_zone_target_rejected(client, vault_dir):
    batch = _seed_batch(vault_dir, [("index/entities.md", b"# entities\n")])
    r = client.post("/api/trash", json={
        "action": "restore", "batch": batch, "path": "index/entities.md"})
    assert r.status_code == 403
    assert not (vault_dir / "index").exists()


def test_restore_mixed_batch_machine_zone_target_rejects_whole(client, vault_dir):
    """混合批次（普通文件 + 机器区文件）整批 restore：机器区命中即整批拒
    ——原子决定，零恢复（普通文件也不落）。"""
    batch = _seed_batch(vault_dir, [
        ("notes/ok.md", b"# ok\n"),
        ("index/entities.md", b"# entities\n"),
    ])
    r = client.post("/api/trash", json={"action": "restore", "batch": batch})
    assert r.status_code == 403
    assert not (vault_dir / "index").exists()
    assert not (vault_dir / "notes" / "ok.md").exists()


def test_purge_and_empty_not_machine_guarded(client, vault_dir):
    """purge/empty 是回收站框架机制（只触 .trash/ + 引用链接清理，不写
    用户区）——机器区原路径的批次照 purge，不 403。"""
    batch = _seed_batch(vault_dir, [("index/entities.md", b"# entities\n")])
    r = client.post("/api/trash", json={"action": "purge", "batch": batch})
    assert r.status_code == 200
    assert r.json()["purged"] == 1
    r = client.post("/api/trash", json={"action": "empty"})
    assert r.status_code == 200
    assert r.json()["purged"] == 0


# ── GET /api/index-files（机器区树回显数据源）───────────────────────────────

def test_index_files_missing_dir(client):
    r = client.get("/api/index-files")
    assert r.status_code == 200
    assert r.json() == {"files": []}
    assert "etag" not in r.headers  # 无 ETag：每次现扫


def test_index_files_empty_dir(client, vault_dir):
    (vault_dir / "index").mkdir()
    r = client.get("/api/index-files")
    assert r.status_code == 200
    assert r.json() == {"files": []}


def test_index_files_listing_sorted_md_only(client, vault_dir):
    idx = vault_dir / "index"
    (idx / "reports" / "sentinel").mkdir(parents=True)
    (idx / "entities.md").write_bytes(b"# entities\n")
    (idx / "summaries.md").write_bytes(b"# s\n")
    (idx / "reports" / "sentinel" / "2026-12-09.md").write_bytes(b"# r\n")
    (idx / "notes.txt").write_bytes(b"not md\n")           # 非 .md 排除
    (idx / "reports" / "data.json").write_bytes(b"{}\n")   # 非 .md 排除
    r = client.get("/api/index-files")
    assert r.status_code == 200
    assert r.json()["files"] == [
        {"path": "index/entities.md", "size": 11},
        {"path": "index/reports/sentinel/2026-12-09.md", "size": 4},
        {"path": "index/summaries.md", "size": 4},
    ]


def test_index_files_ignores_deep_same_name(client, vault_dir):
    """notes/index/ 是深层同名用户内容——不在机器区清单（只匹配顶层）。"""
    (vault_dir / "notes" / "index").mkdir(parents=True)
    (vault_dir / "notes" / "index" / "x.md").write_bytes(b"# x\n")
    r = client.get("/api/index-files")
    assert r.json() == {"files": []}


def test_index_files_case_normalized_root(client, vault_dir):
    """顶层根匹配 lower 归一（机器区词表口径——与写守卫/树剪枝一致）：
    大写 INDEX/ 目录同样列出（路径按盘上实名出域）。"""
    (vault_dir / "INDEX").mkdir()
    (vault_dir / "INDEX" / "x.md").write_bytes(b"# x\n")
    r = client.get("/api/index-files")
    assert [f["path"] for f in r.json()["files"]] == ["INDEX/x.md"]