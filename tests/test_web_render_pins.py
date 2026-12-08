"""web 渲染静态钉 — Task 10：frontmatter wikilink 搭车修复（2026-12-08 supersession-readside）。

bug 根因：`frontmatterValueHtml` 的 flow-list 启发式（`startsWith('[') && endsWith(']')`）
把含 `[[` 的值（如取代声明 `superseded_by: "[[X]]"`）误判为 YAML 流式序列 → 剥外层括号
→ 渲染成 `[X]` 胶囊（括号减半 + 胶囊化）；正文专属的 `wikilinkToMd` 预处理碰不到元数据卡。

修法路由（brief 逐字）：含 `[[` 的值路由到正文同款 vault link 机制
（wikilinkToMd → marked.parseInline → DOMPurify，href 同形 → 点击委托自动生效）；
无 linkCtx → escapeHtml 原样（不产伪链接、不出胶囊）；纯列表（无 `[[`）胶囊行为不动。

房规：`Path(__file__).resolve().parents[1]` 锚定仓库根（静态钉先例：Task 9
test_supersession_readside.py）。
"""
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = (_REPO_ROOT / "server" / "templates" / "js" / "utils" / "markdown.js").read_text(encoding="utf-8")


def _fn_body(name: str) -> str:
    """顶层函数体：`function <name>` 起，至下一个顶层函数定义前。"""
    rest = SRC[SRC.index("function " + name):]
    nxt = rest.find("\nfunction ", 10)
    return rest if nxt == -1 else rest[:nxt]


def test_fm_value_html_signature_threaded():
    assert "function frontmatterValueHtml(value, linkCtx)" in SRC
    assert "buildFrontmatterCard(entries, linkCtx)" in SRC   # 线程化签名钉


def test_wikilink_routing_precedes_flow_list():
    # frontmatterValueHtml 函数体内 [[ 路由分支必须先于 startsWith('[') 胶囊分支
    fn = _fn_body("frontmatterValueHtml")
    assert fn.index("[[") < fn.index("startsWith('['")


def test_fm_threading_chain_call_sites():
    # 线程链：renderMarkdown → buildFrontmatterCard → fmCellHtml → value/subs 全带 linkCtx
    assert "function fmCellHtml(e, linkCtx)" in SRC
    assert "function fmSubsHtml(e, linkCtx)" in SRC
    cell = _fn_body("fmCellHtml")
    assert "frontmatterValueHtml(e.value, linkCtx)" in cell
    assert "fmSubsHtml(e, linkCtx)" in cell


def test_wikilink_no_linkctx_keeps_raw_text():
    # 无上下文 → escapeHtml(value) 原样：[[ 分支内必须有 !linkCtx 守卫
    # （不产伪链接也不出胶囊——与正文「缺上下文时 [[...]] 保留原样」同纪律）
    fn = _fn_body("frontmatterValueHtml")
    head = fn[:fn.index("startsWith('['")]
    assert "!linkCtx" in head
    assert "escapeHtml(v)" in head


def test_wikilink_route_reuses_body_link_mechanism():
    # 正文同款机制：parseInline（正文用 marked.parse，parseInline 仅 frontmatter 侧新增）；
    # sanitize 的 ADD_ATTR 必须放行 data-vault-path / data-vault-anchor——否则
    # app.js 点击委托选择器 a.md-softlink[data-vault-path] 不命中 → 链接静默不可点。
    assert "marked.parseInline" in SRC
    attrs = re.findall(r"ADD_ATTR:\s*\[([^\]]*)\]", SRC)
    assert attrs, "missing ADD_ATTR array"
    for a in attrs:
        assert "data-vault-path" in a and "data-vault-anchor" in a


def test_fm_card_map_call_site_threaded():
    # entries.map 调用位显式传 linkCtx：回归成 entries.map(fmCellHtml) 直传会把数组
    # index 当 linkCtx（index 0 falsy → 首格静默无 ctx；index ≥1 truthy-but-not-a-ctx
    # → resolveVaultLink 收到数字）——签名钉全绿放行，调用位必须单独钉（评审 Minor #2）
    assert "entries.map(e => fmCellHtml(e, linkCtx))" in SRC


def test_pure_list_chip_behavior_kept():
    # 纯列表（无 [[）胶囊行为不动：tag-chip 标记仍在（tags: [a, b] 设计稿样例 B）
    assert "tag-chip" in SRC