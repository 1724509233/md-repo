"""勘误折叠面板（web 消费面）静态钉家族 — spec 2026-12-04 §6.2/§7。

契约 v2（后端线并行实现，前端按此编码）：
GET /api/errata?path=<rel> → {errata: [{section, errata_on, card_path, verdict, body}]}，
(section, card_path) 升序；卡离盘的行后端已跳过；无勘误 → 空数组；path 非法 400。
body = 卡 frontmatter 之后的全文 raw markdown（v2 新字段）；verdict 保留（body 空时兜底）。

v2 修订（用户二轮反馈）：① 面板自含内容——body 经 renderMarkdown 安全链渲染入
details 体（EditorPane 接线），「勘误卡 →」跳转链接撤除（死路）；② 卡侧 doc-head
回程 chip（「← 回到目标 §节」）——index/errata/ 路径门 + frontmatter target/section
机械解析，点击 openDoc(target, 归一节名)。

钉形态：源文本正则/包含断言（test_machine_zone_ui.py 先例）；
谓词/构造行为钉走 node eval 探针（test_machine_zone_ui._run_node 先例）；
语法门 node --check（同先例）。

XSS 探针边界：DOMPurify 真净化发生在浏览器 DOM（repo 无 jsdom/node 依赖）——
node 探针钉「路由纪律」（body 只经注入的 renderBody 安全链、零裸插值）+ chrome 面
escapeHtml；EditorPane 接线钉 = renderBody 即 renderMarkdown（marked+DOMPurify
与正文同链）。真净化效果 = 既有正文同链，零新攻击面。

跨语言搬运校验规则（AGENTS 红线）：read_doc._norm_heading_text 语义搬进 JS 时
禁 Python 串 API（casefold/rstrip/in 词组）——本文件连带钉 errataPanel.js 无此类调用。
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import tempfile

import pytest

TPL = pathlib.Path(__file__).resolve().parent.parent / "server" / "templates"
JS = TPL / "js"


def _js(rel: str) -> str:
    return (JS / rel).read_text(encoding="utf-8")


def _app() -> str:
    return _js("app.js")


def _comp(name: str) -> str:
    return _js("components/" + name)


def _run_node(js: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("node missing")
    subprocess.run([node, "--input-type=module", "-e", js], check=True, timeout=30)


# ── api.js fetcher ───────────────────────────────────────────────────────────

def test_api_get_errata_fetcher():
    """getErrata 存在：GET /api/errata?path=（encode）、ok-check 直取抛错带 status；
    非树缓存语义（无 ETag/304/no-store——每次 openDoc 现取，载荷小）。"""
    api = _js("api.js")
    m = re.search(r"async getErrata\(path\) \{(.*?)\n  \},", api, re.S)
    assert m, "api.js 缺 getErrata"
    seg = m.group(1)
    assert "fetch('/api/errata?path=' + encodeURIComponent(path))" in seg, \
        "getErrata 未打 /api/errata?path=（encode）"
    assert "if (!res.ok) throw" in seg, "getErrata 缺 ok-check 抛错"
    assert "If-None-Match" not in seg and "304" not in seg and "no-store" not in seg, \
        "getErrata 不得复用 getDocs/getDocsRaw 的树缓存语义"


# ── app.js openDoc 接线 ──────────────────────────────────────────────────────

def test_app_errata_state_key():
    """state 承载面：errataForDoc = {path, errata}|null（缺省 null = 无面板）。"""
    assert "errataForDoc: null," in _app(), "state 缺 errataForDoc 键"


def test_opendoc_errata_wiring():
    """openDoc 接线全集：① 切文档即换（currentPath 落定即清旧勘误——零面板零残余）；
    ② 与文档内容同批并行 fetch、**不 await**（增强面不阻断文档打开）；
    ③ 失败/400 静默 fail-open（第二实参吞错，不提示）；④ 迟到响应 currentPath 守卫
    不跨文档；⑤ 机器区文档同样 fetch（读面——调用点在 openDoc 体顶层，无条件分支）。"""
    app = _app()
    m = re.search(r"async function openDoc\(path, heading, fromLink\) \{(.*?)\n\}", app, re.S)
    assert m, "openDoc 段缺失"
    seg = m.group(1)
    # ① 切文档即换：导航落定（currentPath 赋值）后旧勘误即刻退役
    i_nav = seg.index("state.currentPath = path")
    i_clear = seg.index("state.errataForDoc = null")
    assert i_nav < i_clear, "errataForDoc 清零晚于 currentPath 赋值/缺位"
    # ② 并行 fire-and-forget：不 await（阻断文档打开 = 契约违背）
    assert "api.getErrata(path).then(" in seg, "openDoc 缺并行 getErrata fetch"
    assert "await api.getErrata" not in app, "getErrata 被 await（阻断文档打开）"
    # fetch 在 openDoc 体顶层缩进（2 空格）——机器区/普通文档同一路径，无条件分支
    call_lines = [l for l in seg.splitlines() if "api.getErrata(path).then(" in l]
    assert len(call_lines) == 1 and call_lines[0].startswith("  api.getErrata("), \
        "getErrata 调用点不在 openDoc 体顶层（机器区 fetch 被条件包裹/重复）"
    # ③ 失败静默：then 第二实参（rejection handler）在场
    assert "静默 fail-open" in seg, "getErrata 缺静默失败处理（增强面不得提示/阻断）"
    # ④ 迟到响应守卫
    assert "if (state.currentPath !== path) return" in seg, "缺 currentPath 迟到守卫"
    # 载荷归一：errata 非数组 → 空数组（「无勘误零面板」语义）
    assert "Array.isArray(data && data.errata) ? data.errata : []" in seg, \
        "errata 载荷未归一为数组"


# ── app.js 勘误卡回程 chip（v2 任务 2）──────────────────────────────────────

def test_app_errata_chip_wiring():
    """chip 接线全集（静态）：① errataPanel 三函数 import 在场；② errataCard computed =
    docLoading 在途门（内容未落地不解析旧文）+ 路径门 isErrataCardPath +
    parseErrataCardMeta(state.docContent)（getDoc 原样落 raw 全文含 --- 块）+
    无 target null（优雅降级）+ section 归一 normHeadingText；③ onErrataBack =
    openDoc(target, 归一节名, true)——heading 吃 openDoc 既有 id 优先/文本兜底 +
    闪光机制，空 section → fromLink 支路滚文档首部；④ doc-head 模板：errata-back
    按钮循徽标形态、机器区徽标邻位、title 含 target 全路径 + errata_on（缺 →
    「日期未知」）、文案两形（§节名 / 回到勘误目标）；⑤ setup return 透传。"""
    app = _app()
    assert "import { isErrataCardPath, parseErrataCardMeta, normHeadingText } from './utils/errataPanel.js'" in app, \
        "app.js 未接 errataPanel 卡侧检测三函数"
    m = re.search(r"const errataCard = computed\(\(\) => \{(.*?)\n\}\)", app, re.S)
    assert m, "errataCard computed 缺失"
    seg = m.group(1)
    assert "state.docLoading" in seg, "errataCard 缺 docLoading 在途门（旧文误解析面）"
    assert "isErrataCardPath(state.currentPath)" in seg, "errataCard 缺卡路径门"
    assert "parseErrataCardMeta(state.docContent)" in seg, "errataCard 缺 frontmatter 解析"
    assert "if (!meta) return null" in seg, "解析失败/无 target 须降级 null（无 chip）"
    assert "normHeadingText(meta.section)" in seg, "section 须归一（与面板锚匹配同收敛口径）"
    # ③ 点击落点：openDoc(target, section, true)——归一节名走既有 heading 支路
    assert "openDoc(c.target, c.section, true)" in app, "onErrataBack 落点错（须 openDoc(target, heading, true)）"
    # ④ 模板：按钮形态 + 邻位 + title + 双文案
    assert 'v-if="errataCard"' in app and 'class="errata-back"' in app and '@click="onErrataBack"' in app, \
        "doc-head 缺 errata-back chip 按钮"
    assert app.index('class="errata-back"') > app.index("机器区 · 只读"), "chip 须在机器区徽标邻位"
    assert "errataCard.target" in app and "errataCard.on || '日期未知'" in app, \
        "chip title 缺 target 全路径 / errata_on 降格"
    assert "'← 回到目标 §'" in app and "'← 回到勘误目标'" in app, "chip 文案两形缺一"
    # ⑤ 透传
    assert "errataCard, onErrataBack" in app, "setup return 缺 chip 透传"


# ── EditorPane 注入链 ────────────────────────────────────────────────────────

def test_editorpane_injection_chain():
    """注入点 = 预览渲染链 DOM 后处理（renderMarkdown+DOMPurify 之后）：
    ① 面板构造器 import 在场；② refreshPreview 时序——面板先撤（writeSrcLineMapping
    顶层计数不含面板）→ 映射 → 面板最后注入（不进计数、无 data-src-line 不参与落位）；
    ③ errataForDoc watch（fetch 晚于内容渲染到达/切文档清零两向）；
    ④ path === currentPath 守卫（迟到响应不跨文档）；
    ⑤ v2 渲染环境：renderBody 接线 = renderMarkdown（body 卡全文走 marked+DOMPurify
    安全链，与正文同链——零裸插值）+ files 透传（链接解析面）。"""
    ep = _comp("EditorPane.js")
    assert "import { clearErrataPanels, injectErrataPanels } from '../utils/errataPanel.js'" in ep, \
        "EditorPane 未接 errataPanel 注入器"
    m = re.search(r"async function refreshPreview\(\) \{(.*?)\n    \}", ep, re.S)
    assert m, "refreshPreview 段缺失"
    seg = m.group(1)
    i_clear = seg.index("clearErrataPanels(previewHtmlEl.value)")
    i_map = seg.index("writeSrcLineMapping(")
    i_inject = seg.index("applyErrataPanels()")
    assert i_clear < i_map < i_inject, \
        "面板注入时序错（须：先撤旧面板 → writeSrcLineMapping → 最后注入）"
    # ③ watch：数据到达重挂 + 清零退役（null 亦触发）
    assert "watch(() => state && state.errataForDoc, () => { applyErrataPanels() })" in ep, \
        "缺 errataForDoc watch（fetch 晚到/清零两向失挂）"
    # ③b 竞态收口：docLoading 在途 = DOM 仍是旧文档 → 门控跳过注入；落定 watch 重挂
    #     （兜「勘误先到被门跳过 + 内容字节相同 → localContent watch 不触发」失挂路）
    assert "if (state && state.docLoading) return" in ep, "applyErrataPanels 缺 docLoading 门控"
    assert re.search(r"watch\(\(\) => state && state\.docLoading, \(loading\) => \{\s*\n\s*if \(!loading\) applyErrataPanels\(\)", ep), \
        "缺 docLoading 落定重挂 watch"
    # ④ path 守卫 + 数组归一
    assert "e.path !== state.currentPath" in ep, "currentErrata 缺 path 守卫"
    assert "Array.isArray(e.errata) ? e.errata : []" in ep, "currentErrata 未归一数组"
    # ⑤ v2 渲染环境（body 安全链 + 链接解析面）
    assert "renderBody: (text, ctx) => renderMarkdown(text, { context: ctx })" in ep, \
        "renderBody 须接线 renderMarkdown（marked+DOMPurify 与正文同链）"
    assert "injectErrataPanels(previewHtmlEl.value, list, {" in ep, \
        "injectErrataPanels 缺渲染环境实参（files/renderBody）"
    assert "files: state ? state.files : null" in ep, "渲染环境缺 files（链接解析面）"


def test_editorpane_rendered_html_errata_free():
    """面板不入 v-html 字符串（renderedHtml computed 零勘误引用）——注入属
    renderMarkdown+DOMPurify 之后的 DOM 后处理阶段，面板 HTML 由 errataPanel.js
    自构（chrome escapeHtml + body 经 renderBody 安全链），不经 marked/DOMPurify
    管线混入正文渲染。"""
    ep = _comp("EditorPane.js")
    m = re.search(r"const renderedHtml = computed\(\(\) => \{(.*?)\n    \}\)", ep, re.S)
    assert m, "renderedHtml computed 缺失"
    assert "rrata" not in m.group(1), "renderedHtml 混入勘误引用（面板须走 DOM 后处理注入）"


# ── errataPanel.js 构造钉（静态）────────────────────────────────────────────

def test_errata_panel_default_collapsed():
    """默认折叠：原生 details/summary，无 open 属性（可访问性 + 零 JS）。"""
    src = _js("utils/errataPanel.js")
    assert "'<details class=\"errata-panel\">'" in src, "面板根缺 details（默认折叠载体）"
    assert "<summary" in src, "缺 summary（折叠头载体）"
    assert not re.search(r"<details[^>]*\sopen\b", src), "details 带 open 属性（非默认折叠）"


def test_errata_panel_head_texts():
    """面板头措辞：声明行「⚠️ 已确权勘误（效力先于正文）」（spec §6.2 效力序）；
    节名 chip「节「X」」；errata_on null/空 → 「日期未知」（spec §5/§7 降格，不造日期）；
    锚失效标注「锚点未定位——节 "X" 已改名或删除」（read_doc:233-238 措辞 web chrome 化）。"""
    src = _js("utils/errataPanel.js")
    assert "⚠️ 已确权勘误（效力先于正文）" in src, "缺声明行措辞"
    assert "节「${escapeHtml(section)}」" in src, "缺节名 chip"
    assert "日期未知" in src, "缺 errata_on null 降格文案"
    assert "锚点未定位——节 " in src and "已改名或删除" in src, "缺锚失效标注措辞"


def test_errata_panel_zero_jump_links():
    """v2 修订钉：面板内容自含——零跳转链接。「勘误卡 →」链接/页脚撤除（跳卡后
    回不来的死路；回程由卡侧 doc-head chip 承接，见 test_app_errata_chip_wiring）。
    errataPanel.js 源零 md-softlink/data-vault-path/docHash/勘误卡文案/errata-foot；
    display-only 红线不变：零 fetch、零 api import。"""
    src = _js("utils/errataPanel.js")
    for gone in ("勘误卡 →", "md-softlink", "data-vault-path", "docHash", "errata-foot"):
        assert gone not in src, f"v2 撤除面残留：{gone}"
    assert "fetch(" not in src, "errataPanel.js 不得发请求（display-only）"
    assert "import { api" not in src and "from './api.js'" not in src, \
        "errataPanel.js 不得 import api（display-only）"


def test_errata_panel_no_python_string_apis():
    """跨语言搬运红线：JS 禁 Python 串 API（AGENTS「搬语义不搬函数名」）——
    casefold/rstrip/lstrip/splitlines 等零出现。"""
    src = _js("utils/errataPanel.js")
    for py_api in ("casefold", ".rstrip(", ".lstrip(", ".splitlines(", ".encode(", "decode("):
        assert py_api not in src, f"errataPanel.js 含 Python 串 API：{py_api}"


def test_errata_injection_placement_rules():
    """落位规则（静态）：锚命中 → 标题后（afterend，同锚多卡按 errata 序叠放）；
    未命中/文档级 → 文末（beforeend）；清空面幂等（.errata-panel 全撤）。"""
    src = _js("utils/errataPanel.js")
    assert "insertAdjacentHTML('afterend'" in src, "缺锚后注入（afterend）"
    assert "insertAdjacentHTML('beforeend'" in src, "缺文末注入（beforeend）"
    assert "querySelectorAll('.errata-panel')" in src, "缺面板清空面"
    assert "querySelectorAll('h1, h2, h3, h4, h5, h6')" in src, "缺渲染标题扫描面"
    assert "if (!want) return null" in src, "缺空 section（文档级）→ 无锚早退"


def test_errata_heading_isolation():
    """面板体标题隔离面（v2：body 标题经 renderMarkdown 带 sec-N id/data-line——
    三处排除防串扰）：① findSectionHeading 跳过 .errata-panel 内标题（closest 守卫，
    无 closest 的 stub 容器直通）；② injectErrataPanels 注入后剥 id/data-line
    （DOM 精确摘除，非串正则——代码段字面 id="sec-N" 不误伤）；③ toc.js buildToc
    不进面板标题（空 id 入表 → scrollspy querySelector('#') 抛 SyntaxError）+
    scrollToPreviewHeading 文本兜底扫描过滤；④ app.js openDoc 延时闪光文本扫描同滤。"""
    src = _js("utils/errataPanel.js")
    assert "closest('.errata-panel')" in src, "findSectionHeading 缺面板标题排除"
    assert "removeAttribute('id')" in src and "removeAttribute('data-line')" in src, \
        "缺面板体标题 id/data-line 剥除"
    assert "nextElementSibling" in src and "lastElementChild" in src, \
        "缺注入落点定位（剥除面消费）"
    toc = _js("utils/toc.js")
    m1 = re.search(r"export function buildToc\(previewEl\) \{(.*?)\n\}", toc, re.S)
    assert m1 and "closest('.errata-panel')" in m1.group(1), "buildToc 须排除面板标题"
    m2 = re.search(r"export function scrollToPreviewHeading\([^{]*\{(.*?)\n\}", toc, re.S)
    assert m2 and "closest('.errata-panel')" in m2.group(1), "文本兜底扫描须过滤面板标题"
    assert ".filter(h => !(h.closest && h.closest('.errata-panel')))" in _app(), \
        "openDoc 延时闪光文本扫描须过滤面板标题"


# ── node eval 行为探针 ───────────────────────────────────────────────────────

def test_norm_heading_text_probe():
    """归一函数行为钉（对齐 read_doc._norm_heading_text 语义）：剥 ATX 前缀、
    面包屑取最深段、trim、空/null → 空串（文档级判据）。"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const eq=(a,b,w)=>{if(a!==b){console.error(w+' got '+JSON.stringify(a));process.exit(1)}};"
        # 剥前缀 / 裸文本 / 面包屑最深段
        "eq(m.normHeadingText('## 安装'),'安装','atx prefix');"
        "eq(m.normHeadingText('安装'),'安装','bare text');"
        "eq(m.normHeadingText('指南 > 安装'),'安装','breadcrumb deepest');"
        "eq(m.normHeadingText('  ## A > B  '),'B','trim+prefix+breadcrumb');"
        "eq(m.normHeadingText('## A > B > C'),'C','multi breadcrumb');"
        # 无 " > " 分隔符原样（含尾部）；空形态 → 空串
        "eq(m.normHeadingText('A > B > C > D'),'D','deep chain');"
        "eq(m.normHeadingText(''),'','empty');"
        "eq(m.normHeadingText(null),'','null');"
        "eq(m.normHeadingText(undefined),'','undefined');"
        # 7 个 # 非 heading（{1,6} 界）——原样保留
        "eq(m.normHeadingText('####### 七级'),'####### 七级','seven hashes not heading');"
        "console.log('ok')})" % mod
    )


