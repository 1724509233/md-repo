"""勘误修订对比（diff 视图）钉家族——用户拍板 2026-12-26：unified diff 默认 +
渲染 toggle + 词级高亮 + 铜印校对配色（灰墨删/黄铜增，弃红绿）。

覆盖三面：
  ① diff.js —— node 直载行为钉（homeVoice/chatEvents 先例，零依赖纯函数）：
     行级 LCS（未变/纯删/纯增/混合 + 守恒不变量）、词级（行内部分改 63.0→61.8、
     CJK 逐字、无公共 token）、变更行对配对、边界（空/单行/特殊字符转义/超限退化）；
  ② 模块纯净度 —— 零依赖钉（无框架/无浏览器 API 字样，node 可直载）；
  ③ style.css —— pp-cmp-*/pp-diff-* 在场 + 铜印 wash（color-mix token）+ 长行折行策略。

ProposalsPage.js 消费面静态钉在 test_proposals_page.py
（test_detail_payload_five_type_templates_exist：修订对比块/toggle/diff 默认/
curBody/revBody 消费）。浏览器目检归主会话（规则 3）。
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess

import pytest

TPL = pathlib.Path(__file__).resolve().parent.parent / "server" / "templates"
DIFF = TPL / "js" / "utils" / "diff.js"


def _run_node(js: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("node missing")
    r = subprocess.run([node, "--input-type=module", "-e", js],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"diff case {r.returncode} failed:\n{r.stdout}\n{r.stderr}"


def _mod_js(body: str) -> str:
    """node 探针壳：直载 diff.js（file URI），body 内 process.exit(N) 标记失败位。"""
    return ("import(%r).then(m=>{" + body + "\nprocess.exit(0);"
            + "\n},()=>process.exit(99))") % DIFF.as_uri()


# ────────────────────────── ① 行级 LCS ──────────────────────────

def test_diff_lines_unchanged_pure_del_pure_ins():
    """未变 → 全 ctx；纯删/纯增 → del/ins 行就位且文本序保持。"""
    _run_node(_mod_js(r"""
  const T = (rows) => rows.map(r=>r.t).join(',');
  const X = (rows) => rows.map(r=>r.text).join('|');
  // 未变 → 全 ctx
  let r = m.diffLines('a\nb\nc', 'a\nb\nc');
  if (T(r) !== 'ctx,ctx,ctx' || X(r) !== 'a|b|c') process.exit(1);
  // 纯删（中行删）
  r = m.diffLines('a\nb\nc', 'a\nc');
  if (T(r) !== 'ctx,del,ctx' || X(r) !== 'a|b|c') process.exit(2);
  // 纯增（中行增）
  r = m.diffLines('a\nc', 'a\nb\nc');
  if (T(r) !== 'ctx,ins,ctx' || X(r) !== 'a|b|c') process.exit(3);
  // 混合：改行（del+ins）+ 尾增
  r = m.diffLines('a\nb\nc', 'a\nX\nc\nd');
  if (T(r) !== 'ctx,del,ins,ctx,ins') process.exit(4);
  if (X(r) !== 'a|b|X|c|d') process.exit(5);
"""))


def test_diff_lines_conservation():
    """LCS 守恒不变量：ctx+del = 原行集、ctx+ins = 新行集（顺序不敏感——
    变更块内先删后增是展示序，守恒是语义序）。"""
    _run_node(_mod_js(r"""
  const sort = (a) => a.slice().sort().join(',');
  const r = m.diffLines('p\nq\nr\ns', 'q\nr\nx');
  const ctx = r.filter(o=>o.t==='ctx').map(o=>o.text);
  const del = r.filter(o=>o.t==='del').map(o=>o.text);
  const ins = r.filter(o=>o.t==='ins').map(o=>o.text);
  if (sort(ctx.concat(del)) !== sort(['p','q','r','s'])) process.exit(1);
  if (sort(ctx.concat(ins)) !== sort(['q','r','x'])) process.exit(2);
  // 空侧：一侧全空 → 全增/全删（空文本 = 零行，不产伪空行）
  const r2 = m.diffLines('', 'x\ny');
  if (r2.length !== 2 || r2.some(o=>o.t!=='ins')) process.exit(3);
  const r3 = m.diffLines('x\ny', '');
  if (r3.length !== 2 || r3.some(o=>o.t!=='del')) process.exit(4);
