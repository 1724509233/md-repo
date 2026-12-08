# 取代边与读面消费 实现计划（Plan 1/3）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 frontmatter 取代声明成为 index.db 的投影边表，并把「降档不剔除 + 链回显 + invalidated 硬过滤」落到 agent 工具、MCP、曝光账三个读面，修复 A1 取代盲区。

**Architecture:** index.db 新增 `supersession` 投影表（frontmatter 是法源，表是投影）+ `files.invalidated` 标记列；抽取挂在 `graph_extract_file` 的既有调用点同批（四处 sibling 调用）+ 全量重建批（`ensure_indexed` / 恢复演练）；读面一个共享 helper 模块（链推导/降档/过滤/回显），agent 工具、MCP、曝光账宇宙过滤器同源 import——三通道禁止各写一份。

**Tech Stack:** Python 3 / SQLite（WAL，index.db）/ pydantic v2 / FastAPI / pytest。零新依赖。

**Spec:** `docs/superpowers/specs/2026-12-04-doc-supersession-lifecycle-design.md`（已批准，commit 55454ec）。本计划覆盖 §3（取代边模型）、§5（agent 消费面：取代降档/链回显/两参数/invalidated 硬过滤）、§8 的「索引/读工具/曝光账/哨兵」行、§9-1/2/3/5 迁移、§4 闸③哨兵出口、§2 的 R4 注记。**不在本计划**：§6 勘误接线（Plan 2）、§7 web 面（Plan 3）、claim 级时效（第二层封）。**搭车修复**（Task 10，既有 bug 非本计划引入）：web 元数据卡把 frontmatter wikilink 吞成 `[X]` 胶囊——取代声明的 frontmatter 形态依赖它正确渲染。

## Global Constraints

- **边方向钉死**：`source_path`=被取代方（旧）→ `target_path`=继承人（新）。「沿边走到无出边节点=现行权威」由此成立。`supersedes:` 拼法写在新文档侧，归一化时**翻转**；`superseded_by:` 拼法写在旧文档侧，方向不变。
- **(source_path, target_path) 唯一**；合并日期规则：任一侧非 NULL 取非 NULL 值；两侧均非 NULL 且不同才取**较早** + warn；两侧均 NULL 维持 NULL（缺省已在索引期 warn，合并不重复 warn）。
- **日期唯一法源 = frontmatter `supersession_on:`**（两拼法同名）。缺失/非法 → NULL + warn；**绝不造日期**（表无权持有法源里没有的日期——缺省取索引日会在每个重建周期改写历史）。
- **表不承诺次序**；分叉回显的主次序 = frontmatter 书写序（呈现期重读法源，不读行序）。
- **回显措辞照抄 spec**：「已被 X 取代（日期）」/「日期未知」/「无现行权威（末端已失效）」/「取代链成环（声明错误）」/「后继已删除」。
- **invalidated = 工具层硬过滤**（红线 4 正解，不靠提示词）：agent 面默认排除，`include_invalidated=true` 显式召回；web 不受排除影响（Plan 3 的事，本计划不碰 web）；曝光账宇宙第⑥条排除。取代是**降档不剔除**（裁决④）。
- 链遍历：环检测 + 深度上限 10；解析失败必须 warn 且可见（logger.warning + 钉测试）。
- **锁纪律**：抽取在 `apply_change` 的 `index_write` 复合临界区内跑（与 `graph_extract_file` 同域，AGENTS.md out-of-registry 铁律不适用——这里走注册 conn）。
- 测试夹具写文件一律 `write_bytes`（Windows newline 红线）。
- 已决项不重开：裁决①-⑥ + 两轮评审修订全部是承重前提。
- vault 冻结镜像不动；迁移任务（Task 11）逐条人工确认（vault 写入纪律 + 裁决③时效判断人工专属）。

## Review Focus

spec 沉默、但最可能咬人的五个输入类——每条都有归属任务的钉：

1. **取代声明的目标不存在/拼不出**（前置声明、笔误）→ warn + skip，边不静默蒸发（Task 2 `test_unresolvable_target_warns_and_skips`）。
2. **跨侧声明 + 无关编辑**：X 声明 `superseded_by: [F]`，F 随后被编辑（自身无声明）→ 边 (X,F) 必须存活——增量抽取不得只清 F 自己端点的行（Task 2 `test_neighbor_declaration_survives_unrelated_edit`）。
3. **恢复演练/全量重建** → 边与 invalidated 标记同批存活，且顺序是「files 重播种之后」（Task 3 `test_rebuild_after_reseed_restores_marks`）。
4. **分叉链次序**：表行序不可靠（无 seq 列、重建不保证），回显序必须来自 frontmatter 原序（Task 4 `test_branch_order_from_frontmatter_not_rowid`）。
5. **top_k 边界**：invalidated 过滤发生在 `rag_search` 取回 top_k **之后** → 结果数缩水属预期（不补采）；钉住防被误读为 bug 或「顺手修成补采」（Task 5 `test_invalidated_filter_shrinks_not_refills`）。

---

## File Structure

**新建：**
- `server/vault/db/supersession_sql.py` — 表 DDL + 行级操作（仿 `segments_sql.py`/`graph_sql.py` 房规：db 层只管表，编排归 orchestration）。
- `server/vault/orchestration/supersession.py` — 抽取（frontmatter 解析/归一化/去重/warn）+ 读面共享 helper（链推导/回显/降档/过滤）。一个机制一个模块。
- `tests/test_supersession.py` — 写面（表/抽取/归一化/去重/重建）。
- `tests/test_supersession_readside.py` — 读面（链/回显/降档/过滤/三通道/宇宙第⑥条）。

