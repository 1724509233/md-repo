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

const { ref, reactive, computed, inject, onMounted, onBeforeUnmount, watch, nextTick } = Vue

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
  emits: ['pick', 'open-doc'],
  setup(props, { emit }) {
    const state = inject('state')
    const api = inject('api')

    const all = ref([])
    const loading = ref(true)
    const loadError = ref('')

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

    const mini = computed(() => !!state.ppRel)
    const selected = computed(() =>
      items.value.find((p) => p.relpath === state.ppRel) || null)

    function select(p) {
      if (!p) return
      // 再点当前焦点迷你卡 = 滑回 320（toggle 语义，spec S2 笔记②）
      if (p.relpath === state.ppRel) { emit('pick', null); return }
      emit('pick', p.relpath)          // 深链与旗标由 app 单点写（hash 纪律同 doc 面）
    }

    function step(dir) {
      const list = items.value
      if (!list.length) return
      const i = list.findIndex((p) => p.relpath === state.ppRel)
      const next = list[Math.min(list.length - 1, Math.max(0, i < 0 ? 0 : i + dir))]
      if (next.relpath === state.ppRel) {
        const el = document.querySelector('.pp-mt[data-rel="' + CSS.escape(next.relpath) + '"], .pp-card[data-rel="' + CSS.escape(next.relpath) + '"]')
        if (el) { el.focus({ preventScroll: true }); el.scrollIntoView({ block: 'nearest' }) }
        return
      }
      select(next)
      // 选中卡可见性：滚动就近，不劫持视口；焦点走 preventScroll 键盘铁律
      nextTick(() => {
        const el = document.querySelector('.pp-mt[data-rel="' + CSS.escape(next.relpath) + '"], .pp-card[data-rel="' + CSS.escape(next.relpath) + '"]')
        if (el) { el.focus({ preventScroll: true }); el.scrollIntoView({ block: 'nearest' }) }
      })
    }

    function onKey(e) {
      if (state.view !== 'proposals') return
      // 输入态 / 浮层态让位（IME 与浮层优先级红线；Esc 出栈归 app 壳链）
      const t = e.target
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return
      if (state.ppFilter || state.ppHelp || state.ppReject) return
      if (e.metaKey || e.ctrlKey || e.altKey) return
      if (e.key === 'j' || e.key === 'k') { step(e.key === 'j' ? 1 : -1); e.preventDefault() }
    }
    onMounted(() => { window.addEventListener('keydown', onKey); refresh() })
    onBeforeUnmount(() => { window.removeEventListener('keydown', onKey) })

    // 进页重拉（页面 v-show 常驻，离返不留陈旧队列）
    watch(() => state.view, (v) => { if (v === 'proposals') refresh() })

    /* ── 详情面：getProposal 按需读；换卡即清轨迹（懒加载重取） ── */
    const detail = ref(null)
    async function loadDetail(rel) {
      if (!rel) return
      try {
        const rec = await api.getProposal(rel)
        if (state.ppRel === rel) detail.value = rec      // 换卡竞速：过期响应丢
      } catch (e) {
        // 记录已不在（他人裁决/清理）——详情落空态，队列刷新自会摘卡
        if (state.ppRel === rel && state.view === 'proposals') refresh()
      }
    }
    /* ── 轨迹折叠段：点击开合（懒拉一次；收起不清已取数）。声明先于 ppRel watch——
       后者 immediate 即触，引用后置声明的 ref 会撞 TDZ（Vue 吞错不上抛=静默残废家族） ── */
    const trail = ref([])
    const trailPrimed = ref(false)
    const trailLoading = ref(false)
    async function toggleTrail() {
      state.ppTrail = !state.ppTrail
      if (!state.ppTrail || trailPrimed.value || !state.ppRel) return
      trailPrimed.value = true
      trailLoading.value = true
      try {
        const d = await api.getProposalTrail(state.ppRel)
        trail.value = ((d && d.trail) || []).slice().reverse()   // 端点最新在前 → 展示时间正序
      } catch (e) {
        trailPrimed.value = false                                 // 失败允许再点开重试
      } finally {
        trailLoading.value = false
      }
    }
    watch(() => state.ppRel, async (rel) => {
      detail.value = null
      state.ppTrail = false
      trail.value = []
      trailPrimed.value = false
      loadDetail(rel)
    }, { immediate: true })

    const justText = computed(() => (detail.value && (detail.value.justification || '')).trim())
    const payloadText = computed(() => {
      const p = detail.value && detail.value.payload
      if (!p || (typeof p === 'object' && !Object.keys(p).length)) return ''
      let s
      try { s = typeof p === 'string' ? p : JSON.stringify(p, null, 2) } catch (e) { s = String(p) }
      return s.length > 6000 ? s.slice(0, 6000) + '\n…（截断）' : s
    })

    /* ── 裁决（即发即终，spec §4：无回退面；焦点顺移下张） ── */
    const busy = ref(false)
    function moveFocusNext() {
      const list = items.value
      if (!list.length) { emit('pick', null); return }
      const i = list.findIndex((p) => p.relpath === state.ppRel)
      emit('pick', (list[Math.min(list.length - 1, i + 1)] || list[0]).relpath)
    }
    async function adopt() {
      const rel = state.ppRel
      if (!rel || busy.value) return
      busy.value = true
      try {
        await api.adoptProposal(rel)
        showToast('已采纳 · 执行器即将处理', 'success')
        await refresh()
        if (state.ppRel === rel) loadDetail(rel)   // 焦点未移也要刷新详情（胶囊按钮随状态收口）
        moveFocusNext()
      } catch (e) {
        showToast('采纳没成功，请再试一次')
      } finally {
        busy.value = false
      }
    }

    /* 驳回：唯一提交通路 = 「确认驳回」钮（IME 红线：textarea 不挂任何回车语义） */
    const rsnTa = ref(null)
    const rejectReason = ref('')
    watch(() => state.ppReject, (rel) => {
      if (rel) nextTick(() => { if (rsnTa.value) rsnTa.value.focus({ preventScroll: true }) })
      else rejectReason.value = ''
    })
    function openReject() { if (state.ppRel && !busy.value) state.ppReject = state.ppRel }
    function cancelReject() { state.ppReject = null }
    async function confirmReject() {
      const rel = state.ppReject
      const reason = rejectReason.value.trim()
      if (!rel || !reason || busy.value) return
      busy.value = true
      try {
        await api.rejectProposal(rel, reason)
        state.ppReject = null
        showToast('已驳回 · 理由已入轨迹', 'success')
        await refresh()
        if (state.ppRel === rel) loadDetail(rel)   // 同 adopt：焦点未移也要刷新详情
        moveFocusNext()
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
      state, all, items, selected, mini, select, refresh, loading, loadError,
      relTime, iconOf, zhOf, dotOf, spillOf, STATUS_LABEL, TYPE_ICON_DEFAULT,
      filters, optTypes, optActors, optStatuses, toggleFilter, resetFilters, filterCount, shownCount,
      zhStatus: (s) => STATUS_LABEL[s] || s,
      detail, detailTitle, detailTime, justText, payloadText,
      trail, trailLoading, toggleTrail, trailTime,
      busy, adopt, openReject, cancelReject, confirmReject, rsnTa, rejectReason,
    }
  },
  template: `
  <div class="pp-cols">
    <aside class="pp-queue" :class="{ mini }">
      <div class="pp-q-head" v-if="!mini">
        <span class="pp-q-title">提案 <span class="pp-q-n" v-if="!loading && !loadError">{{ items.length }}</span></span>
        <span class="pp-q-acts">
          <button type="button" class="ibtn" data-pp-toggle title="筛选"
            :class="{ 'pp-on': state.ppFilter }" @click="state.ppHelp = false; state.ppFilter = !state.ppFilter"
            aria-label="筛选提案"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16l-6 7v6l-4-2v-4Z"/></svg></button>
          <button type="button" class="ibtn" data-pp-toggle title="键位与操作说明"
            :class="{ 'pp-on': state.ppHelp }" @click="state.ppFilter = false; state.ppHelp = !state.ppHelp"
            aria-label="键位与操作说明"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6.2 6.2a1.9 1.9 0 1 1 2.9 1.6c-.7.5-1.1.9-1.1 1.7v.3"/><circle cx="8" cy="12.6" r=".7" fill="currentColor" stroke="none"/></svg></button>
        </span>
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

      <div class="pp-q-body">
        <p v-if="loading" class="pp-quiet" role="status">正在载入…</p>
        <p v-else-if="loadError" class="pp-quiet pp-err" role="alert">{{ loadError }}</p>
        <p v-else-if="!items.length" class="pp-quiet">暂无提案</p>
        <button v-if="!mini" v-for="p in items" :key="p.relpath" type="button"
          class="pp-card" :class="{ sel: p.relpath === state.ppRel }"
          :data-rel="p.relpath" :title="p.short_title + ' · ' + p.actor"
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
        <button v-if="mini" v-for="p in items" :key="p.relpath" type="button"
          class="pp-mt" :class="{ on: p.relpath === state.ppRel }"
          :data-rel="p.relpath"
          :title="p.short_title + ' · ' + zhOf(p) + ' · ' + p.actor + ' · ' + (STATUS_LABEL[p.status] || p.status)"
          @click="select(p)">
          <span class="pp-mtop"><span class="pp-mic" v-html="iconOf(p)"></span><span class="pp-mdot" :class="dotOf(p)"></span></span>
          <span class="pp-mttl">{{ p.short_title }}</span>
          <span class="pp-mtime">{{ relTime(p) }}</span>
        </button>
      </div>
      <div class="pp-khint"><b>j/k</b> 换卡 · <b>Esc</b> 关浮层</div>
    </aside>

    <section class="pp-detail">
      <p v-if="!state.ppRel" class="pp-empty">从左侧挑一条提案，详情在这里展开</p>
      <template v-else>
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
            <template v-if="payloadText">
              <div class="pp-sec-h">载荷摘录</div>
              <pre class="pp-payload">{{ payloadText }}</pre>
            </template>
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
                <span class="pp-tmsg">{{ r.source }} · {{ r.path }}<template v-if="trailTime(r)"> · {{ trailTime(r) }}</template></span>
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
          <button type="button" class="pp-act pp-act-ask" disabled title="即将开放">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 8 2.8 5.3v5.4Z"/><path d="M9 8l4.2-2.7v5.4Z"/><circle cx="8" cy="8" r="1.3"/></svg>问管家
          </button>
        </div>
      </template>
    </section>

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
