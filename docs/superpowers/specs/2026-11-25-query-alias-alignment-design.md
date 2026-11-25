# R1 · 查询词形与库内词形对齐（词形对齐）设计

- 日期：2026-11-25
- 状态：设计定稿（用户批准，待实现计划）
- 法源：vault 交接件 `1-项目/知识第二层/需求交接-召回词形对齐与观测埋点.md` §1（R1）；档位契约法源 `2026-10-15-tiered-recall-design`、`2026-11-13-recall-data-chain`、`2026-11-24-search-highlight-unification`
- 范围：**仅 R1**。R2/R3/R4 不在本件；U1–U4 四项未决事项零触碰（本机制不碰层序/边权/排序权重/曝光集构成，与 U1–U4 无耦合，见 §11）。

## 0. 决策记录（本轮人裁决，2026-11-25）

| # | 决策 | 内容 |
|---|---|---|
| D1 | 生效面 | **纯查询侧展开 + 双侧词形归一规则**（§3/§4）；jieba 自定义词典方案实证否决（§10.1，含复现实验） |
| D2 | 向量化 | 拒绝（交接件 §1「不要做」+ 本轮重申，§10.2） |
| D3 | 拼音转写组件 | **出局**——用户裁决「需求不大」；`zhishi` 类走别名表一行（§10.3 含重启条件） |
| D4 | 词表载体 | vault `index/aliases.md` 手写（否决 ledger.db 新表 / config 文件，§10.4） |
| D5 | 消费模型 | 每查询全量读，**无缓存层**（实测封顶规模 <1ms，§5.4） |
| D6 | 进料口盘点 lint | 纳入本期：只读候选清单脚本（§6） |

## 1. 问题与证据

30 天窗口（哨兵 2026-11-24）：1086 查询，zero-hit 30%，CTR@5 0.89。命中时排序近饱和，缺口在召回侧词形错配：一类高频零命中的根因不是「库里没有」，而是查询 token 与库内 token **形不对齐**。

### 1.1 复现证据（2026-11-25 本仓 MCP `search_docs` strict 档实测，expand=false）

| 查询 | 实测 | 判定 |
|---|---|---|
| `SwiftUI` | 命中 `swift-ui动效指导.md` 8.23、`swift-ui样式指导.md` 7.93 | 基线正常 |
| `swift` | 目标 2 篇缺席（7 条全为外围文档） | 缺口 |
| `swift-ui` | 8 条全为提及 "swift-ui" 的外围文档（评审件 11.73 等），目标 2 篇零出现 | 缺口（且高分给噪声） |
| `丢链` | 仅命中「提及该词的报告/交接件」，期望的 rename-issues / move-docs-dir-rename / wikilink-cache-invalidation 三篇零出现 | 缺口 |
| `zhishi` | 知识工程/MOC 零出现 | 缺口 |

### 1.2 分词探针（jieba 1.x，`cut_for_search` + `lower()` + `len>1`，与生产口径同构）

```
索引侧  'SwiftUI'          → ['swiftui']            # ASCII 连串整段一个 token
索引侧  'macStudio 128G'   → ['macstudio', '128g']
查询侧  'swift'            → ['swift']              # 'swift' ≠ 'swiftui' → strict 永不中
查询侧  'swift-ui'         → ['swift', 'ui']        # 两侧都够不着索引里的 'swiftui'
查询侧  'mac 128G'         → ['mac', '128g']
查询侧  'mac studio'       → ['mac', 'studio']
词典后  'SwiftUI'/'swift'  → ['swiftui']/['swift']  # load_userdict 不切 ASCII 连串，缺口原样
```

结论：**缺口全部在匹配层，不在切分层**。jieba 词典（无论只喂查询侧还是双侧同喂）修不了大小写/拼接/同义词/拼音中的任何一例——ASCII 连串 jieba 不切，`lower()` 之后大小写边界永久丢失。

## 2. 目标与非目标

**目标**

1. §1.1 的 `swift`、`swift-ui`、`丢链` 在 **strict 档**命中期望文档；新增用户例 `mac 128G`、`mac studio` 命中 `macStudio 128G` 所在文档。
2. 现有档位语义（strict/near/relaxed/fuzzy 的算子契约）零变更。
3. 词表缺席/为空时，全链路行为**逐字节等于现状**（承重不变式，§5.5）。
4. 「搜不到 → 手加一行 → 重搜命中」回路为秒级（热更）。