**修改：**
- `server/vault/db/schema.py` — `init_db` 挂 `init_supersession`；新增 `_ensure_files_invalidated_col`（PRAGMA idiom）。
- `server/vault/db/file_index.py` — `upsert_file` 改 `ON CONFLICT DO UPDATE`（保 invalidated）。
- `server/vault/orchestration/indexer.py` — `ensure_indexed` 两处全量重建批挂 `supersession_rebuild_all`。
- `server/vault/orchestration/file_ops.py:130,192` — `graph_extract_file` 后 sibling `supersession_extract_file`。
- `server/services/trash.py:312`、`server/services/snapshots.py:537` — 同上 sibling（还原路径重抽声明）。
- `server/services/recovery.py` — drill 在 `_rebuild_files_table` 调用点之后挂 `supersession_rebuild_all`。
- `server/agent/tools/search_docs.py` — args 加 `include_superseded`/`include_invalidated`；`_execute` 接共享 helper。
- `server/agent/tools/read_doc.py` — args 加 `include_invalidated`；invalidated 硬过滤 + 取代回显头。
- `server/mcp_server.py` — `search_docs`/`read_doc` 工具签名加参数；`_mcp_search` 接共享 helper；read_doc 体抽成模块级 `_mcp_read`（仿 `_mcp_write`/`_mcp_edit` 房规，可测）。
- `server/vault/db/recall.py` — `v3_exposure_ledger` 宇宙循环加第⑥条（invalidated 除名）。
- `server/prompts/sentinel.md` — 宇宙排除名单补 invalidated；取代候选结案出口一行。
- `GLOSSARY.md` — 新增「取代边」词条（与 related edge/relatedness 并列防混）。

---

### Task 1: Schema — supersession 表 + files.invalidated 列

**Files:**
- Create: `server/vault/db/supersession_sql.py`
- Modify: `server/vault/db/schema.py`（`init_db` 内 `init_graph(conn)` 之后挂 `init_supersession(conn)`；新增 `_ensure_files_invalidated_col`，在 `init_db` 里 `files` 表 CREATE 之后调用）
- Modify: `server/vault/db/file_index.py`（`upsert_file` → `ON CONFLICT DO UPDATE`，保 invalidated）
- Test: `tests/test_supersession.py`（新建）

**Interfaces:**
- Produces: `init_supersession(conn: sqlite3.Connection) -> None`（幂等 DDL）；表 `supersession(source_path TEXT NOT NULL, target_path TEXT NOT NULL, supersession_on TEXT, PRIMARY KEY (source_path, target_path))` + `CREATE INDEX IF NOT EXISTS idx_supersession_target ON supersession(target_path)`；`files.invalidated INTEGER NOT NULL DEFAULT 0`；`upsert_file(conn, path, hash, mtime)` 改 `INSERT INTO files ... ON CONFLICT(path) DO UPDATE SET hash=excluded.hash, mtime=excluded.mtime`——写入列集与旧版全同，唯一差异：不再整行替换（`INSERT OR REPLACE` 删行重插会抹掉 `invalidated`；任何调用方 upsert 后未跟抽取即静默丢标记——防御性收口，现有调用方 apply_change/reseed 均有后续抽取兜底）。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_supersession.py
import sqlite3
import pytest

def test_supersession_table_shape(db_conn):
    cols = {r[1] for r in db_conn.execute("PRAGMA table_info(supersession)")}
    assert cols == {"source_path", "target_path", "supersession_on"}
    db_conn.execute("INSERT INTO supersession VALUES ('a.md', 'b.md', '2026-12-08')")
    with pytest.raises(sqlite3.IntegrityError):          # (source, target) 唯一钉
        db_conn.execute("INSERT INTO supersession VALUES ('a.md', 'b.md', NULL)")
    idx = [r[1] for r in db_conn.execute("PRAGMA index_list(supersession)")]
    assert "idx_supersession_target" in idx

def test_files_invalidated_col_default_zero(db_conn):
    row = db_conn.execute(
        "SELECT invalidated FROM files WHERE path='notes/test.md'").fetchone()
    assert row["invalidated"] == 0

def test_upsert_file_preserves_invalidated(db_conn):
    from server.vault.db.file_index import upsert_file
    upsert_file(db_conn, "notes/test.md", "h1", 1.0)
    db_conn.execute("UPDATE files SET invalidated=1 WHERE path='notes/test.md'")
    upsert_file(db_conn, "notes/test.md", "h2", 2.0)   # 重扫/移动再播种
    row = db_conn.execute(
        "SELECT hash, mtime, invalidated FROM files WHERE path='notes/test.md'").fetchone()
    assert (row["hash"], row["mtime"], row["invalidated"]) == ("h2", 2.0, 1)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_supersession.py -v`
Expected: FAIL（`no such table: supersession`）

- [ ] **Step 3: 实现**

`supersession_sql.py`：模块 docstring 引 spec §3 存储条；`init_supersession` 两条 CREATE（IF NOT EXISTS），DDL 逐字对上 Interfaces 的表形（列名/顺序/PK/target 索引）。`schema.py`：`_ensure_files_invalidated_col` 用 `_ensure_notification_cols` 同款 PRAGMA idiom（缺列才 ALTER，`ALTER TABLE files ADD COLUMN invalidated INTEGER NOT NULL DEFAULT 0`）；`init_db` 挂两处调用。`file_index.py`：`upsert_file` 的 `INSERT OR REPLACE` 改 `INSERT INTO files (path, hash, mtime) VALUES (?, ?, ?) ON CONFLICT(path) DO UPDATE SET hash=excluded.hash, mtime=excluded.mtime`（docstring 同步：保 invalidated）。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_supersession.py -v`
Expected: PASS（3 passed）

- [ ] **Step 5: 提交**

```bash
git add server/vault/db/supersession_sql.py server/vault/db/schema.py server/vault/db/file_index.py tests/test_supersession.py
git commit -m "feat(db): supersession 投影表 + files.invalidated 列（upsert 保全标记）——frontmatter 是法源表是投影（spec 2026-12-04 §3 存储条）"
```

---

### Task 2: 抽取 — frontmatter 声明 → 规范边（含归一化/去重/warn/四调用点接线）

