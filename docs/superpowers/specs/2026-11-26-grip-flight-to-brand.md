# 握把 → AI 管家面板 动效交互规格（2026-11-26，已实现 · 含 §7 振荡修复修正案）

法源：用户原话「svg 在图标中心，hover 后图标左移，整个图标进入页面贴着右侧边缘，点击后图标动画过渡到 ai 面板图标所在位置，ai 面板淡入」。
本文 = 实现唯一依据。零文案改动。设计者：designer 子会话；实现与浏览器验收：orchestrator。

## 0. 现状核实（实现前请复读这三条，与直觉不同）

- **C1 `.grip` 当前无任何 transition**（style.css:2320-2327）。hover 滑入是全新机制，不是「改时长」。
- **C2 chatwin 开合当前是 translateX 滑入**：`.chatwin` 块（style.css:2361-2368）只覆写 transform 值，transition 继承基础 `#ai-panel`（style.css:303 `transform .25s cubic-bezier(.32,.72,0,1)`）。要做「淡入」必须**覆写 transition 本身**，且见 §3 的关闭陷阱。
- **C3 桌面关闭态 `.ai-brand` 量不到 rect**：`#ai-panel` 外壳常驻 display，但内层 `AIChatPanel` 是 `v-show`（app.js:1722）——关闭时 display:none，getBoundingClientRect 全零。飞行目标必须走 §2.3 的 offsetParent 链量测（transform 无关），不跟开启动画赛跑。

其余与任务描述一致：grip 44px / right:-22px / translateY(-50%)；grip-ic left:4px（要改）；gpill top:-7 left:-8；bubbles right:26px（= 出屏 22 + 缝 4）；has-dock 把 grip/bubbles 改 `top: calc(72px + var(--dock-h))` 且 `transform:none`（= 放弃 Y 居中）；ai-brand 32px 圆 / 内 svg 14px / 配色 wash 8% + inset 环与 grip 同款；ICONS.bowtie 单源；BubblePeek 根 `v-show="visible"`（visible=!aiOpen），150ms arm/disarm 只管 `hover`（气泡栈显隐），grip 本体不吃 hover。

## 1. 三态几何

### 1.1 总开关：`bp-in` 旗标类（本次新增的唯一 hover 状态源）

hover 滑入**不用 `:hover` 伪类驱动**，改由 BubblePeek 既有 `hover` ref 驱动：根 div 绑定 `:class="{ 'bp-in': hover }"`。

理由（拍板）：
- grip 滑入与 bubbles 跟随位移必须**同帧同源**，否则过渡期间气泡栈与钮体重叠或缝隙漂移；`hover` ref 是两簇唯一共有的状态源。
- 与 150ms 迟滞天然同步：指针离开握把 → disarm → 150ms 后 `hover=false` → 钮体与气泡**同帧**滑出。`:hover` 会在离开瞬间直切钮体而气泡还挂着，两套时序打架。
- 迟滞机制本体（arm/disarm、桥接）**零改动**。

### 1.2 静止态（非 hover，面板关）

- `.grip` 位置不动：`right:-22px; top:50%; transform:translateY(-50%)`。
- **svg 居中方案（改掉 left:4px）**：`.grip .grip-ic { left: 50%; top: 50%; transform: translate(-50%, -50%); }`（其余盒属性不变）。
- **拍板读法 + 必告知用户的视觉后果**：svg 居钮体几何中心后，静止态钮体右半出屏，14px 领结恰好骑在视口右缘上——**静止态领结被屏缘裁掉右半，只剩左半露出**。这不是 bug，是「半隐」语言从钮体延伸到图标：用户 hover 前看到的是「半个领结探进来」，hover 后完整成形。用户明说不要「居可见半区」，此为字面兑现；此效果列入验收截图 #1，用户看了不认可再谈微调（备选微调位：静止态 svg 缩到 12px 减裁切面积——默认不做）。
- gpill 不动（钮的绝对子元，钮动它自动跟——「徽标跟不跟」的答案：**跟**，它本来就在钮上）。
- 过渡声明加到 `.grip` 本体：`transition: transform .26s cubic-bezier(.32,.72,0,1);`（复用项目抽屉曲线族）。

### 1.3 hover 态（`bp-in` 在场）

