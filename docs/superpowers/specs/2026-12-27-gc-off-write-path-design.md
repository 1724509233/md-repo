# GC 移出写路径：cron 定时任务 + 启动扫描（gc-off-write-path）

- 日期：2026-12-27
- 分支：`gc-off-write-path`（自 main `b5c6708`，A/confirm-lag 合入后）
- 状态：设计稿，待用户审
- 前置：A（confirm-lag，批量单遍死链清理，落 main `b5c6708`）——本设计复用其 `_strip_expired_dead_links` 引擎
- 法源：用户裁 2026-12-27（方向 + 分工 + 守窗 + cron 框架）；根因诊断见 confirm-lag 报告（gc() 死链清理对 462 条过期删除行逐条 O(全库) 扫描 → 每次写确认阻塞事件循环 ~18.4s）

## 1. 背景与问题

写工具确认路径上挂着 GC：四个写工具（write/edit/delete/move）每次 capture 后调 `gc_after_capture`（write_doc.py:57、edit_doc.py:60、delete_doc.py:81、move_docs.py:128），内含过期死链清理。

- **病理（A 之前）**：`gc()` 对过期删除行逐条做 O(全库) 引用扫描；旧 `GC_DEADLINK_CAP=5` 只计清理数（n>0）不约束扫描数，462 条零结果行永不消耗槽位 → 每次写确认全量重扫，阻塞事件循环 ~18.4s。
- **A（`b5c6708`，已合 main）**：清理改批量单遍（`_strip_expired_dead_links` + `graph_sql.batched_edge_referrers`），单遍 O(全库) ~215ms，cap 退役。**但触发点仍在每次写**。
- **本设计（C）**：把 GC 整个移出写路径——过期回收 → 定时任务；死链清理 → 守窗、由定时 + 启动扫描执行；watchdog 维持记账。写路径回纯。

## 2. 用户裁决（2026-12-27）

1. **方向**：过期回收与死链清理**不得放在每次写工具确认**。
2. **分工**：过期 → 定时任务（cron 框架）；死链 → watchdog + 启动扫描。
3. **守窗**：死链剥除**仍守 30 天回滚窗**（`DELETION_RETENTION_S = 30*86400`，snapshots.py:70）——pre-image 回收完（文件永远没了）才剥，保住 liveness check「恢复的文件不丢引用链接」（refs.py:261-266）。
4. **框架**：用 cron 定时任务框架（仓库已依赖 `croniter>=1.3.0`，pyproject.toml:22）。

## 3. 现状骨架（落点核对）

- **`gc_after_capture`**：4 写工具各调一次（见 §1）。`gc()`（snapshots.py:316）做两件事：① 回收 superseded pre-image（live=0）+ 过期删除类 pre-image（>30d）；② 过期边界死链清理（`get_expired_delete_path_rows` 查 change_log 过期删除行 → `remove_dead_links` 守窗剥除）。
- **A 引擎**：`_strip_expired_dead_links`（批量单遍）+ `graph_sql.batched_edge_referrers`——本设计原样复用，只迁触发点。
- **watchdog 删除记账**：`on_deleted` → `ledger.consume(..., "deleted")`（main.py:106），写 change_log——**过期查询的输入源**（`get_expired_delete_path_rows` 查 `op='delete' AND ts<cutoff AND source NOT IN ('web','agent')`，snapshot_records.py:168-179）。
- **启动 reconcile 钩子**：main.py:121 `reconcile(watcher.scan(), ...)`——启动扫描位（现序 scan → reconcile → observe）。
- **cron 骨架**：bgagent scheduler 有现成 cron 环模式——`_next_fire(cron, now)` 用 croniter 算下次触发点（scheduler.py:68-71）；`while True` 环睡到点即 tick（scheduler.py:200-208）。**但 BgSupervisor 绑死 LLM agent**（agent 槽/config reload/privacy/通知）——维护任务**不复用 supervisor**，只复用 cron 环模式（croniter 算点 → 睡到点 → tick）。

## 4. 设计

### 4.1 写路径回纯

摘除 4 写工具的 `gc_after_capture` 调用。写路径变为：`capture → write → finalize → ledger.record → return`，**不再触发 GC**。

- capture/finalize 仍拍快照 pre-image（可逆层不变量 10 保留），只是不再顺带跑 GC。
- 确认延迟里那 ~215ms 同步段彻底消失。

### 4.2 GC cron 任务（新）

新起**独立** asyncio cron 环（不塞进 BgSupervisor）：