**Files:**
- Create: `server/vault/orchestration/supersession.py`（写面部分）
- Modify: `server/vault/orchestration/file_ops.py:130,192`、`server/services/trash.py:312`、`server/services/snapshots.py:537`（各加 sibling 调用）
- Test: `tests/test_supersession.py`（追加）

**Interfaces:**
- Consumes: `init_supersession` 的表（Task 1）；`link_parser._resolve_wikilink(vault_dir, target) -> str | None`（link_parser.py:40）。
- Produces:
  - `supersession_extract_file(conn: sqlite3.Connection, vault_dir: Path, path: str) -> None` — 单文件幂等抽取（邻域重建算法，见 Step 3）。
  - 内部：`_parse_declarations(content: str) -> list[dict]`（拼法/原始 target/原始日期/invalidated_at）、`_canonicalize(conn, vault_dir, decls, declaring_file) -> list[tuple[str, str, str | None]]`（方向翻转 + 解析 + 日期）、`_merge_and_store(conn, edges)`（去重合并规则）。
  - db 层补充（`supersession_sql.py`）：`edges_touching(conn, path) -> list[Row]`、`delete_edges_touching(conn, paths: set[str]) -> None`、`insert_edge(conn, source, target, supersession_on) -> None`、`successors_of(conn, path) -> list[tuple[str, str | None]]`（(target, 日期)——读面链推导与状态查询用）。

- [ ] **Step 1: 写失败测试**（钉清单逐条；夹具：`vault_dir`/`db_conn`，写文件用 `write_bytes`）

```python
FRONT = "---\nsupersedes: [\"[[{target}]]\"]\nsupersession_on: {date}\n---\n# N\n"

def _w(vault, rel, text): (vault / rel).write_bytes(text.encode("utf-8"))

def test_supersedes_notation_flips_direction(db_conn, vault_dir):
    _w(vault_dir, "old.md", "# O\n")
    _w(vault_dir, "new.md", FRONT.format(target="old.md", date="2026-12-08"))
    supersession_extract_file(db_conn, vault_dir, "new.md")
    rows = db_conn.execute("SELECT source_path, target_path, supersession_on FROM supersession").fetchall()
    assert [(r["source_path"], r["target_path"], r["supersession_on"]) for r in rows] \
        == [("old.md", "new.md", "2026-12-08")]        # 方向翻转钉：新侧声明 → source=旧

def test_superseded_by_notation_keeps_direction(db_conn, vault_dir):
    _w(vault_dir, "old.md", "---\nsuperseded_by: [\"[[new.md]]\"]\nsupersession_on: 2026-12-08\n---\n# O\n")
    _w(vault_dir, "new.md", "# N\n")
    supersession_extract_file(db_conn, vault_dir, "old.md")
    # 断言边 == ("old.md", "new.md", "2026-12-08")——旧侧声明不翻转

def test_missing_date_is_null_with_warn(db_conn, vault_dir, caplog):
    _w(vault_dir, "old.md", "# O\n"); _w(vault_dir, "new.md", "# N\n")
    _w(vault_dir, "new.md", "---\nsupersedes: [\"[[old.md]]\"]\n---\n# N\n")   # 无日期
    with caplog.at_level("WARNING"):
        supersession_extract_file(db_conn, vault_dir, "new.md")
    rows = db_conn.execute("SELECT supersession_on FROM supersession").fetchall()
    assert rows[0]["supersession_on"] is None
    assert any("supersession" in r.message.lower() for r in caplog.records)  # warn 钉

def test_double_declaration_merge_rules(db_conn, vault_dir):
    # 新侧 supersedes(old, 无日期) + 旧侧 superseded_by(new, 2026-12-01) → 一行，取非 NULL，不产生合并 warn
    # 变体：两侧均非 NULL 且不同 → 取较早 + warn；两侧均 NULL → NULL 无 warn
    ...  # 三个变体各一断言（规则逐字照 Global Constraints）

def test_unresolvable_target_warns_and_skips(db_conn, vault_dir, caplog):
    _w(vault_dir, "a.md", "---\nsupersedes: [\"[[ghost.md]]\"]\n---\n# A\n")
    with caplog.at_level("WARNING"):
        supersession_extract_file(db_conn, vault_dir, "a.md")
    assert db_conn.execute("SELECT count(*) FROM supersession").fetchone()[0] == 0
    assert caplog.records  # Review Focus #1

def test_neighbor_declaration_survives_unrelated_edit(db_conn, vault_dir):
    # X 声明 superseded_by: [F] → 边 (X, F)。随后 F 被改写（无声明）并重抽 → 边必须存活。
    ...  # Review Focus #2——邻域重建的承重钉

def test_invalidated_mark_set_and_clear(db_conn, vault_dir):
    _w(vault_dir, "d.md", "---\ninvalidated_at: 2026-12-08\n---\n# D\n")
    supersession_extract_file(db_conn, vault_dir, "d.md")
    assert db_conn.execute("SELECT invalidated FROM files WHERE path='d.md'").fetchone() is None  # files 无行 → UPDATE no-op 不炸
    # upsert 后重抽 → invalidated=1；删字段重抽 → 0（清除钉）

def test_invalidated_wins_over_supersession_with_warn(db_conn, vault_dir, caplog):
    # 两字段共存 → files.invalidated=1 + warn（§2.1 冲突裁决钉）

def test_apply_change_projects_declaration(db_conn, vault_dir):
    # 驱动生产消费路径（conftest.simulate_consumer）：created 事件后边已在表
    _w(vault_dir, "notes/a.md", "# A\n")
    _w(vault_dir, "notes/b.md", FRONT.format(target="notes/a.md", date="2026-12-08"))
    simulate_consumer(db_conn, vault_dir, "notes/b.md", "created")
    assert db_conn.execute("SELECT count(*) FROM supersession WHERE source_path='notes/a.md'").fetchone()[0] == 1
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_supersession.py -v`
Expected: FAIL（`supersession_extract_file` 未定义）

