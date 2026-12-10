"""errata_span 节 span/命中校验模块钉（spec 2026-12-09-errata-direct-edit §3.1/§3.3）。

钉面：唯一命中 span 边界（[标题行, 最后内容行]，周围空行不入 span）/ 多命中 →
Ambiguous / 未找到 → None / 标题级别漂移（## A→### A）→ None / 归一单一源
（core.text.normalize_text，archive 再导出同体——禁另写）/ replace_section
逐字节（新文 = 原文以 revised 替换 span，周围空行原样保留）/ 节首尾空行
span 级收敛（剥除参与匹配，替换时不吃掉）。
"""
from __future__ import annotations

from server.core.text import normalize_text
from server.services.archive import normalize_text as archive_normalize_text
from server.vault.orchestration.errata_span import (
    Ambiguous,
    SectionSpan,
    extract_unique_section,
    find_section_spans,
    normalize_doc,
    replace_section,
    section_text,
)

# lines: 0 "# T" | 1 "" | 2 "## A" | 3 "" | 4 "foo" | 5 "bar" | 6 ""
#        | 7 "## B" | 8 "" | 9 "tail" | 10 ""（尾换行的空末元素）
DOC = "# T\n\n## A\n\nfoo\nbar\n\n## B\n\ntail\n"


# ── span 边界 / 命中 ──────────────────────────────────────────────────────


def test_unique_hit_span_boundaries():
    # span = [标题行, 节内最后内容行]（含端点）；边界 = 下一个同级/更高级
    # heading（exclusive）；节内空行（标题后/内容间）属节，周围空行不入 span。
    assert find_section_spans(DOC, "## A") == [
        SectionSpan(start=2, end=5, heading="## A")]


def test_bare_and_breadcrumb_forms_converge():
    # norm_heading_text 归一：裸文本/面包屑与 heading 行形态收敛同串。
    assert find_section_spans(DOC, "A") == find_section_spans(DOC, "## A")
    assert find_section_spans(DOC, "T > A") == find_section_spans(DOC, "## A")


def test_deeper_child_section_belongs_to_parent():
    # lines: 0 "# T" | 1 "" | 2 "## A" | 3 "" | 4 "parent" | 5 ""
    #        | 6 "### A1" | 7 "" | 8 "child" | 9 "" | 10 "## B" | 11 ""
    doc = "# T\n\n## A\n\nparent\n\n### A1\n\nchild\n\n## B\n"
    spans = find_section_spans(doc, "## A")
    assert spans == [SectionSpan(start=2, end=8, heading="## A")]
    assert section_text(doc, spans[0]) == "## A\n\nparent\n\n### A1\n\nchild"


def test_multi_hit_returns_all_spans_and_ambiguous():
    # lines: 0 "# T" | 1 "" | 2 "## A" | 3 "first" | 4 "" | 5 "## B"
    #        | 6 "" | 7 "## A" | 8 "second" | 9 ""
    dup = "# T\n\n## A\nfirst\n\n## B\n\n## A\nsecond\n"
    assert find_section_spans(dup, "## A") == [
        SectionSpan(start=2, end=3, heading="## A"),
        SectionSpan(start=7, end=8, heading="## A"),
    ]
    assert isinstance(extract_unique_section(dup, "## A"), Ambiguous)


def test_miss_returns_none():
    assert find_section_spans(DOC, "## Z") == []
    assert extract_unique_section(DOC, "## Z") is None
    # 空 section → 无命中（文档级勘误提案期已拒，开问 9 裁——本模块不提供文档级面）。
    assert find_section_spans(DOC, "") == []
    assert find_section_spans(DOC, "   ") == []
    assert extract_unique_section(DOC, "") is None


def test_heading_level_drift_is_miss():
    # spec §3.3：标题级别漂移（## A→### A）= miss = conflict——有意行为
    # （标题行是节标识的一部分）：heading 前缀形态的节标识 → 级别严格匹配。
    drifted = "# T\n\n### A\n\nfoo\n\n## B\n"
    assert find_section_spans(drifted, "## A") == []
    assert extract_unique_section(drifted, "## A") is None
    # 反向：### A 标识对 ## A 文档亦不命中。
    assert find_section_spans(DOC, "### A") == []
    # 裸文本无级别 → 任意级别命中（级别漂移检测依赖 heading 形态标识）。
    assert len(find_section_spans(drifted, "A")) == 1


def test_nested_same_name_under_bare_section_is_ambiguous():
    # lines: 0 "# T" | 1 "" | 2 "## A" | 3 "" | 4 "x" | 5 "" | 6 "### A" | 7 "" | 8 "y" | 9 ""
    doc = "# T\n\n## A\n\nx\n\n### A\n\ny\n"
    # 裸文本节标识 → 父节+嵌套同名子节两命中 → 歧义（宁可不换不可错换）。
    assert len(find_section_spans(doc, "A")) == 2
    assert isinstance(extract_unique_section(doc, "A"), Ambiguous)
    # heading 形态标识按级别排除子节 → 唯一命中。
    assert len(find_section_spans(doc, "## A")) == 1


def test_section_with_empty_body():
    # 空节（heading 后紧跟下一 heading）→ span = heading 行本身。
    doc = "## A\n## B\n"
    assert find_section_spans(doc, "## A") == [
        SectionSpan(start=0, end=0, heading="## A")]
    assert section_text(doc, SectionSpan(start=0, end=0, heading="## A")) == "## A"


