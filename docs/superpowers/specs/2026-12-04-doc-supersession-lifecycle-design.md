# 文档生命周期 v1：角色级取代与勘误接线

- 状态：已批准（oracle 首轮评审「修订后批准」修订合入；2026-12-08 人审收口批准，oracle 二轮复审「修订后批准」两条补钉合入）
- 日期：2026-12-04
- 人审修订（2026-12-08）：取代日期字段统一 **`supersession_on:`**（两拼法与表列同名，与 `errata_on` 同族名词形；缺省 NULL，绝不造日期）；边方向钉死 source=被取代方（旧）→ target=继承人（新）；表不承诺次序（回显按 frontmatter 原序）；(source, target) 唯一去重、日期冲突取较早 + warn。细则落 §3/§5/§7/§8/§9/§11。
- 范围：**只管 A1 取代盲区**（旧版本冒充现行）。A2 权威缺位归工作流规范（superpowers + md-archive）。断言级时效（claim 级 as_of/invalidated_at）留第二层，本篇只留演进位。
- 用户裁决记录（本文承重前提，不可重开）：①消费面姿态=agent 面对 invalidated 默认排除、web 默认显示+徽标（①b）；②无时效字段=未知，**绝不拿 created/updated 冒名顶替 as_of**（②甲）；③时效判断人工专属，机器只供候选与忠实呈现，不自动推断、不批量回填；④取代≠假——被取代文档降档不剔除（部分正确且唯一的信息不可被掩盖）；⑤本期不引 document id；⑥物化勘误卡=裁决书形态，裁决先行。

## 1. 问题与证据（2026-12-04 调查）

- 曝光 top 榜被旧世代占据：`tiered-recall-design`（10-15）84 次、`memory-runtime-design` 66 次、**`reversible-automation-design` v1 与 v2.1 并存双双在榜**（38/44）；`4-归档/` 内容仍被高频召回（**该块污染的解法不在本篇，见 §10**）。
- 用户区 45%（281/622）文档 mtime>14 天但近 7 天仍被曝光；**mtime 已被 11-17 批量 touch 污染**（全库最老 mtime 仅 10-30），任何时效信号不可依赖。
- 「有据但过期」无度量：grounded 只验引用存在与一致，不验时效；反馈账仅 13 条。
- 勘误死信箱：13 errata + 8 summary 物化进 `index/` 后读面零消费；GLOSSARY 承诺的「召回时原文+勘误并列呈现（v2b 接线）」从未接线；卡零 frontmatter；merged 提案 relpath 21/21 死链；3 条新勘误槽位死锁。
- 用户实操痛点：正确文档被旧版压住，靠人凭记忆扩大搜索救援，或根本找不到。

## 2. 概念裁定

**时效性的本体是断言（claim），不是文档。** 自由文档混装静态/版本化/事件三类内容，整篇套 as_of/invalidated_at 语义不通且工程上掩盖部分正确信息。断言级时效需要锚点与断言身份——第二层领地，本篇不碰。

**与 R4 的边界（诚实措辞，防未来考古失真）**：R4 原文（需求交接 §4）为「不做取代链（superseded_by）、不做锚点存活校验」，**未区分文档级/断言级**。本篇是**缩窄 R4 的「不预埋」范围：文档级取代边解禁，claim 级取代链仍封**——立法理由变化：R4 当时判「建了表示层却没有读者」，本篇读者面（消费面四件+web）已成立；R4 是范围限定的需求交接件非宪法，本缩窄随本 spec 批准生效，需求交接件需同步注记（§9-5）。锚点同理：§6.2 的注入降级是**渲染期机械降级**，非 R4 所禁的「锚点存活校验子系统」。

文档级可成立的是**角色级取代**：「本文不再担任该主题的现行权威」。这是对角色的宣示，不是对每句真值的判决。

### 2.1 三分判别表（互斥，索引期撞车 warn）

