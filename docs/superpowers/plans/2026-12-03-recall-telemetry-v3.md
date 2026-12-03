# 召回遥测 v3（原始统计按维度零判断）实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按 spec 把 recall_stats 读面重构为「原始统计、按维度、零判断」三块表 + 曝光账（兼任冷候选视图），点目录统一排除，退役比率/阈值/箭头信号，readback 撤 ungrounded 注入段。

**Architecture:** db 层新增三个 v3 聚合 sink（窗口计数 / 失败查询聚组含成功行轨迹 / 曝光账含宇宙过滤与目录 rollup）；工具层纯渲染；`is_hidden_content()` 一处改段级点前缀规则五站位自动受益；人面 UI（端点、监控页）与唤醒面冻结。

**Tech Stack:** Python 3.12 / FastAPI / SQLite（stdlib sqlite3）/ pytest；工具输出为纯文本喂 LLM。

**Spec:** `docs/superpowers/specs/2026-12-03-recall-telemetry-v3-raw-dimensions.md`（执行者与评审者同读；spec §4 表形、§4.2 退役清单、§8 验收是最终裁判）

## Global Constraints

- 仅 stdlib（sqlite3 直连，无 ORM）；不新增依赖。
- v3 工具输出：无比率符号（`%`）、无解读箭头（`→ 疑似…` 类；轨迹分隔符 `→` 豁免）、无阈值措辞；每列表块段头含「共 N，列 M」或 `(+K more)` 规模事实。
- defs 行中文口径注记随行（spec §4 示例为文案基准）。
- 记账面四账本（recall_queries/recall_log/recall_clicks/recall_feedback）零改动；唤醒面（scan_recall_arming 及其谓词）零改动；`/api/recall/stats`、`/api/memory/status`、`doc_traffic`、`window_metrics` 之外的人面消费链零改动。
- 「判断出域」法则只管辖喂 LLM 的面；人面 UI 的加权/比率不删。
- 测试夹具写文件用 `write_bytes`（Windows 哈希纪律）。
- 每任务一 commit；全量套件保持绿再进下一任务。

## Review Focus

（spec 隐含但单任务测试未必覆盖、最可能咬人的面——每条在归属任务里加钉）

- **never 墙**：遥测龄 < 库龄时曝光账头部几乎全是 never 行——期望行为 = never 置顶、never 间 mtime 升序、段头印 never 总数（Task 3 宇宙测试 + Task 4 渲染测试）。
- **轨迹含成功行**：「失败若干次后爬梯成功」的 query，轨迹必须以 `(中)` 结尾——缺成功行则「爬梯才中」永远不可见（Task 2）。
- **entities.md 无 wikilink**：豁免解析按 `- source:` / `- 来源笔记:` 字段行提取路径；只解析 `[[...]]` 的实现豁免了个寂寞（Task 3）。
- **隐私目录在曝光账宇宙中被剔除**（红线 5：隔离三点齐全）（Task 3）。
- **冻结面回归**：`/api/recall/stats`、`/api/memory/status` 输出形态与 `last_meta.exposed` 契约在工具换血后逐字节不变（Task 4）。
- **readback 双段**：propose 角色上下文不再含 ungrounded 段，co_click 段原样在场（Task 5）。
- **写面不受点目录规则牵连**：`safe_rel_path` 的 `.trash`/`.sync` 拒绝逻辑与行为不变（Task 1）。

---

### Task 1: 点目录段级统一排除

**Files:**
- Modify: `server/vault/fs/vault_ops.py`（`is_hidden_content` 实现；删 `HIDDEN_CONTENT_DIRS` 常量）
- Modify: `tests/test_reports_visibility.py:57`（存量钉改写）+ 新钉
- Modify: 五站位文件中提及 `HIDDEN_CONTENT_DIRS` 的 docstring/注释（`list_files.py:15`、`console.py:222`、`file_ops.py:37`、`search.py`、`file_ops` 的 `_iter_vault_md` 侧）——仅措辞随规则更新，逻辑零动

