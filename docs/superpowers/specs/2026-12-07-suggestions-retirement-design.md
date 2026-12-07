# suggestions 区退役：删除 relpath 合成寻址层（id 接管）+ ledger 迁移 + 全代码除名（2026-12-07）

状态：设计 v2 二审通过（2026-12-07：一致性/占位符/歧义/范围四项复查无阻断项），用户拍板进 writing-plans
决策链：用户「suggestions 从代码和注释里消失，它早就废弃了」→「彻底改名 + 数据迁移」→「与机器区契约分立两 spec，本件先行」→ 评审质疑 relpath 用途 → 拍板删除合成寻址层
关联：spec-2 机器区契约（2026-12-03 待办三条，另案立案）——本 spec 是其前置：机器区写门/gate 词表设计不再背负 suggestions

## 1. 除名口径与核心动作

**核心动作：删除 `proposals.relpath` 列；提案卡片的寻址键 = 数字 id（p#，主键，人用编号早已是它）。**

relpath 是 v1 文件路径化石：v1 时代提案是真文件（`suggestions/` 下 .md），v2 改 ledger-only 后降级为「合成卡片地址串」（`日期_类型_p<id>.md`，主键派生）。它是 **100% 派生数据**——日期/类型/id 全在行内列，随时可重算，无任何不可再生内容。删除后 suggestions 区域概念随命名空间一起消亡。

**不动清单（除名边界）**：

- change_log 族的通用 `relpath` **参数名**（`file_ops.py:217/227`、`ledger.py:128/136`）——通用 vault 相对路径参数，与提案卡无关
- 普通英语用法：`DocRelated.js` 的 API 字段 `suggestions`（7 处，语义 = 关联建议）、`graph_sql.py:408`（privacy-endpoint suggestions）

## 2. 接口改造（id 接管，实测 server/ 约 100 处提案相关引用）

- **memory.py（44 处，最重）**：URL 方案 `/api/memory/<relpath>/adopt|revive|reject|trail` + 详情 catchall → `/api/memory/<id>/...`；`_guard_proposal_relpath` → id 校验（int）；relpath 含斜杠导致的路由注册顺序坑（子路径被 catchall 吞）随 int 匹配消失
- **服务/DB 层**：`proposals.py` 的 `record_by_relpath` 删除（`record(conn, id)` 已存在，:140）；`proposal_records.py` 的 relpath 生成块删除（复合锁里的 INSERT→lastrowid→relpath UPDATE 三步简化为纯 INSERT）、`get_proposal_row_by_relpath` 删除（`get_proposal_row(conn, id)` 已存在，:150）、`get_transition_rows_for_relpaths` → by ids（transitions 本就是 `proposal_id` 外键，join 更简）；提案输出 dict 去掉 relpath 键（id 本就在）
- **通知链路**：`notify.py` `RunReport.proposal_paths` → `proposal_ids`（list[int]）；`notifications.proposal_paths` 列 → `proposal_ids`（ALTER RENAME，沿 schema.py:80 的迁移表模式）；`runner.py:546` 采集改 id
- **工具/回读面**：propose 结果文案「proposal #N created → <relpath>」→「proposal #N created（status）」（`propose_tools.py`、`mcp_server.py`）；`list_proposals` 输出去 relpath；`readback.py` 失败/驳回清单「#N [type] <relpath>」→「#N [type]」（id 已在），「合成寻址值，无实体文件」化石注释随概念删除；`executor.py:492` 改 id
- **前端（4 文件）**：`app.js` hash 旗标 ppRel → ppId；`ProposalsPage.js` key/data-rel/pick → id；`MonitorPage.js` 通知深链 → id；`api.js` 提案 URL 构造器 + 注释

## 3. 数据迁移（ledger，双入口同站位）

- `proposals.relpath` 列 **DROP**：机制计划定（`ALTER TABLE DROP COLUMN` 或表重建——沿 `migrate_ledger` 表重建先例）；幂等（PRAGMA table_info 探测列存在）
- `notifications.proposal_paths` → `proposal_ids`：ALTER RENAME，同样幂等；**历史行内容不回改**（旧串原样，深链失效接受，见 §6）
- 站位：`server/main.py:221-222` 与 `server/mcp_server.py:393-394` 在 `promote_sessions` 之后各追加调用（sessions 升格铁律同款）；新函数落 `server/vault/db/migrate_ledger.py`
- 恢复演练面不变（演练只碰 index.db；本迁移在 ledger 侧、幂等、按机器）

## 4. 磁盘清理（顺序承重）

- 4 个遗留文件（`2026-10-21_entity_index_md-vault.md`、`2026-10-21_summary_95903de5.md`、`2026-10-24_correction_todo-filetree-menu-fixed.md`、`2026-10-24_summary_filetree-context-menu-layering.md`；v1 产物、未入 ledger、类型词表已废）直接 mv 进 `.trash/<batch>/`——机器区尸体，不走工作台回收台账（不记 change_log 行；`.trash` 已排除于一切索引/扫描面）
- **顺序承重：先清盘（本节），后摘排除（§5）**——否则遗留文件先被索引成用户内容
- 目录消失后 `EXCLUDED_INDEX_DIRS` 摘除 `PROPOSALS_DIR` 成员，缩为 `{"index"}`（常量名不变）

