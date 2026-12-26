# 勘误直改模型（Errata Direct Edit）设计

- 状态：**已裁决（2026-12-10）· 返工裁决（2026-12-11）· 契约修订（2026-12-22）· 修订（2026-12-26）**——9 问全裁，详见 §9 裁决注记；2026-12-11 返工裁决（payload 冗余清理 + applied 并入 merged）见修订记录与 §3.1/§3.6；2026-12-22 替换处理契约修订（section_revised = 节正文）见 §3.3 修订记录；2026-12-26 内容卫生 + 查重闸修订（section_revised 干净终稿 + (target, section) 活跃态查重）见 §3.1 修订记录；实施计划另起
  - v1→v2：并入 oracle 独立评审全部意见（全文见 `notes/2026-12-09-errata-direct-edit-review.md`）——must-fix 6 条、should-fix 7 条、nice-to-have 4 条。结构变化：§3.3 归一对齐 archive applier、§3.4 退役清单 10 项扩至 17 项、§3.5 迁移按磁盘实扫钉 + 新增期 0 drain、**新增 §3.6 状态机节**、§9 开放问 6→9。
  - v2→裁决：并入 9 条裁决（2026-12-10）——§3.5 按立即退役重写、§3.4-1 errata_index drop、§3.4-4 面板留壳改修订历史（设计在 §5）、§3.6 TTL 不走窗 / conflict 三动作全留、§3.1 服务端抽取 + 文档级拒裁定。
  - 裁决→返工（**2026-12-11 用户返工裁决**，引用户裁；返工计划 `plans/2026-12-11-errata-payload-state-rework.md` R1–R8）：§3.1 payload 冗余清理——删 `candidate`、`contradiction` 一句话阐述矛盾点（prompt 软约束，schema 不硬校验句数）、`excerpts[].label` 必填非空、`rationale` 留；§3.6 状态合并——`applied` 删除并入 `merged`（勘误直改结局落 merged，非 applied；merged 与 summary/reminder/auto 共用，审计靠 type+change_log 区分；by_status = 11 态）；§3.5 切换时删旧 merged 勘误账本行（vault 卡文件 `index/errata/*.md` 保留）。
  - 裁决→契约修订（**2026-12-22 用户裁定**，引用户裁；实例 = 提案 #138 吞标题）：`section_revised` = 节**正文**（按设计不含标题行——目标节 `section` 字段已锁定标题，不冗余）；替换保留标题行（带标题旧载荷兼容整换）；repo_pending 回流比对两侧剥标题行后比正文——详见 §3.3 修订记录（只加修订注记，不改写历史裁决正文）。
  - 契约修订（**2026-12-26 用户裁定**，引用户裁；实例 = vault issue 2026-12-26：proofreader 就同一矛盾先后产出 #141/#143 两条近似重复 errata，双双被驳回「勘误痕迹不应进入正文」）：① `section_revised` 内容卫生 = **干净终稿**（审计痕迹禁入修订正文，溯源按形态分流 excerpts/justification）；② `(target, section)` **活跃态查重闸**（create() 单点 + readback 生成侧预防）——详见 §3.1 修订记录（只追加，不改写历史裁决正文）。
  - 证据链更正：v1 首报所引 `ec702c6` 实未落盘（工具输出伪造，评审取证抓获），重做落 `d1130a2`（详见 §1.3）。
- 日期：2026-12-09 spec / 2026-12-10 裁决 / 2026-12-11 返工裁决 / 2026-12-22 契约修订 / 2026-12-26 修订（内容卫生 + 查重闸）
- 法源关系：**取代** `2026-12-04-doc-supersession-lifecycle-design.md` §6 勘误接线全部（6.1 载体与关联 / 6.2 注入与渲染 / 6.3 target 保鲜 / 6.4 勘误计数部分）；作废 errata 消费面三提交（`5a5795c` 注入接线 / `0a43bfd` grounded lift 窄面 / `49ba404` 链回显勘误计数）+ `27d16a9`（web 勘误面）+ 共享 verdict 底座。**不受影响**：同 spec §2–§5（取代边模型 / 生产三闸 / 链回显 / invalidated）——取代机制照旧运行。**连带改述**：supersession spec §4 闸②吸收核对义务与 sentinel.md:47 的勘误卡手段引用（义务存活、手段退役，见 §3.4-8）。
- 动机一句话：卡模型七步链（提案 → 人审 → 物化卡 → 投影抽取 → 读时注入/面板 → 卡状态维护 → 重建面）每一步都是阻塞点，中间态期间读面读到错误信息；卡层重复提案账本已有的信息；维护操作（物化/关单/生命周期/命名治理）全部 ad hoc。直改模型把勘误收敛为「提案 → 人审 → 改文档」三步，落地即读面全通道见真。

## 1. 问题与证据（2026-12-09）

### 1.1 卡模型中间态病灶（本会话实证，评审逐一核实）

| 病灶 | 现场 | 根因 |
|---|---|---|
| 空面板 | web 面板展开无内容、console 零报错 | 进程/数据双中间态：旧进程 v1 schema（无 body）+ 卡提案形态（verdict=[]），全链静默降级叠加 |
| 续命管 | D9 卡永续注入一张永远修不好的正文（冻结镜像） | 无 absorbed 出口；目标在 vault 侧修不了，卡变成永久读时补丁（管家评审点 2） |
| 空头声明 | 注入块只有「已确权勘误，效力先于正文」+ 指针行，无现行值 | 8 卡皆提案形态（无「## 裁决」节），verdict 抽取为空（管家评审点 1；评审核实 read_doc.py:180-199 / console.py:380-391 双空成立） |