- [ ] **Step 3: 实现**

`supersession_extract_file` 算法（**邻域重建 = 声明种子 + 触边传递闭包 + 限定删除面**；表无 declared_by 列——此即增量正确性的正确形态。**措辞修订 2026-12-08**：原「唯一解」单跳形态被评审复现证伪（C1：≥2 跳链的远端边声明文件在单跳邻域外，删后永不重建、零 warn；fix round 1 落定传递闭包 + `delete_edges_within` 限定删除面，commit 2c56150，复审 ADDRESSED）：

1. 种子：解析 path 当前 frontmatter（首部 `---`…`---` 块 `yaml.safe_load`；无块 → 无声明；解析炸 → warn + 视为无声明）→ `_canonicalize` 出可解析的声明目标。
2. 闭包：`P = {path} ∪ 声明目标`，沿触边做传递闭包至不动点（P 每成员查一次 `edges_touching`，新端点回炉 frontier；每成员恰入队一次，无死循环）。
3. `live = {g ∈ P | 在盘}`；`delete_edges_within(conn, live)`——**只删双端点都在盘**的边；含死端点的边一律留表（D18「边留表」，读面死端点过滤兜底）。
4. 对 P 中在盘文件逐个重解析声明 → `_canonicalize`（拼法翻转/`_resolve_wikilink` 解析，None → warn+skip；日期 `supersession_on` 解析，非法/缺失 → NULL+warn；`[[x|alias]]` 剥 alias；单值字符串包成列表；非 wikilink 形态标量 → warn+skip）→ 按 (source,target) 分组 `_merge_and_store`（合并规则逐字照 Global Constraints；日期冲突 warn 一次）。闭包保证**删除集 ⊆ 重建集**：被删边的声明方必为边端点且在盘 → 必入 P → 必被重解析（承重论证，复审已核）。
5. `invalidated_at` 存在 → `UPDATE files SET invalidated=1 WHERE path=?`，否则 `=0`（files 无行 → no-op，不建占位行——hash='' 行会污染同步面）。
6. `invalidated_at` 与取代字段共存 → 标记照落 + warn（§2.1）。

接线：四处 `graph_extract_file` 调用点后各加一行 `supersession_extract_file(conn, vault_dir, <同参>)`（file_ops.py 两处在 `index_write` 临界区内，同锁域）；删除路径**不清** supersession 边（D18 死端点先例，读面处理）。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_supersession.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add server/vault/db/supersession_sql.py server/vault/orchestration/supersession.py server/vault/orchestration/file_ops.py server/services/trash.py server/services/snapshots.py tests/test_supersession.py
git commit -m "feat(index): 取代声明抽取——两拼法归一（方向翻转）·(source,target) 去重合并·缺日期 NULL·解析失败 warn（邻域重建保跨侧声明；spec 2026-12-04 §3）"
```

---

### Task 3: 重建批 — ensure_indexed + 恢复演练同批

**Files:**
- Modify: `server/vault/orchestration/supersession.py`（加 `supersession_rebuild_all`）、`server/vault/orchestration/indexer.py`（`ensure_indexed` 两处 `rebuild_segments_all` 调用后）、`server/services/recovery.py`（drill 的 `_rebuild_files_table(conn, vault_dir)` 调用点之后）
- Test: `tests/test_supersession.py`（追加）

**Interfaces:**
- Consumes: `supersession_extract_file`（Task 2）。
- Produces: `supersession_rebuild_all(conn: sqlite3.Connection, vault_dir: Path) -> int`（全量遍历 `_iter_vault_md` 逐文件抽取，返回边数；幂等）。

- [ ] **Step 1: 写失败测试**

```python
def test_rebuild_all_restores_edges_and_marks(db_conn, vault_dir):
    # 写两个声明文件 + 一个 invalidated 文件 → 抽好 → 清表 + 清标记（模拟冷损）
    # → supersession_rebuild_all → 边与 files.invalidated 全部复原（同批纪律钉）

def test_rebuild_after_reseed_restores_marks(db_conn, vault_dir):
    # Review Focus #3 顺序钉：files 行先于抽取存在时（重播种后），标记落上行；
    # 顺序颠倒（抽取在前）标记丢失——契约 = drill 里 rebuild 必须在 _rebuild_files_table 之后
