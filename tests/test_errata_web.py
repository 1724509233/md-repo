# tests/test_errata_web.py
"""文档修订历史读面：GET /api/errata 定向端点（卡视图退役改造，T14）。

Spec 2026-12-09-errata-direct-edit §5（修订历史面，开问 4 已裁）：勘误卡视图
退役，路由留壳改造为「文档修订历史」只读面——**数据源 = 权威双域**：
proposals（ledger_conn，type=errata，终态 {merged, repo_pending}——applied
已并入 merged，spec 2026-12-11 §3.6）+
change_log（db_conn，batch_id=``proposal:<id>``——T4 register 归因，裁决 4）。
**不依赖 errata_index**（该表随卡模型退役，T11 drop）。

定向读面硬约束（沿 2026-12-04 §7）：``path`` 必填（缺失 → 400）——无列表/浏览
模式。读面刻意全库（红线 5）：机器区文档作为 target 不特判——路径守卫只拦
``.trash``/``.sync`` 首段与穿越形态（safe_rel_path，照 get_doc）。

响应契约 v3（前端线按此编码）::

    {"revisions": [{"id": int, "date": str, "ts": float,
                    "section": str, "summary": str, "status": str}]}

倒序时间线（(ts, id) 降序确定输出）。date = YYYY-MM-DD（服务端本地时区，
Q5 钉）；ts = epoch 秒（merged = change_log 落行 ts；repo_pending / 行缺失
回退 = proposals.updated_at——绝不造日期）。section = payload 节标识经
``norm_heading_text`` 归一（「## A」/面包屑 → heading 文本）。summary =
``display_title`` 链（title → justification 首行 → type）。payload 不可解析 /
target 不符 → 整行跳过（fail-open——循旧卡行跳过语义）。无修订 →
``{"revisions": []}``（前端零面板）。
"""
import json
from datetime import datetime

import pytest

from server.vault.db import proposal_records


def _seed_proposal(ledger_conn, *, status="merged", type_="errata",
                   target="notes/doc.md", section="## 背景",
                   title="修正安装说明中的端口号", justification="",
                   created_at=1000.0, updated_at=2000.0,
                   payload_raw=None):
    """proposals 行直插（读面测试不经过状态机——终态直写）。

    payload_raw 覆盖默认 payload JSON（坏形态钉用）；默认 = 合法 ErrataPayload
    最简子集（target/section + 展示键）。返回行 id。
    """
    payload = payload_raw if payload_raw is not None else json.dumps({
        "target": target,
        "section": section,
        "section_current": "## 背景\n\n旧文。\n",
        "section_revised": "## 背景\n\n修订文。\n",
        "contradiction": "两注矛盾",
        "excerpts": [{"path": "notes/a.md", "quote": "q1"},
                     {"path": "notes/b.md", "quote": "q2"}],
    }, ensure_ascii=False)
    cur = ledger_conn.execute(
        "INSERT INTO proposals (type, actor, run_id, status, payload, "
        "source_refs, justification, reject_reason, created_at, updated_at, "
        "merged_at, title) VALUES (?, 'proofreader', 'run-1', ?, ?, '[]', "
        "?, '', ?, ?, '', ?)",
        (type_, status, payload, justification, created_at, updated_at, title),
    )
    ledger_conn.commit()
    return cur.lastrowid


def _seed_change(db_conn, path, batch_id, ts, op="update", source="executor"):
    """change_log 行直插（T4 register 归因形态：batch_id=proposal:<id>）。"""
    db_conn.execute(
        "INSERT INTO change_log (ts, source, op, path, batch_id) "
        "VALUES (?, ?, ?, ?, ?)",
        (ts, source, op, path, batch_id),
    )
    db_conn.commit()


def _local_noon(day):
    """本地正午 epoch 秒——date 钉的时区安全锚（任何 |UTC 偏移|<12h 的时区，
    fromtimestamp 回读恒为当日；测试与端点同机同时区）。"""
    return datetime(day[0], day[1], day[2], 12, 0, 0).timestamp()


# ── 端点形钉：proposals + change_log 权威源 ─────────────────────────────────

def test_get_revisions_merged_from_proposals_and_change_log(
        client, vault_dir, ledger_conn, db_conn):
    # 端点形：merged 勘误提案 + change_log 落行 → 时间线条目全字段。
    # date = change_log ts 的 YYYY-MM-DD（Q5）；ts = 落行时刻（非 updated_at）；
    # section 归一（「## 背景」→「背景」）；summary = title（display_title 首层）。
    pid = _seed_proposal(ledger_conn, status="merged",
                         updated_at=_local_noon((2026, 12, 11)))
    ts = _local_noon((2026, 12, 10))
    _seed_change(db_conn, "notes/doc.md", f"proposal:{pid}", ts)
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    assert r.status_code == 200
    assert r.json() == {"revisions": [{
        "id": pid,
        "date": "2026-12-10",
        "ts": ts,
        "section": "背景",
        "summary": "修正安装说明中的端口号",
        "status": "merged",
    }]}