### 1.2 维护成本清单（全部卡层派生）

- 数据面：存量 12 卡补 frontmatter（§9-4 已做）、「## 裁决」节物化——**8 段草稿仅存会话历史、未落文件**（本设计使其作废，草稿内容转仓库侧修订素材 = 手工重建，排期计入）；关单操作（§9-4 与本次各手写一次脚本，无成文工具）。
- 治理面：命名/槽位（#73/#74 target stem 撞 index/errata/ 维护文件名 → fs 槽位探针误占 → 5 条 failed 死信；reject_reason 账本全 None 缺口）；卡正文所有权 carve-out 张力（删旧卡再重裁 vs 正文人所有——现状仅 `disposition='overwrite'` 人裁门，executor.py:408-419）；absorbed 生命周期（设计未落，管家点 2）。
- 代码面：注入接线 + 投影表 + 抽取 + web 面板 + 端点 + verdict 底座（`5a5795c`/`49ba404`/`27d16a9` 近期建成）——全部随本设计退役（§3.4，评审扩至 17 项）。

### 1.3 已验证的替代路径

D9 勘误处置 = 手工直改：仓库侧 spec §5.2 D9 定义修订（`d1130a2`）+ 修订记录 + 实施状态注记 + 待回流关单。「直改」模式已字段验证；本设计把它从手工提升为管道。

**证据链更正**（2026-12-09 评审轮）：本修订首次提交回显为 `ec702c6`，但该提交实际未落盘——工具输出伪造（reflog 无痕迹 + 目标文件 mtime 停在 Nov 14 + 自原始设计提交 `efe3841` 零变更，经独立评审取证抓获）。重做落 `d1130a2`（编辑落盘验证 + pytest 2527 绿 + git show 验物），本文件与账本（backlog/plan/spec）引用全部更正。教训：仓库写操作后必须新鲜独立读验证，回显不作数。

## 2. 概念裁定

1. **勘误 = 对原文的修订，不是对文档的侧挂注解。** 通过后把修订内容写进目标文档本身；全部读面（agent read_doc / web / 搜索 / MCP / FTS）落地即见真——零注入层、零投影层、零面板依赖。
2. **提案账本即审计源。** proposals 表（contradiction / rationale / excerpts 等证据字段，不可变原则不动；2026-12-11 返工裁决后勘误 payload 不含 candidate，§3.1）+ change_log + snapshots（原生侧）+ 仓库 git 历史（镜像侧）。卡层是提案信息的物化副本——退役。
3. **命中校验 = 节级整换**（非内文碎片 diff）：提案带节标识 + 修订后全文（现行文由**服务端提案期抽取**，§3.1）；通过时校验现行全文仍唯一命中文档 → 整节替换；**多命中（歧义）或未命中（文档已漂移）→ 零写、提案转 conflict 待人复审**（rebase 冲突语义）。**并发治理（限原生路，弱版本）**：同节两提案先后通过，第二提案的现行全文大概率因第一次落地而 miss → conflict；例外 = 第一次为 no-op 修订（section_revised == section_current，第二次仍命中 → merged，无害）。**repo_pending 路不做 adopt 期命中校验**——同镜像节两提案可双双 pending，收敛靠账龄哨兵 + 人工关单（§3.6）。无需槽位表，命中校验即原生路并发控制。
4. **镜像路由**：镜像区判定 = **pin 子树成员（archive_state.list_pins + dst_in_pin，机械且权威）∪ 归档 frontmatter 兜底**（有 archive_frozen/archive_repo 而未命中 pin → 按镜像处理，保守路由；pin 判定另覆盖「首归档前无 stamp」边缘形态）。**注意：server 侧无 manifest 反查**——archive.manifest.yaml 在仓库侧（scan_repo 属 client/CLI/offline host，archive.py:313），server 只有 pin + 归档 frontmatter 五字段（含 archive_repo 但无仓库侧路径）。镜像文档在 vault 侧**零写**——提案转 `repo_pending`（附 best-effort 提示：archive_repo 名 + vault dst；仓库相对路径 = 演进位，需 client 在 plan/apply 携带 src，是新工作非既有能力）。仓库修订落地 + 回流后混合关单（§3.2-2）。vault 原生文档由 executor 通过即改。
5. **人审闸门权重升级**：写权限从「造卡（机器区，读时补丁）」升级为「改文档（用户内容）」——通过即授权直改。**审阅质量实质提升**：审阅对象从「候选描述 + 指针」（方向）升级为「逐字节替换文」（成品，section_revised 即落盘文）。防改坏靠四重门（人审 + 命中校验 + TOCTOU 复核 + 快照/audit），非单点（红线 8：快照是兜底不是第一道防线）。
6. **镜像勘误 = 异步修订队列（模型性质，用户需有意识接受）**：7/8 存量目标是镜像、vault 主体是仓库镜像——直改模型下每一条镜像勘误都必然走 repo_pending，窗口期内读面是**彻底盲读**（卡模型补丁层哪怕健康时至少给出现行值；「修订中提示」明确不预埋）。窗口长短 = 仓库侧行动速度；哨兵供账龄使其可见。这是直改模型为 simplicity 付出的**结构性代价**，不是偶发窗口（§6 首条）。**裁决（2026-12-10）：立即退役 = 接受此窗口**（现行注入本是空头声明、无现行值，损失有限；真覆盖靠并批修订落地，§3.5）。

## 3. 模型

### 3.1 提案 schema（propose_errata 扩展；服务端抽取形态）

提案输入（**2026-12-11 返工裁决**：删 `candidate`——结果 payload 字段集 = `{target, section, section_revised, contradiction, rationale, excerpts:[{path, quote, label}]}`）：