**非目标**

- 向量化/embedding/拼写纠错模型（§10.2）；拼音转写组件（§10.3）；jieba 自定义词典（§10.1）。
- 自动抽取正文高频短语扩表（交接件红线：别名表严禁变成噪声源）。
- 档位语义变更；排序权重变更（U1/U2 不触碰）。
- agent 自动/提案增员工具面（后续项，§11）。
- `.reports/**` 曝光构成（U4，不触碰）。

## 3. 轨 1 · ASCII 词形归一规则（确定性，零词表条目）

### 3.1 规则

对 jieba 切出的**原始 token**（**lower 之前**，否则大小写边界信息已丢失）中的纯 ASCII 连串，按以下边界分解为部件，发射「**完整形 + 全部件**」，统一 `lower()` 后进 FTS：

- 小写→大写驼峰边界：`macStudio` → `mac` + `Studio`；
- 字母↔数字边界：`macStudio128G` → `mac` + `Studio` + `128G`；
- 连续大写段按整体/尾段处理（`SwiftUI` → `Swift` + `UI`），细则在实现计划中以测试钉死；
- 部件长度仍须 `> 1`（与现有过滤一致），分解后走既有停用词/长度过滤。

**索引侧与查询侧同规则、同一函数**：新增 `segmenter.tokenize_normalized(text)`（内部：jieba 切分 → 分解 → lower → 过滤），`_tokenize_for_index` 与 `_query_tokens` 均改走此函数——镜像口径由 construction 保证，杜绝两侧漂移。

### 3.2 覆盖矩阵（对文档 "macStudio 128G"，段内含索引形 `macstudio`+`mac`+`studio`+`128g`）

| 查询 | token（规则后） | strict 结果 |
|---|---|---|
| `mac 128G` | `mac`,`128g` | ✓（新增修复） |
| `mac studio` | `mac`,`studio` | ✓（新增修复） |
| `macStudio` | `macstudio`,`mac`,`studio`（T2 后全形主导） | ✓（不回归） |
| `macstudio` | `macstudio` | ✓（全形精确） |
| `swift`（SwiftUI 文） | `swift` → 索引部件 `swift` | ✓ **修复** |
| `swift-ui` | `swift`,`ui` → 索引部件 | ✓ **修复** |
| `SwiftUI` | 全形 | ✓（不回归） |

已知残余（诚实面）：**正文全小写拼接形**（如代码块里的 `swiftui`）无边界可分解，查询 `swift` 仍不达——由轨 2 一行表（`swift, swiftui`）覆盖，盘点 lint（§6）负责把这类对显性化。

### 3.3 生效与回退

- 索引侧行为变更 ⇒ 全库 segments 重建。触发机制：**分词器版本标记**——`index.db` 元数据写 `tokenizer_version`，`ensure_indexed`（启动路径）检测不匹配 ⇒ `rebuild_segments_all()` 单事务原子重建（既有路径，毫秒级；重建期间旧 FTS 照常服务）。
- 全库重建耗时在计划阶段实测并记录于计划（预期 <5s @610 篇）。
- 回退：代码回退 + `tokenizer_version` 回号 ⇒ 启动自动重建回旧口径。
- 已知盲区沿在案（不为本期关闭）：MCP 长驻进程在主服务器未运行时读旧索引——AGENTS.md 在案现状，本机制沿用。

## 4. 轨 2 · 手工别名族表（受控词表，热更）

### 4.1 载体与格式

vault `index/aliases.md`，人手编辑（Obsidian/web 均可），随 vault md 同步面跨设备。格式契约（解析确定性优先）：

```markdown
# 别名族表

- 丢链, 断链, 死链, 孤链
- 知识, zhishi
```

解析规则（`server/vault/fs/aliases.py`，纯函数）：

