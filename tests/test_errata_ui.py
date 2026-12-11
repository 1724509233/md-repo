"""修订历史面板（web 消费面）静态钉家族 — spec 2026-12-09 §5（开问 4 留壳改造）。

卡视图退役（plan 2026-12-10 T14）：面板壳保留（``<details class="errata-panel">``，
黄铜左沿 + summary 折叠头），内容改造为**只读修订时间线**——数据源 = 端点
``GET /api/errata?path=<rel>``（proposals + change_log 权威源，非 errata_index）：

    {revisions: [{id, date, ts, section, summary, status}]}

倒序（端点定序）；status ∈ applied/repo_pending（repo_pending → 弱徽标
「待仓库修订」，Q4）；无修订 → 空数组 → **零面板**（干净）。

注入位 = **文首**（裁决 C：首个标题后、正文内容前；无标题 → 文首 afterbegin）——
单面板（旧卡模型 = 按节散布多面板，随卡退役）。

钉形态：源文本正则/包含断言（test_machine_zone_ui.py 先例）；
构造/注入行为钉走 node eval 探针（test_machine_zone_ui._run_node 先例）；
语法门 node --check（同先例）。

回程 chip 随卡视图退役（app.js errataCard/onErrataBack + 模板按钮 + CSS
.errata-back 全撤——「必红→改述」钉：撤除面零残留）。

XSS 探针边界：DOMPurify 真净化发生在浏览器 DOM（repo 无 jsdom/node 依赖）——
node 探针钉「全 escapeHtml 纪律」（时间线动态值 section/summary/date 一律
escapeHtml，零裸插值；#id 链接只认整数 id）。面板 = 纯 chrome + 机械字段，
无 markdown 渲染面（renderBody 安全链随卡 body 退役）。

跨语言搬运校验规则（AGENTS 红线）：JS 禁 Python 串 API（casefold/rstrip/in
词组）——本文件连带钉 errataPanel.js 无此类调用。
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

def test_api_get_revisions_fetcher():
    """getRevisions 存在：GET /api/errata?path=（encode）、ok-check 直取抛错带
    status；非树缓存语义（无 ETag/304/no-store——每次 openDoc 现取，载荷小）。
    改名钉（Q3：端点路径不动，前端函数名随语义）；getErrata 零残留。"""
    api = _js("api.js")
    m = re.search(r"async getRevisions\(path\) \{(.*?)\n  \},", api, re.S)
    assert m, "api.js 缺 getRevisions"
    seg = m.group(1)
    assert "fetch('/api/errata?path=' + encodeURIComponent(path))" in seg, \
        "getRevisions 未打 /api/errata?path=（encode）"
    assert "if (!res.ok) throw" in seg, "getRevisions 缺 ok-check 抛错"
    assert "If-None-Match" not in seg and "304" not in seg and "no-store" not in seg, \
        "getRevisions 不得复用 getDocs/getDocsRaw 的树缓存语义"
    assert "getErrata" not in api, "getErrata 残留（卡视图函数名退役）"


# ── app.js openDoc 接线 ──────────────────────────────────────────────────────

def test_app_revisions_state_key():
    """state 承载面：revisionsForDoc = {path, revisions}|null（缺省 null = 无面板）；
    errataForDoc 零残留（数据面改名钉）。"""
    app = _app()
    assert "revisionsForDoc: null," in app, "state 缺 revisionsForDoc 键"
    assert "errataForDoc" not in app, "errataForDoc 残留（旧键名退役）"


def test_opendoc_revisions_wiring():
    """openDoc 接线全集：① 切文档即换（currentPath 落定即清旧修订——零面板零残余）；
    ② 与文档内容同批并行 fetch、**不 await**（增强面不阻断文档打开）；
    ③ 失败/400 静默 fail-open（第二实参吞错，不提示）；④ 迟到响应 currentPath 守卫
    不跨文档；⑤ 机器区文档同样 fetch（读面——调用点在 openDoc 体顶层，无条件分支）。"""
    app = _app()
    m = re.search(r"async function openDoc\(path, heading, fromLink\) \{(.*?)\n\}", app, re.S)
    assert m, "openDoc 段缺失"
    seg = m.group(1)
    # ① 切文档即换：导航落定（currentPath 赋值）后旧修订即刻退役
    i_nav = seg.index("state.currentPath = path")
    i_clear = seg.index("state.revisionsForDoc = null")
    assert i_nav < i_clear, "revisionsForDoc 清零晚于 currentPath 赋值/缺位"
    # ② 并行 fire-and-forget：不 await（阻断文档打开 = 契约违背）
    assert "api.getRevisions(path).then(" in seg, "openDoc 缺并行 getRevisions fetch"
    assert "await api.getRevisions" not in app, "getRevisions 被 await（阻断文档打开）"
    # fetch 在 openDoc 体顶层缩进（2 空格）——机器区/普通文档同一路径，无条件分支
    call_lines = [l for l in seg.splitlines() if "api.getRevisions(path).then(" in l]
    assert len(call_lines) == 1 and call_lines[0].startswith("  api.getRevisions("), \
        "getRevisions 调用点不在 openDoc 体顶层（机器区 fetch 被条件包裹/重复）"
    # ③ 失败静默：then 第二实参（rejection handler）在场
    assert "静默 fail-open" in seg, "getRevisions 缺静默失败处理（增强面不得提示/阻断）"
    # ④ 迟到响应守卫
    assert "if (state.currentPath !== path) return" in seg, "缺 currentPath 迟到守卫"
    # 载荷归一：revisions 非数组 → 空数组（「无修订零面板」语义）
    assert "Array.isArray(data && data.revisions) ? data.revisions : []" in seg, \
        "revisions 载荷未归一为数组"


# ── app.js 回程 chip 退役（必红→改述：撤除面零残留）─────────────────────────

def test_app_errata_chip_retired():
    """回程 chip 随卡视图退役（spec §5「回程 chip 随卡视图退役」）：app.js 零
    errataCard/onErrataBack/errata-back 模板按钮、零 errataPanel.js import
    （卡侧检测三函数 isErrataCardPath/parseErrataCardMeta/normHeadingText 随卡
    退役）；doc-head 回归纯信息位。"""
    app = _app()
    for gone in ("errataCard", "onErrataBack", "errata-back",
                 "utils/errataPanel.js", "isErrataCardPath",
                 "parseErrataCardMeta"):
        assert gone not in app, f"回程 chip 撤除面残留：{gone}"


# ── EditorPane 注入链 ────────────────────────────────────────────────────────

def test_editorpane_injection_chain():
    """注入点 = 预览渲染链 DOM 后处理（renderMarkdown+DOMPurify 之后）：
    ① 注入器 import 在场（clearErrataPanels + injectRevisionPanel）；
    ② refreshPreview 时序——面板先撤（writeSrcLineMapping 顶层计数不含面板）→
    映射 → 面板最后注入（不进计数、无 data-src-line 不参与落位）；
    ③ revisionsForDoc watch（fetch 晚于内容渲染到达/切文档清零两向）；
    ④ path === currentPath 守卫（迟到响应不跨文档）+ docLoading 在途门控；
    ⑤ 零渲染环境：面板 = 纯 chrome + 机械字段（escapeHtml 面），renderBody/
    files 渲染环境随卡 body 退役（injectRevisionPanel 无 env 实参）。"""
    ep = _comp("EditorPane.js")
    assert "import { clearErrataPanels, injectRevisionPanel } from '../utils/errataPanel.js'" in ep, \
        "EditorPane 未接 errataPanel 注入器"
    m = re.search(r"async function refreshPreview\(\) \{(.*?)\n    \}", ep, re.S)
    assert m, "refreshPreview 段缺失"
    seg = m.group(1)
    i_clear = seg.index("clearErrataPanels(previewHtmlEl.value)")
    i_map = seg.index("writeSrcLineMapping(")
    i_inject = seg.index("applyRevisionPanel()")
    assert i_clear < i_map < i_inject, \
        "面板注入时序错（须：先撤旧面板 → writeSrcLineMapping → 最后注入）"
    # ③ watch：数据到达重挂 + 清零退役（null 亦触发）
    assert "watch(() => state && state.revisionsForDoc, () => { applyRevisionPanel() })" in ep, \
        "缺 revisionsForDoc watch（fetch 晚到/清零两向失挂）"
    # ③b 竞态收口：docLoading 在途 = DOM 仍是旧文档 → 门控跳过注入；落定 watch 重挂
    #     （兜「修订先到被门跳过 + 内容字节相同 → localContent watch 不触发」失挂路）
    assert "if (state && state.docLoading) return" in ep, "applyRevisionPanel 缺 docLoading 门控"
    assert re.search(r"watch\(\(\) => state && state\.docLoading, \(loading\) => \{\s*\n\s*if \(!loading\) applyRevisionPanel\(\)", ep), \
        "缺 docLoading 落定重挂 watch"
    # ④ path 守卫 + 数组归一
    assert "e.path !== state.currentPath" in ep, "currentRevisions 缺 path 守卫"
    assert "Array.isArray(e.revisions) ? e.revisions : []" in ep, "currentRevisions 未归一数组"
    # ⑤ 零渲染环境（卡 body 安全链随卡退役）
    assert "renderBody" not in ep, "renderBody 渲染环境残留（面板已无 markdown 渲染面）"
    assert "injectErrataPanels" not in ep, "injectErrataPanels 残留（卡视图注入器退役）"


def test_editorpane_rendered_html_revisions_free():
    """面板不入 v-html 字符串（renderedHtml computed 零修订/勘误引用）——注入属
    renderMarkdown+DOMPurify 之后的 DOM 后处理阶段，面板 HTML 由 errataPanel.js
    自构（全 escapeHtml），不经 marked/DOMPurify 管线混入正文渲染。"""
    ep = _comp("EditorPane.js")
    m = re.search(r"const renderedHtml = computed\(\(\) => \{(.*?)\n    \}\)", ep, re.S)
    assert m, "renderedHtml computed 缺失"
    assert "rrata" not in m.group(1) and "evision" not in m.group(1), \
        "renderedHtml 混入修订历史引用（面板须走 DOM 后处理注入）"


# ── errataPanel.js 构造钉（静态）────────────────────────────────────────────

def test_revision_panel_default_collapsed():
    """默认折叠：原生 details/summary，无 open 属性（可访问性 + 零 JS）；
    壳类名 .errata-panel 保留（开问 4 留壳改造——面板壳家族不动）。"""
    src = _js("utils/errataPanel.js")
    assert "'<details class=\"errata-panel\">'" in src, "面板根缺 details（默认折叠载体）"
    assert "<summary" in src, "缺 summary（折叠头载体）"
    assert not re.search(r"<details[^>]*\sopen\b", src), "details 带 open 属性（非默认折叠）"


def test_revision_panel_head_texts():
    """面板头措辞（裁决壳形态）：「修订历史」声明 + 「· N 条」计数 + chev ▸
    （旋转动画循 .errata-chev 既有样式）。"""
    src = _js("utils/errataPanel.js")
    assert "修订历史" in src, "缺「修订历史」声明"
    assert "条" in src, "缺「· N 条」计数"
    assert "errata-chev" in src and "▸" in src, "缺 chev（折叠指示）"


def test_revision_panel_timeline_structure():
    """时间线结构钉（Q2=C/Q4/Q5/Q6 裁决面）：左细轨 + 圆点（rev-list/rev-item/
    rev-dot）、meta 行（rev-meta：date · 节「X」· #id）、一行摘要（rev-sum）、
    repo_pending 弱徽标「待仓库修订」、#id 黄铜链接 → #prop/<id>（提案页深链）、
    日期缺失降格「日期未知」（绝不造日期）。"""
    src = _js("utils/errataPanel.js")
    for cls in ("rev-list", "rev-item", "rev-dot", "rev-meta", "rev-sum",
                "rev-badge", "rev-id"):
        assert cls in src, f"缺时间线结构类：{cls}"
    assert "待仓库修订" in src, "缺 repo_pending 弱徽标文案（Q4）"
    assert "#prop/" in src, "缺 #id → #prop/<id> 提案页深链（Q1）"
    assert "节「" in src, "缺节「X」chip 形态"
    assert "日期未知" in src, "缺日期缺失降格文案"
    assert "escapeHtml" in src, "缺 escapeHtml（chrome 面动态值纪律）"


def test_revision_panel_display_only():
    """display-only 红线：零 fetch、零 api import（数据经 EditorPane 注入参数
    到达；面板自身不发请求）。"""
    src = _js("utils/errataPanel.js")
    assert "fetch(" not in src, "errataPanel.js 不得发请求（display-only）"
    assert "import { api" not in src and "from './api.js'" not in src, \
        "errataPanel.js 不得 import api（display-only）"


def test_revision_panel_no_python_string_apis():
    """跨语言搬运红线：JS 禁 Python 串 API（AGENTS「搬语义不搬函数名」）——
    casefold/rstrip/lstrip/splitlines 等零出现。"""
    src = _js("utils/errataPanel.js")
    for py_api in ("casefold", ".rstrip(", ".lstrip(", ".splitlines(", ".encode(", "decode("):
        assert py_api not in src, f"errataPanel.js 含 Python 串 API：{py_api}"


def test_revision_injection_placement():
    """落位规则（静态，裁决 C 文首）：首个标题（h1–h6 文档序）后 afterend；
    无标题 → 文首 afterbegin；空修订 → 零注入（早退）；清空面幂等
    （.errata-panel 全撤）。文末 beforeend 注入随旧卡模型退役（零残留）。"""
    src = _js("utils/errataPanel.js")
    assert "insertAdjacentHTML('afterend'" in src, "缺标题后注入（afterend）"
    assert "insertAdjacentHTML('afterbegin'" in src, "缺无标题文首兜底（afterbegin）"
    assert "querySelector('h1, h2, h3, h4, h5, h6')" in src, "缺首个标题扫描"
    assert "beforeend" not in src, "beforeend（文末注入）残留——旧卡模型落位退役"
    assert "querySelectorAll('.errata-panel')" in src, "缺面板清空面"


def test_heading_isolation_defense_retained():
    """标题隔离防御保留（面板现居文首且无标题——守卫为保险面，零行为变化）：
    ① toc.js buildToc 不进面板标题；② scrollToPreviewHeading 文本兜底扫描过滤；
    ③ app.js openDoc 延时闪光文本扫描同滤。"""
    toc = _js("utils/toc.js")
    m1 = re.search(r"export function buildToc\(previewEl\) \{(.*?)\n\}", toc, re.S)
    assert m1 and "closest('.errata-panel')" in m1.group(1), "buildToc 须排除面板标题"
    m2 = re.search(r"export function scrollToPreviewHeading\([^{]*\{(.*?)\n\}", toc, re.S)
    assert m2 and "closest('.errata-panel')" in m2.group(1), "文本兜底扫描须过滤面板标题"
    assert ".filter(h => !(h.closest && h.closest('.errata-panel')))" in _app(), \
        "openDoc 延时闪光文本扫描须过滤面板标题"


# ── node eval 行为探针 ───────────────────────────────────────────────────────

def test_build_revision_panel_probe():
    """面板构造探针：① 单面板多条目（合并时间线——旧卡模型按节多面板退役）；
    ② 头 = 修订历史 + · N 条 + chev，默认折叠（无 open）；③ 条目 = meta 行
    （date · 节「X」· #id 链接）+ 一行摘要；④ repo_pending → 弱徽标、applied →
    无徽标；⑤ 降格三态：日期缺失 → 日期未知 / 节缺失 → 无节 chip / id 缺失 →
    无链接；⑥ 空列表 → 空串（零面板）；⑦ title tooltip = 全时间戳（Q5）。"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const eq=(a,b,w)=>{if(a!==b){console.error(w+' got '+JSON.stringify(a));process.exit(1)}};"
        "const has=(h,s,w)=>{if(!h.includes(s)){console.error(w+' missing '+s);process.exit(1)}};"
        "const not=(h,s,w)=>{if(h.includes(s)){console.error(w+' must not contain '+s);process.exit(1)}};"
        "const d=new Date(2026,11,10,14,5,9);const ts=Math.floor(d.getTime()/1000);"
        # ①② 双条目单面板：合并时间线 + 折叠头
        "const h1=m.buildRevisionPanelHtml(["
        "{id:7,date:'2026-12-10',ts:ts,section:'背景',summary:'修正端口号',status:'applied'},"
        "{id:8,date:'2026-12-09',ts:0,section:'安装',summary:'',status:'repo_pending'}]);"
        "eq(h1.split('<details').length-1,1,'single merged panel');"
        "eq(h1.startsWith('<details class=\"errata-panel\">'),true,'details root');"
        "not(h1,' open','default collapsed');"
        "has(h1,'修订历史','decl');"
        "has(h1,'· 2 条','count');"
        "has(h1,'▸','chev');"
        # ③ 条目一：meta 行 + 摘要 + #id 链接
        "has(h1,'2026-12-10','date');"
        "has(h1,'节「背景」','section chip');"
        "has(h1,'href=\"#prop/7\"','id link');"
        "has(h1,'>#7<','id text');"
        "has(h1,'修正端口号','summary');"
        # ④ 徽标分态：repo_pending 有、applied 无
        "has(h1,'待仓库修订','repo_pending badge');"
        "eq(h1.split('待仓库修订').length-1,1,'badge only for repo_pending');"
        # ⑤ 降格：条目二 ts=0 → 无 title tooltip；summary 空 → 无 .rev-sum
        "not(h1,'title=\"1970','ts=0 no tooltip');"
        "eq(h1.split('rev-sum').length-1,1,'empty summary no .rev-sum');"
        # ⑦ tooltip = 全时间戳（本地时区 HH:MM:SS）
        "has(h1,'title=\"2026-12-10 14:05:09\"','full ts tooltip');"
        # ⑥ 空列表 → 空串（零面板）；非数组同
        "eq(m.buildRevisionPanelHtml([]),'','empty list no panel');"
        "eq(m.buildRevisionPanelHtml(null),'','null no panel');"
        # 降格三态单独构造：日期缺失/节缺失/id 缺失
        "const h2=m.buildRevisionPanelHtml([{date:'',section:'',summary:'x',status:'applied'}]);"
        "has(h2,'日期未知','missing date fallback');"
        "not(h2,'节「','missing section no chip');"
        "not(h2,'href=\"#prop/','missing id no link');"
        "console.log('ok')})" % mod
    )


