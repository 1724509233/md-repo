"""Tests for the vault-archive-flywheel client half (card ②).

Pins (spec §5 [v9] client-archiver 钉 + task card ② acceptance):
- try/isolate: archive failures never affect the sync round; loop survives.
- zero vault read/write: static (no ``vault_dir`` token in core source) +
  behavioral (vault sample bytes untouched).
- no ``archive:`` section → zero actions; missing/malformed manifest → repo
  skipped, no crash; local duplicate manifest names → both rejected.
- independent interval cadence (decoupled from poll_interval).
- uptodate items never upload content (/apply request body pin).
- ``--stale``/``--status`` table is the /plan projection (same source).
- normalization/hash expectations pinned per D3′ (NFC/NFD equal, CRLF equal).
- CLI exit codes 0/3/10 (2 reserved for argparse usage errors).
"""
from __future__ import annotations

import hashlib
import json
import logging
import unicodedata
from pathlib import Path

import httpx
import pytest

import client.archive as ca
from client.archive import (
    APPLY_BATCH_MAX,
    ArchiveSettings,
    archive_settings,
    archive_sha,
    collect_items,
    load_manifest,
    normalize_text,
    run_archive_cycle,
    run_archive_loop,
    validate_targets,
)
from client.archive_cli import cli_main

# ── helpers ───────────────────────────────────────────────────────────────

MANIFEST = """\
name: md-repo
mappings:
  - {{src: docs, dst: 1-项目/md-repo/docs}}
  - {{src: AGENTS.md, dst: 1-项目/md-repo/AGENTS-snapshot.md}}
exclude: ["**/*-preview.html"]
"""


def make_repo(tmp_path: Path, name: str = "md-repo", manifest: str | None = None) -> Path:
    repo = tmp_path / name
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "a.md").write_bytes(b"hello\n")
    (repo / "docs" / "x-preview.html").write_bytes(b"<html>preview</html>\n")
    (repo / "AGENTS.md").write_bytes(b"agents\n")
    (repo / "archive.manifest.yaml").write_text(
        manifest if manifest is not None else MANIFEST.format(), encoding="utf-8")
    return repo


def settings_for(*repos: Path, token: str = "tok") -> ArchiveSettings:
    return ArchiveSettings(
        server_url="http://srv.test",
        api_token=token,
        interval_minutes=15,
        repos=list(repos),
    )


_REAL_HTTPX_CLIENT = httpx.Client  # captured before any monkeypatching


def fake_http(handler):
    """httpx.Client factory wired to a MockTransport (repo test convention);
    headers survive so the X-Archive-Token pin can assert on them."""
    real = _REAL_HTTPX_CLIENT

    def factory(*args, **kwargs):
        kwargs.pop("timeout", None)
        return real(transport=httpx.MockTransport(handler), *args, **kwargs)

    return factory


def plan_response(hashes, verdict_fn=None, vault_sha_fn=None):
    verdicts = []
    for h in hashes:
        verdict = (verdict_fn or (lambda _: "apply"))(h["dst"])
        v = {"dst": h["dst"], "verdict": verdict, "reason": "test"}
        if vault_sha_fn is not None:
            v["vault_sha"] = vault_sha_fn(h["dst"])
        verdicts.append(v)
    counts = {}
    for v in verdicts:
        counts[v["verdict"]] = counts.get(v["verdict"], 0) + 1
    return {"target": "md-repo", "verdicts": verdicts, "counts": counts,
            "pin_drift": False}


# ── 归一化/哈希期望值钉（D3′） ───────────────────────────────────────────


def test_normalize_pins_exact_spec_bytes():
    # BOM + CRLF + 行尾空白 → NFC/LF/去 BOM/去行尾空白
    raw = "\ufeffa  \r\nbb\t\r\nccc\r".encode("utf-8")
    # 行尾空白逐行去除；行结构（含末尾换行）保留
    assert normalize_text(raw) == "a\nbb\nccc\n"
    # 已知样本钉死（sha256("hello\n")[:12] = 5891b5b522d5）
    assert archive_sha(b"hello\n") == "5891b5b522d5"
    assert archive_sha(b"hello\n") == hashlib.sha256(b"hello\n").hexdigest()[:12]
    assert len(archive_sha(b"x")) == 12
    assert archive_sha(b"x") == archive_sha(b"x").lower()


def test_normalize_nfc_nfd_and_crlf_and_bom_equal():
    nfc = "café\n".encode("utf-8")                                   # NFC 组合形
    nfd = unicodedata.normalize("NFD", "café\n").encode("utf-8")     # NFD 分解形
    assert archive_sha(nfc) == archive_sha(nfd) == "7b49b9e063bd"
    assert (archive_sha(b"a\r\nb\r\n") == archive_sha(b"a\nb\n")
            == hashlib.sha256(b"a\nb\n").hexdigest()[:12])
    assert archive_sha(b"\xef\xbb\xbfa\r\nb\t \n") == archive_sha(b"a\nb\n")


# ── manifest / 校验 ──────────────────────────────────────────────────────


def test_manifest_missing_or_malformed_skips_repo(tmp_path, caplog):
    (tmp_path / "bare").mkdir()
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "archive.manifest.yaml").write_text("{{{ :-", encoding="utf-8")
    bad2 = tmp_path / "bad2"
    bad2.mkdir()
    (bad2 / "archive.manifest.yaml").write_text("name: x\n", encoding="utf-8")  # no mappings
    with caplog.at_level(logging.INFO, logger="client.archive"):
        targets = validate_targets(settings_for(tmp_path / "bare", bad, bad2))
    assert targets == []
    assert sum("repo skipped" in r.message for r in caplog.records) == 3