- `target`：目标文档路径
- `section`：节标识（标题文本；**不是**现行全文转录）
- `section_revised`：修订后全文（通过即应用文本）
- `contradiction`：一句话阐述矛盾点（**prompt 软约束——schema 不硬校验句数**）
- `rationale`：留（人审材料/依据）
- `excerpts`：≥2——「单摘录是断言不是矛盾」纪律不变；每项 `{path, quote, label}`，`label` **必填非空**。证据与人审材料、审计源不变。

**section_current = 服务端提案期机械抽取**（开问 6 已裁——服务端抽取）：propose_errata 用**与命中校验同一套 span 逻辑**从目标文档抽取该节现行全文存入 payload；找不到/歧义 → **提案期结构拒**（schema 闸）。一举消灭「agent 转录漂移 → conflict 风暴」整类 miss（LLM 长文逐字转录是最不可靠操作，旧模型 excerpts 只用短摘录即此因），顺带解决 read_doc 截断致 agent 读不全节，且抽取与校验单实现。

**文档级勘误（section 空）= 提案期拒**（开问 9 已裁——不支持）：旧 schema 允许空 section（文档级卡）；新模型显式不支持，转取代/重写通道——语义损失有意识接受。

语义注记：一提案 = 一节修订（多节勘误 = 多提案，粒度同卡槽键时代）；应用文本以 `section_revised` 为准（`section_current` 服务端抽取，非 agent 提供）。`candidate` 已删（2026-12-11 返工裁决）——其「读时补丁内容 / agent 草案解法描述」语义随卡模型退役。

payload 注记：整节双文（section_current + section_revised）→ list_proposals/回读注入膨胀——不可变审计源，接受；截断展示 = 演进位。

**修订记录（2026-12-26 用户裁定——内容卫生 + 查重闸；实例 = vault issue 2026-12-26：proofreader 就同一矛盾（某笔记 §5 记 63.0 vs 库内官方口径 61.8）先后产出 #141、#143 两条近似重复 errata，双双被驳回「勘误痕迹不应进入正文」——暴露两个系统性 bug：同 (target, section) 活跃提案无查重拦截；section_revised 的「干净终稿」语义未在工具契约面约束，模型把审计痕迹写进了修订正文）**：落地两条（只追加此记录，上文历史裁决正文不改写）：

- **`section_revised` 内容卫生 = 干净终稿（Bug B 修法）**：修订后目标节全文仅含通过即应用的终稿文本——不得含勘误叙述、日期戳、来源争论、「原记 X」类审计痕迹（adopt 期执行器直改的是用户正文，审计痕迹入正文即污染）。**溯源按形态分流**：逐字摘录进 `excerpts`（{path, quote, label}），来源叙述/对账结论进 `justification`（顶层参数，终审正文）；`contradiction` = 矛盾陈述一句话、`rationale` = 判断依据；日期戳与勘误元叙述不进任何字段——提案账本自带 created_at + 状态流转承载审计，字段不复述。**落点 = 工具契约面**（模型每请求必见，非角色提示词）：`server/agent/tools/propose_tools.py` ProposeErrataArgs.payload 描述 + `server/mcp_server.py` propose docstring 同款一句；proofreader.md 不动（其字段结构描述与工具契约不冲突，避免双源漂移）。边界备案：schema 不硬校验内容卫生（与「contradiction 一句话 = prompt 软约束」同一裁决口径）——契约面教学，人审兜底。
- **`(target, section)` 活跃态查重闸（Bug A 修法，errata 专属，事前预防）**：
  - **单点**：`server/services/proposals.py::create()`——type=="errata" 时扫非终态提案，(target, section) 相同 → `ValueError`（错误串含既有 #id + status + target + section，给出可行动出路：resolve（adopt/reject）或 wait for verdict）。MCP（`_mcp_propose`）/ agent（`_ProposeToolBase._execute`）双通道经既有 ValueError→Error 路径透传，**勿逐通道改**；实现 = 既有 `scan(conn)` 全量 + Python 过滤（ledger 小；「具名函数不裸 SQL」纪律，不加裸查询）。
  - **判据**：`target` 精确字符串匹配（路径已规范）；`section` 经 `vault/orchestration/errata_span.py::norm_heading_text` 归一后比对——与命中校验同一单一源（「## 五、X」vs「五、X」判同节；前缀剥除，查重按文本不按级别）。层序：services→vault.orchestration 合法（architecture 钉只禁反向）；严禁 import agent/bgagent（services→agent 是禁止边）。
  - **活跃集 vs 终态集**：拦 = 非终态 pending/processing/adopted/awaiting_review/conflict/repo_pending（单源常量 `ERRATA_DEDUP_BLOCKING_STATUSES`）；不拦 = 终态 merged/rejected/expired/failed/malformed——**驳回/终态化后再提放行**（否则 vault 侧修正永远进不来）。expired 虽有 revive 出边（→ awaiting_review），查重语义按终态对待：revive 是人审动作，过期件不锁同节新提案。
  - **生成侧预防（readback 回读）**：`server/bgagent/readback.py::_build_proposal_section` 在既有 actor 过滤循环内逐条列出本角色开放态 errata——`- 未决勘误 #N [status]: <target> §<归一节> — 同节勿重提`（top N=READBACK_TOP_N + 截断标记，仿 failed/rejected 模式；活跃集与硬闸同单源）。consolidator 无 errata 动词 → 天然列不出、零噪音。跨 actor 重复由硬闸兜底（错误串点名既有 #id）。
  - **与旧容器的关系**：§2-3/§3.6「repo_pending 路不做 adopt 期命中校验——同镜像节两提案可双双 pending」的容忍被本条在**创建闸**收紧（第一条活跃期间同节第二条提案不再成立）；adopt 期命中校验的缺席不动（原生路 conflict/TOCTOU 治理不变）。scan→insert 非原子窗口为已知边界（本闸是事前预防不是并发锁，跨进程双写同节仍由命中校验/人审兜底）——演进位。

