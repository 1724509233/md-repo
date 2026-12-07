"""安装器注入器测试（spec 2026-12-05 §6.1.B / plan Task 3）。

注入器复用 Task 2 的**写入机制**（``_atomic_write_yaml`` 原子写 + 输出再验 /
``register_repo`` 归一追加），定位逻辑另写：① ``archive:`` 节缺失 → 创建
（激活态）；② ``api_token`` 标量写入（已存在非空则跳过）；③ ``repos`` 追加。
输出协议 ``INJECTED:``/``SKIP:``/``TOKEN:``/``ERROR:`` 不变（installer 解析）。
role=server 路径不碰（仍找 ``server:`` 块）。

零真实 home：机器级目录走 conftest autouse 的 ``MD_REPO_HOME`` 缝。
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from client.archive_init import _norm_path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "_inject_archive_config.py"

#: 扁平 client.yaml 模板形态（无 archive: 节）——与 client.yaml.example 同构。
_FLAT_BODY = (
    "server_url: http://srv:9888\n"
    "vault_dir: D:/vault\n"
    "device_name: pc\n"
    "poll_interval: 300\n"
)

#: 扁平 client.yaml 模板形态（archive: 激活态，api_token 空占位 + repos 空表）。
_TEMPLATE_BODY = _FLAT_BODY + (
    "archive:\n"
    "  # 归档飞轮注释（保注释钉用）\n"
    "  enabled: false\n"
    "  interval_minutes: 15\n"
    '  api_token: ""\n'
    "  repos: []\n"
)


def _load_injector():
    """按文件加载 scripts/_inject_archive_config.py（进程内，便于 monkeypatch）。"""
    spec = importlib.util.spec_from_file_location("_inject_archive_config", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(mod, monkeypatch, capsys, argv):
    """以给定 argv 跑注入器 main()；返回 (退出码, stdout, stderr)。"""
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)] + argv)
    code = mod.main()
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _machine_client(tmp_path: Path, body: str) -> Path:
    """在机器级目录（MD_REPO_HOME 缝 = tmp/machine-home）放 client.yaml。"""
    machine = tmp_path / "machine-home"
    machine.mkdir(parents=True, exist_ok=True)
    cfg = machine / "client.yaml"
    cfg.write_text(body, encoding="utf-8")
    return cfg


def _repo(tmp_path: Path, name: str = "repo1") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    return repo


# ── ① archive: 节缺失 → 创建（激活态） ────────────────────────────────────


def test_inject_creates_archive_section(tmp_path, monkeypatch, capsys):
    """client.yaml 缺 archive: 节 → 创建（激活态、非注释），既有键/注释保留。"""
    cfg = _machine_client(tmp_path, _FLAT_BODY)
    repo = _repo(tmp_path)
    mod = _load_injector()
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--role", "client", "--token", "TOK123",
                           "--repos", str(repo)])
    assert code == 0, err
    assert "INJECTED:" in out
    text = cfg.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    # 激活态：archive: 直接可读（非注释态）
    archive = data["archive"]
    assert isinstance(archive, dict)
    assert archive["api_token"] == "TOK123"
    assert archive["enabled"] is False
    assert any(_norm_path(str(r)) == _norm_path(repo) for r in archive["repos"])
    # 既有键与原文保留（只增不改）
    assert data["server_url"] == "http://srv:9888"
    assert data["device_name"] == "pc"
    assert "server_url: http://srv:9888" in text


# ── ② api_token 标量写入（已存在跳过） ────────────────────────────────────


def test_inject_api_token_skip_when_present(tmp_path, monkeypatch, capsys):
    """api_token 已存在（非空）→ SKIP，绝不覆盖（沿现注入器 :86-92 语义）。"""
    cfg = _machine_client(tmp_path, _FLAT_BODY + (
        "archive:\n"
        "  enabled: false\n"
        '  api_token: "OLDTOKEN"\n'
        "  repos: []\n"
    ))
    repo = _repo(tmp_path)
    mod = _load_injector()
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--role", "client", "--token", "NEWTOKEN",
                           "--repos", str(repo)])
    assert code == 0, err
    assert "SKIP:" in out
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert data["archive"]["api_token"] == "OLDTOKEN"  # 未被覆盖


def test_inject_api_token_written_when_empty_placeholder(tmp_path, monkeypatch, capsys):
    """api_token 为空占位（模板态 ``\"\"``）→ 写入真 token（保注释）。"""
    cfg = _machine_client(tmp_path, _TEMPLATE_BODY)
    repo = _repo(tmp_path)
    mod = _load_injector()
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--role", "client", "--token", "TOK999",
                           "--repos", str(repo)])
    assert code == 0, err
    assert "INJECTED:client.archive.api_token" in out
    text = cfg.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert data["archive"]["api_token"] == "TOK999"
    # 保注释：archive 节内注释行仍在
    assert "# 归档飞轮注释（保注释钉用）" in text


