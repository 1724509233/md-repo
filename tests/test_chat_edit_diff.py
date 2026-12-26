"""聊天窗 edit_doc 详情 diff 复用钉家族——用户拍板 2026-12-26：勘误「修订对比」
diff 能力（diff.js renderDiffHtml）复用到聊天窗 edit_doc 工具调用的详情展开。

覆盖四面：
  ① 消费面 —— AIChatPanel.js import diff.js（复用勿复制）+ editDocDiff 方法契约
     （仅 edit_doc、双空 → '' 回退、源文键缓存）+ 模板形态（diff 容器取代 args
     JSON pre、JSON 降 v-else 兜底、result 槽不动）；
  ② CSS 去作用域 —— pp-diff-* diff 本体规则须为顶层类选择器（全局可达，聊天
     气泡 #ai-panel 上下文直用；pp- 前缀是命名非作用域）；聊天侧仅加内滚上限
     覆盖（400px 浮窗气泡收窄，提案侧 460px 不动）；
  ③ 单一源 —— 聊天侧不复制 diff 色值/类族（铜印 wash 计数钉）；
  ④ 语法门 —— node --check（ES Module 解析，test_proposals_page 先例）。

diff.js 模块行为钉在 test_diff_view.py（本轮零改动该文件）；ProposalsPage 消费面
钉在 test_proposals_page.py（外观零变化回归归其既有钉 + 全量 pytest）。
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import tempfile

import pytest

TPL = pathlib.Path(__file__).resolve().parent.parent / "server" / "templates"
AI = TPL / "js" / "components" / "AIChatPanel.js"
CSS = TPL / "style.css"


def _ai():
    return AI.read_text(encoding="utf-8")


def _css():
    return CSS.read_text(encoding="utf-8")


# ────────────────────────── ① 消费面 ──────────────────────────

def test_chat_panel_imports_diff_js():
    """复用勿复制：AIChatPanel 消费 diff.js renderDiffHtml（模块约定同 ProposalsPage）。"""
    src = _ai()
    assert "import { renderDiffHtml } from '../utils/diff.js'" in src


def test_edit_doc_diff_method_contract():
    """editDocDiff 契约：仅 edit_doc 渲染；双空 → ''（模板落回 JSON pre）；
    按源文键缓存（args 随 tool_call 块一次性装配不可变——renderedHtml _htmlSrc 同纪律）。"""
    src = _ai()
    assert "function editDocDiff(block)" in src
    assert "block.name !== 'edit_doc'" in src            # 非 edit_doc → ''
    assert "if (!oldS && !newS) return ''" in src        # 双空 → ''（不出空 diff 框）
    assert "renderDiffHtml(oldS, newS)" in src          # 单一源消费点
    assert "_diffSrc" in src and "_diffHtml" in src     # 缓存对（源文键 + 产物）
    assert re.search(r"toolKeyParam, toolResultSummary,\s*editDocDiff", src), \
        "editDocDiff 须进 setup return（模板可见）"


def test_tool_detail_template_shape():
    """详情形态：diff 取代 args JSON pre（edit_doc 且 diff 非空），JSON 降 v-else
    兜底（双空 diff / 其他工具类型）；result 槽不动（独立槽保留）。"""
    src = _ai()
    # diff 容器：edit_doc 守卫 + v-html 消费 + 容器类（钉锚）
    assert "v-if=\"block.name === 'edit_doc' && editDocDiff(block)\"" in src
    assert 'v-html="editDocDiff(block)"' in src
    assert 'class="tool-diff"' in src
    # JSON pre 降为 v-else 兜底（形态即契约：取代而非共存）
    assert '<pre v-else class="tool-pre">{{ JSON.stringify(block.args, null, 2) }}</pre>' in src
    # result 槽不动
    assert "tool-result-slot" in src and "tool-result-pre" in src


# ────────────────────────── ② CSS 去作用域 ──────────────────────────

def test_diff_body_css_top_level_reachable():
    """去作用域钉：pp-diff-* diff 本体规则须为顶层类选择器（行首、不嵌套于任何
    容器）——全局可达，聊天气泡（#ai-panel 内 .tool-detail）上下文直用。
    若日后被改为提案页容器嵌套形态（如 .pp-page .pp-diff），此钉失败。"""
    css = _css()
    for sel in (".pp-diff {", ".pp-diff-row {", ".pp-diff-sign {", ".pp-diff-src {",
                ".pp-diff-ctx ", ".pp-diff-del {", ".pp-diff-del ", ".pp-diff-ins {",
                ".pp-d-wdel {", ".pp-d-wins {"):
        assert re.search(r"^" + re.escape(sel), css, re.M), \
            f"{sel.strip()} 非顶层选择器（去作用域破：聊天上下文不可达）"


def test_chat_diff_height_cap_override():
    """聊天侧上下文覆盖：仅收窄内滚上限（400px 浮窗气泡少占高），diff 本体样式
    全部复用 .pp-diff 单一源；提案侧 460px 不动。覆盖不得夹带第二套样式本体。"""
    css = _css()
    i = css.index("#ai-panel .pp-diff")
    seg = css[i:css.index("}", i)]
    assert "max-height" in seg
    for tok in ("background", "rgba", "font-family"):
        assert tok not in seg, f"聊天 diff 覆盖不得携带样式本体（{tok}）"


# ────────────────────────── ③ 单一源 ──────────────────────────

def test_no_second_diff_style_family():
    """单一源：铜印 wash 参考值只存在于 pp-diff/pp-d 分节（del/ins 行底 +
    wdel/wins 词级四级各一值）；聊天侧 JS 不得内联复制色值。"""
    css = _css()
    for wash in ("var(--ink-soft) 12%", "var(--brass) 15%",
                 "var(--ink-soft) 28%", "var(--brass) 24%"):
        assert css.count(f"color-mix(in srgb, {wash}") == 1, \
            f"{wash} wash 出现第二处（第二套 diff 样式苗头）"
    ai = _ai()
    for wash in ("var(--ink-soft) 12%", "var(--brass) 15%"):
        assert wash not in ai, f"聊天侧 JS 内联复制 {wash}（第二套 diff 样式苗头）"


# ────────────────────────── ④ 语法门 ──────────────────────────

def test_ai_chat_panel_js_parses():
    """语法门：组件按 ES Module 解析（node --check）——跨语言搬运/手滑语法先拦。"""
    node = shutil.which("node")
    if not node:
        pytest.skip("node missing")
    with tempfile.TemporaryDirectory() as td:
        dst = pathlib.Path(td) / "AIChatPanel.mjs"
        dst.write_text(_ai(), encoding="utf-8")
        subprocess.run([node, "--check", str(dst)], check=True, timeout=30)