### 3.2 通过时应用（executor adopt 分支，取代 `_merge_errata`）

```
adopt(errata):
  0. 目标探测：
     归档区（4-）→ 提案期已拒（「归档区不做勘误」裁决不变）；
     镜像区 = pin 子树成员 ∪ frontmatter 兜底（§2-4）→ repo_pending 路；
     原生 → 直改路。
  1. 直改路（原生）：
     a. 读文档 → 归一（§3.3，对齐 archive applier normalize_text）
     b. 命中校验：section_current 归一后在文档中唯一命中该节？
        多命中（歧义）/ 未命中 → 零写 → status=conflict（待人复审，动作集 §3.6）
     c. TOCTOU 防护（循 rejected_toctou 先例，archive.py:537-545 声明值重算）：
        写前记文件声明值（hash）→ atomic_write 前重读比对；
        不一致（文档被并发修改）→ 零写 → conflict
     d. 命中且稳定 → snapshot pre-image → atomic_write 整节替换
        （span = [标题行, 最后命中行]，周围空行原样保留，§3.3）
        → ledger.register 前置归因（batch_id=`proposal:<id>`，run_id 已在提案行）
        → watcher 记账 → status=merged
  2. repo_pending 路（镜像）：
     a. 零写 → status=repo_pending（附 best-effort 提示：repo 名 + vault dst）
        adopt 期零命中校验（§2-3 明示——镜像现文与路由无关）
     b. 落地信号（混合关单，§3.6）：镜像 archive_sha 变更（建单后 sha 变 = 仓库动过）
        + 回流文命中 section_revised → 自动关单 merged；
        sha 变而 miss（人改写措辞/改标题）→ 哨兵候选 + 人确认关单；
        长龄无动静 → 哨兵账龄提醒 + 人工关单出口（人 reject 附理由 → rejected 终态）
  3. 写全部走既有 snapshot + change_log + watcher 管道：FTS/segments 自动跟随，
     无新投影表、无重建面增量、无「卡状态变更」步。
     （watcher 递归安全：直改目标是用户文档，抽取钩子门控在 index/errata/ 路径，
     不会被自己的写触发——errata.py:132）
```

**写纪律（通道正确性，评审更正）**：executor 通道 = `ledger.register` **前置**归因 + watcher 记账（AGENTS.md「写入与审计」；现有 `_merge_errata` executor.py:491 即 register-before-write）。`ledger.record` 是 agent 工具/web 直写的写后同步 API，**本通道不用**（v1 伪代码此处用错，评审抓获更正）。batch_id 槽位只有一个——取 `proposal:<id>`（run_id 已在提案行上）。快照 pre-image 时机：capture 先于写（循 executor.py:489-494）。

### 3.3 归一规则（机械精确，对齐 archive applier）

- **对齐 archive applier 的 `normalize_text`**（archive.py:109-118：NFC 归一 + 逐行尾空白剥除）+ CRLF/CR → LF + 节文本首尾空行剥除。对齐理由：镜像体由 applier 的 normalize_text 写入；命中校验归一若与其不一致，语义相同的修订文也可能不命中（归一不对称，评审 Q2）。
- **不做**其他归一（大小写/空白折叠/内联标记都不动）——漂移即 miss 即 conflict，宁可不换不可错换。
- **拼接边界（逐字节钉可判定化）**：替换 span = [标题行, 最后命中行]；节首尾空行剥除参与匹配，替换时文档周围空行**原样保留（不吃掉）**。测试钉：文档新文 = 原文以 section_revised 替换 [标题行, 最后命中行]，其余字节不变。
- **多命中 → conflict**：同文档两个同名节、或节文本出现多次 → 歧义规则，宁可不换不可错换。
- **标题级别漂移**（`## A`→`### A`）= miss = conflict——**有意行为**（标题行是节标识的一部分）。

**修订记录（2026-12-22 用户裁定——替换处理契约修订；实例 = 提案 #138：无标题 revised 整换后「## 索引」标题被吞，文档已人工恢复）**：用户裁定原话要义——「修订全文不带标题是合理的，因为目标节已经锁死了标题，不需要冗余，问题出在替换处理上」。落地四条（只加此注记，上文历史裁决正文不改写）：

- **`section_revised` = 节正文，按设计不含标题行**——目标节的 `section` 字段已锁定标题，修订文重复标题即冗余（§3.1「修订后全文」的形态解释以本条为准：全文 = 节正文全体）。
- **`replace_section` 替换语义双形态**：① revised 首行是标题行且经 `norm_heading_text` 归一后等于 span 标题 → **维持整换** [标题行, 最后内容行]（带标题旧载荷兼容，避免双标题）；② 否则（body-only）→ **保留标题行 + 标题后紧邻空行结构**，只把 [标题行之后…最后内容行] 换为 revised（revised 以空行开头则不另补空行；revised 空/纯空白 → 只剩标题行）。周围空行纪律不变（标题前/末行后原样保留，本节逐字节契约）。形态判定单一源 = `revised_carries_heading`（`errata_span.py`）。
- **repo_pending 回流命中比对对齐（混合关单巡检）**：节文抽取含标题行而 revised 契约是正文 → 旧比对（节文 == revised 归一）对 body-only revised 永不命中、repo_pending 永不自动关单。对齐为**两侧剥标题行后比正文**（归一 + 周围空行剥除参与匹配，沿用本节 span 纪律；节侧机械剥标题 = `section_body_text`，revised 侧仅当首行标题归一后等于节标题才剥——与替换整换分支同一判定，正文自身子标题不误剥）。带标题旧载荷 revised 剥后比正文，照常命中。
- **漂移校验不动**：adopt 期 `section_current`（含标题行）vs 现文校验（§3.2-1b）是「文档自提案后是否变过」的校验，与 revised 契约无关，原样保留。

