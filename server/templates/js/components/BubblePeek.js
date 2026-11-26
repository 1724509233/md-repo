/* BubblePeek 组件（沉浸式壳 T7，spec §4A / 预览稿场景 2·8）：右缘暗金半隐握把 + 管家气泡栈——桌面专属。
   握把 = 44px 圆钮一半探出右缘（right:-22px，CSS .grip=66px 纯命中盒〔静止位∪滑入位并集，2026-11-26 振荡修复〕
   + .grip-face 圆形视觉层〔滑移只发生在此层〕），配色以面板 ai-brand 为准（淡金 wash 底/暗金描边），暗金线性领结（ICONS.bowtie 单点）居钮体几何中心；
   pill = 铃铛未读 + 管家回复合计（纸底黄铜字 .gpill，≥10 封顶「9+」——角标宽不超可见半区）。hover 握把/气泡浮出气泡栈
   （buildPeek 纯函数：最近 3 条摘要 + 「还有 N 条」）；点气泡 emit('pick', item)、点握把 emit('expand')。
   挂载条件 v-if="isDesktop" 在 app 模板（≤1023px 零触达红线）；visible = !aiOpen && !aiMorph（浮窗开着握把让位；
   morph 交接窗口同让位——让位语义过渡段延伸，container-transform spec §7.3 拍板⑦）。
   docMissing 为契约保留位（V1 无行为分支；演进位 = 当前文档态参与摘要渲染时消费）。
   2026-11-26 container-transform spec（v2，取代同日飞行 spec 的点击链路）：点握把（chatwin 态）= 正向 morph——
   钮面即面板前身，表面边界扩展 + 内容延迟淡入 + 领结随容器回巢；用户主动关面反向收回握把（app requestAIClose
   置 aiMorph='reverse' 旗标，本组件 pre watcher 建层）。正反共用 .bp-morph-surface/.bp-morph-ic 克隆两层
   （建删各一次/次，永不并存 → 合成层恒 2）；图钉态/RM 双向直切。hover 滑入全套幸存零触碰。 */
const { ref, computed, inject, nextTick, watch } = Vue
import { ICONS } from '../utils/icons.js'
import { fmtRel, fmtMD } from '../utils/format.js'
import { buildPeek } from '../utils/peekFeed.js'

