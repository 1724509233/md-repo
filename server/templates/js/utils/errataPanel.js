/* errataPanel.js — 勘误折叠面板：web 定向读面注入（spec 2026-12-04 §6.2/§7）。
 *
 * web 消费面 = 文档视图在对应标题后渲染折叠面板（read_doc 内联注入是读面；本模块
 * 是其 web chrome 化，语义对齐 read_doc.py 的 _norm_heading_text / 注入块措辞 /
 * 锚失效降档——搬语义不搬函数名：JS 原生串操作，禁 Python 串 API）。
 *
 * 注入时机：预览 DOM 后处理（renderMarkdown+DOMPurify 之后、writeSrcLineMapping
 * 之后——面板在顶层 token 计数之外，选区→源码映射 / TOC / 块选中零扰；面板自身
 * 无 data-src-line → 不参与 ✎ 落位）。
 *
 * v2（二轮修订，用户反馈）：面板 = 自含内容——body（卡 frontmatter 之后的 raw
 * markdown，契约 v2 新字段）经调用方 renderBody 渲染注入 details 体；body 空 →
 * 回退 verdict 行（v1 形态，兼容后端未落 body 字段期）。链接语境 = 卡目录：
 * baseDir = dirOf(card_path)（卡居 index/errata/，相对链接按卡语境解析；wikilink
 * 依 vaultLinks 口径恒根相对，与当前文档无关）。
 * 「勘误卡」跳转指针已撤（跳卡回不来的死路，二轮反馈）——回程由卡侧 doc-head
 * chip 承接（app.js errataCard + 本模块 isErrataCardPath / parseErrataCardMeta /
 * normHeadingText）。
 *
 * XSS：body 来自 vault 卡文件（用户可控源）→ 只经 renderBody 安全链（EditorPane
 * 接线 = renderMarkdown，marked+DOMPurify 与正文同链），本模块零裸插值零 innerHTML；
 * chrome 与兜底面（section/errata_on/verdict）一律 escapeHtml。面板体标题的
 * id/data-line 注入后剥除（renderMarkdown sec-N 编号每篇重置——不剥则与正文编号
 * 相撞，TOC/锚点 querySelector 按文档序误命中；.errata-panel 标题另经 TOC 构建
 * 与文本兜底扫描排除，见 toc.js）。
 *
 * 卡侧检测（chip 消费面，display-only）：isErrataCardPath（路径门）+
 * parseErrataCardMeta（frontmatter target/section/errata_on 机械解析——卡 =
 * 框架机器写入、身份字段机器保鲜，形态稳定；解析失败/无 target → null = 无 chip）。
 */

import { escapeHtml } from './markdown.js'
import { dirOf } from './vaultLinks.js'