**歧义拍板：「hover 后图标左移」读作「钮带 svg 整体左移」，svg 无独立位移，全程居钮体中心。**
理由：需求 1 的全部怨气就是 svg 不居中；若 hover 再给 svg 加相对位移，等于把「歪」做进动画里，两条需求自相矛盾。「整个图标进入页面」的「整个」即整体单位。

位移量与贴边验证：`.grip` 保持 `right:-22px` 不改（红线），滑入 = `translateX(-22px)`。钮体右缘原在视口缘外 22px，左移 22px 后右缘**恰好落在视口右缘（贴边，不重叠不露缝）**；钮体全宽 44px 入屏。translate 与既有 translateY(-50%) 可交换，写成：

```
.bp-in .grip            { transform: translateY(-50%) translateX(-22px); }
.has-dock .bp-in .grip  { transform: translateX(-22px); }              /* has-dock 无 Y 居中度量，不能带上 translateY */
.bp-in .bubbles         { transform: translateY(-50%) translateX(-22px); }
.has-dock .bp-in .bubbles { transform: translateX(-22px); }
```

- **气泡栈必须跟着滑**：不滑的话钮入屏后与气泡右缘（right:26px）重叠 18px（44−26）。跟滑后 4px 缝语义在 hover 态原样成立（静止态气泡不可见，26px 的「出屏 22+缝 4」算式退役为历史注记，值不改）。
- **选择器顺序承重**：这四条必须写在既有 `.has-dock .grip, .has-dock .bubbles`（style.css:2357）**之后**——`.bp-in .grip` 与 `.has-dock .grip` 同特异度，靠源码序决胜；`.has-dock .bp-in ...` 特异度更高，负责 dock 态 hover。
- 动画表现（自然结果，无需额外机制）：气泡栈 v-show 出现即定位在最终位（display:none→block 不跑 transition），钮体从静止位滑向它——「握把凑到纸条跟前」的读法。退出时同帧收（v-show 隐藏 + 类移除同时），钮体滑出可被看见，与现状手感一致。
- 26px→4px 缝隙收拢过程中无任何重叠/回弹问题：translate 全程 transform，零 layout。

### 1.4 点击瞬间

`hover` 可能为 true（正在 hover 才能点到）。此时钮体处于滑入过渡中途——**起始 rect 用 `gripEl.getBoundingClientRect()` 现场量**（rect 含 transform 实时插值），飞行永远从钮体「此刻真身」起飞，无特判。

## 2. 点击飞行动画

### 2.1 机制选型：克隆幽灵（不搬本体）

| 方案 | 判定 |
|---|---|
| 复用 `.grip` 本体做 FLIP | ❌ 需要给 `visible=!aiOpen` 塞第三个态（flying 时不许隐藏），污染「面板在场握把让位」的既有语义，且 v-show 根隐藏与本体动画互斥 |
| **克隆幽灵（body 级两个定层 span）+ FLIP 位移** | ✅ 组件状态机零改动（点一下 grip 照旧随 aiOpen 立即让位）；视觉连续性由幽灵一帧不差地接手 |

**幽灵造型 = 复刻 ai-brand 的两层分离**（这是本设计的核心：握把与 ai-brand 本就同配色同血统，点击 = 领结回巢）：
- `.bp-fly-circle`：44px 圆，wash 底 + inset 环（抄 .grip 的 background/box-shadow 两条声明），负责 **位移 + 缩到 32px + 末段淡出**（淡出消解 grip 的外投影与 ai-brand 无投影的差异）。
- `.bp-fly-ic`：14px 领结（`ICONS.bowtie` 同一单源），负责**位移，全程 14px 恒尺不落尺寸**（44 钮内 14 与 32 圈内 14 两端点尺寸本就相同，恒尺才是正确插值；若连 svg 一起 scale，落点会 10.2px 跳回 14px——禁用整体 scale 方案）。落位瞬间与 ai-brand 的 14px 领结像素级重合，零跳变收口。
- **不克隆 gpill**（落点无对应物，跟着飞会悬空）。
- z-index **46**，理由：飞行途中面板正在淡入，领结必须**盖在面板之上**飞（藏进半透明面板再露头 = 演出断裂）；盖过 chatwin(45)、压在用户可操作层——下拉(50)/confirm(90)/toast(100)——之下；高于握把旧层 40 但彼时握把已隐。46 在表内 45 与 50 之间取空位。

### 2.2 时序编排（t=0 = click 事件）

