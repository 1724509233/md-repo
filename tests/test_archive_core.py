"""Archive flywheel kernel tests (spec 2026-12-01 §5, 卡① core pins).

Planner-library pins: normalization (NFC/LF/BOM/trailing-ws, path NFC),
frontmatter round-trip & insert/parse symmetry (five fields frozen, YAML
parsed zero regex), the six-state verdict chain (full matrix incl. the
v2 contradiction cell and the tampered cell), flatten collision hard
error. Applier pins: same-sha zero write, path-guard sample set,
dry-run (= /plan) zero vault side effects, MOC dedupe, snapshot policy
(overwrite classes capture, fill/create exempt), single-writer ledger
attribution (register marks "archive"/batch before the write).
"""
from __future__ import annotations

import asyncio
import hashlib
import unicodedata

import pytest

from server.services import archive as ac
from server.services import ledger, snapshots


# ── helpers / fixtures ────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _fresh_writer_lock():
    """Rebind the D15 lock per test (TestClient/asyncio.run create fresh
    event loops; an uncontended asyncio.Lock survives that, but a test that
    fails mid-lock must not poison the next one)."""
    ac._writer_lock = asyncio.Lock()
    yield
    ac._writer_lock = asyncio.Lock()


TARGET = "md-repo"
ROOTS = ["1-项目/md-repo/specs"]
BODY = "# Spec\n\nhello world\n"


def _run(coro):
    return asyncio.run(coro)


def _pin(db_conn, roots=ROOTS, target=TARGET):
    assert ac.ensure_pin(db_conn, target, roots) is False


def _vault_text(body: str, base_sha: str | None = None,
                repo: str = TARGET) -> str:
    if base_sha is None:
        return body
    return ac.render_frontmatter(base_sha, repo, "unknown",
                                 "2026-12-01") + body


# ── normalization (D3′) ───────────────────────────────────────────────────

def test_normalize_lf_crlf_equal():
    assert ac.normalize_text("a\r\nb\r\n") == ac.normalize_text("a\nb\n")
    assert ac.content_sha("a\r\nb\r\n") == ac.content_sha("a\nb\n")


def test_normalize_bom_stripped():
    assert ac.content_sha("\ufeffa\nb") == ac.content_sha("a\nb")


def test_normalize_trailing_whitespace():
    assert ac.content_sha("a  \nb\t\t\n") == ac.content_sha("a\nb\n")
    # interior whitespace untouched
    assert ac.content_sha("a  b") != ac.content_sha("a b")


def test_normalize_nfc_nfd_roundtrip():
    nfc = unicodedata.normalize("NFC", "café\u0301 档案.md")  # mixed forms
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfc != nfd  # sanity: the forms really differ
    assert ac.content_sha(nfc) == ac.content_sha(nfd)
    assert ac.normalize_path(nfd) == ac.normalize_path(nfc)


def test_normalize_path_backslash():
    assert ac.normalize_path("1-项目\\md-repo\\x.md") == "1-项目/md-repo/x.md"


def test_sha_shape_lowercase_12hex():
    s = ac.content_sha(BODY)
    assert len(s) == 12 and all(c in "0123456789abcdef" for c in s)
    # equals the documented definition: sha256(normalized)[:12]
    expect = hashlib.sha256(ac.normalize_text(BODY).encode()).hexdigest()[:12]
    assert s == expect


# ── frontmatter (§3.5, five fields frozen, YAML zero regex) ───────────────

def test_frontmatter_fields_frozen():
    assert ac.FRONTMATTER_FIELDS == (
        "archive_sha", "archive_repo", "archive_git", "archive_date",
        "archive_frozen")


def test_frontmatter_roundtrip_symmetry():
    block = ac.render_frontmatter("3fa8c2d1e4a7", "md-repo", "3fa8c2d",
                                  "2026-12-01")
    fm, body = ac.parse_frontmatter(block)
    assert body == ""
    assert fm == {
        "archive_sha": "3fa8c2d1e4a7",   # str, NOT int (all-digit hazard)
        "archive_repo": "md-repo",
        "archive_git": "3fa8c2d",
        "archive_date": "2026-12-01",    # str, NOT datetime.date
        "archive_frozen": True,          # bool
    }
    assert set(fm) == set(ac.FRONTMATTER_FIELDS)