### 3.4 退役机器清单（评审 Q4 扩展——17 项）

| # | 机器 | 处置 |
|---|---|---|
| 1 | errata_index 投影表 + 抽取（orchestration/errata.py 写面） | **drop（开问 8 已裁）**：投影随消费面退役，表随退役批 drop；卡文件留盘（历史只读区）、提案账本为审计源，真要历史查询时一次性脚本再推导。重建纪律保持干净——clear-first（indexer.py:162/173 + recovery.py:257）零特例 |
| 2 | read_doc 勘误注入（§6.2 内联块 + verdict 消费 + 卡路径 grounded lift） | 退役——文档自身已正确，引用 grounding 天然对新文成立；「引现行值被判幻觉」误报类随模型消失 |
| 3 | 共享 verdict 底座 | `errata_verdict_lines` 退役；`norm_heading_text`/`HEADING_RE` 转直改节定位诊断用（留用） |
| 4 | `GET /api/errata` + web 勘误面板（`27d16a9` 全件） | **留壳改「修订历史」（开问 4 已裁）**——路由/面板容器保留；数据源改 proposals + change_log（权威源，不依赖 errata_index）；payload 改修订时间线；渲染改只读列表。逐件：路由+端点（console.py:343-392）改造、app.js errataCard computed/errataForDoc 改修订历史取数、api.js getErrata 改 getRevisions、utils/errataPanel.js 重写、EditorPane/toc.js/style.css 随改；test_errata_ui 23 钉改造重写。回程 chip 随卡视图退役。改造设计详见 §5 |
| 5 | 卡状态/生命周期（active/absorbed/关单） | 无卡即无生命周期——管家点 2 问题随模型消失 |
| 6 | 卡命名/槽位治理 | 无卡即无命名——#73/#74 撞名类消失；v2b unique-names 的勘误特定部分取消（提案架构通用部分保留） |
| 7 | **move 保鲜钩子**（`_refresh_errata_targets_on_move`，file_ops.py:59-127，apply_change 调用点 297-303） | **同批退役**——卡退役后钩子读冻结表行、改写盘上历史卡 frontmatter，死代码变活雷（评审 Q4-1） |
| 8 | **链回显勘误计数**（supersession.py:468-475 `count_errata_for_target` 消费，`49ba404`） | 消费退役 + **闸②义务改述**：吸收核对义务（生产侧，同提交文档化）在 supersession spec **§4** 不在 §6——§6 头注盖不住；「勘误卡或新文档处理」失去卡手段，须改述为「新文档处理」。sentinel.md:47 同引同步改述。**注**：v1 §7「supersession 钉续跑全绿」自相矛盾（计数钉必红），已更正 |
| 9 | **九态契约面** | 状态面返工落点（2026-12-11 裁决：repo_pending/conflict 两新态 + merged 终态语义扩展，applied 删除）：TRANSITIONS/STATUS_ORDER（proposals.py）、status_summary 零填充（by_status = 11 态）、MonitorPage 3×3 九态格、ProposalsPage STATUS_LABEL/FILTER_STATUSES、reminders._STATUS_ZH、rail 徽标（app.js badgeParts）——产品面见 §3.6 |
| 10 | **prompts 四件** | proofreader.md 整契约重写（「原文永不改」铁律反转 → 提案期只给节标识 + 修订文、现行文服务端抽取；candidate 删除、contradiction 一句话软约束、excerpts.label 必填——§3.1 返工后契约）；sentinel.md（§6.3 勘误保鲜巡检整节作废 + 闸②改述）；executor.md:5（「五个 handler 落地到机器区」——errata handler 不再写机器区）；narrator.md:16（顺手） |
| 11 | **GLOSSARY 三条** | errata 词条（139-141 整条重写）；矛盾批注员/proofreader 词条（88/92，「原文永不改」反转）；取代边词条（162，吸收核对引勘误卡改述） |
| 12 | **AGENTS.md** | 「写入与审计」新增 executor 直改纪律行（新写通道：executor 写用户内容、register 前置、快照、TOCTOU 复核）——经 context-docs 注入 agent 上下文，准确性承重（评审 Q4-7） |
| 13 | **测试面全清单** | 46 个测试文件提及 errata/勘误——重点：test_errata_web（23 例）、test_errata_wiring、test_executor_errata_reject、test_executor、test_memory_api（by_status 形态）、test_proposals_validation_audit、test_invariants_v2、test_readback、test_machine_zone_ui、test_web_ui_audit、architecture_baseline.json（R3 重登记）、functional/seed.py。实施规划须全枚举（v1 只点名四类，工作量估算翻倍起步，评审 Q4-8） |
| 14 | index/errata/ 卡文件 | **磁盘实扫 = 16 个 .md** = 8 活跃卡（有 target）+ 6 已关卡（无 target）+ 2 维护文件（AGENTS.md/README.md，#73/#74 槽位探针随件）——v1「14 卡文件」凭记忆、按实扫更正（评审 Q2）。迁移完成后历史只读区（处置 = 历史区保留，§3.5） |
| 15 | 5 条 failed 提案 | 终态不动（照旧） |
| 16 | MachineZoneGate / 写门 | 不动（index/ 守护不变——卡目录转为历史区） |
| 17 | 提案审核面（ProposalsPage） | payload 通用渲染自动带出新字段，不专造面 |

