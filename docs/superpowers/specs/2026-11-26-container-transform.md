# 握把 ⇄ AI 面板 Container Transform 规格（v3 · 2026-11-26 · 实现定稿）

## v3 修订记录（提速）

用户「可以再快一点」——全部时序 ×0.7：开 400→280ms、收 320→240ms（错峰 40→30、内容 0→120→0→100、表面 40→320→30→230）、兜底 480→360/400→300、面板淡入 .22s@140→.16s@100、ct-out .12s/.32s→.10s/.24s。曲线族 (.32,.72,0,1) 与错峰比例不变。下方各表已按 v3 值落文。

---

## v2 修订记录（返工：反向收回转正）

用户推翻 v1 §7「关面全部直切」裁决——**关面板反向收回握把转正**。v2 变动：§1 矩阵关面行改写；§3 层模型双方向共用声明；**§4 数学纠错（承重：v1 把圆角公式写反，「感知圆角 = CSS 圆角 × scale」——v1 的 ÷ 式会让正向落点成为 rx≈200px/ry≈408px 的整颗椭圆，绝非「熔到 2px」；本节给出双向统一反算法，并以新增拍板项 ⑥ 请用户对 border-radius 注册例外做最终裁决）**；§5 增反向时序表；§6 并发三场景重写；§7 全文重写为反向 morph 正规格（演进位措辞退役）；§8–§13 联动。v1 其余裁决（入口分流、morph 仅 chatwin、内容交叉淡切机关、gpill 去向）维持。

---

## 0. 取代关系与幸存件

本规格**取代** `2026-11-26-grip-flight-to-brand.md` 的点击链路（§1.4/§2 点击飞行、`.bp-fly-*` 幽灵、`flyToBrand`）：点握把 = M3 容器变换——**钮面即面板前身，表面边界扩展 + 内容交叉淡切 + 领结随容器回巢**；v2 起反向同权（面板缩回握把）。旧 spec 存档不动。

**幸存件（零触碰）**：`.bp-in` hover 滑入全套（66px 命中盒站桩 + `.grip-face` 视觉层、150ms 迟滞、气泡栈跟随、has-dock top:calc(92px+268px)）；gpill 几何与封顶；chatwin closed/open 淡入双规则（含关闭陷阱 transform 0s .3s / 0s 0s，v2 反向继续借道它，见 §7.2）；RM 块既有两行。

**现状锚点（对码现值）**：`.grip` 命中盒 right:-22 / top:50% / 66×44（style.css:2326）；`.grip-face` 44px 圆贴命中盒右缘、hover `translateX(-22px)`（:2332-2336, :2376）；领结 22px（:2343）；ai-brand 32 圆内 14px 领结（:480-481）；chatwin open 盒 = `top:60 / bottom:24 / right:calc(--dock-w+14) / width:min(400px,100%-120px) / radius:14 / z:45`（--dock-w=40px）；chat-slot = in-flow、transition:none、无圆角无投影（:2396-2397）；`#ai-panel` 外壳常驻 display（closed = 屏外 transform + opacity 0），内层 AIChatPanel `v-show`（app.js:1721-1722）。

## 1. 入口 × 形态矩阵（v2 总表）

桌面开面板入口（4 开）：

| 入口 | 代码位 | 归谁 |
|---|---|---|
| 握把点击 · chatwin 态（!chatPinned） | BubblePeek onGripClick → emit expand | **正向 morph** |
| 握把点击 · chat-slot 图钉态 | 同上 | 直切（§2 裁决 A，维持） |
| 气泡栈 pick（dest=chat） | onPeekPick（app.js:728） | 淡入（现状零改动） |
| 「问管家」提案页拉起 | onProposalAsk（app.js:247） | 淡入（现状零改动） |
| boot 图钉回填（恒 slot） | applyBootRightSlot（app.js:755） | 直切（现状零改动） |

桌面关面板入口（**v2 改写**；实扫全集，boot/路由切换不清面——若未来出现清面入口，一律走 `requestAIClose('system')` 直切）：

| 关面入口 | 代码位 | v1 | **v2** |
|---|---|---|---|
| 面板头关闭钮 X | AIChatPanel emit close → app 模板 :1727 | 直切 | **chatwin 态+非 RM → 反向 morph**；图钉态/RM → 直切 |
| Esc | app.js:1198 `toggleAI(false)` | 直切 | 同上（同判据同函数） |
| <1280 自动关 | app.js:1063 watch | 直切 | **恒直切**（程序触发不配强调动效） |
| morph 进行中被关（正向） | §6 | 中止快融+直切关 | **维持**（不级联反向） |