def test_frontmatter_all_digit_sha_stays_str():
    block = ac.render_frontmatter("123456789012", "repo", "1234567",
                                  "2026-01-01")
    fm, _ = ac.parse_frontmatter(block)
    assert isinstance(fm["archive_sha"], str)
    assert isinstance(fm["archive_git"], str)
    assert isinstance(fm["archive_date"], str)


def test_insert_parse_symmetry_with_body():
    block = ac.render_frontmatter("aaaaaaaaaaaa", "r", "unknown", "2026-12-01")
    text = ac.insert_frontmatter(BODY, block)
    fm, body = ac.parse_frontmatter(text)
    assert body == BODY                      # verbatim, no normalization
    assert fm["archive_sha"] == "aaaaaaaaaaaa"


def test_strip_archive_layer_keeps_user_frontmatter():
    user_fm = "---\ntags: [x]\n---\nbody\n"
    fm, body = ac.strip_archive_layer(user_fm)
    assert fm is None                        # not machine-inserted
    assert body == user_fm                   # stays body content


def test_parse_frontmatter_malformed_is_body():
    # unterminated fence / non-mapping block → not frontmatter
    assert ac.parse_frontmatter("---\narchive_sha: x\n") == (None, "---\narchive_sha: x\n")
    fm, body = ac.parse_frontmatter("---\n- just\n- a list\n---\nx")
    assert fm is None and body == "---\n- just\n- a list\n---\nx"


# ── frontmatter 合并（2026-12-08 用户裁决：戳并入既有块，不挤占） ─────────

USER_FM_OPEN = ("---\n"
                "title: 旧方案\n"
                "tags: [rfc, superseded]\n"
                'superseded_by: "[[新方案]]"\n'
                "---\n")
USER_FM_BODY = "\n# 旧方案\n\n正文第一段。\n"
USER_FM_DOC = USER_FM_OPEN + USER_FM_BODY
USER_FM_KEYS = {"title", "tags", "superseded_by"}
FM_SHA = ac.content_sha(USER_FM_DOC)


def _stamp(sha=FM_SHA):
    return ac.render_frontmatter(sha, TARGET, "unknown", "2026-12-01")


def test_merge_frontmatter_single_block_no_squeeze():
    """用户裁决钉：归档已有 frontmatter 的文档 → 顶部单一块同时含用户字段
    与归档五字段；用户块不被挤占成第二块；正文逐字节不变。"""
    text = ac.merge_frontmatter(USER_FM_DOC, _stamp())
    fm, body = ac.parse_frontmatter(text)
    assert set(fm) == USER_FM_KEYS | set(ac.FRONTMATTER_FIELDS)
    assert fm["archive_sha"] == FM_SHA
    assert not body.startswith("---")            # 用户块没有挤占成第二块
    assert body == USER_FM_BODY                  # 正文逐字节不变


def test_merge_frontmatter_without_user_block_prepends():
    """用户无块 → 戳块独立（= 现状形态，legacy 兼容）。"""
    text = ac.merge_frontmatter(BODY, _stamp())
    assert text == _stamp() + BODY
    fm, body = ac.parse_frontmatter(text)
    assert set(fm) == set(ac.FRONTMATTER_FIELDS)
    assert body == BODY


def test_merge_frontmatter_crlf_user_block_bytes_untouched():
    doc = "---\r\ntitle: T\r\n---\r\nbody\r\n"
    text = ac.merge_frontmatter(doc, _stamp())
    fm, body = ac.parse_frontmatter(text)
    assert fm["title"] == "T" and "archive_sha" in fm
    assert body == "body\r\n"                    # 用户字节（CRLF）原样保留


def test_strip_merged_block_field_level_byte_exact():
    """§3.5 哈希不变量钉：strip 只摘归档五字段行，余下文本与原含用户块
    文本逐字节相等 → 未编辑副本 vault_sha ≡ repo_sha。"""
    fm, body = ac.strip_archive_layer(ac.merge_frontmatter(USER_FM_DOC, _stamp()))
    assert fm is not None and fm["archive_sha"] == FM_SHA
    assert fm["title"] == "旧方案"               # 用户键与戳键同源可见
    assert body == USER_FM_DOC                   # 字节保真 → 哈希对账成立