export const BubblePeek = {
  name: 'BubblePeek',
  props: {
    unread: { type: Number, default: 0 },      // 铃铛未读（state.unreadCount 下传）
    replies: { type: Array, default: () => [] }, // state.peekReplies（浮窗关时完成的管家回话）
    docMissing: { type: Boolean, default: false },
    visible: { type: Boolean, default: true }
  },
  emits: ['expand', 'pick'],
  setup(props, { emit }) {
    // 通知源 = app 全局态（栈只渲摘要；数量分解/明细/台账全归铃铛下拉——摘要归摘要、详情归详情）
    const state = inject('state', null)
    const hover = ref(false)
    let closeT = null
    // 迟滞收起：握把⇄气泡栈间隙 150ms 内到达不闪收（指针桥的极简形态——两簇相邻，无扇区几何）
    function arm() { clearTimeout(closeT); hover.value = true }
    function disarm() { clearTimeout(closeT); closeT = setTimeout(() => { hover.value = false }, 150) }
    const total = computed(() => (props.unread || 0) + (props.replies || []).length)
    const stack = computed(() => buildPeek(state ? state.notifications : [], props.replies, 3))
    function bt(ts) {
      // fmtRel null（≥2 天前）→ 日期兜底（format.js 契约：调用方自组，禁本地拷贝）
      const r = fmtRel(ts)
      return r == null ? fmtMD(ts) : r
    }
    // ════ Container Transform（2026-11-26 spec v2）════
    // 正向 = 点握把钮面扩展为面板（§5.1，400ms）；反向 = 用户主动关面面板缩回握把（§5.2，320ms、错峰 40ms）。
    // 双向同一套 body 级克隆两层（surface z46 / ic z47），建层-删层各一次/次，正反永不并存（§3/§7.5 合成层恒 2）。
    // 红线：transform/border-radius(幽灵 radius 例外 R-A)/opacity only；RM 不建层直切；gpill 不克隆。
    const gripEl = ref(null)
    const RM = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches // §8 RM 旗标：双向判据同源
    let morphEls = null // 单例守卫：新飞行先快融旧幽灵（理论不可达——握把可见即无 morph 在飞；兜底）
    function centerOf(el) {            // §2.3：沿 offsetParent 链累加 = 终开态视口坐标（transform 无关，不跟开启动画赛跑）
      let x = el.offsetWidth / 2, y = el.offsetHeight / 2
      for (let n = el; n && n !== document.body; n = n.offsetParent) x += n.offsetLeft, y += n.offsetTop
      return { x, y }
    }
    function rectOfLayout(el) {        // §2：offsetParent 链累加的布局盒（fixed 元素链在 body 处自然终止；chatwin closed/open 只差 transform → 链恒给开态终盒）
      let x = 0, y = 0
      for (let n = el; n && n !== document.body; n = n.offsetParent) x += n.offsetLeft, y += n.offsetTop
      return { x, y, w: el.offsetWidth, h: el.offsetHeight }
    }
    function faceCenter() {
      // §2 目标量测。正向时刻握把在场 → 现场 rect（含 hover 滑移过渡实时插值）；
      // 反向时刻握把已被 visible 旗标压成 display:none（rect/offset 全零，pre flush 也救不了——开态本就隐），
      // 改从 CSS 几何单一源现算：face 贴命中盒右缘 → x = 视口宽（静止位骑缘，§1.2 裁半语义）；
      // y：居中带 = vh/2（top:50% 带 translateY(-50%)，computed top 为百分比即此态），
      //     dock 带 = computed top（calc 已解算为 px）+ 22——读现值，无硬编码。
      const grip = gripEl.value
      if (!grip) return null
      const face = grip.querySelector('.grip-face')
      if (face) {
        const r = face.getBoundingClientRect()
        if (r.width) return { x: r.left + r.width / 2, y: r.top + r.height / 2 }
      }
      const top = getComputedStyle(grip).top
      const y = /%/.test(top) ? window.innerHeight / 2 : parseFloat(top) + 22
      if (!Number.isFinite(y)) return null
      return { x: window.innerWidth, y }
    }
    function buildGhosts() {
      const surface = document.createElement('span')
      surface.className = 'bp-morph-surface'
      const ic = document.createElement('span')
      ic.className = 'bp-morph-ic'
      ic.innerHTML = ICONS.bowtie // ICONS 单源；gpill 不克隆（§3：正向 t=0 随握把隐，反向随握把落定同帧复活）
      document.body.appendChild(surface); document.body.appendChild(ic)
      const els = { surface, ic }
      els.remove = () => {              // 幂等收口（§6.1/§2.4 血统：二次调用无害）
        surface.remove(); ic.remove()
        if (morphEls === els) morphEls = null
      }
      morphEls = els
      return els
    }
    function abortMorph() {
      // §6.1 快融（双向共用、幂等）：加 .bp-morph-out + inline 同声明重写压过反向期已写的 inline transition
      // （transform 出局 = 冻结当前插值），120ms 后 remove；握把让位旗标同刻解除（落定→复活语义交给正常收口者）
      if (morphEls) {
        const { surface, ic, remove } = morphEls
        surface.classList.add('bp-morph-out'); ic.classList.add('bp-morph-out')
        surface.style.transition = 'opacity 100ms linear'; ic.style.transition = 'opacity 100ms linear'
        surface.style.opacity = '0'; ic.style.opacity = '0'
        setTimeout(remove, 120)
      }
      if (state) state.aiMorph = false
    }
    function startContainerMorph() {
      // §5.1 正向（t=0=点握把，总 280ms，v3 ×0.7）：surface 44 圆现场盖位 → 面板终盒（scale sx,sy）+ radius 22→14/sx/14/sy
      // （R-A 反算式：感知圆角 = CSS 圆角 × scale，感知路径 22→14 单调光滑）；ic scale(1)→.6364 落 brand 心（22→14 感知）；
      // surface 尾段 opacity 320→400 淡出（CSS base 挂延迟）；transitionend(transform) + 480ms 兜底双保险收口。
      const face = gripEl.value && gripEl.value.querySelector('.grip-face')
      if (!face || !state) return
      if (morphEls) abortMorph()
      const r = face.getBoundingClientRect()
      const cx = r.left + r.width / 2, cy = r.top + r.height / 2
      state.aiMorph = 'forward' // 与随后 emit→toggleAI(true) 同 tick → 同 patch（.open+.ct-morph 同帧挂、握把让位）
      const { surface, ic, remove } = buildGhosts()
      surface.style.left = (cx - 22) + 'px'; surface.style.top = (cy - 22) + 'px' // 44 圆静止盖位（base CSS=正向全参数）
      ic.style.left = (cx - 11) + 'px'; ic.style.top = (cy - 11) + 'px'
      const finish = () => { remove(); if (state.aiMorph === 'forward') state.aiMorph = false }
      surface.addEventListener('transitionend', (e) => { if (e.propertyName === 'transform') finish() })
      setTimeout(finish, 360)
      nextTick(() => {                  // Vue 打完补丁（.open+.ct-morph 挂上）→ 量终盒/巢心（offset 链，不跟动画赛跑）
        const panel = document.getElementById('ai-panel')
        const brand = panel && panel.querySelector('.ai-brand')
        if (!panel || !brand || brand.offsetWidth === 0) { finish(); return } // 量不到宁可不飞（§2.3 fallback 血统）
        const pb = rectOfLayout(panel)
        const t = centerOf(brand)
        const sx = pb.w / 44, sy = pb.h / 44
        const dx = pb.x + pb.w / 2 - cx, dy = pb.y + pb.h / 2 - cy
        requestAnimationFrame(() => requestAnimationFrame(() => { // 双 rAF：首帧定位已合成，过渡跑得起
          surface.style.transform = 'translate(' + dx + 'px,' + dy + 'px) scale(' + sx + ',' + sy + ')'
          surface.style.borderRadius = (14 / sx) + 'px / ' + (14 / sy) + 'px' // §4 R-A 正向端反算式
          surface.style.opacity = '0'                                          // 尾段淡出：320 延迟 80ms（base 挂好）
          ic.style.transform = 'translate(' + (t.x - cx) + 'px,' + (t.y - cy) + 'px) scale(.6364)' // 落点与 brand 14px 领结像素级重合
        }))
      })
    }
    function startReverseMorph() {
      // §5.2 反向（t=0 由 pre watcher 确认，总 240ms、错峰 30，v3 ×0.7）：家具先走（面板 120ms 淡出=ct-out），
      // 住客即刻出巢（ic .6364 起步 identity 落钮心），墙体迟 40ms 折拢（surface 280ms+40ms 延迟）。
      // 量测在 pre flush 同刻：面板开盒（offset 链）+ brand 心可读（DOM 开态原样）；握把已隐 → faceCenter() 几何现算。
      const panel = document.getElementById('ai-panel')
      const brand = panel && panel.querySelector('.ai-brand')
      if (!state || !panel || !brand || brand.offsetWidth === 0) { if (state) state.aiMorph = false; return } // 量不到→直切（§2 容忍降级）
      const f = faceCenter()
      if (!f) { state.aiMorph = false; return }
      const pb = rectOfLayout(panel)
      const t = centerOf(brand)
      const { surface, ic, remove } = buildGhosts()
      surface.style.left = pb.x + 'px'; surface.style.top = pb.y + 'px'
      surface.style.width = pb.w + 'px'; surface.style.height = pb.h + 'px'
      surface.style.borderRadius = '14px' // 起点 CSS 圆角=感知 14（scale 1 起步；建层帧赋值不触发过渡）
      surface.style.transition = 'transform .20s cubic-bezier(.32,.72,0,1) 30ms, border-radius .20s cubic-bezier(.32,.72,0,1) 30ms' // 墙体 30→230 迟拢（inline 覆写 base 正向参数）
      ic.style.left = (t.x - 11) + 'px'; ic.style.top = (t.y - 11) + 'px'
      ic.style.transform = 'scale(.6364)' // 起步感知 14——与 brand 真领结重合零跳换手
      ic.style.transition = 'transform .24s cubic-bezier(.32,.72,0,1)' // 住客 0→240 先动
      // 落定帧：删幽灵 + 清旗标同一处理器 → 握把带 gpill/领结/内环同帧整体复活（§7.3 方案 A / 拍板⑦）
      const finish = () => { remove(); if (state.aiMorph === 'reverse') state.aiMorph = false }
      surface.addEventListener('transitionend', (e) => { if (e.propertyName === 'transform') finish() })
      setTimeout(finish, 300) // 兜底（§5.2 ≤300；transitionend 可能被 tab 切走吞掉）
      const sx = 44 / pb.w, sy = 44 / pb.h
      const dx = f.x - (pb.x + pb.w / 2), dy = f.y - (pb.y + pb.h / 2)
      requestAnimationFrame(() => requestAnimationFrame(() => {
        surface.style.transform = 'translate(' + dx + 'px,' + dy + 'px) scale(' + sx + ',' + sy + ')'
        surface.style.borderRadius = (22 * pb.w / 44) + 'px / ' + (22 * pb.h / 44) + 'px' // §4 反向端反算式：scale 收尽时感知恰回 22×22 正圆
        ic.style.transform = 'translate(' + (f.x - t.x) + 'px,' + (f.y - t.y) + 'px) scale(1)' // 恒尺落定=真 grip-ic 同尺同色零跳换手
      }))
    }
    // §7.1 编排体 watcher——pre flush 承重：此刻 Vue 未打补丁，DOM 开态原样，面板开盒与 brand 心同刻双量；
    // 改 post = brand/face 量到 0 → startReverseMorph 自动退化直切（§2 容忍降级，此注释即该钉的被钉物）
    watch(() => state && state.aiMorph, (v) => {
      if (v === 'reverse') startReverseMorph()
    }, { flush: 'pre' })
    // §6 并发三场景落地（abortMorph 与克隆件同址）：
    watch(() => state && state.aiOpen, (open) => {
      if (!state) return
      // §6 场景 1：正向进行中被关（Esc/X 走直切路径——requestAIClose 判据 aiMorph===false 挡住不级联反向）→ 快融
      if (!open && state.aiMorph === 'forward') abortMorph()
      // §6 场景 2：反向进行中再点开（pick/ask 入口）→ 快融中止 + 该入口按自身规则开门，旗标同刻解除
      if (open && state.aiMorph === 'reverse') abortMorph()
    })
    watch(() => state && state.chatPinned, () => {
      // §6 场景 3：反向进行中切图钉 → 快融中止（切钉=形态迁移意图），chatPinned 照常生效、握把即时复活
      if (state && state.aiMorph === 'reverse') abortMorph()
    })
    function onGripClick() {
      // §1 矩阵：chatwin 态=正向 morph（旗标+建层先置，emit 同 tick → toggleAI(true) 同 patch）；
      // 图钉态=直切（拍板①双向直切）；RM=直切（§8）——直切路径 emit 语义不变
      if (RM() || !state || state.chatPinned) { emit('expand'); return }
      startContainerMorph()
      emit('expand')
    }
    return { hover, arm, disarm, total, stack, bt, ICONS, gripEl, onGripClick }
  },
  template: `
    <div v-show="visible" :class="{ 'bp-in': hover }">
      <button type="button" class="grip" ref="gripEl"
        :title="total > 0 ? '管家在书房——留言 ' + total + ' 条' : '管家在书房——点开聊天浮窗'"
        aria-label="管家消息" @pointerenter="arm" @pointerleave="disarm" @click="onGripClick">
        <span class="grip-face">
          <span class="grip-ic" v-html="ICONS.bowtie"></span>
          <span v-if="total > 0" class="gpill">{{ total > 9 ? '9+' : total }}</span>
        </span>
      </button>
      <div class="bubbles" v-show="hover" @pointerenter="arm" @pointerleave="disarm">
        <button v-for="it in stack.items" :key="it.id" type="button" class="bubble"
          :title="it.text" :aria-label="'打开：' + it.text" @click="$emit('pick', it)">
          <p>{{ it.text }}</p>
          <span class="bt">{{ bt(it.ts) }}</span>
        </button>
        <span v-if="stack.more > 0" class="bmore">还有 {{ stack.more }} 条</span>
      </div>
    </div>
  `
}