### 3.5 存量勘误处置（立即退役，开问 1 已裁）

**退役批（一批，无长迁移期）**：新管道代码（§3.1–3.3 + §3.6 状态机面 + 哨兵账龄）与卡机器退役（§3.4 全量 17 项 + 2026-12-04 spec §6 头注「勘误部分已由本 spec 取代」+ §4 闸②改述 + GLOSSARY/AGENTS/prompts 同步 + 账本同步）同批落地——**不等 8 卡迁移完**（开问 1 已裁：立即退役）。批前**期 0 drain**：在途旧形态 errata 提案（awaiting_review/adopted）在新 handler 下必结构 ValueError → failed，切换前查在途量、逐条裁决（旧模型 adopt 或 reject 终态化）后再切。

**切换清理（2026-12-11 返工裁决）**：switchover 时删除旧 merged 勘误账本行（proposals 表存量 errata 行，R7 数据操作、随部署执行）；vault 卡文件 `index/errata/*.md` **保留**（历史只读区，处置不变）。

**校正覆盖断档（接受）**：退役后 7 镜像勘误 + D9（待回流）读面零注入覆盖。现行注入本是空头声明 + 指针（皆提案形态、无现行值），损失有限；真正校正覆盖来自仓库侧修订落地 + 回流（开问 3：并治理批）。用户裁立即退役（2026-12-10）接受此窗口（§2-6 模型性质）。

**存量 8 勘误处置**：

- **D9**（recall-data-chain §5.2，仓库侧已修 `d1130a2`）：回流（md-archive 手动，时机用户裁）+ 卡关单（框架脚本摘 frontmatter）——人工跟踪（backlog #96 残余不变）。
- **7 镜像**：backlog 人工跟踪 → 并治理批（开问 3 已裁——同 `d1130a2` 形态，仓库原文修订 + 回流，可一次会话收）→ 逐张卡关单。**8 段「裁决节」草稿仅存会话历史**（起草未执行、未落文件）——转写为仓库修订素材是手工重建（从卡正文 + `待办/2026-12-09-errata-候选裁决表.md` 重derive），排期计入。
- **1 原生（vault-记忆，「MOC 重建 33→13」单行）**：**新管道验收用例（开问 2 已裁）**——propose_errata（服务端抽取验 section_current）→ 用户审 → adopt → executor 直改（验命中校验/TOCTOU/register/snapshot/watcher 全链）→ 卡关单。此卡兼作管道 field 验收：唯一 vault 原生目标，走通它 = 直改路在真实文档上的端到端验证。

**无 target 8 文件处置**（6 已关卡 + 2 维护文件）：历史区保留（不动，与 §9-4 历史区文化一致）；清理需另行裁决。

**关单工具**：一次性脚本或小型关单工具（摘 frontmatter 块转惰性、正文逐字节不动、幂等）——§7 迁移钉。

### 3.6 状态机（两新态 × 九态契约面；2026-12-11 返工裁决——applied 并入 merged）

> **2026-12-11 返工裁决**：勘误直改结局落 `merged`（非 `applied`——`applied` 态删除并入 `merged`）；`merged` 与 summary/reminder/auto 共用，审计靠 type + change_log 区分；by_status = 11 态（原 12 键减 applied）。本节为**逻辑视图**（人审 adopt 跳与 executor 结局压缩为一跳）；代码 TRANSITIONS 为两段式映射（awaiting_review→adopted→结局），实施见返工计划 R3。

**新态语义**：

| 态 | 语义 | 出口 |
|---|---|---|
| `merged` | 共用已落地终态——勘误直改落地（原生命中 / 镜像修订回流命中关单）+ summary/reminder/auto 采纳落地 | 终态 |
| `repo_pending` | 待仓库侧修订（镜像路，零写） | 命中/archive_sha 落地 → merged（自动）；人工关单 → rejected |
| `conflict` | 命中校验失败/歧义/TOCTOU，待人复审 | re-adopt → merged 或仍 conflict；reject → rejected；rebase → 新提案（旧留 conflict） |

**TRANSITIONS 增补**（proposals.py 同形态扩展；逻辑视图）：

```
awaiting_review →(adopt·原生·命中且稳定)→ merged
awaiting_review →(adopt·镜像)→ repo_pending
awaiting_review →(adopt·原生·多命中/miss/TOCTOU)→ conflict
awaiting_review →(reject)→ rejected                      [既有，不变]
repo_pending    →(回流命中 section_revised)→ merged      [自动关单]
repo_pending    →(人工关单·附理由)→ rejected
conflict        →(re-adopt)→ merged | conflict           [重跑命中校验]
conflict        →(reject·附理由)→ rejected
conflict        →(rebase)→ 旧提案留 conflict，人另起新提案  [不可变原则]
```

**TTL 策略**（开问 7 已裁——不走窗）：`repo_pending`/`conflict` **不走** expire_overdue 的 14 天自动窗——真勘误不应静默消失；`merged` 终态无 TTL 需求。账龄可见性 = 哨兵提醒（repo_pending 长龄 + conflict 长积）+ 人工关单出口。

