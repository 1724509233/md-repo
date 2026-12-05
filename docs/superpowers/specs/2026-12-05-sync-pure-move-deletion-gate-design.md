# spec：同步道——全量删除门覆盖纯移动（根治「归档复活」）

- 日期：2026-12-05
- 状态：**已拍板（2026-12-05 用户终审）→ 进入实现**
- 分支：`feat/client-server-split`
- 缘起：一次归档操作（纯 move，产生 70 条 move 行、无 delete 行）被 md-sync 客户端复活——服务端移走文件后，客户端把陈旧副本一轮轮推回。排查坐实：**全量删除门只认 delete 行、不认纯 move 行**；纯移动只靠窗口化 move 规则保护，窗口一旦过期（客户端同步一轮后 last_sync 越过移动点）即失去保护 → 陈旧副本落回 to_push → 重推复活。
- 关联法源：`2026-11-16-sync-lane-baseline`（删除门 F2 全量化）、`2026-11-10-trash` §0（服务端删除 → 客户端复活）、`server/services/sync.py`、`server/routes/sync.py`、`server/vault/orchestration/file_ops.py`、`tests/test_deletion_rollback.py`。

## 0. 目标与非目标

**目标**
- **G1** 全量删除门覆盖**纯移动**：服务端 move 走某路径后，任何持有移动前陈旧副本的客户端，在**每一轮**同步都被判 `to_delete`（而非 `to_push`），与窗口是否过期无关。
- **G2** 保留「真实重建」甄别力：客户端在移动后于原路径**重写/重建**出不同内容（hash ≠ 移动前 hash）时，仍留在 `to_push`，不被误删。
- **G3** 根治旧客户端的复活循环：即便客户端忽略 `to_delete`（旧版），服务端也不再把纯移动的陈旧副本放进 `to_push`——**停止重推**。旧客户端本地副本的清理仍需升级客户端，但复活（推回服务端）不再发生。

**非目标**
- 不改 delete 行的门语义（delete 行处理原样）。
- 不弃用窗口化 move 规则（与全量门并存，双保险；弃用另议）。
- 不回填历史 move 行的 pre_hash（旧路径 hash 已随 `delete_file` 离开 files 表，无法回填；历史移动维持仅窗口规则保护——接受）。
- 不改客户端代码（客户端自 `470b9a6` 起已处理 to_delete；本修复纯服务端）。
- 不改移动语义本身（file_ops 移动行为、引用改写、graph/segments 处理原样）。

## 1. 问题与根因（代码证据）

**机制链**：归档 = 纯 move（A→B，无 delete）。服务端有两个门，覆盖面不同：

| 门 | 位置 | 范围 | 覆盖纯移动？ |
|---|---|---|---|
| 全量删除门（F2） | `services/sync.py:129-165` `derive_deleted_hashes` | 回放**全部历史** move/delete 行 | ❌ **否** |
| 窗口化 move 规则 | `routes/sync.py:64-72` + `services/sync.py:86-100` | `recent_moves` = 自 last_sync 起、200 行上限 | ✅ 是，但**窗口会过期** |

三处根因证据：

1. **全量门只由 delete 行填充**：`derive_deleted_hashes` 的 `out`（真正的删除门字典）**只在 `op == "delete"` 分支写入**；move 行只更新 `loc`（用于 move→delete 的链归因）。纯 move（无后续 delete）在 `out` 里产生不了任何条目 → 全量门对它视而不见。（`services/sync.py:150-164`）
2. **move 规则是窗口化的**：`recent_moves = get_changes(since=last_sync, limit=200)`。客户端同步一轮后 last_sync 推进到移动点之后 → 下一轮 `since` 越过了那条 move 行 → move 规则漏掉。窗口只对「当轮就响应 to_delete 的配合客户端」有效。（`routes/sync.py:64-72`）
3. **move 行根本没记 pre_hash**：`file_ops.py:170` 的 `log_change(...)` 没传 `pre_hash`（默认 `""`）；`old_hash` 虽在 165-167 行算出，却只用于 move-after-edit 检测（176 行），未入库。→ 即便想让全量门覆盖 move，也缺 pre_hash 这个判据。

**为何「删除」不重推而「移动」重推**：纯 delete 有 delete 行 → 全量门恒把该路径判进 `to_delete`（不是 `to_push`），旧客户端虽忽略 to_delete 也不会把它推回。纯 move 无 delete 行 → 全量门无条目 → 窗口过期后落回 `to_push` → 重推。**重推循环是移动特有的。**

