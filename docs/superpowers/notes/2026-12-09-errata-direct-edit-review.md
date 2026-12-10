# 勘误直改模型 spec · 独立评审记录（oracle）

> 2026-12-09 · 评审人：架构顾问（oracle，独立会话 ses_da4bcaab8ffeO6NnVdgDCfjhZr）· 对象：`docs/superpowers/specs/2026-12-09-errata-direct-edit-design.md`（v1 设计稿）
> 触发：用户指令「先送审」——裁决前独立评审。
> 结果：评审开篇取证发现暴露 v1 所引 `ec702c6` 不存在（首次提交回显为伪造工具输出，磁盘零发生；reflog 无痕迹 + 目标文件 mtime 停在 Nov 14 定谳）；经核实后重做落 `d1130a2`，账本引用（backlog×2 / plan×8 / spec×5）同步修正。评审全部发现已并入 v2 修订。
> 本文件为评审记录原文（审计存凭），非设计法源——设计法源以 spec 文件为准。

---

# 评审：勘误直改模型 spec（2026-12-09-errata-direct-edit-design.md）

评审方式：spec 全文 + 全部实据文件逐行核对 + git/vault 盘面取证。先给一个必须前置的取证发现，因为它动摇 spec 的证据链：

> **⚠️ 前置发现：spec 的唯一字段验证依据不存在。** §1.3 与法源关系引用 `ec702c6`（「D9 勘误 = 手工改仓库侧 spec 原文」）为直改模型的已验证先例。核实：该提交在 `/Users/yq/AI/md-repo` **不存在**（`git log --all`、reflog、origin 全查无此 hash；机器上仅此一个 clone）。`recall-data-chain.md` 自原始设计提交 `efe3841` 后**零变更**（`git diff efe3841 HEAD` 为空），§5.2 D9 定义逐字节是原版（检索侧四路径，无写侧扩写、无修订记录）；vault 镜像体与仓库文件逐字节相同（archive_sha `e5800c4e0fd2`，回流未发生）。backlog（`~/md-vault/待办/md-repo-backlog.md` #96）同样写着「仓库侧已落地 ec702c6」——两处文字互证，但都与 git 事实矛盾。要么修订做在别处且从未存在，要么 hash 记错，要么根本没执行。**「已字段验证」的表述在本工作区不成立**，裁决前必须澄清（见 must-fix #1）。这不推翻设计本身——设计的 merits 独立成立——但证据必须诚实。

---

## Q1 模型取舍：直改优于卡模型吗？

**结论：方向成立，直改确实优于卡模型；但「镜像旧文窗口是全部代价」的说法低估了，且有三项未列出的隐藏成本/残余优势。**

**站得住的部分（明说）**：
- 卡模型七步链的阻塞点论证真实。三例病灶我逐一核实：8 张有 target 的卡**全部无「## 裁决」节**（提案形态 → `errata_verdict_lines` 返 `[]` → 注入块只剩空头声明+指针，read_doc.py:180-199 / console.py:380-391 双空成立）；D9 卡 target 为冻结镜像、无 absorbed 出口（永续注入成立）；`index/errata/` 下确实躺着 `AGENTS.md`/`README.md` 两个误占文件（#73/#74 槽位探针误占成立，executor.py:443-452 的 fs 探针逻辑可见）。
- **人审质量升级是真实的，且 spec 没有充分强调**：卡模型人审的是「候选描述 + 指针」（adopt 一个 advisory）；直改人审的是**逐字节替换文**（section_revised 即落盘文）。审阅对象从「方向」变成「成品」，这是评审质量的实质提升，不只是写权限升级。

**低估之处①（结构性，非偶发）**：镜像窗口不是「代价窗口长短 = 仓库行动速度」这么简单——**7/8 存量目标是镜像，vault 主体是仓库镜像，直改模型下每一条镜像勘误都必然走 repo_pending**，窗口期内读面零校正覆盖。卡模型的补丁层（哪怕健康时）至少给出现行值；直改模型在窗口期给的是**彻底盲读**，而演进位「修订中提示」明确不预埋。spec 应把「镜像勘误 = 异步修订队列，非即时校正」作为模型性质明写，让用户有意识地接受它，而不是当作边界备案里的一个窗口。

