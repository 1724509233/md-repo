# Spec: 召回遥测 v3——§1.5 勘误修订（原始统计，按维度，零判断）

- 日期：2026-12-03
- 状态：待评审（已并入 oracle 评审一轮，ses_dc66d630affe8eP6noxngBro87）
- 法源链：`2026-11-13-recall-data-chain.md` §1.5（框架继承，本文勘误其「信号」实现）→ vault issue `1-项目/md-repo/notes/issues/sentinel-recall-telemetry-contract-gaps.md`（2026-12-02 实录与撤回）→ commit `868cd3a`（刀2 主体分节重构，骨架继承）
- 留痕先例：`2026-12-02-report-channel-pure-output.md`（同类「修订不覆写」姿态）

## 0. 一句话

**2026-11-13 那次重构治的是「模型算数」；本次治的是「代码越权下判断」——同一个病的两个疗程。** 读面回归原始统计、按维度呈现；聚合留代码，判断出域归人。

## 1. 动机（实证，非审美）

1. **契约错位实录**（vault issue 2026-12-02）：哨兵按摘要化改造前的旧形状要料，恒空清单与「本期无需治理」两种空在报告里长得一样。
2. **误读的结构性根源**：当期三条被撤回的抱怨（demand-coverage 无量纲、consumed/CTR@5 表面矛盾、leakage 截断）全部源于「定义远离数字 + 判断混进计算」。定义已随行（defs 行，`868cd3a`）；判断出域由本 spec 完成。
3. **消费类指标的观测前提塌方**：点击记账只有三个挂钩，全在浏览器端；agent/MCP 读文档、人在 Obsidian 的阅读**均不产生任何消费事件**。「使用度」在本库原则上不可观测——凡以点击为分子的指标（consumed、CTR@5、not-consumed、demand-coverage）都是在给盲区画像。
4. **动作处方的库宪冲突**（用户裁决 2026-12-03）：「零命中→写一篇」「措辞不合→补别名」是修表象不打账的补丁思维，且违反「人消化过才能入库」库宪。遥测不配动作；分析由人批量做；哨兵只以模式为单位提建议。

## 2. 观测面能力边界（钉死，任何指标不得假装越界）

| 能力 | 状态 | 依据 |
|---|---|---|
| 失败下界（零命中计数） | ✅ 可算 | 查询账可靠——**限「真正执行过的查询」**：FTS 语法错误类失败零记账（三通道同款错误语义，账外），此类不可见¹ |
| 匹配劣化轨迹（档位爬梯） | ✅ 可算 | `recall_queries` 全量终档在场；构造含成功行（§4.1） |
| 漏检证据（leakage：引用了未召回的文档） | ⏸ 缓上 | 唯一的行为学假阴性探针；**复活条件 = 引用身份匹配修复**（路径大小写归一等，独立小刀） |
| 回答质量 verdict 计数（useful/not_useful） | ✅ 数据干净 | 纯 verdict 计数不依赖引用匹配（`feedback_stats` verdict 路）；但不在哨兵诊断面（评级面整体缓上，见下行） |
| grounded/ungrounded 引用判定 | ⏸ 缓上 | 依赖引用身份匹配（与 leakage 同一前提，同批复活） |
| 准确率（precision） | ❌ 不可算 | 需要相关性标签；唯一标签源（点击）web-only、稀疏、有偏 |
| 完整召回率 | ❌ 不可算 | 相关文档全集无人知晓（库无相关性标注） |
| 静默失败（返回一堆垃圾但 hits>0） | ❌ 盲区 | 仅点击（弱）与 leakage（强，待修）两探针可及 |

¹ 脚注入表：语法错误查询未执行故不记账——失败下界只覆盖「执行了且没找到」，不覆盖「没执行成功」。

**结论**：当前观测面 = 失败侧下界测量仪 + 一段待修漏检探针。

## 3. 设计法则

