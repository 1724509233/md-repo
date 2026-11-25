/* 提案类型 chip 图标（单色线条，stroke: currentColor；未知/存量退役类型回退时钟）。
   自 MemoryConsole 迁出（plan 2026-11-25-proposals-page T3）——MonitorPage 与
   ProposalsPage 共用的单源；MemoryConsole 退役（T4）后此文件为唯一出处。 */
export const TYPE_ICONS = {
  entity_index: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 6h16M4 12h16M4 18h10"/></svg>',
  relatedness: '<svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="5" cy="12" r="2.5"/><circle cx="19" cy="12" r="2.5"/><path d="M7.5 12h9"/></svg>',
  summary: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M8 5h11M8 12h11M8 19h11"/><path d="M3.5 5l1 1 2-2M3.5 12l1 1 2-2M3.5 19l1 1 2-2"/></svg>',
  errata: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M17 3a2.8 2.8 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z"/></svg>',
  reminder: '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M6 9a6 6 0 1 1 12 0c0 5 2 6 2 6H4s2-1 2-6"/><path d="M10 19a2 2 0 0 0 4 0"/></svg>'
}
export const TYPE_ICON_DEFAULT = '<svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>'

/* 类型中文名（队列卡 tchip / 详情 meta 单源；预览稿文案：词条/摘要/勘误/关联/提醒） */
export const TYPE_ZH = {
  entity_index: '词条',
  relatedness: '关联',
  summary: '摘要',
  errata: '勘误',
  reminder: '提醒',
}
export const TYPE_ZH_DEFAULT = '提案'
