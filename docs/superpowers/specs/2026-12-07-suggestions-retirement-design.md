# suggestions 区退役：寻址命名空间改名 + ledger 迁移 + 全代码除名（2026-12-07）

状态：设计经用户 chat 拍板（2026-12-07），待本文件评审
决策链：用户「suggestions 从代码和注释里消失，它早就废弃了」→ 深度拍板「彻底改名 + 数据迁移」→ 组织拍板「与机器区契约分立两 spec，本件先行」
关联：spec-2 机器区契约（2026-12-03 待办三条，另案立案）——本 spec 是其前置：机器区写门/gate 词表设计不再背负 suggestions

## 1. 除名口径（关键边界）

除的是**区域概念**：磁盘目录、卡片寻址命名空间、索引排除表成员、写 gate、相关文案。**不动普通英语用法**：

- `server/templates/js/components/DocRelated.js` 的 API 字段 `suggestions`（7 处，语义 = 关联建议 `{path, links, suggestions}`，与提案区无关）
- `server/vault/db/graph_sql.py:408`（privacy-endpoint suggestions，英语用法）

新前缀 `proposals/`：`server/core/constants.py` 的 `PROPOSALS_DIR` 值 `"suggestions"` → `"proposals"`（常量名不变；`services/proposals.py` 同名再导出不变）。relpath 格式不变：`proposals/YYYY-MM-DD_<type>_p<id>.md`（仅前缀替换，格式约定保留——它是卡片寻址串，非文件）。

## 2. 数据迁移（ledger）

**迁移面（2026-12-07 实测核实，极小）**：唯一持有者 = `proposals.relpath`（93 行，最新 p94 当日生成）。`snapshots` 含 suggestions 路径 = 0；`proposal_transitions` 走 `proposal_id` 外键（无 relpath 列）；`egress_log.path` 为文档路径，无关。

- 新幂等迁移 `rename_proposal_relpaths(conn)`，落 `server/vault/db/migrate_ledger.py`（与 `migrate_ledger` / `promote_sessions` 同文件）：
  `UPDATE proposals SET relpath = 'proposals/' || substr(relpath, 13) WHERE relpath LIKE 'suggestions/%'`（前缀 `suggestions/` 长 12，substr 自 13 起）；二跑 0 行。
- **双入口同站位**（sessions 升格铁律同款）：`server/main.py:221-222` 与 `server/mcp_server.py:393-394` 在 `promote_sessions` 之后各追加第三调用。
- 恢复演练面不变：演练只碰 index.db；本迁移在 ledger 侧、幂等、按机器。
- **历史记录不回改**：notifications JSON、sessions 消息文本保留旧 relpath 串原样——权威数据只动 `proposals.relpath` 一列。

## 3. 磁盘清理（顺序承重）

- 4 个遗留文件（`2026-10-21_entity_index_md-vault.md`、`2026-10-21_summary_95903de5.md`、`2026-10-24_correction_todo-filetree-menu-fixed.md`、`2026-10-24_summary_filetree-context-menu-layering.md`，v1 时代产物、未入 ledger、类型词表已废）直接 mv 进 `.trash/<batch>/`——机器区尸体，不走工作台回收台账（不记 change_log 行；`.trash` 已排除于一切索引/扫描面）。
- **顺序承重：先清盘（本节），后摘排除（§4）**——否则遗留文件先被索引成用户内容。
- 目录消失后 `EXCLUDED_INDEX_DIRS` 从 `{PROPOSALS_DIR, "index"}` 缩为 `{"index"}`（常量名不变，成员减一）。

## 4. 代码除名（server/ + templates/ 实测 63 处 / 31 文件，按性质分类）