| 时刻 | 动作 |
|---|---|
| 0ms | ① `start = grip 现场 rect`；② 幽灵两层按 start 中心 append 到 body（**同帧盖住真握把**）；③ `$emit('expand')` → toggleAI(true)（app.js 零改动）→ aiOpen=true → grip 所在根 v-show 隐藏 |
| 0ms 同帧 | grip 隐藏与幽灵在场互补——视觉零空隙。幽灵是 body 级，不受根隐藏牵连 |
| ~nextTick | Vue 打补丁完成：`#ai-panel` 挂 `.open`、AIChatPanel v-show 恢复布局 → **量目标**（§2.3） |
| nextTick + 双 rAF | 对两层写 transform（确保首帧定位样式已合成，过渡能跑起来） |
| 8ms→338ms | **面板淡入**：300ms（§3） |
| 0→420ms | **飞行**：420ms `cubic-bezier(.32,.72,0,1)`（同曲线族：快起步、缓落巢）。circle：`translate(dx,dy) scale(0.7273)`（32/44）+ opacity 另挂 `120ms linear 280ms` 的延迟过渡淡出；ic：`translate(dx,dy)` 恒尺 |
| ~338ms | 面板全显——领结落巢（420ms）时巢已完全可见，落座而非开盲盒 |
| 420ms | `transitionend` 收口，删两层幽灵；`setTimeout(remove, 520)` 兜底（transitionend 可能被 tab 切走吞掉） |

- 握把隐藏时机：**先隐（同一帧）再飞**——见上表，不存在「空握把在场」或「双领结并存」的任何一帧（幽灵从第 0 帧就在）。
- 连点防护：点第一下 grip 已让位，物理上无第二击；再给 `flyToBrand` 加单例守卫（新飞行先 `remove` 上一幽灵）。
- RM（prefers-reduced-motion）：`matchMedia('(prefers-reduced-motion: reduce)').matches` → **不建幽灵**，直接 `$emit('expand')` 直切。气泡迟滞逻辑不碰。

### 2.3 目标量测（C3 陷阱的可靠解）

`#ai-panel .ai-brand`（AIChatPanel.js:770）在 nextTick 时 display 已恢复、但面板 transform 还在从屏外滑入——**getBoundingClientRect 会读到动画中间值，禁用**。改用 **transform 无关的 offsetParent 链**（transform 不改 offset 系列布局值，读到的直接就是 open 态终位）：

```js
function centerOf(el) {            // 沿 offsetParent 链累加 = 终开态视口坐标
  let x = el.offsetWidth / 2, y = el.offsetHeight / 2
  for (let n = el; n && n !== document.body; n = n.offsetParent) x += n.offsetLeft, y += n.offsetTop
  return { x, y }
}
```

`#ai-panel` 是 fixed → 链在 body 处自然终止（fixed 元素的 offsetLeft 即其布局终位，chatwin closed 态只靠 transform 藏身、布局盒恒等于 open 盒——终位天然可测）。**fallback**：若 `brandEl.offsetWidth === 0`（量不到，理论上仅 chatPinned 形态切换瞬间）→ 幽灵直接删除（宁可不飞，不许飞歪）。chatPinned（chat-slot）与 chatwin 两种形态共用此机制，目标自适应，无需分叉。

### 2.4 收口

`remove` 幂等（`circle.remove(); ic.remove()` 二次调用无害）。面板开成 chatwin / chat-slot 均收口一致：幽灵没了、ai-brand 亮着、握把隐着（既有语义）。

## 3. 面板淡入（含一个必须防的坑）

**作用元素**：`#ai-panel.chatwin`（仅桌面浮窗态；chat-slot 图钉态保持现状 width 直切、mobile 抽屉零触达）。

**机制 = 纯 CSS 改 transition 声明，JS 零参与**（开/关/快捷键/气泡 pick 全入口统一白嫖）：

```
#ai-panel.chatwin        { opacity: 0; transition: opacity .3s cubic-bezier(.32,.72,0,1), transform 0s .3s; }
#ai-panel.chatwin.open   { opacity: 1; transform: none; transition: opacity .3s cubic-bezier(.32,.72,0,1), transform 0s 0s; }
```