## 5. 代码除名（文案面，server/ + templates/ 实测 63 处 / 31 文件）

- **gate 删除**：`policy.py` `SuggestionsGate` 整体删除，`VAULT_GATES = (PrivacyGate,)`——不变量对象已消失（区死 + 列删，提案通道 ledger-only）。残余风险备案：模型幻觉写 `suggestions/x.md` 会造出孤儿目录——除名后代码/提示词/工具描述无此词、写需 ask 确认，概率≈0，接受；「是否冻结退役区」由 spec-2 机器区 gate 一并议
- **常量删除**：`constants.py` `PROPOSALS_DIR` 删除（头注同步改写）；`privacy.py:49` `_RESERVED_FIRST` 摘除该成员（区死，保留无意义）
- **文案改写**：`mcp_server.py` 8 处（`McpExternalGate` 措辞、propose docstring）、`services/proposals.py` 模块 doc（relpath 寻址叙述整段删除，改 id 寻址）、`relatedness_rank.py:36/45` 注释、`schema.py:563` 注释（改述为历史事实：文件投影层从未落地）、`file_ops.py` suggestions 注释（通用 relpath 参数名不动）、`readback.py`、`server/prompts/executor.md`、`config.example.yaml` 注释、`vault_ops.py` / `console.py` 注释
- **前端**：`vaultLinks.js:17-18` `EXCLUDED_TOP` 摘 `'suggestions'` 条目 + 注释改写；`api.js:438` 注释（URL 示例改 id 方案）
- **词表**：`GLOSSARY.md` 3 处修订（relpath/suggestions 条目 → id 寻址）；`AGENTS.md` 0 提及（干净，不动）
- **保留**：§1 不动清单两类

## 6. 兼容面：无垫片

- 旧 relpath 深链（聊天历史 / 旧通知 JSON 里的 `suggestions/…` 串）在精确查找下 miss——卡片仍从控制台列表页可达（p# 编号）；旧通知行的旧串在前端的容错呈现（不崩、不产无效深链）由计划阶段定具体处理
- 历史通知 / 会话文本不回改（权威数据只动 §3 两列）
- 外部消费者：无——relpath 消费点已全部枚举于 §2，均在应用内

## 7. 测试（TDD）

- **存量钉重写（实测 27 个测试文件 + 3 个 functional fixture，全量清单计划阶段盘点）**，重点件：
  - `test_suggestions_literal.py`：**现成的 card 15 除名钉**（扫 `server/**/*.py` 字面量，逐文件白名单 + 期望命中数纪律「永不静默增长」）→ 改写为「退役词零残留钉」：扫描面扩到 `server/` 下全部文本文件（含 `templates/js`）中 `suggestions/`（带斜杠）的任何出现（含注释/文案），期望态 = 全树零命中；带斜杠口径天然避开 §1 保留的英语用法。迁移代码只涉及旧**列名**字面量（`relpath` / `proposal_paths`，DROP/RENAME 无需值前缀串）→ **期望零白名单条目**；计划阶段若出现新登记 = 强制评审（该钉固有纪律）。文件名随词改（终名计划定）
  - `test_suggestions_validation.py`：SuggestionsGate 行为钉 → 随 gate 删除（或改述为机器区口径，随 spec-2 归位）
  - `test_ledger_migration.py`：新迁移钉落此处——DROP 幂等（二跑 no-op）、新库 schema 无 relpath、notifications 列改名幂等
  - `test_prompt_consistency.py`：executor.md 文案钉同步更新
  - 其余为 relpath→id 断言的机械改写：test_architecture、test_archive_proposal、test_bgagent_config、test_bgagent_notify、test_bgagent_runner、test_config、test_events、test_executor、test_invariants_v2、test_list_files_case、test_mcp_gate、test_memory_api、test_notify_tiers、test_privacy_gates、test_proposals、test_proposals_validation_audit、test_readback、test_recovery、test_relatedness_rank、test_reports_visibility、test_runtime、test_trigger
  - `tests/functional/`：seed.py（relpath 示例 → id）、config.example.fun.yaml（`target_dir: suggestions` fixture——已落后于活配置角色工具面，顺带对齐）、mock_llm.py
- **新钉**：id 寻址端点（adopt/revive/reject/trail/详情 by id）；通知载荷存 id；propose 结果文案不含路径串

## 8. vault 侧连带（代码外）

- `~/md-vault/1-项目/md-repo/bgagent-config.md`（活项目文档）提及 suggestions/——按 vault 写入纪律不主动改，列为待办：用户手动同步，或拍板后代改
- 历史 specs/plans 提及（10+ 文件）归档不做勘误，一律不动
- 遗留 4 文件进 `.trash`（§4，30 天可恢复）

## 9. 生效方式与回滚

- **生效**：服务重启（迁移在启动路径执行）；前端 JS 刷新即生效。本次实施不重启服务（同 2026-12-02 spec 惯例），生效留待用户
- **回滚面**：代码整体 git 回滚；ledger——relpath 列重新加回 = 重派生（`日期_类型_p<id>.md` 由行内列完全可算，零信息损失）；notifications 列改名可逆（ALTER RENAME 回）；`.trash` 文件 30 天内可恢复