def test_verdict_chain_merged_copy_triangle():
    """判定链钉（合并形态）：未编辑 → uptodate；用户改正文 → tampered；
    仓库前移 → outdated（归档飞轮判定不因合并破坏）。"""
    merged = ac.merge_frontmatter(USER_FM_DOC, _stamp())
    assert ac.classify(FM_SHA, merged)[0] == "uptodate"
    edited = merged.replace("正文第一段。", "正文第一段手改。")
    assert ac.classify(FM_SHA, edited)[0] == "tampered"
    moved = USER_FM_DOC.replace("正文第一段。", "正文第一段仓库更新。")
    assert ac.classify(ac.content_sha(moved), merged)[0] == "outdated"


def test_legacy_stacked_shape_still_strips_and_classifies():
    """legacy 兼容钉：旧写形态（独立戳块挤在用户 frontmatter 文档前——
    vault 存量副本形态）仍整块剥除、判定正确，不迁移存量。"""
    legacy = _stamp() + USER_FM_DOC
    fm, body = ac.strip_archive_layer(legacy)
    assert fm is not None and body == USER_FM_DOC
    assert ac.classify(FM_SHA, legacy)[0] == "uptodate"


def test_merge_frontmatter_tail_insertion_order_and_parse_priority():
    """插入点次序钉（评审 Important #1 修复轮）：戳五字段插在用户字段之后、
    紧挨闭合围栏前（尾部插入）——YAML 后值优先，撞名键下戳值赢 parse
    （merge docstring「stamp authoritative」声明由此为真）；strip 按键摘除
    与位置无关，字节保真/哈希不变量不受影响。"""
    text = ac.merge_frontmatter(USER_FM_DOC, _stamp())
    lines = text.split("\n")
    close = next(i for i in range(1, len(lines)) if lines[i].rstrip() == "---")
    fields = _stamp().split("\n")[1:-2]        # 渲染序五字段行
    assert lines[close - len(fields):close] == fields   # 紧挨闭围栏前（尾部）
    # 用户字段全部在戳字段之前（尾部插入次序）
    user_idx = max(i for i in range(1, close - len(fields))
                   if lines[i].partition(":")[0].strip() in USER_FM_KEYS)
    assert user_idx < close - len(fields)
    # 撞名键 parse 优先权：用户自带 archive_sha 时戳值赢（last-wins）
    colliding = ac.merge_frontmatter(
        "---\narchive_sha: USERVALUE\ntitle: T\n---\nbody\n",
        _stamp("aaaaaaaaaaaa"))
    fm, _ = ac.parse_frontmatter(colliding)
    assert fm["archive_sha"] == "aaaaaaaaaaaa"  # 戳赢，不是 USERVALUE


def test_apply_missing_merges_stamp_into_repo_frontmatter(db_conn, ledger_conn,
                                                          vault_dir):
    """server apply 钉：仓库源带 frontmatter → 写入库副本为单一合并块。"""
    dst = "1-项目/md-repo/specs/plan.md"
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": dst, "content": USER_FM_DOC, "sha": FM_SHA}])
    assert res["results"][0]["status"] == "written"
    text = (vault_dir / dst).read_bytes().decode()
    fm, body = ac.parse_frontmatter(text)
    assert set(fm) == USER_FM_KEYS | set(ac.FRONTMATTER_FIELDS)
    assert not body.startswith("---")            # 不挤占
    assert body == USER_FM_BODY                  # 正文不变


