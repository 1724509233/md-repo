/* 机器区首段谓词（display-only + UI 写 affordance 抑制）：
 * 词表与服务端 MachineZoneGate / VAULT_GATES 对齐——顶层 index/（运行时生成区）
 * + 顶层点前缀目录（.sync/.trash 等系统区）。硬门在服务端：web 写路由
 * （manage/upload/save/trash restore 目标）对机器区首段路径 403，本模块只做
 * 回显判定与前端入口抑制，不改写、不拦截（403 是深链/直连 API 的兜底）。
 * 口径与 privacy.js 同形：反斜杠规范化 + ASCII 大小写不敏感，首段命中
 * （区内嵌套子项一并命中 = 弱色调/只读继承；深层同名目录不误伤）。 */

function normalize(path) {
  return String(path || '').replace(/\\/g, '/')
}

/** 机器区 = 首段为 index 或点前缀（区内嵌套子项一并命中） */
export function isMachineZone(path) {
  const first = normalize(path).split('/')[0].toLowerCase()
  return first === 'index' || first.startsWith('.')
}

/** 机器区根行 = 路径本身就是机器区首段目录（锁 glyph 只挂根行本体，
 * 子级仅继承弱色调不逐行挂锁——同 privacy isPrivacyDirHit 口径） */
export function isMachineZoneRoot(path) {
  const p = normalize(path)
  if (p === 'index') return true
  const first = p.split('/')[0]
  return first.startsWith('.') && p === first
}