def test_find_section_heading_probe():
    """锚匹配三态探针（stub 容器）：① section 匹配 → 首个命中（同名首个 wins）；
    ② 空 section（文档级）→ null（无锚可声明）；③ 无匹配 → null（锚未定位）。
    两侧经同一归一函数：heading 行形态/面包屑形态的 section 声明均收敛。
    v2：面板体标题不做锚（closest('.errata-panel') 跳过——同锚多卡叠放时先注入
    面板的标题不得劫持后卡锚匹配；stub 无 closest 直通）。"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const heads=[{textContent:'安装'},{textContent:'安装'},{textContent:'其它'}];"
        "const stub={querySelectorAll:()=>heads};"
        "const eq=(a,b,w)=>{if(a!==b){console.error(w);process.exit(1)}};"
        # ① 匹配：裸文本/前缀形态/面包屑形态收敛到首枚；多同名首个 wins
        "eq(m.findSectionHeading(stub,'安装'),heads[0],'bare match');"
        "eq(m.findSectionHeading(stub,'## 安装'),heads[0],'prefix match');"
        "eq(m.findSectionHeading(stub,'指南 > 安装'),heads[0],'breadcrumb match');"
        # ② 空 section = 文档级 → null（调用方落文末、无标注）
        "eq(m.findSectionHeading(stub,''),null,'empty section doc-level');"
        "eq(m.findSectionHeading(stub,'   '),null,'blank section doc-level');"
        # ③ 无匹配 → null（锚未定位，降档文末+标注）
        "eq(m.findSectionHeading(stub,'已删除的节'),null,'no match anchor lost');"
        # ④ v2 面板体标题排除：closest 守卫（文档标题命中、面板同名标题跳过）
        "const inPanel={textContent:'安装',closest:s=>s==='.errata-panel'?{}:null};"
        "const docHead={textContent:'安装',closest:()=>null};"
        "eq(m.findSectionHeading({querySelectorAll:()=>[inPanel,docHead]},'安装'),docHead,'panel heading skipped');"
        "eq(m.findSectionHeading({querySelectorAll:()=>[inPanel]},'安装'),null,'panel-only no anchor');"
        "console.log('ok')})" % mod
    )


def test_build_panel_three_states():
    """面板构造三态（chrome 面）：① 锚命中 → 节 chip、无降档标注；② 锚未定位 →
    「锚点未定位」标注点名节、无节 chip；③ 文档级（空 section）→ 无标注（本无锚
    可声明）。errata_on null/空 → 「日期未知」。默认折叠：details 根无 open 属性。
    （v2：卡链接断言随「勘误卡 →」撤除退役——零跳转钉见 test_errata_panel_zero_jump_links；
    XSS 钉独立成 test_errata_panel_body_xss_probe。）"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const eq=(a,b,w)=>{if(a!==b){console.error(w+' got '+JSON.stringify(a));process.exit(1)}};"
        "const has=(h,s,w)=>{if(!h.includes(s)){console.error(w+' missing '+s);process.exit(1)}};"
        "const not=(h,s,w)=>{if(h.includes(s)){console.error(w+' must not contain '+s);process.exit(1)}};"
        # ① 锚命中：声明 + 节 chip + 日期
        "const h1=m.buildErrataPanelHtml({section:'安装',errata_on:'2026-12-08',card_path:'index/errata/a.md',verdict:['现行：Y']},true);"
        "has(h1,'⚠️ 已确权勘误（效力先于正文）','decl');"
        "has(h1,'节「安装」','section chip');"
        "has(h1,'2026-12-08','date');"
        "not(h1,'锚点未定位','anchored no miss chip');"
        # ② 锚未定位：标注点名节、无节 chip、日期未知降格、空 verdict 无 body
        "const h2=m.buildErrataPanelHtml({section:'旧名',errata_on:null,card_path:'index/errata/b.md',verdict:[]},false);"
        "has(h2,'锚点未定位——节 \"旧名\" 已改名或删除','miss chip');"
        "not(h2,'节「旧名」','miss replaces section chip');"
        "has(h2,'日期未知','null date fallback');"
        "not(h2,'errata-body','empty verdict no body');"
        # ③ 文档级（空 section）：落文位面（anchored=false）但无锚标注
        "const h3=m.buildErrataPanelHtml({section:'',errata_on:'',card_path:'index/errata/c.md',verdict:['x']},false);"
        "not(h3,'锚点未定位','doc-level no anchor note');"
        "not(h3,'节「','doc-level no section chip');"
        "has(h3,'日期未知','empty date fallback');"
        # 默认折叠：根元素 details 无 open 属性
        "not(h1,' open','default collapsed');"
        "eq(h1.startsWith('<details class=\"errata-panel\">'),true,'details root');"
        "console.log('ok')})" % mod
    )


