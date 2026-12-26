/* ProposalsPage 组件（提案独立页，spec 2026-11-25 §2/§3/§4）：
   队列（320 ⇄ 112 迷你卡）⇄ 详情两列工作台；本页无顶栏（用户拍板），
   动作区 = 屏底悬浮胶囊（全页唯一带影控件，z-44）。
   命名纪律（用户拍板）：用户可见文案统一「提案」。
   键盘全集只有 j/k（换卡，联动选择与深链）；浮层 Esc 归壳链（app escTarget）。
   裁决 = 即发即终（spec §4 无回退面）：采纳/驳回成功只出 toast，焦点顺移下张。
   IME 红线：textarea 零回车提交通路——唯一提交口 = 「确认驳回」钮；
   Esc 的 IME 让位由全局链 isComposing 守卫承重（app.js）。
   列表拉取 = api.getMemoryProposals()（plain fetch，!ok 即 throw——禁 ETag-null 封装）。 */
import { TYPE_ICONS, TYPE_ICON_DEFAULT, TYPE_ZH, TYPE_ZH_DEFAULT } from '../utils/typeIcons.js'
import { fmtRel, fmtMD, fmtHM } from '../utils/format.js'
import { showToast } from '../utils/toast.js'
import { renderMarkdown } from '../utils/markdown.js'
import { renderDiffHtml } from '../utils/diff.js'
import { useSkeletonGate } from '../utils/skel.js'

const { ref, reactive, computed, inject, onMounted, onBeforeUnmount, watch, nextTick } = Vue

/* 来源 chip hover → L1 预览浮卡延时（spec §5；触屏无 hover 自动跳过该层） */
const SOURCE_HOVER_MS = 150
/* 问管家模版句（spec §6 + 2026-11-26 用户拍板：按类型×状态分叉——待审态按类型定
   问句焦点，非待审态按状态定问句并注入类型中文名）。预填不自动发送——发送与否归用户。 */
const ASK_AWAITING = {
  errata: '帮我审这条勘误提案，先列疑点——矛盾双方引文与修订后全文相对现行文的改动是否成立、会否引入新矛盾：',
  summary: '帮我审这条摘要提案，先列疑点——对照来源核对忠实度、遗漏与断言越界：',
  entity_index: '帮我审这条词条提案，先列疑点——属性归属是否准确、与既有词条有无重复冲突：',
  relatedness: '帮我审这条关联提案，先列疑点——两篇的关联依据是否实质、是否牵强：',
  reminder: '帮我审这条提醒提案，先列疑点——事项是否仍成立、优先级是否合理：',
}
const ASK_BY_STATUS = {
  pending: '这条{t}提案还在排队处理，帮我说清它在做什么、落地前有什么风险点：',
  processing: '这条{t}提案正在处理中，帮我说清它在做什么、落地前有什么风险点：',
  adopted: '这条{t}提案已落地，帮我回看：执行结果与提案表述是否一致、有无副作用：',
  merged: '这条{t}提案已合并，帮我回看：合并后的内容是否无损、有无丢点：',
  rejected: '这条{t}提案已被驳回，帮我复盘：当初的否决理由是否仍然成立、值不值得重新提案：',
  expired: '这条{t}提案已过期，帮我评估：事项是否还有时效、需不需要重新挂起：',
  failed: '这条{t}提案处理失败了，帮我排查：失败原因是什么、能否安全重试：',
}
/* 兜底话术：类型/状态落在已知值域之外时的独立成句（不拼接生造句） */
const ASK_FALLBACK = '这条提案的情况比较特殊，帮我看看：它是什么、现在卡在哪一步、下一步怎么处理：'
function buildAskPrefill(type, status) {
  const t = TYPE_ZH[type] || TYPE_ZH_DEFAULT
  if (status === 'awaiting_review') return ASK_AWAITING[type] || ASK_FALLBACK
  return (ASK_BY_STATUS[status] || ASK_FALLBACK).replace('{t}', t)
}
/* 来源浮层拖拽宽度持久化键（localStorage，per-user 浏览器级） */
const SRC_W_KEY = 'mdvault.ppsrcw'

/* 状态色点（迷你卡/队列卡同谱）：黄铜=待审，淡黄铜=待落地(adopted)，
   灰=已落地/已驳回/已过期，红=失败，蓝=处理中(pending/processing) */
const DOT_CLASS = {
  awaiting_review: 'pp-dot-awaiting',
  adopted: 'pp-dot-adopted',
  failed: 'pp-dot-failed',
  pending: 'pp-dot-active',
  processing: 'pp-dot-active',
  merged: 'pp-dot-done',
  rejected: 'pp-dot-done',
  expired: 'pp-dot-done',
}
const STATUS_LABEL = {
  awaiting_review: '待审', adopted: '待落地', failed: '失败',
  pending: '处理中', processing: '处理中', merged: '已落地',
  rejected: '已驳回', expired: '已过期',
}
/* 状态 pill 色调（预览稿 .spill 家族；色谱同色点：待审=黄铜呼吸，
   待落地=黄铜静止，处理中=灰，失败/驳回=红点，已落地=绿点，已过期=灰） */
const SPILL_CLASS = {
  awaiting_review: 'pp-sp-awaiting',
  adopted: 'pp-sp-land',
  pending: 'pp-sp-pending',
  processing: 'pp-sp-pending',
  failed: 'pp-sp-fail',
  rejected: 'pp-sp-no',
  merged: 'pp-sp-ok',
}
/* 筛选浮层「状态」组候选（chip 值 = 状态键，展示 = 中文）；顺序即展示序 */
const FILTER_STATUSES = ['awaiting_review', 'pending', 'adopted', 'merged', 'rejected', 'failed', 'expired']