| 形态 | 判据 | 载体 | 文档地位 |
|---|---|---|---|
| **取代 supersedes** | 有完整继承人 | 新/旧文档 frontmatter 一行，非独立文档 | 旧文档退位：降档、仍可达 |
| **勘误 errata** | 无继承人，局部陈述被推翻 | 机器区独立卡（节级旁注） | 仍是现行权威，补丁并列 |
| **失效 invalidated_at** | 无继承人且整篇主题死亡 | 文档 frontmatter（逃生门，罕见） | agent 面默认排除，曝光账除名（§5） |

冲突裁决：`invalidated_at` 与 `supersedes/superseded_by` 共存 → **invalidated 胜 + warn**（主题死了比换继承人更根本）。勘误卡不是权威，是裁决记录；卡自身不再套时效语义（推翻=人删卡/换卡，撤销即删除，无协议）。

## 3. 取代边模型

- **声明**：frontmatter 两种拼法都收，索引期归一化进同一边表。日期字段两拼法统一为 **`supersession_on:`**——名词形、无状态、不挂任何一方的语态，与 `errata_on` 同族（2026-12-08 人审裁；两名方案「新侧 `supersedes_on:` / 旧侧 `superseded_on:` 各随角色语态」被否——新文档侧写 superseded_on 读作「本文被取代」，语态翻车）：
  - `supersedes: ["[[1-项目/md-repo/specs/2026-10-25-reversible-automation-design]]"]` + `supersession_on: 2026-12-04`——**首选**，写在新文档侧（知识最热时刻顺手落）；
  - `superseded_by: ["[[...-v2.1]]"]` + `supersession_on: 2026-12-04`——兼容，写在旧文档侧（存量补标手边是哪篇改哪篇）。
  - 日期**可缺省 → NULL**（索引期缺失 warn 可见），**绝不造日期**：唯一法源是 frontmatter，表无权持有法源里没有的日期——缺省取索引日 = 每个重建周期把声明悄悄改写成重建日，投影不再忠实投影法源（mtime 已被污染、change_log 同属 index.db 缓存，皆非来源）。
  - 多值=拆分场景（一分为二）；**书写顺序=主次**，人排的序就是判断本身，机器不设权重字段；**序是法源侧语义——表不承诺次序**，回显按 frontmatter 原序读。
- **解析规则**：wikilink 目标解析走 link_parser 既有规则（全路径优先，唯一短名兜底）；target 路径归一（NFC/POSIX/补 .md）援引 telemetry v3 既有归一先例。**解析失败必须 warn 且可见**（回显+日志）——取代声明静默蒸发=A1 病复发，「静默丢弃」姿态绝不继承（related edge 前车之鉴）。
- **存储**：index.db 新表 `supersession(source_path, target_path, supersession_on)`——**方向钉死：source=被取代方（旧）→ target=继承人（新）**，「沿边走到无出边节点=现行权威」由此成立；`supersedes:` 拼法写在新文档侧，归一化时翻转。**`(source_path, target_path)` 唯一**：新侧 `supersedes` + 旧侧 `superseded_by` 指同一对的重复声明合并一行。**合并日期规则：NULL 不是竞争性日期声明**——任一侧非 NULL 取非 NULL 值；两侧均非 NULL 且不同才取**较早**（取代关系首次确立时刻）+ warn；两侧均 NULL 维持 NULL（缺省已在索引期 warn，合并不重复 warn）。取的值必来自某一侧 frontmatter，与「绝不造日期」自洽。索引期从 frontmatter 抽取；frontmatter 是法源，表是投影；`supersession_on` 缺省 NULL（回显降格，§5）。**重建面**：supersession 与 errata_index 两表属 index.db 投影，`rebuild_segments_all`/恢复演练必须同批重建（§9 迁移清单同款纪律）。
- **链读时派生**：沿边走到无出边节点=现行权威；带环检测，成环回显「取代链成环（声明错误）」——可见失败不静默。链遍历深度上限（默认 10）防爆链死循环。链语义闭合：
  - **终点被 invalidated** → 回显「无现行权威（末端已失效）」，不把死文档标成现行；
  - **多值分叉** → 全分支回显（主次序=frontmatter 书写序——表不承诺序，读法源），线性示例 `v1 → v2.1 → v3（现行）` 仅为单链特例；
  - **端点被删除** → 照 D18 先例：边留表、读面死端点过滤、回显可见标注「后继已删除」。

