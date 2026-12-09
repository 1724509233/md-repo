"""机器区（index/ 等）前端回显 + 写抑制静态钉家族。

契约（后端线并行实现，前端按此编码）：
1. GET /api/index-files → {files: [{path, size}]}——顶层 index/ 下 .md 平铺清单；
2. web 写路由对机器区首段路径 403——UI 抑制入口，403 只是深链/直连 API 兜底。

钉形态：源文本正则/包含断言（test_ui.py / test_search_page.py 先例）；
谓词行为钉走 node eval 探针（test_immersive_shell._run_node 先例）；
语法门 node --check（test_proposals_page 先例）。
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


# ── 谓词本体（utils/machineZone.js）──────────────────────────────────────────

def test_machine_zone_util_predicate_behavior():
    """首段谓词行为钉：index/ + 点前缀命中；深层同名不误伤；大小写/反斜杠归一。"""
    mod = (JS / "utils/machineZone.js").as_uri()
    _run_node(
        "import(%r).then(m=>{"
        "const dq=(a,b,w)=>{if(a!==b){console.error(w);process.exit(1)}};"
        # 首段命中
        "dq(m.isMachineZone('index'),true,'index root');"
        "dq(m.isMachineZone('index/errata/x.md'),true,'index nested');"
        "dq(m.isMachineZone('.sync/x'),true,'dot dir');"
        "dq(m.isMachineZone('.trash'),true,'dot root');"
        # 非机器区
        "dq(m.isMachineZone('notes/x.md'),false,'normal');"
        "dq(m.isMachineZone(''),false,'empty');"
        "dq(m.isMachineZone(null),false,'null');"
        # 深层同名不误伤（与 privacy 首段口径同形）
        "dq(m.isMachineZone('notes/index/x.md'),false,'deep index not hit');"
        # 大小写不敏感 + 反斜杠归一（Windows 路径形）
        "dq(m.isMachineZone('INDEX/x.md'),true,'case insensitive');"
        "dq(m.isMachineZone('notes\\\\index\\\\x.md'),false,'backslash deep not hit');"
        "dq(m.isMachineZone('.SYNC/x'),true,'dot case insensitive');"
        # 根行谓词：锁 glyph 只挂根行本体，子级仅继承色调
        "dq(m.isMachineZoneRoot('index'),true,'index root row');"
        "dq(m.isMachineZoneRoot('index/errata'),false,'index child no lock');"
        "dq(m.isMachineZoneRoot('.sync'),true,'dot root row');"
        "dq(m.isMachineZoneRoot('.sync/x'),false,'dot child no lock');"
        "dq(m.isMachineZoneRoot('notes'),false,'normal no lock');"
        "console.log('ok')})" % mod
    )


def test_machine_zone_util_no_write_interception():
    """display-only 模块红线：只做判定，零依赖——不 import、不发请求、不碰 api。"""
    src = _js("utils/machineZone.js")
    assert "import " not in src, "machineZone.js 必须零依赖纯函数（硬门在服务端）"
    assert "fetch(" not in src, "machineZone.js 不得发请求"
    assert "export function isMachineZone(" in src and "export function isMachineZoneRoot(" in src, \
        "两谓词导出缺位"


# ── api.js fetcher ───────────────────────────────────────────────────────────

def test_api_get_index_files_fetcher():
    """getIndexFiles 存在：ok-check 直取、非 ok 抛错带 status；不复用树缓存语义。"""
    api = _js("api.js")
    m = re.search(r"async getIndexFiles\(\) \{(.*?)\n  \},", api, re.S)
    assert m, "api.js 缺 getIndexFiles"
    seg = m.group(1)
    assert "fetch('/api/index-files')" in seg, "getIndexFiles 未打 /api/index-files"
    assert "if (!res.ok) throw" in seg, "getIndexFiles 缺 ok-check 抛错"
    # 「每次要数据」型：不得带 ETag 三态/树缓存语义（getDocs 304→null / no-store 皆非）
    assert "If-None-Match" not in seg and "304" not in seg and "no-store" not in seg, \
        "getIndexFiles 不得复用 getDocs/getDocsRaw 的树缓存语义"


# ── FileTree 虚拟节点 + lazy ─────────────────────────────────────────────────

def test_filetree_virtual_index_node_injected():
    """虚拟 index/ 根级节点：代码内固定注入（不在 props.dirs），filterActive 同规则隐藏。"""
    ft = _comp("FileTree.js")
    assert "const INDEX_ROOT = 'index'" in ft, "缺 INDEX_ROOT 常量"
    assert "const indexState = reactive({ files: null, loading: false, error: false })" in ft, \
        "缺模块级 lazy 缓存态"
    m = re.search(r"if \(!filterActive\.value\) \{(.*?)\n      \}", ft, re.S)
    assert m, "tree computed 缺 filterActive 注入块"
    seg = m.group(1)
    assert "for (const d of props.dirs) ensureDir(d)" in seg, "props.dirs 播种丢失"
    assert "ensureDir(INDEX_ROOT)" in seg, "虚拟 index 节点未在 filterActive 门内注入"
    assert "if (Array.isArray(indexState.files)) feedFiles(indexState.files)" in seg, \
        "lazy 清单未喂入树（count 徽标/countFiles 机制依赖此喂入）"
    # 文件入树共用喂入函数（后端 files 与 index-files 清单同口径：建中间目录 + 去 .md）
    assert "function feedFiles(list) {" in ft, "缺 feedFiles 共用喂入"


def test_filetree_lazy_fetch_triggers():
    """lazy：首次展开才 fetch；toggleDir 与 expandToPath（深链/F2 定位路）双触发；幂等。"""
    ft = _comp("FileTree.js")
    assert "const data = await api.getIndexFiles()" in ft, "ensureIndexFiles 未调 api.getIndexFiles"
    assert "if (indexState.files !== null || indexState.loading) return" in ft, \
        "ensureIndexFiles 缺幂等守卫（已缓存/在途 no-op）"
    # 触发点 1：toggleDir 展开支
    m = re.search(r"function toggleDir\(dirPath\) \{(.*?)\n    \}", ft, re.S)
    assert m and "if (dirPath === INDEX_ROOT) ensureIndexFiles()" in m.group(1), \
        "toggleDir 展开未触发 lazy fetch"
    # 触发点 2：expandToPath 祖先前缀（深链 #doc/index/x.md 不经 toggleDir）
    m = re.search(r"function expandToPath\(path\) \{(.*?)\n    \}", ft, re.S)
    assert m and "if (prefix === INDEX_ROOT) ensureIndexFiles()" in m.group(1), \
        "expandToPath 未触发 lazy fetch（深链路盲区）"


def test_filetree_fetch_failure_no_crash():
    """失败形态：files=[] + error 旗标（节点保留），hint 行三态（加载/失败/空）不崩树。"""
    ft = _comp("FileTree.js")
    m = re.search(r"} catch \(e\) \{\n    indexState\.files = \[\].*?\n    indexState\.error = true", ft)
    assert m, "fetch 失败未落空清单 + error 旗标"
    assert "provide('treeState', { expandedDirs, indexState })" in ft, \
        "indexState 未经 treeState 提供给递归层（hint 行消费面）"
    hint = ft[ft.index("机器区空态/hint"):]  # 注释锚在 div 之前（v-if 先于 class 出现）
    assert 'v-if="isMachineRoot(dirPath) && !node.files.length && !Object.keys(node.dirs).length"' in hint[:300], \
        "hint 行未限定机器区根节点 + 空子项"
    assert "treeState.indexState.loading" in hint and "加载…" in hint, "缺加载态 hint"
    assert "treeState.indexState.error" in hint and "索引清单暂不可用" in hint, "缺失败态 hint"


def test_filetree_visual_language_reuses_privacy():
    """视觉循隐私既有语言：弱色调复用 .tree-priv 类；锁 glyph 复用 .priv-lock + ICONS.lock；
    锁只挂机器区根行（子级仅继承色调）；tooltip 文案与隐私区分。"""
    ft = _comp("FileTree.js")
    # 目录行/文件行弱色调：isPriv || isMachine 同绑定复用 tree-priv 类（零新 CSS 类）
    assert "'tree-priv': isPriv(childPath(name)) || isMachine(childPath(name))" in ft, "目录行缺机器区弱色调"
    assert "'tree-priv': isPriv(f.path) || isMachine(f.path)" in ft, "文件行缺机器区弱色调"
    # 锁 glyph：根行本体（isMachineRoot），文案「机器区 · 只读」
    assert '<span v-if="isMachineRoot(childPath(name))" class="priv-lock" title="机器区 · 只读" v-html="ICONS_LOCAL.lock"></span>' in ft, \
        "机器区锁 glyph 缺位/文案错"
    # 隐私文案原样保留（两语义 tooltip 区分）
    assert 'title="隐私目录，模型不可见"' in ft, "隐私锁文案被动过"


# ── FileTree 写 affordance 抑制 ──────────────────────────────────────────────

def test_filetree_write_menu_suppressed():
    """菜单抑制全集：openMenu 机器区早退（零写项不弹浮层）；startRename/startNew 二道守卫；
    ⋯ 钮行内隐藏（死控件不留）。"""
    ft = _comp("FileTree.js")
    m = re.search(r"function openMenu\(e, path, isDir, isRoot = false\) \{(.*?)\n      const menuW", ft, re.S)
    assert m and "if (!isRoot && isMachineZone(path)) return" in m.group(1), \
        "openMenu 缺机器区早退"
    m = re.search(r"function startRename\(path, isDir\) \{(.*?)\n      const name", ft, re.S)
    assert m and "if (isMachineZone(path)) return" in m.group(1), "startRename 缺机器区守卫"
    m = re.search(r"function startNew\(dirPath, mode\) \{(.*?)\n      composing", ft, re.S)
    assert m and "if (isMachineZone(dirPath)) return" in m.group(1), \
        "startNew 缺机器区父守卫（index/ 不得为新建父）"
    # ⋯ 钮：目录行与文件行双处 v-if 隐藏
    assert '<button v-if="!isMachine(childPath(name))" class="tree-more' in ft, "目录行 ⋯ 钮未隐藏"
    assert '<button v-if="!isMachine(f.path)" class="tree-more' in ft, "文件行 ⋯ 钮未隐藏"


def test_filetree_drag_suppressed():
    """拖拽抑制：canDropOn 拒机器区目标；onDragStart 拒机器区源；行内 draggable=false；
    onDrop/onNavDrop 源守卫（二道）。"""
    ft = _comp("FileTree.js")
    m = re.search(r"function canDropOn\(dirPath\) \{(.*?)\n    \}", ft, re.S)
    assert m and "if (isMachineZone(dirPath)) return false" in m.group(1), \
        "canDropOn 未拒机器区子树为移动目标"
    m = re.search(r"function onDragStart\(e, path, isDir\) \{(.*?)\n      dragPath", ft, re.S)
    assert m and "if (isMachineZone(path)) return" in m.group(1), "onDragStart 未拒机器区源"
    assert ':draggable="!isMachine(childPath(name))"' in ft, "目录行 draggable 未收"
    assert ':draggable="!isMachine(f.path)"' in ft, "文件行 draggable 未收"
    # drop 落点二道守卫（源侧）
    assert "if (!from || isMachineZone(from)) return" in ft, "onNavDrop 缺机器区源守卫"
    assert "if (!from || isMachineZone(from) || !canDropOn(targetDir)) return" in ft, \
        "onDrop 缺机器区源守卫"


# ── 查看器只读（app.js / TopBar / EditorPane / RightDock）───────────────────

def test_viewer_readonly_app_js():
    """app.js 谓词接入全集：setMode 拒进编辑；openDoc 强制预览（编辑态携入路）；
    saveWithRetry 兜底；深链 ?edit 三支（boot/异路径/同路径 mode-only）忽略。"""
    app = _app()
    assert "import { isMachineZone } from './utils/machineZone.js'" in app, "app.js 未接谓词"
    assert "const docMachine = computed(() => !!state.currentPath && isMachineZone(state.currentPath))" in app, \
        "缺 docMachine computed"
    assert "docHeadSegs, docPrivate, docMachine, hasDoc, onRevealTree," in app, "docMachine 未入 setup return"
    # setMode 单向锁扩展（404 同策：拒进编辑、放行回预览）
    assert "if (mode === 'edit' && (state.docMissing || isMachineZone(state.currentPath))) return" in app, \
        "setMode 缺机器区守卫"
    # openDoc 强制预览（编辑态 carry-over 击穿路收口）
    assert "if ((fromLink && !heading) || isMachineZone(path)) state.previewMode = true" in app, \
        "openDoc 未对机器区强制预览"
    # 保存残余路径（Ctrl+S → saveWithRetry）
    assert "if (isMachineZone(state.currentPath)) return" in app, "saveWithRetry 缺机器区兜底"
    # 深链三支
    assert "if (h.mode === 'edit' && !isMachineZone(h.path)) state.previewMode = false" in app, \
        "applyInitialHash 未忽略机器区 ?edit"
    assert "state.previewMode = h.mode !== 'edit' && !isMachineZone(h.path)" in app, \
        "hashchange 异路径支未忽略机器区 ?edit"
    assert "state.previewMode = h.mode !== 'edit' && !isMachineZone(state.currentPath)" in app, \
        "hashchange 同路径 mode-only 支未忽略机器区 ?edit"


def test_viewer_doc_head_badge():
    """桌面 doc-head 弱提示徽标：「机器区 · 只读」（doc-lock 同形态，与隐私徽标并列区分）。"""
    app = _app()
    assert '<span v-if="docMachine" class="doc-lock" title="机器区 · 只读">' in app, \
        "doc-head 缺机器区徽标"
    assert "机器区 · 只读</span>" in app, "doc-head 徽标文案错"


def test_viewer_topbar_readonly():
    """TopBar（移动面）：徽标 + 编辑/保存四处 disabled 扩展；下载（读面）不受影响。"""
    tb = _comp("TopBar.js")
    assert "const docMachine = computed(() => !!props.currentPath && isMachineZone(props.currentPath))" in tb, \
        "TopBar 缺 docMachine computed"
    assert '<span v-if="docMachine" class="priv-badge" title="机器区 · 只读">' in tb, "TopBar 缺机器区徽标"
    # 编辑（mode-pill + 更多菜单）与保存（桌面钮 + 更多菜单）四处 disabled
    assert tb.count(':disabled="!currentPath || docMissing || docMachine"') == 4, \
        "TopBar 编辑/保存 disabled 扩展数不为 4（mode-pill 编辑/桌面保存/菜单编辑/菜单保存）"
    # 下载钮保持读面可用（disabled 绑定不含 docMachine）
    assert ':disabled="!currentPath || docMissing"' in tb, "下载钮 disabled 绑定被动过"
    m = re.search(r'title="下载" aria-label="下载">', tb)
    assert m, "下载钮缺位"


def test_viewer_editorpane_readonly():
    """EditorPane：✎ 钮不渲染；landOn/landCell 落位静默；textarea 双保险禁用。"""
    ep = _comp("EditorPane.js")
    assert "const docReadonly = computed(() => !!state && isMachineZone(state.currentPath))" in ep, \
        "EditorPane 缺 docReadonly computed"
    assert ep.count("if (state?.docMissing || docReadonly.value) return") == 2, \
        "landOn/landCell 机器区守卫数不为 2"
    assert '<button v-if="!docReadonly" id="block-edit-btn"' in ep, "✎ 钮未按只读隐藏"
    assert ':disabled="docMissing || docReadonly"' in ep, "textarea 未加只读禁用"
    assert "docReadonly" in ep[ep.index("return { editorEl"):], "docReadonly 未入 setup return"


def test_viewer_rightdock_readonly():
    """RightDock（桌面 dock）：模式/保存/重命名/删除四钮禁用；runDelete 二道守卫；
    下载/目录/关联/文件（读面/导航面）不受影响。"""
    rd = _comp("RightDock.js")
    assert "const docMachine = computed(() => !!props.currentPath && isMachineZone(props.currentPath))" in rd, \
        "RightDock 缺 docMachine computed"
    assert ':disabled="mode !== \'edit\' && (docMissing || docMachine)"' in rd, \
        "模式钮缺机器区单向锁（锁进编辑、放行回预览）"
    assert rd.count(':disabled="docMissing || docMachine"') == 3, \
        "保存/重命名/删除 disabled 扩展数不为 3"
    assert "if (props.docMissing || docMachine.value || !props.currentPath) return" in rd, \
        "runDelete 缺机器区二道守卫"
    # 下载钮 = 读面保留（disabled 仅 docMissing）
    assert ':disabled="docMissing" @click="$emit(\'download\')"' in rd, "下载钮被动过（读面应保留）"


# ── tooltip 文案口径 ─────────────────────────────────────────────────────────

def test_tooltip_texts_machine_vs_privacy():
    """「机器区 · 只读」三面齐（树锁/桌面徽标/移动徽标）；隐私文案「隐私目录，模型不可见」
    「模型不可见」原样——两语义 tooltip 区分不得混用。"""
    ft, app, tb = _comp("FileTree.js"), _app(), _comp("TopBar.js")
    assert "机器区 · 只读" in ft and "机器区 · 只读" in app and "机器区 · 只读" in tb, \
        "机器区 tooltip 未三面齐"
    assert "隐私目录，模型不可见" in ft, "隐私 tooltip 文案丢失（树）"
    assert "模型不可见" in tb and "模型不可见" in app, "隐私徽标文案丢失（顶栏/桌面头行）"


# ── 语法门 ───────────────────────────────────────────────────────────────────

def test_machine_zone_js_parses():
    """语法门：本轮全部改动 JS 按 ES Module 解析（node --check）。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("node missing")
    files = ["app.js", "api.js", "utils/machineZone.js",
             "components/FileTree.js", "components/TopBar.js",
             "components/EditorPane.js", "components/RightDock.js"]
    with tempfile.TemporaryDirectory() as td:
        for rel in files:
            dst = pathlib.Path(td) / (rel.replace("/", "_") + ".mjs")
            dst.write_text(_js(rel), encoding="utf-8")
            subprocess.run([node, "--check", str(dst)], check=True, timeout=30)