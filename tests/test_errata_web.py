# tests/test_errata_web.py
"""Web 勘误读面：GET /api/errata 定向端点 + verdict/body 共享底座单元钉。

Spec 2026-12-04-doc-supersession-lifecycle-design §7（web 消费面）：勘误渲染
走定向端点 ``GET /api/errata?path=``——**定向读面，不暴露目录浏览**（无列表/
浏览模式，无「返回全部卡」参数——缺失 path 即 400）。响应契约 v2（前端线按此
编码，Plan 3 §7 折叠面板数据源）::

    {"errata": [{"section": str, "errata_on": str | null,
                 "card_path": str, "verdict": [str, ...], "body": str}]}

verdict = 共享底座 ``errata_verdict_lines``（卡「## 裁决」节非空行，Plan 2
errata-wiring 提取自 read_doc——行为等价钉见本文件底座三态钉）；body = 卡全文
（``errata_card_body``：剥首个 frontmatter 块，正文 ``---`` hr 不动——面板直接
展示卡内容，§6.2 引文摘录供人工核对锚漂移）。两值经 ``errata_card_view``
同卡同读；卡不在盘/不可读 → 整行跳过（fail-open——投影行可能陈旧，循
read_doc 注入同语义；verdict/body 同缺，无半行）；``errata_on`` NULL → null
（绝不造日期）；(section, card_path) 升序确定（表不承诺次序）。读面刻意全库
（红线 5）：机器区文档作为 target 不特判。
"""
import pytest

from server.vault.db.errata_sql import upsert_errata
from server.vault.orchestration.errata import (
    errata_card_body,
    errata_card_view,
    errata_verdict_lines,
    norm_heading_text,
)


def _w(vault, rel, text):
    (vault / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / rel).write_bytes(text.encode("utf-8"))   # 二进制写入（Windows 换行红线）


def _card(vault, rel, candidate="现行值 Y", date="2026-12-08"):
    """裁决书形态卡（_merge_errata 物化产物同形态的端点侧最简子集）：
    frontmatter 不影响端点（投影行由 upsert_errata 直写）——卡本体只需
    「## 裁决」节（verdict 抽取法源）+ 矛盾节（降档核对锚，不在裁决节内）。"""
    _w(vault, rel,
       f"## 裁决\n\n"
       f"⚠️ 本节已过时。现行：{candidate}（确权于 {date}，依据 [[notes/src.md]]）\n\n"
       "## 矛盾\n矛盾描述\n\n摘录：q1\n")


def _verdict(candidate="现行值 Y", date="2026-12-08"):
    return [f"⚠️ 本节已过时。现行：{candidate}（确权于 {date}，依据 [[notes/src.md]]）"]


def _body(candidate="现行值 Y", date="2026-12-08"):
    """_card fixture 卡的 body（无 frontmatter → 全文照读——与 _card 文本
    逐字镜像；_verdict 同款 fixture 侧镜像钉）。"""
    return (f"## 裁决\n\n"
            f"⚠️ 本节已过时。现行：{candidate}（确权于 {date}，依据 [[notes/src.md]]）\n\n"
            "## 矛盾\n矛盾描述\n\n摘录：q1\n")


# ── 底座提取等价钉：共享模块函数行为（三态 + heading 归一）──────────────────

def test_shared_verdict_lines_with_section(vault_dir):
    # 有裁决节 → 节内非空行（strip、空行剔除、止于下一个同级/更高级 heading；
    # 更深子节的行属本节——照收）。
    _w(vault_dir, "index/errata/c1.md",
       "# 卡\n\n## 裁决\n\nline one\n\n   \nline two\n\n### 依据\nbasis line\n\n"
       "## 矛盾\nexcerpt\n")
    assert errata_verdict_lines(vault_dir, "index/errata/c1.md") == [
        "line one", "line two", "### 依据", "basis line"]


def test_shared_verdict_lines_without_section(vault_dir):
    # 无裁决节 → []（块降为声明+卡指针——卡本体仍可达，不是 None）。
    _w(vault_dir, "index/errata/c2.md", "# 卡\n\n## 矛盾\nexcerpt\n")
    assert errata_verdict_lines(vault_dir, "index/errata/c2.md") == []


def test_shared_verdict_lines_missing_card(vault_dir):
    # 卡不在盘 → None（调用方跳过——投影行可能陈旧，fail-open）。
    assert errata_verdict_lines(vault_dir, "index/errata/gone.md") is None


def test_shared_norm_heading_text_converges(vault_dir):
    # heading 行 / 裸文本 / 面包屑三形态收敛同串（提取前 read_doc 私有函数的
    # 行为钉——两侧经同一函数归一是 section 形态收敛的承重契约）。
    assert norm_heading_text("## A") == "A"
    assert norm_heading_text("A") == "A"
    assert norm_heading_text("Doc2 > Deep") == "Deep"
    assert norm_heading_text("## Doc2 > Deep") == "Deep"


# ── body 底座钉：frontmatter 剥离精确 + 合并读（errata_card_body/view）──────

