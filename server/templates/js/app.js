/* Vue 3 App 入口：全局状态 + 组件注册 + 轮询 */
const { reactive, provide, ref, computed, watch, nextTick, onMounted } = Vue

import { api } from './api.js'
import { showToast } from './utils/toast.js'
import { guardSwitch, createAttemptBox } from './utils/docNav.js'
import { docHash, parseHash } from './utils/vaultLinks.js'
import { setupMarkdown, renderMarkdown } from './utils/markdown.js'
import { buildToc, scrollToHeading, startScrollspy, stopScrollspy, computeActiveHeading, ensureVisible, flashHeading } from './utils/toc.js'
import { FileTree } from './components/FileTree.js'
import { SearchPanel } from './components/SearchPanel.js'
import { TrashPanel } from './components/TrashPanel.js'
import { EditorPane } from './components/EditorPane.js'
import { TopBar } from './components/TopBar.js'
import { AIChatPanel } from './components/AIChatPanel.js'
import { MobileSheet } from './components/MobileSheet.js'
import { ConflictBanner } from './components/ConflictBanner.js'
import { ProposalsPage } from './components/ProposalsPage.js'
import { DocRelated } from './components/DocRelated.js'
import { MonitorPage } from './components/MonitorPage.js'
import { Home } from './components/Home.js'
import { SettingsPage } from './components/SettingsPage.js'
import { FabMenu } from './components/FabMenu.js'
import { RightDock } from './components/RightDock.js'
import { BubblePeek } from './components/BubblePeek.js'
import { ICONS } from './utils/icons.js'
import { isPrivacyScoped } from './utils/privacy.js'
import { isMachineZone } from './utils/machineZone.js'
import { drawerNext, escTarget, loadSlots, saveSlots } from './utils/shellState.js'
import { dedupeAppend } from './utils/peekFeed.js'

// 初始化 markdown 渲染器
setupMarkdown()

// ─── 全局状态 ───
const state = reactive({
  currentPath: null,
  previewMode: true,
  dirty: false,
  sessionId: 'web-' + Date.now(),
  files: [],
  dirs: [],
  docsLoaded: false,      // 首次 loadDocs 成功落定（304→null 亦算——树有旧值）：假空态修复旗（backlog #20），「无匹配文档」只在此后成立
  aiOpen: false,
  filePanelOpen: false,   // 移动端文件面板 overlay（<1024px，spec §3.5）
  searchDrawerOpen: false, // 移动端搜索抽屉（<1024px）
  moreMenuOpen: false,  // 移动端更多菜单
  tocOpen: false,       // 本文目录浮层（P4-3）
  conflict: null,       // { toolName, path } | null
  docContent: '',        // 当前文档内容
  docLoading: false,     // openDoc fetch 在途（骨架屏源旗标，backlog #20）：EditorPane 经阈值门消费，与「有旧内容」合成两分支判据
  docMissing: false,     // 当前文档加载失败（404，目检轮 A）：锁编辑/保存/下载——保存 = PUT 重建幽灵文档
  revisionsForDoc: null, // 修订历史定向取数（spec 2026-12-09 §5，卡视图退役 T14）：{path, revisions}|null——openDoc 与文档内容
                         // 同批并行 fetch（不 await，失败静默）；消费方 EditorPane 以 path === currentPath 门控，
                         // 迟到响应不跨文档；面板 = 文首修订时间线（DOM 后处理，非 v-html 内容）
  notifOpen: false,
  notifications: [],
  unreadCount: 0,
  relOpen: false,         // 关联面开合（spec §6.4 候选①；≥1024 桌面浮层 / 861–1023 平板侧栏两态，2026-11-23 浮层化；内容 = 当前文档）
  relSheetOpen: false,    // 关联 bottom sheet 开合（spec §6.4 候选① 移动 ≤860px：80vh 抽屉）
  memoryStatus: null,     // GET /api/memory/status（九态 + 触发 + 召回 + snapshot 降级计数）
  memoryProposals: null,  // GET /api/memory/proposals（null = 尚未轮询）——MonitorPage 异常清单/采纳提案卡面数据源
  recallDataVersion: 0,   // 召回数据版本号：每次搜索完成 / search_docs tool_result ++（§2 D2 事件失效：监控页 L2 静默重拉的客户端信号）
  tagOptions: [],         // tag 选择器共享单一源（P1 修复 2026-12-23）：桌面/移动两 SearchPanel 实例共用；
                          // refreshTags() 唯一取数点（boot 首取/激活重取/写点 bump），组件侧只消费
  monitoring: false,      // 后台监控页 L1（独立页面，与 L0 控制台面板互斥；入口 window.openMonitorPage）
  settingsOpen: false,     // 设置浮层（spec 2026-11-22 §6 modal 改版：侧栏底部齿轮 + 深链 #settings；不占主页面，可与任何页面共存）
  settingsTab: 'ai',       // 设置浮层开层段（T6）：值域 = SECTIONS 段 id，未知值兜底默认段 'ai'
  settingsCloseSeq: 0,     // 关闭请求信号（Escape 链最高优先支发；dirty 守卫在组件内，取消即不关）
  settingsSavedSeq: 0,     // 保存成功信号（组件 200 后递增）——config 改动不产 change_log 行，树靠它即时刷新
  privacyDirs: [],        // /api/docs 顶层 privacy_dirs 回显（spec 2026-11-18 §2.5，display-only：首段匹配挂锁/弱色，真源=config.yaml）
  trashItems: [],         // 回收站 batch 列表（GET /api/trash，deleted_at 降序；P4-4）
  trashLoaded: false,     // 首次 loadTrash 成功落定：假空态修复旗（backlog #20），「回收站是空的」只在此后成立
  rollbackCalls: [],      // 最近调用组（GET /api/memory/rollback-calls，最新在前；监控页⑦块，spec 2026-11-14）
  homeRefreshSeq: 0,      // 首页重取信号（++ 即 Home 重新拉数）：监控页退出时触发（spec 2026-11-22-home-butler-landing §6.3）
  drawer: null,           // 沉浸式壳 W1（plan 2026-11-22-immersive-shell）：桌面抽屉唯一源
                          //（2026-11-23 检索页收缩值域 'file'|'trash'|null——'search' 升格 view 页态；
                          //  monitor 不入抽屉态——批准偏离：监控态由 state.monitoring 单实例承担，
                          //  桌面 mwrap 重塑宽抽屉；移动旗标另路不动）
  view: 'home',           // 沉浸式检索页（spec 2026-11-23 §3/§9）：主区页态 home|doc|search|proposals（search 桌面专属旗标——
                          //  移动三补挡住一切置位路径；proposals 双端皆页态，spec 2026-11-25 §2）；显示优先级 monitoring > search > doc > home 由模板门实现
  ppId: null,             // 提案页选中记录（spec 2026-11-25：#prop/<id> 深链单源，app 单点写；
                          //  id 寻址——spec 2026-12-07：relpath 合成寻址层退役，数字主键即卡片地址）
  ppFilter: false,        // 提案页筛选浮层旗标（Task 5）
  ppHelp: false,          // 提案页键位帮助浮层旗标（Task 5）
  ppReject: null,         // 提案页驳回浮层旗标（选中提案的 id；Task 5）
  ppTrail: false,         // 提案详情「变更轨迹」折叠展开旗标（Task 5）
  ppSrcOverlay: false,    // 来源列浮层旗标（1024–1279 档，Task 6 写入）
  aiPrefillText: '',      // 问管家模版句注入（Task 7；seq 驱动重复触发）
  aiPrefillSeq: 0,
  chatPinned: false,      // 沉浸式壳 W5（T7，spec §4A）：聊天面板图钉态——false=右缘 .chatwin 浮窗 /
                          // true=.chat-slot in-flow 右槽（并入 mdvault.shellSlots.right='ai' 持久化）
  aiMorph: false,         // container-transform（spec 2026-11-26 §7.3 拍板⑦）：false | 'forward' | 'reverse'——
                          // morph 交接窗口握把让位（visible=!aiOpen&&!aiMorph）+ 面板 ct-morph/ct-out 瞬态规则挂载源；
                          // 落定/快融同点清除（BubblePeek 收口处理器唯一写 false 位）
  peekReplies: [],        // 气泡栈「管家回话」源（浮窗不可见时完成的 assistant 行；cap5 同 run 戳去重）
  searchHighlight: null,  // 搜索跳转正文高亮落账（spec 2026-11-24 §4）：{ path, terms } | null——
                          // onSearchPick 写；非搜索 openDoc / 编辑态清零；terms=后端召回词元（小写，可空）
})

// ─── 二级边栏（spec §3.4）：纯内存 activePanel，两面板 v-show 常驻 ───
const activePanel = ref('file')

// ─── EditorPane ref（用于调用 triggerPageTurn）───
const editorPaneRef = ref(null)
// ─── FileTree ref（spec §4.1：expandToPath / revealActive）───
const fileTreeRef = ref(null)
// ─── AIChatPanel ref（点击落账：ai 面 query 归因 = 会话内最近 search_docs query）───
const aiChatRef = ref(null)
// ─── FabMenu ref（沉浸式壳 W1）：T3 Esc 链经 closeIfOpen/isOpen 消费（defineExpose 面）───
const fabRef = ref(null)
// ─── 目录条目（P4-3）：文档重渲染后重建（flush post = v-html 已 patch，与 renderedHtml 同款时机）───
const tocItems = ref([])

function refreshTocEntries() {
  const pv = editorPaneRef.value && editorPaneRef.value.previewEl
  tocItems.value = buildToc(pv)
}

// ─── 核心操作 ───
let lastChangeTs = Date.now() / 1000

/* ─── 动效编排（GPU 路径：transform/opacity；reduced-motion 下全部降级为直切/纯 opacity，
   见 style.css 尾部「动效层」分节；互斥契约不变：开页→L0 收起、返回→面板不自动重开）─── */
const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches
// ─── 桌面/移动断点唯一 reactive 源（沉浸式壳 W1）：壳组件 v-if 挂载条件（FAB；T3 续用）───
// 旧内函数形 `() => window.innerWidth >= 1024` 非 reactive 且函数对象在 v-if 恒真值——
// 经排查全仓无模板消费者，原位换成 matchMedia 驱动的 ref（跨断点 v-if 自动翻，Review Focus 2 的地基）
const desktopMq = window.matchMedia('(min-width: 1024px)')
const isDesktop = ref(desktopMq.matches)
desktopMq.addEventListener('change', (e) => { isDesktop.value = e.matches })

/* ─── 沉浸式壳 W1 抽屉层（plan Task 3）───────────────────────────────────────
   桌面抽屉唯一源 = state.drawer（'file'|'trash'|null，2026-11-23 检索页收缩），计算属性统一喂模板；
   移动 ≤1023px 走既有 filePanelOpen/searchDrawerOpen 旗标，本层在移动恒不生效（红线）。
   批准偏离（T3 备案）：监控不并入 drawer 值域——state.monitoring + MonitorPage 单实例保留
   （双实例 = 双轮询），桌面由 style.css min-width:1024px 把 .mwrap 重塑为 absolute 悬浮
   宽抽屉（宽 min(920px, calc(100vw - 96px))，画谱同 panel-shell），移动整页接管原样。 */
// 图钉钉左槽（计划 Self-Review 1 并入 T3）：tree=true 时文件抽屉桌面升级为 in-flow 左槽
//（宽 260、无投影、文档区挤压）；持久化 mdvault.shellSlots（T7 接线 right 槽，本任务只做 tree）
const LS_SLOTS = 'mdvault.shellSlots'
function readSlotsRaw() {
  try { return localStorage.getItem(LS_SLOTS) } catch (e) { return null }  // 隐私模式 → 默认槽位
}
const slots = ref(loadSlots(readSlotsRaw()))
function persistSlots() {
  try { localStorage.setItem(LS_SLOTS, saveSlots(slots.value)) } catch (e) { /* 静默（先例同形） */ }
}
function toggleTreeSlot() {
  if (slots.value.tree) {
    slots.value.tree = false
    state.drawer = null   // spec §4 表：取消钉住即关
  } else {
    slots.value.tree = true
  }
  persistSlots()
}
// 钉态 = 桌面 && slots.tree && 当前面为文件 && 非监控页；搜索/回收站选中时脱离钉面走 overlay 抽屉
//（单壳双态的 W1 简化：钉住只锁文件槽，多槽并存归 T7 槽位系统）。
// 监控与树槽互斥（T3 用户拍板）：监控在场钉住槽渲染让位（panelDrawerOpen/panelWidth 皆经
// treePinned 折算，宽抽屉独苗），slots.tree 持久值不动——退监控后钉槽自动复原，无需重钉。
const treePinned = computed(() =>
  isDesktop.value && slots.value.tree === true && activePanel.value === 'file' && !state.monitoring && state.view !== 'search')
const panelDrawerOpen = computed(() =>
  isDesktop.value
    ? (state.drawer === 'file' || state.drawer === 'trash' || treePinned.value)
    : state.filePanelOpen)
const DESKTOP_W = { file: 320, trash: 360 }   // spec §4 抽屉宽表（search 380 已随检索页升格退役）；钉态恒 260（§3 左槽）
const panelWidth = computed(() => {
  if (!isDesktop.value) return activePanelCfg().width
  if (treePinned.value) return 260
  return DESKTOP_W[state.drawer] || 320
})
/* ─── 沉浸式壳 T4：桌面文档头行（doc-head，信息位非交互件 = T5 dock 的前置位；
     勘误卡回程 chip 随卡视图退役（spec 2026-12-09 §5 / T14）——doc-head 回归
     纯信息位，零交互件）───
   面包屑按 / 分段；隐私判定与文案口径照 TopBar 现稿（isPrivacyScoped + 「模型不可见」）；
   渲染双条件 v-if="isDesktop && state.currentPath"（Home 态无路径不渲染、移动恒 false——
   与 TopBar 根 lg:hidden 两路互不干扰，≤1023px 顶栏照旧承载全部信息）。 */
const docHeadSegs = computed(() => (state.currentPath || '').split('/'))
const docPrivate = computed(() =>
  !!state.currentPath && isPrivacyScoped(state.privacyDirs, state.currentPath))
// 机器区只读徽标（index/ 等运行时生成区）：与 docPrivate 同形态弱提示，文案区分
const docMachine = computed(() => !!state.currentPath && isMachineZone(state.currentPath))
// 沉浸式壳 T5：dock 渲染口径 = 存在文档（含 docMissing 加载失败态——「加载失败」文案与
// 「文档缺失」锁钮同属该态，复用既有 docMissing 旗标，不另立新态）；Home 态 false → 零 chrome
const hasDoc = computed(() => !!state.currentPath)
// 通知下拉退场：.14s 反向滑出 → 再收起（打开方向沿用既有 notif-in，合的方向补上退场）
let notifCloseT = null
function closeNotifDropdown() {
  const el = document.querySelector('.notif-dropdown')
  if (!el || reducedMotion()) { state.notifOpen = false; return }
  el.classList.add('notif-closing')
  clearTimeout(notifCloseT)
  notifCloseT = setTimeout(() => { state.notifOpen = false }, 150)
}
// 监控页返回：.18s 溶解 → 收起并让文档区升起（文档区 .doc-enter 随 display:none→block 自动重放；
// 与进入的非对称取舍见 style.css 注）
let monBackT = null
function exitMonitorPage() {
  state.homeRefreshSeq++   // 首页重取信号（spec 2026-11-22 §6.3）：监控页里的操作退场即进日报
  const el = document.querySelector('.mwrap')
  if (!el || reducedMotion()) { state.monitoring = false; return }
  el.classList.add('mp-out')
  clearTimeout(monBackT)
  monBackT = setTimeout(() => { state.monitoring = false }, 190)
}