- **gate 删除**：`server/agent/policy.py` 的 `SuggestionsGate` 整体删除，`VAULT_GATES = (PrivacyGate,)`。不变量对象已消失（区死 + 前缀改，提案通道 ledger-only 且无磁盘投影）。残余风险备案：模型若幻觉写 `proposals/x.md` 会造出真实目录阴影卡片命名空间——除名后代码/提示词/工具描述无此词、写需 ask 确认，概率≈0，接受；「是否冻结退役区」由 spec-2 机器区 gate 一并议。
- **常量自动跟随（机制不动，仅值变）**：`proposal_records.py:72` relpath 生成、`memory.py:96` 卡片地址校验、`privacy.py:49` `_RESERVED_FIRST`（新值进保留名单，护住命名空间不被隐私目录遮蔽，有意为之）。排除集**不自动跟随**——`EXCLUDED_INDEX_DIRS` 按 §3 摘除 `PROPOSALS_DIR` 成员缩为 `{"index"}`（`console.py` / `vault_ops.py` 注释同步改写）。
- **文案改写**：`mcp_server.py` 8 处（`McpExternalGate` 错误措辞、propose 工具 docstring）、`services/proposals.py` 模块 doc（§9-15 的 relpath 叙述）、`relatedness_rank.py:36/45` 注释、`schema.py:563` 注释（改述为历史事实：文件投影层从未落地）、`file_ops.py`、`readback.py`、`constants.py` 头注（「vault's proposal zone」→ 卡片寻址命名空间）、`server/prompts/executor.md`、`config.example.yaml` 注释、`vault_ops.py` 注释。
- **前端**：`vaultLinks.js:17-18` `EXCLUDED_TOP` 摘 `'suggestions'` 条目 + 注释改写；`api.js:438` 注释（提案 URL 示例前缀）。
- **词表**：`GLOSSARY.md` 3 处修订；`AGENTS.md` 0 提及（干净，不动）。
- **保留**：§1 所列英语用法两处。

## 5. 兼容面：无垫片（用户拍板：彻底）

旧 relpath 深链（聊天历史 / 通知 JSON 里的 `suggestions/…` 串）在精确查找下 miss——卡片仍从控制台列表页可达（`ProposalsPage` 按列表渲染，relpath 是不透明键）。否决一行垫片（查找端前缀回退）：词将留在代码里，与除名目标直接矛盾。历史聊天/通知文本不回改。

## 6. 测试（TDD）

- **存量钉重写（实测 27 个测试文件 + 3 个 functional fixture，全量清单计划阶段盘点）**，重点件：
  - `test_suggestions_literal.py`：**现成的除名钉**（card 15：扫 `server/**/*.py` 中等于 `"suggestions"` 的字符串字面量，逐文件白名单 + 期望命中数纪律「永不静默增长」）。改写为新除名钉：扫描面从「`server/**/*.py` 字面量相等」扩到 **`server/` 下全部文本文件（含 `templates/js`）中 `suggestions/`（带斜杠）的任何出现**（含注释/文案——用户口径「代码和注释里消失」；带斜杠口径天然避开 §1 两处保留的英语用法）；期望态 = 全树零命中；`migrate_ledger.py` 的迁移代码需持有旧前缀字面量 → 登记进逐文件白名单（白名单登记 = 强制评审，正是该钉固有纪律）。文件名随词改（终名计划定）。
  - `test_suggestions_validation.py`：SuggestionsGate 行为钉 → 随 gate 删除而删除（或改述为机器区口径，随 spec-2 归位）。
  - `test_ledger_migration.py`：新迁移钉落此处。
  - `test_prompt_consistency.py`：executor.md 文案钉同步更新。
  - 其余为 relpath/文案断言的机械改写：test_architecture、test_archive_proposal、test_bgagent_config、test_bgagent_notify、test_bgagent_runner、test_config、test_events、test_executor、test_invariants_v2、test_list_files_case、test_mcp_gate、test_memory_api、test_notify_tiers、test_privacy_gates、test_proposals、test_proposals_validation_audit、test_readback、test_recovery、test_relatedness_rank、test_reports_visibility、test_runtime、test_trigger。
  - `tests/functional/`：seed.py（relpath 示例）、config.example.fun.yaml（`target_dir: suggestions` fixture——已落后于活配置的角色工具面，顺带对齐新口径）、mock_llm.py。
- **新钉**：迁移幂等（首跑全量改名、二跑 0 行、旧前缀零残留）；新卡生成 `proposals/` 前缀；卡片地址端点（memory.py）按新前缀校验。

## 7. vault 侧连带（代码外）

- `~/md-vault/1-项目/md-repo/bgagent-config.md`（活项目文档）提及 suggestions/——按 vault 写入纪律不主动改，列为待办：用户手动同步，或拍板后代改。
- 历史 specs/plans 提及（10+ 文件）归档不做勘误，一律不动。
- 遗留 4 文件进 `.trash`（§3，30 天可恢复）。

## 8. 生效方式与回滚

- **生效**：服务重启（迁移在启动路径执行）；前端 JS 改动刷新即生效。本次实施不重启服务（同 2026-12-02 spec 惯例），生效留待用户。
- **回滚面**：代码整体 git 回滚；ledger 迁移为单列 UPDATE，回滚 = 反向 UPDATE（`proposals/` → `suggestions/`，同样幂等、同站位追加）；`.trash` 文件 30 天内可恢复。