1. 族行 = `- 词形1, 词形2[, 词形3 …]`（`- ` 列表项、逗号分隔）；其余行（标题/引用/空行/非列表行）忽略。
2. 每成员经 §3.1 `tokenize_normalized` 归一，**必须恰好产出 1 个 token**，否则整族忽略 + warn 日志（多词成员/噪声成员一律拒；复合场景归轨 1 管）。
3. 族成员去重后 `< 2` ⇒ 忽略；`> 10` ⇒ 忽略整族 + warn（扇出封界）。
4. 全表族数 `> 200` ⇒ 超出的尾部族忽略 + warn（硬上限；理由见 §4.3）。
5. **解析永不抛异常**：文件缺失 ⇒ 空表；任何单行畸形 ⇒ 丢该族继续。检索面绝不因词表笔误 500（fail-open，与 sync_lock「不可读按 stale」同族纪律）。

### 4.2 语义

族 = 概念的多词形登记。展开是**对称**的：任一成员出现在查询词元中 ⇒ 该查询的这个 token 展开为整族 OR 组。成员身份完全由表定义（不做任何模糊推断）。

### 4.3 ≤200 上限依据

① 治理预算：一行一族、总量 ≤200 行级，人力可全量审读（这是「受控」的可操作定义）；② 表达式扇出有界：单查询 AND 组数 = token 数（自然有界），每组 ≤10 成员 ⇒ FTS 表达式与解析成本线性有界；③ 增长自限：词形变体整类被轨 1 吃掉，表里只剩真语义对——610 篇个人库的实测面（哨兵 30 天 repeat-failure 全表）真正需要表的类以个位数计。超限被 lint 钉（§6）与运行时忽略双保险，不会静默劣化。

### 4.4 热更回路

每查询读取 §5.4。回路形态：搜不到 → Obsidian/web 打开 `index/aliases.md` 加一行 → 重搜即中（秒级，无需重启任何进程）。

## 5. 展开层（单一收口）

### 5.1 模块与数据流

```
aliases.md ──fs/aliases.py: load_alias_families(vault_dir)──┐
                                                            ▼（每查询调用，无缓存）
查询串 ─ query_tokens(选词, 口径不变) ─ expand_groups(tokens, families)
                                              │ list[list[str]]（组=原形+成员，顺序稳定）
              ┌───────────────────────────────┼──────────────────────────┐
              ▼                               ▼                          ▼
      segments_search 表达式构建      路由 tokens 键 = flatten+去重      （同一函数，防口径漂移）
```

- `rag_search(vault_dir, …)` 装载 families 传入 `segments_search`；`segments_search` 新参 `families=()`（缺省空 = 现状，签名向后兼容）。
- 路由 `/api/ai/search` 的 `tokens` 键改取 `expand_groups` 展平结果（词元口径单一收口的既有纪律延伸，2026-11-24 §2 同源）；`query_tokens` 本体（选词层）语义不变——**展开是选词的下游**。

### 5.2 各档表达式形态（算子契约全部不动）

| 档 | 现状 | 展开后 |
|---|---|---|
| strict | `"a" AND "b"` | `("a" OR "a₂" OR "a₃") AND "b"` |
| near | `NEAR("a","b",5)` | 成员组合笛卡尔积 `NEAR(...) OR NEAR(...)`，**组合数 cap 32**；超限降回原形查询（FTS5 NEAR 不接受嵌套 OR 子式，只能顶层 OR 组合） |
| relaxed | 逐 token AND 交集 | 逐**组** OR-MATCH 交集；**coverage 分母按组计**（组内任一成员命中 = 该组覆盖） |
| fuzzy | `a* OR b*` | 族成员各自取前缀形并入 OR 查询 |
| 高亮 | tokens 键驱动 | tokens 含展开成员 ⇒ 搜「丢链」时正文「断链」高亮（2026-11-24 高亮统一契约下唯一正确形态） |

### 5.3 与 T2/T3 选词的关系

选词层（`_select_t2/_select_t3` 的子串互消规则）保持裸 token 口径不变，展开只在表达式构建层。效果：查询 `swiftui`（有大小写信号时）选词后 T2 消掉部件 `swift`——无妨，索引里存的是全形+部件全集，全形即可命中。

### 5.4 消费模型（D5：无缓存）