def test_section_at_eof_without_trailing_newline():
    # lines: 0 "# T" | 1 "" | 2 "## A" | 3 "foo"（无尾换行）
    doc = "# T\n\n## A\nfoo"
    assert find_section_spans(doc, "## A") == [
        SectionSpan(start=2, end=3, heading="## A")]


def test_frontmatter_skipped_and_hash_comment_not_heading():
    # lines: 0 "---" | 1 "title: T" | 2 "tags: [a, b]" | 3 "---" | 4 ""
    #        | 5 "## A" | 6 "foo" | 7 ""
    doc = "---\ntitle: T\ntags: [a, b]\n---\n\n## A\nfoo\n"
    assert find_section_spans(doc, "## A") == [
        SectionSpan(start=5, end=6, heading="## A")]
    # frontmatter 块内 "#" 行是 YAML 注释非 heading → 裸文本 "A" 不命中。
    trap = "---\n# A\n---\n\n## B\nx\n"
    assert find_section_spans(trap, "A") == []


# ── 节全文 / 整换 ─────────────────────────────────────────────────────────


def test_section_text_includes_heading_line():
    span = extract_unique_section(DOC, "## A")
    assert isinstance(span, SectionSpan)
    # 含标题行；标题后空行属节内容照收；节尾空行（line 6）不入。
    assert section_text(DOC, span) == "## A\n\nfoo\nbar"


def test_surrounding_blank_lines_converge_and_are_preserved():
    # §3.3 拼接边界：节首尾空行剥除参与匹配（span 止于标题行/最后内容行），
    # 替换时文档周围空行原样保留（不吃掉）。
    compact = "## A\nfoo\n\n## B\n"
    spread = "\n\n## A\nfoo\n\n\n\n## B\n"
    c_span = find_section_spans(compact, "## A")[0]
    s_span = find_section_spans(spread, "## A")[0]
    assert (c_span.start, c_span.end) == (0, 1)
    assert (s_span.start, s_span.end) == (2, 3)
    # 空行形态不同的同一节 → 节全文同串（首尾空行收敛）。
    assert section_text(compact, c_span) == section_text(spread, s_span) == "## A\nfoo"
    # 整换：周围空行逐字节保留。
    assert replace_section(spread, s_span, "## A\nbar") == "\n\n## A\nbar\n\n\n\n## B\n"


def test_replace_section_byte_exact():
    # lines: 0 "# T" | 1 "" | 2 "## A" | 3 "" | 4 "foo" | 5 "bar" | 6 ""
    #        | 7 "## B" | 8 "" | 9 "tail" | 10 ""
    revised = "## A\n\nfoo v2\nbar v2\nbaz"
    out = replace_section(DOC, SectionSpan(start=2, end=5, heading="## A"), revised)
    # 新文 = 原文以 revised 替换 [标题行, 最后命中行]，其余字节不变。
    assert out == "# T\n\n" + revised + "\n\n## B\n\ntail\n"
    # 周围空行原样（span 前空行段 / span 后空行与尾换行不动）。
    assert out.startswith("# T\n\n## A")
    assert out.endswith("\n\n## B\n\ntail\n")


def test_replace_section_no_trailing_newline_doc():
    doc = "# T\n\n## A\nfoo"
    out = replace_section(doc, SectionSpan(start=2, end=3, heading="## A"),
                          "## A\nbar")
    assert out == "# T\n\n## A\nbar"  # 无尾换行文档：不添油。


def test_replace_then_find_roundtrip():
    # revised 自带尾换行 → split 出末尾空元素，逐字插入（revised 的空行 +
    # 文档 ## B 前空行 = 双空行——逐字节契约：revised 原样，周围空行不吃）。
    out = replace_section(DOC, find_section_spans(DOC, "## A")[0], "## A\n\nfixed\n")
    assert out == "# T\n\n## A\n\nfixed\n\n\n## B\n\ntail\n"
    # 整换后修订节仍唯一命中（revised 保留标题行形态）。
    span = extract_unique_section(out, "## A")
    assert isinstance(span, SectionSpan)
    assert section_text(out, span) == "## A\n\nfixed"


# ── 归一单一源（委托 core.text，archive 再导出同体）──────────────────────


def test_normalize_doc_delegates_to_single_source():
    # 单一源钉：archive 面的 normalize_text = core 面的同一函数对象（再导出，非拷贝）。
    assert archive_normalize_text is normalize_text
    cases = [
        "# T\r\n## A\r\nx  \r\n",   # CRLF + 行尾空白
        "# T\n## A\nx\t\n",
        "\ufeff# T\na\n",            # BOM
        "e\u0301x",                 # NFD → NFC
        "a\rb\n",                   # 孤立 CR
    ]
    for text in cases:
        assert normalize_doc(text) == normalize_text(text) == archive_normalize_text(text)
    # 形态收敛：CRLF/NFC/逐行尾空白 → 同串。
    assert normalize_doc("# T\r\n## A\r\nx  \r\n") == "# T\n## A\nx\n"
    assert normalize_doc("e\u0301t") == normalize_doc("\xe9t")
    # 首尾空行：归一面原样保留（剥除发生在 span 级，见上钉——normalize_doc
    # 纯委托，不得另加剥除）。
    assert normalize_doc("\n\na\n\n") == "\n\na\n\n"


def test_normalize_doc_form_convergence_keeps_hits_aligned():
    # 归一不对称 → miss 不对称的防线：语义同串的文档归一后命中一致。
    a = normalize_doc("# T\r\n## A\r\nfoo  \r\n")
    b = normalize_doc("# T\n## A\nfoo\n")
    assert a == b
    assert find_section_spans(a, "## A") == find_section_spans(b, "## A")