def test_local_duplicate_names_reject_both(tmp_path, caplog):
    r1 = make_repo(tmp_path / "one", name="one")
    r2 = make_repo(tmp_path / "two", name="two")  # manifest name 同为 md-repo
    with caplog.at_level(logging.WARNING):
        targets = validate_targets(settings_for(r1, r2))
    assert targets == []
    assert any("duplicate manifest name" in r.message for r in caplog.records)


def test_flatten_collision_is_hard_error(tmp_path):
    repo = tmp_path / "collide"
    (repo / "a" / "d").mkdir(parents=True)
    (repo / "b" / "d").mkdir(parents=True)
    (repo / "a" / "d" / "x.md").write_bytes(b"1\n")
    (repo / "b" / "d" / "x.md").write_bytes(b"2\n")
    (repo / "archive.manifest.yaml").write_text(
        "name: collide\nmappings:\n"
        "  - {src: a, dst: out, flatten: true}\n"
        "  - {src: b, dst: out, flatten: true}\n", encoding="utf-8")
    manifest = load_manifest(repo)
    with pytest.raises(ca.ArchiveError, match="collision"):
        collect_items(repo, manifest)


def test_exclude_glob_filters_items(tmp_path):
    repo = make_repo(tmp_path / "ex")
    items = collect_items(repo, load_manifest(repo))
    dsts = {i.dst for i in items}
    assert dsts == {"1-项目/md-repo/docs/a.md", "1-项目/md-repo/AGENTS-snapshot.md"}


def test_interval_bounds_disable_without_crash(caplog):
    class _Cfg:
        server_url = "http://srv"
        archive = {"enabled": True, "interval_minutes": 2, "repos": []}

    with caplog.at_level(logging.WARNING):
        assert archive_settings(_Cfg()) is None
    assert any("interval_minutes" in r.message for r in caplog.records)


def test_no_archive_section_means_none():
    class _Cfg:
        server_url = "http://srv"
        archive = None

    assert archive_settings(_Cfg()) is None
    # enabled=false（自动壳门控）→ None；CLI 手动壳绕过（门控独立 r4-P1-3）
    class _Disabled(_Cfg):
        archive = {"enabled": False, "repos": ["~/x"]}

    assert archive_settings(_Disabled()) is None
    assert archive_settings(_Disabled(), honor_enabled=False) is not None


def test_repos_tilde_expanded():
    class _Cfg:
        server_url = "http://srv"
        archive = {"enabled": True, "interval_minutes": 15, "repos": ["~/some-repo"]}

    s = archive_settings(_Cfg())
    assert s.repos == [Path.home() / "some-repo"]


# ── 两步协议 / 零 vault / 零上传 ─────────────────────────────────────────


def test_plan_apply_heartbeat_contract(tmp_path):
    repo = make_repo(tmp_path / "repo")
    captured = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        captured.append((req.url.path, req.headers.get("X-Archive-Token"), body))
        if req.url.path == "/api/archive/plan":
            return httpx.Response(200, json=plan_response(body["hashes"]))
        if req.url.path == "/api/archive/apply":
            return httpx.Response(200, json={
                "batch_id": body["batch_id"],
                "results": [{"dst": i["dst"], "status": "written", "detail": "",
                             "snapshot": None} for i in body["items"]],
                "overwritten_vault_edits": 0})
        return httpx.Response(200, json={"stored": True, "last_ok": "x"})

    targets = validate_targets(settings_for(repo))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(ca.httpx, "Client", fake_http(handler))
        run_archive_cycle(settings_for(repo), targets)

    paths = [c[0] for c in captured]
    assert paths == ["/api/archive/plan", "/api/archive/apply", "/api/archive/heartbeat"]
    assert all(tok == "tok" for _, tok, _ in captured)
    plan_body = captured[0][2]
    assert plan_body["target"] == "md-repo"
    assert plan_body["git_rev"] == "unknown"  # tmp repo is not a git checkout
    assert plan_body["dst_roots"] == ["1-项目/md-repo/AGENTS-snapshot.md",
                                      "1-项目/md-repo/docs"]
    assert {h["dst"] for h in plan_body["hashes"]} == {
        "1-项目/md-repo/docs/a.md", "1-项目/md-repo/AGENTS-snapshot.md"}
    apply_body = captured[1][2]
    assert apply_body["batch_id"] == captured[2][2]["batch_id"]
    assert captured[2][2]["ok"] is True


def test_uptodate_content_never_uploaded(tmp_path):
    repo = make_repo(tmp_path / "repo")
    apply_bodies = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if req.url.path == "/api/archive/plan":
            return httpx.Response(200, json=plan_response(
                body["hashes"],
                verdict_fn=lambda dst: "uptodate" if dst.endswith("a.md") else "apply"))
        if req.url.path == "/api/archive/apply":
            apply_bodies.append(body)
            return httpx.Response(200, json={
                "batch_id": body["batch_id"],
                "results": [{"dst": i["dst"], "status": "written", "detail": "",
                             "snapshot": None} for i in body["items"]],
                "overwritten_vault_edits": 0})
        return httpx.Response(200, json={"stored": True, "last_ok": "x"})

    targets = validate_targets(settings_for(repo))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(ca.httpx, "Client", fake_http(handler))
        run_archive_cycle(settings_for(repo), targets)

    assert len(apply_bodies) == 1
    uploaded = {i["dst"] for i in apply_bodies[0]["items"]}
    assert uploaded == {"1-项目/md-repo/AGENTS-snapshot.md"}  # uptodate 项零上传
    contents = [i["content"] for i in apply_bodies[0]["items"]]
    assert all("hello" not in c for c in contents)