def test_apply_frontmatter_fill_merges_into_vault_user_block(
        db_conn, ledger_conn, vault_dir):
    """fill 路径同款合并语义：vault 已有用户块（手工拷贝、内容一致）→
    并入不挤占；快照豁免不变。"""
    dst = "1-项目/md-repo/specs/plan.md"
    (vault_dir / "1-项目/md-repo/specs").mkdir(parents=True)
    (vault_dir / dst).write_bytes(USER_FM_DOC.encode())
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": dst, "content": USER_FM_DOC, "sha": FM_SHA}])
    assert res["results"][0]["status"] == "written"
    assert res["results"][0]["snapshot"] is None       # fill 豁免
    text = (vault_dir / dst).read_bytes().decode()
    fm, body = ac.parse_frontmatter(text)
    assert set(fm) == USER_FM_KEYS | set(ac.FRONTMATTER_FIELDS)
    assert body == USER_FM_BODY
    assert ac.classify(FM_SHA, text)[0] == "uptodate"  # 写后收敛


def test_apply_merged_doc_reapply_skipped_uptodate(db_conn, ledger_conn,
                                                   vault_dir):
    """飞轮闭环钉：合并写入后再投递同一仓库源 → skipped_uptodate
    （strip 只摘归档字段 → vault_sha ≡ repo_sha）。"""
    dst = "1-项目/md-repo/specs/plan.md"
    item = {"dst": dst, "content": USER_FM_DOC, "sha": FM_SHA}
    first = _apply(db_conn, ledger_conn, vault_dir, [item])
    assert first["results"][0]["status"] == "written"
    ledger._registry.clear()
    res = _apply(db_conn, ledger_conn, vault_dir, [item], batch="b2")
    assert res["results"][0]["status"] == "skipped_uptodate"


# ── verdict chain (§3.5 three-hash triangle, six states) ──────────────────

V_EDITED = "vault edited\n"
V_ANCIENT = "ancient copy\n"


def _fm_text(base_body: str, vault_body: str) -> str:
    """A vault doc: frontmatter stamped at base_body, current body vault_body."""
    return ac.render_frontmatter(ac.content_sha(base_body), TARGET, "unknown",
                                 "2026-12-01") + vault_body


# (repo_body, vault_text, expected_internal_verdict)
_MATRIX = [
    # missing: dst has no file
    (BODY, None, "missing"),
    # no frontmatter: hash agreement splits fill vs drifted
    (BODY, BODY, "frontmatter_fill"),
    (BODY, V_EDITED, "drifted"),
    # frontmatter triangle
    (BODY, _fm_text(BODY, BODY), "uptodate"),                       # all agree
    (V_EDITED, _fm_text(BODY, BODY), "outdated"),                   # repo moved
    (BODY, _fm_text(V_EDITED, BODY), "tampered"),                   # vault moved
    # v2 contradiction cell: vault == repo but base ≠ vault — tampered
    # precedes outdated (base_sha is the only mediator; the vault was
    # edited away from the stamp and later edited back / coincided).
    (BODY, _fm_text(V_ANCIENT, BODY), "tampered"),
    # tampered regardless of the repo side (vault ≠ base, all three differ)
    (V_EDITED, _fm_text(V_ANCIENT, BODY), "tampered"),
    # vault == base, repo == vault → uptodate even when the stamp is old
    (V_ANCIENT, _fm_text(V_ANCIENT, V_ANCIENT), "uptodate"),
]


@pytest.mark.parametrize("repo_body,vault_text,expect", _MATRIX)
def test_verdict_chain_matrix(repo_body, vault_text, expect):
    verdict, vault_sha = ac.classify(ac.content_sha(repo_body), vault_text)
    assert verdict == expect
    if vault_text is None:
        assert vault_sha is None
    else:
        _, body = ac.strip_archive_layer(vault_text)
        assert vault_sha == ac.content_sha(body)


def test_classify_tampered_precedes_outdated():
    # base ≠ vault AND base ≠ repo AND vault ≠ repo: the chain must answer
    # tampered (vault-side evidence beats the repo-moved hypothesis).
    verdict, _ = ac.classify(ac.content_sha(V_EDITED),
                             _fm_text(V_ANCIENT, BODY))
    assert verdict == "tampered"


def test_api_verdict_fold():
    # §3.3.1 jsonc: the API surface folds missing/outdated into "apply".
    assert ac.API_VERDICT_OF["missing"] == "apply"
    assert ac.API_VERDICT_OF["outdated"] == "apply"
    for v in ("frontmatter_fill", "drifted", "tampered", "uptodate"):
        assert ac.API_VERDICT_OF[v] == v