**Interfaces:**
- Consumes: 无
- Produces: `is_hidden_content(parts: Sequence[str]) -> bool`（签名不变；语义改为「任一段以 `.` 开头即 True」）

- [ ] **Step 1: 改写失败测试**（`tests/test_reports_visibility.py`）

```python
def test_dot_segment_rule_any_depth_and_new_dirs():
    # 段级点前缀：任意深度的任意点目录隐藏；名单制废止
    assert is_hidden_content((".obsidian", "plugins", "x.md"))
    assert is_hidden_content(("notes", ".secrets", "a.md"))
    assert is_hidden_content((".reports", "sentinel", "s.md"))
    assert not is_hidden_content(("notes", "a.md"))
    assert not is_hidden_content(("index", "entities.md"))  # index/ 归独立规则

def test_hidden_content_dirs_constant_retired():
    import server.vault.fs.vault_ops as vo
    assert not hasattr(vo, "HIDDEN_CONTENT_DIRS")
```

原 `:57` 钉（`HIDDEN_CONTENT_DIRS == frozenset({".reports"})`）删除。

- [ ] **Step 2: 跑测试确认失败**（`pytest tests/test_reports_visibility.py -q`，预期 ImportError/AttributeError）
- [ ] **Step 3: 实现**——`is_hidden_content` 体改为 `any(p.startswith(".") for p in parts)`；删常量与其注释块；五站位 docstring 措辞改为「段级点前缀规则」。`EXCLUDED_INDEX_DIRS` 与 `safe_rel_path` 一字不动。
- [ ] **Step 4: 全量跑**（`pytest tests/ -q`）——五站位行为钉应原样绿（`.reports` 行为不变）；预期新增两钉绿。
- [ ] **Step 5: 写面回归确认**——`grep -rn "safe_rel_path" server/vault/fs/vault_ops.py` 无改动；跑 `pytest tests/test_vault_ops*.py tests/test_safe_rel*.py -q`（按实际文件名）确认写面钉绿。
- [ ] **Step 6: Commit** `refactor(visibility): 点目录段级统一排除——is_hidden_content 段级点前缀规则，HIDDEN_CONTENT_DIRS 名单制废止`

### Task 2: db sink——窗口计数 + 失败查询聚组（轨迹含成功行）

**Files:**
- Modify: `server/vault/db/recall.py`（新增两函数；`window_metrics` 暂留待 Task 4 判死）
- Test: `tests/test_recall_full.py`（新增 db 层测试小节）

**Interfaces:**
- Consumes: 表 `recall_queries(ts, source, traffic, query, recall, hits)`
- Produces:
  - `v3_window_counts(conn, since: float, until: float) -> dict[str, dict[str, int]]`——`{source: {"q": 查询数, "f": 零命中数}}`
  - `v3_failed_groups(conn, since: float, until: float, limit: int) -> dict`——`{"total": 组数, "groups": [{"query": str, "fails": int, "sources": dict[str,int], "trajectory": list[tuple[str,int,bool]], "last_fail_ts": float}]}`；`trajectory` = 同归一化 query 窗内**全部执行行**（含成功行）按 ts 升序、连续同 (tier, hit) 折叠为 `(tier, count, hit)`；groups 按 `fails` 降序、并列 `last_fail_ts` 降序，取 `limit` 组；`total` 为全组数

- [ ] **Step 1: 失败测试**（种 `recall_queries` 行）

```python
def test_v3_failed_groups_trajectory_includes_success(db_conn):
    # "部署记录"：strict 失败×2 → fuzzy 成功×1 → strict 失败×1
    # 期望 trajectory == [("strict",2,False),("fuzzy",1,True),("strict",1,False)]
    # fails == 3（只数零命中行），last_fail_ts = 最后一条零命中行 ts
    ...

def test_v3_failed_groups_total_and_order(db_conn):
    # 种 3 组（fails 4/2/2，并列组 ts 新者在前），limit=2
    # 期望 total == 3 且 groups 前二为 fails=4 组与 ts 较新的 fails=2 组

def test_v3_window_counts_by_source(db_conn):
    # web 4 行（2 零命中）+ agent 2 行（0 零命中）
    # 期望 == {"web": {"q": 4, "f": 2}, "agent": {"q": 2, "f": 0}}
```