**反向判据写死在显式路径，不写 watcher**：app.js 新增 `requestAIClose(via)`（via ∈ 'user' | 'system'），三个现关面调用点全部改经它；函数内同 tick 先置 `state.aiMorph='reverse'` 再 `state.aiOpen=false`（一次 patch）。判据：`isDesktop && !state.chatPinned && state.aiOpen && !RM && via==='user' && state.aiMorph !== false ? 不进反向 : …`（morph 已在飞则按 §6）。选 requestClose 路径而非 state watcher 的理由：「用户主动 vs 程序触发」的信息只存在于调用点，watcher 里拿不到 via，倒推来源=脆弱启发式。

## 2. morph 目标几何与形态裁决（维持 + v2 注）

裁决 A 不变：**仅 chatwin 浮窗态 morph（双向）；图钉态双向直切**（slot 布局洞 t=0 成型「洞先于布」、零共享形状词汇、低频不配仪式——v1 三理由原样成立）。

目标/起点 rect 一律实测（`rectOfLayout(el)` offsetParent 链累加，transform 无关，代码见 v1 §2）。v2 注：**反向在 pre-flush watcher 时刻同步量两盒**（面板 open 终盒 + 握把 face 现场 rect）——此刻 Vue 尚未打补丁，DOM 仍是开态原样，两盒同时可量（承重：BubblePeek 对 aiMorph 的 watcher 必须保持默认 pre flush；被改 post = face rect 量到 0，自动退化直切——可容忍降级，钉见 §11）。

## 3. 三层模型（v2：双方向共用）

morph 期间（任一向）全场恰好两个动体，**同一套 body 级克隆件，建层-删层各一次/次，正反永不并存 → 合成层预算恒 2**：

| 层 | 元素 | z | 职责（双向） |
|---|---|---|---|
| 表面层 | `.bp-morph-surface` | **46** | 圆钮 ⇄ 面板盒的形状旅程：transform（FLIP scale）+ border-radius（注册例外，§4）；全程实底 `var(--surface)`，**无 border 无 inset 环**（非均匀 scale 拉粗线宽，禁挂） |
| 领结层 | `.bp-morph-ic`（ICONS.bowtie 单源） | **47** | 领结回巢/出巢：正向 22→14（scale .6364）、反向 14→22（scale .6364 起步、identity 落定）——**同一元素类，方向只是 inline 端点互换** |
| 面板本体 | `#ai-panel`（既有结构） | 45 | 永不 scale（内容不糊）；正向延迟淡入（ct-morph），反向先行淡出（ct-out，§7.2） |

z 论证不变：46/47 在 chatwin(45) 之上、可操作层（下拉 50 / confirm 90 / toast 100）之下；两层 pointer-events:none。

钮面内容去向不变：领结随层 2 双向飞行；**gpill 不克隆**——正向 t=0 随握把隐，反向随握把「落位复活」同帧再现（§7.3，握把让位机关让 gpill 全程无双影）。

## 4. 圆角机关（v2 纠错重写 · 含新增拍板 ⑥）

**纠错声明（必读）**：v1 的「感知圆角 = 22 ÷ scale」数学写反。正确物理：**transform scale 放大一切视觉几何——感知圆角 = CSS 圆角 × scale**。按 v1 原式（CSS 恒 50% = 半盒），正向落点感知圆角 = (200px, 408px) = **整颗椭圆盖脸**，不是熔到 2px。v1 的 §4 结论若被实现直接截图验收必翻车，本轮连带修正。

**统一反算法（双向一条式）**：幽灵的端点 CSS 圆角 = **该端感知目标圆角 ÷ 该端 scale**。于是：

- 正向：CSS 几何 = 44×44 起步盒、`border-radius:22px`、scale 1→(sx,sy)；终 inline `border-radius: (14/sx)px / (14/sy)px`（1440×900：1.54px / 0.755px）。感知圆角路径 22 → 14，单调光滑。
- 反向：CSS 几何 = 面板终盒（400×816）、`border-radius:14px`、scale 1→(44/W, 44/H)；终 inline `border-radius: (22·W/44)px / (22·H/44)px`（= 200px / 408px，即椭圆满盒——**但此刻 scale 已缩到 0.11/0.054，感知恰回 22×22 正圆**）。感知路径 14 → 22。