// ─── 首页·管家日报（spec 2026-11-22-home-butler-landing §6.3）───────────────
// 回首页 = currentPath 置 null：hash watch 的 null 支路以 replaceState 清掉 #doc/ 片段——
// 不清 hash 则「回首页→F5」直落旧文档，首页对刷新路径永不可达（oracle 送审雷）；
// 空路径 no-op，免多余 hash 抖动。
function goHome() {
  // 检索页态：FAB 主钮「回首页」同退检索（spec §3：清 hash 手法随迁）
  state.view = 'home'
  if (state.currentPath) state.currentPath = null
  else if (location.hash) history.replaceState(null, '', location.pathname)
}

/* ─── 沉浸式检索页（spec 2026-11-23 §3/§9）───
   openSearch：监控页在场先退监控（镜像 onFabPick 通用支的 homeRefreshSeq 语义）；
   replaceState 写 #search（禁 pushState——back 与换文档同构，零新语义面）。
   exitSearch：退出目标——在看文档回那篇（手写作回 doc hash：currentPath 未变，
   watch 不会替你写，Review Focus 2）；本来在首页回首页清 hash。 */
function openSearch(focusSelect) {
  if (state.view !== 'search' && state.monitoring) exitMonitorPage()
  state.view = 'search'
  history.replaceState(null, '', '#search')
  if (focusSelect) nextTick(() => {
    const el = document.querySelector('.search-page .sp-q-input')
    if (el) { el.focus({ preventScroll: true }); el.select() }   // 键盘铁律：preventScroll
  })
}
function exitSearch() {
  if (state.view !== 'search') return
  state.view = state.currentPath ? 'doc' : 'home'
  if (state.currentPath) history.replaceState(null, '', docHash(state.currentPath, { edit: !state.previewMode }))
  else if (location.hash) history.replaceState(null, '', location.pathname)
}
/* ─── 提案独立页（spec 2026-11-25 §2）：view 与 search 平级，#prop / #prop/<id>。
   双端皆页态（移动 = S8 堆栈），resize 复位与检索页同纪律。hash 单源写点：openProposals /
   onProposalsPick（j/k 与点卡共用，联动深链）。老 #memory 深链重道至此（兼容钉）。 ─── */
function openProposals(id) {
  if (state.view !== 'proposals' && state.monitoring) exitMonitorPage()
  state.view = 'proposals'
  state.ppId = id || null
  state.ppFilter = false; state.ppHelp = false; state.ppReject = null; state.ppTrail = false
  history.replaceState(null, '', id ? '#prop/' + id : '#prop')
}
function onProposalsPick(id) {
  state.ppId = id || null
  // 换卡只清选中态浮层（驳回/轨迹）；筛选/帮助是队列级视图态，跨卡保留（spec S5「筛选只动队列」）
  state.ppReject = null; state.ppTrail = false
  history.replaceState(null, '', id ? '#prop/' + id : '#prop')
}
// #prop/<id> 深链读（id 寻址——spec 2026-12-07）：只认数字 id；旧 relpath 深链
// （#prop/suggestions%2F… 历史 hash）miss = 不选中（spec §6 无垫片；卡片经列表页 p# 编号可达）。
function propHashId() {
  const raw = location.hash.startsWith('#prop/') ? location.hash.slice(6) : ''
  return /^\d+$/.test(raw) ? Number(raw) : null
}
// 问管家（spec 2026-11-25 §6 + 2026-12-22 持久共审拍板）：钮只注入模版句进 AI 输入框
//（不自动发送）；注入不再依赖它——共审上下文派生自 ppId（ppAskCtx），提案页在场每次投递自带。
function onProposalAsk(ev) {
  if (!ev || ev.id === undefined || ev.id === null) return
  state.aiPrefillText = ev.prefill
  state.aiPrefillSeq++
  if (!state.aiOpen) toggleAI(true)
}
// 持久共审上下文（2026-12-22 用户拍板，Bug 2）：派生自 ppId（hash 单点写）——不另立状态源。
// 提案页在场且选中提案 → 即当前 ppId（切换提案随之变）；离开提案页/取消选中（pick null）经
// view 门失效。关 AI 面板不清（提案页还在场，共审继续）；服务端 last_injected 去重照旧。
const ppAskCtx = computed(() => (state.view === 'proposals' && state.ppId) ? state.ppId : '')
// 共审头部标识（2026-12-23 用户反馈，Bug 2 追加）：共审生效时聊天面板头部以提案标识
// 取代文档路径胶囊。派生自既有 memoryProposals 数据面（pollMemory 轮询面）——不另立
// 状态源、不在组件内拉取（免切换时序/旧标题残留）；short_title = display_title 三级链
//（title → justification 首行 → 类型，共审 reminder 同款口径）；列表未跟上（首 poll 未回/
// 新提案未入列）→ 纯 id 标识兜底，列表回来后自动补全。
const ppAskLabel = computed(() => {
  if (!ppAskCtx.value) return ''
  const p = (state.memoryProposals || []).find((x) => x && x.id === ppAskCtx.value)
  const t = p ? String(p.short_title || '').trim() : ''
  return '共审 #' + ppAskCtx.value + (t ? ' · ' + t : '')
})
function openTrashFace() {
  activePanel.value = 'trash'
  // 桌面 rail 退役（T3）：抽屉是唯一入口，Home 卡「回收站」同开抽屉（移动 drawer 恒 null 零触达）
  if (isDesktop.value) state.drawer = 'trash'
}

// lastPresence 心跳（S0–S4 分级依据）：**只在在场时写**——挂载即记 + 5min 心跳
// （仅 visible，后台标签不冒充在场）+ hidden/pagehide 两兜底补「离场时刻」。
// 隐私模式 localStorage 抛错 → 静默；Home 端 tierOf 读不到键走 'nostorage' 泛化文案。
const LS_LAST = 'mdvault.lastPresence'
function beatPresence() {
  try { localStorage.setItem(LS_LAST, String(Date.now())) } catch (e) { /* 无存储 → 泛化分级，设计内 */ }
}

async function loadDocs() {
  const data = await api.getDocs()
  if (data) { state.files = data.files; state.dirs = data.dirs; state.privacyDirs = data.privacy_dirs || [] }  // 304 → null，保持旧值
  state.docsLoaded = true  // 首次成功即落定（304 亦算——树有旧值，假空态不得复活；backlog #20）
  // false = 304（行尚未消费入 DB）：需要条件推进游标的调用方不得推进
  return !!data
}

// openDoc 续接令牌（spec §5.5）：模块级单盒，每次 openDoc 进入 bump；
// 守卫 retry 捕获发起时 token，过期即 no-op（防挂起的「重试」复活旧切换目标）
const navAttempt = createAttemptBox()

// 搜索跳转高亮放行令牌（spec 2026-11-24 §4）：onSearchPick 在 openDoc 之前落账
// state.searchHighlight 并发一次性令牌；openDoc 只认此令牌，其余来源（文件树/链接/
// hash 深链）一律清零。读后即清——令牌不得跨导航残留（否则下一次同路径导航被假放行）
let searchNavGrant = null

async function openDoc(path, heading, fromLink) {
  // 监控页深链（如失败报告行）：文档区在整页模式下隐藏 → 离开该页，否则用户看不到打开的结果
  // （设置浮层无需此守卫：不占主页面，关闭归浮层自身）
  if (state.monitoring) exitMonitorPage()
  // 丢保存守卫（P2 簇⑤，spec §5）：dirty 时先存，存败 → 中止切换（三态原样 +
  // hash 回写当前文档），toast「重试」在 token 未过期时自动续接本次切换（含 heading/fromLink）；
  // 其间任何新 openDoc 都 bump token 作废待发续接（决策核在 docNav.js，node 可直测）
  const captured = navAttempt.bump()
  if (await guardSwitch({
    dirty: state.dirty, currentPath: state.currentPath, saveDoc, captured, attemptBox: navAttempt,
    resume: () => openDoc(path, heading, fromLink),
    replaceHash: p => history.replaceState(null, '', docHash(p, { edit: !state.previewMode })),
    toast: showToast, message: '保存失败，未离开当前文档',
  }) === 'held') return 'held'
  // 沉浸式壳 W1 抽屉规则（Review Focus 1）：导航守卫成功（非 held）后才关桌面抽屉——
  // held 早退路径（上方 return）绝不触碰 drawer，用户保住文件列表上下文。
  // 监控页的退场在函数首行既有 exitMonitorPage 调用（开文档需文档区可见，原有契约不动）。
  state.drawer = null
  state.currentPath = path
  // 修订历史面换档（spec 2026-12-09 §5，卡视图退役 T14）：旧文档修订即刻退役
  // （零面板零残余），新数据走下方定向 fetch；消费方（EditorPane）以 path ===
  // currentPath 门控，迟到响应不跨文档
  state.revisionsForDoc = null
  // 正文搜索高亮清零闸门（spec 2026-11-24 §4）：非搜索来源（文件树/链接/hash 深链）一律清；
  // 搜索跳转经 searchNavGrant 一次性令牌放行。落账必须先于 docContent 更新——那才是
  // EditorPane 重渲染的扳机，届时高亮状态须已定
  if (searchNavGrant !== path) state.searchHighlight = null
  searchNavGrant = null
  state.view = 'doc'    // 检索页规则①改述：openDoc 时 view := 'doc'（spec §9）
  state.dirty = false
  // 软链无锚点跳转（bug 83e7241f）：落点必须是可读预览，编辑态不跟随着跳过去；
  // 机器区（index/ 等）只读：无条件落预览——编辑态携入机器区文档 = textarea 可输入，
  // 写抑制被源头击穿（setMode 单向锁管不住此 carry-over 路）
  if ((fromLink && !heading) || isMachineZone(path)) state.previewMode = true

  // 修订历史定向取数（spec 2026-12-09 §5）：与文档内容同批并行、fire-and-forget——
  // 面板是增强面，不得阻断文档打开；失败/400 静默 fail-open（null = 无面板，不提示）。
  // 机器区文档同样 fetch（读面，面板照常渲染；无修订 → 后端空数组 → 零面板）。
  // 迟到响应经 currentPath 守卫不跨文档；EditorPane watch revisionsForDoc 重挂面板。
  api.getRevisions(path).then(
    (data) => {
      if (state.currentPath !== path) return
      state.revisionsForDoc = { path, revisions: Array.isArray(data && data.revisions) ? data.revisions : [] }
    },
    () => { /* 静默 fail-open：增强面失败不提示不阻断（null = 无面板） */ }
  )

  // fetch 先行：成功后才播放动画
  let text
  state.docLoading = true  // 骨架屏源旗标（backlog #20）：置真贯穿 fetch+page-turn，内容落地才收——EditorPane 经阈值门与「有旧内容」合成两分支
  try {
    text = await api.getDoc(path)
  } catch (e) {
    state.docMissing = true  // 404 → 锁编辑/保存/下载（目检轮 A；「加载失败」文案只读展示）
    state.docContent = '加载失败: ' + e.message
    state.docLoading = false
    return 'proceed'  // 导航未被守卫中止（加载失败是另一回事）——hashchange 侧据此照落 previewMode
  }

  // page-turn 动画（桌面端淡出→替换→淡入）
  if (editorPaneRef.value && editorPaneRef.value.triggerPageTurn) {
    await editorPaneRef.value.triggerPageTurn()
  }

  state.docContent = text
  state.docMissing = false  // 成功加载复位（目检轮 A；外部删除分支 :222 一带维持现行为不动）
  state.docLoading = false

  // 移动端：选中文件后关闭文件面板 overlay（spec §3.5）
  if (window.innerWidth < 1024) {
    state.filePanelOpen = false
  }

  // 跨文档软链 / 搜索跳转：落点到标题（id 优先、文本兜底——与 TOC 跳转抽成同一工具
  // toc.scrollToHeading，D3 语言；h4+ 深链保留旧口径文本匹配）+ 闪光。
  // D3 闪光语言 1.6s 自清，不挂滚动 dismiss（旧持久标记线与稳定门随之退役，_dismissMarker 废除）。
  if (heading) {
    await nextTick()
    const lastCrumb = heading.split(' > ').pop().trim()
    const pv = editorPaneRef.value ? editorPaneRef.value.previewEl : null
    const items = pv ? buildToc(pv) : []
    // h1–h3 命中 = id 定位（重名不再错节）；未命中回退全文本匹配（h4–h6 与无 id 渲染兼容旧行为）
    const hit = items.find(it => it.text.trim() === lastCrumb) || { id: null, text: lastCrumb }
    // flash:false：闪光只走下方 200ms 延时那次（搜索页跳转触发面板宽度过渡，立即闪会命中
    // 过渡中布局且与延时闪叠成双闪）；到时按 id（或文本）重查 DOM（期间可能已重渲染）
    if (scrollToHeading({ mode: 'preview', id: hit.id, text: hit.text, flash: false, previewEl: pv })) {
      setTimeout(() => {
        // 作用域 = 文档预览元素（#preview 全局唯一；缺省组件 ref 时退回该唯一元素，
        // sec-N 编号被 renderMarkdown 各消费者独立重置，不得用全局 getElementById 兜底）
        const scope = pv || document.querySelector('#preview')
        const el = hit.id
          ? (scope ? scope.querySelector('#' + CSS.escape(hit.id)) : null)
          : (Array.from(document.querySelectorAll('#preview h1, #preview h2, #preview h3, #preview h4, #preview h5, #preview h6'))
              .filter(h => !(h.closest && h.closest('.errata-panel')))   // 修订历史面板标题非落点（面板 ≠ 正文；防御保留——面板现居文首无标题）
              .find(h => h.textContent.trim() === lastCrumb) || null)
        if (el) flashHeading(el)
      }, 200)
    }
  } else if (fromLink) {
    // 无锚点软链：滚动至文档首部（预览容器跨文档复用，scrollTop 不会自行归零）
    await nextTick()
    const pv = editorPaneRef.value ? editorPaneRef.value.previewEl : null
    if (pv) pv.scrollIntoView({ behavior: 'auto', block: 'start' })
  }
  return 'proceed'
}