# ── planner: repo scan + flatten collision (硬错误) ───────────────────────

def test_scan_repo_basic_and_exclude(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs" / "specs").mkdir(parents=True)
    (repo / "docs" / "specs" / "a.md").write_bytes(b"a\n")
    (repo / "docs" / "specs" / "b-preview.html").write_bytes(b"<html/>")
    out = ac.scan_repo(repo, [
        {"src": "docs/specs", "dst": "1-项目/r/specs"},
    ], exclude=("**/*-preview.html",))
    assert [e["dst"] for e in out] == ["1-项目/r/specs/a.md"]
    assert out[0]["sha"] == ac.content_sha("a\n")
    assert out[0]["src"] == "docs/specs/a.md"


def test_scan_repo_flatten_collision_hard_error(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs" / "reuse" / "sub").mkdir(parents=True)
    (repo / "docs" / "reuse" / "x.md").write_bytes(b"1\n")
    (repo / "docs" / "reuse" / "sub" / "x.md").write_bytes(b"2\n")
    with pytest.raises(ac.FlattenCollision):
        ac.scan_repo(repo, [
            {"src": "docs/reuse", "dst": "1-项目/r/reference", "flatten": True},
        ])


def test_scan_repo_flatten_ok_distinct_names(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs" / "reuse" / "sub").mkdir(parents=True)
    (repo / "docs" / "reuse" / "x.md").write_bytes(b"1\n")
    (repo / "docs" / "reuse" / "sub" / "y.md").write_bytes(b"2\n")
    out = ac.scan_repo(repo, [
        {"src": "docs/reuse", "dst": "1-项目/r/reference", "flatten": True},
    ])
    assert sorted(e["dst"] for e in out) == [
        "1-项目/r/reference/x.md", "1-项目/r/reference/y.md"]


def test_scan_repo_missing_src_hard_error(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(ac.ArchiveError):
        ac.scan_repo(repo, [{"src": "docs/gone", "dst": "1-项目/r/gone"}])


# ── applier: pins + guards ────────────────────────────────────────────────

def test_pin_first_seen_and_drift_flag(db_conn):
    assert ac.ensure_pin(db_conn, "t1", ["1-项目/t1/a"]) is False
    # same set → no drift
    assert ac.ensure_pin(db_conn, "t1", ["1-项目/t1/a"]) is False
    # changed set → drift flag, NOT a refusal
    assert ac.ensure_pin(db_conn, "t1", ["1-项目/t1/b"]) is True


def test_pin_drift_warning_is_human_readable(db_conn, caplog):
    """③：漂移告警人话化——target、旧集/新集、后果（旗标+不拒写）、出路。"""
    import logging
    ac.ensure_pin(db_conn, "t1", ["1-项目/t1/old"])
    with caplog.at_level(logging.WARNING, logger="server.services.archive"):
        assert ac.ensure_pin(db_conn, "t1", ["1-项目/t1/new"]) is True
    msgs = [r.getMessage() for r in caplog.records if "漂移" in r.getMessage()]
    assert len(msgs) == 1
    msg = msgs[0]
    assert "t1" in msg
    assert "1-项目/t1/old" in msg and "1-项目/t1/new" in msg  # 旧集/新集各是什么
    assert "不拒写" in msg and "旗标" in msg                    # 后果
    assert "reseed runbook" in msg                             # 出路


def test_pin_cross_target_overlap_refused(db_conn):
    ac.ensure_pin(db_conn, "t1", ["1-项目/t1"])
    with pytest.raises(ac.PinConflict):
        ac.ensure_pin(db_conn, "t2", ["1-项目/t1/sub"])   # nested under t1
    with pytest.raises(ac.PinConflict):
        ac.ensure_pin(db_conn, "t2", ["1-项目/t1"])       # identical
    # disjoint sibling is fine
    assert ac.ensure_pin(db_conn, "t2", ["1-项目/t2"]) is False


def test_pin_bad_root_raises(db_conn):
    with pytest.raises(ac.BadDstRoot):
        ac.ensure_pin(db_conn, "t1", ["../escape"])
    with pytest.raises(ac.BadDstRoot):
        ac.ensure_pin(db_conn, "t1", [])


# ── applier: write sequence / receipts / snapshot policy ──────────────────

def _apply(db_conn, ledger_conn, vault_dir, items, batch="b1",
           git="3fa8c2d", target=TARGET, roots=ROOTS):
    _pin(db_conn, roots, target)
    return _run(ac.apply_batch(db_conn, ledger_conn, vault_dir, target,
                               git, batch, items))


def test_apply_missing_writes_no_snapshot(db_conn, ledger_conn, vault_dir):
    sha = ac.content_sha(BODY)
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": "1-项目/md-repo/specs/x.md", "content": BODY,
                   "sha": sha}])
    assert res["results"][0]["status"] == "written"
    assert res["results"][0]["snapshot"] is None      # create class exempt
    assert res["overwritten_vault_edits"] == 0
    fp = vault_dir / "1-项目/md-repo/specs/x.md"
    fm, body = ac.parse_frontmatter(fp.read_bytes().decode())
    assert fm["archive_sha"] == sha                   # computed value lands
    assert fm["archive_repo"] == TARGET
    assert fm["archive_git"] == "3fa8c2d"             # git_rev from request
    assert fm["archive_frozen"] is True
    assert body == ac.normalize_text(BODY)
    # register-before-write attribution: exactly one archive mark per path
    reg = ledger._registry["1-项目/md-repo/specs/x.md"][0]
    assert reg == ("archive", "b1", False)


def test_apply_sha_mismatch_rejected(db_conn, ledger_conn, vault_dir):
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": "1-项目/md-repo/specs/x.md", "content": BODY,
                   "sha": "000000000000"}])
    assert res["results"][0]["status"] == "rejected_sha"
    assert not (vault_dir / "1-项目/md-repo/specs/x.md").exists()


