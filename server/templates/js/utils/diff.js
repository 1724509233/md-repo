/* diff.js — 勘误「修订对比」：行级 LCS diff + 变更行内词级 diff。
 *
 * 用户拍板 2026-12-26：unified diff 默认（单栏、源文本）+ 渲染 toggle + 词级高亮 +
 * 铜印校对配色（灰墨删/黄铜增，弃红绿）。消费方 = ProposalsPage.js 勘误详情
 * 「修订对比」块 + AIChatPanel.js edit_doc 详情；
 * 样式落 style.css pp-cmp-* / pp-diff-*（铜印 wash 参考值见该分节）。
 *
 * 零依赖纯函数（无框架、无浏览器 API，node 可直载跑行为测试，仿 homeVoice 先例）。
 *
 * 契约：
 *   - 对比对象 = 剥标题行后的双侧节正文（curBody/revBody——stripHeadingLine 判据同
 *     后端 revised_carries_heading；执行器直改只换正文，标题进 diff 会被误显成删除）。
 *   - 行级 LCS（后缀 DP + 前向回溯，tie 先删——删除在前展示）；cell 数超 LCS_DP_MAX
 *     → 退化为全删 + 全增（千余行节是病态形态，宁欠勿错；演进位 = 分块 LCS）。
 *   - 词级只用于「变更行对」：同一变更块内 del[i] ↔ ins[i] 按序配对，
 *     tokenize → LCS → 标差异；不配对的行无词级细节（整行标记）。
 *   - 切词：含点数字成整 token（63.0 / v1.2.3 / file.md）、CJK 逐字、CJK 标点与
 *     全角形式逐字、空白 run 合并、其余逐字（u flag：代理对整体计）。
 *   - 输出 HTML 一律 esc() 转义（& < > "，同 markdown.js escapeHtml 口径）；
 *     词级用 <del>/<ins> + class（UA 默认删除线/下划线与设计一致，颜色由 CSS 覆写）。
 */

/* HTML 转义——与 markdown.js escapeHtml 同口径（& < > "）。本模块保持零依赖，
   故本地等价实现（不跨模块共用，避免牵入 markdown 渲染链）。 */
function esc(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}

/* 词级切词：含点数字成整 token（63.0 / v1.2.3 / file.md——表格行 63.0→61.8 一眼看到）；
   CJK 与 CJK 标点/全角形式逐字；空白 run 合并；其余逐字（u flag：emoji 等代理对整体计）。 */
