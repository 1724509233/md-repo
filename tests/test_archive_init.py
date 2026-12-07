"""Tests for ``md-archive init`` 真命令（spec 2026-12-05 §3 / plan Task 2）.

Pins:
- init 真命令分发边界（extras 裸词通道显式接管；``--init`` 宽容归一）。
- 旗标白名单（parser._actions 自省，自维护）：init 只接受 -c/--name/--yes。
- 扫描启发式（方式 1 顶层候选 + 子树 .md 探测；方式 2 封闭常用名清单）。
- manifest 生成（posix 分隔符 + safe_dump 歧义标量引号 + 过 _manifest_error）。
- register_repo 追加器（幂等归一/保注释/缺节引导/原子写/输出再验/空列表/旧外壳拒绝）。
- 守卫前置 + 写序（先注册后 manifest）+ EOF fail-safe + 旧形态拒绝。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import yaml

import client.archive as ca
from client.archive import MANIFEST_NAME, _manifest_error, load_manifest
from client.archive_cli import cli_main
from client.archive_init import (
    COMMON_DOC_DIRS,
    JUNK_DIRS,
    _atomic_write_yaml,
    build_manifest,
    register_repo,
    scan_auto,
    scan_common,
    skeleton_manifest,
)


# ── helpers ────────────────────────────────────────────────────────────────


def write_flat_client_yaml(tmp_path: Path, repos: list[str] | None = None,
                           *, name: str = "client.yaml") -> Path:
    """扁平 client.yaml（无 client: 外壳）；repos 缺省为空列表。"""
    cfg = tmp_path / name
    lines = [
        "server_url: http://srv.test",
        f"vault_dir: {(tmp_path / 'vault').as_posix()}",
        "device_name: d",
        "poll_interval: 300",
        "archive:",
        "  enabled: false",
        "  interval_minutes: 15",
        '  api_token: "tok"',
        "  repos:",
    ]
    for r in repos or []:
        lines.append(f"    - {r}")
    cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cfg


def make_bare_repo(tmp_path: Path, name: str = "repo") -> Path:
    """无 manifest 的空仓库目录（init 的目标形态）。"""
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    return repo


def feed_input(monkeypatch, answers: list[str]):
    """把 stdin 换成预置答案序列（菜单/确认输入点）；耗尽后模拟 EOF。"""
    it = iter(answers)

    def fake_input(prompt=""):
        try:
            return next(it)
        except StopIteration:
            raise EOFError

    monkeypatch.setattr("builtins.input", fake_input)


# ── Step 1: init 分发边界 ──────────────────────────────────────────────────


def test_init_bare_word_real_executes(tmp_path, monkeypatch, capsys):
    """裸词 init 触发真执行（非提示），退出码非 2——走到 init 逻辑内部。

    方式 3 骨架（菜单输入 3）：应真写出 manifest 并注册进 client.yaml。
    """
    repo = make_bare_repo(tmp_path / "proj")
    cfg = write_flat_client_yaml(tmp_path)
    feed_input(monkeypatch, ["3"])
    code = cli_main(["-c", str(cfg), "init", str(repo), "--name", "proj", "--yes"])
    assert code == 0, capsys.readouterr().out
    manifest = repo / MANIFEST_NAME
    assert manifest.is_file()
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    assert data["name"] == "proj"
    # 注册：repo 进了 client.yaml 的 archive.repos
    cfg_data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    repos = cfg_data["archive"]["repos"]
    assert any(os.path.normcase(str(Path(r).resolve())) ==
               os.path.normcase(str(repo.resolve())) for r in repos)


def test_init_two_path_tokens_usage2(tmp_path, capsys):
    """`init foo bar`（extras[1:] ≥2）→ usage 2。"""
    repo = make_bare_repo(tmp_path / "proj")
    cfg = write_flat_client_yaml(tmp_path)
    code = cli_main(["-c", str(cfg), "init", str(repo), "extra"])
    assert code == 2
    err = capsys.readouterr().err
    assert "至多接一个路径参数" in err


def test_init_not_first_position_hint(tmp_path, capsys):
    """`foo init`（init 不在首）→ 提示通道 exit 2，且对归一为 init 的词特判：
    该行不得说「命令都用 --旗标形式」（说反话），要说「init 是命令不是旗标，
    且必须紧跟 md-archive」（r3-P2-e）。"""
    code = cli_main(["foo", "init"])
    assert code == 2
    err = capsys.readouterr().err
    init_lines = [ln for ln in err.splitlines() if "'init'" in ln]
    assert init_lines, err
    assert all("命令都用 --旗标形式" not in ln for ln in init_lines), err
    assert any("init 是命令不是旗标" in ln and "必须紧跟" in ln
               for ln in init_lines), err


def test_init_dash_prefix_token_usage2(tmp_path, capsys):
    """`init --bogus`（extras[1] 以 - 开头）→ usage 2。"""
    cfg = write_flat_client_yaml(tmp_path)
    code = cli_main(["-c", str(cfg), "init", "--bogus"])
    assert code == 2
    err = capsys.readouterr().err
    assert "至多接一个路径参数" in err


def test_init_deprecated_flag_lenient(tmp_path, monkeypatch, capsys):
    """`--init`（.lstrip("-") 归一）→ 分发到 init（宽容肌肉记忆）。"""
    repo = make_bare_repo(tmp_path / "proj")
    cfg = write_flat_client_yaml(tmp_path)
    feed_input(monkeypatch, ["3"])
    code = cli_main(["-c", str(cfg), "--init", str(repo), "--name", "proj", "--yes"])
    assert code == 0, capsys.readouterr().out
    assert (repo / MANIFEST_NAME).is_file()


def test_name_without_init_usage2(tmp_path, capsys):
    """`--name foo`（无 init）→ usage 2。"""
    code = cli_main(["--name", "foo"])
    assert code == 2


def test_init_flag_whitelist(tmp_path, capsys):
    """init + 其余任何旗标 → usage 2；-c/--name/--yes 放行。"""
    cfg = write_flat_client_yaml(tmp_path)
    repo = make_bare_repo(tmp_path / "proj")
    for flag, value in (("--show", None), ("--all", None), ("--offline", None),
                        ("--target", "x"), ("--status", None), ("--stale", None),
                        ("--dry-run", None), ("--verbose", None), ("--server", "u")):
        argv = ["-c", str(cfg), "init", str(repo)]
        if value is not None:
            argv += [flag, value]
        else:
            argv.append(flag)
        code = cli_main(argv)
        assert code == 2, (flag, capsys.readouterr().out)


# ── Step 4: 扫描启发式 ────────────────────────────────────────────────────


def test_closed_constants_verbatim():
    """封闭常量清单逐字抄 spec §3.2:103-104（可测，P1-6）。"""
    assert JUNK_DIRS == frozenset({
        ".git", "node_modules", "dist", "build", "cache", ".venv", "venv",
        "__pycache__", ".pytest_cache", "vendor", "target", "site-packages",
        "coverage", "htmlcov", ".idea", ".vscode", ".sync", ".trash",
        ".obsidian", ".github", ".circleci",
    })
    assert COMMON_DOC_DIRS == frozenset({
        "docs", "doc", "documentation", "wiki", "guide", "guides",
        "manual", "manuals", "手册", "文档", "说明",
    })


def _mk(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_scan_auto_top_level_candidates(tmp_path):
    """顶层目录子树含 .md → 入选；src=顶层目录、dst=1-项目/<name>/<srcdir>。"""
    repo = _mk(tmp_path, "repo")
    (repo / "docs").mkdir()
    (repo / "docs" / "a.md").write_bytes(b"x\n")
    (repo / "src").mkdir()
    (repo / "src" / "deep").mkdir()
    (repo / "src" / "deep" / "b.md").write_bytes(b"x\n")  # 子树递归探测
    (repo / "empty").mkdir()  # 子树无 .md → 不入选
    (repo / "loose.md").write_bytes(b"x\n")  # 顶层文件非目录 → 非候选
    mappings = scan_auto(repo, "repo")
    assert [m["src"] for m in mappings] == ["docs", "src"]  # docs 类优先
    assert mappings[0]["dst"] == "1-项目/repo/docs"
    assert mappings[1]["dst"] == "1-项目/repo/src"
    assert all("\\" not in m["src"] + m["dst"] for m in mappings)


def test_scan_auto_junk_excluded(tmp_path):
    """JUNK_DIRS 不作候选、探测跳过。"""
    repo = _mk(tmp_path, "repo")
    for junk in ("node_modules", "dist", "build", ".git", "__pycache__", "vendor"):
        d = repo / junk
        d.mkdir(parents=True)
        (d / "a.md").write_bytes(b"x\n")
    (repo / "real").mkdir()
    (repo / "real" / "a.md").write_bytes(b"x\n")
    assert [m["src"] for m in scan_auto(repo, "repo")] == ["real"]


def test_scan_auto_probe_skips_junk_subtree(tmp_path):
    """子树内 .md 只在垃圾目录里 → 不入选（探测跳过垃圾）。"""
    repo = _mk(tmp_path, "repo")
    (repo / "real").mkdir()
    (repo / "real" / "node_modules").mkdir()
    (repo / "real" / "node_modules" / "a.md").write_bytes(b"x\n")
    assert scan_auto(repo, "repo") == []


def test_scan_auto_dotfiles_skipped(tmp_path):
    """点开头条目（.foo）一律跳过（候选 + 探测）。"""
    repo = _mk(tmp_path, "repo")
    (repo / ".hidden").mkdir()
    (repo / ".hidden" / "a.md").write_bytes(b"x\n")
    (repo / "visible").mkdir()
    (repo / "visible" / "a.md").write_bytes(b"x\n")
    assert [m["src"] for m in scan_auto(repo, "repo")] == ["visible"]


def test_scan_auto_docs_priority(tmp_path):
    """docs 类名（COMMON_DOC_DIRS）优先排序；其余按名。"""
    repo = _mk(tmp_path, "repo")
    for name in ("zebra", "wiki", "apple"):
        d = repo / name
        d.mkdir()
        (d / "a.md").write_bytes(b"x\n")
    assert [m["src"] for m in scan_auto(repo, "repo")] == ["wiki", "apple", "zebra"]


def test_scan_auto_nested_no_double_map(tmp_path):
    """P1-6：嵌套 docs 不另成映射（杜绝双份入库）——只看顶层一层。"""
    repo = _mk(tmp_path, "repo")
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "nested").mkdir()
    (repo / "docs" / "nested" / "a.md").write_bytes(b"x\n")
    assert [m["src"] for m in scan_auto(repo, "repo")] == ["docs"]


def test_scan_auto_no_symlink_follow(tmp_path):
    """不跟随符号链接（防环）：symlink 不作候选、探测不深入。"""
    repo = _mk(tmp_path, "repo")
    (repo / "real").mkdir()
    (repo / "real" / "a.md").write_bytes(b"x\n")
    try:
        (repo / "loop").symlink_to(repo, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink not permitted on this platform")
    assert [m["src"] for m in scan_auto(repo, "repo")] == ["real"]


def test_scan_auto_symlink_guard_monkeypatched(tmp_path, monkeypatch):
    """Windows 非管理员建不了真 symlink（上一测 skip）——monkeypatch
    is_symlink 验证守卫逻辑本身仍被钉住。"""
    repo = _mk(tmp_path, "repo")
    (repo / "real").mkdir()
    (repo / "real" / "a.md").write_bytes(b"x\n")
    (repo / "fake_link").mkdir()  # 普通目录，但伪装成 symlink
    real_is_symlink = Path.is_symlink

    def fake_is_symlink(self):
        if self.name == "fake_link":
            return True
        return real_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    assert [m["src"] for m in scan_auto(repo, "repo")] == ["real"]


def test_scan_common_closed_list(tmp_path):
    """方式 2：仅匹配 COMMON_DOC_DIRS 顶层，存在哪些提议哪些，不探内容。"""
    repo = _mk(tmp_path, "repo")
    (repo / "docs").mkdir()  # 空目录也提议（不探内容）
    (repo / "手册").mkdir()
    (repo / "random").mkdir()
    (repo / "random" / "a.md").write_bytes(b"x\n")  # 不在清单 → 不提议
    assert [m["src"] for m in scan_common(repo, "repo")] == ["docs", "手册"]


# ── Step 6: manifest 生成 ─────────────────────────────────────────────────


@pytest.mark.parametrize("basename", ["2.0", "on", "yes", "3d"])
def test_build_manifest_ambiguous_scalar_quoted(basename):
    """P1-5b：safe_dump 发射——歧义标量自动引号；round-trip 后 name 仍是
    str 且过 _manifest_error（裸写会被解析成 float/bool → 整个 manifest 被拒）。"""
    m = build_manifest(basename, [{"src": "docs", "dst": f"1-项目/{basename}/docs"}])
    text = yaml.safe_dump(m, allow_unicode=True, sort_keys=False)
    reparsed = yaml.safe_load(text)
    assert isinstance(reparsed["name"], str)
    assert reparsed["name"] == basename
    assert _manifest_error(reparsed) is None


def test_build_manifest_posix_separators():
    """P1-5a：src/dst 一律 .as_posix()——发射物无反斜杠。"""
    m = build_manifest("proj", [{"src": "docs", "dst": "1-项目/proj/docs"}])
    text = yaml.safe_dump(m, allow_unicode=True, sort_keys=False)
    reparsed = yaml.safe_load(text)
    for entry in reparsed["mappings"]:
        assert "\\" not in entry["src"]
        assert "\\" not in entry["dst"]
    assert _manifest_error(reparsed) is None


def test_skeleton_manifest_shape():
    """方式 3：name + 一条示例映射 docs → 1-项目/<name>/docs + exclude: []。"""
    m = skeleton_manifest("proj")
    assert m["name"] == "proj"
    assert m["mappings"] == [{"src": "docs", "dst": "1-项目/proj/docs"}]
    assert m["exclude"] == []
    assert _manifest_error(m) is None


def test_generated_manifest_passes_manifest_error():
    """build_manifest 产物过 client.archive._manifest_error（§3.4）。"""
    m = build_manifest("proj", [{"src": "docs", "dst": "1-项目/proj/docs"}])
    assert _manifest_error(m) is None
    # 发射 round-trip 后仍过（safe_dump 不引入畸形）。
    reparsed = yaml.safe_load(yaml.safe_dump(m, allow_unicode=True, sort_keys=False))
    assert _manifest_error(reparsed) is None


# ── Step 8: register_repo 追加器 ──────────────────────────────────────────


def test_register_idempotent_normcase(tmp_path):
    """P1-4b：大小写异/正反斜杠异 → 归一为同一条，重复注册跳过（零写入）。

    平台契约分叉（normcase 只在 Windows 折叠大小写，POSIX 恒等）：
    Windows——大小写异 = 同一条（跳过零写入）；POSIX——大小写异路径是
    不同条目（追加，钉住实际行为；将来若要 macOS 大小写去重，此钉会报警）。
    正反斜杠形态在 POSIX 为 no-op（路径本无反斜杠），两平台殊途同归。"""
    repo = _mk(tmp_path, "Repo")
    cfg = write_flat_client_yaml(tmp_path, [str(repo)])
    before = cfg.read_bytes()
    if sys.platform.startswith("win"):
        # 大小写不同的同一路径 → normcase 折叠 → 归一相同 → 跳过。
        register_repo(cfg, tmp_path / "repo")
        assert cfg.read_bytes() == before
    else:
        # POSIX normcase 恒等：大小写异 = 不同条目 → 追加（真实契约）。
        register_repo(cfg, tmp_path / "repo")
        assert cfg.read_bytes() != before
        before = cfg.read_bytes()  # 追加后刷新基线，供斜杠形态断言
    # 正斜杠形态 → resolve 后同一条 → 跳过。
    register_repo(cfg, Path(str(repo).replace("\\", "/")))
    assert cfg.read_bytes() == before


def test_register_appends_new_repo(tmp_path):
    """新仓库 → 追加到 repos 尾部，其余行不动。"""
    repo_a = _mk(tmp_path, "a")
    repo_b = _mk(tmp_path, "b")
    cfg = write_flat_client_yaml(tmp_path, [str(repo_a)])
    register_repo(cfg, repo_b)
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    repos = data["archive"]["repos"]
    assert len(repos) == 2
    assert os.path.normcase(str(Path(repos[1]).resolve())) == \
        os.path.normcase(str(repo_b.resolve()))


def test_register_preserves_comments(tmp_path):
    """保注释只增：追加不动其余行（注释原位保留）。"""
    cfg = tmp_path / "client.yaml"
    cfg.write_text(
        "# 机器级配置\n"
        "server_url: http://srv.test\n"
        "archive:\n"
        "  enabled: true\n"
        "  # token 如下\n"
        '  api_token: "tok"\n'
        "  repos:\n"
        "    - D:/a   # 已有仓库\n"
        "    - D:/b\n"
        "  other_key: 1\n",
        encoding="utf-8")
    repo = _mk(tmp_path, "newrepo")
    register_repo(cfg, repo)
    text = cfg.read_text(encoding="utf-8")
    assert "# 机器级配置" in text
    assert "# token 如下" in text
    assert "- D:/a   # 已有仓库" in text
    assert "- D:/b" in text
    assert "other_key: 1" in text
    data = yaml.safe_load(text)
    assert len(data["archive"]["repos"]) == 3


def test_register_missing_section_raises(tmp_path):
    """archive.repos 缺节 → 报错 + 可粘贴 YAML 块（含 api_token:"" / enabled: false）。"""
    cfg = tmp_path / "client.yaml"
    cfg.write_text("server_url: http://srv.test\nvault_dir: D:/v\n", encoding="utf-8")
    repo = _mk(tmp_path, "r")
    with pytest.raises(Exception) as exc_info:
        register_repo(cfg, repo)
    msg = str(exc_info.value)
    assert "archive" in msg and "repos" in msg
    assert 'api_token: ""' in msg
    assert "enabled: false" in msg
    # 原文件零改动。
    assert "server_url" in cfg.read_text(encoding="utf-8")


def test_register_atomic_tmp_replace(tmp_path, monkeypatch):
    """落盘走 tmp + os.replace（P1-4c）。"""
    repo = _mk(tmp_path, "r")
    cfg = write_flat_client_yaml(tmp_path)
    replaced = []
    real_replace = os.replace

    def spy_replace(src, dst):
        replaced.append((str(src), str(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr("client.archive_init.os.replace", spy_replace)
    register_repo(cfg, repo)
    assert replaced and replaced[0][1] == str(cfg)
    assert replaced[0][0] != str(cfg)  # 源是 tmp 文件
    assert not Path(replaced[0][0]).exists()  # tmp 已消费


def test_register_safe_load_fail_aborts(tmp_path):
    """现有文件 safe_load 失败 → 中止不追加、原文件零改动。"""
    cfg = tmp_path / "client.yaml"
    bad = "server_url: [unclosed\narchive:\n  repos:\n"
    cfg.write_text(bad, encoding="utf-8")
    before = cfg.read_bytes()
    repo = _mk(tmp_path, "r")
    with pytest.raises(Exception):
        register_repo(cfg, repo)
    assert cfg.read_bytes() == before


def test_register_flow_style_output_revalidate(tmp_path):
    """r2-P1-2：repos: ['a','b'] flow-style → 追加块式项后 safe_load 失败
    → 中止且原文件字节不变（绝不原子地装上坏 YAML）。"""
    repo = _mk(tmp_path, "r")
    cfg = tmp_path / "client.yaml"
    cfg.write_text(
        "server_url: http://srv.test\n"
        "archive:\n"
        "  enabled: false\n"
        '  api_token: "tok"\n'
        "  repos: ['D:/a', 'D:/b']\n",
        encoding="utf-8")
    before = cfg.read_bytes()
    with pytest.raises(Exception):
        register_repo(cfg, repo)
    assert cfg.read_bytes() == before  # 原文件零改动
    # 无 tmp 残留。
    assert not (tmp_path / "client.yaml.tmp").exists()


def test_register_empty_list_inserts_first(tmp_path):
    """P2-h：repos: 存在但零项 → 插 repos: 行后作首项。"""
    cfg = tmp_path / "client.yaml"
    cfg.write_text(
        "server_url: http://srv.test\n"
        "archive:\n"
        "  enabled: false\n"
        "  repos:\n"
        "  other_key: 1\n",
        encoding="utf-8")
    repo = _mk(tmp_path, "r")
    register_repo(cfg, repo)
    text = cfg.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    repos = data["archive"]["repos"]
    assert len(repos) == 1
    assert os.path.normcase(str(Path(repos[0]).resolve())) == \
        os.path.normcase(str(repo.resolve()))
    # 插在 repos: 行后、other_key 之前（只增不改）。
    lines = text.splitlines()
    repos_idx = next(i for i, ln in enumerate(lines) if ln.strip() == "repos:")
    assert lines[repos_idx + 1].strip().startswith("- ")
    assert "other_key: 1" in text


def test_register_empty_flow_list_inserts_first(tmp_path):
    """repos: []（flow 空列表）→ 行改写为块式 + 首项（输出仍合法）。"""
    cfg = tmp_path / "client.yaml"
    cfg.write_text(
        "server_url: http://srv.test\n"
        "archive:\n"
        "  repos: []\n",
        encoding="utf-8")
    repo = _mk(tmp_path, "r")
    register_repo(cfg, repo)
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert len(data["archive"]["repos"]) == 1


def test_register_legacy_shell_rejected(tmp_path):
    """P2-6：旧 client.archive.repos 两层嵌套 → 拒绝 + 提示先迁移。"""
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "client:\n"
        "  server_url: http://srv.test\n"
        "  vault_dir: D:/v\n"
        "  device_name: d\n"
        "  archive:\n"
        "    repos:\n"
        "      - D:/a\n",
        encoding="utf-8")
    before = cfg.read_bytes()
    repo = _mk(tmp_path, "r")
    with pytest.raises(Exception) as exc_info:
        register_repo(cfg, repo)
    assert "迁移" in str(exc_info.value)
    assert cfg.read_bytes() == before


def test_atomic_write_yaml_revalidates(tmp_path):
    """_atomic_write_yaml：坏文本 → raise、原文件零改动、无 tmp 残留。"""
    cfg = tmp_path / "client.yaml"
    cfg.write_text("a: 1\n", encoding="utf-8")
    before = cfg.read_bytes()
    with pytest.raises(Exception):
        _atomic_write_yaml(cfg, "a: [unclosed\n")
    assert cfg.read_bytes() == before
    assert not (tmp_path / "client.yaml.tmp").exists()
    # 好文本 → 落盘。
    _atomic_write_yaml(cfg, "a: 2\n")
    assert yaml.safe_load(cfg.read_text(encoding="utf-8")) == {"a": 2}


# ── Step 10: 守卫 + 写序 + EOF + 旧形态 ───────────────────────────────────


def test_init_existing_manifest_guard(tmp_path, monkeypatch, capsys):
    """<PATH>/archive.manifest.yaml 已存在 → 不覆盖、exit 3（任何方式）。"""
    repo = _mk(tmp_path, "proj")
    (repo / MANIFEST_NAME).write_text("name: old\nmappings: []\n", encoding="utf-8")
    before = (repo / MANIFEST_NAME).read_bytes()
    cfg = write_flat_client_yaml(tmp_path)
    feed_input(monkeypatch, ["3"])
    code = cli_main(["-c", str(cfg), "init", str(repo)])
    assert code == 3
    assert "已存在" in capsys.readouterr().err
    assert (repo / MANIFEST_NAME).read_bytes() == before  # 不覆盖


def test_init_path_not_dir_exit3(tmp_path, capsys):
    """PATH 非目录 → exit 3。"""
    f = tmp_path / "file.txt"
    f.write_text("x", encoding="utf-8")
    cfg = write_flat_client_yaml(tmp_path)
    code = cli_main(["-c", str(cfg), "init", str(f)])
    assert code == 3
    assert "不是目录" in capsys.readouterr().err


def test_init_missing_repos_section_exit3(tmp_path, monkeypatch, capsys):
    """archive.repos 缺节 → exit 3 + 可粘贴 YAML 块（P2-k）。"""
    repo = _mk(tmp_path, "proj")
    cfg = tmp_path / "client.yaml"
    cfg.write_text("server_url: http://srv.test\nvault_dir: D:/v\n"
                   "device_name: d\n", encoding="utf-8")
    code = cli_main(["-c", str(cfg), "init", str(repo)])
    assert code == 3
    err = capsys.readouterr().err
    assert 'api_token: ""' in err and "enabled: false" in err
    assert not (repo / MANIFEST_NAME).exists()  # 守卫前置：零写入


def test_init_name_collision_guard(tmp_path, monkeypatch, capsys):
    """P2-8：与已注册仓库 manifest name 撞 → exit 3 + 提示改名/--name。"""
    other = _mk(tmp_path, "other")
    (other / MANIFEST_NAME).write_text(
        "name: dup\nmappings:\n  - {src: docs, dst: 1-项目/dup/docs}\n",
        encoding="utf-8")
    repo = _mk(tmp_path, "dup")  # basename 撞已注册仓库的 manifest name
    cfg = write_flat_client_yaml(tmp_path, [str(other)])
    feed_input(monkeypatch, ["3"])
    code = cli_main(["-c", str(cfg), "init", str(repo)])
    assert code == 3
    err = capsys.readouterr().err
    assert "撞名" in err and "--name" in err
    assert not (repo / MANIFEST_NAME).exists()  # 守卫前置：零写入


def test_init_legacy_form_exit3(tmp_path, monkeypatch, capsys):
    """P2-6：-c config.yaml（旧 client: 外壳）跑 init → exit 3 + 迁移提示。"""
    repo = _mk(tmp_path, "proj")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "client:\n"
        "  server_url: http://srv.test\n"
        f"  vault_dir: {(tmp_path / 'vault').as_posix()}\n"
        "  device_name: d\n"
        "  archive:\n"
        "    repos: []\n",
        encoding="utf-8")
    feed_input(monkeypatch, ["3"])
    code = cli_main(["-c", str(cfg), "init", str(repo)])
    assert code == 3
    err = capsys.readouterr().err
    assert "迁移" in err
    assert not (repo / MANIFEST_NAME).exists()  # 守卫前置：零写入


def test_init_eof_aborts_no_write(tmp_path, monkeypatch, capsys):
    """P2-4：交互输入点遇 EOF → 中止 exit 3，绝不写骨架 + 改全局。

    菜单点 EOF（无 --yes 也救不了菜单）与确认点 EOF（方式 1 扫到映射后）
    都钉住：零写入（manifest 不出现、client.yaml 字节不变）。"""
    repo = _mk(tmp_path, "proj")
    (repo / "docs").mkdir()
    (repo / "docs" / "a.md").write_bytes(b"x\n")
    cfg = write_flat_client_yaml(tmp_path)
    before = cfg.read_bytes()
    # 菜单点 EOF：stdin 空（feed_input 耗尽即 EOF）。
    feed_input(monkeypatch, [])
    code = cli_main(["-c", str(cfg), "init", str(repo)])
    assert code == 3
    assert "--yes" in capsys.readouterr().err
    assert not (repo / MANIFEST_NAME).exists()
    assert cfg.read_bytes() == before
    # 确认点 EOF：菜单答 1（扫到 docs），确认无输入。
    feed_input(monkeypatch, ["1"])
    code = cli_main(["-c", str(cfg), "init", str(repo)])
    assert code == 3
    assert "--yes" in capsys.readouterr().err
    assert not (repo / MANIFEST_NAME).exists()  # fail-safe：不写
    assert cfg.read_bytes() == before


def test_init_menu_invalid_reask_max3(tmp_path, monkeypatch, capsys):
    """非法菜单输入重问，上限 3 次后 exit 3（零写入）。"""
    repo = _mk(tmp_path, "proj")
    cfg = write_flat_client_yaml(tmp_path)
    before = cfg.read_bytes()
    feed_input(monkeypatch, ["x", "y", "z"])
    code = cli_main(["-c", str(cfg), "init", str(repo)])
    assert code == 3
    out = capsys.readouterr().out
    # 重问上限 3：三次「输入无效」提示（monkeypatch 的 input 不回显 prompt，
    # 数 print 出来的无效提示）。
    assert out.count("输入无效，请输入 1/2/3") == 3
    assert not (repo / MANIFEST_NAME).exists()
    assert cfg.read_bytes() == before


def test_init_yes_skips_confirm(tmp_path, monkeypatch, capsys):
    """--yes 跳过写入确认（方式 1 扫到映射 → 直接写，无确认提问）。"""
    repo = _mk(tmp_path, "proj")
    (repo / "docs").mkdir()
    (repo / "docs" / "a.md").write_bytes(b"x\n")
    cfg = write_flat_client_yaml(tmp_path)
    asked = []
    answers = iter(["1"])

    def spy_input(prompt=""):
        asked.append(prompt)
        try:
            return next(answers)
        except StopIteration:
            raise EOFError

    monkeypatch.setattr("builtins.input", spy_input)
    code = cli_main(["-c", str(cfg), "init", str(repo), "--yes"])
    assert code == 0, capsys.readouterr().out
    assert not any("写入？" in p for p in asked)  # 无确认提问
    assert (repo / MANIFEST_NAME).is_file()
    data = yaml.safe_load((repo / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert data["mappings"][0]["src"] == "docs"


def test_init_no_confirm_n_falls_to_skeleton(tmp_path, monkeypatch, capsys):
    """确认答 N → 改写基础骨架 + 注册（= 方式 3 产物，不重跑）。"""
    repo = _mk(tmp_path, "proj")
    (repo / "docs").mkdir()
    (repo / "docs" / "a.md").write_bytes(b"x\n")
    cfg = write_flat_client_yaml(tmp_path)
    feed_input(monkeypatch, ["1", "n"])
    code = cli_main(["-c", str(cfg), "init", str(repo)])
    assert code == 0, capsys.readouterr().out
    data = yaml.safe_load((repo / MANIFEST_NAME).read_text(encoding="utf-8"))
    # 骨架：仅 docs → 1-项目/<name>/docs 一条示例映射。
    assert data["mappings"] == [{"src": "docs", "dst": "1-项目/proj/docs"}]
    cfg_data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert len(cfg_data["archive"]["repos"]) == 1  # N 分支也注册


def test_init_write_order_register_then_manifest(tmp_path, monkeypatch, capsys):
    """D11：先注册（原子）后写 manifest；注册成功 + manifest 失败 →
    报错明确报哪步成哪步没成；repo 优雅跳过 + 重跑自愈。"""
    repo = _mk(tmp_path, "proj")
    (repo / "docs").mkdir()
    (repo / "docs" / "a.md").write_bytes(b"x\n")
    cfg = write_flat_client_yaml(tmp_path)
    # manifest 写入炸（OSError）——注册应已成功。flag 控制，勿 monkeypatch.undo
    # （undo 会连 autouse 的 MD_REPO_HOME 缝一起撤）。
    boom = {"on": True}
    real_write = Path.write_text

    def boom_write(self, *a, **k):
        if boom["on"] and self.name == MANIFEST_NAME:
            raise OSError("disk on fire")
        return real_write(self, *a, **k)

    monkeypatch.setattr(Path, "write_text", boom_write)
    feed_input(monkeypatch, ["3"])
    code = cli_main(["-c", str(cfg), "init", str(repo), "--yes"])
    assert code == 3
    err = capsys.readouterr().err
    assert "注册已成功" in err and "manifest 写入未成功" in err
    # 注册已成功（client.yaml 含 repo）→ 重跑自愈：manifest 守卫过 + 注册幂等。
    cfg_data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert len(cfg_data["archive"]["repos"]) == 1
    boom["on"] = False
    feed_input(monkeypatch, ["3"])
    code = cli_main(["-c", str(cfg), "init", str(repo), "--yes"])
    assert code == 0, capsys.readouterr().out
    assert (repo / MANIFEST_NAME).is_file()
    # 重跑后注册仍幂等（不重复追加）。
    cfg_data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert len(cfg_data["archive"]["repos"]) == 1


def test_init_scan_empty_exit3(tmp_path, monkeypatch, capsys):
    """方式 1/2 扫不到 → 「未检测到可归档目录」+ manifest 示例，exit 3
    （不写半截无效 manifest）。"""
    repo = _mk(tmp_path, "proj")  # 空仓库
    cfg = write_flat_client_yaml(tmp_path)
    before = cfg.read_bytes()
    feed_input(monkeypatch, ["1"])
    code = cli_main(["-c", str(cfg), "init", str(repo)])
    assert code == 3
    err = capsys.readouterr().err
    assert "未检测到可归档目录" in err
    assert "name: my-project" in err  # manifest 格式示例
    assert not (repo / MANIFEST_NAME).exists()
    assert cfg.read_bytes() == before
    # 方式 2 同样。
    feed_input(monkeypatch, ["2"])
    code = cli_main(["-c", str(cfg), "init", str(repo)])
    assert code == 3
    assert "未检测到可归档目录" in capsys.readouterr().err


def test_init_default_path_is_cwd(tmp_path, monkeypatch, capsys):
    """PATH 缺省 = cwd。"""
    repo = _mk(tmp_path, "proj")
    cfg = write_flat_client_yaml(tmp_path)
    monkeypatch.chdir(repo)
    feed_input(monkeypatch, ["3"])
    code = cli_main(["-c", str(cfg), "init", "--name", "proj", "--yes"])
    assert code == 0, capsys.readouterr().out
    assert (repo / MANIFEST_NAME).is_file()


def test_init_no_yes_warning_for_init(tmp_path, monkeypatch, capsys, caplog):
    """P2-3：init 的 --yes 是配套跳确认，合法——不吃「本次无作用」误导告警。"""
    repo = _mk(tmp_path, "proj")
    cfg = write_flat_client_yaml(tmp_path)
    feed_input(monkeypatch, ["3"])
    with caplog.at_level("WARNING"):
        code = cli_main(["-c", str(cfg), "init", str(repo), "--yes"])
    assert code == 0
    assert "本次无作用" not in caplog.text
