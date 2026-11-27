# 实施计划：提案工具按类型拆分 + 逐类闭环（2026-11-26）

法源：`docs/superpowers/specs/2026-11-26-proposal-tools-by-type-split.md`
分支：`refactor/proposal-tools-by-type`（worktree `proposal-tools-split`）
约束：全程不触碰 9888 运行服务与其 vault；UI 变更须用户浏览器确认后才提交。

## 步骤

- [x] S0 spec 送审（oracle 对抗评审）+ 修订吸收（r1：P0×3/P1×4/P2×7 并入）
- [x] S1 后端核心：schema 模块 + 5 工具 + 注册表/别名/门控 + 工具侧测试家族（commit dfa6e07，222 测绿）
- [x] S2 执行器：reminder no-op handler + `test_executor.py` 反转钉（commit e70a510，48 测绿）
- [x] S3 周边接线：家族别名装配/判定贯通 + MCP 直连 + SettingsPage + prompts/文档/测试（18 预期红全修）
- [x] S4 console 详情分型渲染（commit b7293e9；9877 预览用户目检批准「做得不错」）
- [x] S5 全量对账（1876 passed / 1 skipped；「tools 消费点」审计过；S3 上报白名单 alias 缺口已修+补钉；expand_propose_family 收口进注册表导出面）
- [x] S6 验收清单成文，交送审人续会话
- [x] S7 relatedness 详情卡无向化（↔ + 「边不分向（来源 = 观察自的笔记）」注记；9877 实拍复核）

## 泳道划分（写域互斥）

**S1（fixer）后端核心**
- 新建 `server/core/constants.py` 追加 `PROPOSE_FAMILY`/`PROPOSE_ALIAS`
- 新建 `server/services/proposal_schema.py`（含 `RETIRED_REDIRECTS` 迁入、
  透传契约/文案契约/extra=allow/model_validator——spec §3.1 全部钉）；
  `services/proposals.py` 的 `create()` 接 title 归一 + 模块注释改写
  （退役重定向现供 MCP 消费）
- 新建 `server/agent/tools/propose_tools.py`；删 `server/agent/tools/propose.py`
- `tools/__init__.py` 注册 + `expand_propose_family` + 白名单成员校验 +
  摘 `ProposeArgs` 重导出；**同步摘 `server/agent/__init__.py:35,73`**
- 测试：`test_proposals.py`、`test_proposals_validation_audit.py`、
  `test_agent.py`（工具全集期望）、`test_invariants_v2.py`、
  `test_archive_proposal.py`（退役行为钉按新语义改写/删）
- 验证：`pytest tests/test_proposals.py tests/test_proposals_validation_audit.py tests/test_agent.py tests/test_invariants_v2.py tests/test_archive_proposal.py -q`

**S2（fixer）reminder 闭环**（与 S1 无文件交集）
- `server/bgagent/executor.py`：`_merge_reminder` no-op + docstring 改写
- 测试：`tests/test_executor.py`（reminder→merged、errors 无该行）
- 验证：`pytest tests/test_executor.py tests/test_executor_errata_reject.py -q`

**S3（fixer）周边接线**（S1 落盘后启动）
- `server/config/bgagent.py`（家族化两铁律，**错误文案字面不变**——
  SettingsPage :311 正则依赖）、`server/bgagent/readback.py`（门）、
  `server/bgagent/runner.py`（有效 tools 展开）、**`server/routes/agent.py:85`
  （主 agent 装配点接 expand——P0-1）**、`server/mcp_server.py`
  （`_mcp_propose` 直连服务层；外部签名不动；retired 重定向走 schema 模块；
  成功回执逐字；`:91-92` gate 文案勿动）、`server/agent/policy.py`
  （gate 文案）、`server/agent/tools/list_proposals.py`（Field 描述措辞）、
  `server/prompts/*.md`、`config.example.yaml`
- `server/templates/js/components/SettingsPage.js`（家族感知三判定 +
  `TOOL_CN` 5 新名）+ `server/routes/settings.py` `_meta` 增发
  `propose_family`
- `tests/functional/mock_llm.py` + `config.example.fun.yaml` +
  `tests/README.md`
- 文档索引面：AGENTS.md 架构行、README.md、server/{agent,config,bgagent,vault/db}/README.md、GLOSSARY.md
- **[S2 越域移交] `server/prompts/executor.md`「四个类型 handler」→ 五**；
  `tests/test_prompt_consistency.py::test_copy_batch_consistency`（L86 计数钉）同步
- 测试：`test_mcp_gate.py`、`test_config_legal_layer.py`、`test_readback.py`、
  `test_suggestions_validation.py`、`test_config.py`、
  `test_prompt_consistency.py`、`test_abort_signals.py`（含 verb_gate 用例
  重写为分型工具直调两态）、`test_bgagent_config.py`、`test_settings_routes.py`、
  `test_web_ui_audit.py`、ai.tools-alias 装配钉（就近文件）
- 验证：上述文件 + `pytest tests/ -q --ignore=tests/test_proposals_page.py`

**S4（designer）console 分型渲染**
- 写域仅 `server/templates/js/components/ProposalsPage.js`（如样式需要 +
  `style.css`）+ `tests/test_proposals_page.py`
- 临时端口 + 临时 vault 起预览实例截图（绝不 9888、绝不真实 vault），
  截图交用户确认后才许 commit
- 验证：`pytest tests/test_proposals_page.py -q` + 浏览器目检 5 类 + 兜底

**S5（orchestrator）对账自验收**
- 全集 grep `"propose"` 残余引用审计 + **按「tools 消费点」重跑**
  （grep `ai.tools`、`TOOL_REGISTRY[`——P0-1 教训）；
  `pytest tests/ -q` 全绿；spec↔diff 逐条核对（spec §6 回归钉清单全落）

**S6（orchestrator）** 验收清单 + 交审。