def test_errata_panel_body_routing_probe():
    """v2 body 路由探针：① body 非空 → renderBody(body, ctx) 输出落面板
    （.errata-md 容器）；链接语境 = 卡目录（baseDir = dirOf(card_path) =
    'index/errata'，files 原样透传——wikilink 根相对/相对链接按卡语境解析所系）；
    raw body 不裸落面板（安全链纪律）；body 在场 verdict 不重复渲染（自含）。
    ② 锚失效降档面板同样带 body。③ renderBody 缺（env 缺）→ body 不渲染、
    不裸落（verdict 空 → 无体）。"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const eq=(a,b,w)=>{if(a!==b){console.error(w+' got '+JSON.stringify(a));process.exit(1)}};"
        "const has=(h,s)=>{if(!h.includes(s)){console.error('missing '+s);process.exit(1)}};"
        "const calls=[];"
        "const files=[{path:'notes/a.md'}];"
        "const env={files,renderBody:(t,ctx)=>{calls.push([t,ctx]);return '<p>MARK</p>';}};"
        "const body='## 裁决\\n现行：Y（确权于 2026-12-08，依据 [[notes/src.md]]）';"
        # ① body → renderBody 落面板；raw 不裸落；verdict 不重复
        "const h1=m.buildErrataPanelHtml({section:'安装',errata_on:'2026-12-08',card_path:'index/errata/a.md',verdict:['现行：Y'],body},true,env);"
        "eq(calls.length,1,'renderBody called once');"
        "eq(calls[0][0],body,'body raw 透传');"
        "eq(calls[0][1].baseDir,'index/errata','link ctx = card dir');"
        "eq(calls[0][1].files,files,'files 透传');"
        "has(h1,'<div class=\"errata-md\"><p>MARK</p></div>','rendered body in panel');"
        "if(h1.includes(body)){console.error('raw body bypassed render');process.exit(1)};"
        "if(h1.includes('errata-vline')){console.error('verdict duplicated with body');process.exit(1)};"
        # ② 锚失效降档同样带 body
        "const h2=m.buildErrataPanelHtml({section:'旧名',errata_on:null,card_path:'index/errata/b.md',verdict:[],body:'x'},false,env);"
        "has(h2,'锚点未定位','miss chip');"
        "has(h2,'<div class=\"errata-md\">','demoted panel carries body');"
        # ③ 无 renderBody → body 不渲染不裸落
        "const h3=m.buildErrataPanelHtml({section:'x',card_path:'index/errata/c.md',verdict:[],body},false);"
        "if(h3.includes(body)||h3.includes('errata-md')){console.error('no renderBody must not render body');process.exit(1)};"
        "console.log('ok')})" % mod
    )


def test_errata_panel_verdict_fallback_probe():
    """v2 兜底钉（v1 形态保留）：body 空串/纯空白/缺失（旧契约载荷）→ renderBody
    零调用，verdict 行 → <p class="errata-vline"> 保行结构（照读不加工）；
    body 空 + verdict 空 → 无体 div（面板 = 仅 chrome）。"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const eq=(a,b,w)=>{if(a!==b){console.error(w+' got '+JSON.stringify(a));process.exit(1)}};"
        "const has=(h,s)=>{if(!h.includes(s)){console.error('missing '+s);process.exit(1)}};"
        "const calls=[];"
        "const env={files:null,renderBody:t=>{calls.push(t);return 'X';}};"
        # ① body 空串 → verdict 兜底
        "const h1=m.buildErrataPanelHtml({section:'S',card_path:'index/errata/a.md',verdict:['现行：Y','依据 [[Z]]'],body:''},true,env);"
        "has(h1,'<div class=\"errata-body\">','verdict body div');"
        "eq(h1.split('errata-vline').length-1,2,'two verdict lines');"
        "has(h1,'现行：Y','verdict text');"
        "has(h1,'依据 [[Z]]','verdict text kept as-is (no md render)');"
        "eq(calls.length,0,'renderBody not called for empty body');"
        # ② 纯空白 body → 同兜底
        "const h2=m.buildErrataPanelHtml({section:'S',card_path:'p',verdict:['v'],body:'  \\n\\t '},true,env);"
        "has(h2,'errata-vline','whitespace body falls back');"
        "eq(calls.length,0,'whitespace body no render');"
        # ③ body 缺失（契约 v1 载荷）→ 兜底
        "const h3=m.buildErrataPanelHtml({section:'S',card_path:'p',verdict:['v']},true,env);"
        "has(h3,'errata-vline','missing body falls back');"
        "eq(calls.length,0,'missing body no render');"
        # ④ body 空 + verdict 空 → 无体 div
        "const h4=m.buildErrataPanelHtml({section:'S',card_path:'p',verdict:[],body:''},true,env);"
        "if(h4.includes('errata-body')||h4.includes('errata-md')){console.error('empty panel must have no body div');process.exit(1)};"
        "console.log('ok')})" % mod
    )