两端的**视觉**圆角都精确命中（22 圆 ⇄ 14 圆角矩形），全程仅 transform + border-radius 在过渡。

**红线裁决升格为拍板项 ⑥（诚实呈报）**：border-radius 过渡 = paint 属性（零 reflow、不违红线「布局属性禁动」的立意；但违「只 transform/opacity」的字面白名单）。v1 说过「不开口」，本轮数学纠错后**不开口就没有正确答案**（常数圆角 = 必有一端是错的形状，且错在 400px 大面上）。呈两个选项：

- **R-A（推荐）**：注册例外——border-radius 过渡**仅限 body 级 morph 幽灵表面**（will-change 合成层上纯色面重栅格，400×816×400ms 实测级成本可忽略，§9），常驻元素永禁。transition 写作 `transform .4s <curve>, border-radius .4s <curve>, opacity 80ms linear 320ms`。
- **R-B（严合规降级）**：表面圆角不动，改**提前换手**——正向表面扩展到 60% 尺寸（~240ms）即 120ms 淡出，面板淡入提前同步承接，圆角错位发生在半途小面上被运动吞掉。合规，但容器变换的「一镜到底」完整度降级，且反向无对称打法（收面半途蒸发的观感更怪），仅作否决 R-A 时的次品兜底。

## 5. 时序表（正向维持 + 反向新增）

### 5.1 正向（t=0=点握把，总 280ms）——v3 ×0.7（400→280），错峰比例维持

| t | 表面层（z46） | 领结层（z47） | 面板（z45） |
|---|---|---|---|
| 0 | 建于 .grip-face 现场 rect（44 圆 --surface 实底），静止盖位；握把根 v-show 隐（`aiMorph:'forward'` 已同 patch 置入） | 建于钮心 scale(1) | `.open`+`.ct-morph` 同 patch；opacity 0 |
| nextTick+双 rAF | 终 inline：translate+scale(sx,sy) + **border-radius 14/sx/14/sy**（§4 R-A） | translate 至 brand 心 + scale(.6364) | 延迟 140ms 起 opacity .22s linear |
| 0→400 | 扩展（(.32,.72,0,1)） | 随同曲线 | 140→360 淡入 |
| 320→400 | opacity 1→0（80ms 尾） | — | 360 满 1 |
| 280 | transitionend(transform)→删两层、aiMorph=false；setTimeout 360 兜底 | 与 brand 领结像素级重合收口 | — |

`#ai-panel.chatwin.ct-morph.open { opacity:1; transform:none; transition: opacity .22s linear .14s; }`——选择器带 `.open` 尾巴承重：中止拆帧时 `.open` 先掉即整体失配，closed 规则无条件接管，开路径污染面板为结构性不可能。

### 5.2 反向（t=0=X/Esc 确认进反向，总 240ms——v3 ×0.7（320→240）；**收比开快**：时长 280→240 承载「快」，曲线族沿用 (.32,.72,0,1) 不破单一审法，M3 层级差异落在时长上）

| t | 表面层（z46） | 领结层（z47） | 面板（z45） | 握把 |
|---|---|---|---|---|
| 0⁻ | requestAIClose('user') 判据通过：同 tick `state.aiMorph='reverse'` → `state.aiOpen=false`（一次 patch） | | | |
| 0（pre-flush watcher） | 同步量两盒（开态 DOM 原样，§2 承重注）→ 建于面板开盒（400×816、r14、--surface 实底），identity 盖面 | 建于 brand 心 **scale(.6364)**（感知 14px，即 brand 领结位本位） | `.open` 掉、`.ct-out` 挂（= aiMorph==='reverse'）：opacity .12s 淡出 | **隐**（visible 扩展判据 §7.3）——不复活 |
| 0→100 | 静止盖面（内容先行离场） | 出发：translate 向钮心 + scale→1（.24s） | opacity 1→0（linear .10s，**内容先淡出**） | 隐 |
| 30→230 | 收缩：`transform 30ms delay → translate+scale(44/W,44/H)`，终 inline radius 200px/408px（感知 14→22） | 随同曲线抵达钮心、恢复 22px 感知 | transform 延迟 `0s .24s` 于 240 跳屏外（opacity 早 0，不可见——既有关闭陷阱机关原样复用） | 隐 |
| 320 | transitionend(transform) → **删两层 + aiMorph=false 同一处理器同帧**：握把带 gpill/领结/内环整体复活，幽灵消失 | 与真 grip-ic 像素级重合换手 | 终态（closed） | **复活**（同帧接手，零空隙） |
| ≤400 | setTimeout 兜底收口 | — | — | — |

