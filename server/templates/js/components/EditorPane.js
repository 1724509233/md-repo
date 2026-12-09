/* EditorPane 组件：textarea + markdown 预览 + 编辑/预览切换 + page-turn 动画 */
const { ref, computed, watch, nextTick, onMounted, inject } = Vue
import { renderMarkdown, postProcessPreview, writeSrcLineMapping } from '../utils/markdown.js'
import { clearErrataPanels, injectErrataPanels } from '../utils/errataPanel.js'
import { highlightDocTerms, clearDocHits } from '../utils/bodyHighlight.js'
import { dirOf } from '../utils/vaultLinks.js'
import { isMachineZone } from '../utils/machineZone.js'
import { EDITOR_LINE_HEIGHT, LAND_ANCHOR, measureEditorLineTopY } from '../utils/editorGeom.js'
import { onCodeCopyClick } from '../utils/codeCopy.js'

export const EditorPane = {
  name: 'EditorPane',
  props: {
    content: { type: String, default: '' },
    mode: { type: String, default: 'preview' }, // 'edit' | 'preview'
    docMissing: { type: Boolean, default: false }  // 404 幽灵文档（目检轮 A）：textarea 禁用双保险
  },
  emits: ['input', 'save', 'download'],
  setup(props, { emit }) {
    const editorEl = ref(null)
    const previewEl = ref(null)
    const previewHtmlEl = ref(null) // v-html 内层（✎ 与映射层分离，spec 2026-11-17 §3.1）
    const ebtnEl = ref(null)
    const ebtnOn = ref(false)
    const docWrapEl = ref(null)
    const state = inject('state', null)

    // 当前编辑内容（本地响应式，避免 v-model 与外部 prop 冲突）
    const localContent = ref(props.content)

    // 骨架屏（backlog #20）：两分支律——仅「无旧内容」支铺骨架（首页→文档 / 深链 #doc/ /
    // goHome 后再开）；A→B 切换旧文保留原位（page-turn 接管替换语义），铺骨架反打断阅读。
    // **不设 200ms 阈值门**（与其余五面的唯一分歧，经 page-turn 编排推演拍板）：文档的感知
    // 窗口 = fetch + 450ms page-turn（桌面恒 ≥480ms），门限 200ms 会在 page-turn-out 已把
    // 表面压到 ~9% 透明度后才显形 = 旗舰骨架在最常见的快 fetch 下反而不可见。故文档骨架
    // 即刻显形：快 fetch 下随 page-turn 淡出（前 ~150ms 清晰在场），慢 fetch 下干净铺满
    // fetch 窗再交给 page-turn。busy 含 mode：加载中途切编辑态即收（textarea 占位文案在场）。
    const skelOn = computed(() =>
      props.mode === 'preview' && !!state && state.docLoading && !localContent.value)

    // 机器区只读（index/ 等运行时生成区）：查看器零编辑面——✎ 钮不渲染、块/格落位静默、
    // textarea 双保险禁用（编辑态入口已由 app.js setMode/openDoc/hash 支路锁死，此组件级兜底）
    const docReadonly = computed(() => !!state && isMachineZone(state.currentPath))

    // 外部 content 变化时同步到本地（非用户输入触发）
    watch(() => props.content, (newVal) => {
      localContent.value = newVal
      if (editorEl.value && document.activeElement !== editorEl.value) {
        editorEl.value.value = newVal
      }
    })

    // 渲染选项（renderMarkdown 与 writeSrcLineMapping 共用同一口径，保证 lexer 序列与 marked.parse 一致）
    // frontmatter: true → 开头 --- 块提取为可折叠元数据卡片（聊天面板不传，保持原渲染）
    // context: 软链解析（baseDir = 当前打开文档目录；files 变/文档变 → computed 重算，链接随之重解析）
    const renderOpts = () => ({
      frontmatter: true,
      context: state ? { baseDir: dirOf(state.currentPath), files: state.files } : null,
    })

    // 渲染后的 HTML（computed，Vue 自动更新 v-html）
    const renderedHtml = computed(() => {
      return renderMarkdown(localContent.value, renderOpts())
    })

    // 预览后处理：hljs + mermaid + 选区→源码行号映射（§9.2 顺序敏感：mermaid pre→div.mermaid
    // 替换发生在 postProcess，映射须按最终 DOM 写）。映射随每次内容重渲染整体重建（§3.2），
    // 不依赖当前模式——编辑后切回预览时 v-html 已替换预览 DOM、旧映射属性丢失，须重写，否则落位缺失。
    // 搜索跳转正文高亮落账消费（spec 2026-11-24 §4）：state.searchHighlight = { path, terms }
    // 由 app.js onSearchPick 写入、非搜索 openDoc / 编辑态清零（清零点见 app.js）。
    // 仅命中当前文档且词元非空才跑；内容变更路径（computed 重算 → v-html 重 patch）天然重打——
    // 内容未变则 refreshPreview 不跑，清除侧归下方 watch（联调返工 2026-11-24）。
    function applySearchHighlight() {
      const hl = state && state.searchHighlight
      if (!hl || !Array.isArray(hl.terms) || !hl.terms.length) return
      if (hl.path !== state.currentPath) return
      highlightDocTerms(previewHtmlEl.value, hl.terms)
    }

    // 落账的 DOM 同步面（双向，联调返工 2026-11-24 收口）：app.js 三处清零只归 null state——
    // 预览 v-show 常驻、内容未变时 renderedHtml 输入不变 → v-html 不重 patch、refreshPreview
    // 不跑（编辑↔预览往返实证指纹：旧 .doc-hit 原样留亮）。watch 跟落账双向同步：
    // ① 清零面：变 null → 解包预览 DOM（回预览不清=落账还在该亮；无 span 零操作）；
    // ② 重打面：非 null 且 path=当前文档 → applySearchHighlight 补打——同文档
    //   「进编辑熄灭→再点同一条结果」零 patch 无重打面，全靠此支；异 path 不打
    //   （openDoc→docContent→refreshPreview 重打面负责，禁双打）；空 terms 自短接。
    //   重打幂等安全：highlightDocTerms 既有 .doc-hit 跳过（防重包）
    watch(() => state && state.searchHighlight, (hl) => {
      if (!hl) {
        if (previewHtmlEl.value) clearDocHits(previewHtmlEl.value)
        return
      }
      if (hl.path === state.currentPath && previewHtmlEl.value) applySearchHighlight()
    })

    // 勘误折叠面板（spec 2026-12-04 §6.2/§7）：DOM 后处理注入——在 renderMarkdown+DOMPurify
    // 之后、writeSrcLineMapping 之后（面板不进顶层 token 计数，选区→源码映射/TOC/块选中零扰）。
    // 数据源 = app.js openDoc 定向 fetch 的 state.errataForDoc = {path, errata}；path ===
    // currentPath 守卫（迟到响应不跨文档）。面板自身 HTML 由 errataPanel.js 构造：chrome 面
    // （section/errata_on/verdict 兜底）escapeHtml；body 面（卡全文）经下方 renderBody =
    // renderMarkdown 安全链（marked+DOMPurify，与正文同链——XSS 面：body 来自 vault 卡文件）。
    function currentErrata() {
      const e = state && state.errataForDoc
      if (!e || e.path !== state.currentPath) return []
      return Array.isArray(e.errata) ? e.errata : []
    }

    function applyErrataPanels() {
      if (!previewHtmlEl.value) return
      clearErrataPanels(previewHtmlEl.value)   // 幂等：先撤旧面板（内容未变不重 patch 路径兜底）
      const list = currentErrata()
      if (!list.length) return
      // 内容未落地（openDoc fetch/page-turn 在途）：DOM 仍是旧文档，跳过注入防错挂；
      // docLoading 落定后由下方 watch 重挂（兜内容字节相同 → localContent watch 不跑路）
      if (state && state.docLoading) return
      // env = 渲染环境（v2 面板自含内容）：body 走 renderMarkdown 安全链；链接语境由
      // errataPanel.js 按卡构造（baseDir = dirOf(card_path)——卡居 index/errata/，相对
      // 链接按卡语境解析；wikilink 恒根相对）。files 空 → 链接降级原样（正文缺上下文同纪律）。
      injectErrataPanels(previewHtmlEl.value, list, {
        files: state ? state.files : null,
        renderBody: (text, ctx) => renderMarkdown(text, { context: ctx }),
      })
    }

    // 勘误数据到达/退役（openDoc 定向 fetch 异步，可能晚于内容渲染落地）：重挂面板；
    // 切文档清零（errataForDoc=null）也经此路（零面板零残余）。
    watch(() => state && state.errataForDoc, () => { applyErrataPanels() })
    // docLoading 落定 = 内容已落地（或 fetch 已决）：重挂面板——覆盖「勘误先到被
    // docLoading 门跳过 + 内容字节相同 → localContent watch 不触发」的失挂路。
    watch(() => state && state.docLoading, (loading) => {
      if (!loading) applyErrataPanels()
    })

    async function refreshPreview() {
      clearBlockSel() // 重渲染即 v-html 重建，sticky 选中随之作废（spec 2026-11-17 §3.2）
      if (!previewEl.value || !previewHtmlEl.value) return
      await nextTick()
      if (!previewEl.value || !previewHtmlEl.value) return
      // 面板先撤：writeSrcLineMapping 顶层 token↔元素计数不得含勘误面板（§9.2 对齐；
      // v-html 重 patch 路径旧面板天然被清，此处兜「内容未变不 patch」路径）
      clearErrataPanels(previewHtmlEl.value)
      postProcessPreview(previewHtmlEl.value)
      applySearchHighlight()
      writeSrcLineMapping(previewHtmlEl.value, localContent.value, renderOpts())
      // 面板最后注入（映射写后）：无 data-src-line → 不参与块选中/✎ 落位/hover
      applyErrataPanels()
    }

    // 内容变更 = 映射重建不变量（spec §3.2）：渲染对变更不可见时（插入/删除空行、强调记号互换等）
    // HTML 字符串可逐字节相同，v-html 不 patch、映射不重建 → 本 watch 兜住（仅 preview 态；编辑态
    // 跳过，避免每次击键跑 hljs/mermaid）；切回预览由下方 mode watch 重建；agent 写入与切模式
    // 同 tick 的幂等双写可接受。
    watch(localContent, async () => {
      if (props.mode !== 'preview') return
      await refreshPreview()
    })

    // 模式切换到 preview 时确保渲染（含映射）
    watch(() => props.mode, async (mode) => {
      clearBlockSel() // spec 2026-11-17：模式切换即清 sticky 选中
      if (mode === 'preview') {
        await refreshPreview()
        fadeView(previewEl.value)
      } else if (mode === 'edit' && editorEl.value) {
        fadeView(editorEl.value)
      }
    })

    function onInput(e) {
      localContent.value = e.target.value
      emit('input', e.target.value)
    }

    // view-fade 动画（模式切换时）
    function fadeView(el) {
      if (!el) return
      el.classList.remove('view-fade')
      void el.offsetWidth // 强制 reflow
      el.classList.add('view-fade')
    }

    // page-turn 动画（文档切换时，由 app.js 调用）
    function triggerPageTurn() {
      return new Promise((resolve) => {
        if (!docWrapEl.value) { resolve(); return }
        docWrapEl.value.classList.remove('page-turn', 'page-turn-out')
        void docWrapEl.value.offsetWidth
        const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
        const desktop = window.innerWidth >= 1024
        if (reduced || !desktop) {
          // 移动端/减动效：不做水平滑动（pageIn 的 12% 位移+3D 旋转在手机上读成多余摆动，2026-11-02 用户确认），纯淡入
          docWrapEl.value.classList.add('page-turn-fade')
          resolve()
        } else {
          docWrapEl.value.classList.add('page-turn-out')
          setTimeout(() => {
            docWrapEl.value.classList.remove('page-turn-out')
            void docWrapEl.value.offsetWidth
            resolve()
          }, 450)
        }
      })
    }

    // animationend 清理
    onMounted(() => {
      if (docWrapEl.value) {
        docWrapEl.value.addEventListener('animationend', () => {
          docWrapEl.value.classList.remove('page-turn', 'page-turn-out', 'page-turn-fade')
        })
      }
      if (editorEl.value) {
        editorEl.value.addEventListener('animationend', () => editorEl.value.classList.remove('view-fade'))
      }
      if (previewEl.value) {
        previewEl.value.addEventListener('animationend', () => previewEl.value.classList.remove('view-fade'))
      }
    })

    /* ============ 选区 → 源码落位（spec 2026-11-09 §2.2 / §4.1 / §5.1 / §9.3 / §9.7）============
       预览是只读投影、markdown 源码是唯一事实源；编辑永远发生在 textarea 上。
       编辑意图手势（2026-11-17 触发契约：桌面 双击/✎/框选，移动 两段轻触）收敛为同一结果：连续块行区间 [L1, L2]。
       切源码模式 = 直接置 state.previewMode（app.js setMode 的镜像）。提交通道沿用既有 input 路径，零新触发器。 */

    // 1-based 行 → 字符偏移（行首）；前缀和（§4.1 / §9.4）
    function offsetOfLine(src, l) {
      let off = 0
      for (let i = 0; i < l - 1; i++) { const n = src.indexOf('\n', off); if (n < 0) return off; off = n + 1 }
      return off
    }
    // 1-based 行 → 行尾字符偏移（不含换行符）
    function endOfLine(src, l) {
      const s = offsetOfLine(src, l)
      let n = src.indexOf('\n', s)
      if (n < 0) return src.length
      // CRLF 文档剔除行尾 \r：否则选区 [s, n] 含 \r，替换输入会把该行行尾折成 LF → 混合行尾
      //（项目对 Windows 同步的 CRLF 字节敏感）；纯 LF 文档 no-op
      if (n > s && src.charCodeAt(n - 1) === 13) n--
      return n
    }

    // 格落位纯函数（§9.7，点击才跑）：DOM tr/td → (行,列) → 表格源行按**未转义 |** split 定位该格 [start,end) + 所在行号。
    // wrap = 映射承载元素（div.overflow-x-auto，renderer.table 包装；<table> 是其子、不直接带 data-src-line，§9.2）。
    // 格内文本不含左右 |；映射层只存整表区间（data-src-line），不存格单元（§3.1）
    function cellCharRange(src, wrap, td) {
      const tr = td.closest('tr'); if (!tr) return null
      const rowEl = tr.parentElement.closest('tbody') ? tr.parentElement : tr // th 在 thead tr 内，无 tbody 包裹
      const allTr = rowEl.querySelectorAll('tr')
      const r = rowEl === tr ? 0 : Array.prototype.indexOf.call(allTr, tr) // thead tr 自身即行；tbody tr 按序
      const col = Array.prototype.indexOf.call(tr.children, td) // 列 = td 在行内顺序（tr.children 恒为单元格）
      const s = +wrap.dataset.srcLine, e = +wrap.dataset.srcLineEnd
      // 行号折算：thead tr = 表头行（s）；tbody tr[i] = s+2+i（表头+分隔占两行，分隔行无 tr）
      const lineNo = rowEl === tr ? s : s + 2 + r
      if (isNaN(s) || isNaN(e) || r < 0 || lineNo > e || col < 0) return null // 行/列越界 → §2.3 静默
      const line = src.slice(offsetOfLine(src, lineNo), endOfLine(src, lineNo)) // 表格源行
      const cells = []; let i = 0
      while (true) { // 只按未转义 | split：\| 是格内文本（GFM），不参与分列
        let j = i
        while (j < line.length) {
          if (line[j] === '|') { if (line[j - 1] === '\\') { j++; continue } break }
          j++
        }
        cells.push(line.slice(i, j)) // [0]=左缘，[1..n]=各格，[n+1]=右缘
        if (j >= line.length) break
        i = j + 1
      }
      if (col >= cells.length) return null
      const base = offsetOfLine(src, lineNo)
      const start = base + cells.slice(0, col + 1).join('|').length + 1 // 左 | + 各格间 | 全部计入（split 丢掉的管道要加回）
      const end = start + cells[col + 1].length                         // 右 | 不计入
      return [start, end, lineNo]
    }

    // 块级落位（§4.1 流程 1:1）：切源码模式 → 行号→字符偏移 → setSelectionRange → 滚动至 L1 → 焦点
    function landOn(l1, l2) {
      if (state?.docMissing || docReadonly.value) return  // 404 直写 previewMode 旁路同锁（审阅轮；单向 setMode 管不住此路）；机器区只读同锁
      if (l1 > l2) [l1, l2] = [l2, l1]
      state.previewMode = false // ② 切源码模式（既有整文档 textarea）
      nextTick(() => {
        const ta = editorEl.value
        if (!ta) return
        const src = ta.value
        const a = offsetOfLine(src, l1) // ③ 行号 → 字符偏移
        const b = endOfLine(src, l2)
        ta.focus({ preventScroll: true }) // ⑤ 焦点进 textarea，立即可输入（替换选区）；
        //   preventScroll：裸 focus 触发浏览器把聚焦元素平移进键盘上方可视区，overflow-hidden 壳内滚不回
        ta.setSelectionRange(a, b) // 可见性 = 原生选区高亮（§4.2，不另加高亮带）
        // ④ 滚动至 L1：探针实测行顶 Y，无条件双向（与 TOC 跳行同模型，editorGeom.js）；落点锚点 LAND_ANCHOR
        const lines = src.split(/\r\n|\r|\n/)
        let topY
        try { topY = measureEditorLineTopY(ta, lines, l1 - 1) }
        catch { topY = (l1 - 1) * EDITOR_LINE_HEIGHT }   // 探针失败回退：无折行口径近似
        ta.scrollTop = Math.max(0, topY - LAND_ANCHOR)
      })
    }

    // 格级落位（§5.1 / §9.7）：点击表格 cell → 该格文本范围（不含左右 |）；空 cell → 零宽（caret 入格）。
    // 仅处理顶层表格：映射写在 renderer.table 的 div.overflow-x-auto 包装上（<table> 是其子，不直接带 data-src-line）。
    // 嵌套表格（列表/引用内）包装不带 data-src-line → 父块整体覆盖落位（§5.1 v1 不单独处理）→ 此处静默。
    function landCell(td) {
      if (state?.docMissing || docReadonly.value) return  // 同 landOn：404/机器区旁路守卫（审阅轮）
      const table = td.closest('table'); if (!table) return // §2.3：无表格 → 静默
      const wrap = table.parentElement
      if (!wrap || wrap.dataset.srcLine == null) return // 无映射 / 嵌套表格 → 静默
      const ta0 = editorEl.value
      const r = cellCharRange(ta0 ? ta0.value : '', wrap, td); if (!r) return
      // 落位成功路径才清用户选区（§2.3 静默语义：上方各静默 return 路径不得清选区）
      window.getSelection().removeAllRanges()
      state.previewMode = false
      nextTick(() => {
        const ta = editorEl.value
        if (!ta) return
        const rr = cellCharRange(ta.value, wrap, td); if (!rr) return
        ta.focus({ preventScroll: true })
        const empty = td.textContent.trim() === '' // 空 cell（渲染 td 为空 = 格源文本仅 padding 空白）→ 零宽落位（§5.1）
        const a = empty ? Math.floor((rr[0] + rr[1]) / 2) : rr[0]
        ta.setSelectionRange(a, empty ? a : rr[1]) // 非空格选整段格文本（输入即替换）
        // 滚动至格所在行：探针实测行顶 Y，无条件双向（同 landOn 模型，editorGeom.js）；落点锚点 LAND_ANCHOR
        const lines = ta.value.split(/\r\n|\r|\n/)
        let topY
        try { topY = measureEditorLineTopY(ta, lines, rr[2] - 1) }
        catch { topY = (rr[2] - 1) * EDITOR_LINE_HEIGHT }   // 探针失败回退：无折行口径近似
        ta.scrollTop = Math.max(0, topY - LAND_ANCHOR)
      })
    }

    /* ===== 触发层（spec 2026-11-17）：pointerType 分流。单击空选区不落位 → sticky 选中块；
       双击/✎ 落位；非空选区框选映射不变；touch tap 选中，长按/双击归还原生。 ===== */
    const TAP_MAX_MS = 350
    const TAP_MAX_DX = 10
    const TOUCH_MOUSE_GUARD_MS = 800
    let lastTouchAt = 0
    let downPt = null
    let frameLanded = false // 本手势框选路径已落位旗标（dblclick 不得二次改写，终审 Important 2）
    const landingSel = ref(null) // { el, isCell, td } | null —— sticky 选中态（✎ 点击执行入口）
    let selEl = null

    function applyBlockSel(el) {
      if (selEl && selEl !== el) selEl.classList.remove('md-sel-block')
      selEl = el
      if (el) {
        el.classList.add('md-sel-block')
        positionEditBtn(el)
        ebtnOn.value = true
      }
    }
    function clearBlockSel() {
      if (selEl) selEl.classList.remove('md-sel-block')
      selEl = null
      landingSel.value = null
      ebtnOn.value = false
    }

    // ✎ 定位：offsetTop/offsetLeft 的 offsetParent 即 #preview（内层 static 透明）；
    // 代码块让位复制钮——落其左侧并排不叠（spec §3.3）
    function positionEditBtn(el) {
      const btn = ebtnEl.value
      const stage = previewHtmlEl.value
      if (!btn || !stage) return
      let right = Math.max(0, stage.clientWidth - el.offsetLeft - el.offsetWidth + 4)
      const copyBtn = el.querySelector ? el.querySelector('.code-copy-btn') : null
      if (copyBtn) right += (copyBtn.offsetWidth || 44) + 8
      btn.style.top = Math.max(0, el.offsetTop - 30) + 'px'
      btn.style.right = right + 'px'
    }

    function onEditBtnClick() {
      // 点了就落位（spec §2.3 无状态限定）：hover 预览态（仅 selEl）同样执行（终审 Important 1）
      const s = landingSel.value ?? (selEl && selEl.isConnected ? { el: selEl, isCell: false, td: null } : null)
      if (!s || !s.el || !s.el.isConnected) return clearBlockSel() // el 失效竞态 → 静默作废（spec §5）
      if (s.isCell && s.td && s.td.isConnected) {
        landCell(s.td)
      } else {
        landOn(+s.el.dataset.srcLine, +s.el.dataset.srcLineEnd)
      }
      clearBlockSel()
    }

    // 操作意图而非编辑意图 → 不落位不进选中（2026-11-09 定稿豁免全集继承 + ✎ 自身；
    // task list checkbox（disabled input）浏览器不派发 pointerup，天然豁免）
    function exemptTarget(t) {
      if (!t.closest) return false
      if (t.closest('[data-fm-toggle]')) return true
      const a = t.closest('a')
      if (a && (a.hasAttribute('data-vault-path') || a.hasAttribute('target'))) return true
      if (t.closest('.code-copy-btn, #block-edit-btn')) return true
      return false
    }

    function onPreviewPointerDown(e) {
      if (e.pointerType !== 'touch') { downPt = null; frameLanded = false; return }
      downPt = { x: e.clientX, y: e.clientY, t: Date.now() }
    }

    function onPreviewPointerUp(e) {
      if (!state || props.mode !== 'preview') return
      if (!e.target.closest) return
      // 注：豁免目标（活链/✎ 等）早退不置 lastTouchAt——其合成鼠标事件同命中 exempt，链条自洽；新增豁免项须两侧核对
      if (exemptTarget(e.target)) return
      if (e.pointerType === 'touch') {
        lastTouchAt = Date.now()
        // 非 tap（长按/滚动）→ no-op：手势完整归还原生（Android 选词放大镜不受扰）
        // pointercancel「即弃」由每次 pointerdown 重置 downPt 等效覆盖（滚动/取消后的 up 必伴新 down 或 downPt 过期）
        if (!downPt) return
        const moved = Math.hypot(e.clientX - downPt.x, e.clientY - downPt.y)
        if (Date.now() - downPt.t > TAP_MAX_MS || moved > TAP_MAX_DX) return
        const b = e.target.closest('[data-src-line]')
        if (!b) { clearBlockSel(); return } // 点空白 = 取消选中
        const tdEl = e.target.closest('td, th')
        applyBlockSel(b)
        landingSel.value = { el: b, isCell: !!tdEl, td: tdEl }
        return
      }
      // 触摸后的合成鼠标事件屏蔽（双触发防护）
      if (e.pointerType === 'mouse' && Date.now() - lastTouchAt < TOUCH_MOUSE_GUARD_MS) return
      if (e.button !== 0) return
      // 非空选区 → 框选跨块映射（旧 mouseup 逻辑原样迁移；格内拖选经 anchor/focus closest
      // 自然落整表 wrapper，§5.1 合并语义不变）
      const sel = window.getSelection()
      if (sel && !sel.isCollapsed && sel.toString()) {
        const node = n => (n ? (n.nodeType === 1 ? n : n.parentElement) : null)
        const aEl = node(sel.anchorNode), fEl = node(sel.focusNode)
        const sA = aEl && aEl.closest ? aEl.closest('[data-src-line]') : null
        const sF = fEl && fEl.closest ? fEl.closest('[data-src-line]') : null
        let l1 = null, l2 = null
        if (sA && sF) {
          const all = Array.from(previewHtmlEl.value.querySelectorAll('[data-src-line]'))
          let i = all.indexOf(sA), j = all.indexOf(sF)
          if (i > j) { const tmp = i; i = j; j = tmp }
          let mn = Infinity, mx = -Infinity
          for (let k = i; k <= j; k++) { mn = Math.min(mn, +all[k].dataset.srcLine); mx = Math.max(mx, +all[k].dataset.srcLineEnd) }
          l1 = mn; l2 = mx
        }
        if (!l1) {
          const b = e.target.closest('[data-src-line]')
          if (!b) return // §2.3：无映射 → 静默
          l1 = +b.dataset.srcLine; l2 = +b.dataset.srcLineEnd
        }
        clearBlockSel()
        window.getSelection().removeAllRanges()
        frameLanded = true // 同手势后续 dblclick 直接让位（终审 Important 2）
        landOn(l1, l2)
        return
      }
      // 空选区单击 → sticky 选中（不再落位；执行入口 = ✎ 或双击）
      const b = e.target.closest('[data-src-line]')
      if (!b) { clearBlockSel(); return }
      const tdEl = e.target.closest('td, th')
      applyBlockSel(b)
      landingSel.value = { el: b, isCell: !!tdEl, td: tdEl }
    }

    // 桌面 hover 瞬时预览（spec §3.2）：不产生 sticky；sticky 优先——已有选中块时 hover 不移动 ✎
    let hoverOutTimer = null
    function onPreviewHoverIn(e) {
      if (Date.now() - lastTouchAt < TOUCH_MOUSE_GUARD_MS) return
      if (!e.target.closest) return
      if (e.target.closest('#block-edit-btn')) { // 移入 ✎ 本体：不收（撤销在途定时器）也不翻转态
        if (hoverOutTimer) { clearTimeout(hoverOutTimer); hoverOutTimer = null }
        return
      }
      if (exemptTarget(e.target)) return
      if (landingSel.value) return
      const b = e.target.closest('[data-src-line]')
      if (!b) return // 穿空隙/空白：hoverOut 挂的收起定时器必须存活（终审 Critical 1）
      if (hoverOutTimer) { clearTimeout(hoverOutTimer); hoverOutTimer = null } // 块间切换：先撤再亮
      applyBlockSel(b) // 仅视觉（landingSel 保持 null）
    }
    function onPreviewHoverOut(e) {
      if (e && e.relatedTarget && e.relatedTarget.closest && e.relatedTarget.closest('#block-edit-btn')) return // 移入 ✎ 本体不收
      if (hoverOutTimer) clearTimeout(hoverOutTimer)
      hoverOutTimer = setTimeout(() => {
        hoverOutTimer = null
        if (!landingSel.value) clearBlockSel()
      }, 120)
    }

    function onPreviewDblClick(e) {
      if (!state || props.mode !== 'preview') return
      if (Date.now() - lastTouchAt < TOUCH_MOUSE_GUARD_MS) return // 触摸双击选词归原生
      if (frameLanded) return // 本手势已由框选路径落位（词选 cell=整表，spec §2.1 冻结口径）
      if (!e.target.closest) return
      if (exemptTarget(e.target)) return
      const sel = window.getSelection()
      if (sel && !sel.isCollapsed && sel.toString()) return // 词选非空 = pointerup 框选路径已落位
      const td = e.target.closest('table td, table th')
      if (td) {
        landCell(td) // 空 cell 零宽落格；嵌套表无映射 → landCell 内部静默（继承 §5.1）
        clearBlockSel()
        return
      }
      const b = e.target.closest('[data-src-line]')
      if (!b) return // §2.3 静默
      landOn(+b.dataset.srcLine, +b.dataset.srcLineEnd)
      clearBlockSel()
    }

    // TOC 跳转/scrollspy 用的元素引用（P4-3）：previewEl / editorEl 即本组件 ref；
    // scroller = 文档滚动容器（app.js .doc-enter 内的 .flex-1.overflow-y-auto，#preview 的最近
    // overflow-y:auto 祖先——与 getScrollerEl 同源，即本组件下方定义的同一函数）
    function getScrollerEl() {
      let n = previewEl.value ? previewEl.value.parentElement : null
      while (n) {
        const ov = getComputedStyle(n).overflowY
        if (ov === 'auto' || ov === 'scroll') return n
        n = n.parentElement
      }
      return previewEl.value ? previewEl.value.parentElement : null
    }

    return { editorEl, previewEl, previewHtmlEl, ebtnEl, docWrapEl, localContent, renderedHtml, skelOn, docReadonly, onInput, onPreviewClick: onCodeCopyClick, onPreviewPointerDown, onPreviewPointerUp, onPreviewDblClick, landingSel, clearBlockSel, onEditBtnClick, ebtnOn, onPreviewHoverIn, onPreviewHoverOut, triggerPageTurn, getScrollerEl }
  },
  template: `
    <div ref="docWrapEl" class="doc-wrap max-w-[var(--col-measure)] mx-auto min-h-full flex flex-col" :aria-busy="skelOn">
      <!-- 骨架屏（backlog #20）：标题条 + brass 细线 + 3 组段落灰条，与 680px 列 / 16px·1.75
           行节奏同刻度——正文落地零跳版；置于 textarea 之前（#preview flex-1 空态会占满，
           骨架须在前才落阅读起点）。两分支律见 setup skelOn 注 -->
      <div v-show="skelOn" class="doc-skel" aria-hidden="true">
        <span class="sk-bar sk-title"></span>
        <div class="doc-skel-rule"></div>
        <div class="doc-skel-grp">
          <span class="sk-bar" style="width:96%"></span>
          <span class="sk-bar" style="width:91%"></span>
          <span class="sk-bar" style="width:84%"></span>
        </div>
        <div class="doc-skel-grp">
          <span class="sk-bar" style="width:97%"></span>
          <span class="sk-bar" style="width:88%"></span>
          <span class="sk-bar" style="width:93%"></span>
          <span class="sk-bar" style="width:58%"></span>
        </div>
        <div class="doc-skel-grp">
          <span class="sk-bar" style="width:92%"></span>
          <span class="sk-bar" style="width:76%"></span>
        </div>
      </div>
      <textarea id="editor" ref="editorEl"
        v-show="mode === 'edit'"
        :disabled="docMissing || docReadonly"
        class="w-full flex-1 border-0 bg-transparent resize-none focus:outline-none"
        placeholder="从左侧选择一个文档…"
        @input="onInput"></textarea>
      <div id="preview" ref="previewEl" v-show="mode === 'preview'"
        class="w-full flex-1" @click="onPreviewClick" @pointerdown="onPreviewPointerDown" @pointerup="onPreviewPointerUp"
        @dblclick="onPreviewDblClick" @mouseover="onPreviewHoverIn" @mouseout="onPreviewHoverOut">
        <div ref="previewHtmlEl" v-html="renderedHtml"></div>
        <button v-if="!docReadonly" id="block-edit-btn" ref="ebtnEl" :class="{ on: ebtnOn }" aria-label="编辑此块" @click="onEditBtnClick">✎</button>
      </div>
    </div>
  `
}