"""))


def test_diff_lines_cap_fallback():
    """行级超限退化（(m+1)×(n+1) > 2.5M cell）：全删 + 全增，守恒不变量仍立。"""
    _run_node(_mod_js(r"""
  const big = Array.from({length: 1600}, (_, i) => 'line' + i).join('\n');
  const r = m.diffLines(big, big + '\nextra');
  const n = (t) => r.filter(o=>o.t===t).length;
  // 退化 = 旧侧全删 + 新侧全增（1601 行，含 identical 前缀——病态形态宁欠勿错）
  if (n('del') !== 1600 || n('ins') !== 1601 || n('ctx') !== 0) process.exit(1);
  const sort = (a) => a.slice().sort().join(',');
  const ctx = [], del = r.filter(o=>o.t==='del').map(o=>o.text);
  const ins = r.filter(o=>o.t==='ins').map(o=>o.text);
  if (sort(ctx.concat(del)) !== sort(big.split('\n'))) process.exit(2);
  if (sort(ctx.concat(ins)) !== sort((big + '\nextra').split('\n'))) process.exit(3);
"""))


# ────────────────────────── ② 词级 diff ──────────────────────────

def test_diff_words_inline_partial():
    """行内部分改：数字 token 成整（63.0→61.8 一眼看到）、CJK 逐字、
    无公共 token → 全 del/ins；超 WORD_MAX_CHARS → null（整行标记）。"""
    _run_node(_mod_js(r"""
  // 表格行：| 2024 | 63.0 | → | 2024 | 61.8 |
  const w = m.diffWords('| 2024 | 63.0 |', '| 2024 | 61.8 |');
  if (!w) process.exit(1);
  const dels = w.filter(o=>o.t==='del').map(o=>o.text);
  const ins = w.filter(o=>o.t==='ins').map(o=>o.text);
  if (dels.join('|') !== '63.0') process.exit(2);      // 含点数字成整 token
  if (ins.join('|') !== '61.8') process.exit(3);
  const eq = w.filter(o=>o.t==='eq').map(o=>o.text).join('');
  if (!eq.includes('2024') || !eq.includes('|')) process.exit(4);
  // CJK 逐字：新增「了吗」定位
  const w2 = m.diffWords('数据更新', '数据更新了吗');
  if (w2.filter(o=>o.t==='ins').map(o=>o.text).join('') !== '了吗') process.exit(5);
  if (w2.filter(o=>o.t==='del').length !== 0) process.exit(6);
  // 无公共 token → 零 eq
  const w3 = m.diffWords('abc', 'xyz');
  if (w3.filter(o=>o.t==='eq').length !== 0) process.exit(7);
  // 超限 → null（词级细节放弃，行级仍标记）
  if (m.diffWords('x'.repeat(1201), 'y') !== null) process.exit(8);
  if (m.diffWords('x', 'y'.repeat(1201)) !== null) process.exit(9);
"""))


def test_diff_lines_word_pairing():
    """变更行对配对：del[i] ↔ ins[i] 共享词级标序；不配对/未变行无 words。"""
    _run_node(_mod_js(r"""
  const r = m.diffLines('| 营收 | 63.0 |', '| 营收 | 61.8 |');
  if (r.length !== 2) process.exit(1);
  if (r[0].t !== 'del' || r[1].t !== 'ins') process.exit(2);   // 变更块内先删后增
  if (!r[0].words || !r[1].words) process.exit(3);             // 配对行带词级
  const d = r[0].words.filter(o=>o.t==='del').map(o=>o.text).join('');
  const i = r[1].words.filter(o=>o.t==='ins').map(o=>o.text).join('');
  if (d !== '63.0' || i !== '61.8') process.exit(4);
  // 不配对（纯删行）→ 无 words
  const r2 = m.diffLines('a\nb', 'a');
  const bRow = r2.find(o=>o.t==='del');
  if (bRow.words) process.exit(5);
  // 未变行 → 无 words
  const r3 = m.diffLines('a\nb', 'a\nB2');
  if (r3[0].words) process.exit(6);
  // 单行改 → del+ins 一对
  const r4 = m.diffLines('only-old', 'only-new');
  if (r4.length !== 2 || r4[0].t !== 'del' || r4[1].t !== 'ins') process.exit(7);
  if (!r4[0].words || !r4[1].words) process.exit(8);
"""))


# ────────────────────────── ③ 边界 + 安全 ──────────────────────────

def test_diff_lines_boundaries():
    """边界：双空 → 零行；null/undefined 防呆；单行未变 → 单 ctx。"""
    _run_node(_mod_js(r"""
  if (m.diffLines('', '').length !== 0) process.exit(1);
  if (m.diffLines(null, undefined).length !== 0) process.exit(2);
  if (m.diffLines(undefined, null).length !== 0) process.exit(3);
  const r = m.diffLines('solo', 'solo');
  if (r.length !== 1 || r[0].t !== 'ctx' || r[0].text !== 'solo') process.exit(4);
  // 空文本 = 零行：'x\n' vs 'x' 只多一空行 del（尾 newline 诚实呈现）
  const r2 = m.diffLines('x\n', 'x');
  if (r2.length !== 2 || r2[0].t !== 'ctx' || r2[1].t !== 'del' || r2[1].text !== '') process.exit(5);