def test_apply_same_sha_zero_write(db_conn, ledger_conn, vault_dir):
    """uptodate repeat delivery: skipped, file bytes untouched, no register."""
    sha = ac.content_sha(BODY)
    first = _apply(db_conn, ledger_conn, vault_dir,
                   [{"dst": "1-项目/md-repo/specs/x.md", "content": BODY,
                     "sha": sha}])
    assert first["results"][0]["status"] == "written"
    ledger._registry.clear()
    fp = vault_dir / "1-项目/md-repo/specs/x.md"
    before = fp.read_bytes()
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": "1-项目/md-repo/specs/x.md", "content": BODY,
                   "sha": sha}])
    assert res["results"][0]["status"] == "skipped_uptodate"
    assert fp.read_bytes() == before                  # zero write
    assert not ledger._registry                       # zero register marks


def test_apply_drifted_overwrites_with_snapshot(db_conn, ledger_conn, vault_dir):
    dst = "1-项目/md-repo/specs/x.md"
    (vault_dir / "1-项目/md-repo/specs").mkdir(parents=True)
    (vault_dir / dst).write_bytes(b"handwritten vault copy\n")
    sha = ac.content_sha(BODY)
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": dst, "content": BODY, "sha": sha}])
    r = res["results"][0]
    assert r["status"] == "written" and r["snapshot"] is not None
    assert res["overwritten_vault_edits"] == 1        # drifted counts
    snap = snapshots.live_preimage(ledger_conn, dst)
    assert snap is not None and snap["op"] == "update"
    assert snap["actor"] == "archive"
    assert snap["pre_hash"] == snapshots.hash_bytes(b"handwritten vault copy\n")


def test_apply_tampered_counts_and_snapshots(db_conn, ledger_conn, vault_dir):
    dst = "1-项目/md-repo/specs/x.md"
    base = ac.content_sha(BODY)
    (vault_dir / "1-项目/md-repo/specs").mkdir(parents=True)
    (vault_dir / dst).write_bytes(
        (_vault_text("edited after stamp\n", base)).encode())
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": dst, "content": BODY, "sha": base}])
    r = res["results"][0]
    assert r["status"] == "written" and r["snapshot"] is not None
    assert res["overwritten_vault_edits"] == 1        # tampered counts
    assert snapshots.live_preimage(ledger_conn, dst) is not None