def test_shared_body_strips_first_fm_block_only(vault_dir):
    # 剥离精确：只剥首个 frontmatter 块（首 --- 行至配对裸 --- 闭合行）；
    # 闭合行后首空白行剥离（物化卡 ---\n\n 形态的块尾伪影）；正文中的
    # --- hr 原样保留（闭合行之后的 hr 不在剥离扫描面内）。
    _w(vault_dir, "index/errata/c3.md",
       "---\ntarget: notes/doc.md\nsection: '## A'\nerrata_on: '2026-12-08'\n---\n"
       "\n## 裁决\n\nline one\n\n---\n\n## 矛盾\n\n摘录：q1\n")
    assert errata_card_body(vault_dir, "index/errata/c3.md") == (
        "## 裁决\n\nline one\n\n---\n\n## 矛盾\n\n摘录：q1\n")


def test_shared_body_no_frontmatter_full_text(vault_dir):
    # 无 frontmatter → 全文照读（_card fixture 同款形态——不加工）。
    _w(vault_dir, "index/errata/c4.md", "## 裁决\n\nx\n")
    assert errata_card_body(vault_dir, "index/errata/c4.md") == "## 裁决\n\nx\n"


def test_shared_body_hr_first_card_not_stripped(vault_dir):
    # 边界①（闸门钉）：首行 --- hr + 后文再一个 --- hr 的无 frontmatter 卡
    # ——块内文非 YAML mapping（闸门 _frontmatter 拒）→ 全文保全，hr 间正文
    # 绝不 masquerade 为 frontmatter 被吞。
    text = "---\n\n## 裁决\n\nx\n\n---\n\nrest\n"
    _w(vault_dir, "index/errata/c5.md", text)
    assert errata_card_body(vault_dir, "index/errata/c5.md") == text


def test_shared_body_unclosed_fm_full_text(vault_dir):
    # 边界③（闭合钉）：首 --- 行无配对裸 --- 闭合行（含 "--- xxx" 形态——
    # 写面 _FM_RE 前缀匹配会认闭合、读面位置剥离只认裸行）→ 全文兜底。
    text = "---\ntarget: notes/doc.md\n--- extra\nrest\n"
    _w(vault_dir, "index/errata/c6.md", text)
    assert errata_card_body(vault_dir, "index/errata/c6.md") == text


def test_shared_body_missing_card(vault_dir):
    # 卡不在盘 → None（与 verdict 底座同 fail-open 语义）。
    assert errata_card_body(vault_dir, "index/errata/gone.md") is None


def test_shared_card_view_single_read(vault_dir):
    # 合并读：verdict 与 body 同卡同读（同一次读取同一份内容——verdict 节
    # 行与 body 全文同源一致）；卡离盘 → None（两值同缺，端点整行跳过）。
    _w(vault_dir, "index/errata/c7.md",
       "---\ntarget: notes/doc.md\n---\n\n## 裁决\n\nL1\n\n### 子\nsub\n\n"
       "## 矛盾\nex\n")
    assert errata_card_view(vault_dir, "index/errata/c7.md") == {
        "verdict": ["L1", "### 子", "sub"],
        "body": "## 裁决\n\nL1\n\n### 子\nsub\n\n## 矛盾\nex\n",
    }
    assert errata_card_view(vault_dir, "index/errata/gone.md") is None


# ── GET /api/errata 端点钉 ──────────────────────────────────────────────────

def test_get_errata_returns_verdict_lines(client, vault_dir, db_conn):
    # 端点形：fixture 卡带裁决节 → verdict 行内容 + 投影行字段透传。
    _w(vault_dir, "notes/doc.md", "# Doc\n\n## A\n\nold wrong value\n")
    _card(vault_dir, "index/errata/c1.md")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    assert r.status_code == 200
    assert r.json() == {"errata": [{
        "section": "## A",
        "errata_on": "2026-12-08",
        "card_path": "index/errata/c1.md",
        "verdict": _verdict(),
        "body": _body(),
    }]}


def test_get_errata_sorted_deterministic_null_date_passthrough(
        client, vault_dir, db_conn):
    # 表不承诺次序 → 写库序反转不影响呈现序：(section, card_path) 升序
    # （文档级 "" 最前）；errata_on NULL → null（绝不造日期）。
    _w(vault_dir, "notes/doc.md", "# Doc\n")
    _card(vault_dir, "index/errata/c-b.md", candidate="值 B", date="2026-12-09")
    _card(vault_dir, "index/errata/c-doc.md", candidate="文档级值")
    _card(vault_dir, "index/errata/c-a.md", candidate="值 A")
    upsert_errata(db_conn, "notes/doc.md", "## B",
                  "index/errata/c-b.md", "2026-12-09")   # 先写 B（反序）
    upsert_errata(db_conn, "notes/doc.md", "",
                  "index/errata/c-doc.md", None)          # 文档级（无日期）
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c-a.md", "2026-12-08")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    assert r.status_code == 200
    items = r.json()["errata"]
    assert [(i["section"], i["card_path"]) for i in items] == [
        ("", "index/errata/c-doc.md"),
        ("## A", "index/errata/c-a.md"),
        ("## B", "index/errata/c-b.md"),
    ]
    assert items[0]["errata_on"] is None    # NULL → null（不造日期）
    assert items[1]["errata_on"] == "2026-12-08"
    assert items[2]["errata_on"] == "2026-12-09"


