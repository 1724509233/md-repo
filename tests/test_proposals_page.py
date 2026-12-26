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
    """app.js + api.js + components/*.js + utils/*.js 全量文本（退役扫面口径）。
    api.js 曾漏出扫面集（2026-11-26 终审 S5：钉面有洞比违例更危险）。"""
    out = {"app.js": _app(),
           "api.js": (TPL / "js" / "api.js").read_text(encoding="utf-8")}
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
    assert "openProposals(firstId)" in seg         # proposal_ids → 提案页选中（旧行 relpath 串不产深链）
    assert "openDoc(rpaths[0])" in seg               # report_paths → 报告按文档打开
    assert "openSettingsPage('memory')" not in app
    assert app.count("#memory") >= 2                 # boot + hashchange 双点
    assert ':initial-tab="state.settingsTab"' in app
    assert "memoryAwaiting: badgeParts.value.awaiting" in app
    assert "memoryFailed: badgeParts.value.failed" in app


def test_memory_console_retired():
    """Task 4 退役钉：全 js/ 无 MemoryConsole 符号；app.js 无 memoryOpen/memoryDetail/memoryReport/
    isConsoleMobile/memoryReports（设置弹窗接线族）；SettingsPage 无 memory 段；style.css 无 console 面规则。
    注意 memoryProposals 不在退役名单——它是 MonitorPage 异常清单/采纳提案卡面的存活数据源
    （2026-11-26 终审 M1：退役钉口径曾把「清接线」写成「断数据供给」，静默回归的教训）。"""
    for name, src in _all_js_texts().items():
        assert "MemoryConsole" not in src, f"{name} 仍含 MemoryConsole 符号"
    app = _app()
    for dead in ("memoryOpen", "memoryDetail", "memoryReport", "isConsoleMobile",
                 "memoryReports"):
        assert dead not in app, f"app.js 仍引用 {dead}"
    assert "memoryProposals" in app and "getMemoryProposals" in app, \
        "pollMemory→state.memoryProposals 供给是 MonitorPage 两卡面命脉，断供=静默回归"
    sp = _comp("SettingsPage.js")
    assert "section === 'memory'" not in sp, "SettingsPage 仍有 memory 段"
    assert "memoryBadge" not in sp, "SettingsPage 仍有 memoryBadge"
    css = (TPL / "style.css").read_text(encoding="utf-8")
    for sel in ("#memory-console", ".console-shell", ".st-pane-memory"):
        assert sel not in css, f"style.css 仍有 {sel} 规则"


def test_naming_sweep_no_memory_word():
    """命名纪律全局扫（spec 2026-11-25）：js/ 全部文本不出现「记忆」二字。
    豁免：① MonitorPage.js（「记忆运行时」监控页标题与在页文案，不在本 spec 命名纪律范围）；
    ② chatRestore.js（context-docs-injection 2026-12-04 §3.3/§3.5-B：`[个人记忆]` 是注入行
    协议标记常量——机器识别柄，四面集合同源钉要求字面量在场，非 UI 命名文案）；
    ③ SettingsPage.js（context-docs-injection 2026-12-04 §3.7：设置页下拉 label
    「记忆与指南注入」逐字拍板——新 spec 明示 UI 文案，本面覆盖 2026-11-25 命名纪律）；
    ④ AIChatPanel.js（context-docs-injection 2026-12-04 §3.5-A：头部徽标文案
    「已注入：个人记忆 · 维护指南」逐字拍板 + tooltip 会话内热更新语义——同③法源）。"""
    exempt = {"MonitorPage.js", "chatRestore.js", "SettingsPage.js", "AIChatPanel.js"}
    for name, src in _all_js_texts().items():
        if name in exempt:
            continue
        assert "记忆" not in src, f"{name} 仍有「记忆」字样"


# ── Task 5：详情面 + 动作胶囊 + 裁决闭环 ─────────────────────────────────────

def test_capsule_exists_and_is_only_shadowed_control():
    """胶囊 = 全页唯一带影控件（spec §10：零影纪律）；z 层 44。"""
    page = _comp("ProposalsPage.js")
    assert "pp-capsule" in page
    css = (TPL / "style.css").read_text(encoding="utf-8")
    m = re.search(r"/\* ═+ 提案独立页[\s\S]*?(?=/\* ═|\Z)", css)
    assert m, "缺提案页 .pp- 分节"
    section = m.group(0)
    assert section.count("box-shadow") == 1, "提案页分节 box-shadow 必须恰好 1（胶囊）"
    cap = re.search(r"\.pp-capsule\s*\{[^}]*\}", section)
    assert cap and "box-shadow" in cap.group(0), "唯一 box-shadow 必须挂在 .pp-capsule"
    assert re.search(r"\.pp-capsule\s*\{[^}]*z-index:\s*44", section)


