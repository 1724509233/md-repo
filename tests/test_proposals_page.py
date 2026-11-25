"""提案独立页静态钉（spec/plan 2026-11-25-proposals-page）。

前端无 JS 测试运行时——沿用 test_web_ui_audit 的文件扫描法：路由/入口/命名/
键盘集/浮层纪律逐项落钉。行为面（裁决/来源/问管家）的钉随 Task 5-7 增补。
"""
from __future__ import annotations

import pathlib
import re

TPL = pathlib.Path(__file__).resolve().parent.parent / "server" / "templates"
JS = TPL / "js"


def _app():
    return (JS / "app.js").read_text(encoding="utf-8")


def _comp(name: str) -> str:
    return (JS / "components" / name).read_text(encoding="utf-8")


# ── Task 3：路由挂载 + 入口改道 ──────────────────────────────────────────────

def test_view_value_and_routing():
    app = _app()
    assert re.search(r"function openProposals\(", app), "openProposals 未定义"
    assert "state.view === 'proposals'" in app           # 模板门
    assert app.count("'#prop'") >= 2                     # boot + hashchange 双支
    assert "openProposals" in app


def test_legacy_memory_hash_retires_to_proposals():
    """老 #memory 深链（书签/旧通知）→ 提案页；设置页记忆段入口死亡。"""
    app = _app()
    assert "openSettingsPage('memory')" not in app
    m = re.search(r"location\.hash === '#memory'\)\s*\{[^}]*\}", app)
    assert m and "openProposals" in m.group(0)


def test_g4_entry_retargeted():
    home = _comp("Home.js")
    assert "emit('open-proposals')" in home
    assert "open-memory" not in home
    app = _app()
    assert "@open-proposals=\"openProposals()\"" in app


def test_fab_proposals_entry_and_badge_move():
    fab = _comp("FabMenu.js")
    assert re.search(r"\{ id: 'proposals'[^}]*badgeKey: 'memory'", fab), \
        "proposals 子钮须带 memory 徽标键"
    assert fab.count("badgeKey: 'memory'") == 1          # badge 单点，不得双显
    assert re.search(r"\{ id: 'settings'[^}]*badgeKey: null", fab), \
        "settings 子钮须摘徽标"


def test_mobile_rail_entry_retargeted():
    app = _app()
    start = app.index('<aside class="sidebar-shell')
    seg = app[start:app.index("</aside>", start)]
    assert 'aria-label="提案页"' in seg
    assert '@click="openProposals()"' in seg
    assert "onMemoryRailClick" not in seg


def test_home_gate_excludes_proposals_view():
    app = _app()
    m = re.search(r"<Home v-if=\"([^\"]+)\"", app)
    assert m and "proposals" in m.group(1)
    m2 = re.search(r'v-show="!!state\.currentPath && ([^"]+)"', app)
    assert m2 and "proposals" in m2.group(1)


def test_proposals_page_naming_discipline():
    """命名纪律（用户拍板）：提案页模板不出现「记忆」。"""
    src = _comp("ProposalsPage.js")
    assert "记忆" not in src


def test_typeicons_moved_to_shared_util():
    util = (JS / "utils" / "typeIcons.js").read_text(encoding="utf-8")
    assert "TYPE_ICONS" in util and "TYPE_ICON_DEFAULT" in util
    assert "../utils/typeIcons.js" in _comp("MonitorPage.js")
    assert "../utils/typeIcons.js" in _comp("ProposalsPage.js")


def test_component_registered():
    app = _app()
    assert "import { ProposalsPage }" in app
    assert "app.component('ProposalsPage'" in app


def test_queue_keyboard_only_jk():
    """键盘集（Task 3 列表侧）：j/k 换卡；浮层/输入态让位守卫在位。"""
    src = _comp("ProposalsPage.js")
    assert re.search(r"case 'j'|=== 'j'", src) and re.search(r"case 'k'|=== 'k'", src)
    assert "preventScroll" in src  # 焦点操作沿键盘铁律（卡片滚动不劫持视口）


def test_queue_card_visual_parity():
    """卡面 = 设计稿口径（用户目检 2026-11-25 指出骨架与稿差距后的对齐钉）：
    类型 chip（图标+中文单源 TYPE_ZH）、actor、状态 pill、时间等宽右位、衬线标题。"""
    src = _comp("ProposalsPage.js")
    assert "TYPE_ZH" in src, "类型中文名未接单源"
    for cls in ("pp-tchip", "pp-actor", "pp-spill", "pp-time"):
        assert cls in src, f"卡面缺 {cls}"
    assert "pp-card-meta" not in src, "状态文本拼接行应退役（状态进 pill）"
    css = (TPL / "style.css").read_text(encoding="utf-8")
    for cls in (".pp-tchip", ".pp-actor", ".pp-spill", ".pp-time", ".pp-card-title"):
        assert cls in css, f"style.css 缺 {cls}"
    assert ".pp-card-title {" in css and "var(--serif)" in css