## 4. 生产三闸

1. **结构性**：`supersedes:` 首选新文档侧——作者在场、上下文最热。
2. **工作流**：superpowers 落 spec 前判断节点——探索期 vault 召回（既有铁律）所得影响文档清单，逐篇三分类：**整篇取代（frontmatter 落行）/ 部分失效（顺手 propose_errata）/ 不动**。判断十秒，边生在知识最热处。**取代声明的附加义务**：落行时核对被取代文档携带的已确权勘误，确认继承人是否吸收（未吸收则在新文档处理，防 §6.4 的继承人带病上岗；勘误卡手段已退役——spec 2026-12-09 直改退役批 §3.4-8）。
3. **兜底**：哨兵每轮「新到 vs 存量现行」审读继续供取代候选（六轮来一直在供，此前无出口），结案动作=补一行 frontmatter；agent 代写文档时发现高重叠前驱→当场提醒，人点头 agent 落笔（判断人出、键机器敲，同「口述落笔」先例，不违人工宣示原则）。

三道闸分工：①管「你记得」，②管「流程替你记」，③管「全忘了也有巡检捞回」。

## 5. agent 消费面（read_doc / search_docs，MCP 同源生效）

- **命中被取代文档**：回显「已被 X 取代（日期）」——`supersession_on` 为 NULL 时降格「已被 X 取代（日期未知）」，可见降级不阻塞取代与降档——+ 顺链给出 `v1 → v2.1 → v3（现行）`；结果**确定性降档**（derived never outrank 先例），**不剔除**——唯一细节仍可达。`include_superseded=false` 可显式过滤。
- **命中 invalidated 文档**：默认**排除**（工具层硬过滤，红线 4 正解——对 agent 的保护不靠提示词），`include_invalidated=true` 显式召回。
- **命中带勘误文档**：见 §6 内联注入。
- **曝光账联动（修正版，非「零扰动」）**：invalidated 文档**从曝光账宇宙除名**——v3 宇宙过滤器五条之后增第⑥条「排除 invalidated_at 文档」（独立法源=本篇，符合 v3「穷举于此」过滤器纪律）。理由：agent 曝光停而 web 曝光续会造出「h 活着、od 永冻」的怪形态冷候选，污染判冷；除名后判冷链只见真死真活。取代降档**不动**曝光账（文档仍在宇宙内正常计账）。

## 6. 勘误接线（死信箱→活线）

### 6.1 载体与关联

- 卡加 frontmatter：`target: "<目标文档路径>"` + `section: "<heading_path>"` + `errata_on: 物化日期`。**关联法源在卡本体**，proposals 表 relpath 不可信（21/21 死链）。target 归一规则援引 v3 先例（§3）。
- 索引期扫 `index/errata/` → 映射表 `errata_index(target_path, section, card_path, errata_on)`；watcher 事件刷新（卡数小，成本可忽略）。
- **槽键 = (target, section)**：同节重复裁决仍拒（v2a 原始意图保住），不同节多卡并存（部分失效常态化后的必然）。**取代旧「每目标单槽」裁决——本条随本 spec 批准生效**（批准前 v2a 单槽仍有效）。
- **所有权 carve-out**：勘误卡 frontmatter 的**身份字段（target/section/errata_on）机器保鲜可写**（move 钩子，§6.3）；**卡正文人所有**——「物化后系统只读」裁决收窄至正文，GLOSSARY 词条同批修订（§9-4）。

### 6.2 注入与渲染