错峰叙事：**家具（内容）先走，领结（住客）即刻出巢，墙体（表面）迟 40ms 折拢**——「内容先淡出、表面后缩」与正向（表面先扩、内容迟入）构成镜像错峰而非镜像倒放。

## 6. 并发与中止（v2 三场景重写）

| 场景 | 裁决 |
|---|---|
| **正向进行中被关**（Esc/X，400ms 窗口内） | **中止正向（快融 §6.1）+ 面板直切关**——不级联反向。理由：反向的叙事前提是「完整开态的面板收回家」，刚开又关 = 操作反悔，最快脱身（直切）最体贴；级联 = 800ms 连演逼用户看戏 |
| **反向进行中再点开**（握把已隐不可点；实际入口=pick/ask） | **中止反向（快融）+ 该入口按自身规则开门**（pick/ask→淡入，握把让位旗标同刻解除）。不重启正向 morph：morph 的所有权在握把，握把没被点就不配 morph 叙事 |
| **反向进行中切图钉**（点钉钮，面板 0→120ms 内仍可及） | **中止反向**（快融、aiMorph=false、握把即时复活），chatPinned 旗标照常生效。切钉=形态迁移意图，与收面动画不可共存 |

**§6.1 快融（abortMorph 统一收口，双向共用）**：给两层加 `.bp-morph-out`（`transition: opacity 100ms linear; opacity:0`，transform 不挂 transition=冻结当前插值），120ms 后 remove；`state.aiMorph=false`；面板关/开各自走既有规则。所有收口幂等。

## 7. 反向 morph（v2 正规格——原「直切关」裁决与演进位措辞退役）

### 7.1 判据与编排位

判据函数 = app.js `requestAIClose(via)`（§1 表），三处调用点改经它：模板 X（:1727 → `requestAIClose('user')`）、Esc 键支（:1198 → 同）、<1280 watch（:1063 → `requestAIClose('system')` 恒直切）。`toggleAI(false)` 不再被任何关面路径直调。判据链（全真才反向）：`state.aiOpen && isDesktop && !state.chatPinned && state.aiMorph===false && !RM()`。

编排体在 **BubblePeek**（它拥有握把几何与克隆件，正向同款单源）：watch `state.aiMorph`（**默认 pre flush——承重**，此刻 DOM 仍开态，面板开盒与 face rect 同刻双量），'reverse' → `startReverseMorph()`：建两层（表面对面板开盒、领结对 brand 心）→ emit 无事（app 旗标已驱动一切）→ 双 rAF 写终 inline。RM 命中时 requestAIClose 根本不会置旗标。

### 7.2 面板侧机关：ct-out（既有 closed 规则零改动）

`#ai-panel.chatwin.ct-out { opacity: 0; transition: opacity .10s linear, transform 0s .24s; }`——transform 值仍由既有 closed 规则供给（不重复声明藏身 translate，单一事实源）；本规则只提速 opacity（100ms）并把 transform 跳屏外延迟对齐到 240（= 表面旅程终刻，届时 opacity 已 0，跳跃不可见）。`:class` 绑定 `'ct-out': state.aiMorph === 'reverse'`。旗标清除即规则蒸发，closed 原规则复位——关路径「morph 参与时」与「直切时」的差量只有这条规则，可钉可撤。

### 7.3 握把让位时序（关键难点裁决）

**裁决：旗标压住握把，落定帧才复活（方案 A）。** `visible` 绑定扩展：`:visible="!state.aiOpen && !state.aiMorph"`。