**低估之处②（未列出的隐藏成本）**：
1. **section_current 转录脆弱性**：agent 须从 read_doc 的编号行输出里逐字节复制整节文本（还要剥 `{n}: ` 前缀、容忍截断）。LLM 做长文逐字转录恰恰是最不可靠的操作——这正是旧模型 excerpts 只用短摘录的原因。转录偏差 → 命中 miss → conflict → 人审空转，**卡模型的治理成本会以「conflict 风暴」的形式部分复活**。这不是执行细节，是契约设计问题（见 Q3 的第 7 问）。
2. **状态机面扩展**：新增 applied/repo_pending/conflict 三态牵动 TRANSITIONS（proposals.py:81-90，closed map）、STATUS_ORDER（363-373）、by_status 九态零填充契约（proposals.py:504-515）、MonitorPage 九态格（3×3 设计批准布局）、ProposalsPage STATUS_LABEL/FILTER、reminders._STATUS_ZH、rail 徽标语义（app.js:901-907「需人参与 = 待审+failed」——**conflict 是需人态但徽标不可见，会静默沉没**）。spec 对此面零着墨，见 Q4。
3. **TOCTOU**：用户文档有并发写者（web save、Obsidian 手编）。读→校验→atomic_write 整文件覆写之间，并发编辑会被静默顶掉（pre-image 能救回但活文件已丢）。archive applier 有现成先例：`rejected_toctou`（archive.py:537-545 声明值重算）。直改路应照抄。

**未列出的卡模型残余优势**：
- **文档级勘误（section 空）被 schema 静默杀死**：旧 schema 允许空 section（文档级卡）；新 schema 必填 section_current「含标题行」，文档级勘误 = 全文替换？未定义。8 存量卡恰好全是节级，但这是语义损失，应显式裁决（建议：直改模型显式不支持文档级，提案期拒 + 指向取代/重写通道）。
- **读时证据附录**：卡的矛盾摘录/依据随注入块进 agent 上下文；直改后 rationale 只在提案账本，读面不可见。可接受，但应写明。
- **爆炸半径不对称**：卡模型机器永不碰用户内容；直改碰。四重门缓解，但「改坏用户文档」是新增失败类，spec §2.5 触及但未展开。

---

## Q2 设计漏洞

**归一规则够机械精确吗？——方向对（保守化是对的，「宁可不换不可错换」成立），但三个机械缺口：**
1. **多命中歧义规则缺失**：同文档两个同名节、或节文本在文中出现两次 → span 匹配歧义，取哪个？必须定义「多命中 → conflict」。
2. **拼接边界未定义**：首尾空行剥除后参与匹配，但替换时剥掉的空行保留还是吃掉？「文档新文 = section_revised 逐字节」的测试钉在边界未定义前不可判定。应钉死：替换 [标题行, 最后命中行]，周围空行原样保留（或明确吃掉并写进归一规则）。
3. 标题级别漂移（`## A`→`### A`）= miss = conflict——可接受，但应写明是有意行为。

**「同节并发自动治理」成立吗？——部分成立，声明过强。** 原生路大体成立（第二提案必 miss），但：① 第一提案若是 no-op 修订（section_revised == section_current），应用后第二仍命中 → applied——「必 miss」是 overclaim（虽无害）；② **repo_pending 路根本不成立**：adopt 时零命中校验，同镜像节两提案可双双 pending，「命中校验即并发控制」仅原生路为真；③ 跨节文本重叠（第一修订文恰含第二节 section_current）→ span 错位，落回歧义规则兜底。建议把声明改写为路由限定的弱版本。