1. **计算留任，判断出域**：代码做聚合（聚组、计数、轨迹、排序、集合差），不做判断（无阈值闸门、无解读箭头、无衰减权重、无比率型信号）。
2. **LLM 只判读不重算**（§1.5 原法继承）：模型读到的仍是算好的聚合，永不扫原始行。
3. **摘要面 vs 深钻面分工**（§1.5 原法继承）：工具出紧凑聚合；全量账本在 `/api/recall/stats` 端点。
4. **单职责**（§1.5 原法继承）：召回面与回答面分器。
5. **遥测不配动作**：输出中不出现「建议写一篇/补别名」类处方；判断与建议归人（哨兵以模式为单位提案）。
6. **定义随行**：维度缩写与口径注记印在数字旁（defs 行），模型运行时读不到 spec。
7. **规模事实随行**（噪声减震）：每个列表块段头印总量与截断数（「共 N，列 M」/`(+K more)`）——总数是聚合不是判断；LLM 拿头部当全体的叙事冲动用事实对冲。

## 4. 输出面（recall_stats v3 表形）

参数：`days`（默认 30；仅管辖道/失败两块，上一等长窗并排出原始数）、`failed_limit`（默认 10）、`docs_limit`（默认 20）、`rollup`（默认开）。`half_life_days` 参数退役。

```
== Window {days}d (vs prev {days}d) ==
queries:  web 60, agent 40, mcp 20, sentinel 3        | prev: web 55, agent 38, mcp 18, sentinel 2
zero-hit: web 7, agent 1, mcp 2, sentinel 0           | prev: web 6, agent 2, mcp 3, sentinel 1

== Failed queries (共 23 个，列 top 10 by repeats) ==
4× "某查询"  web×4, 轨迹 strict→fuzzy(中), 最近 12-01 14:22
2× "另一查询"  mcp×2, 轨迹 strict→strict, 最近 11-30 09:10

== Exposure ledger (全史口径; oldest non-synthetic exposure first; never 共 412 篇，列 14 篇) ==
notes/x.md  h0 od0 syn12  clicks 0  last never
notes/y.md  h3 od1 syn0    clicks 1  last 10-02 08:11
...（至 docs_limit 行，截断处 (+K more)）

defs:     h=human(web检索) od=on_demand(agent任务检索) syn=synthetic(后台角色)
          clicks 仅含 web 端；机器读与 Obsidian 阅读不记账
          轨迹=同查询全部执行行的终档序列（含成功行，成功标"(中)"；连续同档折叠）
          曝光账为全史口径（计数与 last 均不限窗），Window 头仅辖上两块
```

### 4.1 各块规格

- **窗口基础计数**：查询数、零命中数，按来源分列，本窗/上窗两组原始数并排。不算 delta、不画箭头、不算比率。
- **失败查询账**：按查询原文（归一化小写）聚组；段头印「共 N 个，列 top M」。每行 = 重复次数（零命中次数）、来源分布、**档位爬梯轨迹 = 同归一化 query 的全部执行行终档序列（含成功行，成功终档标 `(中)`；连续同档折叠，不截断）**、最近 ts。排序：零命中次数降序，并列按最近 ts 降序。**无阈值闸门**（一次也入账）；无解读箭头。全量在端点。
- **曝光账（逐文档，兼任冷候选视图——独立 cold_candidates 工具之争就此消解）**：
  - **时间口径 = 全史**（钉死）：h/od/syn 计数与 last ts 均不限 `days` 窗；段头显式标「全史口径」，`days` 只管辖道/失败两块。
  - 每行 = 路径、h/od/syn 全史命中计数、点击数（原始数）、**最后非合成曝光 ts**（从未 = `never`）。
  - 排序：非 never 按 last ts 升序；**never 置顶，never 之间按 mtime 升序**（内容最旧者浮顶——冷候选信号最强的自然序，仍是排序不是判断）。段头印 never 总数与列出行数。
  - 宇宙 = files 表全量 − 点目录段（§5）− `index/` 机器区 − 隐私目录（`ctx.privacy`）− mtime 在 `days` 窗内的文档。
  - **宇宙过滤器是成文的领域判断，穷举于此**（与「工具不下结论」的调和：过滤器只缩小宇宙、不判冷热，每条有独立法源）：① 点目录/机器区 = 非用户知识存量；② 隐私目录 = 读边界（红线 5）；③ mtime 窗内 = 新写/活跃不误入（编辑≠检索需求，但窗内编辑者判冷必假阳）；④ **entities 豁免** = 被 `index/entities.md` 引用为出处的文档不入列（查询时解析该文件，百行级；链接图不含机器区，不改图。**引用形态实测定型（2026-12-03 实地核查）**：entities.md 无 wikilink，引用为字段行 `- source: <vault 相对路径>` / `- 来源笔记: <路径>`——解析器按字段行提取路径，兼容 `[[...]]` 形态仅作前瞻兜底；路径归一（补 .md、POSIX 斜杠、容忍首尾空白）后与 files 表比对）——路由锚归档会瘸召回，硬豁免有先例。
  - 「是不是冷、要不要归档」= 人与哨兵对本表 + 失败查询账的批量判读，工具不下结论。