def test_get_revisions_repo_pending_uses_updated_at(client, vault_dir,
                                                     ledger_conn, db_conn):
    # repo_pending 路：零写 → 无 change_log 行；ts/date 回退 updated_at
    # （入 pending 态时刻——账龄可见的数据基础，Q4 徽标的语义锚）。
    pid = _seed_proposal(ledger_conn, status="repo_pending",
                         updated_at=_local_noon((2026, 12, 9)))
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    assert r.status_code == 200
    items = r.json()["revisions"]
    assert len(items) == 1
    assert items[0]["status"] == "repo_pending"
    assert items[0]["date"] == "2026-12-09"
    assert items[0]["ts"] == pytest.approx(_local_noon((2026, 12, 9)))


def test_get_revisions_merged_missing_change_row_falls_back(client, vault_dir,
                                                              ledger_conn,
                                                              db_conn):
    # fail-open：merged 但 change_log 行缺失（watcher 迟到/异常形态）→
    # ts 回退 updated_at——条目仍在（修订发生过），绝不造日期也绝不整行消失。
    pid = _seed_proposal(ledger_conn, status="merged",
                         updated_at=_local_noon((2026, 12, 8)))
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    items = r.json()["revisions"]
    assert len(items) == 1
    assert items[0]["id"] == pid
    assert items[0]["date"] == "2026-12-08"
    assert items[0]["ts"] == pytest.approx(_local_noon((2026, 12, 8)))


def test_get_revisions_reverse_chronological(client, vault_dir, ledger_conn,
                                             db_conn):
    # 倒序时间线：(ts, id) 降序。新修订在前；同 ts 平票 id 大者在前
    # （确定性——表不承诺次序，端点定序）。
    p_old = _seed_proposal(ledger_conn, status="merged", section="## 旧节",
                           title="旧修订", updated_at=_local_noon((2026, 12, 1)))
    p_new = _seed_proposal(ledger_conn, status="merged", section="## 新节",
                           title="新修订", updated_at=_local_noon((2026, 12, 1)))
    ts_old = _local_noon((2026, 12, 8))
    ts_new = _local_noon((2026, 12, 10))
    _seed_change(db_conn, "notes/doc.md", f"proposal:{p_old}", ts_old)
    _seed_change(db_conn, "notes/doc.md", f"proposal:{p_new}", ts_new)
    # 同 ts 平票对（第三条）：与 p_new 同 ts、id 更大 → 平票时排最前。
    p_tie = _seed_proposal(ledger_conn, status="merged", section="## 平票",
                           title="平票修订", updated_at=_local_noon((2026, 12, 1)))
    _seed_change(db_conn, "notes/doc.md", f"proposal:{p_tie}", ts_new)
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    ids = [it["id"] for it in r.json()["revisions"]]
    assert ids == [p_tie, p_new, p_old]   # 平票 id 大者前；ts 新者前


def test_get_revisions_only_terminal_errata(client, vault_dir, ledger_conn,
                                             db_conn):
    # 状态门：仅终态 {merged, repo_pending} 入时间线——pending /
    # awaiting_review / conflict / rejected / expired / malformed 全不呈现
    # （修订历史 = 已发生修订的审计面，非提案队列）。类型门：非 errata 提案
    # 即便终态也不入（type 过滤）。
    _seed_proposal(ledger_conn, status="pending", title="待审")
    _seed_proposal(ledger_conn, status="awaiting_review", title="待人审")
    _seed_proposal(ledger_conn, status="conflict", title="冲突")
    _seed_proposal(ledger_conn, status="rejected", title="驳回")
    _seed_proposal(ledger_conn, status="expired", title="过期")
    _seed_proposal(ledger_conn, status="malformed", title="畸形")
    _seed_proposal(ledger_conn, type_="summary", status="merged",
                   title="非勘误终态")
    pid = _seed_proposal(ledger_conn, status="repo_pending", title="在案")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    items = r.json()["revisions"]
    assert [it["id"] for it in items] == [pid]
    assert items[0]["summary"] == "在案"