def test_apply_batches_at_most_200_items(tmp_path):
    repo = tmp_path / "big"
    (repo / "docs").mkdir(parents=True)
    for n in range(APPLY_BATCH_MAX + 50):
        (repo / "docs" / f"f{n:03d}.md").write_bytes(f"c{n}\n".encode())
    (repo / "archive.manifest.yaml").write_text(
        "name: big\nmappings:\n  - {src: docs, dst: out}\n", encoding="utf-8")
    sizes = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if req.url.path == "/api/archive/plan":
            return httpx.Response(200, json=plan_response(body["hashes"]))
        if req.url.path == "/api/archive/apply":
            sizes.append(len(body["items"]))
            return httpx.Response(200, json={
                "batch_id": body["batch_id"],
                "results": [{"dst": i["dst"], "status": "written", "detail": "",
                             "snapshot": None} for i in body["items"]],
                "overwritten_vault_edits": 0})
        return httpx.Response(200, json={"stored": True, "last_ok": "x"})

    targets = validate_targets(settings_for(repo))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(ca.httpx, "Client", fake_http(handler))
        run_archive_cycle(settings_for(repo), targets)

    assert sizes == [APPLY_BATCH_MAX, 50]


# ── 零 vault 读写（设计公理） ────────────────────────────────────────────


def test_core_module_has_no_vault_reference():
    src = Path(ca.__file__).read_text(encoding="utf-8")
    assert "vault_dir" not in src  # 静态钉：归档核心永不引用本地 vault 副本


def test_archive_cycle_leaves_vault_untouched(tmp_path):
    vault = tmp_path / "vault"
    (vault / "1-项目" / "md-repo").mkdir(parents=True)
    sentinel = vault / "1-项目" / "md-repo" / "note.md"
    sentinel.write_bytes(b"untouched\n")
    before = {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}

    repo = make_repo(tmp_path / "repo")

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if req.url.path == "/api/archive/plan":
            return httpx.Response(200, json=plan_response(body["hashes"]))
        if req.url.path == "/api/archive/apply":
            return httpx.Response(200, json={
                "batch_id": body["batch_id"],
                "results": [{"dst": i["dst"], "status": "written", "detail": "",
                             "snapshot": None} for i in body["items"]],
                "overwritten_vault_edits": 0})
        return httpx.Response(200, json={"stored": True, "last_ok": "x"})

    targets = validate_targets(settings_for(repo))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(ca.httpx, "Client", fake_http(handler))
        run_archive_cycle(settings_for(repo), targets)

    after = {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}
    assert after == before  # 行为钉：vault 样本字节不变、零新增


# ── try/isolate：归档异常绝不影响 sync 轮 ────────────────────────────────