```

- [ ] **Step 2: 跑测试确认失败** → Run: `python -m pytest tests/test_supersession.py -v`（FAIL：`supersession_rebuild_all` 未定义）

- [ ] **Step 3: 实现**

`supersession_rebuild_all`：`_clear_wikilink_cache()` + `_iter_vault_md` 遍历 + 逐文件 `supersession_extract_file`（仿 `graph_rebuild_all` 形态，indexer.py:267 一带）。接线：`ensure_indexed` 首跑分支（`graph_rebuild_all` 后）与 tokenizer-version 重建分支（`rebuild_segments_all` 后）各挂一次；recovery drill 在 `_rebuild_files_table` 调用后挂一次（**顺序承重**：invalidated 标记要落在已播种的 files 行上）。

- [ ] **Step 4: 跑测试确认通过 + 既有恢复/索引测试不回归**

Run: `python -m pytest tests/test_supersession.py tests/test_recovery*.py tests/test_aliases_index_exclusion.py -v`
Expected: PASS（recovery 测试文件名以 glob 实判为准）

- [ ] **Step 5: 提交**

```bash
git add server/vault/orchestration/supersession.py server/vault/orchestration/indexer.py server/services/recovery.py tests/test_supersession.py
git commit -m "feat(index): supersession 纳入全量重建批——ensure_indexed 两分支 + 恢复演练 files 重播种后同批重建（spec §3 重建面纪律）"
```

---

### Task 4: 读面共享 helper — 链推导/回显/降档/过滤

**Files:**
- Modify: `server/vault/orchestration/supersession.py`（读面部分）
- Test: `tests/test_supersession_readside.py`（新建）

**Interfaces:**
- Consumes: `supersession_sql` 行操作（Task 1/2）；`files.invalidated`（Task 1）。
- Produces（**三通道唯一 import 源，禁止各写一份**）：
  - `PathState`（dataclass）：`superseded: bool`、`successors: list[tuple[str, str | None]]`（(继承人, 日期)）、`invalidated: bool`。
  - `supersession_states(conn, vault_dir, paths: list[str]) -> dict[str, PathState]` — 批量（search/曝光账用；files 无行 → invalidated 按 False，fail-open 注记在 docstring）。
  - `invalidated_on_disk(vault_dir, path) -> bool` — 单路径盘上前线 fallback（read_doc/MCP read 用：files 无行时重读 frontmatter `invalidated_at`）。
  - `resolve_chain(conn, vault_dir, path) -> dict` — 从 path 顺边行走：`{"status": "ok"|"cycle"|"depth_cap", "display": str, "current": list[str]}`；环检测（visited 集）、深度上限 10、三闭合（终点 invalidated → display 以 spec §3 逐字「无现行权威（末端已失效）」收【2026-12-08 裁定：原 Interfaces 行破折号变体与 Global Constraints「照抄 spec」自相矛盾，spec 为 binding authority】；端点盘上不存在 → 该端点标「后继已删除」；分叉 → 每分支全路径以「 ｜ 」连接，**分支次序重读法源 frontmatter 书写序**（单文件 `superseded_by` 列表序；跨文档分叉无法源序 → path 升序，确定性兜底）。
  - `echo_line(state) -> str` — 单继承：`已被 X 取代（日期）`（日期 NULL → `日期未知`）；多继承：`已被 X（日期）、Y（日期）取代`。
  - `demote_results(results: list[dict], states) -> list[dict]` — 稳定分区：被取代者沉底，组内保持 score 原序（derived never outrank 先例的取代版；relatedness_rank.py:135 同哲学）。
  - `filter_invalidated(results: list[dict], states, include: bool) -> list[dict]` — include=False 剔除 invalidated 结果（**过滤后为空由调用方走 no-match 文案**）。

- [ ] **Step 1: 写失败测试**

```python
def test_chain_linear_marks_current(...)        # "a.md → b.md → c.md（现行）"
def test_branch_order_from_frontmatter_not_rowid(db_conn, vault_dir):
    # 旧文档 superseded_by: [z.md, y.md]（表插入序 y 先 z 后）→ display 分支序 = z ｜ y（法源序钉）
def test_chain_endpoint_invalidated(...)        # 「（无现行权威——末端已失效）」
def test_chain_endpoint_deleted(...)            # 「（后继已删除）」
def test_chain_cycle(...)                       # "取代链成环（声明错误）"
def test_chain_depth_cap(...)                   # 11 节点链 → depth_cap，截断标记
def test_echo_line_date_unknown(...)            # "已被 X 取代（日期未知）"
def test_demote_results_stable(...)             # 组内 score 序不变，superseded 沉底
```

- [ ] **Step 2: 跑测试确认失败** → Run: `python -m pytest tests/test_supersession_readside.py -v`

- [ ] **Step 3: 实现**（按 Interfaces 签名；display 字符串逐字照 Global Constraints 与 spec §3/§5）

- [ ] **Step 4: 跑测试确认通过** → Run 同上，Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add server/vault/orchestration/supersession.py tests/test_supersession_readside.py
git commit -m "feat(index): 取代读面共享 helper——链推导（三闭合/环/深度10）·回显措辞·稳定降档·invalidated 过滤（spec §3 链读时派生 / §5 消费面）"
```

---

### Task 5: search_docs 接线（agent 面）

**Files:**
- Modify: `server/agent/tools/search_docs.py`
- Test: `tests/test_supersession_readside.py`（追加）

**Interfaces:**
- Consumes: `supersession_states`/`demote_results`/`filter_invalidated`（Task 4）。
- Produces: `SearchDocsArgs` 新字段 `include_superseded: bool = Field(default=True, ...)`、`include_invalidated: bool = Field(default=False, ...)`（docstring 进工具 schema 描述）。

- [ ] **Step 1: 写失败测试**（夹具：`index_segments` 建 FTS + `supersession_extract_file` 建边，`ToolContext(vault_dir=..., db_conn=db_conn)` 直调 `SearchDocsTool().call(...)`，仿 test_agent_sync_ledger.py:61 形态）

```python
def test_search_demotes_superseded_and_echoes(...)   # 被取代结果沉底 + <supersession> 子元素在 <result> 首子
def test_search_include_superseded_false_filters(...)
def test_search_excludes_invalidated_unless_flag(...)
def test_search_all_filtered_returns_no_match(...)    # 过滤后全空 → search_no_match 文案
def test_invalidated_filter_shrinks_not_refills(...)  # Review Focus #5：top_k=3 取回 3 条剔 1 → 结果 2 条，不补采
def test_search_meta_paths_follow_final_order(...)    # ctx.last_meta["paths"] = 最终呈现序
```

- [ ] **Step 2: 跑测试确认失败** → Run: `python -m pytest tests/test_supersession_readside.py -v`

- [ ] **Step 3: 实现**——`_execute` 顺序钉：`rag_search`（含爬梯，**不动**）→ `_log_recall`（记原始搜索结果，**不动**——遥测记搜索行为，呈现层降档不回头改账）→ `supersession_states` 批量 → `filter_invalidated`（include=False 时）→ `include_superseded=False` 时剔除被取代 → 空则 `search_no_match`（空检查在两过滤之后——杜绝剔除清空后仍发 `<results count="0">` 的退化形态，终审裁定字面序严格超集）→ `demote_results` → XML 装配：被取代结果的 `<result>` 首子元素 `<supersession>已被 X 取代（日期）｜链：{display}</supersession>`（html.escape 同既有形态）；`ctx.last_meta["paths"]` 用最终序。