export const ProposalsPage = {
  name: 'ProposalsPage',
  emits: ['pick', 'open-doc', 'ask'],
  setup(props, { emit }) {
    const state = inject('state')
    const api = inject('api')

    const all = ref([])
    const loading = ref(true)
    const loadError = ref('')

    // 骨架屏阈值门（backlog #20）：首拉超 200ms 才显形卡片骨架（照 .pp-card 刻度）；
    // 门限窗内「正在载入…」文字兜底（同 DocRelated 连续性口径）。重拉（进页 watch）
    // 不置 loading → 旧队列保留不闪骨架，与搜索页「有旧结果压暗保留」同律。
    const skelOn = useSkeletonGate(loading)

    async function refresh() {
      try {
        const d = await api.getMemoryProposals()
        all.value = (d && d.proposals) || []
        loadError.value = ''
      } catch (e) {
        loadError.value = '提案队列没拉到，稍后再试'
      } finally {
        loading.value = false
      }
    }

    /* ── 筛选（纯前端，spec §5：队列量级小）：维内并集、维间交集 + 标题模糊 ── */
    const filters = reactive({ types: [], actors: [], statuses: [], q: '' })
    const optTypes = computed(() => [...new Set(all.value.map((p) => p.type))])
    const optActors = computed(() => [...new Set(all.value.map((p) => p.actor))])
    const optStatuses = computed(() => FILTER_STATUSES.filter((s) => all.value.some((p) => p.status === s)))
    function toggleFilter(dim, val) {
      const arr = filters[dim]
      const i = arr.indexOf(val)
      if (i >= 0) arr.splice(i, 1); else arr.push(val)
    }
    function resetFilters() { filters.types.splice(0); filters.actors.splice(0); filters.statuses.splice(0); filters.q = '' }
    const filterCount = computed(() => filters.types.length + filters.actors.length + filters.statuses.length + (filters.q.trim() ? 1 : 0))
    const shownCount = computed(() => items.value.length)

    // 服务端排序沿用（awaiting_review 首位、同龄降序）；筛选只动队列不动详情。
    const items = computed(() => {
      const q = filters.q.trim().toLowerCase()
      return all.value.filter((p) =>
        (!filters.types.length || filters.types.includes(p.type)) &&
        (!filters.actors.length || filters.actors.includes(p.actor)) &&
        (!filters.statuses.length || filters.statuses.includes(p.status)) &&
        (!q || String(p.short_title || '').toLowerCase().includes(q)))
    })

    const mini = computed(() => !!state.ppId)
    const selected = computed(() =>
      items.value.find((p) => p.id === state.ppId) || null)

    function select(p) {
      if (!p) return
      // 再点当前焦点迷你卡 = 滑回 320（toggle 语义，spec S2 笔记②）
      if (p.id === state.ppId) { emit('pick', null); return }
      emit('pick', p.id)             // 深链与旗标由 app 单点写（hash 纪律同 doc 面）
    }

    function step(dir) {
      const list = items.value
      if (!list.length) return
      const i = list.findIndex((p) => p.id === state.ppId)
      const next = list[Math.min(list.length - 1, Math.max(0, i < 0 ? 0 : i + dir))]
      if (next.id === state.ppId) {
        const el = document.querySelector('.pp-mt[data-id="' + next.id + '"], .pp-card[data-id="' + next.id + '"]')
        if (el) { el.focus({ preventScroll: true }); el.scrollIntoView({ block: 'nearest' }) }
        return
      }
      select(next)
      // 选中卡可见性：滚动就近，不劫持视口；焦点走 preventScroll 键盘铁律
      nextTick(() => {
        const el = document.querySelector('.pp-mt[data-id="' + next.id + '"], .pp-card[data-id="' + next.id + '"]')
        if (el) { el.focus({ preventScroll: true }); el.scrollIntoView({ block: 'nearest' }) }
      })
    }

    function onKey(e) {
      if (state.view !== 'proposals') return
      // 输入态 / 浮层态让位（IME 与浮层优先级红线；Esc 出栈归 app 壳链）
      const t = e.target
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return
      if (state.ppFilter || state.ppHelp || state.ppReject || state.ppSrcOverlay) return
      if (e.metaKey || e.ctrlKey || e.altKey) return
      if (e.key === 'j' || e.key === 'k') { step(e.key === 'j' ? 1 : -1); e.preventDefault() }
    }
    onMounted(() => { window.addEventListener('keydown', onKey); refresh() })
    onBeforeUnmount(() => { window.removeEventListener('keydown', onKey) })

    // 进页重拉（页面 v-show 常驻，离返不留陈旧队列）；进页同帧的 mini 翻转（深链/通知改道）
    // 属「首帧直落」不播让位动画——本帧压制旗标由 watch(mini) 消费，帧尾自动解除。
    watch(() => state.view, (v) => { if (v === 'proposals') { refresh(); ppNoAnimOnce() } })

    /* ── 详情面：getProposal 按需读；换卡即清轨迹（懒加载重取） ── */
    const detail = ref(null)
    async function loadDetail(id) {
      if (!id) return
      try {
        const rec = await api.getProposal(id)
        if (state.ppId === id) detail.value = rec      // 换卡竞速：过期响应丢
      } catch (e) {
        // 记录已不在（他人裁决/清理）——详情落空态，队列刷新自会摘卡
        if (state.ppId === id && state.view === 'proposals') refresh()
      }
    }
    /* ── 轨迹折叠段：点击开合（懒拉一次；收起不清已取数）。声明先于 ppId watch——
       后者 immediate 即触，引用后置声明的 ref 会撞 TDZ（Vue 吞错不上抛=静默残废家族） ── */
    const trail = ref([])
    const trailPrimed = ref(false)
    const trailLoading = ref(false)
    async function toggleTrail() {
      state.ppTrail = !state.ppTrail
      if (!state.ppTrail || trailPrimed.value || !state.ppId) return
      trailPrimed.value = true
      trailLoading.value = true
      try {
        const d = await api.getProposalTrail(state.ppId)
        trail.value = ((d && d.trail) || []).slice().reverse()   // 端点最新在前 → 展示时间正序
      } catch (e) {
        trailPrimed.value = false                                 // 失败允许再点开重试
      } finally {
        trailLoading.value = false
      }
    }
    /* ── 来源三层（spec §5）：source_state 直显 + L1 hover 卡 + L2 整文档列 + L3 ⌘click ──
       声明先于 ppId watch（TDZ 家族同律：watch 内要复位来源态）。 */
    const srcWide = ref(window.innerWidth >= 1280)          // ≥1280 in-flow 列；1024–1279 浮层
    const srcWideMq = window.matchMedia('(min-width: 1280px)')
    const activeSrcIdx = ref(-1)
    const srcList = computed(() => (detail.value && detail.value.source_state) || [])
    /* 断言列表等 payload 内来源打开时的合成来源条目（source_state 之外的 ref，换卡清零）。
       allSrc = 来源 chip 行（恒只渲染 srcList）与 L2 激活位（可含合成项）的共同寻址面。 */
    const srcExtras = ref([])
    const allSrc = computed(() => srcList.value.concat(srcExtras.value))
    const activeS = computed(() => allSrc.value[activeSrcIdx.value] || null)
    const docHtml = ref({})                                  // posix ref → 渲染 HTML（进页级缓存）
    const docErr = ref({})                                   // posix ref → 读取失败（不轮询，随换提案重开自然重试）
    const docsMtimes = ref(null)                             // posix ref → mtime（首 hover 懒拉一次）
    const srcW = ref(Math.min(Math.max(parseInt(localStorage.getItem(SRC_W_KEY) || '380', 10) || 380, 360),
      Math.floor(window.innerWidth * 0.56)))
    const l1 = reactive({ show: false, x: 0, y: 0, s: null })
    let l1ShowT = null
    let l1HideT = null
    function closeSrc() {
      state.ppSrcOverlay = false
      activeSrcIdx.value = -1
      l1.show = false
    }
    function srcLabel(s) {
      if (s.privacy) return '[隐私]'
      const segs = s.ref.split('/')
      return segs[segs.length - 1]
    }
    async function ensureDoc(ref_) {
      if (!ref_ || docHtml.value[ref_] !== undefined) return
      try {
        const text = await api.getDoc(ref_)                    // plain fetch（禁 ETag 封装）
        docHtml.value = { ...docHtml.value, [ref_]: renderMarkdown(text) }
      } catch (e) {
        docErr.value = { ...docErr.value, [ref_]: true }       // 拉取失败 = 失败卡（不轮询）
      }
    }
    async function ensureMtimes() {
      if (docsMtimes.value) return
      try {
        const d = await api.getDocsRaw()                       // 末次修改时间表（raw，无 304-null 陷阱）
        const map = {}
        for (const f of (d && d.files) || []) map[f.path] = f.mtime
        docsMtimes.value = map
      } catch (e) { docsMtimes.value = {} }
    }
    function onSrcClick(si, ev) {
      const s = allSrc.value[si]
      if (!s) return
      if (ev.metaKey || ev.ctrlKey) {                          // L3：已删与隐私无开全文通道
        if (s.exists && !s.privacy) emit('open-doc', s.ref)
        return
      }
      if (activeSrcIdx.value === si && state.ppSrcOverlay) { closeSrc(); return }
      activeSrcIdx.value = si
      state.ppSrcOverlay = true
      if (s.exists && !s.privacy) ensureDoc(s.ref)
    }
    function srcHover(si, ev) {
      const s = srcList.value[si]
      clearTimeout(l1HideT)
      clearTimeout(l1ShowT)
      l1ShowT = setTimeout(() => {
        const r = ev.currentTarget && ev.currentTarget.getBoundingClientRect()
        if (!r) return
        l1.s = s
        l1.show = true
        if (!s.privacy && s.exists) ensureMtimes()
        nextTick(() => {                                       // 出屏翻边：右溢翻左、上溢落下方
          const w = 300
          const est = l1EstHeight()
          let x = Math.min(Math.max(8, r.left), window.innerWidth - w - 8)
          let y = Math.max(8, r.top - est - 8)
          if (y <= 8) y = Math.min(window.innerHeight - est - 8, r.bottom + 8)
          l1.x = x; l1.y = y
        })
      }, SOURCE_HOVER_MS)
    }
    function l1EstHeight() { return l1.s && l1.s.privacy ? 54 : (l1.s && !l1.s.exists ? 64 : 132) }
    function srcHoverOut() {
      clearTimeout(l1ShowT)
      l1HideT = setTimeout(() => { l1.show = false }, 140)     // 指针移进浮卡本体不收起
    }
    function l1Keep() { clearTimeout(l1HideT) }
    function l1Leave() { l1.show = false }
    function srcFmtMtime(s) {
      const mt = docsMtimes.value && docsMtimes.value[s.ref]
      if (!mt) return ''
      const ms = mt * 1000
      return fmtRel(ms) || (fmtMD(ms) + ' ' + fmtHM(ms))
    }
    function srcExcerpt(s) {
      const h = docHtml.value[s.ref] || ''
      const txt = h.replace(/<[^>]+>/g, ' ').replace(/&[a-z#0-9]+;/g, ' ').replace(/\s+/g, ' ').trim()
      return txt.length > 96 ? txt.slice(0, 96) + '…' : txt
    }
    function srcTitle(s) {
      const h = docHtml.value[s.ref] || ''
      const m = h.match(/<h[123][^>]*>([\s\S]*?)<\/h[123]>/)
      if (m) return m[1].replace(/<[^>]+>/g, '').trim()
      const segs = s.ref.split('/')
      return segs[segs.length - 1].replace(/\.md$/, '')
    }
    // 浮层拖拽调宽（clamp 360px–56%，落 localStorage）
    function gripStart(ev) {
      ev.preventDefault()
      const move = (e) => {
        const w = Math.min(Math.max(360, window.innerWidth - e.clientX), Math.floor(window.innerWidth * 0.56))
        srcW.value = w
      }
      const up = () => {
        document.removeEventListener('pointermove', move)
        document.removeEventListener('pointerup', up)
        try { localStorage.setItem(SRC_W_KEY, String(srcW.value)) } catch (e) { /* 无痕=不持久 */ }
      }
      document.addEventListener('pointermove', move)
      document.addEventListener('pointerup', up)
    }
    // 浮形态外点守卫（组件自有浮层，各归各家先例）：豁免 = 列自身 + 全部 toggle 入口
    function onSrcDocClick(e) {
      if (!state.ppSrcOverlay || srcWide.value) return
      const t = e.target
      if (!t || !t.closest) return
      if (t.closest('.pp-src-col') || t.closest('[data-pp-src-toggle]')) return
      closeSrc()
    }
    function onSrcWideChange(e) {
      srcWide.value = e.matches
      if (e.matches) state.ppSrcOverlay = false   // 跨入 in-flow 档：浮形态退役
    }
    // 外点/Esc/AI 互斥收口都在 app 侧翻旗标——组件复位选中位，chip act 态不残留
    watch(() => state.ppSrcOverlay, (v) => { if (!v) { activeSrcIdx.value = -1; l1.show = false } })
    function askButler() {
      if (!detail.value || detail.value.id === undefined || detail.value.id === null) return
      emit('ask', { id: detail.value.id, prefill: buildAskPrefill(detail.value.type, detail.value.status) })
    }
    function backToList() { emit('pick', null) }

    /* ── 让位动效（pp-anim 设计 2026-11-27，用户批准 v2）：一次性宽切换 + 幽灵面 clip 擦除
       + 黄铜让位边。卡自身不滑——锚点在左侧缝（列边框/队头/卡左缘/首卡顶 Y 全程钉死），
       位移只归属让位边；卡若滑动=钉住的锚点在动，读作 bug（用户拍板 2026-11-27：
       两向错峰入场废除——展开零入场，收起整批同亮仅留 +8px 边揭示）。重排红线：容器宽度只在切换帧变一次；动画只动
       clip-path/transform/opacity（paint/合成器级），零新阴影。≤1023 堆栈 push 自理
       （transform），此机制只在桌面档播放。
       WAAPI 坑（预览页实测）：options 的 easing 作用于整体进度而非逐段——多关键帧的尾段
       淡出必须拆独立线性动画；旧轮异步清理认 RUN 令牌（防快连点误删新轮件）。 ── */
    const PP_D = {
      ease: 'cubic-bezier(.32,.72,0,1)',          // = 页面 --ease，一种方言
      wipeDur: 260, fadeAt: 0.69, edgeC: 260, edgeE: 240,
      miniDelay: 80, miniDur: 180,                // 迷你卡整批同亮（无错峰）
      detailDelay: 100, detailDur: 200,
      revealDur: 240,                             // 展开大卡零入场（clip 揭示即到位）
      ghostMini: 120, detailExit: 100, rmFade: 120,
    }
    const rmq = window.matchMedia('(prefers-reduced-motion: reduce)')
    const deskMq = window.matchMedia('(min-width: 1024px)')
    const ppCols = ref(null); const ppQueue = ref(null); const ppHead = ref(null)
    const ppBody = ref(null); const ppDetail = ref(null)
    let ppRun = 0, ppAnimSup = false
    let ppAnims = [], ppNodes = []
    function ppNoAnimOnce() { ppAnimSup = true; nextTick(() => { ppAnimSup = false }) }
    function ppCancel() {
      ppAnims.forEach((a) => { try { a.cancel() } catch (e) { /* 已结束 */ } })
      ppAnims = []
      ppNodes.forEach((n) => n.remove()); ppNodes = []
      if (ppQueue.value) ppQueue.value.classList.remove('pp-yield')
    }
    function ppAnim(el, frames, opt) {
      const a = el.animate(frames, { easing: PP_D.ease, fill: 'both', ...opt })
      ppAnims.push(a); return a
    }
    function ppFinish(run) {
      Promise.all(ppAnims.map((a) => a.finished.catch(() => {}))).then(() => {
        if (run !== ppRun) return
        ppCancel()
      })
    }
    /* 幽灵面 = 切换帧前的旧队列快照（绝对定位 out-of-flow，旧宽只排版一次）；摘 data-id
       防 step() 的 [data-id] 查询命中克隆（文档序本已居后，双保险）。
       注意：本函数族内禁写 `return {`——test_template_calls_are_returned 用最后一个
       `return {` 定位 setup 返回表，中途出现会截错表（本函数首版就踩过，勿回潮）。 */
    function ppGhost(oldW) {
      const q = ppQueue.value; const c = ppCols.value
      if (!q || !c) return null
      const g = q.cloneNode(true)
      g.removeAttribute('id')
      g.querySelectorAll('[id]').forEach((n) => n.removeAttribute('id'))
      g.querySelectorAll('[data-id]').forEach((n) => n.removeAttribute('data-id'))
      g.classList.add('pp-ghost')
      g.setAttribute('aria-hidden', 'true')
      g.style.width = oldW + 'px'
      const sB = q.querySelector('.pp-q-body'); const gB = g.querySelector('.pp-q-body')
      if (sB && gB) gB.scrollTop = sB.scrollTop
      c.appendChild(g); ppNodes.push(g)
      return g
    }
    function ppEdge(leftPx) {
      const e = document.createElement('div')
      e.className = 'pp-yield-edge'
      e.setAttribute('aria-hidden', 'true')
      e.style.left = leftPx + 'px'
      ppCols.value.appendChild(e); ppNodes.push(e)
      return e
    }
    /* 只在 mini 旗标真实翻转时播；watch 默认 pre flush：回调处 DOM 尚是旧面 → 先快照，
       nextTick 落定后再编排（中断=新一轮 ppPlay 同步 cancelRun，续体认令牌自弃）。 */
    async function ppPlay(dir) {
      ppCancel()
      const run = ++ppRun
      const oldW = ppQueue.value ? Math.round(ppQueue.value.getBoundingClientRect().width) : 0
      const ghost = ppGhost(oldW)
      if (!ghost) return
      await nextTick()
      if (run !== ppRun) return                       // 快连点竞速：旧续体落直，新轮已接管
      const d = PP_D
      const qEl = ppQueue.value; const det = ppDetail.value
      const body = ppBody.value
      const tw = qEl ? Math.max(8, Math.round(Math.abs(oldW - qEl.getBoundingClientRect().width))) : 0
      if (rmq.matches) {                              // reduce-motion：120ms 纯 opacity 交叉淡出
        ppAnim(ghost, [{ opacity: 1 }, { opacity: 0 }], { duration: d.rmFade, easing: 'linear' })
        if (body) ppAnim(body, [{ opacity: 0 }, { opacity: 1 }], { duration: d.rmFade, easing: 'linear' })
        if (det) ppAnim(det, dir === 'c'
          ? [{ opacity: 0 }, { opacity: 1 }] : [{ opacity: 1 }, { opacity: 0 }],
          { duration: d.rmFade, easing: 'linear' })
        ppFinish(run); return
      }
      if (qEl) qEl.classList.add('pp-yield')          // 擦除进行中：终点边框隐身（边=让位边）
      if (dir === 'c') {
        ppAnim(ghost,                               // 幽灵 clip 擦除（单段+页面缓动=整程减速）
          [{ clipPath: 'inset(0 0 0 0)' }, { clipPath: 'inset(0 ' + tw + 'px 0 0)' }], { duration: d.wipeDur })
        ppAnim(ghost, [{ opacity: 1, offset: d.fadeAt }, { opacity: 0 }],   // 尾段淡出：独立线性
          { duration: d.wipeDur, easing: 'linear' })
        const edge = ppEdge(oldW - 1)
        ppAnim(edge, [{ transform: 'translateX(0)' }, { transform: 'translateX(-' + tw + 'px)' }], { duration: d.edgeC })
        ppAnim(edge, [{ opacity: 0 }, { opacity: 1, offset: 0.1 }, { opacity: 1, offset: 0.8 }, { opacity: 0 }],
          { duration: d.edgeC, easing: 'linear' })
        if (body) Array.prototype.forEach.call(body.querySelectorAll('.pp-mt'), (el) =>   // 迷你卡整批同亮，仅 +8px 让位边揭示（无错峰）
          ppAnim(el, [{ opacity: 0, transform: 'translateX(8px)' }, { opacity: 1, transform: 'translateX(0)' }],
            { duration: d.miniDur, delay: d.miniDelay }))
        if (det) ppAnim(det,                                            // 详情接位（决策点 A）：上移 6px + 淡入
          [{ opacity: 0, transform: 'translateY(6px)' }, { opacity: 1, transform: 'translateY(0)' }],
          { duration: d.detailDur, delay: d.detailDelay })
      } else {
        ppAnim(ghost,                                           // 迷你幽灵左扫退场
          [{ opacity: 1, transform: 'translateX(0)' }, { opacity: 0, transform: 'translateX(-4px)' }], { duration: d.ghostMini })
        if (det) {                                                  // 详情先退；自身终帧即复现空态（不拖到全场结束）
          const a = ppAnim(det, [{ opacity: 1 }, { opacity: 0 }], { duration: d.detailExit, easing: 'linear' })
          a.finished.then(() => { if (run === ppRun) a.cancel() }).catch(() => {})
        }
        ;[ppHead.value, body].forEach((el) =>                       // 大面容器 clip 自左向右揭示（子文本按 320 一次排版）
          el && ppAnim(el, [{ clipPath: 'inset(0 ' + tw + 'px 0 0)' }, { clipPath: 'inset(0 0 0 0)' }], { duration: d.revealDur }))
        const edge = ppEdge(oldW - 1)
        ppAnim(edge, [{ transform: 'translateX(0)' }, { transform: 'translateX(' + tw + 'px)' }], { duration: d.edgeE })
        ppAnim(edge, [{ opacity: 0 }, { opacity: 1, offset: 0.1 }, { opacity: 1, offset: 0.8 }, { opacity: 0 }],
          { duration: d.edgeE, easing: 'linear' })
        // 展开大卡零入场：卡贴左缘锚点，clip 揭示到即到位（无 opacity 错峰——用户拍板 2026-11-27）
      }
      ppFinish(run)
    }
    watch(mini, (m) => {
      if (ppAnimSup) return                            // 深链/进页同帧翻转 = 首帧直落
      if (!deskMq.matches) return                      // ≤1023 走堆栈 transform push，无让位件
      ppPlay(m ? 'c' : 'e')
    })
    onBeforeUnmount(ppCancel)                          // 卸载清场：WAAPI 动画 + 幽灵/边节点
    const activeDocHtml = computed(() => (activeS.value && docHtml.value[activeS.value.ref]) || '')
    onMounted(() => {
      srcWideMq.addEventListener('change', onSrcWideChange)
      document.addEventListener('click', onSrcDocClick)
    })
    onBeforeUnmount(() => {
      srcWideMq.removeEventListener('change', onSrcWideChange)
      document.removeEventListener('click', onSrcDocClick)
      clearTimeout(l1ShowT); clearTimeout(l1HideT)
    })
    watch(() => state.ppId, async (id) => {
      detail.value = null
      state.ppTrail = false
      trail.value = []
      trailPrimed.value = false
      srcExtras.value = []
      closeSrc()
      loadDetail(id)
    }, { immediate: true })

    const justText = computed(() => (detail.value && (detail.value.justification || '')).trim())
    const payloadText = computed(() => {
      const p = detail.value && detail.value.payload
      if (!p || (typeof p === 'object' && !Object.keys(p).length)) return ''
      let s
      try { s = typeof p === 'string' ? p : JSON.stringify(p, null, 2) } catch (e) { s = String(p) }
      return s.length > 6000 ? s.slice(0, 6000) + '\n…（截断）' : s
    })

    /* ── 详情分型渲染（spec 2026-11-26 §3.6，D7：仅详情抽屉；列表卡/轨迹/动作钮不动）──
       纯 computed + 模板（零新端点）；payload 非 dict / 缺字段逐层容错——缺哪层少显示
       哪层，任何一层缺失不得抛。未知/退役类型（存量行）与非对象/空 payload 落裸 JSON
       兜底（payloadText 旧路径 = 读面容错冻结约束在 UI 的对应物）。 */
    const PAYLOAD_TEMPLATED = ['entity_index', 'relatedness', 'summary', 'errata', 'reminder']
    const ERRATA_LETTERS = 'ABCDEFGH'
    function isPlainObj(v) { return !!v && typeof v === 'object' && !Array.isArray(v) }
    function viewText(v) {                       // 标量直显；对象/数组 JSON 紧凑形；null/undefined = 空串
      if (v === null || v === undefined) return ''
      const t = typeof v
      if (t === 'string') return v
      if (t === 'number' || t === 'boolean') return String(v)
      try { return JSON.stringify(v) } catch (e) { return String(v) }
    }
    function refBase(r) {                        // 断言 ref 的 chip 短名（与 srcLabel 同口径的尾段）
      const segs = String(r || '').split('/')
      return segs[segs.length - 1] || String(r || '')
    }
    const payloadObj = computed(() => {
      const p = detail.value && detail.value.payload
      return isPlainObj(p) && Object.keys(p).length ? p : null
    })
    const renderKind = computed(() => {
      const d = detail.value
      if (!d || !payloadObj.value) return 'raw'
      return PAYLOAD_TEMPLATED.indexOf(d.type) >= 0 ? d.type : 'raw'
    })
    /* entity_index：属性表（field/value 行）+ source 行（source_state 三态掩码口径，
       禁读响应里的 source_refs 原样键——掩码是展示层纪律） */
    const entView = computed(() => {
      if (renderKind.value !== 'entity_index') return null
      const p = payloadObj.value || {}
      const attrs = isPlainObj(p.attrs)
        ? Object.keys(p.attrs).map((k) => ({ k, v: viewText(p.attrs[k]) }))
        : []
      return { entity: viewText(p.entity), attrs }
    })
    /* relatedness：source_refs[0] → payload.target 双路径（三态标识复用来源 chip 语言；
       target 无 source_state 佐证 → 恒中性态，不做存在性臆断） */
    const edgeView = computed(() => {
      if (renderKind.value !== 'relatedness') return null
      const p = payloadObj.value || {}
      const s0 = srcList.value[0] || null
      return {
        source: s0 ? {
          ref: s0.ref, label: srcLabel(s0),
          del: !s0.exists && !s0.privacy, priv: !!s0.privacy, drift: !!s0.drift,
        } : null,
        target: viewText(p.target),
      }
    })
    /* summary：form 徽标（cache/report）+ body 文本块；report 追加断言列表——每条断言
       的 refs 逐条可点（来源列同通道：ref 已在 source_state 用现有态，否则合成项开列） */
    const sumView = computed(() => {
      if (renderKind.value !== 'summary') return null
      const p = payloadObj.value || {}
      const form = p.form === 'cache' || p.form === 'report' ? p.form : ''
      const assertions = Array.isArray(p.assertions)
        ? p.assertions
          .map((a) => ({
            text: isPlainObj(a) ? viewText(a.text) : viewText(a),
            refs: (isPlainObj(a) && Array.isArray(a.refs) ? a.refs : [])
              .map((r) => viewText(r)).filter(Boolean),
          }))
          .filter((a) => a.text || a.refs.length)
        : []
      return { form, body: viewText(p.body), assertions }
    })
    function openAssertRef(refStr, ev) {
      if (!refStr) return
      const idx = allSrc.value.findIndex((s) => s && s.ref === refStr)
      if (idx >= 0) { onSrcClick(idx, ev); return }
      srcExtras.value = srcExtras.value.concat([{ ref: refStr, exists: true, privacy: false, drift: false }])
      onSrcClick(allSrc.value.length - 1, ev)
    }
    /* heading 归一——同款后端 norm_heading_text（errata_span.py，机械精确比对，
       不模糊）：heading 形态剥前缀（/^#{1,6}\s+/ 取文本）→ 取 " > " 最深段 →
       去首尾空白。纯 JS（trim/lastIndexOf/slice——禁 Python 串 API）。 */
    function normHeadingText(raw) {
      let text = String(raw == null ? '' : raw).trim()
      const m = /^#{1,6}\s+(.+)$/.exec(text)
      if (m) text = m[1].trim()
      const i = text.lastIndexOf(' > ')
      return (i >= 0 ? text.slice(i + 3) : text).trim()
    }
    /* 剥首标题行——判据与后端 revised_carries_heading（errata_span.py）同款：
       仅当 ① 首行是 ATX 标题 且 ② 首行标题文本归一后等于 payload.section 归一
       才剥。ac55ca4 双形态契约下 section_revised 设计常态 = 节正文（首行可为
       子标题 ### x 或任意正文）——无条件剥首行会过剥，审核人看不到将落地的
       首行。现行文首行恒为节标题行（section_text 抽取契约、归一后必等于
       section）→ 同判据照剥、行为不变；归一不等不剥（宁可不剥不可错剥）。
       section 空/缺 → 无判据不剥。### 及更深正文子标题在首行之后天然保留
       （只看首行，其余行原样不动）。 */
    function stripHeadingLine(text, section) {
      const nl = text.indexOf('\n')
      const first = nl < 0 ? text : text.slice(0, nl)
      if (!/^#{1,6}\s+/.test(first)) return text                    // ④ 非标题首行 → no-op
      const sec = String(section == null ? '' : section).trim()
      if (!sec) return text                                          // section 空/缺 → 无判据
      if (normHeadingText(first) !== normHeadingText(sec)) return text  // ①③ 归一不等 → 不剥
      return nl < 0 ? '' : text.slice(nl + 1)
    }
    /* errata：定位（目标文档 target → 节 section）→ 修订对比（现行文 section_current /
       修订后全文 section_revised，ac55ca4 契约 = 节正文、设计常态不含标题行；两侧经
       stripHeadingLine——判据同后端 revised_carries_heading——剥去与「目标节」重复的
       首标题行）→ 矛盾 → 摘录（字母位 A/B… + 路径 + 引文 + label）→ 理由。
       剥后正文两出口（用户拍板 2026-12-26 合并为「修订对比」块）：
       ① diffHtml = unified diff（diff.js 行级 LCS + 变更行词级高亮，铜印校对配色；
          默认视图，源文本 = 执行器将逐字落地）；
       ② section_current_html / section_revised_html = renderMarkdown 渲染值
          （marked + DOMPurify 净化 + pp-md 样式；toggle 切回视图，保散文/表格质量）。
       任一侧缺 → diffHtml=''（toggle 隐、落回渲染视图）；剥后空（仅标题行）→ 空节占位；
       其余块保持纯文本直出 */
    const errataView = computed(() => {
      if (renderKind.value !== 'errata') return null
      const p = payloadObj.value || {}
      const excerpts = Array.isArray(p.excerpts)
        ? p.excerpts.filter(isPlainObj)
          .map((e, i) => ({
            letter: ERRATA_LETTERS[i] || String(i + 1),
            path: viewText(e.path), quote: viewText(e.quote), label: viewText(e.label),
          }))
          .filter((e) => e.path || e.quote)
        : []
      const sec = viewText(p.section)
      const cur = viewText(p.section_current)
      const rev = viewText(p.section_revised)
      const curBody = stripHeadingLine(cur, sec)
      const revBody = stripHeadingLine(rev, sec)
      return {
        target: viewText(p.target),
        section: viewText(p.section),
        section_current: cur,
        section_current_html: curBody ? renderMarkdown(curBody) : '',
        section_revised: rev,
        section_revised_html: revBody ? renderMarkdown(revBody) : '',
        /* 修订对比（默认视图）：双侧剥标题正文 → unified diff HTML；任一侧缺 → ''
           （模板落回渲染视图 + 三态占位，toggle 同隐）。 */
        diffHtml: (cur && rev) ? renderDiffHtml(curBody, revBody) : '',
        contradiction: viewText(p.contradiction),
        excerpts,
        rationale: viewText(p.rationale),
      }
    })
    const reminderBody = computed(() =>
      (renderKind.value === 'reminder' ? viewText((payloadObj.value || {}).body) : ''))

    /* 修订对比视图模式（用户拍板 2026-12-26）：'diff' unified diff（默认，源文本 =
       执行器将逐字落地）⇄ 'render' 两块渲染（散文/表格质量阅读）。观看偏好跨提案
       切换驻留（换卡不重置）；diffHtml 缺时 toggle 隐、模板落回渲染视图。 */
    const cmpMode = ref('diff')

    /* ── 裁决（即发即终，spec §4：无回退面；焦点停在当前提案——用户拍板 2026-11-27：
       adopt/reject 后停留当前详情页，只刷新详情；「焦点顺移下张」旧行为废除，
       它在「当前筛选不含新状态」时会把焦点甩到列表第一条） ── */
    const busy = ref(false)
    async function adopt() {
      const id = state.ppId
      if (!id || busy.value) return
      busy.value = true
      try {
        await api.adoptProposal(id)
        showToast('已采纳 · 执行器即将处理', 'success')
        await refresh()
        if (state.ppId === id) loadDetail(id)   // 焦点未移也要刷新详情（胶囊按钮随状态收口）
      } catch (e) {
        showToast('采纳没成功，请再试一次')
      } finally {
        busy.value = false
      }
    }

    /* 驳回：唯一提交通路 = 「确认驳回」钮（IME 红线：textarea 不挂任何回车语义） */
    const rsnTa = ref(null)
    const rejectReason = ref('')
    watch(() => state.ppReject, (id) => {
      if (id) nextTick(() => { if (rsnTa.value) rsnTa.value.focus({ preventScroll: true }) })
      else rejectReason.value = ''
    })
    function openReject() { if (state.ppId && !busy.value) state.ppReject = state.ppId }
    function cancelReject() { state.ppReject = null }
    async function confirmReject() {
      const id = state.ppReject
      const reason = rejectReason.value.trim()
      if (!id || !reason || busy.value) return
      busy.value = true
      try {
        await api.rejectProposal(id, reason)
        state.ppReject = null
        showToast('已驳回 · 理由已入轨迹', 'success')
        await refresh()
        if (state.ppId === id) loadDetail(id)   // 同 adopt：焦点未移也要刷新详情
      } catch (e) {
        showToast('驳回没成功，请再试一次')
      } finally {
        busy.value = false
      }
    }

    const relTime = (p) => fmtRel(p.created_ts) || (fmtMD(p.created_ts) + ' ' + fmtHM(p.created_ts))
    const iconOf = (p) => TYPE_ICONS[p.type] || TYPE_ICON_DEFAULT
    const zhOf = (p) => TYPE_ZH[p.type] || TYPE_ZH_DEFAULT
    const dotOf = (p) => DOT_CLASS[p.status] || 'pp-dot-done'
    const spillOf = (p) => SPILL_CLASS[p.status] || ''
    const detailTime = computed(() => {
      const d = detail.value
      if (!d) return ''
      const raw = d.created_ts ?? d.created
      if (raw === null || raw === undefined || raw === '') return ''
      const n = Number(raw)
      if (Number.isFinite(n) && n > 0) {   // epoch（秒或毫秒）
        const ms = n * (n < 1e12 ? 1000 : 1)
        return fmtRel(ms) || (fmtMD(ms) + ' ' + fmtHM(ms))
      }
      return String(raw)                    // 详情端 created = 纯日期串——直显
    })
    const trailTime = (r) => (r.ts ? fmtRel(r.ts * 1000) || (fmtMD(r.ts * 1000) + ' ' + fmtHM(r.ts * 1000)) : '')
    const detailTitle = computed(() => (detail.value && detail.value.short_title) || (selected.value && selected.value.short_title) || '')

    return {
      state, all, items, selected, mini, select, refresh, loading, skelOn, loadError,
      ppCols, ppQueue, ppHead, ppBody, ppDetail,   // 让位动效/队头热区寻址用模板 ref
      relTime, iconOf, zhOf, dotOf, spillOf, STATUS_LABEL, TYPE_ICON_DEFAULT,
      filters, optTypes, optActors, optStatuses, toggleFilter, resetFilters, filterCount, shownCount,
      zhStatus: (s) => STATUS_LABEL[s] || s,
      detail, detailTitle, detailTime, justText, payloadText,
      renderKind, entView, edgeView, sumView, errataView, cmpMode, reminderBody, refBase, openAssertRef,
      trail, trailLoading, toggleTrail, trailTime,
      busy, adopt, openReject, cancelReject, confirmReject, rsnTa, rejectReason,
      srcList, activeS, activeSrcIdx, srcWide, srcW, l1, activeDocHtml, docErr,
      onSrcClick, srcHover, srcHoverOut, l1Keep, l1Leave,
      srcLabel, srcFmtMtime, srcExcerpt, srcTitle, closeSrc, gripStart,
      askButler, backToList,
    }
  },
  template: `
  <div class="pp-cols" :class="{ open: !!state.ppId }" ref="ppCols">
    <aside class="pp-queue" :class="{ mini }" ref="ppQueue">
      <!-- 同语队头（让位设计 2026-11-27）：行恒渲染保两态等高（首卡顶零偏移）；钮区 !mini 才现，
           mini 态整行 = 回列表热区（» 钮 .stop 防双触发；backToList 走 pick 空值单写面，旗标归 app） -->
      <div class="pp-q-head" ref="ppHead" @click="mini && backToList()">
        <span class="pp-q-title">提案 <span class="pp-q-n" v-if="!loading && !loadError">{{ items.length }}</span></span>
        <span class="pp-q-acts" v-if="!mini">
          <button type="button" class="ibtn" data-pp-toggle title="筛选"
            :class="{ 'pp-on': state.ppFilter }" @click="state.ppHelp = false; state.ppFilter = !state.ppFilter"
            aria-label="筛选提案"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16l-6 7v6l-4-2v-4Z"/></svg></button>
          <button type="button" class="ibtn" data-pp-toggle title="键位与操作说明"
            :class="{ 'pp-on': state.ppHelp }" @click="state.ppFilter = false; state.ppHelp = !state.ppHelp"
            aria-label="键位与操作说明"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6.2 6.2a1.9 1.9 0 1 1 2.9 1.6c-.7.5-1.1.9-1.1 1.7v.3"/><circle cx="8" cy="12.6" r=".7" fill="currentColor" stroke="none"/></svg></button>
        </span>
        <button v-else type="button" class="ibtn pp-q-exp" aria-label="展开返回列表" title="展开返回列表"
          @click.stop="backToList"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M7.5 4 11 8l-3.5 4M3.5 4 7 8l-3.5 4"/></svg></button>
      </div>

      <!-- 筛选浮层（z-50 下拉带；零影：边界即分层，全页唯一带影控件是胶囊） -->
      <div class="pp-fpop" v-if="state.ppFilter && !mini" role="dialog" aria-label="筛选提案">
        <div class="pp-fg" v-if="optTypes.length">
          <div class="pp-fg-t">类型</div>
          <div class="pp-fg-c">
            <button type="button" v-for="t in optTypes" :key="t" class="pp-fchip"
              :class="{ on: filters.types.includes(t) }" @click="toggleFilter('types', t)">{{ zhOf({ type: t }) }}</button>
          </div>
        </div>
        <div class="pp-fg" v-if="optActors.length">
          <div class="pp-fg-t">发起人</div>
          <div class="pp-fg-c">
            <button type="button" v-for="a in optActors" :key="a" class="pp-fchip"
              :class="{ on: filters.actors.includes(a) }" @click="toggleFilter('actors', a)">{{ a }}</button>
          </div>
        </div>
        <div class="pp-fg" v-if="optStatuses.length">
          <div class="pp-fg-t">状态</div>
          <div class="pp-fg-c">
            <button type="button" v-for="s in optStatuses" :key="s" class="pp-fchip"
              :class="{ on: filters.statuses.includes(s) }" @click="toggleFilter('statuses', s)">{{ zhStatus(s) }}</button>
          </div>
        </div>
        <div class="pp-fg">
          <div class="pp-fg-t">标题</div>
          <input class="pp-finput" type="text" v-model="filters.q" placeholder="搜标题…" aria-label="按标题模糊筛选">
        </div>
        <div class="pp-ffoot">
          <span class="pp-fcnt">{{ filterCount }} 条件 · 显示 {{ shownCount }}/{{ all.length }}</span>
          <button type="button" class="pp-freset" @click="resetFilters">重置</button>
          <button type="button" class="pp-fdone" @click="state.ppFilter = false">完成</button>
        </div>
      </div>

      <!-- 帮助浮层（键位如实：只有 j/k + Esc） -->
      <div class="pp-hpop" v-if="state.ppHelp && !mini" role="dialog" aria-label="键位与操作说明">
        <div class="pp-hrow"><span class="pp-hk">j / k</span><span>队列换卡（详情与地址联动）</span></div>
        <div class="pp-hrow"><span class="pp-hk">Esc</span><span>关闭最上层浮层</span></div>
        <div class="pp-hnote">点卡看详情；屏底胶囊采纳或驳回。再点当前迷你卡可滑回列表。</div>
      </div>

      <div class="pp-q-body" ref="ppBody" :aria-busy="loading">
        <!-- 骨架屏（backlog #20）：首拉超 200ms 才显形——卡照 .pp-card 刻度（meta 行 + 标题两行，
             状态 pill 黄铜淡染 = 全骨架唯一 brass 点缀之一）；门限窗内「正在载入…」文字兜底
             （role=status 读屏播报不断） -->
        <div v-if="skelOn" class="pp-skel" aria-hidden="true">
          <div class="pp-skel-card">
            <div class="pp-skel-meta">
              <span class="sk-bar sk-thin" style="width:34px; border-radius:999px"></span>
              <span class="sk-bar sk-faint sk-thin" style="width:44px"></span>
              <span class="sk-bar sk-brass sk-thin" style="width:26px; border-radius:999px"></span>
              <span class="sk-bar sk-faint sk-thin pp-skel-tm" style="width:30px"></span>
            </div>
            <span class="sk-bar pp-skel-t1" style="width:86%"></span>
            <span class="sk-bar pp-skel-t2" style="width:52%"></span>
          </div>
          <div class="pp-skel-card">
            <div class="pp-skel-meta">
              <span class="sk-bar sk-thin" style="width:34px; border-radius:999px"></span>
              <span class="sk-bar sk-faint sk-thin" style="width:38px"></span>
              <span class="sk-bar sk-brass sk-thin" style="width:26px; border-radius:999px"></span>
              <span class="sk-bar sk-faint sk-thin pp-skel-tm" style="width:30px"></span>
            </div>
            <span class="sk-bar pp-skel-t1" style="width:72%"></span>
            <span class="sk-bar pp-skel-t2" style="width:44%"></span>
          </div>
          <div class="pp-skel-card">
            <div class="pp-skel-meta">
              <span class="sk-bar sk-thin" style="width:34px; border-radius:999px"></span>
              <span class="sk-bar sk-faint sk-thin" style="width:48px"></span>
              <span class="sk-bar sk-brass sk-thin" style="width:26px; border-radius:999px"></span>
              <span class="sk-bar sk-faint sk-thin pp-skel-tm" style="width:30px"></span>
            </div>
            <span class="sk-bar pp-skel-t1" style="width:80%"></span>
            <span class="sk-bar pp-skel-t2" style="width:50%"></span>
          </div>
        </div>
        <p v-else-if="loading" class="pp-quiet" role="status">正在载入…</p>
        <p v-else-if="loadError" class="pp-quiet pp-err" role="alert">{{ loadError }}</p>
        <p v-else-if="!items.length" class="pp-quiet">暂无提案</p>
        <button v-if="!mini" v-for="p in items" :key="p.id" type="button"
          class="pp-card" :class="{ sel: p.id === state.ppId }"
          :data-id="p.id" :title="p.short_title + ' · ' + p.actor"
          @click="select(p)">
          <span class="pp-fmeta">
            <span class="pp-tchip"><span v-html="iconOf(p)"></span>{{ zhOf(p) }}</span>
            <span class="pp-actor">{{ p.actor }}</span>
            <span class="pp-spill" :class="spillOf(p)">{{ STATUS_LABEL[p.status] || p.status }}</span>
            <span class="pp-time">{{ relTime(p) }}</span>
          </span>
          <span class="pp-card-title">{{ p.short_title }}</span>
        </button>
        <!-- 迷你卡（详情开态）：图标 + 状态点 + 短标题单行 + 时间小字；hover title 全名 -->
        <button v-if="mini" v-for="p in items" :key="p.id" type="button"
          class="pp-mt" :class="{ on: p.id === state.ppId }"
          :data-id="p.id"
          :title="p.short_title + ' · ' + zhOf(p) + ' · ' + p.actor + ' · ' + (STATUS_LABEL[p.status] || p.status)"
          @click="select(p)">
          <span class="pp-mtop"><span class="pp-mic" v-html="iconOf(p)"></span><span class="pp-mdot" :class="dotOf(p)"></span></span>
          <span class="pp-mttl">{{ p.short_title }}</span>
          <span class="pp-mtime">{{ relTime(p) }}</span>
        </button>
      </div>
      <div class="pp-khint"><b>j/k</b> 换卡 · <b>Esc</b> 关浮层</div>
    </aside>

    <section class="pp-detail" ref="ppDetail">
      <p v-if="!state.ppId" class="pp-empty">从左侧挑一条提案，详情在这里展开</p>
      <template v-else>
        <!-- 移动堆栈返回钮（≤1023 显形，S8）：复位 = 清选中（app 侧同步 hash） -->
        <button type="button" class="pp-back" @click="backToList"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 6l-6 6 6 6"/></svg>提案列表</button>
        <div class="pp-scroll">
          <div class="pp-dwrap" v-if="detail">
            <h1 class="pp-dtitle">{{ detailTitle }}</h1>
            <div class="pp-dmeta">
              <span class="pp-did" v-if="detail.id">#{{ detail.id }}</span>
              <span>类型 · {{ zhOf(detail) }}</span>
              <span>发起人 · {{ detail.actor }}</span>
              <span v-if="detailTime">发起 · {{ detailTime }}</span>
            </div>
            <div class="pp-sec-h">说明</div>
            <p class="pp-para" v-if="justText">{{ justText }}</p>
            <p class="pp-para pp-dim" v-else>（这条提案没有附说明）</p>
            <!-- 分型载荷（spec 2026-11-26 §3.6）：五型模板；未知/退役类型与非对象 payload 落裸 JSON 兜底 -->
            <template v-if="renderKind === 'entity_index'">
              <div class="pp-sec-h">词条属性</div>
              <p class="pp-ent-name" v-if="entView.entity">{{ entView.entity }}</p>
              <div class="pp-attrs" v-if="entView.attrs.length">
                <div class="pp-attr" v-for="a in entView.attrs" :key="a.k"><span class="pp-ak">{{ a.k }}</span><span class="pp-av">{{ a.v }}</span></div>
              </div>
              <p class="pp-para pp-dim" v-else>（没有结构化属性条目）</p>
              <div class="pp-srcline" v-if="srcList.length">
                <span v-for="(s, si) in srcList" :key="si">source · {{ srcLabel(s) }}</span>
              </div>
            </template>
            <template v-else-if="renderKind === 'relatedness'">
              <div class="pp-sec-h">关联边</div>
              <div class="pp-edge">
                <span v-if="edgeView.source" class="pp-ref" :class="{ del: edgeView.source.del, priv: edgeView.source.priv }"
                  :title="edgeView.source.ref || '来源位于隐私区'">{{ edgeView.source.label }}<template v-if="edgeView.source.drift"> ⚠ 提案后源已改</template><span v-if="edgeView.source.del" class="pp-src-del">已删</span></span>
                <span v-else class="pp-ref priv">（没有来源）</span>
                <span class="pp-edge-arrow">↔</span>
                <span class="pp-ref" v-if="edgeView.target" :title="edgeView.target">{{ edgeView.target }}</span>
                <span class="pp-ref priv" v-else>（缺目标路径）</span>
              </div>
              <p class="pp-para pp-dim">边不分向（来源 = 观察自的笔记）。落地形态 = 关联台账一条边，不写文件。</p>
            </template>
            <template v-else-if="renderKind === 'summary'">
              <div class="pp-sec-h">摘要正文
                <span class="pp-form" v-if="sumView.form"
                  :class="sumView.form === 'report' ? 'pp-form-report' : 'pp-form-cache'"
                  :title="sumView.form === 'report' ? '报告形态：独立报告文件，逐条断言带来源' : '缓存形态：来源文档的可再生摘要槽位'">{{ sumView.form === 'report' ? '报告' : '缓存' }}</span>
              </div>
              <p class="pp-para" v-if="sumView.body">{{ sumView.body }}</p>
              <p class="pp-para pp-dim" v-else>（正文缺失）</p>
              <template v-if="sumView.assertions.length">
                <div class="pp-block-t">断言与依据</div>
                <div class="pp-assert">
                  <div class="pp-asrt" v-for="(a, ai) in sumView.assertions" :key="ai">
                    <p class="pp-asrt-x" v-if="a.text">{{ a.text }}</p>
                    <div class="pp-asrt-refs" v-if="a.refs.length">
                      <button type="button" class="pp-src pp-asrt-ref" v-for="(r, ri) in a.refs" :key="ri"
                        data-pp-src-toggle :title="r" :aria-label="'在来源列打开 ' + r"
                        @click="openAssertRef(r, $event)">{{ refBase(r) }}</button>
                    </div>
                    <span class="pp-asrt-noref" v-else>该条无来源</span>
                  </div>
                </div>
              </template>
            </template>
            <template v-else-if="renderKind === 'errata'">
              <div class="pp-sec-h">勘误卡</div>
              <div class="pp-block-t">目标文档</div>
              <p class="pp-para" v-if="errataView.target">{{ errataView.target }}</p>
              <p class="pp-para pp-dim" v-else>（缺目标文档）</p>
              <div class="pp-block-t">目标节</div>
              <p class="pp-para" v-if="errataView.section">{{ errataView.section }}</p>
              <p class="pp-para pp-dim" v-else>（缺节标识）</p>
              <!-- 修订对比（用户拍板 2026-12-26）：现行文/修订后全文两块合并。默认 unified diff
                   （diff.js 行级 LCS + 词级高亮，铜印校对配色；源文本 = 执行器将逐字落地），
                   角上 toggle 切回两块渲染（保散文/表格质量阅读）。对比对象 = curBody/revBody
                   （剥标题正文——诚实的「将落地」视图）。任一侧缺 → diffHtml='' → toggle 隐、
                   落回渲染视图（三态占位随渲染视图原样保留）。 -->
              <div class="pp-cmp-head">
                <span class="pp-block-t">修订对比</span>
                <span class="pp-cmp-toggle" v-if="errataView.diffHtml" role="group" aria-label="对比视图切换">
                  <button type="button" :class="{ on: cmpMode === 'diff' }"
                    :aria-pressed="cmpMode === 'diff' ? 'true' : 'false'" @click="cmpMode = 'diff'">diff</button>
                  <button type="button" :class="{ on: cmpMode === 'render' }"
                    :aria-pressed="cmpMode === 'render' ? 'true' : 'false'" @click="cmpMode = 'render'">渲染</button>
                </span>
              </div>
              <div class="pp-diff" v-if="cmpMode === 'diff' && errataView.diffHtml" v-html="errataView.diffHtml"></div>
              <template v-else>
                <div class="pp-cmp-sub">现行文</div>
                <div class="pp-md" v-if="errataView.section_current_html" v-html="errataView.section_current_html"></div>
                <p class="pp-para pp-dim" v-else-if="errataView.section_current">（空节：仅标题行）</p>
                <p class="pp-para pp-dim" v-else>（缺现行文）</p>
                <div class="pp-cmp-sub">修订后全文</div>
                <div class="pp-md" v-if="errataView.section_revised_html" v-html="errataView.section_revised_html"></div>
                <p class="pp-para pp-dim" v-else-if="errataView.section_revised">（空节：仅标题行）</p>
                <p class="pp-para pp-dim" v-else>（缺修订后全文）</p>
              </template>
              <div class="pp-block-t">矛盾</div>
              <p class="pp-para" v-if="errataView.contradiction">{{ errataView.contradiction }}</p>
              <p class="pp-para pp-dim" v-else>（未写明矛盾）</p>
              <div class="pp-block-t">摘录</div>
              <div class="pp-excp" v-for="e in errataView.excerpts" :key="e.letter">
                <div class="pp-excp-w"><b>{{ e.letter }}</b><code>{{ e.path }}</code><span v-if="e.label">· {{ e.label }}</span></div>
                <p class="pp-excp-q" v-if="e.quote">{{ e.quote }}</p>
              </div>
              <p class="pp-para pp-dim" v-if="!errataView.excerpts.length">（没有摘录条目）</p>
              <div class="pp-block-t">理由</div>
              <p class="pp-para" v-if="errataView.rationale">{{ errataView.rationale }}</p>
              <p class="pp-para pp-dim" v-else>（缺理由）</p>
            </template>
            <template v-else-if="renderKind === 'reminder'">
              <div class="pp-sec-h">提醒内容</div>
              <p class="pp-para" v-if="reminderBody">{{ reminderBody }}</p>
              <p class="pp-para pp-dim" v-else>（内容缺失）</p>
            </template>
            <template v-else-if="payloadText">
              <div class="pp-sec-h">载荷摘录</div>
              <pre class="pp-payload">{{ payloadText }}</pre>
            </template>
            <div class="pp-sec-h" v-if="srcList.length">来源</div>
            <div class="pp-src-row" v-if="srcList.length">
              <button v-for="(s, si) in srcList" :key="si" type="button"
                class="pp-src" :class="{ del: !s.exists && !s.privacy, priv: s.privacy, act: s === activeS && state.ppSrcOverlay }"
                :title="s.ref || '来源位于隐私区'" :aria-label="s.ref || '来源位于隐私区'" data-pp-src-toggle
                @click="onSrcClick(si, $event)"
                @mouseenter="srcHover(si, $event)" @mouseleave="srcHoverOut()">
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 5h5v5M19 5l-8 8"/><path d="M19 13v5a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/></svg>{{ srcLabel(s) }}<span v-if="s.drift" class="pp-src-warn">⚠ 提案后源已改</span><span v-if="!s.exists && !s.privacy" class="pp-src-del">已删</span>
              </button>
            </div>
            <p class="pp-para pp-dim" v-if="detail.status === 'rejected' && detail.reject_reason">驳回理由：{{ detail.reject_reason }}</p>
            <div class="pp-sec-h pp-trail-h" :class="{ open: state.ppTrail }" role="button" tabindex="0"
              :aria-expanded="state.ppTrail ? 'true' : 'false'" @click="toggleTrail">
              <svg class="car" viewBox="0 0 16 16" aria-hidden="true"><path d="m6 3.5 4.5 4.5L6 12.5"/></svg>
              变更轨迹
              <span class="pp-trail-n">{{ trailLoading ? '…' : (trail.length ? trail.length + ' 步' : '') }}</span>
            </div>
            <div class="pp-trail" v-if="state.ppTrail">
              <p v-if="!trail.length && !trailLoading" class="pp-quiet">暂无轨迹</p>
              <div class="pp-tl" v-for="r in trail" :key="r.seq">
                <span class="pp-tseq">{{ r.seq }}</span>
                <span class="pp-top">{{ r.op }}</span>
                <span class="pp-tmsg">{{ r.source }} · {{ r.path || '—' }}<template v-if="trailTime(r)"> · {{ trailTime(r) }}</template></span>
              </div>
            </div>
          </div>
          <p v-else class="pp-empty">正在读取这条提案…</p>
        </div>

        <!-- 动作胶囊：屏底居中悬浮，全页唯一带影控件（z-44）；不播报状态（状态在队列色点） -->
        <div class="pp-capsule" role="toolbar" aria-label="提案动作" v-if="detail">
          <button v-if="detail.status === 'awaiting_review'" type="button"
            class="pp-act pp-act-adopt" :disabled="busy" @click="adopt">
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m2.8 8.4 3.4 3.4 7-7.6"/></svg>采纳
          </button>
          <button v-if="detail.status === 'awaiting_review'" type="button"
            class="pp-act pp-act-reject" :disabled="busy" @click="openReject">
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.4 3.4l9.2 9.2M12.6 3.4l-9.2 9.2"/></svg>驳回
          </button>
          <button type="button" class="pp-act pp-act-ask" @click="askButler">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 8 2.8 5.3v5.4Z"/><path d="M9 8l4.2-2.7v5.4Z"/><circle cx="8" cy="8" r="1.3"/></svg>问管家
          </button>
        </div>
      </template>
    </section>

    <!-- L2 来源列：≥1280 in-flow 380px（min-width 组）/ 1024–1279 fixed 浮层 over 详情右半
         （max-width 组，握把拖宽 clamp 360–56%，落 localStorage）；外点守卫归组件（豁免链见 onSrcDocClick） -->
    <aside class="pp-src-col" v-if="state.ppSrcOverlay && activeS"
      :class="srcWide ? 'inpage' : 'float'" :style="!srcWide ? { width: srcW + 'px' } : null">
      <div class="pp-src-grip" v-if="!srcWide" @pointerdown="gripStart"></div>
      <div class="pp-srcc-head">
        <span class="pp-srcc-t">{{ srcLabel(activeS) }}</span>
        <button type="button" class="ibtn" data-pp-src-toggle aria-label="关闭来源列" @click="closeSrc"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6L6 18M6 6l12 12"/></svg></button>
      </div>
      <div class="pp-srcc-body">
        <div class="pp-srcc-doc pp-md" v-if="activeS.exists && !activeS.privacy && activeDocHtml" v-html="activeDocHtml"></div>
        <div class="pp-srcc-card" v-else-if="!activeS.exists"><p>来源文档已删除。</p><code>{{ activeS.ref }}</code></div>
        <div class="pp-srcc-card" v-else-if="activeS.privacy"><p>[隐私] 该提案的来源位于隐私区，内容不展示。</p></div>
        <div class="pp-srcc-card" v-else-if="docErr[activeS.ref]"><p>来源读取失败（文件可能在提案创建后被移走）。</p><code>{{ activeS.ref }}</code></div>
        <p v-else class="pp-quiet">加载中…</p>
      </div>
    </aside>

    <!-- L1 hover 预览卡（z-50 下拉带；150ms 延时；触屏无 hover 自然跳过） -->
    <div class="pp-l1" v-if="l1.show && l1.s" :style="{ left: l1.x + 'px', top: l1.y + 'px' }"
      @mouseenter="l1Keep()" @mouseleave="l1Leave()">
      <template v-if="l1.s.privacy"><span class="pp-l1-tag">[隐私]</span></template>
      <template v-else-if="!l1.s.exists"><b class="pp-l1-del">已删</b><code>{{ l1.s.ref }}</code></template>
      <template v-else>
        <div class="pp-l1-t">{{ srcTitle(l1.s) }}</div>
        <p class="pp-l1-x">{{ srcExcerpt(l1.s) }}</p>
        <div class="pp-l1-m" v-if="srcFmtMtime(l1.s)">末次修改 {{ srcFmtMtime(l1.s) }}</div>
      </template>
    </div>

    <!-- 驳回理由浮层：锚屏底胶囊上缘（非居中模态，spec §4）；backdrop 89 / 面板 90；零影=边界即分层 -->
    <div class="pp-rsn-bg" v-if="state.ppReject" @click="cancelReject"></div>
    <div class="pp-rsn" v-if="state.ppReject" role="dialog" aria-modal="true" aria-label="驳回理由">
      <p class="pp-rsn-t">驳回这条提案？</p>
      <p class="pp-rsn-sub">理由必填，将写入轨迹并对发起方可见。</p>
      <textarea ref="rsnTa" v-model="rejectReason" rows="4" placeholder="为什么驳回…" aria-label="驳回理由"></textarea>
      <div class="pp-rsn-foot">
        <button type="button" class="pp-rsn-cancel" @click="cancelReject">取消</button>
        <button type="button" class="pp-rsn-confirm" :disabled="!rejectReason.trim() || busy" @click="confirmReject">确认驳回</button>
      </div>
    </div>
  </div>
  `
}