def test_archive_errors_never_raise_into_caller(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo")

    def dead(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("server down")

    monkeypatch.setattr(ca.httpx, "Client", fake_http(dead))
    targets = validate_targets(settings_for(repo))
    run_archive_cycle(settings_for(repo), targets)  # must not raise


def test_archive_loop_survives_cycle_exceptions(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    calls = []

    def boom(settings, targets):
        calls.append(1)
        raise RuntimeError("archive exploded")

    monkeypatch.setattr(ca, "run_archive_cycle", boom)

    def fake_sleep(seconds):
        calls.append(("sleep", seconds))

    run_archive_loop(settings_for(repo), sleep=fake_sleep, max_cycles=2)
    assert calls.count(1) == 2  # 第一轮炸了，第二轮照跑——异常被吞并继续
    assert ("sleep", 900) in calls


def test_archive_step_does_not_disturb_sync_round(tmp_path, monkeypatch):
    # 行为钉：归档步彻底炸裂（连接失败）后，sync 轮照常完成。
    from client.config import ClientConfig
    from client.sync import sync_once

    vault = tmp_path / "vault"
    vault.mkdir()
    cfg = ClientConfig(server_url="http://testserver", vault_dir=vault,
                       device_name="test", poll_interval=60)

    def dead(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("server down")

    repo = make_repo(tmp_path / "repo")
    targets = validate_targets(settings_for(repo))
    monkeypatch.setattr(ca.httpx, "Client", fake_http(dead))
    run_archive_cycle(settings_for(repo), targets)  # 归档全灭，零抛出

    def sync_ok(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"to_pull": [], "to_push": [],
                                         "to_delete": [], "conflicts": []})

    monkeypatch.setattr("client.sync.httpx.Client", fake_http(sync_ok))
    state = sync_once(cfg, {"last_sync": ""})
    assert "last_sync" in state  # sync 轮完好


def test_main_mounts_archive_thread_only_when_configured(tmp_path, monkeypatch):
    import client.main as cm

    started = []
    monkeypatch.setattr(cm.threading, "Thread",
                        lambda **kw: started.append(kw) or type("T", (), {"start": lambda s: None})())
    monkeypatch.setattr(cm, "run_polling_loop", lambda cfg: None)
    cfg_file = tmp_path / "config.yaml"
    repo = make_repo(tmp_path / "repo")

    def run(enabled: bool):
        cfg_file.write_text(
            "client:\n  server_url: http://s\n  vault_dir: ./v\n  device_name: d\n"
            f"  archive:\n    enabled: {'true' if enabled else 'false'}\n"
            f"    interval_minutes: 15\n    api_token: t\n    repos: ['{repo}']\n",
            encoding="utf-8")
        started.clear()
        cm.main([str(cfg_file)])

    run(True)
    assert len(started) == 1 and started[0]["name"] == "client-archive"
    run(False)
    assert started == []  # enabled=false → 线程不启动 = 零动作


# ── interval 独立节拍 ────────────────────────────────────────────────────


def test_interval_cadence_decoupled_from_poll(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    calls = []
    monkeypatch.setattr(ca, "run_archive_cycle", lambda s, t: calls.append(1))
    s = settings_for(repo)
    s.interval_minutes = 42
    run_archive_loop(s, sleep=lambda sec: calls.append(("sleep", sec)), max_cycles=1)
    assert calls == [1, ("sleep", 42 * 60)]  # 节拍 = interval_minutes，非 poll_interval


def test_idle_loop_without_valid_targets(tmp_path, monkeypatch):
    (tmp_path / "nowhere").mkdir()
    slept = []
    monkeypatch.setattr(ca, "run_archive_cycle",
                        lambda s, t: pytest.fail("cycle must not run without targets"))
    run_archive_loop(settings_for(tmp_path / "nowhere"), sleep=slept.append, max_cycles=1)
    assert slept == []


# ── CLI ───────────────────────────────────────────────────────────────────


def _write_cli_config(tmp_path: Path, repo: Path, vault: Path | None = None) -> str:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "client:\n"
        "  server_url: http://srv.test\n"
        f"  vault_dir: {vault or tmp_path / 'vault'}\n"
        "  device_name: d\n"
        "  archive:\n"
        "    enabled: false\n"
        "    interval_minutes: 15\n"
        "    api_token: tok\n"
        f"    repos: ['{repo}']\n", encoding="utf-8")
    return str(cfg)


def _cli_handler(store, verdicts_fn=lambda dst: "apply", vault_sha_fn=None):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        store.append((req.url.path, body))
        if req.url.path == "/api/archive/plan":
            return httpx.Response(200, json=plan_response(
                body["hashes"], verdicts_fn, vault_sha_fn))
        if req.url.path == "/api/archive/apply":
            return httpx.Response(200, json={
                "batch_id": body["batch_id"],
                "results": [{"dst": i["dst"], "status": "written", "detail": "",
                             "snapshot": None} for i in body["items"]],
                "overwritten_vault_edits": 0})
        return httpx.Response(200, json={"stored": True, "last_ok": "x"})

    return handler


def test_cli_stale_is_plan_projection(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")
    store = []
    monkeypatch.setattr(ca.httpx, "Client", fake_http(
        _cli_handler(store, lambda dst: "uptodate" if dst.endswith("a.md") else "tampered")))
    code = cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo", "--stale"])
    assert code == 10  # 有待处理未执行（2 恒归 argparse usage error）
    out = capsys.readouterr().out
    assert "tampered" in out and "1-项目/md-repo/AGENTS-snapshot.md" in out
    assert "✓ 1 已是最新 · 待归档 1：新建 0 / 覆盖 0 / 销毁性覆盖 1" in out
    assert "图例：tampered=vault 手改将被仓库内容覆盖" in out
    # --stale 与 /plan 同源：只打了 /plan，没有 /apply
    assert [p for p, _ in store] == ["/api/archive/plan"]


def test_cli_status_alias_equivalent(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")
    handler = _cli_handler([], lambda dst: "uptodate" if dst.endswith("a.md") else "tampered")
    outs = []
    for flag in ("--stale", "--status"):
        monkeypatch.setattr(ca.httpx, "Client", fake_http(handler))
        code = cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo", flag])
        outs.append((code, capsys.readouterr().out))
    assert outs[0] == outs[1] and outs[0][0] == 10


def test_cli_show_config_lists_repos_and_mappings(tmp_path, monkeypatch, capsys):
    """--show：本地配置一览，零网络（httpx.Client 一旦被调用即炸）零写入。"""
    repo = make_repo(tmp_path / "repo")
    def _boom(*a, **k):
        raise AssertionError("--show must not touch the network")
    monkeypatch.setattr(ca.httpx, "Client", _boom)
    files = sorted(p.relative_to(repo) for p in repo.rglob("*"))
    contents = {p: (repo / p).read_bytes() for p in files if (repo / p).is_file()}
    code = cli_main(["-c", _write_cli_config(tmp_path, repo), "--show"])
    assert code == 0
    out = capsys.readouterr().out
    assert "md-repo" in out
    assert "docs" in out and "1-项目/md-repo/docs" in out
    assert "api_token" in out
    # 零写入：文件集与内容一字不变
    assert sorted(p.relative_to(repo) for p in repo.rglob("*")) == files
    assert {p: (repo / p).read_bytes() for p in files if (repo / p).is_file()} == contents


def test_cli_exit_codes(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")

    # 0 — 全部 uptodate
    monkeypatch.setattr(ca.httpx, "Client", fake_http(
        _cli_handler([], lambda dst: "uptodate")))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                     "--stale"]) == 0

    # 10 — 有待处理未执行（--dry-run）
    monkeypatch.setattr(ca.httpx, "Client", fake_http(_cli_handler([])))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                     "--dry-run"]) == 10

    # 0 — --all --yes 成功
    store = []
    monkeypatch.setattr(ca.httpx, "Client", fake_http(_cli_handler(store)))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                     "--all", "--yes"]) == 0
    assert [p for p, _ in store] == ["/api/archive/plan", "/api/archive/apply",
                                     "/api/archive/heartbeat"]

    # 3 — 服务器不可达 = 硬失败（带尝试的 URL + --offline 灾备提示）
    def dead(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(ca.httpx, "Client", fake_http(dead))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                     "--stale"]) == 3
    err = capsys.readouterr().err
    assert "http://srv.test" in err
    assert "--offline 灾备" in err


