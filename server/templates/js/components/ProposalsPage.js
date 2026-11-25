/* ProposalsPage 组件（提案独立页，spec 2026-11-25 §2/§3/§4）：
   队列（320px）⇄ 详情两列工作台；本页无顶栏（用户拍板），动作区 = 屏底悬浮胶囊（Task 5）。
   命名纪律（用户拍板）：用户可见文案统一「提案」。
   键盘全集只有 j/k（换卡，联动选择与深链）；Esc 归壳链（Task 5 登记浮层）。
   列表拉取 = api.getMemoryProposals()（plain fetch，!ok 即 throw——禁 ETag-null 封装）。 */
import { TYPE_ICONS, TYPE_ICON_DEFAULT, TYPE_ZH, TYPE_ZH_DEFAULT } from '../utils/typeIcons.js'
import { fmtRel, fmtMD, fmtHM } from '../utils/format.js'

const { ref, computed, inject, onMounted, onBeforeUnmount, watch } = Vue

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

    // 服务端排序沿用（awaiting_review 首位、同龄降序）；筛选/搜索浮层 Task 5 挂。
    const items = computed(() => all.value)

    const selected = computed(() =>
      items.value.find((p) => p.relpath === state.ppRel) || null)

    function select(p) {
      if (!p || p.relpath === state.ppRel) return
      emit('pick', p.relpath)          // 深链与旗标由 app 单点写（hash 纪律同 doc 面）
    }

    function step(dir) {
      const list = items.value
      if (!list.length) return
      const i = list.findIndex((p) => p.relpath === state.ppRel)
      const next = list[Math.min(list.length - 1, Math.max(0, i < 0 ? 0 : i + dir))]
      select(next)
      // 选中卡可见性：滚动就近，不劫持视口；焦点走 preventScroll 键盘铁律
      const el = document.querySelector('.pp-card[data-rel="' + CSS.escape(next.relpath) + '"]')
      if (el) { el.focus({ preventScroll: true }); el.scrollIntoView({ block: 'nearest' }) }
    }

    function onKey(e) {
      if (state.view !== 'proposals') return
      // 输入态 / 浮层态让位（IME 与浮层优先级红线）
      const t = e.target
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return
      if (state.ppFilter || state.ppReject) return
      if (e.metaKey || e.ctrlKey || e.altKey) return
      if (e.key === 'j' || e.key === 'k') { step(e.key === 'j' ? 1 : -1); e.preventDefault() }
    }
    onMounted(() => { window.addEventListener('keydown', onKey); refresh() })
    onBeforeUnmount(() => { window.removeEventListener('keydown', onKey) })

    // 进页重拉（页面 v-show 常驻，离返不留陈旧队列）
    watch(() => state.view, (v) => { if (v === 'proposals') refresh() })

    const relTime = (p) => fmtRel(p.created_ts) || (fmtMD(p.created_ts) + ' ' + fmtHM(p.created_ts))
    const iconOf = (p) => TYPE_ICONS[p.type] || TYPE_ICON_DEFAULT
    const zhOf = (p) => TYPE_ZH[p.type] || TYPE_ZH_DEFAULT
    const dotOf = (p) => DOT_CLASS[p.status] || 'pp-dot-done'
    const spillOf = (p) => SPILL_CLASS[p.status] || ''

    return { items, selected, select, refresh, loading, loadError, relTime, iconOf, zhOf, dotOf, spillOf,
      STATUS_LABEL, TYPE_ICON_DEFAULT }
  },
  template: `
  <div class="pp-cols">
    <aside class="pp-queue">
      <div class="pp-q-head">
        <span class="pp-q-title">提案 <span class="pp-q-n" v-if="!loading && !loadError">{{ items.length }}</span></span>
      </div>
      <div class="pp-q-body">
        <p v-if="loading" class="pp-quiet" role="status">正在载入…</p>
        <p v-else-if="loadError" class="pp-quiet pp-err" role="alert">{{ loadError }}</p>
        <p v-else-if="!items.length" class="pp-quiet">暂无提案</p>
        <button v-for="p in items" :key="p.relpath" type="button"
          class="pp-card" :class="{ sel: p.relpath === (selected && selected.relpath) }"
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
      </div>
    </aside>
    <section class="pp-detail">
      <p v-if="!selected" class="pp-empty">从左侧挑一条提案</p>
      <p v-else class="pp-empty">（详情面随后就位）</p>
    </section>
  </div>
  `
}
