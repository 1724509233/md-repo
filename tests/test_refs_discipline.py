"""refs: prepare/apply split — rename-failure leaves referrers untouched
(F9); in-batch referrer redirect; decode skip; atomic writes (F10/F11).

Graph setup note (plan 2026-11-17 Task 4, verified against the fixtures):
the ``db_conn`` fixture's ``init_db`` runs ``init_graph`` — the edges table
EXISTS but is EMPTY, so ``_find_referrers`` takes its documented fallback
(full-vault md scan). No ``graph_extract_file`` seeding is needed; the
fallback path supplies the referrer set and the plan's assertions hold.
"""
import pathlib

from server.vault.fs.vault_ops import safe_rel_path
from server.vault.orchestration.refs import (
    apply_reference_updates,
    prepare_reference_updates,
)


def _seed(vault_dir):
    (vault_dir / "notes").mkdir(parents=True, exist_ok=True)
    (vault_dir / "notes" / "r1.md").write_bytes(b"links [[notes/moved.md]]")
    (vault_dir / "notes" / "moved.md").write_bytes(b"payload")


def test_failed_rename_leaves_referrers_untouched(vault_dir, db_conn, monkeypatch):
    _seed(vault_dir)
    real_rename = pathlib.Path.rename

    def fake_rename(self, target):
        if self.name == "moved.md":  # web move 的 src.rename(dst) 失败
            raise OSError("locked by obsidian")
        return real_rename(self, target)

    monkeypatch.setattr(pathlib.Path, "rename", fake_rename)
    moves = [("notes/moved.md", "notes/renamed.md")]
    prepared = prepare_reference_updates(db_conn, vault_dir, moves)
    try:
        (vault_dir / "notes" / "moved.md").rename(vault_dir / "notes" / "renamed.md")
    except OSError:
        pass  # 与 console.move/move_docs 的失败路径同构：不 apply
    monkeypatch.undo()
    assert b"[[notes/moved.md]]" in (vault_dir / "notes" / "r1.md").read_bytes()


def test_in_batch_referrer_redirect(vault_dir, db_conn):
    # r1 链接 r2，两者同批移动：prepare 读 r1 旧路径，apply 落 r1 新路径。
    (vault_dir / "notes").mkdir(parents=True, exist_ok=True)
    (vault_dir / "notes" / "r1.md").write_bytes(b"see [[notes/r2.md]]")
    (vault_dir / "notes" / "r2.md").write_bytes(b"payload")
    moves = [("notes/r1.md", "notes/dst/r1.md"), ("notes/r2.md", "notes/dst/r2.md")]
    prepared = prepare_reference_updates(db_conn, vault_dir, moves)
    assert prepared, "r1 must be a referrer of r2"
    for old, new in moves:  # rename 全部成功
        (vault_dir / new).parent.mkdir(parents=True, exist_ok=True)
        (vault_dir / old).rename(vault_dir / new)
    n = apply_reference_updates(
        vault_dir, prepared, redirect={o: n_ for o, n_ in moves})
    assert n == 1
    assert b"[[notes/dst/r2.md]]" in (vault_dir / "notes" / "dst" / "r1.md").read_bytes()


def test_prepare_skips_non_utf8_referrer(vault_dir, db_conn):
    _seed(vault_dir)
    (vault_dir / "notes" / "gbk.md").write_bytes(b"also [[notes/moved.md]] \xd6\xd0")
    prepared = prepare_reference_updates(db_conn, vault_dir,
                                         [("notes/moved.md", "notes/new.md")])
    rels = [rel for rel, _ in prepared]
    assert "notes/r1.md" in rels
    assert "notes/gbk.md" not in rels  # 跳过，不写回
    assert (vault_dir / "notes" / "gbk.md").read_bytes() == \
        b"also [[notes/moved.md]] \xd6\xd0"


# ── link-variant matrix (issue 2026-11-20 move-docs-dir-rename-ref-not-updated) ──