- 系统本就是 segment 级索引（每段带 heading_path）→ **read_doc 把勘误块内联注入目标节之后**（补丁贴着被修内容）；web 在对应标题后渲染折叠面板。
- **锚失效降级**：节被改名/删除→注入落文末+「锚点未定位」标注——渲染期机械降档不淘汰（非 R4 所禁的存活校验子系统，§2）。卡正文保留引文摘录供人工核对锚漂移。
- **注入措辞声明效力序**：「以下为已确权勘误，效力先于正文」——数据语义传达（裁决>草稿），非提示词行为约束，不撞红线 4（评审确认此边界成立；invalidated 工具层硬过滤才是红线 4 正解）。
- **物化卡=裁决书模板**：「⚠️ 本节已过时。现行：Y（确权于日期，依据 [[Z]]）」裁决先行，原矛盾摘录降为证据附录。提案卡形态（surface 矛盾+候选值）不变，物化时收敛。
- **grounded 证据集扩展（连带必修）**：agent 引勘误现行值时，grounded 匹配器必须把注入的勘误块计入证据集——否则放大既有「引用现行值被判无事实依据」误报 bug。

### 6.3 target 保鲜（不引 id 的顶替方案）

move 的唯一写面在 ledger（`apply_change` moved 分支，relatedness 改写先例 file_ops.py:204，recall-data-chain D19 单点先例）→ **moved 落账时若勘误卡 target 指旧路径，改写卡**。**保鲜承诺如实降格**：仅「moved 记账即保鲜」；watcher 配对失败的移动（呈现为 delete+create）与文件夹级移动（watcher 无 folder 回调）**不产 moved 行、不保鲜**——与引用维护同盲区（`move-docs-dir-rename-ref-not-updated` 老病），由哨兵供料兜底，spec 不假装根治。实现约束：钩子在行变异器内做文件写（先例均为 DB 写）——卡改写前必须 `ledger.register` 前置归因（防落 `source="watchdog"` 脏行），且改写路径不得回流触发二次记账（递归安全）。卡是机器区机器所有权（carve-out §6.1），可写。

### 6.4 勘误与取代链的交界

target 被取代后卡仍挂旧文档，**继承人可能恰带被推翻的错误**。消费面：取代链回显时聚合旧节点勘误数（「v1 带 2 张已确权勘误，请核对继承人是否吸收」）；生产面：闸② 落取代行时的吸收核对义务（§4）。

## 7. web 消费面

- 结果卡/文档头徽标：「已被 X 取代（日期）」弱化色调 + 可点取代链（无日期则「日期未知」，同 §5）；invalidated 灰徽标**默认显示**（人有判断力，遮蔽是对人的阉割）。
- 「只看现行权威」opt-in 过滤开关。
- 勘误渲染：文档视图新端点 `GET /api/errata?path=` 定向返回该文档勘误卡（**定向读面，不暴露目录浏览**——不提前替机器区三件套第 3 条做决定）。

## 8. 索引与管道增量

| 面 | 增量 |
|---|---|
| 写面/入库 | **零**（frontmatter 是内容，走既有 segments/FTS 触发器管道） |
| 索引 | `supersession` 边表（方向旧→新、(source,target) 唯一去重、缺日期 NULL）+ `errata_index` 映射表 + frontmatter 抽取（解析失败/缺日期 warn）；invalidated 标记随抽取落 files 侧；两表纳入重建面 |
| **提案/执行器** | `propose_errata` payload 加 `section`；执行器 `_merge_errata` 槽位拒收重键为 (target, section)；物化卡模板加 frontmatter（target/section/errata_on）+ 裁决书正文模板 |
| 读工具 | 回显/降档/链遍历（含 §3 链语义三闭合）/两参数/勘误内联注入/grounded 证据集 |
| web | 徽标+过滤+errata 端点 |
| ledger | moved 钩子改写勘误卡 target（register 前置归因+递归安全） |
| 曝光账 | 宇宙过滤器第⑥条：排除 invalidated_at（§5） |
| 哨兵 | 提示词一行：取代候选结案出口 + invalidated 语义 |
| **文档交付物** | GLOSSARY：errata 词条修订（槽键/接线状态/所有权 carve-out）+ **新增「取代边」词条**（与 related edge/relatedness 三物并列防混）；`server/prompts/executor.md` 槽位语义同步；需求交接件 R4 注记（§2） |