def test_inject_api_token_inserted_when_key_missing(tmp_path, monkeypatch, capsys):
    """archive: 节存在但无 api_token 键 → 插入标量行。"""
    cfg = _machine_client(tmp_path, _FLAT_BODY + (
        "archive:\n"
        "  enabled: false\n"
        "  repos: []\n"
    ))
    repo = _repo(tmp_path)
    mod = _load_injector()
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--role", "client", "--token", "TOKINS",
                           "--repos", str(repo)])
    assert code == 0, err
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert data["archive"]["api_token"] == "TOKINS"
    assert data["archive"]["enabled"] is False


# ── ③ repos 追加（复用 Task 2 归一/原子/输出再验） ────────────────────────


def test_inject_repos_append_and_idempotent(tmp_path, monkeypatch, capsys):
    """repos 追加：非空列表尾追加；同路径（大小写/分隔符异体）幂等不重复。"""
    cfg = _machine_client(tmp_path, _FLAT_BODY + (
        "archive:\n"
        "  enabled: false\n"
        '  api_token: "TOK"\n'
        "  repos:\n"
        "    - D:/other/repo\n"
    ))
    repo = _repo(tmp_path, "MyRepo")
    mod = _load_injector()
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--role", "client", "--token", "TOK",
                           "--repos", str(repo)])
    assert code == 0, err
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    repos = data["archive"]["repos"]
    assert len(repos) == 2
    assert "D:/other/repo" in repos  # 原有项不动（只增）
    assert any(_norm_path(str(r)) == _norm_path(repo) for r in repos)

    # 幂等：大小写/分隔符异体同一路径 → 不再追加（Windows normcase 归一）
    if sys.platform == "win32":
        alt = str(repo).replace("/", "\\").upper()
    else:
        alt = str(repo)
    code2, out2, err2 = _run(mod, monkeypatch, capsys,
                             ["--role", "client", "--token", "TOK",
                              "--repos", alt])
    assert code2 == 0, err2
    data2 = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert len(data2["archive"]["repos"]) == 2  # 零写入


def test_inject_repos_empty_list_inserts_first(tmp_path, monkeypatch, capsys):
    """repos: [] 空表 → 插为首项（P2-h，沿 register_repo 语义）。"""
    cfg = _machine_client(tmp_path, _TEMPLATE_BODY)
    repo = _repo(tmp_path)
    mod = _load_injector()
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--role", "client", "--token", "TOK",
                           "--repos", str(repo)])
    assert code == 0, err
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    repos = data["archive"]["repos"]
    assert len(repos) == 1
    assert _norm_path(str(repos[0])) == _norm_path(repo)


def test_inject_repos_flow_style_aborts_untouched(tmp_path, monkeypatch, capsys):
    """flow-style repos 追加块式项 → 输出再验拦截：exit 1 且原文件字节不变。"""
    body = _FLAT_BODY + (
        "archive:\n"
        "  enabled: false\n"
        '  api_token: "TOK"\n'
        "  repos: ['D:/a', 'D:/b']\n"
    )
    cfg = _machine_client(tmp_path, body)
    before = cfg.read_bytes()
    repo = _repo(tmp_path)
    mod = _load_injector()
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--role", "client", "--token", "TOK",
                           "--repos", str(repo)])
    assert code == 1
    assert "ERROR:" in err
    assert cfg.read_bytes() == before  # 原文件零改动（原子写 + 输出再验）


# ── 输出协议不变（installer 解析 INJECTED:/SKIP:/TOKEN:/ERROR:） ──────────


def test_inject_output_protocol_unchanged(tmp_path, monkeypatch, capsys):
    """server 角色：注入 → INJECTED + TOKEN；复跑 → SKIP + TOKEN（回显）。"""
    cfg = tmp_path / "config.yaml"
    cfg.write_text("server:\n  host: 127.0.0.1\n  port: 9888\n", encoding="utf-8")
    mod = _load_injector()
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--config", str(cfg), "--role", "server"])
    assert code == 0, err
    lines = out.strip().splitlines()
    assert any(ln.startswith("INJECTED:") for ln in lines)
    assert sum(ln.startswith("TOKEN:") for ln in lines) == 1

    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--config", str(cfg), "--role", "server"])
    assert code == 0, err
    lines = out.strip().splitlines()
    assert any(ln.startswith("SKIP:") for ln in lines)
    # server 角色跳过时回显现有 token（供复制到客户端机）
    assert sum(ln.startswith("TOKEN:") for ln in lines) == 1