每查询 `load_alias_families(vault_dir)` 全量读 + parse。实测封顶规模（200 族 × 10 成员 = 2000 行内）：SQLite 全读建映射 0.29ms；同规模 md parse 同量级（<1ms）——对照链路内既有 jieba 1.22ms 为噪声级。**不引入缓存层**：三进程拓扑（server 长驻 / MCP stdio / bgagent）同一通路天然一致，买断整个陈旧缓存病族（MCP 长驻看不到更新、代际竞争、热生效 M1-M5 教训族）。若上限突破才需重新算账——lint 钉会先叫。

### 5.5 承重不变式：空表字节等价

`aliases.md` 不存在/为空/全被忽略 ⇒ `families=()` ⇒ 表达式、tokens 键、coverage 口径与现状**逐字节一致**。既有钉家族（`test_recall_tiers.py`、`test_search_tokens.py`、`test_db.py`、`test_tag_recall.py`）**不做任何修改**全绿即为此证。新钉另立（§8）。

## 6. 进料通道与盘点 lint

语义别名内容的硬边界：词形间零符号信号，无模型前提下只能来自人（语言知识/失败观测）。发现通道四条：

| 通道 | 时机 | 载体 | 本期 |
|---|---|---|---|
| ① 轨 1 规则吸收 | 实时、零条目 | 大小写/拼接/字母数字边界类整类消失于表外 | ✅ |
| ② 检索中顺手登记 | 秒级 | aliases.md 手改 + 热加载 | ✅ |
| ③ 遥测回填 | 哨兵周期 | `recall_queries` 零命中台账（hits=0）→ repeat-failure → 人判读补行 | ✅（台账在案，复用） |
| ④ 主动盘点 lint | 离线按需 | `scripts/alias_candidates.py` | ✅（D6） |

**lint 契约**（只读，不写表，人审后手入）：输入 = TAGS.md 词表 + `index/entities.md` 实体名 + 全库标题（frontmatter title + 首 H1）+ `recall_queries`（hits=0，**synthetic 流量剔除**）；候选 = (a) 受控面内「归一化同形碰撞对」（去大小写/连字符/空格后相等但字面不同，如 `swift-ui` vs `SwiftUI`）；(b) 零命中查询词与受控面词的**归一化包含/相等近碰撞**（如查询 `swift` × 词面 `swiftui`；查询 `mac` × 词面 `macStudio`）。确定性字符串算法，零模型调用。输出 = 分组候选清单（stdout/CSV），每行附证据（词面出处 / 零命中计数）。

## 7. 遥测与判读口径

- `recall_queries.query` 恒存**用户原始查询**（不落展开形）——哨兵 repeat-failure 判读与未来 R3 分桶的数据身份不因本机制改变。
- 展开次数/命中族**不落账**（本期最小化）；判据只用端到端结果（哨兵清单消失 + §8 验收）。族命中观测列演进位（§11）。

## 8. 测试与验收

**新增钉（计划阶段展开）**

1. 规则单元测试：分解细则（驼峰/数字边界/连续大写/全小写不切/部件>1/停用词交互），双侧共用函数 ⇒ 索引查询一致性钉。
2. 规则端到端（fixture 库）：§3.2 矩阵 strict 全行；`tokenizer_version` 不匹配 ⇒ `ensure_indexed` 重建钉。
3. 表解析钉：格式契约 §4.1 全部忽略路径（缺文件/畸形行/单成员族/超成员/超 200 族/多 token 成员）⇒ 丢该族不抛。
4. 展开层钉：四档表达式形态逐档钉（含 near cap 32 降级、relaxed coverage 按组）；`tokens` 键含成员钉。
5. 空表等价钉：`families=()` 时表达式与旧版逐字一致（对 §5.5 的直接钉）。
6. 端到端（fixture）：`丢链` strict 命中含「断链」的文档。

**验收（真 vault，用户视角）**

- [ ] `swift`、`swift-ui`（strict）命中 SwiftUI 两篇；
- [ ] `mac 128G`、`mac studio`（strict）命中 macStudio 128G 所在文档（重建后）；
- [ ] `丢链`（strict）命中三篇期望文档（表内加行后，热更秒级）；`zhishi` 同法一行覆盖；
- [ ] 现有 recall 测试家族**零修改**全绿；
- [ ] 下一期哨兵 repeat-failure 清单 `swift`/`丢链` 消失（zhishi 视入表时点）。