**repo_pending 路由与关单可靠吗？——路由判据有事实错误，关单可靠性低。**
- **路由**：「manifest 反查」在 server 侧**不存在**。archive.manifest.yaml 在仓库侧（archive.py:313 明示 scan_repo 是 "repo-side manifest scan (client / CLI / offline host)"），server 只有 pin（archive_state）+ 归档 frontmatter 五字段（含 archive_repo 但**无仓库侧路径**）。「附仓库路径提示」最多给 archive_repo 名 + vault dst；要给仓库相对路径须 client 在 plan/apply 携带 src（scan_repo 输出有 src，server 未存）——这是新工作，不是既有能力。镜像检测应改为：**pin 子树成员判定（archive_state.list_pins + dst_in_pin，机械且权威）+ frontmatter 兜底**——pin 判定还覆盖了「首归档前无 stamp」的边缘形态。
- **关单**：「镜像命中 section_revised → 自动关单」在命中侧 sound（hit ⇒ 修订落地），但 **miss 侧不完备**：仓库侧修订是人的动作，人改写措辞/改标题 → section_revised 永不命中 → 永久 repo_pending，而 **spec 没给 repo_pending 任何人工关单出口**（开问 1 只讨论自动 vs 确认，没讨论「永不命中」的尾部）。另有归一不对称：镜像体是 applier 用 `normalize_text` 写的（NFC + 逐行尾空白剥除，archive.py:109-118），而 §3.3 归一只做 CRLF + 首尾空行——两套归一不一致，修订文语义相同也可能不命中。建议：命中自动关 + 哨兵账龄 + 人工关单出口，并用 **archive_sha 变更**作更强落地信号（repo_pending 建单后镜像 archive_sha 变了 = 仓库动过）。

**executor 应用路径写纪律：**
- **`ledger.record` 用错动词**：executor 通道的纪律是 `ledger.register` **前置**归因 + watcher 记账（AGENTS.md「写入与审计」；现有 `_merge_errata` executor.py:491 即 register-before-write）。record 是 agent 工具/web 直写的写后同步 API。伪代码应改 register，且 batch_id 槽位只有一个——「归因 executor + proposal id」须择一（建议 batch_id=`proposal:<id>`，run_id 已在提案行上）。
- 快照 pre-image 时机正确（capture 先于写，循 executor.py:489-494）。
- watcher 递归安全：成立——直改目标是用户文档，抽取钩子门控在 `index/errata/` 路径（errata.py:132），不会被自己的写触发。
- TOCTOU 见 Q1（应补写后复核或写前重读比对）。

**迁移分期断档风险：**
- **schema 硬断裂 vs 在途旧形态提案**：awaiting_review/adopted 的旧形态 errata 提案在新 handler 下必结构 ValueError → failed。spec 只钉了「新提案拒旧形态」，没给在途提案的 drain/fail 路径。
- 期 3 前置（8 卡全关 + repo_pending 清零）依赖外部仓库侧行动，退役可无限期停摆——可接受（正是不断档的本意），但应写明「停摆是合法状态」。
- **数字与盘面对不上**：spec 说「14 卡文件」「12 卡补 frontmatter」；盘面 16 个 .md（8 有 target + 8 无 target）。迁移清单必须按磁盘实扫钉死，不能凭记忆。无 target 的 8 个文件（含 #73/#74 误占件）spec 未处置——留是历史区、清是清理，须裁决。

---

## Q3 六个开放问逐条

