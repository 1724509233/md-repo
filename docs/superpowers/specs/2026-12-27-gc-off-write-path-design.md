# GC 移出写路径：cron 定时任务 + 启动扫描（gc-off-write-path）

- 日期：2026-12-27
- 分支：`gc-off-write-path`（自 main `b5c6708`，A/confirm-lag 合入后）
- 状态：设计稿 **rev2**（吸收 oracle 评审 `ses_d49d53227`：F1 机制改正 / F2 范围=agent+MCP / F3 conn 钉死 / F4 cron 校验 / F5-F7 既有缺陷备案 / F9 勘误），待用户审
- 前置：A（confirm-lag，批量单遍死链清理，落 main `b5c6708`）——本设计复用其 `_strip_expired_dead_links` 引擎
- 法源：用户裁 2026-12-27（方向 + 分工 + 守窗 + cron 框架 + 范围=F2 B「MCP 写也一起摘」）；根因诊断见 confirm-lag 报告（gc() 死链清理对 462 条过期删除行逐条 O(全库) 扫描 → 每次写确认阻塞事件循环 ~18.4s）

## 1. 背景与问题

GC 挂在写确认路径上。全仓 `gc_after_capture` / `gc()` 触发点全集（oracle 评审核实）：

| 触发点 | 位置 | 通道 | 本设计处置 |
|---|---|---|---|
| 4 agent 写工具 | write_doc.py:57、edit_doc.py:60、delete_doc.py:81、move_docs.py:128 | agent 聊天确认 | **摘** |
| MCP 写 | mcp_server.py:151（_mcp_write）、mcp_server.py:189（_mcp_edit） | MCP stdio 写通道 | **摘**（F2 用户裁 B） |
| 归档 | archive.py:581（_apply_item） | 归档落盘（自动非确认） | 保留（备案） |
| executor 环 | executor.py:956-959 | bgagent 合并周期（已是周期触发 ~30min） | 保留（备案：与新 cron 环对 bgagent 部署冗余） |

- **病理（A 之前）**：`gc()` 对过期删除行逐条做 O(全库) 引用扫描；旧 `GC_DEADLINK_CAP=5` 只计清理数（n>0）不约束扫描数，462 条零结果行永不消耗槽位 → 每次写确认全量重扫，阻塞事件循环 ~18.4s。
- **A（`b5c6708`，已合 main）**：清理改批量单遍（`_strip_expired_dead_links` + `graph_sql.batched_edge_referrers`），单遍 O(全库) ~215ms，cap 退役。**但触发点仍在每次写**。
- **本设计（C）**：把 GC 移出**写确认路径**（摘 agent 工具 + MCP 写）——过期回收 → 定时任务；死链清理 → 守窗、由定时 + 启动扫描执行；watchdog 维持记账。写确认路径回纯。归档 / executor 环保留。

## 2. 用户裁决（2026-12-27）

1. **方向**：过期回收与死链清理**不得放在每次写工具确认**。
2. **分工**：过期 → 定时任务（cron 框架）；死链 → watchdog + 启动扫描。
3. **守窗**：死链剥除**仍守 30 天回滚窗**（`DELETION_RETENTION_S = 30*86400`，snapshots.py:70）——pre-image 回收完（文件永远没了）才剥，保住 liveness check「恢复的文件不丢引用链接」承诺（refs.py:282-284）。
4. **框架**：用 cron 定时任务框架（仓库已依赖 `croniter>=1.3.0`，pyproject.toml:22）。
5. **范围（F2=B）**：摘 **4 agent 工具 + MCP 写**的 GC；归档（自动非确认）与 executor 环（周期非确认）保留。

## 3. 现状骨架（落点核对）