def test_no_undo_surface():
    """无撤销（spec §4：即发即终）——页面与样式零「撤销」；采纳成功路径只有 toast。"""
    page = _comp("ProposalsPage.js")
    assert "撤销" not in page
    assert "undo" not in page.lower()
    assert "adoptProposal" in page
    assert "showToast" in page


def test_reject_textarea_has_no_enter_semantics():
    """IME 红线：textarea 零 Enter 提交通路；文件内 Enter 键 handler 计数为 0。"""
    page = _comp("ProposalsPage.js")
    assert "@keydown.enter" not in page and "@keyup.enter" not in page
    assert "Enter" not in page, "提案页禁止出现任何 Enter 键语义"
    app = _app()
    esc_seg = app[app.index("if (e.key !== 'Escape') return"):app.index("if (e.key !== 'Escape') return") + 600]
    assert "isComposing" in esc_seg, "全局 Esc 链缺 IME isComposing 守卫"


def test_keyboard_set_is_closed():
    """键盘集封闭（spec §10）：ProposalsPage 的 e.key 字面量只允许 j/k（+ Esc 若出现）。
    修饰键走 e.metaKey/ctrlKey/altKey 判定（非 e.key 字面量），白名单即此三条属性。"""
    page = _comp("ProposalsPage.js")
    keys = set(re.findall(r"e\.key\s*===\s*'([^']+)'", page))
    assert keys <= {"j", "k", "Escape"}, f"键盘集越界: {keys}"


def test_ztable_lists_capsule_band():
    """壳层 z 序表补行：胶囊带 44（握把 40 之上、聊天浮窗 45 之下）。"""
    agents = (TPL.parent.parent / "AGENTS.md").read_text(encoding="utf-8")
    row = [ln for ln in agents.splitlines() if "壳层 z 层序表" in ln]
    assert row and "44" in row[0], "AGENTS.md z 层序表缺 44 行"


def test_detail_and_overlay_flags():
    """浮层旗标命名钉死（Task 6/7 按此消费）+ Esc 链补层（ppReject 最高、ppFilter 在页面层之上）。"""
    app = _app()
    for flag in ("ppFilter", "ppReject", "ppTrail", "ppSrcOverlay"):
        assert f"state.{flag}" in app or flag in app, f"state.{flag} 未就位"
    shell = (JS / "utils" / "shellState.js").read_text(encoding="utf-8")
    assert "'ppReject'" in shell and "'ppFilter'" in shell
    body = shell[shell.index("export function escTarget"):]
    assert body.index("ppReject") < body.index("ppFilter"), "驳回层必须先于筛选层出栈"


def test_mini_queue_collapse_contract():
    """让位契约：详情开 → 队列 112 迷你卡（一次性宽度 + 卡切），禁宽度逐帧过渡。"""
    css = (TPL / "style.css").read_text(encoding="utf-8")
    m = re.search(r"/\* ═+ 提案独立页[\s\S]*?(?=/\* ═|\Z)", css)
    section = m.group(0)
    q = re.search(r"\.pp-queue\s*\{[^}]*\}", section).group(0)
    assert "320px" in q
    mini = re.search(r"\.pp-queue\.mini\s*\{[^}]*\}", section)
    assert mini and "112px" in mini.group(0)
    assert "transition: width" not in section and "transition: max-width" not in section


def test_outside_click_guard_registered():
    """外点守卫红线：pp 浮层 toggle 入口 data-pp-toggle 标记 + 外点监听豁免链同次登记。"""
    page = _comp("ProposalsPage.js")
    assert "data-pp-toggle" in page
    app = _app()
    guard = re.search(r"state\.ppFilter &&[\s\S]{0,400}?data-pp-toggle", app)
    assert guard, "app.js 缺 ppFilter 外点豁免链（.pp-fpop + data-pp-toggle）"


def test_template_calls_are_returned():
    """模板里调用的每个 setup 函数/数据名必须出现在 setup return 表——漏一个 = 整页
    白屏且静态全绿（TrailTime 事故指纹，2026-11-25 T5 目检抓获）。"""
    src = _comp("ProposalsPage.js")
    tpl = src[src.index("template: `"):src.rindex("`")]
    setup = src[:src.index("template: `")]
    ret = setup[setup.rindex("return {"):]
    banned = {"if", "for", "while", "return", "function", "length", "includes", "indexOf",
              "splice", "push", "slice", "reverse", "trim", "toLowerCase", "String", "Number",
              "Object", "JSON", "Math", "min", "max", "Set", "find", "findIndex", "escape",
              "focus", "scrollIntoView", "querySelector", "addEventListener", "removeEventListener",
              "then", "catch", "finally", "keys"}
    used = set(re.findall(r"(?<![\w.$])([a-z$][\w$]*)\s*\(", tpl)) - banned
    missing = {name for name in used if name not in ret and name not in ("v_if",)}
    assert not missing, f"模板调用了未 return 的符号: {missing}"