## 9. 回退

| 层 | 动作 | 效果 |
|---|---|---|
| 轨 2 | 删/清空 `index/aliases.md` | 展开即时死亡（§5.5 不变式），无需任何进程动作 |
| 轨 1 | 代码回退 + `tokenizer_version` 回号 | 下次启动自动重建回旧口径 |
| 组合 | 全回退后行为 ≡ 2026-11-25 前现状 | 由 §5.5 + 既有钉家族可证 |

## 10. 已考察并否决的方案（证据存档）

### 10.1 jieba 自定义词典（交接件「生效面 (a)」）

探针复现（§1.2 末行）：`load_userdict` 后 `SwiftUI` 仍切 `['swiftui']`、`swift` 仍 `['swift']`——**ASCII 连串 jieba 不切，词典无法弥合大小写/拼接形**；同义词/拼音与词典无关。生效需全库重建且修不了证据全部三例 ⇒ 否决。适用域备注：仅「切分级」错配（复合词两侧切分不一致），当前证据集零例。重启条件：盘点出现真实切分级缺口时再议。

### 10.2 向量化/embedding

用户裁决维持交接件原裁决。要点：① 缺口性质为符号形而非语义（CTR@5 0.89 佐证）；② 隐私红线 7（全文出域须显式决策）；③ 610 篇单人库 vs 索引重建/双写/模型漂移运维成本；④ 确定性验收（「strict 必中这 2 篇」）概率系统给不出。重启条件：真语义缺口（不同措辞同概念、词表盖不住）成为主要矛盾时独立立项。

### 10.3 拼音转写组件

用户裁决 2026-11-25：「拼音先放着，需求不大」。`zhishi` 类由表一行覆盖（表是符号映射表，拼音对是合法成员）。重启条件：哨兵 repeat-failure 中拼音形以频次压力出现且表维护成瓶颈时，再评估受控词源自动转写（pypinyin，词源仍限 TAGS/entities/表本身）。

### 10.4 词表入 db（ledger.db 新表）

否决理由：① `.sync/` 不在 md 同步面（实测 client 只 walk `.md` 跳 `.sync/`）⇒ 词表成 per-machine 资产，多设备分叉需人工并；② 编辑面需新建管理面板，md 面 Obsidian/web 直接改零建设；③ 消费性能非分叉点（三形态均 <1ms，§5.4）。index.db 更不可行：可重建缓存 ⇒ 重建/恢复演练丢人数据，违可重建铁律。

## 11. 边界声明与演进位

- **U1–U4 零触碰声明**：本机制不引入任何边权/层序/权重变更（U1/U2）、不改任何既有表立法（U3）、不改人类曝光集构成（U4——`.reports/**` 过滤与否不由本机制回答）。与 R3 的耦合面（遥测分桶）仅共享 `recall_queries` 只读台账，无写入变更。
- 演进位（本件不实现，不预埋 schema）：agent 提案通道增员（bgagent 从遥测起草 → 状态机人审）；族命中观测（展开计数落账）；别名表设置页可视化编辑面板；近形词根/词缀类规则的扩展域。

## 12. 改动面速览（供计划阶段展开）

| 文件 | 改动 |
|---|---|
| `server/vault/fs/segmenter.py` | 新增 `tokenize_normalized`（分解规则单一实现点）；`_tokenize_for_index` 改走 |
| `server/vault/db/segments_sql.py` | `_query_tokens` 改走共享函数；新增 `expand_groups`；`segments_search` 加 `families` 参与四档构建 |
| `server/vault/fs/aliases.py` | 新增：解析/装载（纯函数，永不抛） |
| `server/ai/search.py` | `rag_search` 装载 families 并下传 |
| `server/routes/recall.py` | `tokens` 键走 `expand_groups` 展平 |
| `server/vault/orchestration/indexer.py` + db 元数据 | `tokenizer_version` 标记与 `ensure_indexed` 门 |
| `scripts/alias_candidates.py` | 新增：盘点 lint（只读） |
| tests | §8 新钉家族；**既有钉家族零修改** |