// ATX heading 前缀（read_doc._HEADING_RE `^(#{1,6})\s+(.+)$` 同款形态；`.` 不跨行
// → [^\n]）。section 值自由形态：heading 行形 "## A"、裸文本 "A"、面包屑
// "A > B"（segments heading_path 形态，spec §6.1）→ 剥前缀、取最深段。
const RE_HEADING_PREFIX = /^(#{1,6})\s+([^\n]+)$/

// 卡 frontmatter 身份键（target/section = chip 落点对；errata_on 进 title 提示）。
// 行首键（缩进行不算 frontmatter 顶层键——markdown.js FM_KEY_RE 同口径）；
// 值 = 同行余部（带/不带引号皆收，成对引号剥除——parseFrontmatter 标量同规则）。
const RE_CARD_KEY = /^(target|section|errata_on):[ \t]*(.*)$/

/**
 * heading / section 值 → 归一 heading 文本（机械精确比对，不模糊）——语义对齐
 * read_doc._norm_heading_text（Python 侧）：去首尾空白 → 剥 ATX 前缀 → 取面包屑
 * 最深段（" > " 分割末段）。两侧（section 声明 / 渲染标题 textContent）经同一
 * 函数归一，形态收敛同串（heading 名自带 " > " 时两侧同取最深段，亦收敛）。
 * @param {unknown} raw
 * @returns {string}
 */
export function normHeadingText(raw) {
  let text = String(raw == null ? '' : raw).trim()
  const m = text.match(RE_HEADING_PREFIX)
  if (m) text = m[2].trim()
  const i = text.lastIndexOf(' > ')
  return (i < 0 ? text : text.slice(i + 3)).trim()
}

/**
 * 勘误卡路径门：首段 index（大小写不敏感）+ 次段 errata（字面、大小写敏感）+
 * ≥3 段——与后端 errata._is_errata_card 路径形态同构（彼处另有 .md 门；本侧
 * 内容门交给 parseErrataCardMeta 的 frontmatter 解析）。深层同名目录是用户内容
 * （房规：仅首段命中）；反斜杠归一（machineZone.js 家族口径）。
 * @param {unknown} path
 * @returns {boolean}
 */
export function isErrataCardPath(path) {
  const segs = String(path || '').replace(/\\/g, '/').split('/')
  return segs.length > 2 && segs[0].toLowerCase() === 'index' && segs[1] === 'errata'
}

/**
 * 卡 frontmatter → {target, section, on}（机械精确，零 YAML 语义）：首个 `---`
 * 行开头 → 闭合 `---` 行，块内行首身份键；成对引号值剥引号（单/双）。
 * 无块 / 未闭合 / 无 target（或空值）→ null（未关联卡/解析失败 → chip 侧
 * 优雅降级无 chip，零报错）。键重复 → 后值 wins（机械，不裁决）。
 * @param {unknown} raw - 卡全文（raw 含 --- 块；get_doc 原样返回）
 * @returns {{target: string, section: string, on: string}|null}
 */
export function parseErrataCardMeta(raw) {
  if (typeof raw !== 'string') return null
  const lines = raw.split(/\r\n|\r|\n/)
  if (lines[0].trim() !== '---') return null
  let close = -1
  for (let i = 1; i < lines.length; i++) {
    if (lines[i].trim() === '---') { close = i; break }
  }
  if (close < 0) return null
  let target = '', section = '', on = ''
  for (let i = 1; i < close; i++) {
    const m = lines[i].match(RE_CARD_KEY)
    if (!m) continue
    let v = m[2].trim()
    if (v.length >= 2 && ((v[0] === '"' && v.endsWith('"')) || (v[0] === "'" && v.endsWith("'")))) {
      v = v.slice(1, -1).trim()
    }
    if (m[1] === 'target') target = v
    else if (m[1] === 'section') section = v
    else on = v
  }
  if (!target) return null   // 无 target = 未关联卡 → 无 chip（spec §6.1 warn+skip 同语义）
  return { target, section, on }
}

/**
 * 渲染后预览 DOM 中找 section 的锚标题：文档序扫 h1–h6，两侧归一后机械比对，
 * 同名首个 wins（确定性，对齐读侧）。面板体内标题不做锚（卡内容 ≠ 文档节——
 * 同锚多卡叠放时先注入面板的标题不得劫持后卡的锚匹配）。空 section（文档级
 * 勘误）→ null（本无锚可声明，调用方落文末且无标注）；找不到 → null（锚未
 * 定位，节改名/删除）。
 * @param {HTMLElement} container - 预览 v-html 内层元素
 * @param {string} section - errata 行的 section 声明
 * @returns {HTMLElement|null}
 */
export function findSectionHeading(container, section) {
  const want = normHeadingText(section)
  if (!want) return null
  const heads = container.querySelectorAll('h1, h2, h3, h4, h5, h6')
  for (const h of heads) {
    // 面板体标题排除（closest 缺失的 stub 容器直通——node 探针无 DOM closest）
    if (h.closest && h.closest('.errata-panel')) continue
    if (normHeadingText(h.textContent) === want) return h
  }
  return null
}

/**
 * 构建单面板 HTML。动态值安全纪律：chrome 面（section/errata_on/verdict 兜底）
 * 全 escapeHtml（vault 卡文件用户可控源）；body 面 = 调用方 renderBody 输出
 * （安全链渲染产物，本模块不裸插值）。
 * 形态：原生 details/summary = 默认折叠（无 open 属性）+ 零 JS + 可访问。
 * 头 = 「⚠️ 已确权勘误（效力先于正文）」+ 节名/锚降档标注 + 日期（null →
 * 「日期未知」，spec §5/§7 降格文案，绝不造日期）；体 = 卡全文（body 渲染
 * 落点，v2 自含）或 verdict 行兜底（v1 形态）；尾 = 无（v2 撤卡跳转指针）。
 * @param {{section?: string, errata_on?: string|null, card_path?: string, verdict?: string[], body?: string}} entry
 * @param {boolean} anchored - 锚命中标题；false + 非空 section = 锚未定位（落文末
 *   + 标注），false + 空 section = 文档级勘误（落文末、无标注）
 * @param {{files?: Array<{path:string}>|null, renderBody?: function}} [env] -
 *   渲染环境：renderBody(bodyText, ctx) → 安全 HTML，ctx = {baseDir: 卡目录,
 *   files}（链接语境按卡——baseDir = dirOf(card_path)）；缺 env / body 空 /
 *   renderBody 空输出 → verdict 行兜底
 * @returns {string} 安全 HTML
 */
export function buildErrataPanelHtml(entry, anchored, env) {
  const e = (entry && typeof entry === 'object') ? entry : {}
  const section = typeof e.section === 'string' ? e.section.trim() : ''
  const on = typeof e.errata_on === 'string' ? e.errata_on.trim() : ''
  const verdict = Array.isArray(e.verdict) ? e.verdict : []
  const card = typeof e.card_path === 'string' ? e.card_path.trim() : ''
  const chips = []
  if (section && !anchored) {
    // 锚降档标注（read_doc 措辞的 web chrome 化：「注入文末」降为面板落位本身）
    chips.push(`<span class="errata-miss">锚点未定位——节 "${escapeHtml(section)}" 已改名或删除</span>`)
  } else if (section) {
    chips.push(`<span class="errata-sec">节「${escapeHtml(section)}」</span>`)
  }
  chips.push(`<span class="errata-date">${on ? escapeHtml(on) : '日期未知'}</span>`)
  // 体路由（v2）：body 非空 → renderBody 安全链渲染（卡语境 ctx）；空/缺 →
  // verdict 行兜底（保行结构，卡裁决节文本照读不加工；兼容后端未落 body 字段期）。
  const envObj = (env && typeof env === 'object') ? env : {}
  const bodyText = typeof e.body === 'string' ? e.body : ''
  let rendered = ''
  if (bodyText.trim() && typeof envObj.renderBody === 'function') {
    const out = envObj.renderBody(bodyText, {
      baseDir: dirOf(card),
      files: Array.isArray(envObj.files) ? envObj.files : null,
    })
    if (typeof out === 'string' && out.trim()) rendered = out
  }
  const body = rendered
    ? '<div class="errata-md">' + rendered + '</div>'
    : (verdict.length
      ? '<div class="errata-body">' +
        verdict.map(v => `<p class="errata-vline">${escapeHtml(v)}</p>`).join('') +
        '</div>'
      : '')
  return '<details class="errata-panel">' +
    '<summary class="errata-head"><span class="errata-chev" aria-hidden="true">▸</span>' +
    '<span class="errata-decl">⚠️ 已确权勘误（效力先于正文）</span>' +
    chips.join('') + '</summary>' + body + '</details>'
}

/**
 * 清空已注入面板（幂等：无面板零操作）。writeSrcLineMapping 前必调——顶层
 * token↔元素计数不得含面板（§9.2 对齐；v-html 重 patch 路径旧面板天然被清，
 * 此处兜「内容未变不 patch」路径）。
 * @param {HTMLElement} container
 */
export function clearErrataPanels(container) {
  if (!container) return
  container.querySelectorAll('.errata-panel').forEach(el => el.remove())
}

/**
 * 剥面板体标题的 sec-N id / data-line（DOM 精确摘除，非串正则——body 代码段
 * 可含字面 `id="sec-N"` 文本，正则会误伤正文）。renderMarkdown 编号每篇重置：
 * 不剥则与正文标题编号相撞（TOC/锚点 querySelector('#sec-N') 按文档序命中，
 * 面板标题可能劫持正文锚）；data-line 指向卡文件行号，对正文编辑态无意义。
 * @param {Element|null} panel - 刚注入的 details 元素
 */
function stripPanelHeadingIds(panel) {
  if (!panel || typeof panel.querySelectorAll !== 'function') return
  panel.querySelectorAll('h1, h2, h3, h4, h5, h6').forEach(h => {
    if (typeof h.removeAttribute === 'function') {
      h.removeAttribute('id')
      h.removeAttribute('data-line')
    }
  })
}

/**
 * 注入面板：锚命中 → 对应标题后（同锚多卡按 errata 序叠放）；未命中/文档级 →
 * 文末（容器尾，errata 序）。数组序 = 后端 (section, card_path) 升序，消费方
 * 不重排（契约：表不承诺次序，端点已定序）。注入即剥面板体标题 id/data-line
 * （stripPanelHeadingIds，见彼注）。
 * @param {HTMLElement} container - 预览 v-html 内层元素
 * @param {Array<{section?: string, errata_on?: string|null, card_path?: string, verdict?: string[], body?: string}>} errata
 * @param {{files?: Array<{path:string}>|null, renderBody?: function}} [env] - 渲染环境（透传 buildErrataPanelHtml）
 */
export function injectErrataPanels(container, errata, env) {
  if (!container || !Array.isArray(errata) || !errata.length) return
  const tails = new Map()   // 锚标题 → 最后注入的面板（同锚叠放保序）
  for (const e of errata) {
    const section = (e && typeof e.section === 'string') ? e.section : ''
    const anchor = findSectionHeading(container, section)
    const html = buildErrataPanelHtml(e, !!anchor, env)
    if (anchor) {
      const prev = tails.get(anchor) || anchor
      prev.insertAdjacentHTML('afterend', html)
      const panel = prev.nextElementSibling || null
      stripPanelHeadingIds(panel)
      tails.set(anchor, panel || prev)
    } else {
      container.insertAdjacentHTML('beforeend', html)
      stripPanelHeadingIds(container.lastElementChild)
    }
  }
}