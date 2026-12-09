"""IME 组合态守卫全审计面静态钉（2026-12-09）。

背景：项目反复出现「IME 组合期按回车误触发」bug。基准守卫模式 =
处理函数顶 `if (e.isComposing || e.keyCode === 229) return`（标准属性 + 旧浏览器
229 双保险；先例 = SearchPanel.onKeydown / AIChatPanel.onKeydown，钉在
test_search_page.test_s7_ime_composing_guard）。本家族钉本次审计补齐的面：

1. FileTree.onEditKeydown / onRootInputKeydown——守卫 + Enter 分支 preventDefault
2. FileTree 组合态跟踪——composing ref + 四输入 compositionstart/end + blur 确认跳过
3. FileTree 树搜索框 onKeydown——守卫先于桌面/移动两支路
4. SettingsPage.onDirKeydown——守卫先于 Esc/↑↓/Tab/Enter 分支
5. TopBar.onKeydown——document 级 Esc 关目录浮层的组合态守卫
6. SearchPanel.onTagPopEsc / onTierPopEsc——键名过滤 + 组合态守卫
   （document 级 keydown 原无键名过滤，组合期任何按键关浮层）

行为面（真实输入法选词/失焦/候选导航）静态钉验不了——须用户浏览器 + 真实输入法验收。
"""
from __future__ import annotations

import pathlib
import re

TPL = pathlib.Path(__file__).resolve().parent.parent / "server" / "templates"


def _comp(name: str) -> str:
    return (TPL / "js" / "components" / name).read_text(encoding="utf-8")


GUARD_RE = re.compile(r"if \(e\.isComposing \|\| e\.keyCode === 229\) return")


def _fn_body(src: str, header: str) -> str:
    """截函数体：`function NAME(...)` / `async function NAME(...)` 到 4 空格缩进收尾。

    这些 handler 均住 setup 顶层（4 空格缩进），体内嵌套闭合皆单行内联，非贪婪到
    `\n    }` 即函数尾（test_search_page/test_proposals_page 同源截法）。
    """
    m = re.search(re.escape(header) + r"\([^)]*\) \{(.*?)\n    \}", src, re.S)
    assert m, f"函数缺席：{header}"
    return m.group(1)


def _guard_first(seg: str, *keys: str) -> None:
    """守卫在函数体且先于全部键名分支（颠倒 = 组合期按键仍被分支吃掉）。"""
    m = GUARD_RE.search(seg)
    assert m, "IME composing 守卫缺失（isComposing || keyCode === 229）"
    for key in keys:
        assert m.start() < seg.index(key), f"守卫未先于 {key} 分支"
    assert "输入法" in seg[:m.start()], "守卫注释缺回归缘由（输入法误触发）"


# ── 1. FileTree 行内编辑 / 根新建键盘 ─────────────────────────────────────────


def test_filetree_edit_keydown_guard():
    # 重命名 + 子目录新建输入（treeOps.onEditKeydown，三输入共用）：组合期 Enter
    # 先确认候选词，不得误提交；Esc 归输入法取消组合。Enter 分支自带 preventDefault
    # （模板 .stop 只停传播不防默认，加固防复制模式丢守卫——审计项 1）。
    ft = _comp("FileTree.js")
    seg = _fn_body(ft, "function onEditKeydown")
    _guard_first(seg, "e.key === 'Enter'", "e.key === 'Escape'")
    assert "e.preventDefault(); confirmEdit()" in seg, "Enter 分支缺 preventDefault"


def test_filetree_root_input_keydown_guard():
    # 根新建输入（onRootInputKeydown）：同守卫 + Enter preventDefault（审计项 1）。
    ft = _comp("FileTree.js")
    seg = _fn_body(ft, "function onRootInputKeydown")
    _guard_first(seg, "e.key === 'Enter'", "e.key === 'Escape'")
    assert "e.preventDefault(); confirmRootInput()" in seg, "Enter 分支缺 preventDefault"


# ── 2. FileTree 组合态跟踪 + blur 确认跳过 ────────────────────────────────────


