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


# ── Task 4：MemoryConsole 整体退役 ────────────────────────────────────────────

def _all_js_texts() -> dict[str, str]:
    """app.js + components/*.js + utils/*.js 全量文本（退役扫面口径）。"""
    out = {"app.js": _app()}
    for p in sorted((JS / "components").glob("*.js")):
        out[p.name] = p.read_text(encoding="utf-8")
    for p in sorted((JS / "utils").glob("*.js")):
        out[p.name] = p.read_text(encoding="utf-8")
    return out


def test_entry_retarget_locks():
    """补钉（Task 4 整删 test_console_shell_mobile_only/test_memory_in_settings 后保活）：
    通知深链双支改道（提案记录/报告文件）、#memory 双点重道、设置 initialTab 挂传、
    fabBadges 分解键——现役行为，回归锁。"""
    app = _app()
    seg = app[app.index("async function openNotif"):app.index("function relativeTime")]
    assert "openProposals(paths[0])" in seg          # proposal_paths → 提案页选中
    assert "openDoc(rpaths[0])" in seg               # report_paths → 报告按文档打开
    assert "openSettingsPage('memory')" not in app
    assert app.count("#memory") >= 2                 # boot + hashchange 双点
    assert ':initial-tab="state.settingsTab"' in app
    assert "memoryAwaiting: badgeParts.value.awaiting" in app
    assert "memoryFailed: badgeParts.value.failed" in app


def test_memory_console_retired():
    """Task 4 退役钉：全 js/ 无 MemoryConsole 符号；app.js 无 memoryOpen/memoryDetail/memoryReport/
    isConsoleMobile/memoryProposals/memoryReports；SettingsPage 无 memory 段；style.css 无 console 面规则。"""
    for name, src in _all_js_texts().items():
        assert "MemoryConsole" not in src, f"{name} 仍含 MemoryConsole 符号"
    app = _app()
    for dead in ("memoryOpen", "memoryDetail", "memoryReport", "isConsoleMobile",
                 "memoryProposals", "memoryReports"):
        assert dead not in app, f"app.js 仍引用 {dead}"
    sp = _comp("SettingsPage.js")
    assert "section === 'memory'" not in sp, "SettingsPage 仍有 memory 段"
    assert "memoryBadge" not in sp, "SettingsPage 仍有 memoryBadge"
    css = (TPL / "style.css").read_text(encoding="utf-8")
    for sel in ("#memory-console", ".console-shell", ".st-pane-memory"):
        assert sel not in css, f"style.css 仍有 {sel} 规则"


def test_naming_sweep_no_memory_word():
    """命名纪律全局扫（spec 2026-11-25）：js/ 全部文本不出现「记忆」二字。
    豁免：MonitorPage.js（「记忆运行时」监控页标题与在页文案，不在本 spec 命名纪律范围）。"""
    for name, src in _all_js_texts().items():
        if name == "MonitorPage.js":
            continue
        assert "记忆" not in src, f"{name} 仍有「记忆」字样"