- [ ] **Step 4: 跑测试确认通过 + 既有搜索测试不回归**

Run: `python -m pytest tests/test_supersession_readside.py tests/test_recall_full.py tests/test_search_tag_badges.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add server/agent/tools/search_docs.py tests/test_supersession_readside.py
git commit -m "feat(agent): search_docs 取代消费——降档不剔除·链回显·invalidated 硬过滤·两参数（spec §5；红线 4 工具层正解）"
```

---

### Task 6: read_doc 接线（agent 面）

**Files:**
- Modify: `server/agent/tools/read_doc.py`
- Test: `tests/test_supersession_readside.py`（追加）

**Interfaces:**
- Consumes: `PathState`/`invalidated_on_disk`/`echo_line`/`resolve_chain`（Task 4）。
- Produces: `ReadDocArgs` 新字段 `include_invalidated: bool = Field(default=False, ...)`。

- [ ] **Step 1: 写失败测试**

```python
def test_read_doc_superseded_notice_exact(...)   # File 头行后插 "[已被 X 取代（日期）] 链：{display}"，content 照旧
def test_read_doc_clean_doc_no_notice(...)
def test_read_doc_invalidated_error_exact(...)   # 默认排除："Error: document marked invalidated — excluded by default on the agent surface. Pass include_invalidated=true to read it explicitly."
def test_read_doc_invalidated_with_flag_reads_with_notice(...)  # "[已标记失效（invalidated_at）]" 头行 + content
def test_read_doc_files_row_absent_disk_fallback(...)  # files 无行但盘上 invalidated_at → 仍排除（前线 fallback 钉）
```

- [ ] **Step 2: 跑测试确认失败** → Run: `python -m pytest tests/test_supersession_readside.py -v`

- [ ] **Step 3: 实现**——`_execute` 在文件存在性检查后：`invalidated` 判定（files 行优先，无行 → `invalidated_on_disk` fallback）→ 默认排除（错误文案逐字照测试）；取代回显行插在 `File: ...` 头行之后、`<content>` 之前（full/截断两分支同插）；`ctx.last_meta` 不动（paths 语义不变）。

- [ ] **Step 4: 跑测试确认通过** → Run: `python -m pytest tests/test_supersession_readside.py tests/test_agent.py -q` → PASS

- [ ] **Step 5: 提交**

```bash
git add server/agent/tools/read_doc.py tests/test_supersession_readside.py
git commit -m "feat(agent): read_doc 取代回显 + invalidated 硬过滤（默认排除/include_invalidated 显式；spec §5）"
```

---

### Task 7: MCP 同源

**Files:**
- Modify: `server/mcp_server.py`（`_mcp_search` 接 helper；read_doc 体抽成模块级 `_mcp_read(vault_dir, path, include_invalidated=False)`，仿 `_mcp_write`/`_mcp_edit` 房规，可测；两处工具签名加参数）
- Test: `tests/test_supersession_readside.py`（追加）

**Interfaces:**
- Consumes: Task 4 全部 helper。
- Produces: `_mcp_search(..., include_superseded=True, include_invalidated=False)`、`_mcp_read(vault_dir, path, include_invalidated=False)`（均模块级可直测）。conn 来源：`server.vault.db.conn.get_index_conn()` 模块句柄（与 `_mcp_log_recall` 同纪律——main() 已注册 stdio 进程自己的 conn；句柄 None → 取代逻辑 no-op，fail-open，测试经 `db_handle.init(db_conn, None)` 注册）。

- [ ] **Step 1: 写失败测试**

```python
def test_mcp_search_same_demotion_and_echo(...)    # 与 agent 面同输入 → 同降档序 + 同 <supersession> 子元素
def test_mcp_search_invalidated_excluded(...)
def test_mcp_read_invalidated_excluded_and_flag_reads(...)
def test_mcp_read_superseded_notice(...)
```

- [ ] **Step 2: 跑测试确认失败** → Run: `python -m pytest tests/test_supersession_readside.py -v`

- [ ] **Step 3: 实现**——`_mcp_search`：`_mcp_log_recall` 后接与 Task 5 完全相同的 filter/demote/echo 序列（import 同一 helper——同源钉）；`@mcp.tool()` 的 `search_docs` 签名加两参数透传；read_doc 抽 `_mcp_read`（invalidated 判定含盘上 fallback、错误文案与 Task 6 逐字一致、取代回显行同构），闭包调用它。MCP 工具 docstring 同步参数语义（schema 面）。

- [ ] **Step 4: 跑测试确认通过 + MCP 既有测试不回归**

Run: `python -m pytest tests/test_supersession_readside.py -q -k mcp; python -m pytest tests/ -q -k "mcp" 2>&1 | tail -3`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add server/mcp_server.py tests/test_supersession_readside.py
git commit -m "feat(mcp): 取代消费同源——search/read 两面共用读面 helper（spec §5「MCP 同源生效」；禁止通道各写一份）"
```

---

### Task 8: 曝光账宇宙过滤器第⑥条

**Files:**
- Modify: `server/vault/db/recall.py`（`v3_exposure_ledger`，:631）
- Test: `tests/test_supersession_readside.py`（追加）

**Interfaces:**
- Consumes: `files.invalidated`（Task 1）。
- Produces: 宇宙循环第⑥条——invalidated 文档除名（`universe_total`/`rows`/`never_total`/`dirs` 全口径同步消失）。取代文档**不**除名（正常计账钉）。

- [ ] **Step 1: 写失败测试**

```python
def test_universe_excludes_invalidated(db_conn, vault_dir):
    # 老 mtime + invalidated=1 的文件 → 不在 rows；universe_total 不含它
def test_universe_superseded_doc_still_counted(db_conn, vault_dir):
    # 有取代边但无 invalidated_at → 宇宙内正常计账（§5 不对称钉）