- [ ] **Step 2: 跑确认失败**
- [ ] **Step 3: 实现**——两函数放 `recall.py` 新节「v3 read-face sinks」。`v3_failed_groups`：先取窗内零命中行聚组（query 归一化 = strip().lower()，同现行 fail_by_query 口径），再对入选组按归一化 query 取窗内全部行（含 hits>0）构轨迹；轨迹折叠在 Python 侧做。
- [ ] **Step 4: 跑绿** → **Step 5: Commit** `feat(recall-db): v3 sink——窗口按源计数 + 失败查询聚组（轨迹含成功行、连续段折叠）`

### Task 3: db sink——曝光账（宇宙过滤 + never 排序 + 目录 rollup）与 entities 豁免解析

**Files:**
- Modify: `server/vault/db/recall.py`（新增 `v3_exposure_ledger`）
- Modify: `server/vault/fs/vault_ops.py`（新增 `entities_exempt_paths(vault_dir: Path) -> set[str]`）
- Test: `tests/test_recall_full.py`（或新建 `tests/test_recall_v3_ledger.py`，自选其一）

**Interfaces:**
- Consumes: `files(path, hash, mtime)`、`recall_log`、`recall_clicks`、`is_hidden_content`、`EXCLUDED_INDEX_DIRS`；`entities_exempt_paths` 读 `index/entities.md`
- Produces:
  - `entities_exempt_paths(vault_dir) -> set[str]`——解析 `index/entities.md`：正则提取 `- source: <路径>` 与 `- 来源笔记: <路径>` 字段行值 + `[[...]]` 兜底（strip `|alias`/`#anchor`）；归一（strip、补 `.md`、反斜杠转正斜杠）；文件不存在返回空集，不抛
  - `v3_exposure_ledger(conn, vault_dir, privacy_dirs: tuple[str,...], days: int, limit: int) -> dict`——
    ```
    {"universe_total": int, "never_total": int,
     "rows": [{"path": str, "h": int, "od": int, "syn": int, "clicks": int,
               "last_ts": float | None}],   # 按排序规则取 limit 行
     "dirs": [{"dir": str, "zero_in_window": int, "never": int}]}
    ```
    宇宙 = files 表 − `is_hidden_content` 段 − `EXCLUDED_INDEX_DIRS` 首段 − `privacy_dirs` 前缀 − mtime ≥ now−days − `entities_exempt_paths` 成员；h/od/syn/clicks/last_ts **全史口径**（last_ts = 非 synthetic 最大 ts，无则 None）；排序 = 非 never 按 last_ts 升序在前，never 置顶且 never 间按 files.mtime 升序；`dirs` 按首段目录聚合（rollup 数据基于全宇宙非 limit 行）

- [ ] **Step 1: 失败测试**（夹具：`write_bytes` 写 vault 文件 + 种 files/recall_log/recall_clicks 行）

```python
def test_ledger_universe_filters_each(db_conn, vault_dir):
    # 各造一篇：点目录件 / index/ 件 / 隐私目录件（privacy_dirs=("私密",)）/
    # 窗内 mtime 件 / entities 引用件 / 正常件
    # 期望 rows+宇宙计数只含正常件；universe_total 只数正常件

def test_ledger_never_first_mtime_asc(db_conn, vault_dir):
    # 两 never（旧 mtime 在前）+ 一有曝光件 → 行序 = never 旧、never 新、有曝光

def test_ledger_full_history_counts(db_conn, vault_dir):
    # 曝光行 ts 在窗外（now-60d）→ 计数与 last_ts 仍含之（全史口径钉）

def test_ledger_rollup_dirs(db_conn, vault_dir):
    # 两目录各若干篇 → dirs 聚合 zero_in_window/never 计数正确

def test_entities_exempt_parses_source_field_lines(tmp_path):
    # entities.md 含 "- source: notes/a.md"、"- 来源笔记: notes\\b.md"、
    # "[[notes/c|别名]]"、"- 类型: xx"（非路径行不提取）
    # 期望 == {"notes/a.md", "notes/b.md", "notes/c.md"}
```