- **为什么不选「即时显 + 幽灵盖其上」**：反向全程 280ms，握把若 t=0 坐场，则①收拢途中出现双 affordance（面板残体 + 钮并存）；②更致命的破剧——grip-face 的 wash/内环/22px 领结/gpill 在幽灵到达**之前**全程裸奔，容器还没到家、家具先摆门口；③66px 命中盒全程可点，与 §6 场景 2 的竞态白白敞开。
- 方案 A 下：反向全程握把（含命中盒、gpill、领结）整根隐去——**无双影、无裸奔、命中盒天然不可点**（v-show=display:none）；落定帧「删幽灵 + aiMorph=false」同一处理器 → 握把带全套内容整体复活，幽灵（实底 --surface 44 圆、感知 r22）与握把面（wash 底 + 环 + 领结 + pill）换手——材质差仅 8% 淡金 wash 与内环的显影，44px 一帧，与正向 t=0 接管帧同量级（用户拍板项 ④ 已豁免过该量级）。
- **语义申报**：`visible=!aiOpen`（面板在场让位）扩展为 `&&!aiOpen && !aiMorph`——「morph 交接窗口握把让位给幽灵」是同一让位语义的过渡段延伸，此扩展列为**新增拍板项 ⑦**（它是双影问题的唯一解）。

### 7.4 领结回程

复用正向克隆件 `.bp-morph-ic`（同 CSS 类，方向只是端点互换，§3）：起点 = brand 心 + `scale(.6364)`（感知 14，与 brand 真领结重合起步——**换手起点零跳**）；终点 = 握把 face 心 + identity（感知 22，与真 grip-ic 同尺同色同单源——**换手终点零跳**）。全程恒时 240ms 同曲线，比表面早 30ms 出发（住客先动，墙后合）。落定瞬间 = 幽灵删除 + 握把复活的同一帧，飞领结 → 真领结像素级接续。

### 7.5 合成层与预算

正反共用建层/删层一次；同刻全场新增层恒 ≤2（表面 400×816 + 领结 22×22，400ms 生命周期，§9 预算不变）。不存在正逆幽灵并存面（§6 各路径都先 abort 后动作）。

## 8. 红线继承（v2）

- **transform/opacity only**：全部 FLIP + opacity；**唯一例外 = 幽灵表面 border-radius**（paint 属性零 reflow；仅限 body 级克隆件、随元素删除绝迹）——**例外资格待用户拍板 ⑥**，否决则整体降级 R-B（§4）。逐帧 JS 写样式仍为零（双 rAF 一次性终值）。
- **RM**：requestAIClose 判据含 RM → 直切；正向 RM 早退不变；`aiMorph` 恒 false 时两条 ct 规则永不现身，既有 RM 块两行零改动即覆盖双向。
- **≤1023 零触达**：新 CSS 全落 1024 块；反向判据含 isDesktop；watcher 早退。
- **66px 命中盒站桩**：双向不参与缩放；反向全程根 v-show 隐（display:none）= 命中盒不可点（§7.3），落定才复位。
- z 表补记：46 表面 / 47 领结（双向共用）。

## 9. 性能注记（v2 增量）

- will-change 生命周期不变：写死在幽灵 CSS，建层即加、remove 即绝迹；常驻元素永禁。
- R-A 增量成本核算：border-radius 过渡在已提升合成层的**纯色面**上逐帧重栅格（无内容、无文字），400×816 @400ms，实测级可忽略；**严禁**把 radius 例外扩到 #ai-panel/.grip/.bubbles 等常驻元素（内容层重栅格代价 + 红线侵蚀）。
- 反向面从大缩到 44：合成层终栅格按起始大面复用下采样，纯色无糊感；领结走 .6364→1 放大向——起栅 22px 放大到 22 感知（scale 回 identity）无超采样需求。

## 10. 落点文件与改动点（v2）