## 9. 存量迁移（一次性）

1. 8 篇顶部「已被 [[X]] 取代」注记 → 人工确认转 frontmatter 字段（`superseded_by:` + `supersession_on:`）；注记无日期 → 填 NULL + 人工补裁，不造日期；**镜像区文件改仓库侧**（vault 副本改了 ≤1 周期蒸发，R19）。
2. 哨兵六轮结转的取代候选（ollama 副本、安全扫描教程副本、UI-RESEARCH 被取代件）→ 借本机制逐条结案。
3. `reversible-automation-design` v1/v2.1 并存对 → 首批拍板（v1 补 superseded_by）。
4. 13 张 errata 卡补 target/section frontmatter；3 条槽位死锁 failed 借新槽键重裁。
5. R4 需求交接件加「文档级取代已由本篇解禁」注记。

## 10. 边界备案与演进位

- **镜像区**（archive_frozen）：取代/失效声明写在**仓库侧** frontmatter，vault 镜像回灌自动带来；vault 侧手改 ≤1 周期蒸发（飞轮 R19 既有裁决）。
- **`4-归档/` 区**：依「归档区不做勘误」既有裁决（用户两次执行，建议借本篇成文进 vault AGENTS.md）免勘误管线；且「4-归档只读不修改」使声明**物理不可写**——归档区文档天然免取代/失效声明（非倾向，是既有裁决的直接推论）。**明写**：`4-归档/` 的高频召回污染**不由本篇解决**——留哨兵判冷/另行裁决（如 agent 面对归档区的默认过滤，那是须人工拍板的独立决策）。
- **演进位（不预埋）**：document uid 与锚点存活校验、claim 级 as_of/invalidated_at、类型化取代边（部分取代进索引）——全部第二层领地，T2 响钟后重议。

## 11. 测试面（钉清单）

- 边抽取：正向/反向拼法归一（**含 supersedes 拼法翻转成 source=旧→target=新 的方向钉**）、非法值容错、**解析失败 warn 钉**；**缺日期 → NULL 入表 + warn 钉**；**重复声明 (source,target) 合并、日期冲突取较早 + warn 钉**；**同对单侧有日期单侧缺省 → 取有值侧、不产生合并 warn 钉**；`invalidated_at` 与取代字段共存 → invalidated 胜 + warn 钉。
- 链遍历：正常链/无出边终点/**终点 invalidated→「无现行权威」**/成环报错/深度上限/端点删除→死端点标注。
- 消费面：取代降档序钉（derived never outrank）、回显「日期未知」降格钉、分叉回显按 frontmatter 原序钉、include_superseded/include_invalidated 参数、invalidated agent 面默认排除、web 不受排除影响。
- 曝光账：**invalidated 除名正钉**（宇宙第⑥条：invalidated 文档不出现在曝光账/判冷视图）+ 取代文档正常计账钉。
- 勘误：槽键 (target,section) 同节拒/异节允、payload section 字段、内联注入位置钉、锚失效降级到文末、裁决书模板渲染、grounded 证据集含勘误块（防既有误报回归）、身份字段机器可写/正文只读 carve-out 钉。
- move 钩子：target 改写、register 前置归因、无卡移动零副作用、递归安全。
- 冻结面回归：FTS 触发器、既有曝光账键集合（除新增第⑥条外）零扰动（既有钉续跑）。

## 12. 非目标（显式枚举）

不自动推断时效、不批量回填、不复活探针/失忆哨兵（D20）、不引 tombstone（ADR-0001）、机器永不代删用户文档（D19）、不改召回学习权重（裁决 7；本篇降档是一次性人工拍定的确定性策略，非反馈回路）、不引 document id、不给勘误卡二次时效、不做 claim 级取代链 schema（claim 级仍封，§2）、**不解决 `4-归档/` 召回污染**（§10，另行裁决）。