- **`gc()`**（snapshots.py:492）做两件事：① 回收 superseded pre-image（live=0）+ 过期删除类 pre-image（>30d）；② 过期边界死链清理（`get_expired_delete_path_rows` 查 change_log 过期删除行 → `remove_dead_links` 守窗剥除）。
- **A 引擎**：`_strip_expired_dead_links`（批量单遍）+ `graph_sql.batched_edge_referrers`——本设计原样复用，只迁触发点。
- **watchdog 删除记账**：`on_deleted` → `ledger.consume(..., "deleted")`（main.py:106），写 change_log——**过期查询的输入源**（`get_expired_delete_path_rows` 查 `op='delete' AND ts<cutoff AND source NOT IN ('web','agent')`，snapshot_records.py:168-179）。
- **启动 reconcile 钩子**：main.py:121 `reconcile(watcher.scan(), ...)`——启动扫描位（现序 scan → reconcile → observe）。
- **cron 骨架**：bgagent scheduler 有现成 cron 环模式——`_next_fire(cron, now)` 用 croniter 算下次触发点（scheduler.py:68-71）；`while True` 环睡到点即 tick（scheduler.py:203-219）。**但 BgSupervisor 绑死 LLM agent**（agent 槽/config reload/privacy/通知）——维护任务**不复用 supervisor**，只复用 cron 环模式（croniter 算点 → 睡到点 → tick）。

## 4. 设计

### 4.1 写确认路径回纯（摘 agent 工具 + MCP 写）

摘除 **4 agent 写工具 + MCP 写（mcp_server.py:151,189）** 的 `gc_after_capture` 调用。写确认路径变为：`capture → write → finalize → ledger.record → return`，**不再触发 GC**。

- capture/finalize 仍拍快照 pre-image（可逆层不变量 10 保留），只是不再顺带跑 GC。
- 确认延迟里那 ~215ms 同步段彻底消失（agent 聊天 + MCP 写两通道都受益）。
- **保留**：归档（archive.py:581，自动落盘非确认）、executor 环（executor.py:956-959，bgagent 合并周期已是周期触发）。备案：executor 环与新 cron 环对 bgagent 部署冗余（都周期跑 gc()），但全部幂等无冲突——是否摘 executor 环的 gc 统一到 cron 环留 plan 阶段裁（本轮不动，免影响 bgagent 既有行为）。

### 4.2 GC cron 任务（新）

新起**独立** asyncio cron 环（不塞进 BgSupervisor）：

- **调度**：croniter `_next_fire` 模式——算下次触发点 → `asyncio.sleep` 到点 → tick → 回圈。可内联 croniter 或把 `_next_fire` 提为共享小工具（避免维护任务反向依赖 bgagent.scheduler；落点 plan 阶段定）。
- **tick**：`gc(ledger_conn, vault_dir)`——**conn 选型钉死（F3）**：snapshots 表在 **ledger.db**（snapshots.py:14-17、main.py:220-221），`gc_sweep` 查它（snapshot_records.py:98-105）；全部现存调用点传的都是 ledger conn；gc() 内部另取 index conn（`get_index_conn()`，snapshots.py:563-565）做过期查询——**两个 conn 缺一不可，传成 index conn = 每 tick「no such table: snapshots」**。复用 A 引擎，单遍 O(全库)。
- **接线**：挂 `build_runtime`（main.py:72），作为 Runtime 的一部分返回；`Runtime.stop()`（main.py:286）收尾——与 `bg_tasks` 同模式（asyncio task 列表 + cancel）。
- **配置**：cron 表达式可配（config.yaml），默认 `"0 3 * * *"`（每天凌晨 3 点低峰）。**初期不做热生效**（重启应用，YAGNI）。
- **表达式校验（F4）**：**build 时校验 `gc_cron`**，非法即 fail-fast 报配置错——不让非法表达式在环内成无限报错环零 tick，也不让 build_runtime 抛、服务起不来。

### 4.3 启动扫描

main.py:121 reconcile 旁加一次 `gc(ledger_conn, vault_dir)`——补服 down 期间到期的条目。