- **关闭陷阱与解法（承重）**：transition 在「迁出目标状态」的规则里取值。若只在 `.open` 挂 opacity 过渡，关面板瞬间 transform 值跳回屏外 translate（无过渡）→ 面板当帧消失、opacity 在屏外空演。故 closed 规则声明 `transform 0s .3s`（transform 变更**延迟到淡出走完再跳**，面板原位淡完才闪出屏），open 规则声明 `transform 0s 0s`（开屏时先瞬移入位再淡入）。方向不对称全靠双规则表达，这是本条的全部机关。
- 淡出 300ms（与淡入同值，出入对称；关闭路径上 ai-brand 原地淡没、握把当帧回归——不做反向飞行，V1 边界，见 §4.7）。
- 既有 `transform: translateX(calc(100% + var(--dock-w) + 14px))`（closed 藏身式）**一字不改**，它从「动画载体」降级为「隐藏手段」。
- **设计变更申报**：chatwin 开合由滑入改淡入，影响所有桌面开入口（palette、气泡 pick）。理由：滑入的位移矢量（自右缘）与本次飞行矢量**正面打架**（两条动线同方向抢戏）；淡入让飞行成为唯一动体，单焦点编排。任务非回归清单未含 chatwin 滑入，判定可改；**验收时明示用户这一条**。

## 4. 边界清单

| # | 场景 | 处置 |
|---|---|---|
| 4.1 | reduced-motion | 无幽灵（JS 旗标）；grip/bubbles 无滑移（既有 RM 块 `transition:none` 使 `.bp-in` 终值直切，钮体瞬进瞬出）；面板直开直关（既有 RM 块 `#ai-panel.chatwin` transition:none 连同 §3 的 transform 延迟一并归零——**确认保留该既有规则勿删**） |
| 4.2 | has-dock | 钮在 top:340 带：`.has-dock .bp-in .grip` 只 translateX 不带 Y 居中；飞行起点=现场 rect，终点=brand 终位，天然适配，无特判 |
| 4.3 | 飞行中途 Esc/关面板 | **不中止，任其落位**（全程 420ms，可操作窗口极小；面板 300ms 淡出与幽灵落位并行无害，幽灵 transitionend 照常自删）。不加 watcher——为 420ms 引入状态机是本末倒置 |
| 4.4 | 连点 | 第一击握把即隐（物理防重）+ flyToBrand 幽灵单例守卫兜底 |
| 4.5 | hover 迟滞 × 点击竞争 | 点击时钮可能停在滑入中途——rect 现场量已覆盖；点击后根 v-show 隐藏，hover ref 残留 true 无害（grip/bubbles 不可见；再入 arm 复位），气泡不会残留在面板旁（既有行为，零回归） |
| 4.6 | gpill | 钮的绝对子元，hover 滑入**自动跟钮**（答案：跟）；飞行幽灵**不克隆**徽标；钮让位徽标同帧隐（既有） |
| 4.7 | 关面板 | 无返回动画（300ms 淡出 + 握把瞬时回归=现状手感），反向飞行不入 V1 |
| 4.8 | chatPinned（chat-slot） | 面板不淡入（in-flow 宽度直切=现状），飞行动作照旧（brand 在 slot 头部同样可测）；量不到走 2.3 fallback |
| 4.9 | ≤1023px | 全部新 CSS 落在既有 `@media (min-width:1024px)` 与气泡壳内，JS 飞行仅 grip 可达=桌面专属——零触达红线保住 |
| 4.10 | 视口宽 <520（chatwin 宽 min(400,100%−120)）在 1024 断点内取不到 400 | 无影响：目标 offset 链实量，无硬编码 |
| 4.11 | 静止态领结被视口右缘裁半（§1.2） | 设计意图声明过的验收项，截图 #1 让用户过目 |

## 5. 落点文件与改动点

**style.css**（均在既有 `@media (min-width:1024px)` 气泡面块内，除 RM 块）：
1. `.grip`（:2320）— **改**：追加 `transition: transform .26s cubic-bezier(.32,.72,0,1)`。
2. `.grip .grip-ic`（:2331）— **改**：`left:4px; transform:translateY(-50%)` → `left:50%; transform:translate(-50%,-50%)`。
3. 紧随 `.has-dock .grip, .has-dock .bubbles`（:2357）**之后新增** §1.3 四条 `bp-in` 规则（源码序承重）。
4. `#ai-panel.chatwin`（:2361）— **改**：追加 §3 closed 行（opacity 0 + 双 transition）。
5. `#ai-panel.chatwin.open`（:2368）— **改**：追加 §3 open 行（opacity 1 + 双 transition）。
6. **新增** `.bp-fly-circle` / `.bp-fly-ic`（fixed、z-index:46、transition 声明、circle 抄 grip 的 background+box-shadow 两值、ic 抄 grip-ic svg 描边组）。
7. RM 块（:2377）— **不改**（既有两行恰好覆盖全部新过渡，见 4.1）。