def test_cli_target_auto_selected_by_cwd(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")
    monkeypatch.setattr(ca.httpx, "Client", fake_http(
        _cli_handler([], lambda dst: "uptodate")))
    monkeypatch.chdir(repo / "docs")  # cwd 在 repo_path 之下 → 自动选中
    code = cli_main(["-c", _write_cli_config(tmp_path, repo), "--stale"])
    assert code == 0


def test_cli_offline_full_chain_writes_locally(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")
    vault = tmp_path / "vault"
    dst = vault / "1-项目" / "md-repo" / "docs" / "a.md"
    dst.parent.mkdir(parents=True)
    dst.write_text("stale copy\n", encoding="utf-8")  # 无 frontmatter 且内容不等 → drifted
    tampered = vault / "1-项目" / "md-repo" / "AGENTS-snapshot.md"
    tampered.write_text(
        "---\narchive_sha: 000000000000\narchive_repo: md-repo\n---\nuser edit\n",
        encoding="utf-8")

    monkeypatch.setattr(ca.httpx, "Client", lambda *a, **k: pytest.fail(
        "offline must not touch the network"))
    # 离线销毁闸门：两个销毁项（drifted+tampered）即使 --yes 也逐项确认——全 y
    prompts: list[str] = []
    monkeypatch.setattr("builtins.input",
                        lambda p="": (prompts.append(p), "y")[1])
    code = cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--offline", "--all", "--yes"])
    assert code == 0
    out = capsys.readouterr().out
    assert "drifted" in out and "tampered" in out
    assert sum("写入？[y/N]" in p for p in prompts) == 2  # 逐项目视确认各一次
    # 灾备直写：frontmatter 注入 + 仓库正文；豁免仅记账/快照/归因
    assert dst.read_text(encoding="utf-8").startswith("---\narchive_sha: 5891b5b522d5\n")
    assert "hello\n" in dst.read_text(encoding="utf-8")
    assert "user edit" not in tampered.read_text(encoding="utf-8")  # 分歧态覆盖


def test_cli_offline_yes_still_gates_destructive(tmp_path, monkeypatch, capsys):
    """离线销毁闸门（方案 A）：--yes 只豁免非销毁类；tampered/drifted 逐项
    确认，输入 n 该项跳过、批次继续、退出码按 pending（10）算。"""
    repo = make_repo(tmp_path / "repo")
    vault = tmp_path / "vault"
    dst = vault / "1-项目" / "md-repo" / "docs" / "a.md"
    dst.parent.mkdir(parents=True)
    dst.write_text("stale copy\n", encoding="utf-8")  # drifted（第一项）
    tampered = vault / "1-项目" / "md-repo" / "AGENTS-snapshot.md"
    tampered.write_text(
        "---\narchive_sha: 000000000000\narchive_repo: md-repo\n---\nuser edit\n",
        encoding="utf-8")  # tampered（第二项）

    monkeypatch.setattr(ca.httpx, "Client", lambda *a, **k: pytest.fail(
        "offline must not touch the network"))
    prompts: list[str] = []
    answers = iter(["y", "n"])  # 第一项批准，第二项拒绝
    monkeypatch.setattr("builtins.input",
                        lambda p="": (prompts.append(p), next(answers))[1])
    code = cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--offline", "--all", "--yes"])
    assert code == 10  # 有项被跳过 → pending
    assert len(prompts) == 2  # --yes 没能豁免逐项确认
    out = capsys.readouterr().out
    assert "销毁性覆盖" in out
    assert dst.read_text(encoding="utf-8").startswith("---\narchive_sha:")  # 批准的写了
    assert "user edit" in tampered.read_text(encoding="utf-8")  # 拒绝的跳过未动


def test_cli_confirm_prompt_risk_tiers(tmp_path, monkeypatch, capsys):
    """确认分级：N 新建 / M 仓库更新覆盖 / K 覆盖 vault 侧编辑（离线追加警示）。"""
    repo = make_repo(tmp_path / "repo")

    def verdict_fn(dst: str) -> str:
        return "apply" if dst.endswith("a.md") else "tampered"

    def vault_sha_fn(dst: str):
        return None if dst.endswith("a.md") else "9b21f0a3c8d4"

    monkeypatch.setattr(ca.httpx, "Client", fake_http(
        _cli_handler([], verdict_fn, vault_sha_fn)))
    prompts: list[str] = []
    monkeypatch.setattr("builtins.input",
                        lambda p="": (prompts.append(p), "n")[1])
    code = cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                     "--all"])
    assert code == 10  # 拒绝 → pending
    assert len(prompts) == 1  # 在线路径有快照兜底：只批次确认一次
    prompt = prompts[0]
    assert "新建 1" in prompt and "仓库更新覆盖 0" in prompt
    assert "覆盖 vault 侧编辑 1" in prompt
    assert "（离线：无快照备份！）" not in prompt  # 在线无离线警示后缀


def test_cli_offline_confirm_prompt_snapshot_warning(tmp_path, monkeypatch, capsys):
    """离线批次确认文案在 K 项后追加「（离线：无快照备份！）」。"""
    repo = make_repo(tmp_path / "repo")
    vault = tmp_path / "vault"
    (vault / "1-项目" / "md-repo").mkdir(parents=True)  # 全部 missing → 非销毁类
    monkeypatch.setattr(ca.httpx, "Client", lambda *a, **k: pytest.fail("no network"))
    prompts: list[str] = []
    monkeypatch.setattr("builtins.input",
                        lambda p="": (prompts.append(p), "n")[1])
    code = cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--offline", "--all"])
    assert code == 10
    assert "覆盖 vault 侧编辑 0（离线：无快照备份！）" in prompts[0]