async function saveDoc() {
  // spec §5.1：返回成败布尔，**自身不再 toast**——提示策略归调用方
  // （切换守卫 = docNav.guardSwitch 挂「未离开当前文档」+重试；手动保存 = saveWithRetry）。
  // 注意该契约管的是「保存失败」提示；下方隐私引用 advisory 是另一件事：保存成功后的
  // display-only 回显（spec 2026-11-18 §2.6），单点放本函数 = 手动保存 / 更多菜单 /
  // 切换守卫自动保存全路径都覆盖，调用方零重复。
  if (!state.currentPath) return false
  try {
    const res = await api.saveDoc(state.currentPath, state.docContent)
    state.dirty = false
    refreshTags()   // 写点 bump（P1 修复）：保存可能重建 tag 图边——重取共享单一源（fire-and-forget）；
                    // saveDoc = 全保存路径汇点（saveWithRetry 手动 / guardSwitch 切换自动保存 / 更多菜单）
    const refs = res && Array.isArray(res.privacy_refs) ? res.privacy_refs : []
    if (refs.length) {
      showToast(`本次保存引用了隐私目录 ${refs.length} 处：${refs.slice(0, 3).join('、')}` +
        `${refs.length > 3 ? '…' : ''}（内容已保存；模型可见这些引用）`)
    }
    return true
  } catch (e) {
    return false
  }
}

// 手动保存（spec §5.9）：失败挂「保存失败，编辑内容已保留」+ 重试（无续接目标——
// 本就没有被中止的切换）；再败由 saveWithRetry 自递归重挂同按钮
async function saveWithRetry() {
  if (!state.currentPath || state.docMissing) return  // M-1 未开文档直退 + A：404 文档保存=PUT 重建幽灵
  if (isMachineZone(state.currentPath)) return  // 机器区只读：Ctrl+S 残余路径收口（保存 affordance 已全面隐藏，此为兜底；深链直连 API 靠后端 403）
  if (await saveDoc()) return
  showToast('保存失败，编辑内容已保留', 'error', { label: '重试', onClick: saveWithRetry })
}

// ─── tag 选择器单一源刷新（P1 修复 2026-12-23：tag 变更后 tags 缓存未及时更新）───────
// 旧根因：SearchPanel 自持 tagOptions ref 且 onMounted 只拉一次——桌面页 + 移动抽屉
// 两实例各自独立缓存，tag 图边重建（web 保存 / trash restore / agent 写工具）后零失效点。
// 现升格 state.tagOptions 共享单一源，本函数 = 唯一取数点；触发 = boot 首取（onMounted）
// + 激活重取（桌面 view→'search' / 移动抽屉开，见 createApp 内 watch）+ 写点 bump
// （saveDoc 成功 / trashAct restore）。/api/tags 实时单 SQL 极廉——不轮询、不 TTL。
// 失败静默保留旧值（legacy 无 graph 表 → 空数组 → 选择器行隐藏），语义同旧 onMounted。
async function refreshTags() {
  try {
    const t = await api.getTags()
    state.tagOptions = t || []
  } catch (e) { /* 静默：保留旧值；端点失败（如 legacy 无 graph 表）→ 空数组 → 行隐藏 */ }
}

// 当前文档受变更影响时的状态同步（pollChanges 与 manage 共用）
async function _applyChangeToCurrentDoc(changes) {
  // 删除判定 = 精确匹配 或 文件夹包含（当前文档位于被删文件夹内时 c.path ≠ currentPath，
  // 精确匹配漏判 → currentPath 不清 → chat doc_path 预检 409；design 2026-11-10 §12.3）
  // currentPath 为 null（未打开文档）时包含谓词需空值保护（回归：2026-11-12 实测
  // 未开文档删除任意文件 → null.startsWith 抛错；design 2026-11-10 §12.3）
  const cur = state.currentPath
  const curAffected = changes.some(c =>
    c.path === cur || (cur && cur.startsWith(c.path + '/')) ||
    (c.action === 'moved' && c.from_path === cur)
  )
  if (!curAffected || !cur) return
  // 早退后 cur 非 null，包含谓词无需再保护
  const deleted = changes.some(c =>
    (c.path === cur || cur.startsWith(c.path + '/')) && c.action === 'deleted'
  )
  const moved = changes.find(c => c.action === 'moved' && c.from_path === cur)
  if (deleted) {
    state.docContent = ''
    state.currentPath = null
    state.dirty = false  // 与 handleToolResult 的 delete_doc 快路径同策：文档已不存在，脏态无意义
  } else {
    if (moved) state.currentPath = moved.path
    // 脏缓冲保护：用户正在编辑时不替换未保存内容（快速路径另有 conflict 横幅；
    // 兜底/轮询路径保留缓冲，避免静默吞掉未保存编辑）
    if (state.dirty) return
    try {
      state.docContent = await api.getDoc(state.currentPath)
    } catch (e) { }
  }
}