def test_revision_panel_xss_probe():
    """XSS 钉：时间线动态值（section/summary/date）恶意注入全 escapeHtml
    （实体形态、属性上下文引号转义）；#id 链接只认整数 id（Number.isInteger
    门——恶意 id 串零链接产出）；ts 非有限数 → 零 tooltip。面板零 innerHTML
    零裸插值（构造即转义）。"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const has=(h,s,w)=>{if(!h.includes(s)){console.error(w+' missing '+s);process.exit(1)}};"
        "const not=(h,s,w)=>{if(h.includes(s)){console.error(w+' must not contain '+s);process.exit(1)}};"
        "const attrBreak='\\\"><img src=x onerror=alert(1)>';"
        "const h1=m.buildRevisionPanelHtml([{id:1,date:attrBreak,section:'<b>x</b>',"
        "summary:'<script>alert(1)</script><img src=x onerror=alert(1)>',status:'applied'}]);"
        "not(h1,'<script','date escaped');"
        "not(h1,'<b>','section escaped');"
        "not(h1,'<img','summary img escaped');"
        "has(h1,'&lt;script&gt;','entity form');"
        "has(h1,'&quot;','attribute-context quote escaped');"
        # 恶意 id：非整数 → 零链接（href 只认 Number.isInteger）
        "const h2=m.buildRevisionPanelHtml([{id:'<img src=x onerror=alert(1)>',date:'2026-12-10',"
        "section:'S',summary:'x',status:'applied'}]);"
        "not(h2,'onerror','malicious id no link');"
        "not(h2,'href=\"#prop/','malicious id no href');"
        # ts 恶意形态：字符串/NaN/负数 → 零 tooltip（Number.isFinite 门）
        "const h3=m.buildRevisionPanelHtml([{id:2,date:'2026-12-10',ts:'<b>x</b>',section:'S',summary:'y',status:'applied'}]);"
        "not(h3,'title=','string ts no tooltip');"
        "const h4=m.buildRevisionPanelHtml([{id:3,date:'2026-12-10',ts:-5,section:'S',summary:'y',status:'applied'}]);"
        "not(h4,'title=','negative ts no tooltip');"
        "console.log('ok')})" % mod
    )


def test_inject_revision_panel_probe():
    """注入位探针（裁决 C 文首）：① 有标题 → 首个标题后 afterend；② 无标题 →
    文首 afterbegin；③ 空列表 → 零注入零 DOM 触碰（早退在 querySelector 前）；
    ④ 注入 HTML = 面板构造器产物（单面板）。"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const rev=[{id:7,date:'2026-12-10',ts:0,section:'S',summary:'x',status:'applied'}];"
        # ① 标题后
        "let placed=null;"
        "const h1={insertAdjacentHTML:(pos,html)=>{placed=[pos,html]}};"
        "const c1={querySelector:sel=>(sel.includes('h1')?h1:null),"
        "insertAdjacentHTML:()=>{console.error('container must not be touched');process.exit(1)}};"
        "m.injectRevisionPanel(c1,rev);"
        "if(!placed||placed[0]!=='afterend'){console.error('after first heading');process.exit(1)}"
        "if(!placed[1].includes('errata-panel')){console.error('panel html');process.exit(1)}"
        # ② 无标题 → 文首
        "let beg=null;"
        "const c2={querySelector:()=>null,insertAdjacentHTML:(pos,html)=>{beg=[pos,html]}};"
        "m.injectRevisionPanel(c2,rev);"
        "if(!beg||beg[0]!=='afterbegin'){console.error('afterbegin fallback');process.exit(1)}"
        # ③ 空列表 → 零触碰
        "let touched=false;"
        "const c3={querySelector:()=>{touched=true;return null},"
        "insertAdjacentHTML:()=>{console.error('empty must not inject');process.exit(1)}};"
        "m.injectRevisionPanel(c3,[]);"
        "if(touched){console.error('empty must early-return before DOM');process.exit(1)}"
        # ④ null 容器 → 零报错（幂等防御）
        "m.injectRevisionPanel(null,rev);"
        "console.log('ok')})" % mod
    )