1. **自动关单——倾向半对**。命中侧零歧义 ✓；miss 侧不完备且无人工出口（见 Q2）。建议混合形：命中自动关 + 哨兵账龄 + 人工关单兜底；archive_sha 变更作落地信号。
2. **分期——倾向对**。不断校正覆盖是对的。补写「期 3 可停摆」。
3. **vault-记忆卡——spec 没给倾向（六问中唯一）**。我的意见：**手工直改**——单卡单行修正（33→13），新管道是为未来流量建的，不为这一张卡；且在 section_current 转录机制下走新管道是纯开销。spec 应补倾向。
4. **并批——倾向对**。`ec702c6` 形态作为模式成立（但该提交本身不存在，见前置发现——「同形态」的引用要先修）。
5. **干净退役——倾向对**（留壳 = 提前设计，YAGNI）。但退役面比「端点+面板」大：27d16a9 还包含 app.js 的 errataCard computed/回程 chip/errataForDoc 取数、api.js getErrata、utils/errataPanel.js、EditorPane 渲染注入、toc.js 标题隔离、style.css 两组样式——「干净退役」应逐件列出，test_errata_ui 23 钉随退。
6. **待复审——倾向对**（自动拒丢真勘误）。但 **conflict 的动作集未定义**：人能做什么？reject / rebase（= 新提案，旧提案留 conflict 终态——不可变原则下 rebase 只能是新提案）/ re-adopt（重跑命中校验）？转移图（conflict→?）与 TTL 都没写。

**漏掉的第 7 问（契约级，最重要）**：**section_current 的来源——agent 转录 vs 提案期服务端抽取**。强烈建议后者：propose_errata 只收 target + section（节标识）+ section_revised，**服务端在提案期用与命中校验同一套 span 逻辑机械抽取节现文**存入 payload（找不到/歧义 → 提案期结构拒）。一举消灭「转录漂移 → conflict 风暴」整类 miss，顺带解决 read_doc 截断导致 agent 读不全节的问题，且抽取逻辑与校验逻辑单实现。这是用户该裁决的设计选择，不是实现细节。次级第 8 问候选：新状态的 TTL——repo_pending/conflict 走不走 expire_overdue 的 14 天窗？不走 = 僵尸队列，走 = 真勘误静默消失。

---

## Q4 退役清单完备性：§3.4 之外至少还牵动 8 处

1. **move 保鲜钩子**：`_refresh_errata_targets_on_move`（file_ops.py:59-127，apply_change 调用点 297-303）。卡退役后钩子读冻结表行、改写盘上历史卡 frontmatter——死代码变活雷，必须同批退役。§3.4 未列。
2. **链回显勘误计数**：supersession.py:468-475 消费 `count_errata_for_target`（49ba404 消费侧）。法源关系说作废 49ba404，但 §3.4 表无此行，且 §7 说「supersession 钉续跑全绿」——**自相矛盾**（计数钉必红）。闸②吸收核对义务（生产侧，同提交文档化）在 supersession spec **§4**，不在 §6——§6 头注盖不住它，「勘误卡或新文档处理」失去卡手段，须改述。sentinel.md:47 同引。
3. **重建面矛盾**：errata_rebuild_all 在 indexer.py:162/173 + recovery.py:257 是 clear-first 全量重建。「冻结写面、表留历史查询」与重建纪律冲突：抽取调用点一停，任何全库重建/恢复演练都会把「历史查询」的表清空。二选一：表移出重建批（冻存），或保持可推导。spec 未裁决。
4. **九态契约面**（Q1 隐藏成本②的全部落点）：TRANSITIONS/STATUS_ORDER（proposals.py:81-90/363-373）、status_summary 九态零填充（504-515）、MonitorPage 3×3 九态格、ProposalsPage STATUS_LABEL/FILTER_STATUSES、reminders._STATUS_ZH、rail 徽标（conflict 需人参与但不可见）。加三态破九态格的产品契约——需设计决策，spec 零着墨。
5. **prompts 四件**：proofreader.md 整契约重写（「原文永不改」铁律反转 + 新字段 + candidate 语义降格）；sentinel.md（§6.3 勘误保鲜巡检整节作废 + 闸②改述）；executor.md:5（「五个 handler 落地到机器区」——errata handler 不再写机器区）；narrator.md:16（小）。
6. **GLOSSARY 三条**：errata 词条（139-141 整条重写）；矛盾批注员/proofreader 词条（88/92，「原文永不改」反转）；取代边词条（162，吸收核对引勘误卡）。
7. **AGENTS.md**：无 errata 专属 Gotcha，但「写入与审计」应新增 executor 直改纪律行（新写通道：executor 写用户内容、register 前置、快照、TOCTOU 复核）——AGENTS.md 经 context-docs 注入 agent 上下文，准确性承重。
8. **测试面严重低估**：46 个测试文件提及 errata/勘误。§7 只点名四类；实际牵动 test_errata_web（23 例）、test_errata_wiring、test_executor_errata_reject、test_executor、test_memory_api（by_status 形态）、test_proposals_validation_audit、test_invariants_v2、test_readback、test_machine_zone_ui、test_web_ui_audit、architecture_baseline.json（R3 重登记）、functional/seed.py。退役计划须给全清单，否则工作量估算翻倍起步。