**BubblePeek.js**：
1. 根 div — 加 `:class="{ 'bp-in': hover }"`。
2. grip 按钮 — `ref="gripEl"`；`@click="$emit('expand')"` → `@click="onGripClick"`。
3. **新增** `onGripClick()`（§2.2 三步序）+ `flyToBrand()`（幽灵建层/双 rAF 写 transform/420ms transitionend+520ms setTimeout 双保险收口/单例守卫）+ `centerOf()`（§2.3）+ RM 旗标函数。`nextTick` 从全局 Vue 解构。ICONS 已在作用域。
4. arm/disarm/buildPeek/emits 契约——**一字不动**。

**app.js / AIChatPanel.js**：**零改动**（toggleAI、onPeekPick、v-show 结构、ai-brand 模板全部原样；淡入纯 CSS 承接）。

## 6. 验收截图清单（:9888，1440×900 桌面视口，文档页 has-dock 态为主）

| # | 状态 | 验什么 |
|---|---|---|
| 1 | 面板关，静止 | 领结骑右缘被裁半（§1.2 设计意图过目）；gpill/描边正常 |
| 2 | hover 握把 | 钮全显**贴右缘无缝无叠**、svg 居钮心；气泡栈距钮 4px；gpill 已随钮入屏 |
| 3 | 点击后 ~200ms（慢放辅助：可临时把 420 改 1500 截完改回） | 幽灵两层在飞、圈在缩领结恒尺；面板约半透明 |
| 4 | 飞行结束 ~500ms | ai-brand 完好、无幽灵残渣、握把已隐 |
| 5 | 面板关闭后 ~350ms | 面板完全消失不残影（closed 的 transform 延迟机关生效点）；握把已回 |
| 6 | 点气泡 pick（chat dest）开面板 | 淡入同样生效、无幽灵 |
| 7 | 图钉态开面板 | chat-slot 直切正常、幽灵落 slot 头或按 fallback 无残留 |
| 8 | DevTools 模拟 reduced-motion 点击 | 直开直关、无滑移无幽灵 |
| 9 | 390px 移动视口文档页 | 零握把零新类（红线例行） |

截图 1/2/3/4 为用户拍板关键帧；3 的慢放件仅为截图取证，时长终值仍 420ms。

## 7. 修正案：hover 振荡修复（2026-11-26 用户实测「反复横跳最多两次」）

**根因**：§1.3 把 translateX 打在 `.grip` 按钮本体——命中区随视觉滑移（静止态屏上命中段
1418..1440，滑入态 1396..1440），边界附近指针与移动元素互相追逐，enter/leave 振荡，
150ms 迟滞吸收不了整个来回。

**修复（命中区站桩、滑移下沉视觉层）**：
- `.grip` = 纯命中盒 `width: 66px`（44 视觉宽贴右 + 22 滑程向左），不画圆、不动、
  `background: transparent`；aria-label/title/pointerenter/leave/click/ref 全留按钮
- 新增 `.grip-face`：44px 圆视觉层（absolute right:0 top:0，携原底/环，`pointer-events:none`，
  `transition: transform .26s`）；`.grip-ic`/`.gpill` 移入其内（定位声明值不变）
- hover 规则坍缩为单条 `.bp-in .grip-face { transform: translateX(-22px); }`
  （dock 与否同一表达；`.bp-in .grip`/`.has-dock .bp-in .grip` 退役）；气泡两条不变
- focus 环改挂 `.grip:focus-visible .grip-face`；RM 块选择器追加 `.grip-face`
- `flyToBrand` 起飞 rect 改量 `.grip-face`（按钮盒比圆宽 22px，量按钮盒圆心必歪）

**安全性论证**：命中盒 [缘−66, 缘] ⊇ 视觉圆任一时刻位置（静止 [缘−44,缘+22]∩屏、
滑入 [缘−44,缘]），指针归属对命中盒永不因滑移改变——追逐回路在几何上不存在。
**代价（设计已接受）**：静止态向左 22px 空手触发 hover 的提前量手感。
**验收增补截图**：原 #1/#2 不变（视觉零变化）；振荡以真指针往复 hover 十次零跳变为准。