def test_get_revisions_target_match_and_normalization(client, vault_dir,
                                                       ledger_conn, db_conn):
    # target 匹配：他文档提案不呈现；反斜杠形态经 safe_rel_path 归一后匹配
    # （提案期 target 自由形态——读面以归一 posix 串比对，循旧 errata_index
    # target_path 字节比对口径）。
    pid = _seed_proposal(ledger_conn, status="merged", title="正斜杠")
    pid_bs = _seed_proposal(ledger_conn, status="merged",
                            target="notes\\doc.md", title="反斜杠形态")
    _seed_proposal(ledger_conn, status="merged", target="notes/other.md",
                   title="他文档修订")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    titles = sorted(it["summary"] for it in r.json()["revisions"])
    # 正斜杠 + 反斜杠归一后同属本文档 → 两条呈现；他文档不呈现
    assert titles == ["反斜杠形态", "正斜杠"]
    assert pid in [it["id"] for it in r.json()["revisions"]]
    assert pid_bs in [it["id"] for it in r.json()["revisions"]]


def test_get_revisions_bad_payload_skips_row(client, vault_dir, ledger_conn,
                                             db_conn):
    # fail-open：payload 不可解析（坏 JSON / 非 dict / target 非串）→ 整行跳过，
    # 同目标其余条目照常呈现；不炸不 500（循旧「卡不在盘整行跳过」语义）。
    _seed_proposal(ledger_conn, status="merged", payload_raw="not-json{")
    _seed_proposal(ledger_conn, status="merged", payload_raw='["arr"]')
    _seed_proposal(ledger_conn, status="merged",
                   payload_raw=json.dumps({"target": 42, "section": "## A"}))
    pid = _seed_proposal(ledger_conn, status="merged", title="完好条目")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    items = r.json()["revisions"]
    assert [it["id"] for it in items] == [pid]


def test_get_revisions_legacy_payload_with_candidate_survives(
        client, vault_dir, ledger_conn, db_conn):
    """R2 旧载荷兼容裁决（T14 读面核验）：携带 candidate 的旧存储 payload
    ——端点是 JSON 透传（get_errata_revision_rows 纯 SQL + json.loads +
    target 匹配，绝不对存储 payload 重验 ErrataPayload）→ 时间线条目照常
    呈现，不炸不 500（candidate 是 extra 键，读面无感知）。"""
    pid = _seed_proposal(
        ledger_conn, status="merged", title="旧载荷修订",
        payload_raw=json.dumps({
            "target": "notes/doc.md", "section": "## 背景",
            "section_current": "## 背景\n\n旧文。\n",
            "section_revised": "## 背景\n\n修订文。\n",
            "contradiction": "两注矛盾",
            "candidate": "reading A",  # 旧键（卡时代残留）
            "rationale": "dates",
            "excerpts": [{"path": "notes/a.md", "quote": "q1", "label": "甲"},
                         {"path": "notes/b.md", "quote": "q2", "label": "乙"}],
        }, ensure_ascii=False))
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    assert r.status_code == 200
    items = r.json()["revisions"]
    assert [it["id"] for it in items] == [pid]
    assert items[0]["section"] == "背景"


def test_get_revisions_summary_display_title_chain(client, vault_dir,
                                                   ledger_conn, db_conn):
    # summary = display_title 链：title 缺省（legacy/异常行）→ justification
    # 首非空行（strip）；再缺 → type。新行恒 title（propose 必填保证）。
    pid1 = _seed_proposal(ledger_conn, status="merged", title="",
                          justification="  首行理由\n第二行\n")
    pid2 = _seed_proposal(ledger_conn, status="merged", title="",
                          justification="")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    by_id = {it["id"]: it["summary"] for it in r.json()["revisions"]}
    assert by_id[pid1] == "首行理由"
    assert by_id[pid2] == "errata"


def test_get_revisions_section_normalized(client, vault_dir, ledger_conn,
                                          db_conn):
    # section 归一（norm_heading_text 单实现）：「## A」/ 裸文本 / 面包屑
    # 三形态收敛 heading 文本——时间线 meta 行呈现归一形态（Q2 设计：节「X」）。
    _seed_proposal(ledger_conn, status="merged", section="## 安装",
                   title="a")
    _seed_proposal(ledger_conn, status="merged", section="裸文本节",
                   title="b")
    _seed_proposal(ledger_conn, status="merged", section="指南 > 深度",
                   title="c")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    sections = {it["summary"]: it["section"] for it in r.json()["revisions"]}
    assert sections == {"a": "安装", "b": "裸文本节", "c": "深度"}