def test_clear_errata_panels_probe():
    """清空面探针（幂等）：.errata-panel 全撤；无面板零操作；null 容器零报错。"""
    mod = (JS / "utils/errataPanel.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const removed=[];"
        "const el={remove:()=>{removed.push(el)}};"
        "const c={querySelectorAll:sel=>{if(sel!=='.errata-panel'){console.error('selector');process.exit(1)}return [el]}};"
        "m.clearErrataPanels(c);"
        "if(removed.length!==1){console.error('panel not removed');process.exit(1)}"
        "m.clearErrataPanels({querySelectorAll:()=>[]});"
        "m.clearErrataPanels(null);"
        "console.log('ok')})" % mod
    )


# ── CSS 在场 ─────────────────────────────────────────────────────────────────

def test_revision_panel_css():
    """面板壳样式保留（开问 4 留壳）：#preview 作用域（压过 #preview p/a 排版
    规则）、黄铜左沿 3px、1px line 描边、radius 8、summary 折叠头 + chev 旋转；
    时间线新族：左细轨（~2px 黄铜弱色）+ 黄铜圆点（~7px 圆）、meta/sum/badge/
    id 链接（黄铜）；卡视图族零残留（.errata-md/.errata-vline/.errata-body/
    .errata-miss/.errata-sec/.errata-date 撤除）、回程 chip .errata-back 撤除。"""
    css = (TPL / "style.css").read_text(encoding="utf-8")
    # 壳保留
    assert "#preview .errata-panel {" in css, "缺面板根样式"
    assert "border-left: 3px solid var(--brass)" in css, "缺黄铜左沿（勘误卡语言）"
    assert "border: 1px solid var(--line)" in css, "缺 line 描边"
    assert "border-radius: 8px" in css, "缺 radius 8"
    assert "#preview .errata-panel > summary" in css, "缺 summary 样式"
    assert "#preview .errata-chev" in css, "缺 chev 样式"
    assert "#preview .errata-panel[open] .errata-chev" in css, "缺 chev 旋转"
    # 时间线族
    for sel in ("#preview .rev-list", "#preview .rev-item", "#preview .rev-dot",
                "#preview .rev-meta", "#preview .rev-sum", "#preview .rev-badge",
                "#preview .rev-id"):
        assert sel in css, f"缺时间线样式：{sel}"
    assert "width: 7px" in css and "border-radius: 50%" in css, "缺黄铜圆点形态（~7px 圆）"
    assert "width: 2px" in css, "缺左细轨（~2px）"
    # 卡视图族 + chip 撤除（必红→改述）
    for gone in (".errata-md", ".errata-vline", ".errata-body", ".errata-miss",
                 ".errata-sec", ".errata-date", ".errata-back", ".errata-decl",
                 ".errata-foot"):
        assert gone not in css, f"卡视图样式残留：{gone}"


# ── 语法门 ───────────────────────────────────────────────────────────────────

def test_revision_js_parses():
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