- **目录 rollup（默认开，`rollup=0` 关）**：各顶层目录的 `days` 内零曝光篇数 / 全史从未曝光篇数——批量分析的目录维度，原始计数。

### 4.2 退役清单（**范围限定：仅 LLM 读面**；人看的 UI 面不受「判断出域」法则管辖，见 §4.3；记账面全保留）

| 退役项 | 类型 | 备注 |
|---|---|---|
| CTR@5 | 比率指标 | 工具与端点均不产（端点持原始行，本就无此比率——不新增） |
| consumed 率 | 比率指标 | 同上 |
| exposed-not-consumed | 阈值信号 | 点击前提塌方 |
| demand-coverage | 阈值信号 | 概念本身可疑（agent 检索形态≠文档价值） |
| low-score 率 | 比率指标 | 读面退役；**唤醒面不动**（`scan_recall_arming` 低分谓词是事件武装机制，非读面） |
| 半衰期加权（`half_life_days` 参数、工具输出中的 human_w/on_demand_w） | 判断（喂 LLM 面） | **仅工具读面退役**；`doc_traffic` 的 `weighted` 计算保留（人面消费，§4.3） |
| 阈值常量与解读箭头 | 判断 | `REPEAT_FAILURE_THRESHOLD`、`EXPOSED_NOT_CONSUMED_HITS`、`DEMAND_*`、`→ suspected ...` 全数 |
| leakage 展示 | 缓上 | 记账保留；复活条件见 §2 |
| 评级诊断面（grounded/ungrounded 判定） | 缓上 | 记账保留；verdict 计数数据干净但同批缓上（§2 分行）；`recall_feedback_stats` 工具注册与输出暂不动（主 agent 面），哨兵白名单移除（§6） |
| readback 的 ungrounded 注入段 | 缓上 | `_build_telemetry_section` 的 ungrounded 段流向全部 propose 角色，与被缓上的判定同源同污染——**随评级同批撤下**；co_click 段保留（不依赖引用匹配） |

### 4.3 保留面

- **记账**：`recall_queries` / `recall_log` / `recall_clicks` / `recall_feedback` 四账本全部照记。
- **唤醒面**：recall 事件武装（zero-hit 信号、低分谓词）不变。
- **人面 UI 全保留**：`/api/recall/stats`（含 `half_life` 参数与 `doc_traffic` 权重）、`/api/memory/status`（MonitorPage L1 的 top-5 加权条，`memory.py:539-551` 消费 `doc_traffic.weighted`）——「判断出域」法则只管辖喂 LLM 的面，人看的 UI 戴加权眼镜合法。两块面各有回归钉（§8）。
- **骨架**：主体分节版式、defs 行、`no_data()`、`last_meta`（exposed 计数，`AIChatPanel.js` 契约）、端点深钻面。
- **`recall_feedback_stats` 工具**：注册保留（主 agent 面暂不动）。

## 5. 点目录统一排除规则

