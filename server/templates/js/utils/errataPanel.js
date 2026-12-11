/* errataPanel.js — 修订历史面板（web 消费面，spec 2026-12-09 §5 开问 4 留壳改造）。
 *
 * 卡视图退役（plan 2026-12-10 T14）：面板壳保留（<details class="errata-panel">，
 * 黄铜左沿 + summary 折叠头，默认折叠），内容改造为**只读修订时间线**——数据源 =
 * 端点 GET /api/errata（proposals + change_log 权威源，非 errata_index）。
 * 旧卡模型的按节散布注入 / 锚匹配 / 卡 body 渲染 / 卡侧回程 chip 全数随卡退役。
 *
 * 注入位 = **文首**（裁决 C）：首个标题（h1–h6 文档序）后、正文内容前；无标题 →
 * 文首（afterbegin）。单面板/文档（旧模型 = 按节多面板）。
 *
 * 注入时机：预览 DOM 后处理（renderMarkdown+DOMPurify 之后、writeSrcLineMapping
 * 之后——面板在顶层 token 计数之外，选区→源码映射 / TOC / 块选中零扰；面板自身
 * 无 data-src-line → 不参与 ✎ 落位）。
 *
 * XSS 纪律：面板 = 纯 chrome + 机械字段（date/section/summary/status 皆端点
 * 投影值，summary 溯源提案 title/justification = 用户可控源）——动态值一律
 * escapeHtml，本模块零裸插值零 innerHTML。唯一链接 = #id → #prop/<id>（提案页
 * 深链，原生 hash 导航零 JS 依赖——app.js hashchange 已承接 #prop/ 族）；href
 * 只认整数 id（Number.isInteger 门，恶意 id 串零链接产出）。
 *
 *  display-only：零 fetch、零 api import（数据经调用方注入参数到达）。
 */

import { escapeHtml } from './markdown.js'

// 全时间戳（tooltip，Q5：date 显 YYYY-MM-DD、title 挂全时刻）：本地时区
// YYYY-MM-DD HH:MM:SS（LAN 单机口径，服务端/浏览器同时区）。ts 非有限正数 →
// ''（调用方降格无 title——绝不造时间）。
function fmtFullTs(ts) {
  if (typeof ts !== 'number' || !isFinite(ts) || ts <= 0) return ''
  const d = new Date(ts * 1000)
  if (isNaN(d.getTime())) return ''
  const p = n => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` +
    `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

/**
 * 单条目 HTML（时间线行）：左圆点 + 右内容（meta 行 + 一行摘要）。
 * meta 行 = date · 节「X」· #id（+ repo_pending 弱徽标「待仓库修订」，Q4）；
 * 降格三态（绝不造值）：date 缺 → 「日期未知」；section 缺 → 无节 chip；
 * id 非整数 → 无链接。tooltip = 全时间戳（fmtFullTs，Q5）。
 * @param {unknown} rev - 端点 revisions 条目
 * @returns {string} 安全 HTML
 */
function revItemHtml(rev) {
  const r = (rev && typeof rev === 'object') ? rev : {}
  const date = typeof r.date === 'string' ? r.date.trim() : ''
  const section = typeof r.section === 'string' ? r.section.trim() : ''
  const summary = typeof r.summary === 'string' ? r.summary.trim() : ''
  const id = Number.isInteger(r.id) ? r.id : null
  const meta = [`<span class="rev-date">${date ? escapeHtml(date) : '日期未知'}</span>`]
  if (section) meta.push(`<span class="rev-sec">节「${escapeHtml(section)}」</span>`)
  if (id !== null) meta.push(`<a class="rev-id" href="#prop/${id}">#${id}</a>`)
  const badge = r.status === 'repo_pending'
    ? '<span class="rev-badge">待仓库修订</span>'
    : ''
  const full = fmtFullTs(r.ts)
  const titleAttr = full ? ` title="${escapeHtml(full)}"` : ''
  return '<div class="rev-item">' +
    '<span class="rev-dot" aria-hidden="true"></span>' +
    '<div class="rev-main">' +
    `<div class="rev-meta"${titleAttr}>${meta.join(' · ')}${badge ? ' ' + badge : ''}</div>` +
    (summary ? `<div class="rev-sum">${escapeHtml(summary)}</div>` : '') +
    '</div></div>'
}

/**
 * 构建修订历史面板 HTML（单面板合并时间线，裁决 C/Q2）。
 * 形态：原生 details/summary = 默认折叠（无 open 属性）+ 零 JS + 可访问。
 * 头 = chev ▸ + 「修订历史」+ 「· N 条」；体 = 倒序时间线（端点定序，消费方
 * 不重排）。空列表/非数组 → 空串（零面板——「无修订 → 不注入」语义的构造面）。
 * @param {unknown} revisions - 端点 {revisions:[...]} 的数组（倒序）
 * @returns {string} 安全 HTML（空 = 不注入）
 */
export function buildRevisionPanelHtml(revisions) {
  const list = Array.isArray(revisions) ? revisions : []
  if (!list.length) return ''
  const items = list.map(revItemHtml).join('')
  return '<details class="errata-panel">' +
    '<summary class="errata-head"><span class="errata-chev" aria-hidden="true">▸</span>' +
    '<span class="rev-title">修订历史</span>' +
    `<span class="rev-count">· ${list.length} 条</span></summary>` +
    '<div class="rev-list">' + items + '</div>' +
    '</details>'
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
 * 注入修订历史面板（裁决 C 文首）：首个标题（h1–h6 文档序）后 afterend；
 * 无标题 → 文首 afterbegin。空列表/非数组 → 零注入零 DOM 触碰（早退在
 * querySelector 前——「无修订 → 不注入面板」的干净语义）。单面板：旧卡模型
 * 的按节多面板注入随卡退役。
 * @param {HTMLElement} container - 预览 v-html 内层元素
 * @param {Array<{id?: number, date?: string, ts?: number, section?: string,
 *               summary?: string, status?: string}>} revisions - 倒序时间线
 */
export function injectRevisionPanel(container, revisions) {
  if (!container || !Array.isArray(revisions) || !revisions.length) return
  const html = buildRevisionPanelHtml(revisions)
  if (!html) return
  const first = container.querySelector('h1, h2, h3, h4, h5, h6')
  if (first) {
    first.insertAdjacentHTML('afterend', html)
  } else {
    container.insertAdjacentHTML('afterbegin', html)
  }
}