def test_filetree_composition_tracking_and_blur_skip():
    # 组合态失焦不得带半截词落盘（审计项 2）：composing ref 置位/清位 + 四输入
    # compositionstart/end 挂钩 + confirmEdit/confirmRootInput 顶部组合态跳过。
    # 重命名/新建输入同一时刻只有一个——单旗标够用，勿扩成 per-input 表。
    ft = _comp("FileTree.js")
    assert "const composing = ref(false)" in ft, "composing 旗标缺席"
    assert ft.count("@compositionstart") == 4, "compositionstart 挂钩 != 4（TreeNode 三输入 + 根输入）"
    assert ft.count("@compositionend") == 4, "compositionend 挂钩 != 4"
    assert ft.count('@compositionstart="treeOps.composing = true"') == 3, "TreeNode 侧挂钩未走 treeOps"
    assert '@compositionstart="composing = true"' in ft, "根输入挂钩缺席"
    # treeOps（reactive）与 FileTree return 双侧暴露——TreeNode 模板与根模板各自消费
    assert re.search(r"reactive\(\{ menu, editing, composing,", ft), "treeOps 未暴露 composing"
    assert re.search(r"return \{\s*searchQuery, tree, toggleDir, selectFile, skelOn, composing,", ft), \
        "FileTree return 未暴露 composing"
    # blur 确认双入口的组合态跳过（Enter 路径已被各自 keydown 守卫拦住，此处兜 blur 路）
    seg_edit = _fn_body(ft, "async function confirmEdit")
    assert seg_edit.lstrip().startswith("if (composing.value) return"), "confirmEdit 缺组合态跳过"
    seg_root = _fn_body(ft, "function confirmRootInput")
    assert seg_root.lstrip().startswith("if (composing.value) return"), "confirmRootInput 缺组合态跳过"
    # 新编辑会话起点复位旗标（防组合中输入被卸载留下的滞留旗标吞掉后续 blur 确认）
    assert "composing.value = false" in _fn_body(ft, "function startRename"), "startRename 未复位旗标"
    assert "composing.value = false" in _fn_body(ft, "function startNew"), "startNew 未复位旗标"


# ── 3. FileTree 树搜索框 ─────────────────────────────────────────────────────


def test_filetree_search_keydown_guard():
    # 树搜索框（onKeydown）：移动支路 Enter→pickResult→openDoc 误跳转是主回归面；
    # 桌面支路（isDesktop 提前 return）Esc 清词同让位组合期（审计项 4）。
    ft = _comp("FileTree.js")
    seg = _fn_body(ft, "function onKeydown")
    _guard_first(seg, "props.isDesktop", "e.key === 'ArrowDown'", "e.key === 'ArrowUp'",
                 "e.key === 'Enter'", "e.key === 'Escape'")


# ── 4. SettingsPage 隐私目录输入 ─────────────────────────────────────────────


def test_settings_dir_keydown_guard():
    # 隐私目录输入（onDirKeydown）：Enter 成标签 + ↑↓/Tab 分支会抢输入法候选导航键
    # （审计项 3）。Esc 分支同守——组合期 Esc 归输入法。
    sp = _comp("SettingsPage.js")
    seg = _fn_body(sp, "function onDirKeydown")
    _guard_first(seg, "e.key === 'Escape'", "e.key === 'ArrowDown'", "e.key === 'ArrowUp'",
                 "e.key === 'Tab'", "e.key === 'Enter'")


# ── 5. TopBar 目录浮层 Esc + SearchPanel tag/tier 浮层 Esc ───────────────────


def test_topbar_toc_esc_guard():
    # document 级 Esc 关目录浮层（审计相邻发现）：组合期 Esc 应先取消组合，不关浮层。
    tb = _comp("TopBar.js")
    seg = _fn_body(tb, "function onKeydown")
    _guard_first(seg, "e.key === 'Escape'")


def test_searchpanel_pop_esc_key_filter_and_guard():
    # tag/tier 浮层 Esc handler 注册在 document keydown，原无键名过滤——审计称
    # 「组合期任何按键都会关浮层」，核实属实（原形 `function onTagPopEsc() { ... }`
    # 无参无过滤）。修形 = 键名过滤 + isComposing 守卫（审计项 5）。
    sp = _comp("SearchPanel.js")
    for name, flag in (("onTagPopEsc", "tagsPopOpen.value = false"),
                       ("onTierPopEsc", "showTierPop.value = false")):
        seg = _fn_body(sp, f"function {name}")
        assert "e.key !== 'Escape'" in seg, f"{name} 缺键名过滤（组合期任意键关浮层）"
        assert "e.isComposing" in seg and "e.keyCode === 229" in seg, f"{name} 缺 IME 守卫"
        assert flag in seg, f"{name} 缺旗标写入"
        # 守卫先于旗标写入（颠倒 = 组合期按键仍关浮层）
        assert seg.index("e.key !== 'Escape'") < seg.index(flag), f"{name} 键名过滤未在写入前"