def test_inject_error_protocol(tmp_path, monkeypatch, capsys):
    """ERROR: 前缀 + exit 1：config 不存在 / client 缺 token / server 缺 --config。"""
    mod = _load_injector()
    # config 不存在
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--config", str(tmp_path / "nope.yaml"),
                           "--role", "server"])
    assert code == 1
    assert err.startswith("ERROR:")
    # client 角色缺 --token
    _machine_client(tmp_path, _TEMPLATE_BODY)
    code, out, err = _run(mod, monkeypatch, capsys, ["--role", "client"])
    assert code == 1
    assert "ERROR:" in err and "token" in err.lower()
    # server 角色缺 --config（--config 改选填后 server 仍必需）
    code, out, err = _run(mod, monkeypatch, capsys, ["--role", "server"])
    assert code == 1
    assert "ERROR:" in err


# ── role=client → 机器级 client.yaml（_machine_config_dir 缝） ────────────


def test_inject_client_role_config_points_machine(tmp_path, monkeypatch, capsys):
    """role=client 缺省 --config → 写机器级 _machine_config_dir()/client.yaml。"""
    from client.config import _machine_config_dir
    machine = _machine_config_dir()  # conftest autouse：MD_REPO_HOME=tmp/machine-home
    assert machine == tmp_path / "machine-home"
    cfg = _machine_client(tmp_path, _TEMPLATE_BODY)
    repo = _repo(tmp_path)
    mod = _load_injector()
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--role", "client", "--token", "TOK",
                           "--repos", str(repo)])
    assert code == 0, err
    assert "INJECTED:" in out
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert data["archive"]["api_token"] == "TOK"  # 机器级文件被写入
    # 显式 --config 仍被尊重（逃生门：开发/测试可指别处）；已存在非空 token → SKIP
    other = tmp_path / "other.yaml"
    other.write_text(_FLAT_BODY + (
        "archive:\n"
        "  enabled: false\n"
        '  api_token: "OTHERTOK"\n'
        "  repos: []\n"
    ), encoding="utf-8")
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--config", str(other), "--role", "client",
                           "--token", "TOK2", "--repos", str(repo)])
    assert code == 0, err
    data2 = yaml.safe_load(other.read_text(encoding="utf-8"))
    assert data2["archive"]["api_token"] == "OTHERTOK"  # 旧 token 未被覆盖
    assert "SKIP:" in out


def test_inject_client_role_missing_config_errors(tmp_path, monkeypatch, capsys):
    """机器级 client.yaml 不存在 → ERROR（引导先建），不静默创建。"""
    mod = _load_injector()
    repo = _repo(tmp_path)
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--role", "client", "--token", "TOK",
                           "--repos", str(repo)])
    assert code == 1
    assert "ERROR:" in err
    assert "client.yaml" in err


# ── server 角色对 config.example.yaml（已删 client: 节）不受影响 ──────────


def test_inject_server_role_on_config_example(tmp_path, monkeypatch, capsys):
    """config.example.yaml 删 client: 节后，server 角色注入仍找 server: 块。"""
    text = (REPO_ROOT / "config.example.yaml").read_text(encoding="utf-8")
    assert not re.search(r"(?m)^client:", text)  # client: 节已删（钉）
    cfg = tmp_path / "config.yaml"
    cfg.write_text(text, encoding="utf-8")
    mod = _load_injector()
    code, out, err = _run(mod, monkeypatch, capsys,
                          ["--config", str(cfg), "--role", "server"])
    assert code == 0, err
    lines = out.strip().splitlines()
    assert any(ln.startswith("INJECTED:") for ln in lines)
    assert any(ln.startswith("TOKEN:") for ln in lines)
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert "api_token" in data["server"]["archive"]


# ── .gitignore 钉（r3-P1-1：token 不回灌 git） ────────────────────────────


def test_gitignore_pins_client_yaml():
    """仓库内 client.yaml 被忽略、client.yaml.example 不被忽略（精确匹配）。"""
    def ignored(rel: str) -> bool:
        r = subprocess.run(["git", "check-ignore", "-q", rel],
                           cwd=str(REPO_ROOT), capture_output=True)
        return r.returncode == 0

    assert ignored("client.yaml"), "client.yaml 应被 .gitignore 忽略（含真 token）"
    assert not ignored("client.yaml.example"), "模板 client.yaml.example 不应被忽略"
