/* BubblePeek 组件（沉浸式壳 T7，spec §4A / 预览稿场景 2·8）：右缘暗金半隐握把 + 管家气泡栈——桌面专属。
   握把 = 44px 圆钮一半探出右缘（right:-22px，CSS .grip=66px 纯命中盒〔静止位∪滑入位并集，2026-11-26 振荡修复〕
   + .grip-face 圆形视觉层〔滑移只发生在此层〕），配色以面板 ai-brand 为准（淡金 wash 底/暗金描边），暗金线性领结（ICONS.bowtie 单点）居钮体几何中心；
   pill = 铃铛未读 + 管家回复合计（纸底黄铜字 .gpill，≥10 封顶「9+」——角标宽不超可见半区）。hover 握把/气泡浮出气泡栈
   （buildPeek 纯函数：最近 3 条摘要 + 「还有 N 条」）；点气泡 emit('pick', item)、点握把 emit('expand')。
   挂载条件 v-if="isDesktop" 在 app 模板（≤1023px 零触达红线）；visible = !aiOpen（浮窗开着握把让位）。
   docMissing 为契约保留位（V1 无行为分支；演进位 = 当前文档态参与摘要渲染时消费）。
   2026-11-26 握把飞行 spec（docs/superpowers/specs/2026-11-26-grip-flight-to-brand.md）：
   hover 滑入由 hover ref 驱动根上 bp-in 旗标类（钮体与气泡栈同帧同源）；点握把 = 克隆幽灵两层
   （.bp-fly-circle/.bp-fly-ic，CSS 定层）从握把现场 rect 飞向 ai-brand（§2.2 编排），飞行后照旧 emit('expand')。 */
const { ref, computed, inject, nextTick } = Vue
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
    // ── 点击飞行（2026-11-26 握把飞行 spec §2）：克隆幽灵接棒视觉，握把本体照旧随 aiOpen 立即让位 ──
    const gripEl = ref(null)
    const RM = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches // §4.1 旗标：reduce 直切无幽灵
    let flyEls = null // §4.4 单例守卫：新飞行先删上一幽灵
    function centerOf(el) {            // §2.3：沿 offsetParent 链累加 = 终开态视口坐标（transform 无关，不跟开启动画赛跑）
      let x = el.offsetWidth / 2, y = el.offsetHeight / 2
      for (let n = el; n && n !== document.body; n = n.offsetParent) x += n.offsetLeft, y += n.offsetTop
      return { x, y }
    }
    function flyToBrand() {
      const grip = gripEl.value
      if (!grip) return
      if (flyEls) { flyEls.circle.remove(); flyEls.ic.remove(); flyEls = null }
      const face = grip.querySelector('.grip-face') // 起飞 rect 量视觉层圆身（振荡修复：命中盒 66px 比圆宽 22px，量按钮盒圆心必歪）
      if (!face) return
      const r = face.getBoundingClientRect() // §1.4：现场 rect（含滑入过渡实时插值）——飞行永远从钮体此刻真身起飞
      const cx = r.left + r.width / 2, cy = r.top + r.height / 2
      const circle = document.createElement('span')
      circle.className = 'bp-fly-circle'
      circle.style.left = (cx - 22) + 'px'; circle.style.top = (cy - 22) + 'px'
      const ic = document.createElement('span')
      ic.className = 'bp-fly-ic'
      ic.innerHTML = ICONS.bowtie // ICONS 单源；不克隆 gpill（落点无对应物，跟飞会悬空）
      ic.style.left = (cx - 11) + 'px'; ic.style.top = (cy - 11) + 'px' // 22px 幽灵（与握把领结同尺起飞）
      document.body.appendChild(circle); document.body.appendChild(ic) // §2.2：同帧盖住真握把（此刻根 v-show 尚未收）
      flyEls = { circle, ic }
      const remove = () => {             // §2.4 幂等收口：二次调用无害
        circle.remove(); ic.remove()
        if (flyEls && flyEls.circle === circle) flyEls = null
      }
      circle.addEventListener('transitionend', (e) => { if (e.propertyName === 'transform') remove() })
      setTimeout(remove, 520) // 兜底：transitionend 可能被 tab 切走吞掉（420ms 动效 + 余量）
      nextTick(() => {                   // Vue 打完补丁（.open 挂上、v-show 恢复布局）→ 量目标终位
        const brand = document.querySelector('#ai-panel .ai-brand')
        if (!brand || brand.offsetWidth === 0) { remove(); return } // §2.3 fallback：宁可不飞，不许飞歪
        const t = centerOf(brand)
        const dx = t.x - cx, dy = t.y - cy
        requestAnimationFrame(() => requestAnimationFrame(() => {   // 双 rAF：首帧定位样式已合成，过渡跑得起来
          circle.style.transform = 'translate(' + dx + 'px,' + dy + 'px) scale(.7273)' // 44→32（32/44）
          circle.style.opacity = '0'                                 // 末段淡出：280ms 延迟 120ms（挂在 CSS 上）
          ic.style.transform = 'translate(' + dx + 'px,' + dy + 'px) scale(.6364)' // 22→14（落 ai-brand 圆内 14px 领结像素级重合；14/22）
        }))
      })
    }
    function onGripClick() {
      if (RM()) { emit('expand'); return } // §4.1：reduced-motion 不建幽灵，直切（气泡迟滞逻辑不碰）
      flyToBrand()
      emit('expand') // app.js 零改动：toggleAI(true) → grip 所在根 v-show 隐，幽灵自第 0 帧接手零空隙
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