def test_source_three_layers():
    """来源三层（spec §5，Task 6）：chip 行 / L1 hover 卡（150ms）/ L2 整文档列
    （≥1280 in-flow 380、1024–1279 浮层）/ L3 ⌘click（已删与隐私无通道）。"""
    page = _comp("ProposalsPage.js")
    for tok in ("pp-src-row", "pp-src-col", "pp-l1", "SOURCE_HOVER_MS = 150",
                "source_state", "[隐私]", "renderMarkdown", "data-pp-src-toggle"):
        assert tok in page, f"缺 {tok}"
    assert page.count("emit('open-doc'") == 1
    i = page.index("emit('open-doc'")
    seg = page[max(0, i - 300):i]
    assert "exists" in seg and "privacy" in seg   # L3 守卫：已删/隐私禁开全文
    css = (TPL / "style.css").read_text(encoding="utf-8")
    assert "@media (min-width: 1280px)" in css and "@media (max-width: 1279px)" in css
    assert "380px" in css
    shell = (JS / "utils" / "shellState.js").read_text(encoding="utf-8")
    body = shell[shell.index("export function escTarget"):]
    assert "ppSrcOverlay" in body
    app = _app()
    assert "ppSrcOverlay: state.ppSrcOverlay" in app
    m = re.search(r"ppSrcOverlay[\s\S]{0,300}aiOpen|aiOpen[\s\S]{0,300}ppSrcOverlay", app)
    assert m, "来源浮层与 AI 面板互斥 watch 缺失"


def test_ask_butler_wiring():
    """问管家 + 持久共审（spec §6，Task 7 + 2026-12-22 用户拍板 Bug 2）：钮只负责
    模版句预填（不自动发送）；共审上下文派生自 ppId（ppAskCtx）——提案页在场且选中时
    每次投递带 proposal_id 且不带 doc_path（前端互斥也成立），切换提案随之变，
    失效归 view 门（离提案页/取消选中）；一次性旗标 ppAskId 退役。"""
    page = _comp("ProposalsPage.js")
    assert "buildAskPrefill" in page
    assert "emit('ask'" in page
    assert 'class="pp-act pp-act-ask" disabled' not in page  # 占位 disabled 退役
    api = (TPL / "js" / "api.js").read_text(encoding="utf-8")
    assert "proposal_id" in api
    ai = _comp("AIChatPanel.js")
    assert "proposalId" in ai  # opts 透传路活（终审 S4：禁死选项）
    assert "askConsumed" not in ai  # 一次性清除机制退役（持久共审）
    for ln in ai.splitlines():
        assert not (("proposal_id" in ln or "proposalId" in ln) and "doc_path" in ln), \
            "提案戳与文档上下文不得同构造行（互斥红线）"
    assert "focus({ preventScroll: true })" in ai or "focus({preventScroll:true})" in ai
    app = _app()
    # 持久共审上下文：派生自 ppId + view 门（不另立状态源）；一次性旗标与 askConsumed 清点位退役
    assert "state.view === 'proposals' && state.ppId" in app, "ppAskCtx 派生判据缺（view 门承重）"
    assert ':ask-id="ppAskCtx"' in app, "AIChatPanel ask-id 须绑派生值"
    assert "ppAskId" not in app, "一次性共审旗标 ppAskId 须退役"
    assert "ask-consumed" not in app
    assert "aiPrefillSeq" in app  # 预填流保留（问管家钮仍注入模版句）


def test_review_header_identity():
    """共审头部标识（2026-12-23 用户反馈，Bug 2 追加）：共审生效时聊天面板头部展示
    提案标识（共审 #<id> · <短题>）取代文档路径胶囊；失效回文档路径照旧。纯展示层——
    数据派生自既有 memoryProposals 面（pollMemory 轮询，不另立状态源、不在组件内
    拉取）；sendChat 互斥逻辑不动（钉在 test_ask_butler_wiring）。"""
    app = _app()
    # 派生单源：ppAskCtx 门 + memoryProposals 的 short_title（display_title 三级链）
    assert "const ppAskLabel = computed(" in app
    assert "state.memoryProposals" in app and "p.short_title" in app
    assert "'共审 #'" in app  # 标识形态：共审 #<id>（· 短题；列表未跟上时纯 id 兜底）
    assert ':ask-label="ppAskLabel"' in app, "AIChatPanel ask-label 须绑派生值"
    ai = _comp("AIChatPanel.js")
    assert "askLabel: { type: String, default: '' }" in ai  # prop 就位
    # 共审标识胶囊：生效取代文档胶囊（v-else-if 回退）；图标=审阅类（approve 勾方框），区别于文档字形
    assert 'v-if="askId && askLabel"' in ai
    assert "ICONS_LOCAL.approve" in ai
    assert 'v-else-if="docPath"' in ai
    assert '<span class="ai-doc-path">{{ askLabel }}</span>' in ai  # 同 .ai-doc-path 截断口径