def test_errata_panel_body_xss_probe():
    """XSS 钉（v2）：① body 面——恶意卡文本（script/img onerror）只经 renderBody
    路由（stub 模拟 DOMPurify 契约：可执行标签零输出）→ 面板输出零可执行残留、
    文本内容保留、面板体 = stub 输出（body 零裸插值）；② chrome 面——section/
    errata_on/verdict 恶意注入全 escapeHtml（属性上下文引号转义、实体形态）。
    真 DOMPurify 净化在浏览器 DOM（node 无 jsdom）——接线安全链由
    test_editorpane_injection_chain ⑤ 钉（renderBody = renderMarkdown）。"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const has=(h,s,w)=>{if(!h.includes(s)){console.error(w+' missing '+s);process.exit(1)}};"
        "const not=(h,s,w)=>{if(h.includes(s)){console.error(w+' must not contain '+s);process.exit(1)}};"
        # ① body 面：恶意卡文本经安全链 stub（script 连内容整体剔 + 余标签剥除 ≈ DOMPurify 效果）
        "const evilBody='<script>alert(1)</script><img src=x onerror=alert(1)>现行：Y';"
        "const safe=t=>'<p>'+t.replace(/<script[\\s\\S]*?<\\/script>/gi,'').replace(/<[^>]+>/g,'')+'</p>';"
        "const h1=m.buildErrataPanelHtml({section:'S',card_path:'index/errata/a.md',verdict:[],body:evilBody},true,{files:null,renderBody:safe});"
        "not(h1,'<script','body script zero');"
        "not(h1,'<img','body img zero');"
        "not(h1,'onerror','body onerror zero');"
        "has(h1,'<p>现行：Y</p>','panel body = renderer output');"
        "not(h1,evilBody,'raw evil body not inserted');"
        # ② chrome 面：section/errata_on/verdict 全转义
        "const attrBreak='\\\"><img src=x onerror=alert(1)>';"
        "const h2=m.buildErrataPanelHtml({section:attrBreak,errata_on:'<b>x</b>',card_path:'index/errata/d.md',verdict:['<script>alert(1)</script>','<img src=x onerror=alert(1)>']},true);"
        "not(h2,'<script','verdict script escaped');"
        "not(h2,'<img','verdict img escaped');"
        "not(h2,'<b>','errata_on escaped');"
        "has(h2,'&lt;script&gt;','verdict entity form');"
        "has(h2,'&quot;','attribute-context quote escaped');"
        # verdict 保行结构：两行 → 两个 errata-vline
        "if(h2.split('errata-vline').length-1!==2){console.error('verdict line structure');process.exit(1)};"
        "console.log('ok')})" % mod
    )


def test_is_errata_card_path_probe():
    """卡路径门探针（与后端 errata._is_errata_card 路径形态同构）：首段 index
    大小写不敏感 + 次段 errata 字面 + ≥3 段；反斜杠归一（machineZone 家族口径）；
    深层同名目录/其它机器区/短路径/空形态全 false（非卡文档零 chip）。"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        r"""import(%r).then(m=>{
        const t=(p,w)=>{if(m.isErrataCardPath(p)!==true){console.error('should be card: '+w);process.exit(1)}};
        const f=(p,w)=>{if(m.isErrataCardPath(p)!==false){console.error('should NOT be card: '+w);process.exit(1)}};
        t('index/errata/a.md','plain card');
        t('INDEX/errata/a.md','first segment case-insensitive');
        t('index\\errata\\a.md','backslash normalized');
        t('index/errata/deep/nested.md','nested under card dir');
        f('index/other/a.md','other index subdir');
        f('index/ERRATA/a.md','second segment case-sensitive (backend同构)');
        f('notes/index/errata/a.md','deep same-name = user content');
        f('.sync/errata/x.md','other machine zone');
        f('index','too short');
        f('index/errata','no file segment');
        f('','empty');
        f(null,'null');
        f(undefined,'undefined');
        console.log('ok')})""" % mod
    )


def test_parse_errata_card_meta_probe():
    """卡 frontmatter 机械解析探针：命中（双/单/无引号、键序任意、CRLF、值内
    空格）；降级三态（无块/未闭合/无 target 或空 target → null；无 section/
    errata_on → 空串）；非串输入 → null；闭合线后正文键不参与（块边界精确）。
    （r-string：JS 串内 \\n/\\r 转义原样直达 node。）"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        r"""import(%r).then(m=>{
        const eq=(a,b,w)=>{if(a!==b){console.error(w+' got '+JSON.stringify(a));process.exit(1)}};
        const nn=(v,w)=>{if(m.parseErrataCardMeta(v)!==null){console.error('must be null: '+w);process.exit(1)}};
        // 命中：双引号 + 三键全（闭合线后正文不参与）
        const card='---\ntarget: "notes/src.md"\nsection: "5.2 服务端引用校验"\nerrata_on: 2026-12-08\n---\n\n## 裁决\n现行：Y';
        const r1=m.parseErrataCardMeta(card);
        eq(r1.target,'notes/src.md','double-quoted target');
        eq(r1.section,'5.2 服务端引用校验','section');
        eq(r1.on,'2026-12-08','errata_on');
        // 无引号 / 单引号 / 值内空格
        eq(m.parseErrataCardMeta('---\ntarget: notes/src.md\n---\n').target,'notes/src.md','unquoted');
        eq(m.parseErrataCardMeta("---\ntarget: 'notes/src.md'\n---\n").target,'notes/src.md','single-quoted');
        eq(m.parseErrataCardMeta('---\ntarget: "notes/my doc.md"\n---\n').target,'notes/my doc.md','spaces in value');
        // 无 section / 无 errata_on → 空串（chip 文案与 title 降格面）
        const r3=m.parseErrataCardMeta('---\ntarget: a.md\n---\n');
        eq(r3.section,'','no section');
        eq(r3.on,'','no errata_on');
        // 键序任意（其它键混排）；CRLF 行尾；正文键不参与
        eq(m.parseErrataCardMeta('---\nverdict: x\ntarget: a.md\nsection: "S"\n---\n').section,'S','key order irrelevant');
        eq(m.parseErrataCardMeta('---\r\ntarget: a.md\r\n---\r\n').target,'a.md','crlf');
        eq(m.parseErrataCardMeta('---\ntarget: a.md\n---\ntarget: b.md\n').target,'a.md','body keys not parsed');
        // 降级：无块/未闭合/无 target/空 target/非串 → null
        nn('# 标题\ntarget: a.md','no frontmatter block');
        nn('---\ntarget: a.md','unclosed block');
        nn('---\nsection: "S"\n---\n','no target key');
        nn('---\ntarget: ""\n---\n','empty quoted target');
        nn('---\ntarget:\n---\n','blank target');
        nn(null,'null input');
        nn(undefined,'undefined input');
        nn(42,'non-string input');
        console.log('ok')})""" % mod
    )


# ── CSS 在场 ─────────────────────────────────────────────────────────────────

def test_errata_panel_css():
    """面板样式在场：#preview 作用域（压过 #preview p/a 排版规则）、黄铜左沿循
    .pp-excp 勘误卡语言、verdict 行 pre-wrap 保结构、降档标注弱化色调；
    v2 面板体（.errata-md 卡全文 markdown）容器化排版：首尾子元零外边距 +
    blockquote 摘录区视觉区分（黄铜族弱沿）；页脚样式随 v2 撤除零残留。"""
    css = (TPL / "style.css").read_text(encoding="utf-8")
    assert "#preview .errata-panel {" in css, "缺面板根样式"
    assert "border-left: 3px solid var(--brass)" in css, "缺黄铜左沿（勘误卡语言）"
    assert "#preview .errata-vline {" in css and "white-space: pre-wrap" in css, \
        "缺 verdict 行样式（保行结构）"
    assert "#preview .errata-miss {" in css, "缺锚降档标注样式"
    assert "#preview .errata-panel > summary" in css, "缺 summary 样式"
    # v2 面板体
    assert "#preview .errata-md {" in css, "缺面板体（卡全文）容器样式"
    assert "#preview .errata-md > :first-child" in css, "缺体首子元外边距归零"
    assert "#preview .errata-md blockquote {" in css, "缺摘录区（blockquote）区分样式"
    assert "#preview .errata-md .code-block" in css, "缺代码块容器适配"
    assert ".errata-foot" not in css, "v2 撤除页脚样式残留"


def test_errata_back_chip_css():
    """回程 chip 样式在场（v2）：.errata-back 胶囊族循 .doc-lock 形态（999px 圆角、
    10.5px 弱字号语境）+ 黄铜弱底弱沿 + 交互面（cursor/hover/focus-visible）。"""
    css = (TPL / "style.css").read_text(encoding="utf-8")
    assert ".errata-back {" in css, "缺 chip 样式"
    m = re.search(r"\.errata-back \{(.*?)\}", css, re.S)
    assert m, "chip 样式块缺失"
    block = m.group(1)
    assert "var(--brass)" in block, "chip 缺黄铜色（勘误语言）"
    assert "border-radius: 999px" in block, "chip 缺胶囊形态（循 .doc-lock 族）"
    assert "cursor: pointer" in block, "chip 缺交互 cursor"
    assert ".errata-back:hover" in css and ".errata-back:focus-visible" in css, \
        "chip 缺 hover/focus-visible 交互态"


# ── 语法门 ───────────────────────────────────────────────────────────────────

def test_errata_js_parses():
    """语法门：本轮全部改动 JS 按 ES Module 解析（node --check）。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("node missing")
    files = ["app.js", "api.js", "utils/errataPanel.js", "utils/toc.js", "components/EditorPane.js"]
    with tempfile.TemporaryDirectory() as td:
        for rel in files:
            dst = pathlib.Path(td) / (rel.replace("/", "_") + ".mjs")
            dst.write_text(_js(rel), encoding="utf-8")
            subprocess.run([node, "--check", str(dst)], check=True, timeout=30)