- [ ] **Step 2: 跑确认失败**
- [ ] **Step 3: 实现**——`entities_exempt_paths` 入 `vault_ops.py`（fs 解析归 fs）；`v3_exposure_ledger` 单 SQL 拉 files 全量 + recall_log 全量（path, traffic, ts）+ recall_clicks 计数，Python 侧过滤排序（files 表千行级，全量入内存无虞）。
- [ ] **Step 4: 跑绿** → **Step 5: Commit** `feat(recall-db): v3 曝光账——全史计数、never 置顶 mtime 序、五重宇宙过滤、目录 rollup；entities 字段行解析豁免`

### Task 4: recall_stats v3 工具重写 + 测试族重写 + 冻结面钉

**Files:**
- Modify: `server/agent/tools/recall_stats.py`（整文件重写）
- Modify: `tests/test_recall_full.py`（工具面一族按 v3 重写；旧版式钉全数退役）
- Modify: `tests/functional/mock_llm.py`（sentinel 罐头输出换 v3 形）
- Test: 冻结面形状钉（`/api/recall/stats` 已有 shape 测试则补断言，无则新增；`/api/memory/status` 同理——先 `grep -rn "api/memory/status" tests/` 找现有钉）

**Interfaces:**
- Consumes: Task 2/3 的 `v3_window_counts` / `v3_failed_groups` / `v3_exposure_ledger` / `entities_exempt_paths`
- Produces: `RecallStatsArgs(days: int = 30, failed_limit: int = 10, docs_limit: int = 20, rollup: bool = True)`；输出块与 defs 文案以 spec §4 示例为基准

- [ ] **Step 1: 重写工具面测试**（要点断言，逐块）：
  - 三块在场 + 默认第四块：`== Window 30d (vs prev 30d) ==`、`== Failed queries (共 N 个，列 top M by repeats) ==`、`== Exposure ledger (全史口径; ...; never 共 N 篇，列 M 篇) ==`、rollup 块；`rollup=0` 时 rollup 块缺席
  - 轨迹渲染：`strict×2→fuzzy(中)→strict`（count=1 省 `×1`）
  - 规模事实：失败查询段头「共 23 个，列 top 10」、曝光账 never 总数、limit 截断处 `(+K more)`
  - defs 行在场（含「clicks 仅含 web」「曝光账为全史口径」两句）
  - 负向钉：输出不含 `%`、不含 `→ suspected`/`→ task gap`、不含 `half_life`
  - 空窗 `no_data()`；`ctx.last_meta == {"count": 曝光数}`
  - 冻结面：`/api/recall/stats` 与 `/api/memory/status` JSON 键集合快照钉（换血前后不变）
- [ ] **Step 2: 跑确认失败**
- [ ] **Step 3: 重写 `recall_stats.py`**——args 模型见 Interfaces；`_execute` = 取三 sink + 渲染四块；渲染函数按块拆小（`_window_block` / `_failed_block` / `_ledger_block` / `_rollup_block` / `_defs_block`）；`window_metrics` 调用移除后 `grep -rn "window_metrics" server/ tests/` 确认无消费者则连同其专属测试一并删除（有则留）
- [ ] **Step 4: mock_llm 罐头换 v3 形**（scratch seed 两行数据的忠实渲染；functional 全族跑绿）
- [ ] **Step 5: 全量绿** → **Step 6: Commit** `refactor(recall-stats): v3 表形——三块原始统计+曝光账+defs；比率/阈值/箭头/半衰期全退役（工具读面）；冻结面形状钉上岗`