```
（夹具注意：`entities_exempt_paths` 对无 `index/entities.md` 的 vault 须安全——现行为即空集，直接可用；mtime 用老值避开窗内过滤。）

- [ ] **Step 2: 跑测试确认失败** → Run: `python -m pytest tests/test_supersession_readside.py -v -k universe`

- [ ] **Step 3: 实现**——`SELECT path, mtime FROM files` → `SELECT path, mtime, invalidated FROM files`；五条过滤后增第六条 `if r["invalidated"]: continue`；docstring 宇宙定义补第⑥条（独立法源=本 spec，符合 v3「穷举于此」过滤器纪律——措辞照 spec §5）。

- [ ] **Step 4: 跑测试确认通过 + recall 既有测试不回归**

Run: `python -m pytest tests/test_supersession_readside.py tests/test_recall_full.py -q`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add server/vault/db/recall.py tests/test_supersession_readside.py
git commit -m "feat(recall): 曝光账宇宙第⑥条——invalidated 除名（防「h 活着 od 永冻」怪形态污染判冷；取代文档正常计账不动，spec §5）"
```

---

### Task 9: 哨兵提示词 + GLOSSARY 词条

**Files:**
- Modify: `server/prompts/sentinel.md`（:20 宇宙排除名单补「失效文档（invalidated）」；分桶判断节新增取代候选出口条目）
- Modify: `GLOSSARY.md`（「取代边」词条，紧邻 related edge/relatedness 词条）
- Test: `tests/test_supersession_readside.py`（追加静态钉）

**Interfaces:** 无代码接口（文档交付物，spec §8「文档交付物」行的 Plan 1 份额）。

- [ ] **Step 1: 写失败静态钉**

```python
def test_sentinel_prompt_supersession_exit_and_invalidated_universe():
    text = Path("server/prompts/sentinel.md").read_text(encoding="utf-8")
    assert "invalidated" in text                      # 宇宙排除名单
    assert "取代候选" in text and "frontmatter" in text  # 结案出口

def test_glossary_supersession_edge_entry():
    text = Path("GLOSSARY.md").read_text(encoding="utf-8")
    assert "**取代边**" in text
```

- [ ] **Step 2: 跑测试确认失败** → Run: `python -m pytest tests/test_supersession_readside.py -v -k "sentinel or glossary"`

- [ ] **Step 3: 实现**——sentinel.md 两处：① :20 行排除名单追加 invalidated（与机器区/隐私/窗内编辑/entities 锚并列）；② 新增一条：取代候选出口——审读发现「新到 vs 存量现行」高重叠对时在报告列取代候选（旧路径 → 新路径 + 证据）；结案 = 人裁决后由 agent 补一行 frontmatter（`supersedes:`/`superseded_by:` + `supersession_on:`，可缺省 → NULL）——**哨兵自身不写**（判断人出、键机器敲，同「口述落笔」先例）。GLOSSARY「取代边」词条：frontmatter 取代声明 → index.db `supersession` 表边（source=被取代方，target=继承人，`supersession_on` 可空）；法源在 frontmatter、表是投影；与 related edge（用户 frontmatter 图谱层）、relatedness（机器建议 DB 层）三物并列防混；`_Avoid_`: 取代链（claim 级仍封）、supersession chain。

- [ ] **Step 4: 跑测试确认通过** → Run 同 Step 2，Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add server/prompts/sentinel.md GLOSSARY.md tests/test_supersession_readside.py
git commit -m "docs: 哨兵取代候选出口 + 宇宙 invalidated 语义；GLOSSARY「取代边」词条（三物并列防混；spec §4 闸③/§8 交付物行）"
```

---

### Task 10: web 端 frontmatter wikilink 渲染修复（搭车，既有 bug）

**背景**（规划期实锤，非本计划引入）：vault 5 篇真实文档（frontmatter `superseded_by: "[[X]]"` 注记形态）的元数据卡把 wikilink 渲染成 tag 胶囊——标量 `[[X]]` 被 `frontmatterValueHtml`（markdown.js:452）的 flow-list 启发式（`startsWith('[') && endsWith(']')`）误判为列表，剥外层括号 → 胶囊 `[X]`（括号减半 + 胶囊化）；`["[[X]]"]` 列表形态 → 胶囊 `[[X]]`。根因：`renderMarkdown` 把 frontmatter 拆进元数据卡，**正文专属的 `wikilinkToMd` 预处理碰不到它**。取代声明（`supersedes:`/`superseded_by:` + `supersession_on:`）的 frontmatter 形态依赖 wikilink 正确渲染，搭车修掉。

**Files:**
- Modify: `server/templates/js/utils/markdown.js` — `frontmatterValueHtml`(:452)、`fmSubsHtml`(:508)、`fmCellHtml`(:520)、`buildFrontmatterCard`(:537)、`renderMarkdown`(:563)
- Test: `tests/test_web_render_pins.py`（新建，静态钉；房规有静态 JS 钉先例）+ 浏览器前后实测

**Interfaces:**
- Consumes: `wikilinkToMd`（vaultLinks.js:189，export）；正文 `#vaultlink::` href 形态与点击委托（href 同形 → 点击行为自动生效，**不加新 handler**）；vendor `marked.parseInline` + `DOMPurify.sanitize`（ADD_ATTR 与正文同款）。
- Produces: `frontmatterValueHtml(value, linkCtx)` 新签名；路由规则见 Step 3。

- [ ] **Step 1: 写失败静态钉**

```python
# tests/test_web_render_pins.py
from pathlib import Path
SRC = Path("server/templates/js/utils/markdown.js").read_text(encoding="utf-8")

def test_fm_value_html_signature_threaded():
    assert "function frontmatterValueHtml(value, linkCtx)" in SRC
    assert "buildFrontmatterCard(entries, linkCtx)" in SRC   # 线程化签名钉

def test_wikilink_routing_precedes_flow_list():
    # frontmatterValueHtml 函数体内 [[ 路由分支必须先于 startsWith('[') 胶囊分支
    fn = SRC[SRC.index("function frontmatterValueHtml"):]
    fn = fn[:fn.index("\nfunction ", 10)]
    assert fn.index("[[") < fn.index("startsWith('['")
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_web_render_pins.py -v`
Expected: FAIL（签名未线程化）

