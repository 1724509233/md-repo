# 实施计划：提案工具按类型拆分 + 逐类闭环（2026-11-26）

法源：`docs/superpowers/specs/2026-11-26-proposal-tools-by-type-split.md`
分支：`refactor/proposal-tools-by-type`（worktree `proposal-tools-split`）
约束：全程不触碰 9888 运行服务与其 vault；UI 变更须用户浏览器确认后才提交。

## 步骤

- [ ] S0 spec 送审（oracle 对抗评审）+ 修订吸收
- [ ] S1 后端核心：schema 模块 + 5 工具 + 注册表/别名/门控 + 工具侧测试家族
- [ ] S2 执行器：reminder no-op handler + `test_executor.py` 反转钉（可与 S1 并行）
- [ ] S3 周边接线：config 合法性层 + readback 门 + MCP 直连 + policy 文案 + prompts/config.example + 各自测试（依赖 S1 的 core 常量与 schema 模块）
- [ ] S4 console 详情分型渲染（designer；可与 S1 并行开发，提交前用户视觉确认）
- [ ] S5 全量测试对账 + 交叉审计 + 自验收
- [ ] S6 验收清单成文，交送审人续会话

## 泳道划分（写域互斥）

**S1（fixer）后端核心**
- 新建 `server/core/constants.py` 追加 `PROPOSE_FAMILY`/`PROPOSE_ALIAS`
- 新建 `server/services/proposal_schema.py`；`services/proposals.py` 的
  `create()` 接 title 归一
- 新建 `server/agent/tools/propose_tools.py`；删 `server/agent/tools/propose.py`
- `tools/__init__.py` 注册 + `expand_propose_family` + 白名单成员校验
- 测试：`test_proposals.py`、`test_proposals_validation_audit.py`、
  `test_agent.py`（工具全集期望）
- 验证：`pytest tests/test_proposals.py tests/test_proposals_validation_audit.py tests/test_agent.py -q`

**S2（fixer）reminder 闭环**（与 S1 无文件交集）
- `server/bgagent/executor.py`：`_merge_reminder` no-op + docstring 改写
- 测试：`tests/test_executor.py`（reminder→merged、errors 无该行）
- 验证：`pytest tests/test_executor.py tests/test_executor_errata_reject.py -q`

**S3（fixer）周边接线**（S1 落盘后启动）
- `server/config/bgagent.py`（家族化两铁律）、`server/bgagent/readback.py`
  （门）、`server/bgagent/runner.py`（有效 tools 展开）、
  `server/mcp_server.py`（`_mcp_propose` 直连服务层；外部签名不动）、
  `server/agent/policy.py`（gate 文案）、`server/prompts/*.md`、
  `config.example.yaml`
- 测试：`test_mcp_gate.py`、`test_config_legal_layer.py`、`test_readback.py`、
  `test_suggestions_validation.py`、`test_config.py`、
  `test_prompt_consistency.py`、`test_abort_signals.py`（审计钉段）
- 验证：上述文件 + `pytest tests/ -q -x --ignore=tests/test_proposals_page.py`

**S4（designer）console 分型渲染**
- 写域仅 `server/templates/js/components/ProposalsPage.js`（如样式需要 +
  `style.css`）+ `tests/test_proposals_page.py`
- 临时端口 + 临时 vault 起预览实例截图（绝不 9888、绝不真实 vault），
  截图交用户确认后才许 commit
- 验证：`pytest tests/test_proposals_page.py -q` + 浏览器目检 5 类 + 兜底

**S5（orchestrator）对账自验收**
- 全集 grep `"propose"` 残余引用审计；`pytest tests/ -q` 全绿；
  spec↔diff 逐条核对（spec §6 回归钉清单全落）

**S6（orchestrator）** 验收清单 + 交审。