**附加条件**：move 规则还要求 `local[p] == server[new_path]`（内容哈希相等才认领，`services/sync.py:96`）。移动时若内容也变了，move 规则漏 → 无论客户端新旧都重推。本提案的全量门用 pre_hash 判据可一并覆盖此情形（见 §2.2）。

## 2. 修复设计（纯服务端）

### 2.1 使能改动：move 行记 pre_hash

`file_ops.py` 移动分支（143-178）已算出 `old_hash`（165-167，移动前旧路径内容 hash）。在 170 行的 `log_change` 调用补传 `pre_hash=old_hash`：

```python
log_change(conn, path, action, from_path=from_path, source=source,
           new_hash=digest, batch_id=batch_id, pre_hash=old_hash)
```

- `old_hash` 为空（旧路径不在 files 表，罕见）时 pre_hash 落 `""`——下游 §2.2 对 `""` 保守跳过（见 §3.4）。
- 不改 `log_change` 签名（`pre_hash` 参数已存在，`changes.py:20`）。

### 2.2 门扩展：derive_deleted_hashes 标记 move 源路径

在 `derive_deleted_hashes` 的 move 分支，把**源路径**也写进 `out`（携带该 move 行的 pre_hash），使其成为全量门的一部分：

```python
if op == "move":
    f = r.get("old_path") or ""
    if not f:
        continue
    for k in [k for k, v in loc.items() if v == f]:
        loc[k] = p
    loc[f] = p
    # 新增：纯移动覆盖——源路径标记为陈旧（仅当 pre_hash 非空，见 §3.4）
    h = r.get("pre_hash") or ""
    if h:
        out[f] = h
```

**为何安全（不破坏既有语义）**：
- **move→delete 链不受影响**：行按 seq ASC 回放。A→B（move，新增 `out[A]=pre_hash_A`）后若 B 被删（delete 行），delete 分支的 `for k ... if v == p: out[k] = h` 会用 `pre_hash_B` **覆盖** `out[A]`——与现状一致（现状 move 行不写 out，delete 行写 `out[A]=pre_hash_B`）。最终 `out[A]=pre_hash_B`，无回归。
- **纯 move（无后续 delete）**：新增 `out[A]=pre_hash_A` 生效 → 全量门覆盖。✓
- **服务端存活检查兜底**：`compare_files:108` `if p in server: new_to_push.append(p)`——仍存活于服务端的路径**跳过删除门**。故「移回原位」（A→B→A）后 A 存活 → 不会被误判 to_delete。✓
- **与窗口化 move 规则互补不冲突**：move 规则先跑（窗口内把 to_push→to_delete）；剩下的 to_push 再过删除门。move 规则漏掉的（窗口过期/哈希不等）由全量门接住。两门并存。

### 2.3 门判据（compare_files 既有逻辑，无需改）

`compare_files:105-118` 的删除门判据原样适用：
- `pre_hash is None`（无记录）→ to_push（普通新文件）；
- `pre_hash` 非空且 `local[p] != pre_hash` → to_push（**真实重写/重建**，G2）；
- 否则（`local[p] == pre_hash` 或 `pre_hash == ""`）→ to_delete（陈旧副本）。

纯 move 的陈旧副本 hash == pre_hash（移动前内容）→ to_delete。✓ 重建副本 hash ≠ pre_hash → to_push。✓

## 3. 边界情形与决策

### 3.1 移动链（A→B→C）
客户端可能持有 A（第一次移动前）或 B（第二次移动前）的副本。回放：A→B 标 `out[A]=pre_hash_A`；B→C 标 `out[B]=pre_hash_B`（且 loc 链把 A 归到 C）。两者都进 `out` → 无论客户端持有 A 还是 B，hash 匹配即 to_delete。✓

### 3.2 移动即编辑（move-after-edit）
A→B 且内容变（digest ≠ old_hash）。move 行 pre_hash=old_hash（移动前内容）。客户端持有 A（old_hash）→ hash == pre_hash → to_delete（陈旧）。客户端若在 A 处重建出新内容（≠ old_hash）→ to_push（真实重建）。`file_ops.py:176` 已对 move-after-edit 补记一条 modified 行，不影响本门（门只看 move 行的 pre_hash）。✓

### 3.3 移回原位（A→B→A）
A 最终存活于服务端 → `compare_files:108` 存活检查跳过删除门 → A 不被误删。`out[A]` 即便留有陈旧条目也无害（存活路径不进删除门）。✓

