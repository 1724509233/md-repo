# 报告通道纯输出修订：报告角色工具面收为纯只读（2026-12-02）

状态：用户已拍板（本文件为修订记录，非设计提案）
Todo 源：报告角色（narrator / sentinel）不再写任何文件

## 1. 修订内容

**报告角色（narrator 历史回顾、sentinel 召回诊断）的工具面修订为纯只读——不再写任何文件。**

- `config.yaml` / `config.example.yaml`：narrator `tools` 删去 `write_doc`（其余字段与 cron 不动）；config.example.yaml 的 sentinel 示例条目同步（其 tools 原带 `write_doc`，与活配置及新口径相悖，一并收为只读七件套）。
- `server/prompts/narrator.md` / `server/prompts/sentinel.md` 重写：删除全部写文件义务、目标路径（`index/reports/<alias>/`）、文件命名规格、「文件已存在先读再覆盖」幂等仪式、write_doc/list_files 核验指令、提案通道机制说明（narrator 保留 `list_proposals` 只读查询作「待你处理」栏积压/失败计数的数据单源——审计 #2/#11/#12 的数据源统一口径不变）；保留分析职能与输出结构（你的决定 / 系统动态 / 待你处理；召回遥测 / 衰减分桶 / 建议归档清单 / Query gap）。频率措辞去时间化（「每周醒来一次」→「在心跳中醒来，本轮」），**cron 未动**（日频/周频口径用户未拍板）。
- 两份 prompt 各新增「输出契约」段：末轮输出 = 完整报告正文，由框架机械捕获落 `.reports/<alias>/`（runner `_write_report` / `report_dir` 既有机制，非本次新增），角色无需也不能做任何文件写入与事后核验。

## 2. 机制依据

runner 每轮运行收口时已经机械捕获并落盘运行报告（`server/bgagent/runner.py` `_write_report_and_prune` → `cfg.report_dir` = `.reports/<alias>/`，报告正文含「## 总结（agent 原文）」= 模型末轮输出逐字）。因此提示词里的「写到哪 / 文件名 / 幂等覆盖」信息全部冗余——模型自写一份反而制造双份真相（`index/reports/` 自写件 vs `.reports/` 框架件）。

## 3. 动因（事故链）

2026-12-01 narrator 事故：提示词要求写周报文件并用工具核验 → `list_files` 对机器区失明（`index/` 在扫描面排除之列）→ 模型无法确认自己刚写的文件 → 陷入 28 轮验证死循环，最终写出坏周报。写义务 + 核验义务的组合在扫描面盲区下是结构性死循环诱饵；删除写义务即整段拆除该诱饵。

## 4. ADR-0004 修订

修订 ADR-0004「报告通道」条款：报告通道的**落盘主体从角色改为框架**——角色只产出报告正文（末轮输出），框架捕获进 `report_dir`；角色工具面不含任何写动词。ADR-0004 的其余分界线（报告角色与提案角色互斥、报告 advisory 不执行搬动）不变。

> vault 侧 ADR 文本由归档规程后续更新，本次不写 vault。

## 5. 生效方式与测试

- 活配置改动需**重启服务（或设置页保存触发 apply）**才热生效；本次未重启服务。
- `tests/test_prompt_consistency.py` 两处旧口径钉按语义更新：narrator 哨兵报告路径钉 `index/reports/sentinel` → `.reports/sentinel`；narrator/sentinel 的 `propose_*` 在场钉 → 改为「提案词汇缺席」钉（narrator 仅容 `list_proposals` 字样）。
- `tests/test_config.py` fixture 为任意样例配置（reads + write_doc 合法组合的法律层演示），与新口径无冲突，未动。