- 顺序：`scan → reconcile → gc() → observe`（gc 在 reconcile 后、observe 前，启动即 settle）。
- 一次性成本 ~215ms（有过期行时），启动可接受。
- conn 选型同 tick：**ledger_conn**（F3）。

### 4.4 watchdog（零改动）——机制改正（F1）

`on_deleted` 记账照旧（喂过期查询）。**watchdog 不剥死链的真实机制**（纠正 rev1「窗未过」的错误归因）：

- 外部删除走 `ledger.consume` → `apply_change`，`remove_links` 缺省 **True**（ledger.py:163-167）→ 删除分支**先** `graph_delete_file` 删光该文件全部入边（file_ops.py:154-156、graph_sql.py:73），**然后**才 `remove_dead_links(src_paths=None)` → `_find_referrers` 查边 → **边已删光、查无** → 仅当**整张 edges 表为空**才回落全库内容扫描（graph_sql.py:538-543）。
- **故在边表非空的真实 vault 上，外部删除的「即时剥链」是静默 no-op**——链接活到 GC 过期边界才被清（这正是 462 条 watchdog 行积压的成因，与 snapshots.py:529-531「External deletions…GC is their cleanup」吻合）。
- **空边库（新库/测试环境）上外部删除会即时剥链**——C 后仍如此（watchdog 零改动）。
- **与用户分工的映射**：「死链由 watchdog 处理」= watchdog 的删除记账是死链清理的**输入源**；实际剥除由 `gc()` 在过期边界执行，触发点 = 定时任务 + 启动扫描（守窗）。
- **现有测试钉的假保护**：test_db.py:1427-1449（"removes dead links via edges, not full scan"）之所以绿，是因为删掉唯一一条边后表空→走了全库回落——docstring 与实际发生的事正好相反，且未复现生产形态（vault 里还有其他文件的边）。
- **演进位（不做）**：若将来要 watchdog 见删除即唤醒 gc 环（顺带清别的刚到期条目），是小加法（`on_deleted` 置 wake 旗标）——但新删除自身未满窗，边际收益小，记演进位。

### 4.5 gc() 语义（tick 干什么）

与 A 实现一致，不变：过期 pre-image 回收 + 过期删除行死链剥除（**守窗**：过 30 天界 + liveness check 文件真没了才剥）。单遍 O(全库)。**守窗一致性核实通过（F7）**：单一常量 `DELETION_RETENTION_S` 同供 gc_sweep 与过期查询 cutoff，cron/启动结构上只能处理 `ts < now-30d` 的行，**不可能提前剥**；「刚过期」条目在下一个 tick/启动被正确处理。

## 5. 配置

config.yaml 新增（段/字段名 plan 阶段定）：

```yaml
maintenance:
  gc_cron: "0 3 * * *"   # 每天凌晨 3 点；重启生效（初期无热生效）
```

- 默认 `"0 3 * * *"`. 频率界定 superseded pre-image 积压（每天 → 至多积压一天，有界 = 间隔 × 写量）。

## 6. 错误处理

- **非法 cron 表达式**：build 时 fail-fast（F4，见 §4.2），不带病启动。
- **tick 抛异常**：`logger.exception` 记日志、**续下一 tick**（不杀环）。仿 bgagent crash 报告模式，但**不发通知**（维护任务不扰用户）。
- **健康哨兵（F3）**：首 tick 失败（尤其「no such table」类接线错）**不得静默沉底**——升级日志级别，或复用 degraded_count 式遥测上控制台，避免 GC 永久静默失效、唯一线索是日志重复异常。

## 7. 测试

