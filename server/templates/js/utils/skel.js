/* 骨架屏阈值门（backlog #20「加载时空白优化为骨架屏」）：
   loading 持续 delayMs 才让骨架「显形」——LAN 快响应（< 门限）不闪灰条，
   慢场景（首启建索引 / 大文档 / 聚合查询）照常由骨架接管。loading 结束即收
   （门未触发过则 show 恒 false，零残留）。
   依赖 Vue 全局（CDN 应用，与组件 `const { ref } = Vue` 同源）；须在 setup()
   内调用（watch 与 scope 清理都依赖组件上下文）。
   消费方：EditorPane（文档打开）/ Home（G2–G4）/ FileTree / TrashPanel /
   DocRelated / ProposalsPage——灰条几何各归各面（style.css 骨架屏共享基元分节）。 */
const { ref, watch, getCurrentScope, onScopeDispose } = Vue

export const SKEL_GATE_MS = 200

export function useSkeletonGate(busy, delayMs = SKEL_GATE_MS) {
  const show = ref(false)
  let timer = null
  watch(busy, (v) => {
    clearTimeout(timer)
    if (v) timer = setTimeout(() => { show.value = true }, delayMs)
    else show.value = false
  }, { immediate: true })
  if (getCurrentScope()) onScopeDispose(() => clearTimeout(timer))
  return show
}