def test_mobile_stack():
    """移动堆栈（S8，spec §2）：≤1023 列表全屏 → 点卡详情全屏推进（transform）→
    返回钮复位；≤1023 无来源列形态（T6 已封 display:none）。"""
    page = _comp("ProposalsPage.js")
    css = (TPL / "style.css").read_text(encoding="utf-8")
    assert "pp-back" in page and 'open: !!state.ppId' in page
    assert "@media (max-width: 1023px)" in css
    blk = css[css.index("@media (max-width: 1023px)"):]
    assert "translateX(100%)" in blk and "translateX(0)" in blk, "堆栈推进必须走 transform（禁宽度逐帧）"
    assert ".pp-back" in blk
    # 来源列在窄屏恒不渲染（display none 收口在同块或 T6 的 1023 块）
    assert "display: none" in blk or "display:none" in blk


def test_review_flag_guards():
    """送审整改回归钉（2026-11-26 S1/S2/S3）+ 持久共审（2026-12-22 用户拍板）：
    浮层/旗标收口必须成钉——「隐形层吃 Esc」是静默回归的唯一防线；共审上下文
    派生自 ppId（view 门），关 AI 面板不再作废它（提案页还在场，共审继续）。"""
    page = _comp("ProposalsPage.js")
    assert "state.ppReject || state.ppSrcOverlay" in page, \
        "j/k 让位守卫须含来源层（开列中换卡=焦点与浮层打架）"
    app = _app()
    assert "state.ppSrcOverlay = false; state.ppFilter = false; state.ppHelp = false" in app, \
        "离提案页必清三旗标（doc/检索面首个 Esc 不吃隐形层）"
    # 持久共审：关 AI 面板 ≠ 共审作废——一次性戳清除 watch 退役；失效归 ppAskCtx view 门
    assert "if (!open) state.ppAskId = null" not in app, \
        "一次性共审戳清除 watch 须退役（持久共审：关面板 ≠ 共审终）"


def test_prop_view_hides_right_dock():
    """用户拍板（2026-11-26）：提案页隐藏右侧文件工具栏（dock）。
    dock 渲染门与气泡栈 has-dock 让位类必须同口径排除 'prop'——
    两处失配即气泡悬空定位。"""
    app = _app()
    gate = "state.view !== 'search' && state.view !== 'proposals'"
    assert app.count(gate) >= 2, \
        "right-dock v-if 与 bubble-peek has-dock 类须同串排除 prop"


def test_ask_prefill_matrix():
    """问管家模版句按类型×状态分叉（2026-11-26 用户拍板）：
    待审态五类型各有问句焦点；非待审态按状态问句 + 类型中文名注入。"""
    page = _comp("ProposalsPage.js")
    assert "ASK_AWAITING" in page and "ASK_BY_STATUS" in page
    # 待审五焦点（各取独特短语）
    for frag in ("矛盾双方引文", "对照来源核对忠实度", "属性归属是否准确",
                 "关联依据是否实质", "事项是否仍成立"):
        assert frag in page, f"待审模版缺焦点：{frag}"
    # 状态六问句 + {t} 注入
    for frag in ("正在处理中", "已落地", "已合并", "已被驳回", "已过期", "处理失败"):
        assert frag in page, f"状态模版缺问句：{frag}"
    assert "replace('{t}'" in page
    # 兜底话术：未知类型/未知状态都落同一条独立成句（不拼接生造句）
    assert "ASK_FALLBACK" in page
    assert "卡在哪一步" in page
    assert page.count("ASK_FALLBACK") >= 3  # 定义 + 两分支引用
    # 中文名单源复用（禁第二张类型名表）
    assert "TYPE_ZH" in page
    assert "buildAskPrefill(detail.value.type, detail.value.status)" in page


def test_ai_panel_identity():
    """AI 面板身份（2026-11-26 用户拍板）：面板标题「AI管家」+ 领结图标
    （ICONS.bowtie 单源）；移动切换钮同领结同名单；旧名「AI 助手」全 js 零残留。"""
    ai = _comp("AIChatPanel.js")
    assert "AI管家" in ai
    # 图标归位 ai-brand 圆圈（sparkle 退役），标题不挂内联图标
    assert 'class="ai-brand">\n          <span v-html="ICONS_LOCAL.bowtie">' in ai
    assert "M12 3l1.9 5.8" not in ai, "sparkle 旧图标须退役"
    assert '<span class="ai-title">AI管家</span>' in ai
    app = _app()
    assert "打开/关闭 AI管家" in app and 'v-html="ICONS.bowtie"' in app
    for name, txt in _all_js_texts().items():
        assert "AI 助手" not in txt, f"{name} 旧名残留"