def test_get_revisions_empty_target(client, vault_dir, ledger_conn, db_conn):
    # 无修订提案 → {"revisions": []}（形状不变——前端零面板零分支）；目标
    # 文档不在盘同形（端点是投影读面，不 404——无行即空集）。
    r = client.get("/api/errata", params={"path": "notes/test.md"})
    assert r.status_code == 200
    assert r.json() == {"revisions": []}
    r2 = client.get("/api/errata", params={"path": "notes/ghost.md"})
    assert r2.status_code == 200
    assert r2.json() == {"revisions": []}


def test_get_revisions_missing_path_400(client):
    # 定向性硬钉（沿 spec 2026-12-04 §7）：无 path → 400——绝不返回全集/列表形态。
    r = client.get("/api/errata")
    assert r.status_code == 400
    assert r.json()["detail"] == "path required"


def test_get_revisions_empty_path_400(client):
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
def test_get_revisions_guarded_paths_400(client, path):
    # safe_rel_path 守卫照 get_doc 形态：None → 400（.trash/.sync 首段被拦）。
    r = client.get("/api/errata", params={"path": path})
    assert r.status_code == 400
    assert r.json()["detail"] == "invalid path"


def test_get_revisions_machine_zone_target_not_special(client, vault_dir,
                                                        ledger_conn, db_conn):
    # 读面刻意全库（AGENTS.md 红线 5 / 本端点是读面）：机器区文档作为 target
    # 不特判——路径守卫只拦 .trash/.sync/穿越，index/ 目标照常呈现。
    pid = _seed_proposal(ledger_conn, status="merged", target="index/entities.md",
                         title="机器区修订")
    r = client.get("/api/errata", params={"path": "index/entities.md"})
    assert r.status_code == 200
    items = r.json()["revisions"]
    assert [it["id"] for it in items] == [pid]


def test_get_revisions_independent_of_errata_index(client, vault_dir,
                                                   ledger_conn, db_conn):
    # 权威源钉（T14 核心）：errata_index 表 drop 后端点照常工作——数据源 =
    # proposals + change_log，旧投影表零依赖（T11 drop 的前置证明；表在而
    # 不读同钉：空表 + 有提案 → 条目照出）。
    db_conn.execute("DROP TABLE errata_index")
    db_conn.commit()
    pid = _seed_proposal(ledger_conn, status="merged", title="无表修订")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    assert r.status_code == 200
    assert [it["id"] for it in r.json()["revisions"]] == [pid]


def test_get_revisions_change_row_attribution(client, vault_dir, ledger_conn,
                                               db_conn):
    # 归因钉：change_log 行按 batch_id=proposal:<id> join（T4 register 归因，
    # 裁决 4）——他提案行/他 batch 行不参与；同 path 的无关更新行不混入。
    pid = _seed_proposal(ledger_conn, status="merged", title="甲")
    _seed_change(db_conn, "notes/doc.md", f"proposal:{pid}",
                 _local_noon((2026, 12, 10)))
    _seed_change(db_conn, "notes/doc.md", "proposal:999",
                 _local_noon((2026, 12, 11)))          # 他提案的行
    _seed_change(db_conn, "notes/doc.md", "", _local_noon((2026, 12, 12)))  # 无关更新
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    items = r.json()["revisions"]
    assert len(items) == 1
    assert items[0]["ts"] == pytest.approx(_local_noon((2026, 12, 10)))
    assert items[0]["date"] == "2026-12-10"


def test_get_revisions_ledger_face_not_document_face(client, vault_dir,
                                                      ledger_conn, db_conn):
    # 账本面钉：端点 = 账本投影读面——目标文档一概不读（旧模型「卡不在盘
    # 整行跳过」是卡文件读面语义；修订历史 = 账本面，文档在否与时间线无关）。
    # 本测试的目标文档 notes/doc.md 根本不在盘（fixture 只有 notes/test.md）
    # → 条目照常呈现即钉死零读盘。
    pid = _seed_proposal(ledger_conn, status="merged", title="文档不在盘")
    r = client.get("/api/errata", params={"path": "notes/doc.md"})
    assert r.status_code == 200
    assert [it["id"] for it in r.json()["revisions"]] == [pid]


def test_errata_revision_rows_sql_face(ledger_conn):
    # SQL 底座钉（proposal_records 读面）：type=errata × 终态 {merged,
    # repo_pending} 过滤 + id 序——端点数据源的锁外读面单测。
    a = _seed_proposal(ledger_conn, status="merged", title="a")
    b = _seed_proposal(ledger_conn, status="repo_pending", title="b")
    _seed_proposal(ledger_conn, status="conflict", title="c")
    _seed_proposal(ledger_conn, type_="summary", status="merged", title="d")
    rows = proposal_records.get_errata_revision_rows(ledger_conn)
    assert [r["id"] for r in rows] == [a, b]
    assert all(r["type"] == "errata" for r in rows)