- **调度**：croniter `_next_fire` 模式——算下次触发点 → `asyncio.sleep` 到点 → tick → 回圈。可内联 croniter 或把 `_next_fire` 提为共享小工具（避免维护任务反向依赖 bgagent.scheduler；落点 plan 阶段定）。
- **tick**：`gc()`（过期回收 + 守窗死链清理，复用 A 引擎，单遍 O(全库)）。
- **接线**：挂 `build_runtime`（main.py:72），作为 Runtime 的一部分返回；`Runtime.stop()`（main.py:286）收尾——与 `bg_tasks` 同模式（asyncio task 列表 + cancel）。
- **配置**：cron 表达式可配（config.yaml），默认 `"0 3 * * *"`（每天凌晨 3 点低峰）。**初期不做热生效**（重启应用，YAGNI）。

### 4.3 启动扫描

main.py:121 reconcile 旁加一次 `gc()`——补服 down 期间到期的条目。

- 顺序：`scan → reconcile → gc() → observe`（gc 在 reconcile 后、observe 前，启动即 settle）。
- 一次性成本 ~215ms（有过期行时），启动可接受。

### 4.4 watchdog（零改动）

`on_deleted` 记账照旧（喂过期查询）。watchdog **不即时剥死链**（窗未过）。

- **与用户分工的映射**：「死链由 watchdog 处理」= watchdog 的删除记账是死链清理的**输入源**；实际剥除由 `gc()` 在过期边界执行，触发点 = 定时任务 + 启动扫描（守窗）。
- **演进位（不做）**：若将来要 watchdog 见删除即唤醒 gc 环（顺带清别的刚到期条目），是小加法（`on_deleted` 置 wake 旗标）——但新删除自身未满窗，边际收益小，记演进位。

### 4.5 gc() 语义（tick 干什么）

与 A 实现一致，不变：过期 pre-image 回收 + 过期删除行死链剥除（**守窗**：过 30 天界 + liveness check 文件真没了才剥）。单遍 O(全库)。

## 5. 配置

config.yaml 新增（段/字段名 plan 阶段定）：

```yaml
maintenance:
  gc_cron: "0 3 * * *"   # 每天凌晨 3 点；重启生效（初期无热生效）
```

- 默认 `"0 3 * * *"`。频率界定 superseded pre-image 积压（每天 → 至多积压一天，有界 = 间隔 × 写量）。

## 6. 错误处理

cron tick 的 `gc()` 抛异常：`logger.exception` 记日志、**续下一 tick**（不杀环）。仿 bgagent crash 报告模式，但**不发通知**（维护任务不扰用户）。

## 7. 测试

- **继承 A 的等价钉**（已在）：`_strip_expired_dead_links` 批量单遍 == 逐行语义（双库逐文件字节相等 + 逐形态断言）。
- **新钉**：
  - 写路径纯：4 工具执行后不再调 `gc_after_capture`（行为钉或 AST 静态钉）。
  - cron 调度：`_next_fire` 算点正确（croniter）；tick 环到点触发（测试注入短 cron / 可注入 sleep）。
  - 启动扫描：启动时 gc() 被调一次（reconcile 旁）。
  - 守窗：过期删除行 `<30d` 不剥（不在 expiry 查询 / liveness）；`≥30d` 且文件真没 → 剥。
  - `Runtime.stop()` 收尾 cron task（task 被 cancel，无泄漏）。
- 全量 pytest 绿。

## 8. 范围与非目标

- **做**：写路径回纯、GC cron 任务、启动扫描、config 旋钮、错误处理。
- **不做（演进位备案）**：cron 热生效；反向候选索引（删文件时保留边到清理完成——vault 涨一个量级再议）；watchdog 主动唤醒（边际收益小）。

## 9. 顺序与风险

- **顺序**：A（`b5c6708`）已先合（即时收益 18.4s→215ms + 提供引擎）；本设计（C）在 A 之上摘写触发 + 加 cron/启动扫描。
- **风险 / 边界**：
  - 两次 GC 之间 superseded pre-image 积压（有界：间隔 × 写量；每天 → 至多一天）。
  - 死链非即时清（守窗，设计如此）——**非回归**（现状也是只在过期边界剥，且现状仅在有写确认时才剥；挪到定时后无写也照清，卫生反而更可靠）。
  - 启动 gc() 一次性 ~215ms（有过期行时）——启动可接受。
  - cron 环与 watcher/bgagent 同在事件循环：gc tick 单遍 ~215ms 同步段会短暂占循环（与现状写路径同款，但频率从「每写」降到「每天 + 启动」，总占用大降）。

## 10. 待审

用户审本 spec → writing-plans 出实施计划 → 实施（TDD，全量绿）→ 浏览器/活服务核证 → 用户裁合并。