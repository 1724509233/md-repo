/* codeCopy.js — 代码块「复制」按钮（.code-copy-btn）的事件委托共享实现。
 *
 * 纯前端模块，不依赖 app state。代码块 HTML 由 utils/markdown.js 的 renderer.code
 * 产出（div.code-block > .code-block-header > button.code-copy-btn + pre > code），
 * 正文预览区与 AI 聊天面板共用同一渲染器，故两处消费方共用本处理器：
 *   - EditorPane：预览容器（#preview）上的 @click 委托
 *   - AIChatPanel：消息列表容器（#ai-messages）上的 @click 委托
 *
 * 复制流程：navigator.clipboard.writeText 优先；失败/不支持（非安全上下文等）
 * 走隐藏 textarea + execCommand('copy') 兜底；成功后按钮文本改「✓」、1.5s 还原「复制」。
 * 点击目标不在复制按钮内时立即返回（无副作用），容器上其他交互（反馈钮等）不受影响。
 */

/**
 * 事件委托处理器：绑定到任何可能包含 .code-copy-btn 的容器（@click）。
 * @param {MouseEvent} e 容器上的点击事件
 */
export function onCodeCopyClick(e) {
  const btn = e.target.closest('.code-copy-btn')
  if (!btn) return
  const pre = btn.closest('.code-block').querySelector('pre code')
  if (!pre) return
  const text = pre.textContent
  function done() {
    btn.textContent = '✓'
    setTimeout(() => { btn.textContent = '复制' }, 1500)
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done))
  } else {
    fallbackCopy(text, done)
  }
}

// clipboard 不可用兜底：隐藏 textarea + execCommand('copy')（模块私有，勿外部引用）
function fallbackCopy(text, done) {
  const ta = document.createElement('textarea')
  ta.value = text
  ta.style.position = 'fixed'
  ta.style.opacity = '0'
  document.body.appendChild(ta)
  ta.select()
  try { document.execCommand('copy') } catch (e) { }
  document.body.removeChild(ta)
  done()
}