**style.css**（1024 块内，RM 块不动）：
1. 新增 `#ai-panel.chatwin.ct-morph.open`（正向延迟，同 v1）。
2. **新增** `#ai-panel.chatwin.ct-out { opacity: 0; transition: opacity .10s linear, transform 0s .24s; }`（§7.2，transform 值不重复声明）。
3. 新增 `.bp-morph-surface`：fixed/44×44/`border-radius:22px`/background:var(--surface)/chatwin 双 box-shadow/无 border/z-index:46/pointer-events:none/will-change:transform,opacity/**transition: transform .28s c, border-radius .28s c, opacity 60ms linear 220ms**（R-A 版，v3 ×0.7；时长/延迟反向由 JS inline 覆写）。
4. 新增 `.bp-morph-ic`（同 v1，z 47）。
5. 新增 `.bp-morph-surface.bp-morph-out, .bp-morph-ic.bp-morph-out`（快融，同 v1）。
6. 删除 `.bp-fly-*` 两条（`.bp-fly` 全仓清零）。

**BubblePeek.js**：`startContainerMorph()`（正向，v1 §10 + radius inline 终值）；**新增** watch(state.aiMorph, pre 承重注释) + `startReverseMorph()` + `abortMorph()` 双向共用（§6.1 幂等）；`rectOfLayout`/`centerOf` 复用；onGripClick 一行改。

**app.js**：① state 增 `aiMorph: false`；② **新增 `requestAIClose(via)`**（判据链 + 同 tick 双赋值），:1063/:1198/模板 :1727 三调用点改经它（toggleAI 保留给开路径原样）；③ 模板两绑定扩展：bubble-peek `:visible="!state.aiOpen && !state.aiMorph"`、#ai-panel `:class` 追加 `'ct-out': state.aiMorph === 'reverse'`。onPeekPick/onProposalAsk/applyBootRightSlot 函数体零改动。

## 11. 测试钉家族（v2 增量，并入 test_grip_container_transform_pins）

v1 六组维持（其中 surface transition 断言改为三挂含 `border-radius .4s`），新增：
1. **反向入口判据钉**：app.js 含 `function requestAIClose`；三处关面点（`requestAIClose('user')` 于 Esc 支与 @close 模板、`requestAIClose('system')` 于 <1280 watch）且该三点旧 `toggleAI(false)` 直调不得再现；判据链含 `chatPinned`、`aiMorph === false`、RM 三守卫字符串。
2. **握把让位旗标钉**：app 模板 `:visible="!state.aiOpen && !state.aiMorph"`（双影唯一解的封条）+ `:class` 含 `'ct-out'`。
3. **反向时序钉**：`.ct-out` 规则含 `opacity .12s linear, transform 0s .32s` 且**不含** translateX 藏身值（单一事实源）；closed 原规则双断言续存；BubblePeek 含 `startReverseMorph`、`bp-morph-out`、400 兜底、watcher pre 承重注释字符串。
4. **并存禁入钉**：`.bp-fly` 全仓清零；bp-morph 只在 1024 块（次数等式钉）。
另：AGENTS.md z 表补 46/47 行。

## 12. 验收截图清单（v2 增量；:9888、1440×900、has-dock；慢放取证法同前：临时 .4s→2s / .32s→1.6s / 兜底 6000，截完还原）

v1 九组维持（正向 1–9），反向新增：
| # | 点位 | 验什么 |
|---|---|---|
| 10 | 反向 t≈60 | 表面满幅盖面、内容已半淡出、**握把不在场**（无提前复活） |
| 11 | 反向 t≈180 | 表面收缩过半（圆角熔化中、领结 14→22 途中）、面板本体已无影 |
| 12 | 反向 t≈340（落定后） | 握把完整复活（领结 22/gpill/内环齐全）、**无幽灵残渣、无领结双影** |
| 13 | 正向进行 200ms 时 Esc | 快融 + 直切关、无级联反向、重开仍能 morph（旗标无卡死） |
| 14 | 反向进行中点气泡 pick | 反向快融中止 + 淡入开门（§6 场景 2） |
| 15 | 图钉态 X 关 / <1280 自动关 / RM 关 | 三条恒直切对照（slot 直关、无层生成） |

## 13. 需用户拍板点（v2 更新版）

1. 图钉态双向直切（v1 ①，仍待确认）。
2. 非握把入口保持淡入（v1 ③）。
3. 接管首帧 44px 材质差 1 帧豁免（v1 ④；v2 反向落定帧同款复用）。
4. **反向时序值**：v3 定稿——开 280ms/收 240ms、内容 0→100 先走、表面 30→230 迟拢、握把落定帧复活——数值认可？
5. **圆角注册例外 R-A（新增拍板 ⑥，重要）**：v1 §4 公式错误本轮已纠（正确物理：感知圆角 = CSS 圆角 × scale），纠后结论 =「不开口必有一端形状错误且错在大面」。请对 border-radius 过渡「仅限 morph 幽灵」做最终裁决（R-A 推荐 / R-B 降级兜底）。
6. **握把让位旗标扩展（新增拍板 ⑦）**：`visible=!aiOpen` → `!aiOpen && !aiMorph`（反向全程握把隐去、落定同帧复活）——让位语义的过渡段延伸，接受？
7. 旧 ②（关面无反向）已由用户裁决**移除**（本返工的起因本身）。