---

## Q5 总裁决

**结论：方向可裁决，但这份 spec 现在送出去会误导裁决——需要先补一轮（不是重设计）。** 理由：① 唯一字段证据（ec702c6）断裂，送出去等于让用户在错误证据上拍板；② 两处事实错误（manifest 反查不存在、ledger.record 用错通道 API）会把错误实现带进 plan；③ 状态机/九态格/徽标是一等设计面而 spec 完全没 scope——用户看不到这个面，裁决后实现必撞墙回炉。补一轮成本很低（加状态机节、重写镜像路由节、修证据节、补退役清单、补第 7 问，数小时），值得做。卡模型该退役的判断本身证据充分（三病灶 + 维护成本 + 8 卡存量），取代机制 §2-§5 不动的切割也干净——这些是 spec 的硬资产。

### Must-fix（送裁决前必须）
1. **修证据链**：定位 ec702c6 实际落点（他机 clone/未推送/不存在），否则 §1.3 降级为「计划路径（待验证）」，并同步修 backlog #96。
2. **镜像路由判据重写**：删「manifest 反查」，改 pin 成员判定 + frontmatter 兜底；「仓库路径提示」降级为 best-effort（repo 名 + dst），映射携带列为演进位。
3. **补状态机节**：三新态的 TRANSITIONS/转移图（尤其 conflict 出口动作集、repo_pending 人工关单出口）、TTL 策略、九态格/by_status/徽标/标签/提醒的全部落点与产品决策。
4. **第 7 问入 spec**：section_current 服务端抽取 vs agent 转录（强烈建议前者），连同 payload 契约与 proofreader 提示词影响。
5. **repo_pending 关单改混合形**：命中自动关 + 账龄 + 人工出口；归一规则与 archive normalize_text 对齐（或明示差异后果）。
6. **errata_index 重建矛盾裁决**：冻存（移出重建批）vs 可推导，二选一明写。

### Should-fix
7. 命中校验补：多命中歧义 → conflict 规则；拼接边界定义（逐字节钉可判定化）。
8. 「同节并发自动治理」声明改路由限定弱版本；repo_pending 路补 adopt 期校验或明示无校验。
9. TOCTOU：直改路补写后复核或写前重读（循 rejected_toctou 先例）；伪代码 `ledger.record` 改 `ledger.register` 前置 + batch_id 语义钉死。
10. 文档级勘误（section 空）显式裁决（建议显式不支持 + 提案期拒）。
11. 在途旧形态 errata 提案的 drain/fail 路径。
12. 退役清单补全（Q4 的 8 项）+ 测试全清单；迁移存量按磁盘实扫钉（16 文件 vs spec 的 14；无 target 8 文件处置）。
13. 开问 3 补倾向（建议手工直改）；开问 1/6 按上述修订。

### Nice-to-have
14. narrator.md / SettingsPage「提案·矛盾卡」标签随批顺手改。
15. payload 体积（整节双文）对 list_proposals/回读注入的膨胀注记。
16. §6 镜像窗口段明写「镜像勘误 = 异步修订队列」的模型性质（Q1 低估①）。
17. 8 段「裁决节」草稿的实际落点核实（「起草未执行」——若只在会话历史里，转写是手工重建，排期应计入）。