# ── 详情分型渲染（spec 2026-11-26 §3.6 / §6 钉 12；D7：仅详情抽屉）─────────────

def test_adopt_reject_stays_on_current_detail():
    """裁决后停留当前详情（用户拍板 2026-11-27）：adopt/confirmReject 成功后
    只刷新详情、不移焦——旧 moveFocusNext 在「筛选不含新状态」形态会把焦点
    甩到列表第一条（现场 bug），整个函数随行为废除。"""
    page = _comp("ProposalsPage.js")
    assert "moveFocusNext" not in page
    assert page.count("if (state.ppId === id) loadDetail(id)") == 2


def test_detail_payload_five_type_templates_exist():
    """五型模板分支存在且同链互斥；relatedness 双路径箭头；summary 双 form 徽标；
    errata 按新契约字段集渲染（定位 目标文档→目标节 → 修订对比 → 矛盾→摘录→理由，
    ErrataPayload + 服务端抽取的 section_current；修订对比 = 用户拍板 2026-12-26：
    现行文/修订后全文两块合并，默认 unified diff（diff.js 行级 LCS + 词级高亮）+
    角上 toggle 切回两块渲染，两出口均经 revised_carries_heading 同款判据剥重复首
    标题行；空节出占位；其余块纯文本）。"""
    page = _comp("ProposalsPage.js")
    for t in ("entity_index", "relatedness", "summary", "errata", "reminder"):
        assert f'v-if="renderKind === \'{t}\'"' in page or \
               f'v-else-if="renderKind === \'{t}\'"' in page, f"缺 {t} 模板分支"
    assert 'pp-edge-arrow">↔' in page and "边不分向" in page          # relatedness 无向边（观察向注记）
    assert "pp-form-cache" in page and "pp-form-report" in page     # summary form 徽标
    for tok in ("摘要正文", "断言与依据"):                            # summary 区块
        assert tok in page, f"summary 模板缺 {tok}"
    # errata 阅读顺序：定位（target→section）→ 修订对比（diff/渲染两出口）→
    # 矛盾 → 摘录 → 理由（现行文/修订后全文退居修订对比的渲染视图，pp-cmp-sub 子标签）
    i = -1
    for tok in ("目标文档", "目标节", "修订对比", "矛盾", "摘录", "理由"):
        i = page.index(f'pp-block-t">{tok}', i + 1)
    # errataView 取新字段集（经 viewText 同款处理），退役 candidate 不再读取
    for f in ("target", "section", "section_current", "section_revised"):
        assert f"viewText(p.{f})" in page, f"errataView 缺 {f}"
    # 现行文/修订后全文 → 剥重复首标题行（stripHeadingLine，判据同后端
    # revised_carries_heading：首行标题且归一等于 section 才剥）后走
    # renderMarkdown 渲染（与来源浮层预览同口径）；其余块保持纯文本直出
    assert "function stripHeadingLine" in page
    assert page.count("stripHeadingLine(") == 3                      # 定义 + 现行文/修订后全文两调用（均带 section 判据参）
    assert "stripHeadingLine(cur, sec)" in page and "stripHeadingLine(rev, sec)" in page
    assert "text.indexOf('\\n')" in page and ".test(first)" in page  # ④ 非标题首行 no-op（### 子标题在首行之后，天然保留）
    assert "text.slice(nl + 1)" in page                              # 首行之后原样保留
    assert "/^#{1,6}\\s+/" in page                                   # ① ATX 标题判据（同 errata_span HEADING_RE 口径）
    # 判据收紧（对齐 ac55ca4 revised_carries_heading）：归一同款 norm_heading_text、相等才剥、section 空不剥
    assert "function normHeadingText" in page
    assert "lastIndexOf(' > ')" in page and "text.slice(i + 3)" in page  # ② " > " 最深段归一
    assert "normHeadingText(first) !== normHeadingText(sec)" in page    # ①③ 归一不等 → 不剥
    assert "if (!sec) return text" in page                               # section 空/缺 → 无判据不剥
    assert "renderMarkdown(curBody)" in page and "renderMarkdown(revBody)" in page
    assert 'v-html="errataView.section_current_html"' in page
    assert 'v-html="errataView.section_revised_html"' in page
    assert page.count('class="pp-md" v-if="errataView.') == 2
    # 修订对比（用户拍板 2026-12-26）：合并块 + diff 默认 + toggle + diff.js 消费
    assert 'pp-block-t">修订对比' in page                                     # 合并块标题（与目标文档/目标节同级）
    assert 'pp-cmp-sub">现行文' in page and 'pp-cmp-sub">修订后全文' in page  # 渲染视图子标签
    assert "from '../utils/diff.js'" in page and "renderDiffHtml(curBody, revBody)" in page
    assert "diffHtml: (cur && rev) ? renderDiffHtml(curBody, revBody) : ''" in page  # 任一侧缺 → ''
    assert "const cmpMode = ref('diff')" in page                              # diff 默认
    assert 'pp-cmp-toggle' in page and '@click="cmpMode = ' in page           # 角上 toggle
    assert 'v-html="errataView.diffHtml"' in page                             # diff 视图
    assert 'v-if="errataView.diffHtml" role="group"' in page                  # diffHtml 缺 → toggle 隐
    # diff 不可用回退：v-else 落渲染视图（三态占位随渲染视图原样保留，钉在下文）
    assert 'v-if="cmpMode === \'diff\' && errataView.diffHtml"' in page
    # 空节（剥后空 = 仅标题行）→ pp-dim 占位不进渲染器；缺占位守卫仍基于原文字段
    assert page.count("（空节：仅标题行）") == 2
    assert 'v-else-if="errataView.section_current"' in page
    assert 'v-else-if="errataView.section_revised"' in page
    assert "（缺现行文）" in page and "（缺修订后全文）" in page
    for f in ("target", "section", "contradiction", "rationale"):
        assert f"{{{{ errataView.{f} }}}}" in page, f"{f} 块应保持纯文本直出"
    assert "p.candidate" not in page and "candidate" not in page     # 退役字段零读取
    assert "候选读法" not in page and "候选修正" not in page          # 退役文案零残留
    assert "词条属性" in page and "pp-attrs" in page                 # entity_index 属性表
    assert "提醒内容" in page                                        # reminder 文本块


