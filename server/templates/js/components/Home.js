/* Home 组件（首页·书房网格，冻结稿 2026-12-23-home-study-grid-preview.html；
   实施法源 docs/superpowers/specs/2026-12-25-home-study-grid-design.md）：
   十二栏网格五区——M 报头通栏 / G1 头条通栏（管家声音）/ C「我做不了主的事」栏1-5行3 /
   E「您的书房」栏1-5行4 / B「您的行迹」栏6-12纵贯行3-4。行语法全页唯一（编号·条目·
   对象·账龄·入口，子行缩进一档）；三档颜色（跳转=brass 实字 / 原地动作=ink+brass 虚线
   底边 / 正文=ink-soft）；锚点 R1/R2 古铜微标。铁律：全结构化渲染、LLM 无渲染权
   （G1 的 LLM 文本只走 Vue 插值转义，全程不碰内 HTML）；数字不经模型。文案单点 =
   utils/homeVoice.js。旧 G2 缺席窗信笺族出页（承接位 = E「流水账 ›」→ 监控工作台）；
   my_days / 折叠 / 死行划线 + 行级恢复 / homeVoice 文案全继承（2026-12-23 第一批）。
   时间换算两区不互借（§11）：C 账龄 = 服务端 age_days（ageDay：0→今天 / ≥1→N 天）；
   B 行迹 = 客户端 fmtRel（format.js，≥2 天回退 fmtMD）。活性（§12）：当日纸报快照，
   无轮询无心跳；刷新仅 首页进入/重激活（v-if 重挂 onMounted）+ 原地动作 homeRefreshSeq。 */
const { ref, computed, inject, onMounted, watch, nextTick } = Vue
import {
  LS_KEYS, HOME_COPY, tierOf, greetingOf, absentPhrase, cnCount,
  OP_VERB, OP_SUM, OP_ORDER,
} from '../utils/homeVoice.js'
import { fmtRel, fmtMD } from '../utils/format.js'
import { useSkeletonGate } from '../utils/skel.js'

/* S0 判据：运行时标志（spec §6.1）——本会话首次 mount 后置真；「离开」的定义
   收紧为两次 boot 之间的空窗。模块级：跨 Home 挂载/卸载存续，随刷新归零。 */
let bootedOnce = false