def test_apply_outdated_snapshots_but_not_vault_edit_count(
        db_conn, ledger_conn, vault_dir):
    dst = "1-项目/md-repo/specs/x.md"
    base = ac.content_sha(BODY)
    (vault_dir / "1-项目/md-repo/specs").mkdir(parents=True)
    (vault_dir / dst).write_bytes(_vault_text(BODY, base).encode())
    new_body = "repo moved on\n"
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": dst, "content": new_body,
                   "sha": ac.content_sha(new_body)}])
    r = res["results"][0]
    assert r["status"] == "written" and r["snapshot"] is not None
    # outdated = vault innocent → NOT a vault-side edit (spec §3.5 口径)
    assert res["overwritten_vault_edits"] == 0


def test_apply_frontmatter_fill_exempt_snapshot(db_conn, ledger_conn, vault_dir):
    dst = "1-项目/md-repo/specs/x.md"
    (vault_dir / "1-项目/md-repo/specs").mkdir(parents=True)
    raw = b"# Spec\r\n\r\nhello world\r\n"     # CRLF body, hash-equal to BODY
    assert ac.content_sha(raw.decode()) == ac.content_sha(BODY)
    (vault_dir / dst).write_bytes(raw)         # raw, no frontmatter
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": dst, "content": BODY, "sha": ac.content_sha(BODY)}])
    r = res["results"][0]
    assert r["status"] == "written" and r["snapshot"] is None
    assert snapshots.live_preimage(ledger_conn, dst) is None
    fm, body = ac.parse_frontmatter((vault_dir / dst).read_bytes().decode())
    assert fm["archive_sha"] == ac.content_sha(BODY)
    assert body.encode() == raw                # 正文零改动（CRLF 原样保留）


def test_apply_toctou_item_level(db_conn, ledger_conn, vault_dir):
    """Declared verdict echo mismatch → rejected_toctou for THAT item only;
    the batch continues (不连坐)."""
    dst_bad = "1-项目/md-repo/specs/t.md"
    dst_good = "1-项目/md-repo/specs/g.md"
    (vault_dir / "1-项目/md-repo/specs").mkdir(parents=True)
    base = ac.content_sha(BODY)
    (vault_dir / dst_bad).write_bytes(
        _vault_text("hand edited\n", base).encode())  # now tampered
    res = _apply(db_conn, ledger_conn, vault_dir, [
        {"dst": dst_bad, "content": BODY, "sha": base, "verdict": "apply"},
        {"dst": dst_good, "content": BODY, "sha": base},
    ])
    by = {r["dst"]: r for r in res["results"]}
    assert by[dst_bad]["status"] == "rejected_toctou"
    assert by[dst_good]["status"] == "written"        # he item 照常
    assert (vault_dir / dst_good).is_file()
    # the rejected item was NOT written (still the hand-edited bytes)
    assert b"hand edited" in (vault_dir / dst_bad).read_bytes()


def test_apply_no_verdict_declared_still_writes_correctly(
        db_conn, ledger_conn, vault_dir):
    """Clients that omit the optional verdict echo (the §3.3.1 jsonc shape)
    never hit rejected_toctou; the applier acts on the recomputed state."""
    dst = "1-项目/md-repo/specs/t.md"
    (vault_dir / "1-项目/md-repo/specs").mkdir(parents=True)
    base = ac.content_sha(BODY)
    (vault_dir / dst).write_bytes(_vault_text("hand edited\n", base).encode())
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": dst, "content": BODY, "sha": base}])
    assert res["results"][0]["status"] == "written"
    assert res["results"][0]["snapshot"] is not None  # tampered → snapshot


@pytest.mark.parametrize("bad_dst", [
    "../escape.md", "/abs/escape.md", ".trash/x.md", ".sync/x.md",
    "C:x.md", "c:/x.md", "1-项目/md-repo/../../x.md", "..", "",
    "\\", ".sync/snapshots/blob",
])
def test_path_guard_sample_set_rejected(db_conn, ledger_conn, vault_dir,
                                        bad_dst):
    _pin(db_conn)
    res = _run(ac.apply_batch(db_conn, ledger_conn, vault_dir, TARGET,
                              "unknown", "b1",
                              [{"dst": bad_dst, "content": BODY,
                                "sha": ac.content_sha(BODY)}]))
    assert res["results"][0]["status"] == "rejected_pin"