"""))


def test_render_diff_html_safety():
    """输出安全：全文本转义（仅自产 div/span/del/ins）；词级标签就位；空 → ''。"""
    _run_node(_mod_js(r"""
  const html = m.renderDiffHtml('<b>keep</b>\n<x>gone</x>', '<b>keep</b>\n<y>new</y>');
  // 零裸标签：用户文本里的标签一律转义（只允许自产 div/span/del/ins）
  if (html.includes('<b>') || html.includes('<x>') || html.includes('<y>')) process.exit(1);
  // ctx 行连续转义（未变行无词级拆分 → 整行 esc）
  if (!html.includes('&lt;b&gt;keep&lt;/b&gt;')) process.exit(2);
  if (!html.includes('&lt;')) process.exit(3);
  // 变更行对 → 词级 <del>/<ins> 在场
  if (!html.includes('<del class="pp-d-wdel">') || !html.includes('<ins class="pp-d-wins">')) process.exit(4);
  // 行结构：行类/符号列/源文本列
  for (const tok of ['pp-diff-row', 'pp-diff-ctx', 'pp-diff-del', 'pp-diff-ins',
                     'pp-diff-sign', 'pp-diff-src']) {
    if (!html.includes(tok)) process.exit(5);
  }
  // 符号列：-/+/· 三态
  if (!html.includes('>-<') || !html.includes('>+<') || !html.includes('>·<')) process.exit(6);
  // 空 → ''（调用方 v-if 守）
  if (m.renderDiffHtml('', '') !== '') process.exit(7);
  // 引号转义（纪律同 markdown.js escapeHtml：& < > "）
  if (!m.renderDiffHtml('a"b', 'c').includes('a&quot;b')) process.exit(8);
  // & 转义先行（防双重转义破绽：&lt; 不得再被吞）
  if (!m.renderDiffHtml('<', '>').includes('&lt;')) process.exit(9);
"""))


# ────────────────────────── ④ 模块纯净度 + 样式 ──────────────────────────

def test_diff_module_purity():
    """零依赖纯函数钉（node 可直载的前提）：无依赖引入语句、无框架/浏览器 API 字样。"""
    src = DIFF.read_text(encoding="utf-8")
    assert not re.search(r"\bimport\b", src), "diff.js 必须零依赖引入（仿 homeVoice 纯净纪律）"
    for tok in ("Vue", "window", "document", "require(", "DOM"):
        assert tok not in src, f"diff.js 出现 {tok!r}（纯净纪律）"


def test_diff_css_pins():
    """样式在场 + 铜印校对配色（用户裁 2026-12-26，替蓝琥珀；弃红绿）+ 长行折行策略（pre-wrap，不横滚）。"""
    css = (TPL / "style.css").read_text(encoding="utf-8")
    for sel in (".pp-cmp-head", ".pp-cmp-toggle", ".pp-cmp-sub", ".pp-diff",
                ".pp-diff-row", ".pp-diff-sign", ".pp-diff-src",
                ".pp-diff-ctx", ".pp-diff-del", ".pp-diff-ins",
                ".pp-d-wdel", ".pp-d-wins"):
        assert sel in css, f"style.css 缺 {sel}"
    # 铜印校对（用户裁 2026-12-26，替蓝琥珀）：删 = 灰墨 wash（ink-soft token）/
    # 增 = 黄铜 wash（brass token）——wash 走 color-mix token 单源（rgba 字面量
    # 会撞既有高亮/渐变色值，勿回退）；ins 字 = 墨、符号 = 黄铜粗
    i = css.index(".pp-diff-del {")
    seg = css[i:css.index("}", i)]
    assert "color-mix(in srgb, var(--ink-soft)" in seg, "删行底缺灰墨 wash"
    i = css.index(".pp-diff-ins {")
    seg = css[i:css.index("}", i)]
    assert "color-mix(in srgb, var(--brass)" in seg, "增行底缺黄铜 wash"
    # 词级双标记：del 删除线 / ins 粗下划线
    i = css.index(".pp-d-wdel")
    assert "line-through" in css[i:css.index("}", i)]
    i = css.index(".pp-d-wins")
    seg = css[i:css.index("}", i)]
    assert "underline" in seg and "font-weight: 600" in seg
    # 长行折行：pre-wrap + anywhere（横向滚动弃用——用户看过的 mockup 口径）
    i = css.index(".pp-diff-src")
    seg = css[i:css.index("}", i)]
    assert "pre-wrap" in seg and "anywhere" in seg
    # 窄宽加固（移动目检 420px 裁切族）：cmp-head 可 wrap——标题+toggle 超宽时
    # toggle 落次行完整可点（fit 时行为不变；headless 截图自验归目检轮）
    i = css.index(".pp-cmp-head")
    assert "flex-wrap: wrap" in css[i:css.index("}", i)]
    # 等宽源文本（diff = 源文本，执行器逐字应用）
    i = css.index(".pp-diff {")
    assert "var(--mono)" in css[i:css.index("}", i)]