# 外部仓库 Agent 勘误工作流设计（repo_pending 消费端）

> 2026-12-12 设计定稿（用户裁「定稿」）。法源：`2026-12-09-errata-direct-edit-design.md`（§2-4 镜像路由 / §3.2-2 repo_pending 路 / §3.6 状态机）。
> 工具描述原则对齐 vault 笔记 `3-资源/Agent工程/agent.md`（单一职责 / 描述模板 / enum 约束 / 不写死细节）。

## 1. 背景与目标

直改模型把镜像勘误路由进 `repo_pending` 队列（`executor.py:_apply_errata`：镜像区 = pin 子树 ∪ frontmatter 兜底 → vault 侧零写、修订排队仓库侧）。但队列目前**没有消费端工作流**——repo_pending 提案只能靠人工发现或账龄哨兵（`_patrol_repo_pending` 账龄告警），修订易静默沉没。

**目标**：给**外部仓库 agent**（在镜像目标仓库内运行的 MCP 客户端）一套端到端工作流：

> 列 repo_pending 提案 → 取提案详情 → 改仓库侧镜像原文 → 归档（回流）→ 自动关单。

**分工原则**：md-repo 只提供**读侧数据**（提案列表 / 详情）；修改（步 3）与归档（步 4）是 agent 侧自有能力 + 既有设施（md-archive / 巡检），md-repo 零新增写面。

## 2. 工作流（四步）

| 步 | 谁干 | 怎么干 |
|---|---|---|
| 1 列 repo_pending | md-repo MCP `list_proposals` | `status="repo_pending"` 过滤；返紧凑行 |
| 2 取详情 | md-repo MCP `get_proposal` | 返完整 payload：target / section / **section_revised** / contradiction / rationale / excerpts |
| 3 改仓库镜像原文 | **agent 自己** | 用仓库根 `archive.manifest.yaml`（src→dst 映射权威）把 vault dst 映到仓库文件 → 整节替换为 `section_revised` |
| 4 归档 | **agent 跑 `md-archive`** | repo→vault 回流 → 现有巡检检测回流命中（镜像现文 == section_revised 归一）→ 自动 `repo_pending→merged` |

- **步 3 仓库路径 = agent 侧自映**：manifest 在仓库侧（`scan_repo` 属 client/CLI/offline host）；**server 侧不做反查**——§2-4 演进位不动，server 零改动。
- **步 4 关单 = 现有巡检**（§3.2-2b 混合关单）：回流命中 → 自动 merged；archive_sha 变更 + miss → 哨兵候选；人工 → rejected（附理由）。不新造关单面。
- **账龄可见性**：repo_pending 不走 14 天过期窗（开问 7 裁决）——账龄靠哨兵暴露，本工作流不改此口径。

## 3. md-repo 交付物（要建的）

### 3.1 两个新 MCP 工具（复用 services 层，不包内部 agent 工具）

- **`list_proposals`**（MCP）：复用 `services/proposals.scan`。参数 `status` / `type` / `actor` / `since`；返紧凑行（id/type/status/actor/created/reject_reason）+ `by_status` 全量计数摘要；20 条窗（最新在前，审计 #13 保新弃旧）。**行不含 target/section/section_revised**——全文与定位字段走 get_proposal（list 不扛全文，避膨胀，errata-direct-edit:62「截断展示 = 演进位」裁决）。
- **`get_proposal`**（MCP）：复用 `proposals.record`。返完整 payload（target/section/section_revised/contradiction/rationale/excerpts）+ justification + source_refs + reject_reason。
- **不包内部 agent 工具**：内部 `get_proposal` 输出带共审框架（risk 占位 / attribution frame）——外部面不需要；MCP 原生工具直连 services 层（scan/record），输出干净。
- **接线**：同现有 MCP 工具走 `validate_tool_call`（MCP_POLICY 读边界）+ `ledger_conn`（`_mcp_propose` 已接的同一条）。只读、零写、零状态转移。

### 3.2 status 枚举单源（根治「描述漂移」）

**现状缺陷**：内部 `list_proposals` 的 status 描述是**手写枚举**——R3 改态（applied→merged、+repo_pending/conflict）时手写描述没同步 → 漏 repo_pending/conflict/merged（即「状态没写进工具描述」问题 (b) 的根因）。

**根治**：`STATUS_ORDER`（proposals.py:427，11 态键）为**单源**，import 时派生枚举：

```python
# proposals.py（STATUS_ORDER 旁）
from enum import Enum
StatusEnum = Enum("StatusEnum", {s: s for s in STATUS_ORDER})
```

- 内部 agent 工具 + 新 MCP 工具的 `status` 参数同用 `StatusEnum` → schema 直接带合法值（LLM 结构化看见）、**态零漂移**（态变枚举自动跟）。对齐 vault 笔记原则 3「受限参数用 enum，不用自由文本」。
- **严格性变化**：`status` 从 `str`（宽，非法值 → 空结果）变 enum（严，非法值 → 校验错）。非法值给明确错（比静默空结果更不易误导），合法值调用不受影响。
- 描述只留一句用法提示（查积压用 awaiting_review / 查待仓库修订用 repo_pending）——提示是静态指引、非枚举。

### 3.3 描述模板化（vault 笔记原则 2）

每工具描述含：**做什么 / 何时用 / 何时不用（交叉指向）/ 副作用（只读零写）/ 返回什么**。交叉指向：

- `list_proposals`：「查提案账本（只读）。查待人工裁决用 status=awaiting_review，查待仓库修订用 status=repo_pending；单提案详情用 get_proposal。只读零写。」
- `get_proposal`：「读单提案详情（只读）。返完整 payload——errata 的 section_revised 是修订后全文：agent 据此改仓库侧镜像原文（archive.manifest.yaml 映 vault dst→仓库文件），再 md-archive 回流归档（巡检回流命中自动关单）。列表用 list_proposals。只读零写。」

## 4. 边界与鉴权

- **只读工具**：list/get = 只读，同 MCP 现有只读面，**默认无 token**（读面刻意全库不受限——安全红线「读边界今天是刻意全库」）。
- **归档鉴权**：md-archive 走自己的 `archive.api_token`（与 server 配对），**不碰 MCP 写门**；MCP 面本工作流零写。
- **仓库路径**：agent 侧 manifest 自映；server 不做反查（§2-4 不动）。
- **关单**：巡检自动关（回流命中）+ 人工 reject——不新造关单面。
- **范围**：按**永久能力**设计（任何 pin 仓库的外部 agent 可用），不只服务 7 镜像治理批。

## 5. 测试

- **枚举派生钉**：`set(StatusEnum.__members__) == set(STATUS_ORDER)`——态变没同步即红（根治漂移，不止防）。
- **工具行为**：`list_proposals(status="repo_pending")` 只返 repo_pending；`get_proposal(id)` 返完整 payload（含 section_revised）；非法 status → 校验错。
- **只读钉**：两工具零写（无 change_log / 无状态转移 / 无 snapshot）——与「只读」声明一致。
- **端到端**（不在此重复）：vault-记忆卡作管道验收用例——见 errata-direct-edit spec T8。

## 6. 非目标

- **§2-4 server 侧仓库路径反查**：演进位不动（agent 侧 manifest 已足，server 零改）。
- **全工作流自动化**：修改（步 3）/ 归档（步 4）是 agent 侧 + md-archive；md-repo 只供 list/get 读面。
- **repo_pending 读面「修订中」提示**：§6 演进位（前置 = 用户对窗口容忍度表态），本设计不预埋。
- **新关单面**：关单走现有巡检（自动）+ reject（人工），不新造。