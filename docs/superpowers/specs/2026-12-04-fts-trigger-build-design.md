# FTS 维护体制总纲：trigger build 取代 per-op rebuild

- 状态：法源（追溯成文）
- 决策落地：`4ecd64d`（2026-10-14，trigger-based FTS incremental sync + unified ensure_indexed startup check）
- 本篇范围：**构建/维护面**（segments 写入 → FTS 同步 → 失同步修复阶梯）。读面（四档查询构造、档位语义、隐私过滤）法源在 `2026-11-25-query-alias-alignment-design.md` 及检索族 spec，不在本篇。
- 成文说明：决策当时只落了各模块 README 补丁，无设计法源；本篇为补写，动机与权衡按落地时代码与提交记录固化。

## 1. 决策记录（追溯）

### 1.1 改前体制及其痛点

FTS 同步原为**每次写操作全量 rebuild**：`index_segments` / `delete_segments` 末尾各调一次
`INSERT INTO segments_fts(segments_fts) VALUES('rebuild')`。为压制批量场景（reconcile、
watcher flush）的重建风暴，引入了全局深度计数器 `fts_batch` 上下文管理器
（`_fts_batch_depth` 全局变量，indexer / file_ops reconcile / snapshot_watcher flush 三处背负）。

痛点三条：

1. **每次写 O(全库)**：单文件一次写，rebuild 重扫全部内容表——写放大与库规模成正比。
2. **全局可变状态**：`fts_batch` 是进程级深度计数，靠调用方自觉包裹——漏挂则慢路径照跑，
   异常路径漏关则窗口内所有写失去同步责任。三处背负点即三处腐化位。
3. **同步责任分散**：FTS 是否更新取决于「调用链上谁负责 rebuild」，而非数据变更本身——
   新写面极易忘记接线。

### 1.2 决策

采用 **FTS5 external-content + 行级触发器**模式（SQLite 官方推荐姿势）：FTS 同步下沉到
数据库层，绑定在内容表的行变更上；`fts_batch` 整套废除；启动检查从 main.py / mcp_server.py
两套口径不一的检查统一为单一 `ensure_indexed()`。

理由：同步正确性从「调用方记得做」变为「数据库结构保证做」；批量场景无需任何特殊照顾
（批量写 = 批量触发行级触发器，成本 O(变更行) 而非 O(全库)）。

## 2. 机制总览

### 2.1 表拓扑（`server/vault/db/segments_sql.py::init_segments`）

- `segments` —— 内容表（id / path / mtime / seg_index / heading_path / kind / content / body / meta / code）。
- `segments_fts` —— FTS5 虚表，`content='segments', content_rowid='id'`（external-content 模式：
  FTS 不自存正文，rowid 直指 segments.id）。
- 三触发器挂在 **segments 表**上（FTS5 规则：触发器不能建在虚表上）：
  - `segments_fts_ai`（AFTER INSERT）→ 向 FTS 插对应行；
  - `segments_fts_ad`（AFTER DELETE）→ 向 FTS 发 `'delete'` 命令（携带 old 值——external-content
    表 FTS 不自存内容，删除需旧值定位倒排项）；
  - `segments_fts_au`（AFTER UPDATE）→ `'delete'`(old) + insert(new) 双人舞。

### 2.2 写路径（增量为主干）

```
watcher 消费 / web 直写 / agent 工具 / bgagent / MCP / 同步
        ↓
services/ledger.py（record / register / consume——唯一 import apply_change 的生产模块）
        ↓
file_ops.apply_change / apply_folder_change（行变更器）
        ↓
index_segments / delete_segments（orchestration/indexer.py，唯一生产调用面）
  = segments_delete_path + segments_insert（纯行操作）
        ↓
segments_fts_ai/ad/au 行级触发器 —— 与 segments 行**同事务**原子生效
```

（各写面如何记账归写入审计法源，AGENTS.md「写入与审计」节；本图只画到「行变更进入
segments 表」为止——自那以下触发器接管，与上游是谁无关。）

没有任何一步需要「记得更新 FTS」。`index_segments` 的 docstring 即契约：
*"FTS is maintained per row by the segments_fts_* triggers; no explicit rebuild is needed here."*

## 3. 修复阶梯：`ensure_indexed` 三级门（`orchestration/indexer.py`）

启动/首检统一面。逐级升价，正常态止步最便宜一级：