export const Home = {
  name: 'Home',
  emits: ['open-doc', 'open-proposals', 'open-trash', 'open-chat', 'open-monitor'],
  setup(props, { emit }) {
    const state = inject('state')
    const api = inject('api')
    const trashAct = inject('trashAct')   // 行级恢复入口复用回收站写链（app.js 提供；2026-12-23 第一批）

    const data = ref(null)
    const loadFailed = ref(false)
    // 骨架屏阈值门（backlog #20）：fetchHome 在途按真实行刻度铺灰条；G1 纯前端合成恒真身
    // 不骨架化。取数失败即收（降级行接管），骨架不常驻。
    const skelOn = useSkeletonGate(() => !data.value && !loadFailed.value)
    const expanded = ref(new Set())      // B 区 my_days 日展开态（默认展开最近一天）
    const summary = ref('')
    const summing = ref(false)
    const sumNote = ref('')
    /* 游标 ts 化（2026-11-23）：renderSeenTs = 本次渲染的未看对比基准（请求携带的
       旧 seen_ts，epoch 秒；null=本次全不算未看）。G2 出页后游标逻辑保留（服务端
       unseen 计数仍算，向后兼容）。 */
    const renderSeenTs = ref(null)

    /* ── 分级（进首页算一次；spec §6.3）── */
    const boot = (() => {
      const now = Date.now()
      let presence
      try {
        const raw = localStorage.getItem(LS_KEYS.lastPresence)
        presence = raw === null ? null : (Number(raw) || null)
      } catch (e) { presence = undefined }
      const tier = tierOf({ bootedOnce, lastPresence: presence, now })
      return { tier, presence, now }
    })()
    bootedOnce = true   // 首次 mount 即置真（S0 从此成立）

    const shortStay = computed(() => boot.tier === 'S0' || boot.tier === 'S1')
    const actions = computed(() => (data.value && data.value.actions) || null)
    const myDays = computed(() => (data.value && data.value.my_days) || [])
    const study = computed(() => (data.value && data.value.study) || null)

    /* ── 报头日期行（M）：boot 钟 → YYYY-MM-DD · 星期X（文档头，非数据）── */
    const mastDate = (() => {
      const d = new Date(boot.now)
      const p = (n) => String(n).padStart(2, '0')
      return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
        + ' · ' + HOME_COPY.sg.weekdays[d.getDay()]
    })()

    /* ── C 待批总数（§2 渲染函数 f 的输入）：四类计数和，前端求和（服务端不加 total 键）。
       R1 锚与 G1 数量短语同以此为输入；total=0 → G1 无数量短语 + C 零态行（§10）。── */
    const cCount = computed(() => {
      const a = actions.value
      if (!a) return 0
      return a.pending_proposals + (a.confirms ? a.confirms.length : 0)
        + a.conflicts + a.trash_batches
    })
    /* f(total)：「N 件」——一–十汉字、>10 阿拉伯（cnCount 唯一渲染函数；G1 按语与
       C 区头共用，禁写死样稿数量词）。total=0 时模板不渲数量短语（v-if cCount>0）。 */
    const cCountText = computed(() => cnCount(cCount.value) + HOME_COPY.sg.c.countUnit)

    /* ── G1 组装（hi = 头条分段，a=true 黄铜缺席、anch=R1 计数锚；said = 按语段落）。
       数量短语一律走 cnCount（f），与 C 区头同一函数；LLM 摘要整句替换（无锚）。── */
    const g1 = computed(() => {
      if (summary.value) return { hi: [{ t: summary.value }], said: [] }
      const g = greetingOf(boot.now)
      const C = HOME_COPY.g1
      const n = cCount.value
      const R1 = { anch: 'R1' }   // 计数段锚（仅当段内含数，即 n>0）
      switch (boot.tier) {
        case 'S0': return { hi: [{ t: n ? C.s0Has : C.s0Quiet }], said: [] }
        case 'S1': return { hi: [{ t: `${g}。${C.s1}` }], said: [] }
        case 'nostorage': return { hi: [{ t: `${g}。` }], said: [{ t: C.nostorageSaid }] }
        case 'first': return { hi: [{ t: `${g}。` }], said: [{ t: C.firstSaid }] }
      }
      // S2–S4：缺席叙事（数字只在 ≥15min 出现）
      const absentSec = boot.presence ? (boot.now - boot.presence) / 1000 : 0
      const phrase = absentPhrase(absentSec)
      if (boot.tier === 'S2' && phrase) {
        if (!n) return { hi: [{ t: `${g}。您离开的` }, { t: phrase, a: true }, { t: C.s2QuietTail }], said: [] }
        const h = Math.max(1, Math.floor(absentSec / 3600))
        return { hi: [{ t: `${g}。${C.s2HasHead}` }, { t: `${h} 个小时`, a: true },
                      { t: `${C.s2HasTail}${cnCount(n)}${C.s2HasTail2}`, ...R1 }], said: [] }
      }
      if (phrase) return {
        hi: [{ t: `${g}。${C.longHead}` }, { t: phrase, a: true }, { t: C.longTail }],
        said: n ? [{ t: `${C.longSaid}${C.longSaidHasHead}${cnCount(n)}${C.longSaidHasTail}`, ...R1 }]
                : [{ t: C.longSaid }],
      }
      return { hi: [{ t: `${g}。` }], said: [{ t: C.nostorageSaid }] }   // 理论不可达兜底
    })

    /* ── C 区行（§7：四类固定序 01 提案 / 02 确认 / 03 冲突 / 04 回收站——编号 = C 行号，
       固定不变，非文档 id 非分页号）。total>0 时四行恒渲染（计数 0 也有行，R2 锚的
       稳定靶）；total=0 → 模板渲零态行（§10，无编号无箭）。账龄 §11：服务端 age_days
       （0→今天 / ≥1→N 天），仅计数>0 且有 age 字段时显；confirm 行账龄槽恒空。── */
    const cRows = computed(() => {
      const a = actions.value
      if (!a) return []
      const S = HOME_COPY.sg.c
      const conf = a.confirms || []
      const del = a.trash_oldest_deleted ? String(a.trash_oldest_deleted).slice(5) : ''
      // 冲突优先服务端 conflict_path（计数口径=全 files 表，含机器区）；可见面兜底仅防旧 payload
      const cp = a.conflict_path || (state.files || []).find((f) => f.path && f.path.includes('.conflict-'))
      const mk = (num, k, item, count, obj, ageDays, go, act) => ({
        num, k, item, count, obj,
        age: (count > 0 && ageDays != null) ? S.ageDay(ageDays) : '',
        go, act,
      })
      return [
        mk('01', 'p', S.itemProposal, a.pending_proposals, S.objProposal(a.pending_proposals),
           a.proposal_oldest_age_days, S.goProposals, () => emit('open-proposals')),
        mk('02', 'f', S.itemConfirm, conf.length, S.objConfirm(conf.length),
           null, S.goConfirm, () => { const c0 = conf[0]; if (c0) emit('open-chat', c0.session_id) }),
        mk('03', 'c', S.itemConflict, a.conflicts, S.objConflict(a.conflicts),
           null, S.goConflict, () => { const p = cp && (cp.path || cp); if (p) emit('open-doc', p) }),
        mk('04', 't', S.itemTrash, a.trash_batches, S.objTrash(a.trash_batches, del),
           a.trash_oldest_age_days, S.goTrash, () => emit('open-trash')),
      ]
    })
    /* 回收站行编号（固定 '04'）——R2 双向锚的「#04」源。 */
    const trashNum = computed(() => {
      const r = cRows.value.find((x) => x.k === 't')
      return r ? r.num : null
    })
    const r1Title = computed(() => HOME_COPY.sg.anchR1(cnCount(cCount.value)))
    const r2cTitle = computed(() => (trashNum.value ? HOME_COPY.sg.anchR2c(trashNum.value) : ''))
    const r2bTitle = computed(() => (trashNum.value ? HOME_COPY.sg.anchR2b(trashNum.value) : ''))

    /* ── R2 双向命中（§7）：显示 ⟺ C 行04 存在（total>0）∧ B 窗有删除行。
       B 窗无删除行 → 锚隐藏（不做半截锚）。── */
    const hasBDeletions = computed(() =>
      myDays.value.some((d) => d.ops.some((op) => isDel(op.action))))
    const r2Visible = computed(() => cCount.value > 0 && hasBDeletions.value)
    const latestDeletedDate = computed(() => {
      for (const d of myDays.value) {
        for (const op of d.ops) {
          if (isDel(op.action)) return d.date
        }
      }
      return null
    })

    /* ── B 区汇总行：近三天 my_days 计数归并（OP_ORDER 序、「、」连、句尾句号）── */
    const bSum = computed(() => {
      const totals = {}
      for (const d of myDays.value) {
        for (const op in d.counts) totals[op] = (totals[op] || 0) + d.counts[op]
      }
      const parts = OP_ORDER.filter((op) => totals[op])
        .map((op) => `${OP_SUM[op]} ${totals[op]}`)
      return parts.length ? HOME_COPY.sg.b.sum(parts.join('、')) : ''
    })

    /* ── E 区展示层：语料规模 / 标签 top5 / 活跃 7 天柱 ── */
    const fmtNum = (n) => Number(n || 0).toLocaleString('en-US')
    const eFiles = computed(() => (study.value ? fmtNum(study.value.corpus.files) : '0'))
    const eDirs = computed(() => (study.value ? fmtNum(study.value.corpus.dirs) : '0'))
    const eTags = computed(() => (study.value ? study.value.tags : []))
    const eTotal = computed(() => (study.value ? study.value.activity.total : 0))
    /* 柱高（§10）：count=0 → 零高柱（日期轴标签保留）；count>0 → max 归一到 34px（min 3px）。
       今日柱古铜标记仅 count>0 出现（今日无变更就不出现铜色块）。 */
    const eBars = computed(() => {
      const days = study.value ? study.value.activity.days : []
      const max = Math.max(1, ...days.map((d) => d.count))
      return days.map((d, i) => ({
        label: String(d.date).slice(8, 10),
        h: d.count === 0 ? 0 : Math.max(3, Math.round((d.count / max) * 34)),
        today: i === days.length - 1 && d.count > 0,
      }))
    })

    /* ── 行工具（B 区 my_days 继承）── */
    function md(dateStr) { return String(dateStr).slice(5) }   // YYYY-MM-DD → MM-DD
    function verb(a) { return OP_VERB[a] || a }
    const isDel = (a) => a === 'deleted' || a === 'delete'
    /* §11 B 单一源 = 客户端 fmtRel：<1h/1-24h → Nm/Nh 前；今天/昨天 → 今天/昨天 HH:mm；
       ≥2 天（fmtRel null）→ fmtMD（MM-DD）。C 不用 fmtRel、B 不用 age_days（两区不互借）。 */
    function relTime(ts) {
      const r = fmtRel(ts)
      return r === null ? fmtMD(ts) : r
    }
    function daySummary(d) {
      const parts = OP_ORDER.filter((op) => d.counts[op])
        .map((op) => `${OP_SUM[op]} ${d.counts[op]}`)
      return parts.join(' · ')
    }
    function toggleDay(date) {
      const s = new Set(expanded.value)
      s.has(date) ? s.delete(date) : s.add(date)
      expanded.value = s
    }
    function openPath(op) {
      if (isDel(op.action)) return   // 已删路径点了只会撞 404 幽灵态——isDel 双词形
      emit('open-doc', op.path)
    }

    /* ── 行级恢复入口（2026-12-23 第一批）：dead/删除行按路径匹配回收站批次 ──
       state.trashItems = GET /api/trash（deleted_at 降序），同路径多批次取最新——
       列表已降序，首中即最新；匹配不到 → v-if 假，按钮不渲（宁缺勿错）。恢复复用
       trashAct('restore') 链路，payload 形态照抄 TrashPanel doRestore 的 {batch, path}；
       成功后 app.js bump homeRefreshSeq 重取首页。 */
    function restoreTarget(path) {
      const items = state.trashItems || []
      for (const b of items) {
        if ((b.files || []).some((f) => f.path === path)) return { batch: b.batch, path }
      }
      return null
    }
    function doRestoreRow(path) {
      const t = restoreTarget(path)
      if (t) trashAct('restore', t)
    }

    /* ── R2 滚动落位 + 高亮（§7）：显式容器滚动（沿 scrollToG2 先例，禁裸 scrollIntoView），
       黄铜 8% 底 flash ~1.2s 淡出（reduced-motion 无动画不加类）。── */
    function scrollToRow(el) {
      if (!el) return
      const shell = el.closest('.hb-shell')
      if (!shell) return
      const rm = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches
      const top = shell.scrollTop + el.getBoundingClientRect().top - shell.getBoundingClientRect().top
      shell.scrollTo({ top: Math.max(0, top), behavior: rm ? 'auto' : 'smooth' })
      if (!rm) {
        el.classList.add('sg-r2-hit')
        window.setTimeout(() => el.classList.remove('sg-r2-hit'), 1300)
      }
    }
    /* B 删除行 → C 行04（C 恒可见，直接滚）。 */
    function gotoCTrash() {
      scrollToRow(document.querySelector('#sg-row-trash'))
    }
    /* C 行04 反向锚 → B 窗最近一条删除行：先展开其日折叠（nextTick 后滚），再落位高亮。 */
    async function gotoBDeleted() {
      const date = latestDeletedDate.value
      if (date && !expanded.value.has(date)) {
        toggleDay(date)
        await nextTick()
      }
      scrollToRow(document.querySelector('.sg-b [data-r2="trash"]'))
    }
    /* B 子行路径点击：删除行 → R2 滚动至 C 行04；其余 → 开文档（openPath 自守卫）。 */
    function onSubRowClick(op) {
      if (isDel(op.action)) { gotoCTrash(); return }
      openPath(op)
    }

    /* ── ✨按需一句话（成功后整句替换；失败保分级文案）── */
    function genSummary() {
      if (summing.value) return
      summing.value = true
      sumNote.value = ''
      api.genHomeSummary().then((r) => {
        if (r.ok) { summary.value = r.text }
        else if (r.error === 'model_not_configured') sumNote.value = HOME_COPY.g1.noteNoModel
        else if (r.error === 'cooldown') sumNote.value = HOME_COPY.g1.noteCooldown
        else sumNote.value = HOME_COPY.g1.noteFailed
      }).catch(() => { sumNote.value = HOME_COPY.g1.noteFailed })
        .finally(() => { summing.value = false })
    }
    function goLedger() { emit('open-monitor') }   // E「流水账 ›」→ 监控工作台（G2 承接位）

    /* ── 拉数（§12 活性：当日纸报快照——无轮询无心跳；触发点 = 首页进入/重激活
       （v-if 重挂 onMounted）+ 原地动作 homeRefreshSeq++（下方 watch）。── */
    function fetchHome(sinceMs, seenTs) {
      renderSeenTs.value = seenTs   // 本次渲染未看基准 = 请求携带的旧游标
      return api.getHome(sinceMs, seenTs).then((d) => {
        data.value = d
        loadFailed.value = false
        expanded.value = d.my_days.length ? new Set([d.my_days[0].date]) : new Set()
        // 已读游标（§6.3）：G2 出页但游标逻辑保留（服务端 unseen 计数仍算）。推进值取
        // payload.window.until（服务端时钟，绝不用本地钟）；S0/S1 收束态不推进（终审 M2）。
        if (d.system_groups.length && !shortStay.value) {
          try { localStorage.setItem(LS_KEYS.seenTs, String(d.window.until)) } catch (e) { /* 无存储：下次重报，设计内 */ }
        }
      })
    }
    function load() {
      let presence = boot.presence
      try {
        const raw = localStorage.getItem(LS_KEYS.lastPresence)
        if (raw !== null) presence = Number(raw) || null
      } catch (e) { /* 保持 boot 读数 */ }
      const since = Math.max(presence || 0, Date.now() - 7 * 86400e3)
      let seenTs = null
      try {
        const raw = localStorage.getItem(LS_KEYS.seenTs)
        const v = raw === null ? NaN : Number(raw)
        seenTs = Number.isFinite(v) ? v : null   // 读不到 → 不带 seen_ts，服务端视为 null
      } catch (e) { seenTs = null }
      fetchHome(since, seenTs).catch(() => { loadFailed.value = true })
    }

    onMounted(load)
    watch(() => state.homeRefreshSeq, load)   // 原地动作（恢复等）→ 重取（§12 触发点③）

    return {
      state, HOME_COPY, data, loadFailed, skelOn, myDays, expanded,
      shortStay, g1, mastDate, cCount, cCountText, cRows, trashNum,
      r1Title, r2cTitle, r2bTitle, r2Visible, bSum,
      eFiles, eDirs, eTags, eTotal, eBars, goLedger,
      md, verb, isDel, relTime, daySummary, toggleDay, openPath, onSubRowClick,
      restoreTarget, doRestoreRow, gotoCTrash, gotoBDeleted, genSummary, load,
      summing, sumNote,
    }
  },
  template: `
    <div class="hb-shell">
      <div class="sg-home">
        <div class="sg-grid">

          <!-- M 报头【文档头】栏 1–12 行 1：报名 + 日期行；纯报头无入口 -->
          <header class="sg-mast sg-stage1">
            <span class="sg-mast-word">{{ HOME_COPY.sg.mastWord }}</span>
            <span class="sg-mast-date">{{ mastDate }}</span>
          </header>

          <!-- ① G1 头条 / 管家声音【文档头】栏 1–12 行 2；数量短语 = f(cCount) 禁写死 -->
          <section class="sg-g1 sg-stage1">
            <p class="sg-over">{{ HOME_COPY.sg.over }}</p>
            <h1 class="sg-h1"><span v-for="(seg, i) in g1.hi" :key="i" :class="{ 'sg-absent': seg.a }">{{ seg.t }}<span v-if="seg.anch" class="sg-anch" :title="r1Title">R1</span></span></h1>
            <p v-for="(s, i) in g1.said" :key="i" class="sg-stand">{{ s.t }}<span v-if="s.anch" class="sg-anch" :title="r1Title">R1</span></p>
            <div class="sg-g1-act">
              <button class="sg-btn" type="button" :disabled="summing" @click="genSummary">
                <span class="sg-star">✦</span>{{ HOME_COPY.g1.btn }}
              </button>
              <span v-if="sumNote" class="sg-g1-note">{{ sumNote }}</span>
            </div>
          </section>

          <!-- 骨架屏（backlog #20）：fetchHome 在途时按真实行刻度铺灰条（共享基元 sk-*） -->
          <div v-if="skelOn" class="sg-skel" aria-hidden="true">
            <span class="sk-bar sk-head" style="width:30%"></span>
            <span class="sk-bar sk-faint sk-thin" style="width:52%; margin:12px 0 18px"></span>
            <div class="sg-skel-cols">
              <div class="sg-skel-col">
                <span class="sk-bar sk-faint sk-thin" style="width:44%; margin-bottom:12px"></span>
                <span class="sk-bar" style="width:70%; margin-bottom:9px"></span>
                <span class="sk-bar" style="width:58%; margin-bottom:9px"></span>
                <span class="sk-bar sk-faint sk-thin" style="width:64%"></span>
              </div>
              <div class="sg-skel-col">
                <span class="sk-bar sk-faint sk-thin" style="width:38%; margin-bottom:12px"></span>
                <span class="sk-bar sk-faint sk-thin" style="width:82%; margin-bottom:9px"></span>
                <span class="sk-bar sk-faint sk-thin" style="width:74%; margin-bottom:9px"></span>
                <span class="sk-bar sk-faint sk-thin" style="width:80%"></span>
              </div>
            </div>
          </div>

          <!-- 取数失败：G1 照常（纯前端合成），其余区收进降级行（§6.2） -->
          <p v-if="loadFailed" class="hb-quiet sg-loadfail">{{ HOME_COPY.loadFail }}
            <a class="sg-link" href="#" @click.prevent="load">{{ HOME_COPY.retry }} ›</a></p>

          <template v-else-if="data">
            <!-- ② C「我做不了主的事」【主区·焦点】栏 1–5 行 3：定长短块。
                 total>0 → 四类固定序 01-04 恒渲染（计数 0 也有行）；total=0 → 零态行（§10） -->
            <section class="sg-c sg-stage2">
              <h2 class="sg-zone-h">{{ HOME_COPY.g4.title }}<span v-if="cCount > 0" class="sg-zone-count">{{ cCountText }}<span class="sg-anch" :title="r1Title">R1</span></span></h2>
              <p v-if="cCount === 0" class="hb-quiet">{{ HOME_COPY.sg.c.zero }}</p>
              <template v-else>
                <div class="sg-rows">
                  <div class="sg-row" v-for="r in cRows" :key="r.k" :id="r.k === 't' ? 'sg-row-trash' : null">
                    <span class="sg-m">{{ r.num }}</span><span class="sg-it">{{ r.item }}</span>
                    <span class="sg-ob" :title="r.obj">{{ r.obj }}<a v-if="r.k === 't' && r2Visible" class="sg-anch" href="#" :title="r2cTitle" @click.prevent="gotoBDeleted()">R2</a></span>
                    <span class="sg-ag">{{ r.age }}</span>
                    <!-- 计数 0 行无入口箭（无物可跳）；回收站行经 openTrashFace 开抽屉（恒开）：
                         入口级豁免标记登记进 app.js 抽屉外点守卫链（G4 时代红线沿续）。 -->
                    <a v-if="r.count > 0" class="sg-arrow" href="#" :title="r.go" :data-drawer-entry="r.k === 't' ? '1' : null"
                       @click.prevent="r.act()">→</a>
                    <span v-else></span>
                  </div>
                </div>
                <p class="sg-c-foot">{{ HOME_COPY.sg.c.foot }}</p>
              </template>
            </section>

            <!-- ③ B「您的行迹」栏 6–12 纵贯行 3–4：右侧通高（不定长）；左缘一道栏线 -->
            <section class="sg-b sg-stage2">
              <h2 class="sg-zone-h">{{ HOME_COPY.sg.b.title }}</h2>
              <p v-if="!myDays.length" class="hb-quiet">{{ HOME_COPY.g3.quiet }}</p>
              <template v-else>
                <p class="sg-sum">{{ bSum }}</p>
                <template v-for="d in myDays" :key="d.date">
                  <div class="sg-row">
                    <span class="sg-m">{{ md(d.date) }}</span><span class="sg-it"></span>
                    <span class="sg-ob">{{ daySummary(d) }}</span><span class="sg-ag"></span>
                    <a v-if="d.ops.length" class="sg-act sg-en" href="#" @click.prevent="toggleDay(d.date)">
                      {{ expanded.has(d.date) ? HOME_COPY.g3.collapse : HOME_COPY.g3.expand }}
                    </a>
                    <span v-else></span>
                  </div>
                  <!-- B 区日展开同语法折叠（grid 0fr⇄1fr，继承 .hb-day-fold 机制）；默认展开最近一天 -->
                  <div v-if="d.ops.length" class="hb-day-fold" :class="{ 'is-open': expanded.has(d.date) }">
                    <div class="hb-day-fold-inner">
                      <div class="hb-day-ops">
                        <div class="sg-row sub" :class="{ 'is-dead': isDel(op.action) }"
                             :data-r2="isDel(op.action) && r2Visible ? 'trash' : null"
                             v-for="op in d.ops" :key="op.seq">
                          <span class="sg-m">{{ relTime(op.ts) }}</span><span class="sg-it">{{ verb(op.action) }}</span>
                          <a class="sg-ob" href="#" :title="op.path" @click.prevent="onSubRowClick(op)">{{ op.path }}<span v-if="isDel(op.action) && r2Visible" class="sg-anch" :title="r2bTitle">#{{ trashNum }}</span></a>
                          <span class="sg-ag"></span>
                          <button v-if="isDel(op.action) && restoreTarget(op.path)" class="sg-restore sg-en" type="button"
                            @click.stop="doRestoreRow(op.path)">恢复</button>
                          <span v-else></span>
                        </div>
                      </div>
                    </div>
                  </div>
                </template>
                <p class="sg-sub-h">{{ HOME_COPY.sg.b.subTrace }}</p>
                <div class="sg-row sub">
                  <span class="sg-m"></span><span class="sg-it"></span>
                  <span class="sg-ob sg-dim">{{ HOME_COPY.sg.b.tracePlaceholder }}</span><span class="sg-ag"></span><span></span>
                </div>
                <div class="sg-row sg-fav">
                  <span class="sg-m"><span class="sg-fav-mark"></span></span><span class="sg-it">{{ HOME_COPY.sg.b.itemFav }}</span>
                  <span class="sg-ob sg-dim">{{ HOME_COPY.sg.b.favPlaceholder }}</span><span class="sg-ag"></span><span></span>
                </div>
              </template>
            </section>

            <!-- ④ E「您的书房」栏 1–5 行 4：左下角（定长短块）；顶一道细线与 C 分隔。
                 三行真数据，各行零态诚实（§10）：不隐藏 E、不造新建引导。 -->
            <section class="sg-e sg-stage2">
              <h2 class="sg-zone-h">{{ HOME_COPY.sg.e.title }}</h2>
              <div class="sg-row">
                <span class="sg-m"></span><span class="sg-it">{{ HOME_COPY.sg.e.itemCorpus }}</span>
                <span class="sg-ob"><b>{{ eFiles }}</b> 篇 · <b>{{ eDirs }}</b> 目录</span><span class="sg-ag"></span><span></span>
              </div>
              <div class="sg-row">
                <span class="sg-m"></span><span class="sg-it">{{ HOME_COPY.sg.e.itemTags }}</span>
                <span class="sg-ob"><span class="sg-tags" v-if="eTags.length"><span class="sg-leader" v-for="t in eTags" :key="t.name"><span class="sg-tag">{{ t.name }}</span><span class="sg-dots"></span><span class="sg-tag-c">{{ t.count }}</span></span></span><span v-else class="sg-dim">{{ HOME_COPY.sg.e.tagsEmpty }}</span></span><span class="sg-ag"></span><span></span>
              </div>
              <div class="sg-row">
                <span class="sg-m"></span><span class="sg-it">{{ HOME_COPY.sg.e.itemActivity }}</span>
                <span class="sg-ob">
                  <span class="sg-bars" :title="HOME_COPY.sg.e.barsTitle">
                    <span class="sg-bar-u" v-for="(b, i) in eBars" :key="i"><span class="sg-bar" :class="{ 'today': b.today }" :style="'height:' + b.h + 'px'"></span><span class="sg-bar-l">{{ b.label }}</span></span>
                  </span>
                  <span v-if="eTotal > 0">近 7 天 <b>{{ eTotal }}</b> 处</span>
                  <span v-else class="sg-dim">{{ HOME_COPY.sg.e.noActivity }}</span>
                </span><span class="sg-ag"></span>
                <a class="sg-link sg-en" href="#" @click.prevent="goLedger">{{ HOME_COPY.sg.e.ledger }}</a>
              </div>
            </section>
          </template>

        </div>
        <p class="sg-foot">{{ HOME_COPY.foot }}</p>
      </div>
    </div>
  `,
}