- `is_hidden_content()` 改为**段级点前缀规则**：路径任一段以 `.` 开头即隐藏。`HIDDEN_CONTENT_DIRS` 名单制废止（`.reports` 并入规则）。
- 五站位（`_iter_vault_md`、`_is_index_excluded`、`list_files`、`_legacy_rag_search`、console `/api/docs`）经单一源自动受益（已核实恰此五处生产调用）。
- 独立规则维持：`index/` 机器区排除（非点目录）；`safe_rel_path` 的 `.trash`/`.sync` 首段拒绝属写面防线，不并轨。
- 附带收益：`.obsidian` 等库内配置目录自动入隐（与 Obsidian 宿主行为一致）。
- 存量效应：旧 index.db 中已索引的点目录行（如 `.obsidian`）在重建前滞留 files 表——console 过滤器（`console.py:226`）恰好兜住，此防御纵深保留勿删。

## 6. 连锁改动

- **哨兵白名单**：移除 `recall_feedback_stats`；`recall_stats` 保留。config.yaml + config.example.yaml 同步。
- **readback**：`_build_telemetry_section` 撤下 ungrounded 段（§4.2），co_click 段保留。
- **哨兵提示词（刀4，供词后由用户落笔）**：输入节按 §4 表形重写；判冷链 = 曝光账 × 失败查询账 × 内容审读（entities 豁免已在器内）；**禁动作处方**；建议以模式为单位；退役信号不得再被引用。
- **部署排序（硬条款）**：**v3 工具与哨兵提示词同批上线（原子），或提示词先行**。禁止 v3 先上而 sentinel.md 仍引用退役信号名（「exposed-not-consumed」等）——那正是本 spec 要根治的病。
- **narrator 提示词**：哨兵报告引用方式不变（读 `.reports/sentinel/`，读写面不同轨），实现期复核措辞依赖即可。
- **测试**：`test_recall_full.py` 工具面一族按 v3 表形重写；**`test_reports_visibility.py:57` 存量钉（`HIDDEN_CONTENT_DIRS == frozenset({".reports"})`）随名单制废止改写**；点目录规则补新站位钉；唤醒面测试原样保留。

## 7. 明确不做（本 spec 范围外）

- 引用身份匹配修复（leakage/评级复活的前置小刀，独立立项）。
- 同哈希重复组信号（库卫生，人裁决；files.hash 现成，列为演进位不建）。
- schema strict=False 修复（独立批次，已有裁决「缓落单独验证」）。
- 端点面（`/api/recall/stats`）与 `/api/memory/status` 形态不动（冻结，§8 有看守钉）。
- 唤醒/武装机制不动。
- **同步推送面不经点目录规则**（写面走文件系统，`.obsidian` 等同步行为本 spec 前后不变）——「服务器收了点目录文件、索引装看不见」的裂口是既有现状显式化，非本刀引入，备案防误报。

## 8. 验收

1. recall_stats 输出仅含 §4 列举的块（`rollup=0` 时为前三块）；无比率符号（%）、无解读箭头（`→ 疑似/→ task gap` 类；**轨迹分隔符 `→` 为数据非解读，豁免**）、无阈值措辞。
2. 曝光账宇宙过滤逐项独立钉：点目录段、`index/`、隐私目录、`days` 窗内 mtime、entities 豁免；另有 never 置顶 + never 间 mtime 升序钉、全史口径钉（窗外曝光计入计数）。
3. 点目录规则五站位行为钉通过；`.obsidian` 样例入隐；`test_reports_visibility.py:57` 改写后通过。
4. 每列表块「共 N，列 M」/`(+K more)` 规模事实行在场钉（§3-7 减震器看守）。
5. 冻结面回归钉：`/api/recall/stats` 与 `/api/memory/status` 输出形态不变；`last_meta.exposed` 契约钉。
6. readback ungrounded 段撤下钉 + co_click 保留钉。
7. 哨兵白名单变更后 loader 校验通过。
8. 唤醒面全族测试零改动通过（回归护栏）。
9. （用户交付物，不入实现验收）哨兵提示词 v3 供词随 spec 附录交付，由用户落笔；部署排序条款（§6）由发布流程执行。