def test_apply_outside_pin_rejected(db_conn, ledger_conn, vault_dir):
    res = _apply(db_conn, ledger_conn, vault_dir,
                 [{"dst": "1-项目/other/x.md", "content": BODY,
                   "sha": ac.content_sha(BODY)}])
    assert res["results"][0]["status"] == "rejected_pin"


def test_apply_without_pin_rejected(db_conn, ledger_conn, vault_dir):
    res = _run(ac.apply_batch(db_conn, ledger_conn, vault_dir, "nopin",
                              "unknown", "b1",
                              [{"dst": "1-项目/nopin/x.md", "content": BODY,
                                "sha": ac.content_sha(BODY)}]))
    assert res["results"][0]["status"] == "rejected_pin"


# ── dry-run (= /plan): zero vault side effects ────────────────────────────

def test_plan_zero_vault_side_effects(db_conn, ledger_conn, vault_dir):
    dst = "1-项目/md-repo/specs/x.md"
    (vault_dir / "1-项目/md-repo/specs").mkdir(parents=True)
    (vault_dir / dst).write_bytes(b"untouched\n")
    before = (vault_dir / dst).read_bytes()
    res = _run(ac.plan(db_conn, vault_dir, TARGET, ROOTS,
                       [{"dst": dst, "sha": ac.content_sha(BODY)},
                        {"dst": "1-项目/md-repo/specs/y.md",
                         "sha": ac.content_sha(BODY)}]))
    assert (vault_dir / dst).read_bytes() == before   # zero write
    assert not ledger._registry                       # zero register marks
    assert res["counts"]["apply"] == 1                # missing (y)
    assert res["counts"]["drifted"] == 1              # raw mismatch (x)
    assert res["pin_drift"] is False
    assert (vault_dir / dst).read_bytes() == before


def test_plan_verdict_shapes(db_conn, vault_dir):
    res = _run(ac.plan(db_conn, vault_dir, TARGET, ROOTS,
                       [{"dst": "1-项目/md-repo/specs/x.md",
                         "sha": ac.content_sha(BODY)}]))
    v = res["verdicts"][0]
    assert set(v) == {"dst", "verdict", "reason", "vault_sha"}
    assert v["verdict"] == "apply" and v["vault_sha"] is None
    assert set(res["counts"]) == set(ac.API_VERDICTS)


# ── MOC 查重 ──────────────────────────────────────────────────────────────

def test_moc_dedupe(db_conn, ledger_conn, vault_dir):
    dst = "1-项目/md-repo/specs/x.md"
    _apply(db_conn, ledger_conn, vault_dir,
           [{"dst": dst, "content": BODY, "sha": ac.content_sha(BODY)}])
    moc = vault_dir / "1-项目/md-repo/specs/MOC.md"
    assert moc.is_file()
    first = moc.read_bytes()
    # second apply of the same doc (uptodate → skipped) must not duplicate;
    # force a direct second upsert to pin the dedupe itself:
    ac._moc_update(vault_dir, dst, "b2")
    assert moc.read_bytes() == first
    assert moc.read_text().count("[[x.md]]") == 1
    # a distinct doc appends
    ac._moc_update(vault_dir, "1-项目/md-repo/specs/y.md", "b2")
    assert moc.read_text().count("[[") == 2


# ── heartbeat storage ─────────────────────────────────────────────────────

def test_heartbeat_only_ok_advances_last_ok(db_conn):
    res = _run(ac.heartbeat(db_conn, "t1", "b1", ok=False))
    assert res["stored"] is True and res["last_ok"] is None
    res = _run(ac.heartbeat(db_conn, "t1", "b2", ok=True))
    assert res["last_ok"] is not None
    ok_iso = res["last_ok"]
    res = _run(ac.heartbeat(db_conn, "t1", "b3", ok=False))
    assert res["last_ok"] == ok_iso                   # not advanced
    from server.vault.db import archive_state
    row = archive_state.get_heartbeat(db_conn, "t1")
    assert row["last_batch_id"] == "b3"               # observation always fresh