const TOKEN_RE = /[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*|[\u2E80-\u9FFF\u3400-\u4DBF\uF900-\uFAFF\u3000-\u303F\uFF00-\uFFEF]|\s+|[\s\S]/gu

/* LCS DP cell 上限（Int32Array ~4B/cell）：超限 → 行级全删+全增退化、词级返回 null。
   ≈1580×1580；常规勘误节（数百行内）远不及上限。 */
const LCS_DP_MAX = 2500000
/* 词级单行字符上限：超限 → 无词级细节（整行标记）——长行 LCS 内存与意义皆差。 */
const WORD_MAX_CHARS = 1200

function splitLines(text) {
  const t = String(text == null ? '' : text)
  return t === '' ? [] : t.split(/\r\n|\r|\n/)
}

function tokenize(line) {
  return String(line).match(TOKEN_RE) || []
}

/* 后缀 DP：dp[i][j] = LCS(a[i..], b[j..]) 长度；前向回溯产出显示序
   {t:'eq'|'del'|'ins', v} 序列（tie 先删）。调用方守 cell 上限。 */
function lcsOps(a, b) {
  const m = a.length, n = b.length
  const W = n + 1
  const dp = new Int32Array((m + 1) * W)
  for (let i = m - 1; i >= 0; i--) {
    const row = i * W, next = row + W
    for (let j = n - 1; j >= 0; j--) {
      dp[row + j] = a[i] === b[j] ? dp[next + j + 1] + 1
        : Math.max(dp[next + j], dp[row + j + 1])
    }
  }
  const ops = []
  let i = 0, j = 0
  while (i < m && j < n) {
    if (a[i] === b[j]) { ops.push({ t: 'eq', v: a[i] }); i++; j++ }
    else if (dp[(i + 1) * W + j] >= dp[i * W + j + 1]) { ops.push({ t: 'del', v: a[i] }); i++ }
    else { ops.push({ t: 'ins', v: b[j] }); j++ }
  }
  while (i < m) { ops.push({ t: 'del', v: a[i] }); i++ }
  while (j < n) { ops.push({ t: 'ins', v: b[j] }); j++ }
  return ops
}

/**
 * 词级 diff：旧行 → 新行 tokenize → LCS → 合并标序。仅用于「变更行对」
 * （diffLines 内 del[i] ↔ ins[i]）。任一行超 WORD_MAX_CHARS → null
 * （调用方整行标记，无词级细节）。
 * @param {string} oldLine 旧行（删除侧源文本）
 * @param {string} newLine 新行（增加侧源文本）
 * @returns {Array<{t:'eq'|'del'|'ins', text:string}>|null}
 */
export function diffWords(oldLine, newLine) {
  const a = String(oldLine == null ? '' : oldLine)
  const b = String(newLine == null ? '' : newLine)
  if (a.length > WORD_MAX_CHARS || b.length > WORD_MAX_CHARS) return null
  const out = []
  for (const o of lcsOps(tokenize(a), tokenize(b))) {
    const last = out[out.length - 1]
    if (last && last.t === o.t) last.text += o.v
    else out.push({ t: o.t, text: o.v })
  }
  return out
}

/**
 * 行级 diff → 行序。变更块（del/ins 连续 run）内先删后增（unified diff 惯例）；
 * del[i] ↔ ins[i] 按序配对做词级（两行共享同一标序，渲染侧按行投影：
 * del 行取 eq+del、ins 行取 eq+ins——每行读作自身源文本）。
 * 不配对/超上限的行无 words（整行标记）。
 * @param {string} curText 现行文（剥标题节正文）
 * @param {string} revText 修订后全文（剥标题节正文）
 * @returns {Array<{t:'ctx'|'del'|'ins', text:string, words?:Array<{t:string, text:string}>}>}
 */
export function diffLines(curText, revText) {
  const a = splitLines(curText), b = splitLines(revText)
  let ops
  if ((a.length + 1) * (b.length + 1) > LCS_DP_MAX) {
    ops = a.map((v) => ({ t: 'del', v })).concat(b.map((v) => ({ t: 'ins', v })))
  } else {
    ops = lcsOps(a, b)
  }
  const rows = []
  let i = 0
  while (i < ops.length) {
    if (ops[i].t === 'eq') { rows.push({ t: 'ctx', text: ops[i].v }); i++; continue }
    const dels = [], inss = []
    while (i < ops.length && ops[i].t !== 'eq') {
      if (ops[i].t === 'del') dels.push(ops[i].v)
      else inss.push(ops[i].v)
      i++
    }
    const dRows = dels.map((text) => ({ t: 'del', text }))
    const iRows = inss.map((text) => ({ t: 'ins', text }))
    const paired = Math.min(dels.length, inss.length)
    for (let k = 0; k < paired; k++) {
      const w = diffWords(dels[k], inss[k])
      if (w) { dRows[k].words = w; iRows[k].words = w }
    }
    rows.push(...dRows, ...iRows)
  }
  return rows
}

/**
 * Unified diff HTML（单栏）：每行 = 符号列（-/+/·）+ 源文本列（转义）。
 * 词级投影：del 行渲染 eq 平文本 + del 为 <del>（跳 ins token——新内容归 ins 行）；
 * ins 行渲染 eq 平文本 + ins 为 <ins>（跳 del token）。空文本 → 零行 → ''（调用方 v-if 守）。
 * @param {string} curText 现行文（剥标题节正文）
 * @param {string} revText 修订后全文（剥标题节正文）
 * @returns {string} 安全 HTML（全文本转义；仅自产 div/span/del/ins 标签）
 */
export function renderDiffHtml(curText, revText) {
  const rows = diffLines(curText, revText)
  if (!rows.length) return ''
  const parts = ['<div class="pp-diff">']
  for (const r of rows) {
    const sign = r.t === 'del' ? '-' : (r.t === 'ins' ? '+' : '·')
    let src = ''
    if (r.words) {
      for (const w of r.words) {
        if (w.t === 'eq') src += esc(w.text)
        else if (w.t === 'del' && r.t === 'del') src += '<del class="pp-d-wdel">' + esc(w.text) + '</del>'
        else if (w.t === 'ins' && r.t === 'ins') src += '<ins class="pp-d-wins">' + esc(w.text) + '</ins>'
      }
    } else {
      src = esc(r.text)
    }
    const cls = r.t === 'del' ? 'pp-diff-del' : (r.t === 'ins' ? 'pp-diff-ins' : 'pp-diff-ctx')
    parts.push('<div class="pp-diff-row ' + cls + '">'
      + '<span class="pp-diff-sign">' + sign + '</span>'
      + '<span class="pp-diff-src">' + src + '</span></div>')
  }
  parts.push('</div>')
  return parts.join('')
}