- [ ] **Step 3: 实现**——路由规则（逐字）：

`frontmatterValueHtml(value, linkCtx)`：
- value 含 `[[`：
  - **有 linkCtx**：flow-list 形态先按既有逻辑拆项；逐项路由——含 wikilink 的项 → `wikilinkToMd(item)` → `marked.parseInline` → `DOMPurify.sanitize`（ADD_ATTR 与正文同款）→ 链接 HTML；纯文本项 → `escapeHtml`。**列表内任一 wikilink → 整格走链接/文本路由，不出胶囊**（混合列表不混排）。
  - **无 linkCtx**：`escapeHtml(value)` 原样——不产生伪链接也不出胶囊（与正文「缺上下文时 [[...]] 保留原样」同纪律）。
- value 无 `[[`：**现行行为不动**——flow-list → 胶囊（`tags: [a, b]` 等纯列表保持设计稿样例 B），其余转义文本。

`fmSubsHtml(e, linkCtx)`：子项含 `[[` → 同路由（有 ctx → 链接；无 → 纯文本）。线程化链：`renderMarkdown` → `buildFrontmatterCard(entries, linkCtx)` → `fmCellHtml(e, linkCtx)` → `frontmatterValueHtml`/`fmSubsHtml`。折叠摘要行（`frontmatterSummary`）保持原文本——摘要行惯例就是原始文本，不动。

- [ ] **Step 4: 验证**

Run: `python -m pytest tests/test_web_render_pins.py -v` → PASS

浏览器前后实测（本地 9888 已起服务）：打开 `1-项目/md-repo/specs/2026-10-07-edges-based-ref-update-design.md` 等 5 篇真实文档，展开元数据卡 → `SUPERSEDED_BY` 渲染为可点链接（非胶囊），点击跳转目标文档；`tags: [...]` 胶囊不受影响；AI 面板（无 linkCtx）侧 wikilink 保留原样。**用户视觉确认后才可提交（AGENTS.md UI 规则 3）。**

- [ ] **Step 5: 提交**

```bash
git add server/templates/js/utils/markdown.js tests/test_web_render_pins.py
git commit -m "fix(web): frontmatter wikilink 不再被 flow-list 启发式吞成 [X] 胶囊——含 [[ 的值路由到正文同款 vault link（无 linkCtx 保留原样）；fmCell/fmSubs 线程化 linkCtx"
```

---

### Task 11: §9 存量迁移（人工闸门操作任务，无代码）

> **状态：deferred（2026-12-08 用户裁决）**——迁移工作未过人审，用户决定「让 md-repo 自己去做」（哨兵→裁决→落行工作流）；本计划不在 Task 11 收口。归档戳合并 bug 修复（655ea2d）闭环后，安全落标签前提齐备。

**Files:** 无代码改动；vault 侧文件（**逐条用户确认后动手**——vault 写入纪律 + 裁决③时效判断人工专属）。

**Interfaces:** Consumes: 已落地的抽取面（Task 2/3）——迁移落完 frontmatter 即自动投影。

- [ ] **Step 1: §9-1 八篇「已被 [[X]] 取代」注记 → frontmatter**

vault 检索 `已被 [[` 注记，逐篇列给用户确认；确认篇目旧文档侧落 `superseded_by: ["[[新]]"]` + `supersession_on:`（注记无日期 → 填 NULL，**不造日期**，用户愿补则补）。镜像区文件改**仓库侧**（vault 副本 ≤1 周期蒸发，R19）。

- [ ] **Step 2: §9-2 哨兵六轮结转候选逐条结案**

候选清单（ollama 副本、安全扫描教程副本、UI-RESEARCH 被取代件）逐条给用户裁决 → 结案动作 = 补一行 frontmatter（同 Step 1 形态）。

- [ ] **Step 3: §9-3 `reversible-automation-design` v1/v2.1 并存对首批拍板**

用户拍板 → v1 补 `superseded_by:`（法源 `1-项目/md-repo/specs/` 与仓库侧同名文件按镜像区纪律改仓库侧）。

- [ ] **Step 4: §9-5 R4 需求交接件注记**

vault 交接件（`1-项目/知识第二层/需求交接-*.md` §4，先检索定位）加一行：「文档级取代已由 `docs/superpowers/specs/2026-12-04-doc-supersession-lifecycle-design.md` 解禁（2026-12-08 批准）；claim 级取代链仍封」。

- [ ] **Step 5: 投影验证**

```bash
# 迁移后全量重抽，查边表与预期一致；invalidated 标记抽查
python - <<'EOF'
# 以生产 conn 跑 supersession_rebuild_all 后：
#   SELECT source_path, target_path, supersession_on FROM supersession ORDER BY source_path;
# 逐条对人审确认过的清单。
EOF
```
Expected: 边表行数 = 确认过的声明数；NULL 日期行 = 无日期注记数。

- [ ] **Step 6: 提交（仅仓库侧改动；vault 侧不入 git）**

```bash
git add -A   # 镜像区仓库侧文件（如有）
git commit -m "docs(migration): §9-1/2/3/5 存量取代声明迁移落地（人审逐条确认；无日期注记 NULL 不造）"
```

---

## 收尾验证（全计划完成后）

```bash
python -m pytest tests/ -q          # 全量绿（既有钉零回归）
```

- Plan 2（勘误接线）与 Plan 3（web 面）在本计划之后立项；errata_index/内联注入/grounded/生产线/move 钩子/§9-4 归 Plan 2，徽标/过滤开关/errata 端点/折叠面板归 Plan 3。