**九态格/徽标产品面**：
- 显示族映射（最小面改动）：`merged` 并入「已处理」显示族（与 adopted 同族形态——原 applied 落位，2026-12-11 裁决由 merged 承接）；`repo_pending` + `conflict` 并入「待人」显示族。MonitorPage 3×3 九态格不变（新态不占独立格，归族格显示）。
- **rail 徽标语义更新（必须）**：需人参与 = 待审 + failed + **conflict + repo_pending**（app.js badgeParts）——conflict/repo_pending 都是需人态，不入徽标 = 静默沉没（评审 Q1 隐藏成本②）。
- 备选：新造「修订」列（3×3 → 扩格）——产品契约变更，需另裁（非目标，§8）。
- STATUS_ORDER/by_status 零填充/ProposalsPage 标签/reminders._STATUS_ZH：同批登记，by_status = 11 态（原 12 键减 applied；repo_pending/conflict 保留、merged 语义扩为共用终态）；实施时从 proposals.py 实列枚举，spec 不列状态清单防漂移。

**conflict 动作集**（开问 5 已裁——三者全留）：人对 conflict可做三件事——reject（附理由终态化）/ re-adopt（重跑命中校验，文档可能已漂回或自愈）/ rebase（另起新提案，旧提案留 conflict——不可变原则下 rebase 只能是新提案）。

**repo_pending 人工关单出口**（评审 must-fix #5）：长龄或人判「仓库侧不修」→ 人工 reject（附理由——reject_reason 账本缺口〔5 条全 None〕同形修复，关单动作必须落理由）。

## 4. 生产四闸（修订）

| 闸 | 内容 |
|---|---|
| ① 结构闸 | propose_errata 校验：target/section_revised 非空 + **节标识可机械抽取**（服务端抽取成功，§3.1 开问 6 已裁）+ **文档级拒**（section 空 → 拒，开问 9 已裁）+ excerpts≥2 + schema（pydantic L1 同形态） |
| ② 人审闸 | adopt/reject（不可变原则不动）；**通过 = 直改授权**——审阅对象 = 逐字节替换文（成品），写权限升级、权重相应加重 |
| ③ 命中校验闸 | 节级整换；多命中 → conflict；miss → conflict；TOCTOU 复核（§3.2-1c）——宁可不换不可错换 |
| ④ 写面闸 | 镜像区 repo_pending 零写；原生走 snapshot + **register 前置** + watcher（可回滚可审计）；归档区目标提案期拒（「归档区不做勘误」不变）；invalidated 目标允许提案但人审应多拒（文档已失效，节级修订意义不大） |

## 5. 消费面

- **agent/web/搜索/MCP**：读文档 = 读真相——零注入、零面板、零投影依赖。管家点 3「搜索命中裸奔」问题随模型消失：文档本身已修订，FTS 经 watcher 跟随，无需另做搜索面标记谓词。
- **grounded/D9**：证据集 = 文档文本自身；写侧路径扩展（`d1130a2` spec 已裁决、实施待落）与卡层无关，照旧与 v3 引用身份匹配置换同批。
- **修订审计**：proposals 表（不可变）+ change_log + snapshots + 仓库 git（镜像侧）——全通道可查，不新造面。
- **修订历史面（改造保留，开问 4 已裁）**：`GET /api/errata` 路由 + 面板容器保留，改造为「文档修订历史」只读面——数据源 = proposals（type=errata，终态 merged / repo_pending→人工关单）+ change_log（直改行，归因 batch_id=`proposal:<id>`），**不依赖 errata_index（已 drop）**；payload = 修订时间线（时间 + 节 + 提案 id + 一行摘要）；渲染 = 只读列表（EditorPane 注入位保留）。用途：让读者看见「本文档有过这些勘误修订」（审计可见性），非侧挂补丁。回程 chip 随卡视图退役；修订历史面移动端回程 chip 实施时按需改造。

## 6. 边界备案与演进位（修订）

- **镜像旧文窗口 = 模型性质**（§2-6）：镜像勘误 = 异步修订队列，非即时校正。repo_pending 期间 agent 读镜像是**彻底盲读**——卡模型的读时补丁兜底被撤，**这是直改模型为 simplicity 付出的结构性代价**（非偶发窗口；评审 Q1 低估①更正）。窗口长短 = 仓库侧行动速度；哨兵供账龄使其可见。**裁决（2026-12-10）：立即退役 = 接受现窗口**。演进位（不预埋）：长龄 repo_pending 给读面挂轻量「本节修订中」提示（非完整卡）——前置 = 用户对窗口容忍度表态。
- **读时证据附录损失**：卡模型的矛盾摘录/依据随注入块进 agent 上下文；直改后 rationale 只在提案账本，读面不可见——接受的成本，明示之（评审 Q1 残余优势②）。若读面需要证据 = 重开注入层，违反本设计初衷。
- **爆炸半径不对称**：卡模型机器永不碰用户内容；直改碰。「改坏用户文档」是新增失败类——四重门缓解（人审成品口径 + 命中校验 + TOCTOU + 快照可回滚），但须显式承认（评审 Q1 残余优势③）。
- **payload 膨胀**：整节双文 → list_proposals/回读注入膨胀——不可变审计源，接受；截断展示 = 演进位（评审 nice-to-have #15）。
- **修订历史面板**：**改造保留（开问 4 已裁）**——见 §5 改造设计；不再是演进位。
- **卡目录处置**：index/errata/ 历史只读区——留（§3.5）；清理另裁。
- **v2b unique-names**：卡命名消歧随卡退役收敛；提案架构通用项保留。

## 7. 测试面（钉清单，修订）