function downloadDoc() {
  if (!state.currentPath || state.docMissing) return  // 404 文档下载的会是「加载失败」文案（目检轮 A）
  const blob = new Blob([state.docContent], { type: 'text/markdown' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = state.currentPath.split('/').pop()
  a.click()
  URL.revokeObjectURL(a.href)
}

function setMode(mode) {
  // 单向锁（审阅轮）：404 只锁进编辑（保存=PUT 重建幽灵）、放行回预览（双向锁+旁路=模式死胡同）；
  // 机器区只读同策：拒进编辑、放行回预览（RightDock 模式钮同契约——禁用态由组件 docMachine 驱动）
  if (mode === 'edit' && (state.docMissing || isMachineZone(state.currentPath))) return
  state.previewMode = mode === 'preview'
  if (mode === 'edit') state.searchHighlight = null // 进编辑态即熄正文高亮（spec 2026-11-24 §4）
}

// 进编辑态第二路兜底（spec 2026-11-24 §4）：EditorPane landOn/landCell 格落位/块落位
// 直接置 state.previewMode=false（setMode 的镜像旁路，不经上方清零支），watch 统一兜住
// 一切编辑态进入；回预览时落账已 null，refreshPreview 的 applySearchHighlight 自然不跑
watch(() => state.previewMode, (on) => { if (!on) state.searchHighlight = null })

// ─── 目录（P4-3）：浮层开合 + scrollspy（仅浮层开启期间挂，rAF 节流，预览态高亮）───
function tocScroller() {
  return editorPaneRef.value && editorPaneRef.value.getScrollerEl ? editorPaneRef.value.getScrollerEl() : null
}

// 同步当前节高亮：预览态 = 最后一个「顶边越过容器顶 +96px」的标题（toc.computeActiveHeading）；
// 编辑态/无条目/浮层关 = 清除高亮（textarea 滚动位置无章节语义，D4）
function syncTocSpy() {
  const dd = document.querySelector('.toc-dd')
  const listEl = dd ? dd.querySelector('[data-toc-list]') : null
  const btns = listEl ? Array.from(listEl.querySelectorAll('.toc-item')) : []
  const active = (state.tocOpen && state.previewMode && tocItems.value.length)
    ? computeActiveHeading(tocScroller(), editorPaneRef.value && editorPaneRef.value.previewEl, tocItems.value)
    : null
  btns.forEach(b => {
    const item = tocItems.value.find(it => it.id === (b.getAttribute('data-id') || ''))
    b.classList.toggle('toc-item-act', !!item && !!active && item.id === active.id)
  })
  if (active && listEl) {
    const idx = tocItems.value.findIndex(it => it.id === active.id)
    ensureVisible(listEl, idx >= 0 ? btns[idx] : null)
  }
}

function toggleToc() {
  state.tocOpen = !state.tocOpen
  if (state.tocOpen) {
    const scroller = tocScroller()
    if (scroller) startScrollspy(scroller, editorPaneRef.value.previewEl, tocItems, syncTocSpy)
    else syncTocSpy()
  } else {
    stopScrollspy(tocScroller())
  }
}

function onTocClickItem(item) {
  const pv = editorPaneRef.value
  if (!pv) return
  scrollToHeading({
    mode: state.previewMode ? 'preview' : 'edit',
    id: item.id,
    text: item.text,
    lineNo: item.lineNo,
    value: state.docContent,
    editorEl: pv.editorEl,
    previewEl: pv.previewEl,   // id 查找作用域限定文档预览（sec-N 编号各消费者独立重置，防串控制台/聊天标题）
  })
  if (state.previewMode) syncTocSpy()   // 落点立即同步一次（平滑滚动中），后续 scroll 事件接管
}

// 移动 AI 底部抽屉打开（z-40 + backdrop z-30）会盖住 z-50 之下的浮层残影 → 同步关 TOC（桌面抽屉无 backdrop，不受限）
watch(() => state.aiOpen, (open) => {
  if (open && window.innerWidth < 1024 && state.tocOpen) toggleToc()
})
// 模式切换：编辑/预览互切时重算高亮（预览→编辑 清除；编辑→预览 落到当前节）
watch(() => state.previewMode, () => syncTocSpy())

// 设置保存成功 → 文件树即时刷新（privacy.dirs 等改动只活在 config.yaml，不产 change_log 行，
// watcher 轮询等不来；loadDocs 自带 ETag，代价可忽略——2026-11-22 用户验收项）
watch(() => state.settingsSavedSeq, (seq) => { if (seq) loadDocs() })
// 文档换/内容变 → 重建条目（post flush 保证 v-html 已 patch；编辑态 preview DOM 是 v-show 隐藏非移除，DOM 恒同步）
watch([() => state.currentPath, () => state.docContent], () => {
  refreshTocEntries()
  if (state.tocOpen) syncTocSpy()
}, { flush: 'post' })

// ─── 通知轮询 ───
async function pollNotifications() {
  try {
    const notifs = await api.getNotifications(true)
    state.notifications = notifs
    state.unreadCount = notifs.length
  } catch (e) { /* silent */ }
}

// ─── 变更轮询 ───
async function pollChanges() {
  try {
    const all = await api.getChanges(lastChangeTs)
    if (!all.length) return
    lastChangeTs = all[0].ts

    // 过滤：跳过 web（用户刚保存，UI 已同步）；agent 变更走 SSE 快速路径，
    // 但轮询是兜底——SSE 断连时仍需处理 agent 行
    const changes = all.filter(c => c.source !== 'web')
    if (!changes.length) return

    // 树结构变化？
    const treeChanged = changes.some(c => ['created', 'deleted', 'moved', 'restore'].includes(c.action))
    if (treeChanged) await loadDocs()

    // 当前文档受影响？
    await _applyChangeToCurrentDoc(changes)
  } catch (e) { }
}

// ─── 脉搏轮询：status + 回滚台账（spec 2026-10-21 §7：每 30s；提案列表由提案页自取）───
async function pollMemory() {
  try {
    state.memoryStatus = await api.getMemoryStatus()
  } catch (e) { /* silent：保留旧脉搏 */ }
  try {
    // MonitorPage 存活消费者（异常清单/采纳提案卡面唯一数据源，2026-11-26 终审 M1）：
    // 设置弹窗退役删的是 console 接线，不是这份数据供给——撤供=静默断粮家族现行实例。
    const dp = await api.getMemoryProposals()
    state.memoryProposals = (dp && dp.proposals) || []
  } catch (e) { /* silent：保留旧列表 */ }
  try {
    const rc = await api.getRollbackCalls(20)
    state.rollbackCalls = (rc && rc.calls) || []
  } catch (e) { /* silent：保留旧列表 */ }
}

// ─── AI 工具调用结果 → 文档状态同步（SSE 快速路径）───
// 契约：AIChatPanel 在 emit('toolResult') 前必须把 tool_call 块的 name/args 合并进
//   payload——服务端 SSE tool_result 只带 {id, result, rejected?, error?}，没有 name/args。
// 回归史：Vue 重写（2dbbd17，10-08）曾直接 emit 原始 evt，name/args 恒 undefined，本快速
//   路径静默失效；叠加 pollChanges 过滤 agent 行，agent 的文档更新完全到不了 UI
//   （2026-10-29 修复）。勿改回 emit 原始 evt。
// 行时间戳：现打在写时（工具同步 ledger.record，早于 tool_result SSE 到达）；
//   +3s 余量 = 去重余量（轮询不再重复拉取本行）。条件推进 = 未消费不推进的自愈契约：
//   loadDocs 得 304（行未入 DB）时游标不动，10s 轮询自动补取。
async function handleToolResult(evt) {
  const { name, args, result } = evt
  // rejected/error 无写盘（旧 UI 只在 status==='done' 时同步）：直接返回，也不推进
  // 游标——白推进会跳过窗口内其他来源（watchdog/bgagent）的行
  if (evt.rejected || evt.error) return
  // edit_doc 无树依赖（编辑器已 getDoc 读盘刷新）：无条件推进
  if (name === 'edit_doc') {
    lastChangeTs = Date.now() / 1000 + 3
  }
  if (name === 'delete_doc') {
    // 文件夹包含谓词同 _applyChangeToCurrentDoc（design §12.3；agent 现仅单文件，统一防御）；
    // currentPath 为 null 时短路，防 null.startsWith（同 §12.3 回归）
    if (args.path === state.currentPath || (state.currentPath && state.currentPath.startsWith(args.path + '/'))) {
      state.docContent = ''
      // 清 path 防 /chat doc-path 预检 409（回归：agent 删除当前文档后再次发消息 409）；
      // 文档已不存在，脏态无意义（saveDoc 对 null path 本就 early-return）
      state.currentPath = null
      state.dirty = false
    }
    // 304（DB 未消费到新数据）→ 不推进游标，轮询兜底自愈
    if (await loadDocs()) lastChangeTs = Date.now() / 1000 + 3
    loadTrash()   // agent 删除 = 移入回收站（P4-4）：rail 徽标计数同步
  } else if (name === 'move_docs') {
    const moves = args.moves || []
    for (const m of moves) {
      if (m.from_path === state.currentPath) {
        state.currentPath = m.to_path
        // 脏缓冲只重指路径、不替换未保存内容（与 _applyChangeToCurrentDoc 的脏保护同策）
        if (!state.dirty) api.getDoc(m.to_path).then(text => { state.docContent = text }).catch(() => { })
        break
      }
    }
    // 引用方文档：盘上内容已被 update_references_batch 改写（wikilink 全路径/短名）→ 读盘刷新；
    // 脏缓冲不覆盖（与 write_doc 分支同策），改弹 conflict banner，防用户保存旧引用覆盖改写
    if (state.currentPath && moves.length) {
      const movedSelf = moves.some(m => m.to_path === state.currentPath)
      // 镜像 refs.py update_references_batch 的替换形态：[[from_path]]（.md 有无两种）、[[stem]]，均含 |alias 变体
      const content = state.docContent
      const escRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      const refers = moves.some(m => {
        if (!content || !m.from_path) return false
        const stem = m.from_path.replace(/\.md$/, '').split('/').pop()
        const forms = [m.from_path]
        if (!/\.md$/.test(m.from_path)) forms.push(m.from_path + '.md')
        forms.push(stem)
        return forms.some(f => new RegExp('\\[\\[' + escRe(f) + '(?:\\|[^\\]]+)?\\]\\]').test(content))
      })
      if (!movedSelf && refers) {
        if (state.dirty) state.conflict = { toolName: 'move_docs', path: state.currentPath }
        else api.getDoc(state.currentPath).then(text => { state.docContent = text }).catch(() => { })
      }
    }
    if (await loadDocs()) lastChangeTs = Date.now() / 1000 + 3
  } else if (name === 'write_doc' || name === 'edit_doc') {
    if (args.path === state.currentPath) {
      if (state.dirty) {
        state.conflict = { toolName: name, path: args.path }
      } else {
        api.getDoc(args.path).then(text => { state.docContent = text }).catch(() => { })
      }
    }
    if (name === 'write_doc') {
      if (await loadDocs()) lastChangeTs = Date.now() / 1000 + 3
    }
  }
}

// 深链启动（P1-4）：boot 后 hash 带 #doc/ 则直接打开该文档；#settings → 打开设置浮层（spec 2026-11-22 §6 modal 改版）；
// #memory 老深链 → 提案页重道（spec 2026-11-25 §2）
function applyInitialHash() {
  if (location.hash === '#settings') { openSettingsPage(); return }
  if (location.hash === '#memory') { openProposals(); return }   // 老深链重道（兼容钉：不得白屏/落回设置页）
  if (location.hash === '#prop' || location.hash.startsWith('#prop/')) {
    openProposals(propHashId())
    return
  }
  if (location.hash === '#search') {
    // 三补①：hash 是共享 URL 面——桌面存的书签在移动打开不得起死旗标，忽略并清光
    if (!isDesktop.value) history.replaceState(null, '', location.pathname)
    else state.view = 'search'
    return
  }
  const h = parseHash(location.hash)
  if (!h) return
  if (h.mode === 'edit' && !isMachineZone(h.path)) state.previewMode = false  // 机器区深链 ?edit 忽略（只读；openDoc 内亦强制预览）
  openDoc(h.path)
}

// ─── AI 会话持久化与恢复（spec 2026-11-19 §2.5；2026-11-20 §5 恢复归订阅改造；
//     2026-11-21 F5 断订阅流修复：写点 2 → 3）───
// 写点恰 3（无第四写点）：startNewSession 成功处 + onSwitchSession（与前态同口径，
// 与 state.sessionId 赋值同点）+ onSessionActive（面板投递成功回执——缺它「页面新开的
// 会话里发消息 → F5 → bootRestore 恢复回旧 sid/空态 → 面板空白」）。
// localStorage 不可用（隐私模式）→ 静默仅本会话生效（mdvault.searchWeights 先例同形）。
function persistSessionId(sid) {
  try { localStorage.setItem('mdvault.aiSession', sid) } catch (e) { /* 隐私模式存储不可用 */ }
}

async function startNewSession() {
  try {
    const data = await api.newSession(state.sessionId)
    state.sessionId = data.session_id
    persistSessionId(data.session_id)   // 写点 1：存储自然覆盖旧会话 id（boot 失败残留同口径自愈）
  } catch (e) { }
}

// 启动恢复（去 fetch 化，spec 2026-11-20 §5）：存储有 sid → 仅换 sessionId，
// 消息恢复归面板挂载/切换时的 stream 快照订阅（openSub(snapshot=1)，单一恢复路径）。
// 全程 try/catch 静默（存储炸 → 保当前新会话；静默是新用户路径）；
// 非阻塞：onMounted 裸调用不 await，期间空面板，订阅快照到达回填。
async function bootRestoreSession() {
  try {
    const sid = localStorage.getItem('mdvault.aiSession')
    if (!sid) return
    state.sessionId = sid
  } catch (e) { /* 静默保当前新会话 */ }
}

// 历史切换落地（AIChatPanel emit('switchSession', row.id) 裸 sid，T5 载荷拆除）：
// 组件不再取数——赋值后面板 watch(sessionId) 自开快照订阅；persist 殿后。
function onSwitchSession(sid) {
  state.sessionId = sid
  persistSessionId(sid)   // 写点 2
}

// 投递落地写点（AIChatPanel sendChat 202 成功 → emit('sessionActive', props.sessionId)）：
// 新开页面会话首发消息即落存储——前两点（新会话/历史切换）都不覆盖「在默认新会话里直接
// 发送」这条主路径，F5 会恢复回旧 sid/空态。sid 恒等当前 state.sessionId，无赋值，只 persist。
function onSessionActive(sid) {
  persistSessionId(sid)   // 写点 3
}

// ─── AI 面板切换（桌面/移动适配）───
function toggleAI(open) {
  state.aiOpen = open
}

// ─── 首页 C 区「确认」行 → 去处理（书房网格 2026-12-25）───
// 活确认挂在某个活跃 Run 的会话上；跳过去 = 切到该会话（onSwitchSession 落存储，
// 同历史切换路）+ 开 AI 面板——面板 watch(sessionId) 自开快照订阅，replay 会把
// confirm_request 帧带回（RunHub 恢复契约），确认块就地可裁决。sid 缺失 → 只开面板。
function onHomeOpenChat(sid) {
  if (sid) onSwitchSession(sid)
  toggleAI(true)
}

// ─── 关面统一出口（container-transform spec 2026-11-26 §7.1）───
// 「用户主动 vs 程序触发」的信息只存在于调用点，state watcher 里拿不到 via（倒推来源=脆弱启发式，
// 弃 watcher 判据）。判据链全真才反向 morph：aiOpen 在场 · 桌面 · 非图钉（拍板①图钉双向直切）·
// 无 morph 在飞（§6 中止语义接管，不级联）· 非 RM（§8 直切）；via='user'（X/Esc）。
// 判据通过 = 同 tick 先置 aiMorph='reverse' 再 aiOpen=false（一次 patch；BubblePeek pre watcher
// 趁 DOM 开态同刻量两盒建反向幽灵）。via='system'（<1280 来源浮层互斥自动关等程序触发）恒直切——
// 不配强调动效。toggleAI 保留给开路径原样（boot/开面调用点零改动）。
function requestAIClose(via) {
  const rm = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  if (via === 'user' && state.aiOpen && isDesktop.value && !state.chatPinned
      && state.aiMorph === false && !rm) {
    state.aiMorph = 'reverse'
  }
  toggleAI(false)
}

// ─── 沉浸式壳 W5 · 管家消息面（plan Task 7，spec §4A）────────────────────────
// onRunDone：AIChatPanel done 终帧单点上抛（{id=run 戳, text=正文截 60 字}）。
// 仅「桌面 && 聊天不可见」时入栈——可见态用户正看着流，不需要纸条；重开浮窗/游标回放
// 重放同 Run done → dedupeAppend 按 id 幂等吞掉（Review Focus 4/6「摘要只出一条」，
// RunHub 铁律零接触：只消费既有事件通道，服务端零改动）。移动 ≤1023px 零触达（红线）。
function onRunDone(payload) {
  if (!isDesktop.value || state.aiOpen) return
  if (!payload || payload.id == null || !payload.text) return
  state.peekReplies = dedupeAppend(state.peekReplies,
    { id: payload.id, kind: 'reply', text: payload.text, dest: 'chat', ts: Date.now() / 1000 }, 5)
}

// pick 落点分派（dest ∈ memory|monitor|conflict|chat）：
//   memory → 提案页（dest 键沿用历史命名；spec 2026-11-25 入口改道）；monitor → 监控页（run 健康/冲突计数所在）；
//   chat → 开聊天浮窗并清该条（回复是一次性纸条）；
//   conflict → 批准备案映射到监控页：ConflictBanner 是「编辑器写冲突」live 横幅（state.conflict
//     由 tool_result 竞态注入，无通知行来源，peek 无从构造其载荷）；同步冲突以 .conflict- 文件
//     形态存在、在监控页/Home 计数可见——通知化前 conflict 摘要走监控页（V1 口径，报告在案）。
function onPeekPick(item) {
  if (!item) return
  if (item.dest === 'memory') { openProposals(); return }   // 气泡提案条目 → 提案页（spec 2026-11-25 入口改道）
  if (item.dest === 'chat') {
    toggleAI(true)
    state.peekReplies = state.peekReplies.filter(r => r.id !== item.id)
    return
  }
  openMonitorPage()
}

// 右槽持久化（T1 loadSlots/saveSlots 在此接 right 键）：仅 AI 图钉写槽（spec §3 右槽二选一）。
// 2026-11-23 用户拍板关联浮层化 = 即开即关浮层，'rel' 槽值退役（loadSlots 对遗留 'rel' 仍
// 容忍读到，boot 无消费支路，下次写槽自然覆盖）。移动态不改写桌面槽位意图（跨断点红线：
// 移动旗标另路，不擦桌面旗标）。
function persistRightSlot() {
  if (!isDesktop.value) return
  slots.value.right = state.chatPinned ? 'ai' : null
  persistSlots()
}
function toggleChatPin() {
  state.chatPinned = !state.chatPinned
  persistRightSlot()
}
// boot 回填只在无 hash 时（boot 与 hash 恢复不打架：#doc/ 走文档侧、#settings/#memory 走浮窗侧，
// hash 在场即用户意图明确，槽位回填让位）。'rel' 回填支路已退役（2026-11-23 关联浮层化，
// 即开即关不占槽）；'ai' 图钉是回填唯一路。
function applyBootRightSlot() {
  if (location.hash) return
  if (slots.value.right === 'ai') {
    state.chatPinned = true
    state.aiOpen = true
  }
}

// 文件管理操作（FileTree 通过 inject('manage') 调用）
async function manage(action, payload) {
  try {
    await api.manage(action, payload)
    await loadDocs()
    // 构造合成 change 走共用逻辑（后端已同步 apply_change，loadDocs 读到的是新 DB）
    const changes = []
    if (action === 'delete' && payload.path) {
      changes.push({ path: payload.path, action: 'deleted' })
      loadTrash()   // 删除 = 移入回收站（P4-4）：rail 徽标计数即时更新
    } else if ((action === 'rename' || action === 'move') && payload.from_path) {
      changes.push({ path: payload.to_path, from_path: payload.from_path, action: 'moved' })
    }
    if (changes.length) await _applyChangeToCurrentDoc(changes)
    return true
  } catch (e) {
    showToast('操作失败: ' + e.message)
    return false
  }
}

// ─── 回收站（P4-4，design 2026-11-10 §8）：列表 + 操作（TrashPanel 经 inject('trashAct') 调用）───
async function loadTrash() {
  try {
    const data = await api.trashList()
    state.trashItems = (data && data.items) || []
    state.trashLoaded = true  // 首次成功落定：假空态修复旗（backlog #20）——「回收站是空的」只在此后成立
  } catch (e) { /* silent：保留旧列表 */ }
}

// 操作成功 → 刷新回收站列表；restore 影响文件树 → loadDocs（+ 当前文档即恢复对象时重开）
async function trashAct(action, payload) {
  try {
    const data = await api.trashAct(action, payload)
    await loadTrash()
    if (action === 'restore') {
      await loadDocs()
      refreshTags()   // 写点 bump（P1 修复）：恢复可能重建 tag 图边——重取共享单一源（fire-and-forget）
      state.homeRefreshSeq++   // 首页重取（2026-12-23 第一批）：恢复行/计数/行级按钮随 state.trashItems 与重取更新（Home watch 同监控退场语义）
      const restored = (data && data.restored) || []
      if (state.currentPath && restored.includes(state.currentPath)) openDoc(state.currentPath)
    }
    return true
  } catch (e) {
    // 409 = 恢复冲突（原路径已存在，如提案回滚已回滚，design §11-6）
    if (String(e.message).includes('409')) showToast('原路径已存在，无法恢复：换一个恢复目标路径，或先清理该路径下的同名文件')
    else showToast('操作失败: ' + e.message)
    return false
  }
}

// ─── 二级边栏：面板注册表（spec §3.4：registry 驱动 rail；face 在模板接线）───
const panels = [
  { id: 'file', label: '文件', icon: ICONS.folder, width: 260 },
  { id: 'search', label: '搜索', icon: ICONS.search, width: 260 },
  { id: 'trash', label: '回收站', icon: ICONS.trash, width: 260 }
]
function activePanelCfg() {
  return panels.find(p => p.id === activePanel.value) || panels[0]
}

// ─── rail 提案槽徽标（定稿 2026-10-23：需人参与态总和 = 待审 + failed；0 → 不渲染；
//     hover title = 分解构成「待审 N · 失败 M」，同设计稿场景 02 口径）───
const badgeParts = computed(() => {
  const bs = (state.memoryStatus && state.memoryStatus.proposals && state.memoryStatus.proposals.by_status) || {}
  const awaiting = bs.awaiting_review || 0
  const failed = bs.failed || 0
  return { awaiting, failed, total: awaiting + failed }
})

// rail 回收站徽标 = 回收站文件总数（0 → 不渲染，同徽标模式）
const trashCount = computed(() => state.trashItems.reduce((n, b) => n + ((b.files || []).length), 0))

// FAB 聚合徽标（沉浸式壳 W1，plan Task 2）：三键 = trash / notif / memory（memory = 待审 + failed，
// T6 定口径）；memoryAwaiting/memoryFailed 为设置子钮 title 构成分解的额外键（组件越界防御读 0）
const fabBadges = computed(() => ({
  trash: trashCount.value,
  notif: state.unreadCount,
  memory: badgeParts.value.total,
  memoryAwaiting: badgeParts.value.awaiting,
  memoryFailed: badgeParts.value.failed,
}))

// 顶栏「关联」（spec §6.4 候选①）：切换关联侧栏（≥861px）/ bottom sheet（≤860px）；
// 未选文档 → 按钮 disabled（openDoc 前置守卫双保险）；无独立深链维度（侧栏 = 当前文档的状态）
function openDocFace() {
  if (!state.currentPath) return
  if (window.innerWidth <= 860) state.relSheetOpen = !state.relSheetOpen
  else state.relOpen = !state.relOpen
}

// ─── 后台监控页 L1（定稿设计 design/console-v4-watch.html 场景 02 · 非对称网格 02E）：
//     本阶段唯一入口 window.openMonitorPage()（Phase B 的 L0「后台 →」调它；不加顶栏按钮）。
//     互斥契约：开页 → L0 面板收起；「← 返回文档」→ 面板不自动重开（重入走 rail【提案】）───
function openMonitorPage() {
  clearTimeout(monBackT)                       // 返回动画窗口内重入：取消挂起的收起
  const el = document.querySelector('.mwrap')
  if (el) el.classList.remove('mp-out')        // 清残留退场类（fill:both 会在重新显示时重放淡出）
  state.drawer = null                          // 桌面（T3）：开监控收子页抽屉，单浮层不叠浮
  state.monitoring = true
}

// ─── 设置浮层（spec 2026-11-22 §6 modal 改版）：入口 = rail 底部齿轮钮 / 深链 #settings
//     （applyInitialHash + hashchange）。与主页面零互斥（浮层不占位，可与监控页/L0 各态共存）；
//     关闭（X / backdrop / Escape）一律经组件 requestClose——dirty 时组件内原生 confirm，
//     取消即不关，app 只接组件 @close 落地。转场全归 CSS 折叠壳家族（style.css st-modal 族，
//     MobileSheet/panel-shell 纪律），JS 无退场定时器。齿轮钮常驻可见，开态挂 .on ───
// T6 tab 扩参：tab 值域 = SECTIONS 段 id（经 state.settingsTab 下传组件 initialTab，开层直落该段）；
// 无参调用（齿轮 / window.openSettingsPage 外链 /
// @click 原生事件对象）一律兜底默认段——既有调用方零破坏。
function openSettingsPage(tab) {
  state.settingsTab = (typeof tab === 'string' && tab) ? tab : 'ai'
  state.settingsOpen = true
}
// Escape 链最高优先支只发关闭请求（dirty 判定与 confirm 归表单所在组件，app 不复制守卫）
function requestCloseSettings() { state.settingsCloseSeq++ }
function onSettingsClosed() {
  // #settings 深链：关闭即清 hash 回无哈希路径（applyInitialHash 的对应侧；#memory 已重道提案页）
  if (location.hash === '#settings') history.replaceState(null, '', location.pathname)
  state.settingsOpen = false
}

// ─── rail 按钮（桌面 setPanel / 移动 toggle overlay，spec §3.5）───
// 移动端 file/trash 共用同一 overlay（panel-shell 的移动 open 态 = filePanelOpen，face 由 activePanel 切换；
// 桌面 rail 已退役（T3），桌面入口 = FAB → state.drawer，见 panelDrawerOpen 计算属性）：
// 关 → 开并切 face；开且已在该 face → 关（原 toggle 语义）；开但在另一 face → 只切 face 不关
function onRailClick(p) {
  if (window.innerWidth >= 1024) {
    activePanel.value = p.id
    return
  }
  // 移动端
  if (p.id === 'search') {
    state.filePanelOpen = false          // 互斥：关文件 overlay
    state.searchDrawerOpen = !state.searchDrawerOpen
  } else {
    state.searchDrawerOpen = false       // 互斥：关搜索抽屉
    if (state.filePanelOpen && activePanel.value === p.id) {
      state.filePanelOpen = false
    } else {
      activePanel.value = p.id
      state.filePanelOpen = true
    }
  }
}

// 树内下拉选中：openDoc 后展开 + 滚动（spec §4.1）
function onTreeSelect(path, heading) {
  openDoc(path, heading)
  const t = fileTreeRef.value
  if (t) {
    t.expandToPath(path)
    t.revealActive()
  }
}

// 搜索页结果点击：openDoc → 切回文件页 → 树展开 + 高亮滚动（spec §3.3）
// terms（spec 2026-11-24 §4）：pick 事件 item 带下的后端召回词元（小写词元表）；
// 可空/缺席（undefined=旧服务端或未接线）——两态归一防呆，空词元表 = EditorPane 侧不亮
function onSearchPick(path, heading, terms) {
  // 正文高亮落账：{ path, terms } + 一次性放行令牌（openDoc 清零闸门的唯一放行凭据）
  state.searchHighlight = { path, terms: Array.isArray(terms) ? terms : [] }
  searchNavGrant = path
  // 检索页（spec 2026-11-23 §7）：点击结果原地变身回文档，不再切回文件页——
  // 10-18「点击后切回文件页」作废（桌面路径）；树展开态由 watch currentPath 幂等驱动。
  // 移动抽屉分支逐字保留（≤1023px 零改动红线）。
  if (isDesktop.value) { openDoc(path, heading); return }
  openDoc(path, heading)
  activePanel.value = 'file'
  state.searchDrawerOpen = false
  state.filePanelOpen = false // 移动端：关闭文件 overlay（openDoc 内也会关，此处双保险）
  nextTick().then(() => {
    const t = fileTreeRef.value
    if (t) {
      t.expandToPath(path)
      t.revealActive()
    }
  })
}

// ─── 沉浸式壳 T5：dock → 文件抽屉定位（V1 定位口径）───
// 文件/重命名钮：开文件抽屉（桌面抽屉唯一源 state.drawer）+ 树内展开祖先前缀并滚到当前行，
// 行内 ⋯ 菜单执行操作（重命名逻辑留树内不动；移动也归树内 ⋯ 单写面）。演进位：dock 直出重命名对话框/命令面板
// （spec §12），V1 不做——写面唯一（docActions 单写面，dock 删除钮直调同款函数，禁第二实现）。
// revealActive/expandToPath = FileTree setup return 既有方法（fileTreeRef 经模板 ref 直取，
// collapseAll 先例同形）；滚动走组件既有实现，不新写（preventScroll 红线口径归组件）。
function onRevealTree(kind) {
  // kind（file|rename|move|delete）：file 已分流 = 开/关 toggle（2026-11-23 拍板：抽屉已开
  // 且未钉住 → 再点收起；钉住态 = 左槽常驻不归它关，图钉钮 toggleTreeSlot 自理）；
  // 其余同为「开抽屉 + 定位当前行」，留参为演进位（直出对话框时按 kind 分派）
  if (kind === 'file' && !treePinned.value && state.drawer === 'file') {
    state.drawer = null
    return
  }
  activePanel.value = 'file'
  state.drawer = 'file'
  nextTick(() => {
    const t = fileTreeRef.value
    if (t && state.currentPath) {
      t.expandToPath(state.currentPath)
      t.revealActive()
    }
  })
}

// ─── 移动端搜索抽屉拖拽（移植 MobileSheet.js 逻辑，P2-8）───
let searchDrawerDragging = false
let searchDrawerStartY = 0
let searchDrawerStartH = 0
let searchDrawerSwipY = -1 // 下滑关闭：touchstart 起点 Y（与 startH 解耦，供 swipe 关闭判断）

function searchDrawerTouchStart(e) {
  if (window.innerWidth >= 1024) return
  const drawer = document.getElementById('search-drawer')
  if (!drawer) return
  searchDrawerDragging = true
  searchDrawerStartY = e.touches[0].clientY
  searchDrawerSwipY = searchDrawerStartY // P2-8 下滑关闭：记录起点
  searchDrawerStartH = drawer.offsetHeight
  drawer.style.transition = 'none'
}

function searchDrawerTouchMove(e) {
  if (!searchDrawerDragging || window.innerWidth >= 1024) return
  const drawer = document.getElementById('search-drawer')
  if (!drawer) return
  const dy = e.touches[0].clientY - searchDrawerStartY
  const h = Math.min(window.innerHeight * 0.85, Math.max(0, searchDrawerStartH - dy))
  drawer.style.height = h + 'px'
}

function searchDrawerTouchEnd(e) {
  // P2-8 下滑关闭：handle 区下滑 >40px → 关闭（与高度调节共用 touchend，先判断后调节）
  if (state.searchDrawerOpen && searchDrawerSwipY >= 0 && e && e.changedTouches) {
    const dy = e.changedTouches[0].clientY - searchDrawerSwipY
    searchDrawerSwipY = -1
    if (dy > 40) {
      state.searchDrawerOpen = false
      const drawer = document.getElementById('search-drawer')
      if (drawer) drawer.style.height = ''
      return
    }
  }
  searchDrawerSwipY = -1
  if (!searchDrawerDragging) return
  searchDrawerDragging = false
  const drawer = document.getElementById('search-drawer')
  if (!drawer) return
  drawer.style.transition = ''
  const h = drawer.offsetHeight
  if (h < window.innerHeight * 0.35) {
    state.searchDrawerOpen = false
    drawer.style.height = ''
  } else {
    drawer.style.height = h > window.innerHeight * 0.67 ? '85vh' : '50vh'
  }
}

// ─── 创建 App ───
export function createApp() {
  const app = Vue.createApp({
    setup() {
      provide('state', state)
      provide('api', api)
      provide('manage', manage)
      provide('trashAct', trashAct)

      // 面板切到回收站 → 刷新列表（trash 小，每次进入都取新；操作后另在 trashAct 内刷新）
      watch(activePanel, (p) => { if (p === 'trash') loadTrash() })

      // 关联呈现跟随当前文档（spec §6.4 候选①）：内容跟随由 DocRelated 组件的 props.path watch 承担
      // （侧栏/sheet 打开期间切换文档 → 内容原地换，开合状态保留）；文档消失（null）→ 收起容器
      watch(
        () => state.currentPath,
        (p) => { if (!p) { state.relOpen = false; state.relSheetOpen = false } }
      )

      // 桌面→移动 resize：强制 activePanel 回 'file'（防止搜索 face 带进文件 overlay）
      watch(
        () => window.innerWidth,
        (w) => {
          if (w < 1024) {
            activePanel.value = 'file'
            state.searchDrawerOpen = false
            state.filePanelOpen = false // resize 切入移动端：关闭移动端面板态（spec §3.5）
            state.view = 'home'         // 三补③（与 watch(isDesktop) 链双保险）：检索页旗标不得携进移动壳
            if (location.hash === '#search') history.replaceState(null, '', location.pathname)
            if (location.hash === '#prop' || location.hash.startsWith('#prop/')) { state.ppId = null; history.replaceState(null, '', location.pathname) }   // 提案页同纪律（spec 2026-11-25 §2）
            state.relOpen = false       // resize 切入移动端：收起关联侧栏（同纪律；sheet 由入口重开）
            state.relSheetOpen = false
          }
        }
      )

      // 关联 ↔ 目录浮层互斥（2026-11-23 关联桌面浮层化：两浮层同锚 dock 左缘同 z-50 层，
      // 同屏双浮 = 叠字乱版）。仅桌面互斥——平板带 861–1023 关联仍是 in-flow 侧栏
      //（≤1023px 零改动红线），与 toc-dd 浮层可共存。关 toc 走 toggleToc 现成语义
      //（含 stopScrollspy 收口），不自写置 false。'rel' 持久化 watch 已随槽值退役删除。
      watch(() => state.relOpen, (v) => {
        if (v && isDesktop.value && state.tocOpen) toggleToc()
      })
      watch(() => state.tocOpen, (v) => {
        if (v && isDesktop.value && state.relOpen) state.relOpen = false
      })
      // 来源浮层（1024–1279 浮形态，z50）与 AI 面板同带互斥（spec 2026-11-25 §5 S6 开一收一）。
      // innerWidth<1280 守卫：in-flow 档（≥1280）来源列是常规列，不与 AI 争位（档位让位=先转浮层再开 AI）。
      watch(() => state.ppSrcOverlay, (v) => {
        if (v && isDesktop.value && window.innerWidth < 1280 && state.aiOpen) requestAIClose('system')
      })
      watch(() => state.aiOpen, (v) => {
        if (v && isDesktop.value && window.innerWidth < 1280 && state.ppSrcOverlay) state.ppSrcOverlay = false
      })
      // 离页收口（2026-11-26 终审 S2/S3）：提案页浮层旗标不跨页残留（doc 面首个 Esc
      // 不吃「隐形层」）。持久共审（2026-12-22 用户拍板）：共审上下文派生自 ppId + view 门
      // （ppAskCtx）——关 AI 面板不清（提案页还在场，共审继续）；离提案页经 view 门自然失效。
      watch(() => state.view, (v) => {
        if (v !== 'proposals') { state.ppSrcOverlay = false; state.ppFilter = false; state.ppHelp = false }
      })

      // tag 选择器激活重取（P1 修复 2026-12-23）：桌面检索页 view→'search' / 移动搜索
      // 抽屉开 → 重取共享单一源（端点单 SQL 极廉；无轮询、无 TTL——写点 bump 另见
      // saveDoc/trashAct；agent/MCP 侧写无前端 hook，由本激活重取兜住下次开面）
      watch(() => state.view, (v) => { if (v === 'search') refreshTags() })
      watch(() => state.searchDrawerOpen, (v) => { if (v) refreshTags() })

      // 跨断点双旗标迁移（Review Focus 2）：state.drawer 桌面唯一源、移动旗标另路——
      // 两路各归各家，resize 跨断点不得出现两面板同开或全死。isDesktop 由 matchMedia 驱动，
      // 与上方 innerWidth 监听互补（后者管移动体系自身复位，本 watch 管桌面态不携出断点）。
      watch(isDesktop, (now, was) => {
        if (was && !now) {
          state.drawer = null          // 桌面→移动：桌面抽屉旗标归零（不携进 overlay 态）
          state.filePanelOpen = false  // 移动面板同点关闭（与 innerWidth 链双保险，防两开）
          state.view = 'home'          // 三补③（AGENTS 跨断点铁律）：检索页壳随 v-if 卸载同点清零
          if (location.hash === '#search') history.replaceState(null, '', location.pathname)
          if (location.hash === '#prop' || location.hash.startsWith('#prop/')) { state.ppId = null; history.replaceState(null, '', location.pathname) }   // 提案页同纪律（spec 2026-11-25 §2）
        } else if (!was && now) {
          state.filePanelOpen = false  // 移动→桌面：移动 overlay 旗标归零（桌面消费端本就不读它，此为复位兜底）
        }
      })

      // URL 状态同步（P1-4）：当前文档 + 编辑态进 hash；
      // replaceState 不产历史垃圾，前进/后退由 hashchange 兜底（markdown 软链 #doc/ 跳转同走此路）
      watch([() => state.currentPath, () => state.previewMode], ([p, preview]) => {
        // null 支路（spec 2026-11-22 §6.1）：回首页必须清 hash——replaceState 不产历史
        // 条目也不触发 hashchange，后退键不会「弹回文档」
        if (!p) {
          if (location.hash) history.replaceState(null, '', location.pathname)
          return
        }
        const url = docHash(p, { edit: !preview })
        if (location.hash !== url) history.replaceState(null, '', url)
      })
      window.addEventListener('hashchange', () => {
        if (location.hash === '#settings') { state.settingsOpen = true; return }  // 深链随时可达（boot 走 applyInitialHash，此为站内/手输路径）
        if (location.hash === '#memory') { openProposals(); return }   // 老深链重道（与 boot 同口径）
        if (location.hash === '#prop' || location.hash.startsWith('#prop/')) {
          openProposals(propHashId())
          return
        }
        if (location.hash === '#search') {   // 与 boot 同口径（replaceState 纪律下站内导航不产此事件——外链/手输兜底）
          if (!isDesktop.value) history.replaceState(null, '', location.pathname)
          else openSearch()
          return
        }
        const h = parseHash(location.hash)
        if (!h) return
        if (h.path !== state.currentPath) {
          // I-3：守卫中止（held）时文档没切，previewMode 绝不能跟随被中止目标的 hash 落位——
          // 等 openDoc 出结果再决定（mode-only 同路径变更不经此路，保持下方同步应用）；
          // 机器区目标 ?edit 忽略（只读落预览——openDoc 内强制预览的双保险）
          openDoc(h.path).then(r => { if (r !== 'held') state.previewMode = h.mode !== 'edit' && !isMachineZone(h.path) })
        } else if (!state.monitoring) {
          state.previewMode = h.mode !== 'edit' && !isMachineZone(state.currentPath)  // 同路径 mode-only：机器区 ?edit 忽略
        }
      })

      onMounted(() => {
        loadDocs().then(() => {
          applyInitialHash()
          applyBootRightSlot()   // T7 右槽回填（无 hash 才回填——与 hash 恢复不打架）
        })
        bootRestoreSession()   // 会话启动恢复（spec §2.5）：非阻塞渲染，内部 catch 静默
        loadTrash()   // rail 徽标 = 回收站文件总数，初始取一次
        refreshTags() // tag 选择器单一源首取（P1 修复：接棒旧 SearchPanel onMounted 自取）
        setInterval(pollChanges, 10000)
        // 通知 + 脉搏共用一个 30s 定时器：同周期串行触发两次取数（合并前为两个独立 30s 定时器）
        setInterval(() => { pollNotifications(); pollMemory() }, 30000)
        pollNotifications()
        pollMemory()

        // lastPresence 心跳（spec 2026-11-22-home-butler-landing §6.3）：加载即记一笔，
        // 5min 心跳仅 visible 续写（后台标签不冒充在场），hidden/pagehide 各兜一笔离场时刻。
        // boot 笔同样受 visible 门控（终审 M1）：浏览器重启恢复的后台标签不得续锚——
        // 「在场」的定义是看得见的标签，boot 兜底只是给前台首屏补锚。
        if (document.visibilityState === 'visible') beatPresence()
        setInterval(() => { if (document.visibilityState === 'visible') beatPresence() }, 300000)
        document.addEventListener('visibilitychange', () => {
          if (document.visibilityState === 'hidden') beatPresence()
        })
        window.addEventListener('pagehide', beatPresence)

        // 未保存守卫（P1-3）：仅 dirty 时拦刷新/关标签；浏览器忽略自定义文案
        window.addEventListener('beforeunload', (e) => {
          if (state.dirty) { e.preventDefault(); e.returnValue = '' }
        })

        // 兜底（Edge/键盘 scrollIntoView 程序化滚动）：应用壳内不存在合法的 window 滚动，出现即弹回
        window.addEventListener('scroll', () => {
          if (window.scrollY || window.scrollX) window.scrollTo(0, 0)
        }, { passive: true })

        // Escape 分层关闭（P1-5）：一次只关最上一层 app 持有的浮层；
        // 组件自有浮层（FileTree/TrashPanel 菜单、SearchPanel popover）由各自 handler 关。
        document.addEventListener('keydown', (e) => {
          if (e.key !== 'Escape') return
          // IME 红线（spec 2026-11-25 Task 5）：composing 态 Esc 归输入法（上屏/丢候选），
          // 不得截走分层关闭——驳回 textarea 常聚焦，本守卫是其唯一 Esc 出口的正确性前提。
          if (e.isComposing) return
          // 沉浸式壳 W1（T3）：桌面专属 fan/drawer 两层插在既有链前（Review Focus 5「只关最上层」），
          // 优先级归 shellState.escTarget 裁决（ppReject > settings > fan > drawer > search > ppFilter > dropdown）；
          // drawer 折叠 = 子页抽屉 + 桌面监控折算（关监控必须走 exitMonitorPage——保
          // homeRefreshSeq++ 首页重取语义，Home spec §6.3）；移动监控不折叠（恒 null），
          // Esc 出口保持下方原链位——移动 ≤1023px 行为逐条不变红线。
          const tgt = escTarget({
            ppReject: !!state.ppReject,
            settingsOpen: state.settingsOpen,
            fanOpen: !!(fabRef.value && fabRef.value.isOpen()),
            drawer: isDesktop.value ? (state.drawer || state.monitoring) : null,
            view: isDesktop.value ? state.view : null,   // 三补②同律：移动永不可置 search——喂 null 双保险
            ppSrcOverlay: state.ppSrcOverlay,
            ppFilter: state.ppFilter,
            ppHelp: state.ppHelp,
            dropdownOpen: state.notifOpen || state.moreMenuOpen || state.tocOpen,
          })
          if (tgt === 'ppReject') state.ppReject = null    // 驳回理由层（z89/90，设置 81 之上）居链首
          else if (state.settingsOpen) requestCloseSettings()  // 设置浮层次链首（spec §6）：只发请求，dirty 守卫在组件内
          else if (tgt === 'fan') { if (fabRef.value) fabRef.value.closeIfOpen() }  // 扇弧兜底（focus 在扇弧外时；扇弧内 FabMenu 自带 stopPropagation 已吃掉）
          else if (tgt === 'drawer') {
            if (state.monitoring) exitMonitorPage()   // 桌面宽抽屉：退场动画 + homeRefreshSeq（下方移动监控支不可达桌面）
            else state.drawer = null                  // 桌面子页抽屉（移动旗标不入折叠，下方各层原样）
          }
          else if (tgt === 'search') exitSearch()     // 检索页折叠位=drawer/监控之后、移动 sheet 族之前（spec §8 浮层压页面）
          else if (tgt === 'ppSrcOverlay') state.ppSrcOverlay = false   // 来源列浮层（z50 带；组件 watch 复位 activeSrcIdx）
          else if (tgt === 'ppFilter') state.ppFilter = false   // 提案筛选/帮助（z50 下拉带）：页面层之后、通知下拉族之前
          else if (tgt === 'ppHelp') state.ppHelp = false
          else if (state.notifOpen) closeNotifDropdown()
          else if (state.moreMenuOpen) state.moreMenuOpen = false
          else if (state.relSheetOpen) state.relSheetOpen = false
          else if (state.relOpen) state.relOpen = false
          else if (state.tocOpen) toggleToc()
          else if (state.aiOpen) requestAIClose('user')
          else if (state.monitoring) exitMonitorPage()
          else if (state.searchDrawerOpen) state.searchDrawerOpen = false
        })

        // 快捷键（Task 5，spec §5）：Ctrl+S 保存 / Ctrl+E 预览⇄编辑 / F2 重命名定位。
        // settings 浮层链首放行（浮层开着时快捷键归浮层自身，同 Esc 链 settings 居首纪律）；
        // 编辑器输入框不豁免（Ctrl+S/E 无输入语义冲突；F2 在 rename 输入行被组件
        // onEditKeydown 就地吞掉且不冒泡——行内改名不被抢）。
        // Ctrl+E 按 spec §5 默认值实现（Chromium/Edge 可 preventDefault，理论不占键）；
        // §13 实测项移交 W2 波闸目检——用户真机若被地址栏吃掉，退 Ctrl+Shift+E（spec §5 表同步改）。
        document.addEventListener('keydown', (e) => {
          if (state.settingsOpen) return
          // 检索页（spec 2026-11-23 §8）：无编辑器在场，Ctrl+S/E/F2 编辑快捷键整体禁用
          // （同 handler 顶部一守卫覆盖全链；F2 的树重命名定位在检索页也无对象）
          if (state.view === 'search') return
          if (e.ctrlKey && e.key.toLowerCase() === 's') {
            // Ctrl+S 保存（Shift 变体同收——preventDefault 顺带吃掉浏览器「另存为」）
            e.preventDefault()
            saveWithRetry()
          } else if (e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === 'e') {
            e.preventDefault()
            setMode(state.previewMode ? 'edit' : 'preview')
          } else if (e.key.toLowerCase() === 'f2') {
            e.preventDefault()
            onRevealTree('rename')
          }
        })

        // Ctrl/⌘+K → 检索页直达（spec §8）：桌面专属——移动不拦截（三补②，键还浏览器原生）；
        // settings 链纪律同上一个 handler 放行惯例；已在检索页 = openSearch(true) 幂等复焦全选
        document.addEventListener('keydown', (e) => {
          if (state.settingsOpen) return
          if (e.key && e.key.toLowerCase() === 'k' && (e.ctrlKey || e.metaKey)) {
            if (!isDesktop.value) return
            e.preventDefault()
            openSearch(true)
          }
        })

        // 监控页 L1 入口（Phase B 的 L0「后台 →」调它）
        window.openMonitorPage = openMonitorPage
        // 设置浮层入口（深链/控制台外链用；页面内入口 = rail 底部齿轮钮）
        window.openSettingsPage = openSettingsPage

        // 移动端 点击 overlay 关闭更多菜单 / 通知下拉
        document.addEventListener('click', (e) => {
          if (state.moreMenuOpen && !e.target.closest('[data-more-menu]')) {
            state.moreMenuOpen = false
          }
          if (state.notifOpen && !e.target.closest('[data-notif-bell], [data-notif-toggle]')) {
            // [data-notif-toggle] = FAB「通知」子钮（桌面唯一入口）：开态由 onFabPick→toggleNotifDropdown
            // 置起，同一 click 冒泡到此不得抵消（同 TopBar data-toc-toggle 豁免一理，bug 同族）
            closeNotifDropdown()
          }
        })

        // 桌面浮层抽屉点外关闭（spec 2026-11-22 §4 表「文件 320px」行收起列承诺的第四路——
        // Esc/开文档/FAB 再点之外的「点外关闭」，2026-11-23 用户拍板补位）。守卫链：
        // 仅桌面浮层态——钉住态（treePinned）= in-flow 左槽常驻不点外关；
        // 移动端由 isDesktop 守卫天然挡住（≤1023px 零改动红线）。
        // 豁免（不关）：panel-shell 抽屉自身（含搜索/回收站面）；fab-root FAB/扇弧——
        // 子钮 pick 经 drawerNext 自决开合，不得被同点外点链抵消；dock 右缘操作条——
        // 其文件/重命名/删除钮经 revealTree 开抽屉，同一 click 冒泡再关会把开动作吞掉
        //（豁免同 FAB 一理，先例参 TopBar onDocClick 对 data-toc-toggle 的豁免）。
        // [data-drawer-entry]：Home G4「去回收站」链接经 openTrashFace 开抽屉（恒开
        // 语义），同一 click 冒泡进本监听不得把刚开的抽屉再吞掉——入口级标记由
        // Home.js 模板只挂回收站行（同 data-notif-toggle 入口粒度先例，禁整盒豁免）。
        // [data-tree-menu]：FileTree 操作菜单 Teleport 在 body 顶层不在抽屉子树——
        // 点「重命名/删除/新建」菜单项=点内（2026-11-23 用户目检抓获，红线同款）。
        document.addEventListener('click', (e) => {
          if (!isDesktop.value || !state.drawer || treePinned.value) return
          const t = e.target
          if (!t || !t.closest) return
          // 防御：target 已被同刻的 v-if 重渲染摘除（closest 恒 null）——无法证内外，保守不关
          if (!document.contains(t)) return
          if (t.closest('.panel-shell') || t.closest('.fab-root') || t.closest('.dock') || t.closest('[data-drawer-entry]') || t.closest('[data-tree-menu]')) return
          state.drawer = null
        })

        // 桌面关联浮层点外关闭（2026-11-23 浮层化，同款守卫链先例参上条抽屉点外关闭监听注）：
        // 豁免两面不关：.rel-side 浮层自身；.dock 右缘操作条——关联钮自身经 openDocFace
        // toggle，同一 click 冒泡再关会把开动作吞掉（豁免同 FAB/抽屉一理）。
        // 移动端由 isDesktop 守卫天然挡住（≤1023px 零改动红线，sheet 各有关闭路径）。
        document.addEventListener('click', (e) => {
          if (!isDesktop.value || !state.relOpen) return
          const t = e.target
          if (!t || !t.closest) return
          if (t.closest('.rel-side') || t.closest('.dock')) return
          state.relOpen = false
        })

        // 提案页筛选/帮助浮层点外关闭（浮层 toggle 外点纪律，spec 2026-11-25 Task 5）：
        // 豁免链三件——两个浮层自身；两个 toggle 入口（队列头钮，入口粒度 data-pp-toggle
        // 标记——开态同点冒泡再关即「点开又秒关」红线指纹，禁整盒豁免）。
        document.addEventListener('click', (e) => {
          if (!state.ppFilter && !state.ppHelp) return
          const t = e.target
          if (!t || !t.closest) return
          if (t.closest('.pp-fpop') || t.closest('.pp-hpop') || t.closest('[data-pp-toggle]')) return
          state.ppFilter = false
          state.ppHelp = false
        })

        // vault 软链跳转（单一委托 click）：作用域严格限定 #preview（预览区）与 #ai-messages（AI 聊天容器）；
        // 监控页不接跳转。活链带 data-vault-path（死链/歧义无该属性 → 选择器不命中，本就不可点）。
        // 点击落账（spec 2026-11-13 §4.4）：openDoc 之前发出、不 await（fire-and-forget，恒 204）；
        // filetree 点击无 md-softlink 不经过此处（D5 不落账）；未遂点击（openDoc 404）不补记（D8）。
        // 修饰键（P2⑥ / I-1，见函数体内注）：alt 不落账先放行；meta/ctrl 先落账后自开新标签；均不进站内切换。
        document.addEventListener('click', (e) => {
          const a = e.target && e.target.closest ? e.target.closest('a.md-softlink[data-vault-path]') : null
          if (!a) return
          const inAi = !!a.closest('#ai-messages')
          if (!inAi && !a.closest('#preview')) return
          const path = a.getAttribute('data-vault-path')
          // I-1 收口（终审 2026-11-18）：alt=下载语义，对 #doc/ 片段链即下载当前页——非访问意图，
          // 不落账直接放行（spec D8「点击=打开成功才落」字面口径；meta/ctrl 新标签仍是真实访问，照常落账）
          if (e.altKey) return
          if (inAi) {
            api.recallClick({
              path,
              via: 'ai',
              query: aiChatRef.value ? aiChatRef.value.lastSearchQuery() : '',
              session_id: state.sessionId
            })
          } else {
            api.recallClick({ path, via: 'preview' })
          }
          // 修饰键（P2⑥ + 目检轮 C）：meta/ctrl 先落账（真实访问意图），再**自开新标签**——
          // 同页 fragment 链接（#doc/…）修饰键点击 Chrome 并不开新标签，「语义交回浏览器」不成立；
          // preventDefault + window.open('_blank','noopener') 跨浏览器一致（用户手势内，弹窗拦截不咬）
          if (e.metaKey || e.ctrlKey) {
            e.preventDefault()
            const href = a.getAttribute('href')
            if (href) window.open(href, '_blank', 'noopener')
            return
          }
          e.preventDefault()
          // 调用式保持原样（bug 83e7241f 回归钉逐字匹配 fromLink=true 实参）
          openDoc(a.getAttribute('data-vault-path'), a.getAttribute('data-vault-anchor'), true)
        })

        // 初始欢迎消息由 AIChatPanel 内部处理
      })

      // isDesktop：模块级 matchMedia 驱动 ref（动效层分节旁声明），setup 透传给模板

      function toggleNotifDropdown() {
        if (state.notifOpen) closeNotifDropdown()
        else {
          // v-show 元素常驻：退场类 notif-closing 不清除则再开时 notifOut(fill:both) 顶替
          // notif-in（第二次起「展开一瞬间立即收起」，bug 83de96eb）；挂起定时器同清
          clearTimeout(notifCloseT)
          const el = document.querySelector('.notif-dropdown')
          if (el) el.classList.remove('notif-closing')
          state.notifOpen = true
        }
      }

      // FAB 扇弧选择（Task 3 收口）：notifications → 既有下拉；settings → 设置浮层
      //（修 T2 占位的 drawer='settings' 死值）；monitor → 既有 openMonitorPage（批准偏离：
      // monitoring 单实例，桌面由 mwrap 宽抽屉承载）；file/search/trash → 抽屉态机，
      // activePanel 与 drawer 同源（面 v-show 复用，spec §4「再点同一子钮即收」归 drawerNext）
      function onFabPick(id) {
        if (id === 'notifications') { toggleNotifDropdown(); return }
        if (id === 'settings') { openSettingsPage(); return }
        if (id === 'monitor') { openMonitorPage(); return }
        if (id === 'proposals') { openProposals(); return }   // 提案子钮（spec 2026-11-25 §2；openProposals 自带监控让位）
        if (id === 'search') { if (state.monitoring) exitMonitorPage(); openSearch(true); return }   // 检索页升格（spec §3）：不再占抽屉值域
        // 监控与树槽互斥（反向支）：监控页在场开子页抽屉先退监控——走 exitMonitorPage
        // 保 homeRefreshSeq++ 首页重取语义（treePinned 已含 !state.monitoring，钉槽同步让位）
        if (state.monitoring) exitMonitorPage()
        activePanel.value = id
        state.drawer = drawerNext(state.drawer, id)
      }

      async function markAllRead() {
        closeNotifDropdown()   // 退场与 API 并行
        await api.markNotificationsRead({ all: true })
        state.notifications = []
        state.unreadCount = 0
      }

      async function openNotif(n) {
        closeNotifDropdown()   // 退场先行；深链接力 = 下拉溶解 → L0 面 cFaceIn 滑入 / page-turn 翻页
        await api.markNotificationsRead({ ids: [n.id] })
        state.notifications = state.notifications.filter(x => x.id !== n.id)
        state.unreadCount = Math.max(0, state.unreadCount - 1)
        // 深链：本次 run 产出的 proposal_ids（JSON id 列表）→ 提案页选中首个提案
        // （spec 2026-11-25 入口改道，双端统一；id 寻址——spec 2026-12-07）
        let ids = []
        try {
          ids = n.proposal_ids ? JSON.parse(n.proposal_ids) : []
        } catch (e) { /* 非 JSON → 退回报告路径 */ }
        // 旧行容错：列值是退役前的 relpath 串（列改名原样保留）——不产无效深链：
        // 只认数字 id，旧串落到下方报告分支（中性呈现，通知本体照常已读）。
        const firstId = Array.isArray(ids) ? ids.find((x) => typeof x === 'number') : undefined
        if (firstId !== undefined) {
          openProposals(firstId)   // 通知提案深链 → 提案页选中该记录（spec 2026-11-25 入口改道）
          return
        }
        // 深链：本次 run 写出的报告渠道文件（index/reports/**，JSON 字符串）→ 按文档打开
        // （proposal_ids 无数字 id 时才走到这里，由上方 return 保证；报告面退役，报告留监控页口径）
        let rpaths = []
        try {
          rpaths = n.report_paths ? JSON.parse(n.report_paths) : []
        } catch (e) { /* 非 JSON → 退回报告路径 */ }
        if (Array.isArray(rpaths) && rpaths.length) {
          openDoc(rpaths[0])   // 报告面退役（spec 2026-11-25 范围拍板：报告留监控页）→ 报告文件按文档打开
          return
        }
        if (n.report_path) openDoc(n.report_path)
      }

      function relativeTime(ts) {
        const diff = Math.floor((Date.now() / 1000) - ts)
        if (diff < 60) return '刚刚'
        if (diff < 3600) return Math.floor(diff / 60) + '分钟前'
        if (diff < 86400) return Math.floor(diff / 3600) + '小时前'
        return Math.floor(diff / 86400) + '天前'
      }

      // 原 Options API methods 块内容（重写时迁回 setup，勿再丢失）
      function onEditorInput(text) {
        state.docContent = text
        state.dirty = true
      }

      function acceptConflict() {
        const path = state.conflict.path
        state.conflict = null
        api.getDoc(path).then(text => {
          state.docContent = text
          state.dirty = false
        }).catch(() => { })
      }

      // 跳至主要内容（skip link 程序化聚焦）：不走 hash 导航，防 hash 改写丢当前文档深链；
      // preventScroll 红线：main 常驻视口，不需也绝不允许程序化滚动
      function skipToMain() {
        const el = document.getElementById('main-content')
        if (el) el.focus({ preventScroll: true })
      }

      return {
        state, editorPaneRef, fileTreeRef, aiChatRef, fabRef, isDesktop, ICONS,
        activePanel, panels, activePanelCfg,
        panelDrawerOpen, panelWidth, treePinned, toggleTreeSlot,
        docHeadSegs, docPrivate, docMachine, hasDoc, onRevealTree,
        onRailClick, onTreeSelect, onSearchPick,
        onFabPick, fabBadges,
        onRunDone, onPeekPick, toggleChatPin,
        openDocFace, badgeParts, trashCount, openMonitorPage, exitMonitorPage, openSettingsPage, onSettingsClosed, pollMemory,
        goHome, openTrashFace, openProposals, onProposalsPick, onProposalAsk, ppAskCtx, ppAskLabel,
        searchDrawerTouchStart, searchDrawerTouchMove, searchDrawerTouchEnd,
        loadDocs, openDoc, saveWithRetry, downloadDoc, setMode,
        handleToolResult, startNewSession, toggleAI, requestAIClose, renderMarkdown, onSwitchSession, onSessionActive, onHomeOpenChat,
        toggleNotifDropdown, markAllRead, openNotif, relativeTime,
        onEditorInput, acceptConflict, skipToMain,
        tocItems, toggleToc, onTocClickItem
      }
    },
    template: `
      <div class="flex h-full">
        <!-- 键盘直达主区（P2②）：屏外常驻，Tab 首站显形（样式 style.css .skip-link） -->
        <a class="skip-link" href="#main-content" @click.prevent="skipToMain">跳至主要内容</a>
        <!-- 左侧图标 rail（沉浸式壳 W1 T3：桌面退役 lg:hidden——桌面入口 = 左下 FAB 扇弧，
             rail 上的桌面替代无需迁移代码；移动 rail 面板体系原样） -->
        <aside class="sidebar-shell flex shrink-0 lg:hidden">
          <!-- rail（桌面 64px / 移动 48px） -->
          <div class="rail">
            <button v-for="p in panels" :key="p.id" type="button"
              class="rbtn" :class="{ on: (activePanel === p.id && !state.filePanelOpen && !state.searchDrawerOpen) || (p.id === 'search' && state.searchDrawerOpen) || ((p.id === 'file' || p.id === 'trash') && state.filePanelOpen && activePanel === p.id) }"
              :title="p.label" :aria-label="p.label + '页'"
              @click="onRailClick(p)">
              <span class="ricon" v-html="p.icon"></span>
              <span class="rlabel">{{ p.label }}</span>
              <!-- 回收站徽标 = 文件总数（0 不渲染，同徽标 .badge 模式） -->
              <span v-if="p.id === 'trash' && trashCount > 0" class="badge">{{ trashCount > 99 ? '99+' : trashCount }}</span>
            </button>
            <div class="rsep"></div>
            <!-- 提案页槽位（spec 2026-11-25 §2；原控制台槽改道（文案已拍板）：
                 徽标 = 需人参与态总和（待审 + failed，定稿 2026-10-23；0 不渲染；hover title 分解构成） -->
            <button type="button"
              class="rbtn" :class="{ on: state.view === 'proposals' }"
              :title="'提案' + (badgeParts.total > 0 ? ' · 待审 ' + badgeParts.awaiting + ' · 失败 ' + badgeParts.failed : '')"
              aria-label="提案页" @click="openProposals()">
              <span class="ricon"><svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="6" cy="12" r="2.4"/><circle cx="17" cy="6" r="2.4"/><circle cx="17" cy="18" r="2.4"/><path d="M8.2 11 14.8 7.2M8.2 13l6.6 3.8"/></svg></span>
              <span class="rlabel">提案</span>
              <span v-if="badgeParts.total > 0" class="badge">{{ badgeParts.total > 99 ? '99+' : badgeParts.total }}</span>
            </button>
            <!-- 底部锚定齿轮（spec 2026-11-22 §6 modal 改版：设置唯一入口；margin-top:auto 与
                 既有钮组不互挤，常驻可见；icon-only 照 rail 钮样式，aria-label 满足审计钉） -->
            <button id="settings-rail-btn" type="button" class="rbtn rail-gear" :class="{ on: state.settingsOpen }"
              title="设置" aria-label="设置" @click="openSettingsPage()">
              <span class="ricon"><svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3.1"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2.1 2.1 0 1 1-2.97 2.97l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1.03 1.56v.11a2.1 2.1 0 1 1-4.2 0v-.11a1.7 1.7 0 0 0-1.03-1.56 1.7 1.7 0 0 0-1.87.34l-.06.06a2.1 2.1 0 1 1-2.97-2.97l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.56-1.03H2.6a2.1 2.1 0 1 1 0-4.2h.11a1.7 1.7 0 0 0 1.56-1.03 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2.1 2.1 0 1 1 2.97-2.97l.06.06a1.7 1.7 0 0 0 1.87.34h.09a1.7 1.7 0 0 0 1.03-1.56V2.6a2.1 2.1 0 1 1 4.2 0v.11a1.7 1.7 0 0 0 1.03 1.56 1.7 1.7 0 0 0 1.87-.34l.06-.06a2.1 2.1 0 1 1 2.97 2.97l-.06.06a1.7 1.7 0 0 0-.34 1.87v.09a1.7 1.7 0 0 0 1.56 1.03h.11a2.1 2.1 0 1 1 0 4.2h-.11a1.7 1.7 0 0 0-1.56 1.03z"/></svg></span>
              <span class="rlabel">设置</span>
            </button>
          </div>

        </aside>

        <!-- 二级面板容器（T3 桌面浮层化后自 rail aside 上提至根级：桌面钉态 .pinned 须作根 flex
             子项参与布局挤压文档列；浮层/移动 fixed 态不参与布局、位序无关）。
             移动 ≤1023px：open=filePanelOpen + 260px 左滑 overlay（style.css 媒体块原位规则，逐字不变）；
             桌面：open=panelDrawerOpen（state.drawer/treePinned 折算），absolute 贴左缘悬浮抽屉，
             钉态转 in-flow 左槽 -->
        <div class="panel-shell" :class="{ open: panelDrawerOpen, pinned: treePinned }" :style="{ width: panelWidth + 'px' }">
          <div v-show="activePanel === 'file'" class="panel-face">
            <div class="p-head">
              <span class="ptitle">文档</span>
              <span class="pcount">{{ state.files.length }}</span>
              <span class="pacts">
                <!-- 图钉钉左槽（计划 Self-Review 1 并入 T3）：桌面专属入口（移动 rail 体系无此概念）；
                     aria-pressed 报钉态，点击翻转 slots.tree 即落盘（mdvault.shellSlots，T7 并 right 槽） -->
                <button v-if="isDesktop" type="button" class="ibtn" :aria-pressed="treePinned ? 'true' : 'false'"
                  :title="treePinned ? '取消钉住' : '钉住为左槽'" aria-label="将文件面板钉住为左槽"
                  @click="toggleTreeSlot">
                  <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M12 17v5"/><path d="M8.5 3h7l-.7 6 2.7 2.7H6.5l2.7-2.7z"/></svg>
                </button>
                <button class="ibtn" title="收起全部文件夹" aria-label="收起全部文件夹"
                  @click="fileTreeRef && fileTreeRef.collapseAll()">
                  <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M7 15l5 5 5-5"/><path d="M7 9l5-5 5 5" transform="translate(0 2)"/></svg>
                </button>
              </span>
            </div>
            <div class="flex-1 min-h-0 overflow-hidden">
              <FileTree ref="fileTreeRef" :files="state.files" :dirs="state.dirs" :current-path="state.currentPath"
                :is-desktop="isDesktop" :loaded="state.docsLoaded" @select="onTreeSelect" />
            </div>
          </div>
          <div v-show="activePanel === 'trash'" class="panel-face">
            <TrashPanel :items="state.trashItems" :loaded="state.trashLoaded" />
          </div>
        </div>

        <!-- 移动端文件面板 overlay backdrop（<1024px，spec §3.5） -->
        <div class="file-overlay-backdrop fixed inset-0 bg-black/30 z-30 lg:hidden" aria-hidden="true"
          :class="{ hidden: !state.filePanelOpen }"
          @click="state.filePanelOpen = false"></div>

        <!-- 移动端搜索抽屉 backdrop（<1024px，spec §3.5） -->
        <div id="search-drawer-backdrop" class="search-drawer-backdrop fixed inset-0 bg-black/30 z-30 lg:hidden" aria-hidden="true"
          :class="{ hidden: !state.searchDrawerOpen }"
          @click="state.searchDrawerOpen = false"></div>

        <!-- 移动端搜索抽屉（80vh 底部抽屉，复用 #ai-panel 抽屉 CSS，spec §3.5） -->
        <div id="search-drawer" class="search-drawer fixed left-0 right-0 z-40 flex flex-col"
          :class="{ open: state.searchDrawerOpen }">
          <div id="search-sheet-handle" class="flex items-center justify-center"
            @touchstart.passive="searchDrawerTouchStart"
            @touchmove.passive="searchDrawerTouchMove"
            @touchend="searchDrawerTouchEnd"
            @touchcancel="searchDrawerTouchEnd"
            @click="state.searchDrawerOpen = false"></div>
          <div class="flex-1 min-h-0">
            <SearchPanel :on-pick="onSearchPick" />
          </div>
        </div>

        <!-- Main area -->
        <div class="flex-1 flex overflow-hidden relative"
          :class="{ 'ai-open': state.aiOpen }">
          <main id="main-content" tabindex="-1" class="relative flex-1 flex flex-col overflow-hidden"
            :class="{ 'ai-open': state.aiOpen }">
            <TopBar :current-path="state.currentPath" :mode="state.previewMode ? 'preview' : 'edit'"
              :doc-missing="state.docMissing" :privacy-dirs="state.privacyDirs"
              :more-menu-open="state.moreMenuOpen"
              :notif-open="state.notifOpen" :unread-count="state.unreadCount" :notifications="state.notifications"
              :toc-open="state.tocOpen" :toc-items="tocItems" :rel-open="state.relOpen" :ai-open="state.aiOpen"
              @set-mode="setMode" @save="saveWithRetry" @download="downloadDoc"
              @toggle-more-menu="state.moreMenuOpen = !state.moreMenuOpen"
              @toggle-toc="toggleToc" @toc-click="onTocClickItem"
              @open-doc-face="openDocFace"
              @go-home="goHome()"
              @toggle-notif-dropdown="toggleNotifDropdown" @mark-all-read="markAllRead" @open-notif="openNotif" />

            <!-- 编辑器面：监控页 L1 打开时收起（v-show 保持 DOM 与编辑态；两面互斥，
                 监控页 = 定稿设计场景 02 独立页面，组件自持 .mwrap 滚动层）；
                 .doc-enter = 自监控页返回时的入场（display:none→block 自动重放；reduced-motion → 纯 opacity）；
                 文档区 = 横向 flex（spec §6.4 候选①）：滚动中栏（680px 列在剩余空间一次性重居中）
                 + 关联面（两态口径 2026-11-23：≥1024 桌面 = 目录同款右缘浮层，fixed 悬浮不占栏不挤主区，
                 样式见 style.css 沉浸式壳分节浮层化块；861–1023 平板 = 原 280px in-flow 侧栏，关闭态
                 width 0 零占位；≤860px 侧栏 display:none，改由底部抽屉 #rel-sheet 承载） -->
            <div v-show="!state.monitoring" class="doc-enter flex-1 flex overflow-hidden">
              <!-- 首页·管家日报（spec 2026-11-22）：未选文档即首页；与文档滚动列互斥占位
                   （Home 自带 hb-scroll 滚动层，样式层见 style.css hb- 分节；Task 4 = 挂载骨架） -->
              <Home v-if="!state.currentPath && state.view !== 'search' && state.view !== 'proposals'" @open-doc="openDoc" @open-proposals="openProposals()" @open-trash="openTrashFace()" @open-chat="onHomeOpenChat" @open-monitor="openMonitorPage()" />
              <!-- 文档列（T4）：桌面文档头行 + 滚动正文（doc-head 在 .doc-enter 内，随入场转场；
                   ≤1023px doc-head v-if 恒 false——顶栏原样承载，红线零触达） -->
              <div v-show="!!state.currentPath && state.view !== 'search' && state.view !== 'proposals'" class="doc-enter flex-1 flex flex-col min-w-0 overflow-hidden">
                <div v-if="isDesktop && state.currentPath" class="doc-head">
                  <span class="doc-bp"><template v-for="(seg, di) in docHeadSegs" :key="di"><span v-if="di > 0" class="doc-sep">/</span><span :class="{ 'doc-cur': di === docHeadSegs.length - 1 }">{{ seg }}</span></template></span>
                  <span v-if="docPrivate" class="doc-lock" title="此文档位于隐私目录，内容模型不可见"><span v-html="ICONS.lock"></span>模型不可见</span>
                  <span v-if="docMachine" class="doc-lock" title="机器区 · 只读"><span v-html="ICONS.lock"></span>机器区 · 只读</span>
                  <span v-if="state.dirty" class="doc-dirty" title="有未保存改动">未保存</span>
                </div>
                <div class="doc-scroll flex-1 min-w-0 overflow-y-auto p-4 md:p-6">
                  <ConflictBanner v-if="state.conflict"
                    :tool-name="state.conflict.toolName" :path="state.conflict.path"
                    @accept="acceptConflict" @dismiss="state.conflict = null" />
                  <EditorPane ref="editorPaneRef" :content="state.docContent" :mode="state.previewMode ? 'preview' : 'edit'"
                    :doc-missing="state.docMissing"
                    @input="onEditorInput" @save="saveWithRetry" @download="downloadDoc" />
                </div>
              </div>
              <!-- 检索页（spec 2026-11-23 §3 同几何不同实例）：自建 scroller，与文档列共读三 token（T3 接
                   --col-*）；v-show 常驻=搜索词/结果/滚动位离返不丢（§4 状态保持）；组件 S2 原地升格 -->
              <section class="search-page flex-1 min-w-0" v-show="state.view === 'search'">
                <SearchPanel :on-pick="onSearchPick" />
              </section>
              <!-- 提案独立页（spec 2026-11-25 §2）：队列⇄详情两列工作台；v-show 常驻 = 队列滚动位/选中离返不丢；
                   移动 ≤1023 堆栈形态同组件（媒体层切换，Task 8） -->
              <section class="pp-page flex-1 min-w-0" v-show="state.view === 'proposals'">
                <ProposalsPage @pick="onProposalsPick($event)" @open-doc="openDoc($event)" @ask="onProposalAsk($event)" />
              </section>
              <aside class="rel-side" :class="{ open: state.relOpen }">
                <DocRelated v-if="state.relOpen" :path="state.currentPath"
                  @open-doc="openDoc($event)" @close="state.relOpen = false" />
              </aside>
            </div>
            <!-- 后台监控页 L1（非对称网格 02E：1200px 双列 1:1.6，≤1023px 单列零重排） -->
            <MonitorPage v-show="state.monitoring" @back="exitMonitorPage()" @open-doc="openDoc"
              @restored="loadDocs()" />
          </main>

          <!-- Notification bell dropdown（放在 main 外层，避免被 overflow:hidden 裁剪）。
               T4 锚层迁移：外层 .notif-anchor 唯一锚点切换面——移动 display:contents 零侵占
               （下拉本体仍 absolute 锚主容器，top:48/right:8 原位逐字不变）；桌面 fixed 锚
               扇区展开位上方（style.css 沉浸式壳 T4 分节）。下拉本体 DOM/动画/aria 零改动 -->
          <div class="notif-anchor">
            <div v-show="state.notifOpen"
              class="absolute max-h-[420px] bg-surface border border-border rounded-xl shadow-lg z-50 flex flex-col overflow-hidden notif-dropdown">
            <div v-if="state.notifications.length > 0" class="flex items-center justify-between px-3.5 py-2.5 border-b border-border shrink-0">
              <span class="font-ui text-xs font-semibold text-text">{{ state.unreadCount }} 条未读</span>
              <button class="font-ui text-[11px] text-muted hover:text-brass transition-colors"
                @click="markAllRead">全部已读</button>
            </div>
            <div class="flex-1 overflow-y-auto min-h-0 notif-list" aria-live="polite">
              <div v-if="state.notifications.length === 0" class="px-4 py-10 text-center">
                <p class="font-ui text-xs text-muted/60">暂无通知</p>
              </div>
              <button v-for="n in state.notifications" :key="n.id"
                class="w-full text-left px-3.5 py-2.5 hover:bg-[color-mix(in_srgb,var(--brass)_8%,transparent)] transition-colors border-b border-border last:border-b-0 notif-item"
                @click="openNotif(n)">
                <div class="flex items-center gap-2">
                  <span class="status-dot" :class="'status-' + n.status"></span>
                  <span class="font-ui text-xs font-medium text-text truncate flex-1">{{ n.name }}</span>
                  <span class="font-ui text-[10px] text-muted/50 whitespace-nowrap">{{ relativeTime(n.ts) }}</span>
                </div>
                <p class="font-ui text-[12px] text-muted mt-0.5 truncate">{{ n.summary }}</p>
                <p v-if="n.ops_total || n.files_changed"
                   class="font-ui text-[10px] text-muted/50 mt-0.5">{{ n.ops_total }} 次操作 · {{ n.files_changed }} 个文件</p>
              </button>
              </div>
            </div>
          </div>

          <!-- AI 面板切换按钮（移动端：圆形，固定右下角。桌面端旧 #ai-btn tab 已退役——
               入口升格为右缘暗金半隐握把 bubble-peek，spec §4A；移动 #ai-btn-mobile 原样） -->
          <button id="ai-btn-mobile" class="lg:hidden fixed right-4 flex items-center justify-center z-40"
            @click="toggleAI(!state.aiOpen)" aria-label="打开/关闭 AI管家">
            <span class="ai-bowtie w-5 h-5" v-html="ICONS.bowtie"></span>
          </button>

          <!-- 移动端 backdrop + 拖拽手柄 -->
          <MobileSheet :open="state.aiOpen" @close="toggleAI(false)" />

          <!-- 关联 bottom sheet（spec §6.4 候选① 移动 ≤860px：80vh 底部抽屉，.search-drawer 规格 1:1；
               四路关闭 = 关闭钮 / backdrop / 手柄点击 / 顶栏「更多」→「关联」再点一次；
               ≥861px 由 style.css ID 规则隐藏，侧栏承载） -->
          <div id="rel-sheet-backdrop" class="rel-sheet-backdrop" aria-hidden="true"
            :class="{ show: state.relSheetOpen }"
            @click="state.relSheetOpen = false"></div>
          <div id="rel-sheet" class="rel-sheet" :class="{ open: state.relSheetOpen }">
            <div class="rel-sheet-handle" @click="state.relSheetOpen = false"></div>
            <DocRelated v-if="state.relSheetOpen" :path="state.currentPath"
              @open-doc="openDoc($event)" @close="state.relSheetOpen = false" />
          </div>

          <!-- 沉浸式壳 W1（plan Task 2/3）：左下全局入口扇弧——桌面专属（isDesktop = matchMedia 1024px，
               移动端零渲染零样式触达）；接线（T3）：notifications → 既有下拉，settings → 设置浮层，
               monitor → 监控宽抽屉（monitoring 单实例），file/search/trash → 左缘悬浮抽屉（state.drawer 态机）；
               @home 复用既有 goHome（currentPath 置 null → hash watch null 支路 replaceState 清 hash，spec §3 B1） -->
          <fab-menu v-if="isDesktop" ref="fabRef" :badges="fabBadges" :class="{ 'is-dim': state.view === 'search' }" @pick="onFabPick" @home="goHome()"></fab-menu>

          <!-- 沉浸式壳 W2（plan Task 5）：右缘文档操作条——桌面专属双保险（v-if=isDesktop + 根
               hidden lg:flex），hasDoc（含 docMissing 缺失态：钮禁用但条在场，零跳变）驱动渲染，
               Home 态零 chrome。移动零触达（≤1023px 顶栏「更多」菜单原样）。
               文件/重命名钮走 revealTree（定位树内行，移动等操作由 ⋯ 菜单执行）；删除 = docActions 同款直调
               + revealTree 定位（组件内零第二实现）。样式 .dock 分节 z-index:10（spec §7） -->
          <right-dock v-if="isDesktop && hasDoc && state.view !== 'search' && state.view !== 'proposals'" class="hidden lg:flex"
            :has-doc="hasDoc" :mode="state.previewMode ? 'preview' : 'edit'" :dirty="state.dirty"
            :doc-missing="state.docMissing" :rel-open="state.relOpen" :toc-open="state.tocOpen"
            :file-open="state.drawer === 'file' || treePinned"
            :current-path="state.currentPath" :files="state.files"
            @set-mode="setMode" @save="saveWithRetry" @download="downloadDoc"
            @toggle-toc="toggleToc" @open-doc-face="openDocFace" @reveal-tree="onRevealTree" />

          <!-- 沉浸式壳 W5（plan Task 7，spec §4A）：右缘暗金半隐握把 + 管家气泡栈——桌面专属（红线：
               ≤1023px 零触达）。visible=!aiOpen && !aiMorph：聊天（浮窗/占槽）在场时握把让位，morph 交接
               窗口同让位（反向全程无双影、落定帧同帧换手——spec 2026-11-26 §7.3 拍板⑦）；expand=点握把开聊天
               （chatwin 态组件内先起正向 morph），pick=点气泡按 dest 分派（onPeekPick）；pill 合计 = 铃铛未读 + 未读回话 -->
          <bubble-peek v-if="isDesktop" :class="{ 'has-dock': hasDoc && state.view !== 'search' && state.view !== 'proposals' }" :visible="!state.aiOpen && !state.aiMorph"
            :unread="state.unreadCount" :replies="state.peekReplies" :doc-missing="state.docMissing"
            @expand="toggleAI(true)" @pick="onPeekPick" />

          <!-- 本文目录浮层（P4-3 · T5 自 TopBar 迁入根级单实例）：桌面锚 dock 左缘、移动锚顶栏下
               （style.css .toc-dd 两媒体态）。TopBar 的桌面「目录」钮与旧 toc-dd 随 TopBar 桌面隐身
               （lg:hidden 下不渲染），移动「目录」钮与浮层消费路径原样不变——app 级滚动同步/scrollspy/
               Esc/aiOpen 互斥各消费器本就在 app 层，仅 DOM 位从顶栏子树迁出（data-toc-dd 守卫
               已把「点浮层不关」从 TopBar rootEl 归属解耦，见其 onDocClick）。 -->
          <div v-show="state.tocOpen" class="toc-dd" data-toc-dd>
            <div class="toc-head">本文目录</div>
            <div class="toc-list" data-toc-list>
              <button v-for="it in tocItems" :key="it.id" type="button"
                class="toc-item" :class="'lv' + it.level"
                :data-id="it.id" :title="it.text" @click="onTocClickItem(it)">
                {{ it.text }}
              </button>
              <div v-if="!tocItems.length" class="toc-empty">本文档没有标题</div>
            </div>
          </div>

          <!-- AI 面板（T7 双态，spec §4A）：桌面 chatwin 浮窗（默认）⇄ chat-slot 图钉右槽（state.chatPinned 单源，
               图钉钮在面板头部上抛 togglePin）；双态类仅 isDesktop 挂——移动 ≤1023px 既有 sheet 体系零改动。
               握把/气泡栈见下方 bubble-peek（入口从右缘 #ai-btn tab 升格为暗金半隐握把，spec §4A） -->
          <div id="ai-panel" class="bg-surface border-border flex flex-col"
            :class="{ open: state.aiOpen, chatwin: isDesktop && !state.chatPinned, 'chat-slot': isDesktop && state.chatPinned, 'ct-morph': state.aiMorph === 'forward', 'ct-out': state.aiMorph === 'reverse' }">
            <AIChatPanel v-show="state.aiOpen" ref="aiChatRef"
              :doc-path="state.currentPath || ''" :session-id="state.sessionId" :chat-pinned="state.chatPinned"
              :ask-id="ppAskCtx" :ask-label="ppAskLabel" :prefill-text="state.aiPrefillText" :prefill-seq="state.aiPrefillSeq"
              @tool-result="handleToolResult" @new-session="startNewSession"
              @switchSession="onSwitchSession" @sessionActive="onSessionActive" @runDone="onRunDone"
              @togglePin="toggleChatPin" @close="requestAIClose('user')" />
          </div>
        </div>

        <!-- 设置浮层（spec 2026-11-22 §6 modal 改版：backdrop + 居中对话框自持壳，
             fixed 顶层常驻，折叠态 visibility 归 CSS 壳家族；关闭统一经组件 dirty 守卫，
             app 只接 @close 落地清 state 与深链 hash；initialTab ← state.settingsTab（开层直落该段） -->
        <SettingsPage :initial-tab="state.settingsTab" @close="onSettingsClosed()" />
      </div>
    `,
    methods: {
      onEditorInput(text) {
        state.docContent = text
        state.dirty = true
      },
      acceptConflict() {
        const path = state.conflict.path
        state.conflict = null
        api.getDoc(path).then(text => {
          state.docContent = text
          state.dirty = false
        }).catch(() => { })
      }
    }
  })

  app.component('FileTree', FileTree)
  app.component('SearchPanel', SearchPanel)
  app.component('TrashPanel', TrashPanel)
  app.component('EditorPane', EditorPane)
  app.component('TopBar', TopBar)
  app.component('AIChatPanel', AIChatPanel)
  app.component('MobileSheet', MobileSheet)
  app.component('ConflictBanner', ConflictBanner)
  app.component('DocRelated', DocRelated)
  app.component('MonitorPage', MonitorPage)
  app.component('Home', Home)
  app.component('SettingsPage', SettingsPage)
  app.component('FabMenu', FabMenu)
  app.component('RightDock', RightDock)
  app.component('BubblePeek', BubblePeek)
  app.component('ProposalsPage', ProposalsPage)

  return app
}