def test_strip_heading_line_criterion_behavior():
    """stripHeadingLine 判据行为钉（2026-12-23 编排方裁决，对齐 ac55ca4
    revised_carries_heading 契约）——node 抽纯函数实测：① 修订文首行子标题
    （### x，归一不等 section）不剥；② 面包屑 section（"A > B"）× 标题行
    "## B" 归一相等 → 剥；③ 首行标题与 section 不等 → 不剥；④ 非标题首行
    no-op；带标题旧载荷照剥；section 空/缺不剥；单行仅标题 → 空（空节占位
    判据）；级别漂移（## vs ###）归一相等仍剥（归一收敛形态，同后端口径）。"""
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node 不可用")
    page = _comp("ProposalsPage.js")

    def _fn_src(header):
        i = page.index(header)
        j = page.index("{", i)
        depth, k = 1, j + 1
        while depth:
            depth += (page[k] == "{") - (page[k] == "}")
            k += 1
        return page[i:k]

    js = (_fn_src("function normHeadingText") + "\n"
          + _fn_src("function stripHeadingLine") + "\n"
          + """
// ④ 非标题首行 → no-op
if (stripHeadingLine("正文首行\\n## B", "B") !== "正文首行\\n## B") process.exit(4);
// ① 修订文首行子标题（### x，归一不等 section）→ 不剥
if (stripHeadingLine("### 子节点\\n正文", "索引") !== "### 子节点\\n正文") process.exit(1);
// ② 面包屑 section（"A > B"）× 标题行 "## B" → 归一相等 → 剥
if (stripHeadingLine("## B\\n正文", "A > B") !== "正文") process.exit(2);
// ③ 首行标题与 section 不等 → 不剥
if (stripHeadingLine("## 其它\\n正文", "索引") !== "## 其它\\n正文") process.exit(3);
// 带标题旧载荷（首行归一 == section）→ 照剥
if (stripHeadingLine("## 索引\\n正文", "索引") !== "正文") process.exit(5);
// section 空/缺 → 无判据不剥
if (stripHeadingLine("## 索引\\n正文", "") !== "## 索引\\n正文") process.exit(6);
if (stripHeadingLine("## 索引\\n正文", null) !== "## 索引\\n正文") process.exit(7);
// 单行仅标题 → 剥后空（空节占位判据）
if (stripHeadingLine("## 索引", "索引") !== "") process.exit(8);
// 级别漂移（## vs ###）归一相等仍剥（归一收敛形态，非模糊——同后端）
if (stripHeadingLine("### 索引\\n正文", "索引") !== "正文") process.exit(9);
process.exit(0);
""")
    r = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"stripHeadingLine case {r.returncode} failed:\n{r.stderr}"