### Task 5: readback 撤 ungrounded 段（co_click 保留）

**Files:**
- Modify: `server/bgagent/readback.py`（`_build_telemetry_section`）
- Test: `tests/test_readback.py`

**Interfaces:**
- Consumes: 现函数结构不动，仅段内容
- Produces: `_build_telemetry_section` 返回值不含 ungrounded 行；co_click 行照旧

- [ ] **Step 1: 失败测试**：种含 ungrounded 的 feedback 行 + co_click 数据 → 断言注入段不含 `ungrounded` 字样、含 co_click 行；全 ungrounded 无 co_click 时该节整体缺席（不留空头）
- [ ] **Step 2: 跑确认失败** → **Step 3: 实现**（删 ungrounded 拉取与渲染；`feedback_stats` 调用若仅剩 verdict 用途则一并精简）
- [ ] **Step 4: 跑绿（含 test_bgagent_runner 回归）** → **Step 5: Commit** `feat(readback): ungrounded 注入段随评级缓上撤下；co_click 保留（不依赖引用匹配）`

### Task 6: 哨兵白名单同步（config 两面）

**Files:**
- Modify: `config.example.yaml`（sentinel 注释块 tools 行去 `recall_feedback_stats`，注释措辞随 v3 更新）
- Modify: `config.yaml`（live，gitignored——同改动，不进 commit 但必须改）
- Test: `tests/test_bgagent_config.py` 或 loader 测试处补一条：sentinel 示例块 loader 校验通过

- [ ] **Step 1: 改两文件**；`grep -n "recall_feedback_stats" config*.yaml` 仅剩 feedback 工具自身说明性文字
- [ ] **Step 2: loader 校验测试跑绿**（示例配置解析 + 工具名合法性）
- [ ] **Step 3: Commit** `chore(config): sentinel 白名单去 recall_feedback_stats（评级缓上）；示例注释随 v3 更新`

### Task 7: 哨兵提示词 v3 供词（刀4，用户落笔）+ narrator 复核

**Files:**
- Create: `docs/superpowers/plans/2026-12-03-sentinel-prompt-v3-draft.md`（供词稿：完整替换文案 + 逐段改动说明）
- Read-only 复核：`server/prompts/narrator.md`（确认无退役信号名引用；预期零改动，有则随本任务修）

**Interfaces:**
- Consumes: Task 4 定型的 v3 表形（渲染样例直接引自工具测试）
- Produces: 供词稿（用户审阅后亲手写入 `server/prompts/sentinel.md`）

- [ ] **Step 1: 起草供词**——输入节按 v3 三块表重写；判冷链 = 曝光账 × 失败查询账 × 内容审读；**全文无动作处方**（无「写一篇」「补别名」）；建议以模式为单位；引用形态用 v3 实际段名；过 `test_prompts_free_of_ghost_phrase_patterns` 全部禁字模式自查
- [ ] **Step 2: narrator.md grep 复核** `exposed-not-consumed|demand-coverage|CTR|consumed|半衰期` → 预期零命中；有则改并跑 prompt 测试
- [ ] **Step 3: Commit** `docs(prompts): 哨兵 v3 供词稿（刀4——用户落笔件）；narrator 复核记录`
- [ ] **Step 4: 部署排序提醒（写入交付说明）**：v3 工具与哨兵提示词**同批上线或提示词先行**（spec §6 硬条款）——服务器重启窗口前确认 sentinel.md 已换新

---

## 收尾验证（全任务后）

- [ ] `pytest tests/ -q` 全量绿
- [ ] spec §8 验收逐条对照（1-8 实现项；第 9 项为用户交付物）
- [ ] 提醒用户：config.yaml（live）改动 + sentinel.md 落笔 + 服务器重启 + `mv ~/md-vault/.sync/index.db` 重建（点目录规则与 .reports 存量行清理需要）在同一次停机窗口完成