### 3.4 pre_hash 为空（old_hash 不可得，罕见）
**决策：保守跳过**——§2.2 仅在 `pre_hash` 非空时写 `out[f]`。空 pre_hash 无法甄别「陈旧副本」与「真实重建」，若强行标记会把重建误删。此时退回窗口化 move 规则保护（窄缝仍在，但仅影响 old_hash 缺失的罕见移动）。
- 备选（不采纳）：`""` → to_delete（与外部删除同语义）。否决理由：会误删真实重建，违背 G2。

### 3.5 与窗口化 move 规则的关系
两门并存（双保险）。move 规则额外承担「哈希匹配新路径」的 rename 语义（`services/sync.py:96`），全量门用 pre_hash 判据，二者判据不同、互为补充。**不弃用 move 规则**（非目标）；未来若全量门稳定运行足够久，可另议收敛。

## 4. 兼容性与迁移

- **历史 move 行**：pre_hash 均为 `""`（§1 根因 3）→ §2.2 对空 pre_hash 保守跳过 → 历史移动**不**被全量门覆盖，维持仅窗口规则保护。这些移动早已过窗口，复活要么已发生、要么不会发生——**接受，不回填**（旧路径 hash 已离开 files 表，技术上也无法回填）。
- **仅影响新移动**：修复上线后的新 move 行携带 pre_hash → 全量门覆盖。
- **客户端无需改动**：客户端自 `470b9a6` 已处理 to_delete。本修复后，旧客户端（忽略 to_delete）虽仍留本地陈旧副本，但服务端不再把它推回 to_push → **复活停止**。彻底清理本地副本仍需升级客户端（建议 ≥ `354cd39`，含 C1 基线修正），但那是卫生问题，不再是复活问题。
- **数据库**：无 schema 变更（change_log 已有 pre_hash 列）。无迁移。

## 5. 测试（扩 `tests/test_deletion_rollback.py` 同步段，或新增 `test_sync_pure_move.py`）

> 测试文件用二进制写样本（AGENTS.md：Windows 换行翻译会破坏 hash 相等）。

- **T1 纯移动复活（核心，当前应失败=bug 钉）**：服务端 move A→B（clean），客户端持 A（hash == 移动前）；构造 last_sync 越过移动点（窗口过期）→ 断言 A 在 `to_delete`、**不在** `to_push`。
- **T2 移动链**：A→B→C，客户端分别持 A / B → 均 to_delete。
- **T3 移动即编辑**：A→B 内容变；客户端持 A（旧 hash）→ to_delete；客户端持 A（新/不同 hash）→ to_push（G2）。
- **T4 移回原位**：A→B→A，客户端持 A → A 存活于服务端 → **不** to_delete（存活检查兜底）。
- **T5 空 pre_hash 保守跳过**：move 行 pre_hash=""（old_hash 缺失）→ 全量门不标 → 退回窗口规则（窗口内 to_delete，窗口外 to_push）。钉住 §3.4 决策。
- **T6 move→delete 链无回归**：A→B 后删 B → `out[A]=pre_hash_B`（delete 行覆盖 move 行），与现状一致。
- **T7 既有删除门回归**：`test_deletion_rollback.py` 同步段全绿（delete 行语义不变）。
- **T8 端到端**：`/api/sync` 集成——move 后窗口过期，响应 `to_delete` 含旧路径、`to_push` 不含。

## 6. 影响面与风险

- **改动文件**：`server/vault/orchestration/file_ops.py`（move 分支补 pre_hash，1 行）、`server/services/sync.py`（`derive_deleted_hashes` move 分支 +3 行）。**纯增量，不改既有判据**。
- **风险**：低。① 全量门覆盖路径变多 → 每轮回放成本不变（本就全量回放 move/delete 行，只是 out 多几个条目）；② 误删风险由「pre_hash 非空才标 + 服务端存活检查 + 真实重建甄别」三重兜底；③ 历史移动不受影响（空 pre_hash 跳过）。
- **回滚**：单 commit，revert 即恢复（无 schema/数据变更）。
- **验证 owner**：实现方跑 T1-T8 + `pytest tests/test_deletion_rollback.py tests/test_client_sync.py -v`；最终由编排侧复核。

## 7. 终审决议（2026-12-05 用户拍板）

1. **§3.4 空 pre_hash 决策**：✅ **保守跳过**——pre_hash 为空不写 `out`，退回窗口化 move 规则保护。
2. **测试落点**：✅ **新建 `tests/test_sync_pure_move.py`**——T1–T8 全落于此，不扩 `test_deletion_rollback.py`（后者仅作回归）。
3. **客户端升级**：✅ **另列卫生项**，不并入本次——本提案纯服务端即停复活；客户端升级（≥`354cd39`）另行安排。