def test_detail_payload_raw_fallback_kept():
    """未知/退役类型（存量行）保持裸 JSON 兜底：五分支之后 v-else-if payloadText
    收尾（读面容错冻结约束的 UI 对应物）。"""
    page = _comp("ProposalsPage.js")
    i_rem = page.index('v-else-if="renderKind === \'reminder\'"')
    i_raw = page.index('v-else-if="payloadText"', i_rem)
    assert '<pre class="pp-payload">{{ payloadText }}</pre>' in page[i_raw:i_raw + 200]
    assert "renderKind === 'entity_index'" in page[:i_raw]          # 兜底在全部模板之后


def test_detail_payload_defensive_layers():
    """逐层容错骨架在位：payload 非 dict（isPlainObj 门卫）→ raw；模板 computed 全部
    先判 renderKind 再解字段；数组一律 Array.isArray 守卫。"""
    page = _comp("ProposalsPage.js")
    assert "function isPlainObj" in page
    assert "isPlainObj(p) && Object.keys(p).length" in page          # 空 dict 也走 raw（旧行为）
    for guard in ("isPlainObj(p.attrs)", "isPlainObj(p)", "Array.isArray(p.assertions)",
                  "Array.isArray(p.excerpts)"):
        assert guard in page, f"缺守卫 {guard}"
    # 展示层纪律：source_state 掩码口径是唯一来源面——模板/computed 禁读 source_refs 原样键
    for dead in ("detail.value.source_refs", "detail.source_refs"):
        assert dead not in page, f"{dead} 绕掩码"


def test_detail_payload_no_python_string_apis():
    """家族钉：本组件新增面禁 Python 串 API（casefold 事故指纹，spec §3.6 红线）。"""
    page = _comp("ProposalsPage.js")
    for banned in (".casefold(", ".rstrip(", ".lstrip(", ".endswith(", ".startswith("):
        assert banned not in page, f"ProposalsPage.js 出现 Python 串 API {banned}"


def test_detail_payload_assert_refs_clickable():
    """summary 断言 refs 逐条可点（开来源列同通道）；合成来源项换卡清零。
    浮层外点守卫红线（2026-11-23 升格）：新 toggle 入口同次登记豁免链（data-pp-src-toggle）。"""
    page = _comp("ProposalsPage.js")
    assert "openAssertRef" in page and "@click=\"openAssertRef(" in page
    btn = page[page.index('class="pp-src pp-asrt-ref"'):]
    assert "data-pp-src-toggle" in btn[:300], "断言 ref 钮未登记外点豁免链（浮形态秒关）"
    assert "srcExtras" in page
    seg = page[page.index("watch(() => state.ppId"):]
    assert "srcExtras.value = []" in seg[:600], "换卡未清合成来源项"


def test_detail_payload_templates_js_parses():
    """语法门：组件按 ES Module 解析（node --check）——跨语言搬运/手滑语法先拦。"""
    import shutil
    import subprocess
    import tempfile
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node missing")
    import pathlib
    with tempfile.TemporaryDirectory() as td:
        dst = pathlib.Path(td) / "ProposalsPage.mjs"
        dst.write_text(_comp("ProposalsPage.js"), encoding="utf-8")
        subprocess.run([node, "--check", str(dst)], check=True, timeout=30)


def test_detail_payload_styles_present_zero_shadow():
    """新样式类在 style.css 就位；零影纪律不破（提案分节 box-shadow 恒 1=胶囊）。"""
    css = (TPL / "style.css").read_text(encoding="utf-8")
    for cls in (".pp-attrs", ".pp-edge", ".pp-ref", ".pp-form-cache", ".pp-form-report",
                ".pp-assert", ".pp-asrt-ref", ".pp-excp"):
        assert cls in css, f"style.css 缺 {cls}"
    m = re.search(r"/\* ═+ 提案独立页[\s\S]*?(?=/\* ═|\Z)", css)
    assert m.group(0).count("box-shadow") == 1, "分型渲染样式不得引入第二处阴影"


# ── 让位动效（pp-anim 设计 2026-11-27，用户批准 v2：边滑让位 + 同语队头）──────────────
# 让位契约（test_mini_queue_collapse_contract）原样保住：一次性宽度 + 卡切、禁宽度逐帧——
# 本家族只新增 paint/合成器级件（clip-path/transform/opacity），与「禁 transition: width」互不矛盾。