def test_cli_target_zero_match_honest_message(tmp_path, monkeypatch, capsys):
    """多仓库且 cwd 不在任何仓库内 → 不自动选，报错措辞诚实并给指引。"""
    outside = tmp_path / "somewhere-else"
    outside.mkdir()
    repo1 = make_repo(tmp_path / "r1")
    other_manifest = MANIFEST.replace("md-repo", "other-repo").format()
    repo2 = make_repo(tmp_path, name="repo2", manifest=other_manifest)
    monkeypatch.setattr(ca.httpx, "Client", lambda *a, **k: pytest.fail("no network"))
    cfg = _write_cli_config(tmp_path, repo1)
    src = open(cfg, encoding="utf-8").read().replace(
        f"repos: ['{repo1}']", f"repos: ['{repo1}', '{repo2}']")
    open(cfg, "w", encoding="utf-8").write(src)
    monkeypatch.chdir(outside)
    code = cli_main(["-c", cfg, "--stale"])
    assert code == 3
    err = capsys.readouterr().err
    assert "当前目录不属于任何已配置仓库" in err
    assert "用 --target NAME 指定（可用：" in err


def test_cli_single_repo_auto_selected_outside_cwd(tmp_path, monkeypatch, capsys):
    """唯一候选无歧义：cwd 不在仓库内也直接选中（单仓库零摩擦）。"""
    outside = tmp_path / "somewhere-else"
    outside.mkdir()
    repo = make_repo(tmp_path / "repo")
    store = []
    monkeypatch.setattr(ca.httpx, "Client", fake_http(
        _cli_handler(store, lambda dst: "uptodate")))
    monkeypatch.chdir(outside)
    code = cli_main(["-c", _write_cli_config(tmp_path, repo), "--stale"])
    assert code == 0
    assert [p for p, _ in store] == ["/api/archive/plan"]


def test_cli_yes_without_all_warns(tmp_path, monkeypatch, capsys, caplog):
    repo = make_repo(tmp_path / "repo")
    monkeypatch.setattr(ca.httpx, "Client", fake_http(
        _cli_handler([], lambda dst: "uptodate")))
    import logging
    with caplog.at_level(logging.WARNING, logger="md-archive"):
        code = cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                         "--yes", "--stale"])
    assert code == 0
    assert any("--yes 仅在 --all/--offline 写批次时生效" in r.message
               for r in caplog.records)


def test_online_offline_counts_same_format(tmp_path, monkeypatch, capsys):
    """在线/离线同一套词汇与格式：counts 行逐字一致。"""
    repo = make_repo(tmp_path / "repo")
    vault = tmp_path / "vault"
    dst = vault / "1-项目" / "md-repo" / "docs" / "a.md"
    dst.parent.mkdir(parents=True)
    dst.write_text("stale copy\n", encoding="utf-8")  # drifted
    tampered = vault / "1-项目" / "md-repo" / "AGENTS-snapshot.md"
    tampered.write_text(
        "---\narchive_sha: 000000000000\narchive_repo: md-repo\n---\nuser edit\n",
        encoding="utf-8")  # tampered

    def verdict_fn(dst: str) -> str:
        return "drifted" if dst.endswith("a.md") else "tampered"

    def vault_sha_fn(dst: str) -> str:
        return "aaaaaaaaaaaa" if dst.endswith("a.md") else "bbbbbbbbbbbb"

    # 在线
    monkeypatch.setattr(ca.httpx, "Client", fake_http(
        _cli_handler([], verdict_fn, vault_sha_fn)))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--status"]) == 10
    online = capsys.readouterr().out
    # 离线
    monkeypatch.setattr(ca.httpx, "Client", lambda *a, **k: pytest.fail("no network"))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--status", "--offline"]) == 10
    offline = capsys.readouterr().out

    def counts_line(text: str) -> str:
        return next(ln for ln in text.splitlines() if "待归档" in ln)

    assert counts_line(online) == counts_line(offline)
    assert "✓ 0 已是最新 · 待归档 2：新建 0 / 覆盖 0 / 销毁性覆盖 2" in counts_line(online)
    # 离线表不用 missing，统一 API verdict 名（missing 折进 apply）
    assert "missing" not in offline


def test_ds_store_junk_files_skipped_silently(tmp_path, caplog):
    import logging
    repo = make_repo(tmp_path / "junk")
    (repo / "docs" / ".DS_Store").write_bytes(b"junk")
    (repo / "docs" / "Thumbs.db").write_bytes(b"junk")
    (repo / "docs" / "desktop.ini").write_bytes(b"junk")
    with caplog.at_level(logging.DEBUG):
        items = collect_items(repo, load_manifest(repo))
    names = {i.src.name for i in items}
    assert names == {"a.md", "AGENTS.md"}  # 垃圾文件不入库
    assert not any("DS_Store" in r.message or "Thumbs" in r.message
                   or "desktop.ini" in r.message for r in caplog.records)  # 也不告警