- **继承 A 的等价钉**（已在）：`_strip_expired_dead_links` 批量单遍 == 逐行语义（双库逐文件字节相等 + 逐形态断言）。
- **新钉**：
  - 写确认路径纯：4 agent 工具 + MCP 写执行后不再调 `gc_after_capture`（行为钉或 AST 静态钉）。
  - cron 调度：`_next_fire` 算点正确（croniter）；tick 环到点触发（测试注入短 cron / 可注入 sleep）；非法表达式 build 时 fail-fast。
  - 启动扫描：启动时 gc() 被调一次（reconcile 旁），传 ledger_conn。
  - **守窗 / 剥链钉（F1 避陷阱）**：一律走 `gc()` 边界路径断言（照 test_deletion_rollback.py:404-419 既有形态：log_change + snapshots.gc(now+31d)）；**不得用 apply_change/consume 钉「<30d 不剥」**——空边测试库会在删除当下即时剥链（§4.4 no-op 机制的反面），致钉假红 / 诱发错误修复成 consume 传 remove_links=False。若非要走 apply_change，测试库必须含无关边。
  - `Runtime.stop()` 收尾 cron task（task 被 cancel，无泄漏）。
- 全量 pytest 绿。

## 8. 范围与非目标

- **做**：写确认路径摘 GC（4 agent 工具 + MCP 写）、GC cron 任务、启动扫描、config 旋钮、错误处理 + 健康哨兵。
- **不做（演进位备案）**：cron 热生效；反向候选索引（删文件时保留边到清理完成——vault 涨一个量级再议）；watchdog 主动唤醒（边际收益小）；摘 executor 环的 gc（与 cron 环冗余但幂等，暂不动 bgagent 既有行为）。

## 9. 顺序与风险

- **顺序**：A（`b5c6708`）已先合（即时收益 18.4s→215ms + 提供引擎）；本设计（C）在 A 之上摘写确认触发（agent+MCP）+ 加 cron/启动扫描。
- **风险 / 边界**：
  - 两次 GC 之间 superseded pre-image 积压（有界：间隔 × 写量；每天 → 至多一天）。
  - 死链非即时清（守窗，设计如此）——**非回归**（现状也是只在过期边界剥，且现状仅在有写确认时才剥；挪到定时后无写也照清，卫生反而更可靠）。
  - 启动 gc() 一次性 ~215ms（有过期行时）——启动可接受。
  - cron 环与 watcher/bgagent 同在事件循环：gc tick 单遍 ~215ms 同步段会短暂占循环（与现状写路径同款，但频率从「每写」降到「每天 + 启动」，总占用大降）。
- **既有缺陷备案（非 C 引入、不加重，oracle F5/F6/F7）**：
  - **F5**：skip 标记 10s TTL 窗（ledger.py:16-18）→ FS 事件迟到 >10s 时 workbench 删除被双记为 'watchdog' 行（`_pop` 回落，ledger.py:81-83；不被 GC 的 `NOT IN ('web','agent')` 排除）→ 30 天后若 trash 批次仍未 purge，GC liveness 预检只 stat 原路径（文件在 .trash 里→通过，snapshots.py:584）→ 剥 referrer 链接 → trash 恢复永久丢 backlinks，违反 snapshots.py:524-531 铁律。触发条件苛刻（debounce 仅 1.5s，watcher.py:273），且今天写路径 GC 同样会收该行——完全既有。可选加固（超 C 范围）：GC liveness 预检加「路径存在存活 trash 副本→跳过」。
  - **F6 副作用 1**：剥链重写 referrer 内容 → watcher 记 spurious 'modified' 行（source='watchdog'，不在 arming 排除集，main.py:88-91 只排 agent 自有合成源）→ 可无谓武装 bgagent。今天写路径剥链同样如此；C 后启动剥链的行改由 ~30s 后周期 reconcile 补记，净效果相同。
  - **F7 备案**：过期查询 `LIMIT 1000` 新→旧（snapshot_records.py:177），同时过期行 >1000 时最旧的永远排窗外（饿死）。11 月积压 462 < 1000 未触发；vault 再涨一个量级时需留意（与 §8 反向候选索引一并记）。

## 10. 待审

用户审本 spec（rev2，吸收 oracle 评审 F1-F9）→ writing-plans 出实施计划 → 实施（TDD，全量绿）→ 浏览器/活服务核证 → 用户裁合并。