- schema 钉：新字段校验（excerpts.label 必填非空；contradiction 句数不硬校验——prompt 软约束；candidate 已删——旧形态带 candidate 的存储 payload 读取不炸，extra 容差）；**服务端抽取钉**（抽取成功存入 payload / 找不到节拒 / 歧义拒）；**文档级拒钉**；旧形态 payload → schema 拒（兼容性断裂是刻意的，钉死拒形）。
- 命中校验钉：命中 → 整节替换（**逐字节钉**：文档新文 = 原文以 section_revised 替换 [标题行, 最后命中行]，周围空行不变）；**多命中 → conflict 钉**；miss → conflict；归一钉对齐 archive normalize_text（CRLF/NFC/逐行尾空白/首尾空行四形态）。
- **TOCTOU 钉**：校验→写之间文档被并发修改（声明值不符）→ 零写 + conflict。
- **状态机钉**：转移合法性（awaiting_review→merged/repo_pending/conflict；repo_pending→merged 自动关；conflict→re-adopt→merged|conflict/reject；人工关单→rejected 附理由）；by_status = 11 态零填充契约更新同步（applied 删除）；徽标语义（需人参与含 conflict/repo_pending）。
- **并发治理钉（弱版本）**：原生路——同节两提案先后通过 → 第二必 conflict（no-op 修订例外）；repo_pending 路——adopt 期零校验明示钉（可双双 pending，账龄哨兵可见）。
- **写纪律钉**：ledger.register 前置（归因 batch_id=`proposal:<id>`）；watcher 恰记账一行；pre-image 可回滚；FTS 跟随。
- 镜像路由钉：**pin 子树成员判定** + frontmatter 兜底均路由 repo_pending + 零写 + best-effort 提示正确；原生 → 当场改；归档 → 提案期拒；invalidated → 允许 + 审核提示。
- repo_pending 关单钉：回流命中 → 自动关；**archive_sha 变更 + miss → 哨兵候选**；人工 → rejected（理由落账）。
- 迁移钉：8 卡关单脚本幂等、只摘 frontmatter 块、正文逐字节不动；抽取停 + **errata_index drop（开问 8 已裁——表不进重建批，零特例）**；**期 0 drain 钉**（切换前在途旧形态提案清零）；**vault-记忆管道验收钉**（propose → 服务端抽取 → adopt → 直改 → 命中/TOCTOU/register/snapshot/watcher 全链绿 = 直改路 field 验证）。
- 退役回归：read_doc 注入退役；路由快照 errata 端点改造为修订历史端点（计数随形态，实施钉）；test_errata_ui 23 钉改造重写（修订历史面）；**supersession 钉——计数消费退役 + 闸②改述同步（v1「续跑全绿」自相矛盾更正）**；architecture_baseline R3 重登记；prompts/GLOSSARY 静态钉同步。

## 8. 非目标（显式枚举）

- 不动取代/失效/链回显机制（2026-12-04 spec §2–§5 照旧；§4 闸②改述是手段退役连带，义务本身存活）。
- 不另造修订历史面（从勘误面板壳改造，§5 开问 4 已裁——非第二个新面）。
- 不造 repo_pending 的仓库侧自动修订（仓库侧动作归人/仓库会话，vault 侧只跟踪 + 关单）。
- 不追溯改写已关单卡 / 5 failed 的 git 与账本历史。
- 不动 MachineZoneGate / 写门语义。
- 不造搜索面勘误标记（随模型消失——文档自身即真相）。
- **不支持文档级勘误**（section 空 → 提案期拒，开问 9 已裁）。
- **不重建读时证据附录**（损失明示，§6）。
- **不主动扩九态格**（显示族映射，§3.6；扩格需另裁）。

## 9. 开放问题（2026-12-10 已裁决）

1. **迁移节奏**：分期 vs 立即退役 + 人工跟踪？→ **裁：立即退役**——§3.5 重写；校正覆盖断档接受（现行注入本是空头声明，损失有限；真覆盖靠治理批落地）。
2. **vault-记忆卡**（1 原生，「MOC 重建 33→13」单行修正）：新管道 vs 手工直改？→ **裁：留着作新管道验收用例**——propose → 服务端抽取 → 审 → adopt → executor 直改，在唯一 vault 原生目标上验直改路端到端；验收过后卡关单。
3. **7 镜像仓库侧修订**：并治理批 vs 即刻？→ **裁：并治理批**——同 `d1130a2` 形态，仓库原文修订 + 回流，可一次会话收；8 段草稿手工重建计入排期。
4. **web 面板端点**：干净退役 vs 留壳改「修订历史」？→ **裁：留壳改造修订历史**——路由/面板容器保留，数据源改 proposals + change_log（权威源），§5 改造设计；test_errata_ui 23 钉改造重写。
5. **conflict 动作集**：精简 vs 三者全留？→ **裁：三者全留**——reject / re-adopt（重跑命中校验）/ rebase（= 新提案，旧留 conflict；不可变原则）。
6. **section_current 来源**：agent 转录 vs 提案期服务端抽取？→ **裁：服务端抽取**——与命中校验同一 span 逻辑单实现，消灭转录漂移 → conflict 风暴整类（§3.1）；proofreader 提示词契约随之重写（§3.4-10）。
7. **新状态 TTL**：走不走 expire_overdue 14 天窗？→ **裁：不走**——真勘误不应静默消失；账龄哨兵提醒 + 人工关单出口可见性已足（§3.6）。
8. **errata_index 表处置**：冻存 vs 可推导 vs drop？→ **裁：退役即 drop**——投影随消费面退役；卡文件留盘 + 提案账本审计源，要历史查询时一次性脚本再推导；重建纪律保持干净零特例（§3.4-1）。
9. **文档级勘误**：支持全文替换 vs 显式不支持？→ **裁：显式不支持**——section 空 → 提案期拒，转取代/重写通道（§3.1/§4 闸①）。