| 级 | 判据 | 动作 | 代价 |
|---|---|---|---|
| 1 | `segments` 为空 | `rebuild_segments_all` + `graph_rebuild_all` + 写 `tokenizer_version` | 全库扫盘重分词（首启/库被清） |
| 2 | `segments_fts_docsize` 行数 ≠ `segments` 行数 | `rebuild_fts` | FTS5 rebuild 重读**内容表**，不碰盘（影子表丢失/崩溃残损/手工篡改） |
| 3 | `search_meta.tokenizer_version` ≠ `TOKENIZER_VERSION` | `rebuild_segments_all` → commit 后才写 meta | 全库重分词（分词器代际升级，法源 `2026-11-25-query-alias-alignment-design.md` §3.3） |

承重细节：

- **docsize 陷阱**：检测失同步**必须**数 `segments_fts_docsize` 影子表
  （`fts_docsize_count`），**绝不能 `count(*) FROM segments_fts`**——external-content 虚表
  没有自存内容，count 会连带扫 segments 内容表，把廉价检测变成 O(全库读)。
- **后写序铁律**（三级门）：`tokenizer_version` meta 只在全量重分词**提交之后**写——崩溃窗口
  方向唯一：要么 meta 旧（下次启动重跑，幂等），要么新旧一致（真完成）。先写 meta 会造出
  「meta 新、索引旧」的假完成态。
- **双进程竞态**：三级门 rebuild 撞 `sqlite3.OperationalError`(busy) 时**重读 meta**——对端
  可能恰好完成了同一次重建；仅当 meta 仍不匹配才 raise。
- 三级门前置 `init_segments(conn)` 幂等 DDL：存量旧库先补建 search_meta，表先于门读存在。

## 4. 残余 rebuild 站位与职责边界

`rebuild_fts`（FTS5 `'rebuild'` 命令）今天只剩两个合法角色：

1. **修复**：三级门第 2 级，从内容表重建 FTS 倒排。
2. **全量末位保证**：`rebuild_segments_all` 末尾显式调一次。bulk DELETE+INSERT 本已逐行过
   触发器（redundant），这次显式 rebuild 是 **authoritative 一致性兜底**——全量重建路径上
   值得花这一次 O(全库) 买「重建完必然干净」的确定性。

**新写面铁律**：任何新代码写 `segments` 表即触发器接管 FTS，**禁止**再造「手动补 rebuild」
模式，**禁止**以任何形式回潮批量抑制（fts_batch 之流）——批量写就让触发器逐行跑，
成本 O(变更行)，不存在需要压制的重建风暴。

## 5. 不变量清单

1. 触发器住 `segments` 内容表，不住虚表；DDL 在 `init_segments`，幂等。
2. FTS 与 segments 行变更同事务原子——不存在「行已写、FTS 未跟上」的稳态窗口。
3. 永不引入批量抑制机制；`fts_batch` 已死，勿还魂。
4. 失同步检测只认 `segments_fts_docsize`，永不 `count(*) FROM segments_fts`。
5. 分词器行为变更必 bump `TOKENIZER_VERSION`（`fs/segmenter.py`），由三级门自动全库重分词；
   meta 后写序不可颠倒。
6. `rebuild_fts` 调用面封闭于修复阶梯与全量兜底两处语义；新增调用位需先过本节职责边界论证。

## 6. 测试钉

- `tests/test_fts_sync.py`：
  - `test_trigger_sync_create_modify_delete` —— 增改删三触发器行级同步；
  - `test_ensure_indexed_first_run` —— 一级门全量重建；
  - `test_ensure_indexed_repairs_desynced_fts` —— 二级门 docsize 失配修复；
  - `test_fts_integrity_after_normal_ops` —— 常规写序列后 FTS5 integrity-check 干净。
- `tests/test_tokenize_decompose.py` —— 三级门 tokenizer_version 代际重分词。
- `tests/test_vault_db_locks.py` —— `rebuild_fts` 锁纪律（lock-free，调用方在 `_db_lock` 外）。

## 7. 明确不在本篇

- 四档查询构造 / 展开 / rerank（读面族 spec）；
- 索引排除面（`.*/` 段级点前缀、机器区可见性——见 visibility 族提交与沉浸式壳/召回 v3 spec）；
- index.db 与 ledger.db 的权威/缓存分界（AGENTS.md 架构节）。