def test_cli_declined_confirmation_is_pending(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")
    store = []
    monkeypatch.setattr(ca.httpx, "Client", fake_http(_cli_handler(store)))
    monkeypatch.setattr("builtins.input", lambda *a: "n")
    code = cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo", "--all"])
    assert code == 10
    assert [p for p, _ in store] == ["/api/archive/plan"]  # 未执行 apply


def test_cli_help_epilog_examples_and_exit_codes(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        cli_main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "--status" in out          # 观测入口之一（另一个是裸跑）
    assert "--yes" in out
    # 观察态收敛：--stale/--dry-run 保留功能但不再宣传
    assert "--stale" not in out
    assert "--dry-run" not in out
    assert "示例" in out and "灾备" in out
    assert "10=有待归档未执行" in out  # 退出码表
    # -c 措辞在帮助里：缺省走解析器，机器级 client.yaml 优先（分家后不再默认 config.yaml）
    assert "缺省走解析器" in out and "~/.config/md-repo/client.yaml" in out


def test_cli_hidden_flags_still_work(tmp_path, monkeypatch, capsys):
    """--stale/--dry-run 从帮助里隐藏（SUPPRESS）但功能不变。"""
    repo = make_repo(tmp_path / "repo")
    for flag, expect in (("--stale", 10), ("--dry-run", 10)):
        monkeypatch.setattr(ca.httpx, "Client", fake_http(
            _cli_handler([], lambda dst: "apply")))
        assert cli_main(["-c", _write_cli_config(tmp_path, repo),
                         "--target", "md-repo", flag]) == expect
        assert "待归档" in capsys.readouterr().out


def test_cli_bare_word_did_you_mean(tmp_path, capsys):
    """裸词误用不再只吐 usage：按词给建议，退出码仍 2。"""
    cases = [("status", "--status"), ("stale", "--status"), ("show", "--show"),
             ("plan", "--status"), ("archive", "--all"), ("sync", "--all"),
             ("run", "--all"), ("apply", "--all"), ("all", "--all")]
    for word, hint in cases:
        assert cli_main([word]) == 2
        err = capsys.readouterr().err
        assert f"是不是想用 {hint}？" in err, (word, err)
    # 未知词：指向 --help
    assert cli_main(["frobnicate"]) == 2
    assert "命令都用 --旗标形式，见 --help" in capsys.readouterr().err


def test_cli_verbose_hash_pairs(tmp_path, monkeypatch, capsys):
    """默认 reason 不甩哈希对；--verbose 在 outdated 行追加（值取结构化字段）。"""
    repo = make_repo(tmp_path / "repo")
    agents_sha = ca.archive_sha(b"agents\n")

    def verdict_fn(dst: str) -> str:
        return "apply" if dst.endswith("AGENTS-snapshot.md") else "uptodate"

    def vault_sha_fn(dst: str):
        return "9b21f0a3c8d4" if dst.endswith("AGENTS-snapshot.md") else None

    pair = f"（vault 9b21f0a3c8d4 ≠ 仓库 {agents_sha}）"
    # 默认：outdated 行 reason 无哈希对
    monkeypatch.setattr(ca.httpx, "Client", fake_http(
        _cli_handler([], verdict_fn, vault_sha_fn)))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                     "--status"]) == 10
    out = capsys.readouterr().out
    assert "outdated" in out
    assert pair not in out and "9b21f0a3c8d4" not in out
    # --verbose：哈希对出现
    monkeypatch.setattr(ca.httpx, "Client", fake_http(
        _cli_handler([], verdict_fn, vault_sha_fn)))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                     "--status", "--verbose"]) == 10
    assert pair in capsys.readouterr().out


def test_cli_offline_verbose_hash_pairs(tmp_path, monkeypatch, capsys):
    """离线 outdated 行同样：默认无哈希对，--verbose 出。"""
    repo = make_repo(tmp_path / "repo")
    vault = tmp_path / "vault"
    dst = vault / "1-项目" / "md-repo" / "docs" / "a.md"
    dst.parent.mkdir(parents=True)
    old_sha = ca.archive_sha(b"old body\n")
    # vault 有归档戳且正文与基线一致，仓库已变 → outdated
    dst.write_text(
        f"---\narchive_sha: {old_sha}\narchive_repo: md-repo\n---\nold body\n",
        encoding="utf-8")
    monkeypatch.setattr(ca.httpx, "Client", lambda *a, **k: pytest.fail("no network"))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--status", "--offline"]) == 10
    out = capsys.readouterr().out
    assert "outdated" in out and "仓库已更新" in out and "≠" not in out
    assert cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--status", "--offline",
                     "--verbose"]) == 10
    out = capsys.readouterr().out
    repo_sha = ca.archive_sha((repo / "docs" / "a.md").read_bytes())
    assert f"（vault {old_sha} ≠ 仓库 {repo_sha}）" in out


# ── frontmatter 合并（2026-12-08 用户裁决：戳并入既有块，不挤占） ─────────

FM_DOC = (
    "---\n"
    "title: 旧方案\n"
    "tags: [rfc]\n"
    "---\n"
    "\n"
    "# 旧方案\n"
    "\n"
    "正文。\n"
)
FM_DOC_BODY = "\n# 旧方案\n\n正文。\n"


def _fm_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "plan.md").write_bytes(FM_DOC.encode("utf-8"))
    (repo / "archive.manifest.yaml").write_text(
        "name: md-repo\nmappings:\n"
        "  - {src: docs, dst: 1-项目/md-repo/docs}\n", encoding="utf-8")
    return repo


def test_cli_offline_merges_stamp_into_existing_frontmatter(
        tmp_path, monkeypatch, capsys):
    """用户裁决钉（离线写面）：归档已有 frontmatter 的文档 → 顶部单一块
    同时含用户字段与归档五字段；用户块不挤占成第二块；正文逐字节不变。"""
    repo = _fm_repo(tmp_path)
    vault = tmp_path / "vault"
    monkeypatch.setattr(ca.httpx, "Client",
                        lambda *a, **k: pytest.fail("offline must not touch network"))
    code = cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--offline", "--all", "--yes"])
    assert code == 0
    dst = vault / "1-项目" / "md-repo" / "docs" / "plan.md"
    text = dst.read_bytes().decode("utf-8")
    from server.services.archive import parse_frontmatter  # 同源断言工具
    fm, body = parse_frontmatter(text)
    assert set(fm) == {"title", "tags", "archive_sha", "archive_repo",
                       "archive_git", "archive_date", "archive_frozen"}
    assert fm["archive_sha"] == ca.archive_sha(FM_DOC.encode("utf-8"))
    assert not body.startswith("---")              # 不挤占
    assert body == FM_DOC_BODY                     # 正文逐字节不变
    capsys.readouterr()                            # 清空首跑输出

    # 飞轮闭环：复查合并副本 → uptodate（strip 只摘归档字段，哈希不变量）
    code = cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--status", "--offline"])
    assert code == 0
    assert "✓ 1 已是最新" in capsys.readouterr().out