def test_dir_rename_rewrites_all_link_variants(vault_dir, db_conn):
    """目录改名（文件名不变）场景：五种链接拼写全部改写，锚点/别名/表格
    转义管道原样保留；裸名链接因 stem 未变而仍然有效，刻意不改写。"""
    (vault_dir / "old_dir").mkdir()
    (vault_dir / "old_dir" / "MOC.md").write_bytes(b"payload")
    (vault_dir / "ref.md").write_bytes(
        b"A:[[old_dir/MOC.md]]\n"          # 全路径含 .md
        b"B:[[old_dir/MOC|alias]]\n"      # 全路径无 .md + 别名（事故主形态）
        b"C:[[old_dir/MOC.md#sec]]\n"     # 锚点
        b"D:[[old_dir/MOC.md#sec|anchored]]\n"  # 锚点 + 别名
        b"E:[[old_dir/MOC.md\\|table]]\n"  # 表格转义管道
        b"F:[[old_dir/MOC#tail|t]]\n"     # 无 .md 全路径 + 锚点 + 别名
        b"G:[[MOC]]\n"                    # 裸名（stem 未变 → 保持）
    )
    prepared = prepare_reference_updates(
        db_conn, vault_dir, [("old_dir/MOC.md", "new_dir/MOC.md")])
    assert prepared, "ref.md must be a referrer"
    apply_reference_updates(vault_dir, prepared)
    text = (vault_dir / "ref.md").read_bytes().decode()
    assert "[[new_dir/MOC.md]]" in text
    assert "[[new_dir/MOC|alias]]" in text
    assert "[[new_dir/MOC.md#sec]]" in text
    assert "[[new_dir/MOC.md#sec|anchored]]" in text
    assert "[[new_dir/MOC.md\\|table]]" in text
    assert "[[new_dir/MOC#tail|t]]" in text
    assert "[[MOC]]" in text  # 目录改名不改 stem，裸名链接依旧解析
    assert "old_dir" not in text


def test_stem_change_rewrites_bare_name(vault_dir, db_conn):
    """stem 改变时裸名链接必须跟随改写（issue 沙箱 t3→t3x 对照）。"""
    (vault_dir / "t3.md").write_bytes(b"x")
    (vault_dir / "ref.md").write_bytes(b"see [[t3]] and [[t3|a]] and [[t3#s|b]]")
    prepared = prepare_reference_updates(db_conn, vault_dir,
                                         [("t3.md", "t3x.md")])
    apply_reference_updates(vault_dir, prepared)
    text = (vault_dir / "ref.md").read_bytes().decode()
    assert "[[t3x]]" in text
    assert "[[t3x|a]]" in text
    assert "[[t3x#s|b]]" in text
    # 旧拼写逐一消失（注意 [[t3x 含子串 [[t3，须按完整链接形断言）
    assert "[[t3]]" not in text
    assert "[[t3|" not in text
    assert "[[t3#" not in text


def test_sibling_names_not_collaterally_rewritten(vault_dir, db_conn):
    """边界：目标名是另一存活文件名的前缀时不得误伤（MOC vs MOCX）。"""
    (vault_dir / "notes" / "MOC.md").write_bytes(b"x")
    (vault_dir / "notes" / "MOCX.md").write_bytes(b"x")
    (vault_dir / "ref.md").write_bytes(b"[[notes/MOC]] [[notes/MOCX]] [[MOCX]]")
    prepared = prepare_reference_updates(
        db_conn, vault_dir, [("notes/MOC.md", "notes/archive/MOC.md")])
    apply_reference_updates(vault_dir, prepared)
    text = (vault_dir / "ref.md").read_bytes().decode()
    assert "[[notes/archive/MOC]]" in text
    assert "[[notes/MOCX]]" in text  # 兄弟文件原样
    assert "[[MOCX]]" in text        # 裸名兄弟文件原样