def test_mini_head_persistent_and_back_button():
    """同语队头：头行恒渲染（v-if 上收到钮区）、「提案 N」两态同位 → 首卡顶零偏移；
    mini 态单 » 钮 + 整行热区都走 backToList = emit('pick', null) 单写面（不碰 hash/state）。"""
    page = _comp("ProposalsPage.js")
    head = re.search(r'<div class="pp-q-head"[^>]*>', page)
    assert head and "v-if" not in head.group(0), "头行必须恒渲染（v-if 只许挂钮区）"
    assert 'class="pp-q-acts" v-if="!mini"' in page, "钮区（筛选/帮助）未挂 !mini"
    assert 'class="ibtn pp-q-exp"' in page and '@click.stop="backToList"' in page, \
        "mini 态缺 » 回列表钮或未 .stop（双触发）"
    assert "@click=\"mini && backToList()\"" in page, "缺 mini 态整行热区"
    m = re.search(r"function backToList\(\)[^}]*\}", page)
    assert m and "emit('pick', null)" in m.group(0), "» 必须复用 pick null 单写面"
    assert "pp-q-exp" in (TPL / "style.css").read_text(encoding="utf-8")


def test_yield_anim_wiring_and_guards():
    """接线：watch(mini) 驱动、ppRun 令牌防串轮、ppAnimSup 压深链首帧、deskMq(1024) 挡堆栈档、
    reduce-motion 运行时 matchMedia 降级、WAAPI 尾段淡出拆独立线性动画。"""
    page = _comp("ProposalsPage.js")
    assert re.search(r"watch\(\s*mini\s*,", page), "mini 未接线动画"
    for tok in ("ppRun", "ppAnimSup", "ppCancel", "onBeforeUnmount(ppCancel)",
                "prefers-reduced-motion", "min-width: 1024px", "easing: 'linear'",
                "pp-ghost", "pp-yield-edge", "pp-yield"):
        assert tok in page, f"缺 {tok}"
    # ghost 克隆摘 data-id：防 step() 的 [data-id] 焦点查询命中幽灵克隆
    assert "removeAttribute('data-id')" in page
    # 无错峰入场（用户拍板 2026-11-27）：锚点在左侧缝，卡不滑不逐张亮——展开零入场、
    # 收起整批同亮；逐张 delay 的参数家族不得复活
    for gone in ("miniStep", "miniCap", "cardStep", "cardCap", "cardDelay", "cardDur"):
        assert gone not in page, f"错峰入场参数 {gone} 复活"


def test_yield_anim_pieces_zero_shadow_and_no_width_frames():
    """动效件零影（box-shadow 恒 1=胶囊由既有钉守）；幽灵/让位边规则内禁任何 transition
    （含宽度字面）；.pp-ghost 规则必须排在 .pp-queue 之后（同特异度源码后置者胜，
    覆写克隆体继承的 position:relative）。"""
    css = (TPL / "style.css").read_text(encoding="utf-8")
    for cls in (".pp-ghost", ".pp-yield-edge"):
        rule = re.search(re.escape(cls) + r"\s*\{[^}]*\}", css).group(0)
        assert "box-shadow" not in rule, cls
        assert "transition" not in rule, cls
    assert css.index(".pp-queue {") < css.index(".pp-ghost {"), "幽灵规则须后于 .pp-queue（position 覆写靠源码序）"
    m = re.search(r"/\* ═+ 提案独立页[\s\S]*?(?=/\* ═|\Z)", css)
    assert m.group(0).count("box-shadow") == 1


def test_mini_head_height_owner_is_title():
    """零偏移的结构性论证进钉：行高由标题行盒主导——若头行塞入 ≥ 标题行盒的控件，
    钮区摘除即改行高、偏移复活。故钉「钮高 < 标题行盒」比较关系（非魔数）：
    行盒 = 15px × 全局 line-height 1.75 = 26.25px，现钮 .ibtn 26px 险过——
    任何把钮/头行控件加到 ≥26.25px 的改动都会红这里（届时给行盒显式兜底再改钉）。"""
    css = (TPL / "style.css").read_text(encoding="utf-8")
    ibtn = re.search(r"\.ibtn\s*\{[^}]*\}", css).group(0)
    m = re.search(r"height:\s*([\d.]+)px", ibtn)
    assert m, ".ibtn 高度未显式声明"
    title = re.search(r"\.pp-q-title\s*\{[^}]*\}", css).group(0)
    fs = re.search(r"font-size:\s*([\d.]+)px", title)
    assert fs, ".pp-q-title 字号未显式声明"
    line_box = float(fs.group(1)) * 1.75   # 全局 body line-height: 1.75
    assert float(m.group(1)) < line_box, \
        f"钮高 {m.group(1)}px ≥ 标题行盒 {line_box}px——钮将主导头行高，两态等高前提崩塌"


def test_mobile_push_duration_aligned():
    """决策点 B：≤1023 堆栈 push 对齐家族参数 .28s var(--ease)；translateX 钉值不动。"""
    css = (TPL / "style.css").read_text(encoding="utf-8")
    blk = css[css.index("@media (max-width: 1023px)"):]
    assert "transform .28s var(--ease)" in blk, "堆栈 push 未对齐家族时长/曲线"
    assert "translateX(100%)" in blk and "translateX(0)" in blk
