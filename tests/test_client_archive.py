"""Tests for the vault-archive-flywheel client half (card ②).

Pins (spec §5 [v9] client-archiver 钉 + task card ② acceptance):
- try/isolate: archive failures never affect the sync round; loop survives.
- zero vault read/write: static (no ``vault_dir`` token in core source) +
  behavioral (vault sample bytes untouched).
- no ``archive:`` section → zero actions; missing/malformed manifest → repo
  skipped, no crash; local duplicate manifest names → both rejected.
- independent interval cadence (decoupled from poll_interval).
- uptodate items never upload content (/apply request body pin).
- ``--stale`` table is the /plan projection (same source).
- normalization/hash expectations pinned per D3′ (NFC/NFD equal, CRLF equal).
- CLI exit codes 0/2/3.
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


def plan_response(hashes, verdict_fn=None):
    verdicts = []
    for h in hashes:
        verdict = (verdict_fn or (lambda _: "apply"))(h["dst"])
        verdicts.append({"dst": h["dst"], "verdict": verdict, "reason": "test"})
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


def _cli_handler(store, verdicts_fn=lambda dst: "apply"):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        store.append((req.url.path, body))
        if req.url.path == "/api/archive/plan":
            return httpx.Response(200, json=plan_response(body["hashes"], verdicts_fn))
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
    assert code == 2  # 有待处理未执行
    out = capsys.readouterr().out
    assert "tampered" in out and "1-项目/md-repo/AGENTS-snapshot.md" in out
    assert "counts:" in out
    # --stale 与 /plan 同源：只打了 /plan，没有 /apply
    assert [p for p, _ in store] == ["/api/archive/plan"]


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

    # 2 — 有待处理未执行（--dry-run）
    monkeypatch.setattr(ca.httpx, "Client", fake_http(_cli_handler([])))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                     "--dry-run"]) == 2

    # 0 — --all --yes 成功
    store = []
    monkeypatch.setattr(ca.httpx, "Client", fake_http(_cli_handler(store)))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                     "--all", "--yes"]) == 0
    assert [p for p, _ in store] == ["/api/archive/plan", "/api/archive/apply",
                                     "/api/archive/heartbeat"]

    # 3 — 服务器不可达 = 硬失败
    def dead(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(ca.httpx, "Client", fake_http(dead))
    assert cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo",
                     "--stale"]) == 3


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
    code = cli_main(["-c", _write_cli_config(tmp_path, repo, vault),
                     "--target", "md-repo", "--offline", "--all", "--yes"])
    assert code == 0
    out = capsys.readouterr().out
    assert "drifted" in out and "tampered" in out
    # 灾备直写：frontmatter 注入 + 仓库正文；豁免仅记账/快照/归因
    assert dst.read_text(encoding="utf-8").startswith("---\narchive_sha: 5891b5b522d5\n")
    assert "hello\n" in dst.read_text(encoding="utf-8")
    assert "user edit" not in tampered.read_text(encoding="utf-8")  # 分歧态自动覆盖


def test_cli_declined_confirmation_is_pending(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")
    store = []
    monkeypatch.setattr(ca.httpx, "Client", fake_http(_cli_handler(store)))
    monkeypatch.setattr("builtins.input", lambda *a: "n")
    code = cli_main(["-c", _write_cli_config(tmp_path, repo), "--target", "md-repo", "--all"])
    assert code == 2
    assert [p for p, _ in store] == ["/api/archive/plan"]  # 未执行 apply