def test_get_errata_empty_target(client, vault_dir, db_conn):
    # 无勘误行 → {"errata": []}（形状不变——前端零分支）；目标文档不在盘
    # 同形（端点是投影读面，不 404——无行即空集）。
    r = client.get("/api/errata", params={"path": "notes/test.md"})
    assert r.status_code == 200
    assert r.json() == {"errata": []}
    r2 = client.get("/api/errata", params={"path": "notes/ghost.md"})
    assert r2.status_code == 200
    assert r2.json() == {"errata": []}


def test_get_errata_missing_path_400(client):
    # 定向性硬钉（spec §7）：无 path → 400——绝不返回全集/列表形态。
    r = client.get("/api/errata")
    assert r.status_code == 400
    assert r.json()["detail"] == "path required"


def test_get_errata_empty_path_400(client):
    # ?path=（空串）→ safe_rel_path 拒 → 400（与缺失同守卫面）。
    r = client.get("/api/errata", params={"path": ""})
    assert r.status_code == 400
    assert r.json()["detail"] == "invalid path"


@pytest.mark.parametrize("path", [
    ".trash/2026-12-01/x.md",     # 回收站首段（web 面不得直达）
    ".sync/index.db",             # 机器区首段（bug 0eac2e40 同守卫）
    "../secret.md",               # 穿越
    "/notes/doc.md",              # 绝对形态
])
def test_get_errata_guarded_paths_400(client, path):
    # safe_rel_path 守卫照 get_doc 形态：None → 400（.trash/.sync 首段被拦）。
    r = client.get("/api/errata", params={"path": path})
    assert r.status_code == 400
    assert r.json()["detail"] == "invalid path"


def test_get_errata_missing_card_fails_open(client, vault_dir, db_conn):
    # 投影行陈旧（卡离线消亡、行未清——删除事件未达形态）→ 该行跳过
    # （fail-open），同目标其余卡照常呈现；不炸不 500。
    _w(vault_dir, "notes/doc.md", "# Doc\n")
    _card(vault_dir, "index/errata/alive.md")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/gone.md", None)      # 卡不在盘（陈旧行）
    upsert_errata(db_conn, "notes/doc.md", "## B",
                  "index/errata/alive.md", "2026-12-08")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    assert r.status_code == 200
    items = r.json()["errata"]
    assert [i["card_path"] for i in items] == ["index/errata/alive.md"]
    assert items[0]["verdict"] == _verdict()


def test_get_errata_machine_zone_target_not_special(client, vault_dir, db_conn):
    # 读面刻意全库（AGENTS.md 红线 5 / 本端点是读面）：机器区文档作为
    # target 不特判——路径守卫只拦 .trash/.sync/穿越，index/ 目标照常渲染。
    _card(vault_dir, "index/errata/c1.md", candidate="机器区现行值")
    upsert_errata(db_conn, "index/entities.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    r = client.get("/api/errata", params={"path": "index/entities.md"})
    assert r.status_code == 200
    items = r.json()["errata"]
    assert len(items) == 1
    assert items[0]["card_path"] == "index/errata/c1.md"


def test_get_errata_body_passthrough_same_card(client, vault_dir, db_conn):
    # 端点 v2：body 透传（剥 fm、闭合行后首空白行剥离、正文 --- hr 不动）；
    # verdict 与 body 同卡一致（合并读——同一次读取同一份内容，非两读拼接）。
    # hr 居矛盾节内（裁决节外）——body 剥离面与 verdict 抽取面互不侵扰。
    _w(vault_dir, "notes/doc.md", "# Doc\n")
    _w(vault_dir, "index/errata/c1.md",
       "---\ntarget: notes/doc.md\nsection: '## A'\nerrata_on: '2026-12-08'\n---\n"
       "\n## 裁决\n\n现行值 Y\n\n## 矛盾\n\n---\n\n摘录：q1\n")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/c1.md", "2026-12-08")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    assert r.status_code == 200
    assert r.json() == {"errata": [{
        "section": "## A",
        "errata_on": "2026-12-08",
        "card_path": "index/errata/c1.md",
        "verdict": ["现行值 Y"],
        "body": "## 裁决\n\n现行值 Y\n\n## 矛盾\n\n---\n\n摘录：q1\n",
    }]}


def test_get_errata_missing_card_skips_whole_row(client, vault_dir, db_conn):
    # 卡离盘整行跳过：verdict/body 同缺（合并读 None 同站判——无「verdict
    # 有值 body None」半行形态；行整体不出现，非字段置空）。
    _w(vault_dir, "notes/doc.md", "# Doc\n")
    upsert_errata(db_conn, "notes/doc.md", "## A",
                  "index/errata/gone.md", None)
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    assert r.status_code == 200
    assert r.json() == {"errata": []}