def test_cli_offline_legacy_stamped_copy_with_user_fm_uptodate(
        tmp_path, monkeypatch, capsys):
    """legacy 兼容：旧写形态（独立戳块挤在用户 frontmatter 文档前）仍被
    剥除并判定 uptodate——存量副本不被噎住，不迁移。"""
    from client.archive_cli import build_frontmatter
    repo = _fm_repo(tmp_path)
    vault = tmp_path / "vault"
    dst = vault / "1-项目" / "md-repo" / "docs" / "plan.md"
    dst.parent.mkdir(parents=True)
    stamp = build_frontmatter(ca.archive_sha(FM_DOC.encode("utf-8")),
                              "md-repo", "abc1234", "2026-12-01")
    dst.write_bytes((stamp + FM_DOC).encode("utf-8"))
    monkeypatch.setattr(ca.httpx, "Client",
                        lambda *a, **k: pytest.fail("offline must not touch network"))
    code = cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--status", "--offline"])
    assert code == 0
    assert "✓ 1 已是最新" in capsys.readouterr().out


def test_strip_parity_client_server_two_shapes():
    """双实现 parity 钉：client ``split_frontmatter`` ↔ server
    ``strip_archive_layer`` 对合并/legacy/非归档块判定与剥离逐字节一致
    （卡① 对表钉的合并形态延伸；双实现各一份是架构约束，parity 靠钉）。"""
    from client.archive_cli import split_frontmatter
    from server.services import archive as sac
    stamp = sac.render_frontmatter("aaaaaaaaaaaa", "md-repo", "abc", "2026-12-01")
    samples = [
        sac.merge_frontmatter(FM_DOC, stamp),       # 合并形态
        stamp + FM_DOC,                             # legacy 堆叠形态
        FM_DOC,                                     # 纯用户块（非机插）
        "body only\n",                              # 无块
        "---\narchive_sha: aaaa\n---\nbody\n",     # 部分戳块（手改形态）
        "\ufeff---\narchive_sha: \"aaaaaaaaaaaa\"\n---\nbody\n",  # BOM
    ]
    for text in samples:
        s_fm, s_body = sac.strip_archive_layer(text)
        c_fm, c_body = split_frontmatter(text)
        assert (s_fm is None) == (c_fm is None), text
        assert s_body == c_body, text
        if s_fm is not None:
            assert s_fm == c_fm, text


def test_client_merge_frontmatter_tail_insertion_order():
    """插入点次序钉（client 侧，评审 Important #1 修复轮）：戳字段插在用户
    字段之后、紧挨闭围栏前（尾部插入，与 server 侧同款次序）；撞名键下戳值
    赢 parse（YAML 后值优先）——client merge docstring「戳压得住撞名键」
    声明由此为真。"""
    import yaml
    from client.archive_cli import build_frontmatter, merge_frontmatter
    doc = "---\ntitle: T\narchive_sha: USERVALUE\n---\nbody\n"
    stamp = build_frontmatter("aaaaaaaaaaaa", "md-repo", "abc", "2026-12-08")
    text = merge_frontmatter(doc, stamp)
    lines = text.split("\n")
    close = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    fields = stamp.split("\n")[1:-2]           # 渲染序五字段行
    assert lines[close - len(fields):close] == fields   # 紧挨闭围栏前（尾部）
    fm = yaml.safe_load("\n".join(lines[1:close]))
    assert fm["archive_sha"] == "aaaaaaaaaaaa"          # 戳赢，不是 USERVALUE


def test_reason_wording_identical_both_ends():
    """reason 双端逐字一致（server /plan ↔ CLI 离线链），且零内部字段名。"""
    from server.services.archive import _verdict_reason
    from client.archive_cli import _offline_reason
    for v in ("missing", "frontmatter_fill", "drifted", "tampered",
              "outdated", "uptodate"):
        assert _verdict_reason(v) == _offline_reason(v), v
        reason = _verdict_reason(v)
        assert "archive_sha" not in reason and "frontmatter" not in reason
        assert "≠" not in reason  # 哈希对不进 reason 字符串


def test_show_human_readable_wording(tmp_path, monkeypatch, capsys):
    """--show：flatten 括注 + token 空态人话。"""
    repo = tmp_path / "flatrepo"
    (repo / "reuse").mkdir(parents=True)
    (repo / "reuse" / "r.md").write_bytes(b"r\n")
    (repo / "archive.manifest.yaml").write_text(
        "name: flatrepo\nmappings:\n"
        "  - {src: reuse, dst: 1-项目/flatrepo/reference, flatten: true}\n",
        encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "client:\n  server_url: http://srv.test\n  vault_dir: ./v\n"
        "  device_name: d\n  archive:\n    enabled: false\n"
        f"    repos: ['{repo}']\n",
        encoding="utf-8")  # 无 token → 空态措辞
    monkeypatch.setattr(ca.httpx, "Client",
                        lambda *a, **k: pytest.fail("--show must not touch network"))
    assert cli_main(["-c", str(cfg), "--show"]) == 0
    out = capsys.readouterr().out
    assert "flatten（子目录摊平进目标目录）" in out
    assert "<空——写入 API 未启用；配置 server.archive.api_token 后开启>" in out
    assert "API 面不存在" not in out
