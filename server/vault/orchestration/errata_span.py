"""勘误直改管道——节 span 定位/抽取/整换（spec 2026-12-09-errata-direct-edit §3.1/§3.3）。

提案期服务端抽取 section_current（Task 3）与 adopt 期命中校验（Task 4）共用
的**单实现**——抽取与校验同一套 span 逻辑，消灭 agent 转录漂移整类 miss
（开问 6 裁）。

语义要点（全部 spec 钉死）：

- **归一单一源**：``normalize_doc`` 委托 ``core.text.normalize_text``（archive
  applier 同款，D3′——NFC + LF + BOM 剥除 + 逐行 rstrip；禁另写）。镜像体由
  applier 的 normalize_text 写入，命中校验归一与其不一致 → 语义相同的修订文
  也可能不命中（归一不对称，评审 Q2）。节首尾空行的剥除发生在 **span 级**
  （见 SectionSpan 边界），不在归一。
- **节边界**：循 read_doc._find_section_insert_at 的扫描纪律——首部 frontmatter
  块跳过（YAML ``#`` 注释非 heading；无闭合行 = 畸形，从头扫不猜）；边界 =
  下一个同级或更高级 heading（exclusive——更深子节属本节）；span =
  [标题行, 节内最后内容行]（含端点；空节 = heading 行本身；周围空行不入 span）。
- **heading 匹配** = ``norm_heading_text`` 同串 + heading 前缀形态级别严格
  （``## A`` 不命中 ``### A``——标题级别漂移 = miss = conflict，有意行为，
  §3.3「标题行是节标识的一部分」；裸文本/面包屑无级别 → 任意级别命中）。
  ``HEADING_RE``/``norm_heading_text`` 本模块本地定义（T11 自 errata.py
  迁入——errata.py 已随卡模型退役删除；单一源，勿另写）。消费方除本模块
  外还有 routes/console.py 修订历史端点（同 import 本模块）。
- **多命中 → Ambiguous**（宁可不换不可错换，§3.3）：``find_section_spans``
  返回全部命中（歧义检测用，非首命中即止）；``extract_unique_section`` 收敛
  为 唯一 SectionSpan / Ambiguous / None 三态。
- **替换处理双形态**（2026-12-22 用户裁定，spec §3.3 修订记录）：
  ``section_revised`` 契约 = 节**正文**，按设计不含标题行（目标节
  ``section`` 字段已锁定标题，不冗余——实例 #138：无标题 revised 整换后
  标题被吞）。``replace_section``：① revised 首行是标题行且
  ``norm_heading_text`` 归一后等于 span 标题 → **整换** [标题行, 最后
  内容行]（带标题旧载荷兼容，避免双标题）；② 否则（body-only）→ 保留
  标题行 + 标题后紧邻空行结构，只把 [标题行之后…最后内容行] 换为
  revised（revised 以空行开头则不另补空行；空/纯空白 → 只剩标题行）。
  两形态周围空行（标题前/末行后）原样保留（逐字节钉可判定化，§3.3
  拼接边界）。判形态单一源 = ``revised_carries_heading``（repo_pending
  回流比对的剥标题分支同款——adopt 落什么，回流比什么）。

行模型：``content.split("\n")`` / ``"\n".join(...)`` 严格互逆（行索引 0-based、
含端点；尾换行表现为末尾空元素，恒在 span 外原样保留）。调用方应传
``normalize_doc`` 归一后的文本（Task 4 纪律）；heading 匹配对 stray ``\r``
宽容（norm_heading_text strip 兜底）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ...core.text import normalize_text
from ..fs.vault_ops import safe_rel_path

# ATX heading（与 segmenter.segment_markdown 同款 `^(#{1,6})\s+(.+)$`）——
# 节 span 定位的 heading 扫描与 ``norm_heading_text`` 共用。T11 自 errata.py
# 迁入（errata.py 随卡模型退役删除）——单一源，勿另写。
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")


def norm_heading_text(raw: str) -> str:
    """heading 行 / section 值 → 归一 heading 文本（机械精确比对，不模糊）。

    section 字段自由形态（ErrataPayload 只约束 str）：heading 行形态 ``"## A"``、
    裸文本 ``"A"``、面包屑 ``"A > B"``（segments heading_path 形态）→ 先剥
    heading 前缀、再取最深段。两侧经同一函数归一，形态收敛同串（heading 名
    自带 " > " 时两侧同取最深段，亦收敛）。"""
    text = raw.strip()
    m = HEADING_RE.match(text)
    if m:
        text = m.group(2).strip()
    return text.rsplit(" > ", 1)[-1].strip()


def revised_carries_heading(revised: str, heading: str) -> bool:
    """revised 首行是否为标题行且归一后等于 ``heading``（形态判定单一源）。

    2026-12-22 用户裁定（spec §3.3 修订记录）：``section_revised`` 契约 =
    节正文（不含标题行）；带标题旧载荷（首行标题行）是兼容面。双消费方
    共用本判定——``replace_section`` 的整换分支（带标题 → 整换避免双标题）
    与 repo_pending 回流比对的剥标题分支（``_patrol_repo_pending``）：
    adopt 落什么，回流比什么。归一比对用本模块 ``norm_heading_text``/
    ``HEADING_RE``（机械精确，勿另写）；级别不同归一后相等 → 真（归一
    收敛形态，非模糊）。正文自身携带的子标题（归一后不等于 heading）→
    假（不误判——replace 走正文路、回流不剥，防截掉正文首行）。"""
    lines = revised.split("\n")
    return (bool(lines) and HEADING_RE.match(lines[0]) is not None
            and norm_heading_text(lines[0]) == norm_heading_text(heading))


@dataclass(frozen=True)
class SectionSpan:
    """节命中 span（行索引，含端点）。

    start = 标题行；end = 节内最后内容行（周围空行不入——§3.3 首尾空行剥除
    参与匹配、整换时周围空行原样保留）；heading = 标题行原文。
    """

    start: int
    end: int
    heading: str


@dataclass(frozen=True)
class Ambiguous:
    """多命中（歧义）信号——同文档多个同名节：宁可不换不可错换（§3.3）。

    信号值（isinstance 判定），无载荷；消费方经 ``extract_unique_section``
    的返回三态区分 唯一/歧义/未找到。
    """


def normalize_doc(text: str) -> str:
    """文档归一——单一源委托：``core.text.normalize_text``（archive applier
    同款，D3′）。禁另写（Review Focus #3）；首尾空行剥除属 span 级，不在此。"""
    return normalize_text(text)


def _body_start(lines: list[str]) -> int:
    """frontmatter 块跳过的起扫行（read_doc._find_section_insert_at 同款）。

    首行 ``---`` 起找下一个 ``---`` 闭合行；无闭合行 = frontmatter 畸形：
    从头扫（退化形态，不猜）。"""
    if lines and lines[0].strip() == "---":
        for j in range(1, len(lines)):
            if lines[j].strip() == "---":
                return j + 1
    return 0


def _section_last_line(lines: list[str], start: int, end: int) -> int:
    """``[start, end)`` 内最后非空行（0-based）；无则 start（heading 行本身）。"""
    last = start
    for i in range(start + 1, end):
        if lines[i].strip():
            last = i
    return last


def find_section_spans(content: str, section: str) -> list[SectionSpan]:
    """``content`` 中 ``section`` 的全部命中 span（多命中检测用）。

    heading 前缀形态的节标识 → 级别严格匹配（漂移即 miss，§3.3）；裸文本/
    面包屑 → 任意级别。空/纯空白 section → ``[]``（文档级勘误提案期已拒，
    开问 9 裁——本模块不提供文档级面）。
    """
    want_text = norm_heading_text(section)
    if not want_text:
        return []
    sm = HEADING_RE.match(section.strip())
    # heading 前缀形态 → 级别严格；裸文本/面包屑 → 无级别约束。
    want_level = len(sm.group(1)) if sm else None
    lines = content.split("\n")
    headings = [
        (i, len(m.group(1)))
        for i in range(_body_start(lines), len(lines))
        if (m := HEADING_RE.match(lines[i])) is not None
    ]
    spans: list[SectionSpan] = []
    for idx, (i, level) in enumerate(headings):
        if norm_heading_text(lines[i]) != want_text:
            continue
        if want_level is not None and level != want_level:
            continue
        # 节边界：下一个同级或更高级 heading（exclusive——更深子节属本节）。
        end = len(lines)
        for j, jlevel in headings[idx + 1:]:
            if jlevel <= level:
                end = j
                break
        spans.append(SectionSpan(
            start=i, end=_section_last_line(lines, i, end), heading=lines[i]))
    return spans


def extract_unique_section(
        content: str, section: str) -> SectionSpan | Ambiguous | None:
    """唯一命中 → SectionSpan；多命中 → Ambiguous；未找到 → None。"""
    spans = find_section_spans(content, section)
    if len(spans) == 1:
        return spans[0]
    if spans:
        return Ambiguous()
    return None


def section_text(content: str, span: SectionSpan) -> str:
    """节现行全文（含标题行；首尾无空行——span 边界保证，§3.3 剥除参与匹配）。"""
    lines = content.split("\n")
    return "\n".join(lines[span.start:span.end + 1])


def section_body_text(content: str, span: SectionSpan) -> str:
    """节正文（不含标题行；首尾空行剥除——§3.3 span 纪律的正文面）。

    = ``section_text`` 剥标题行 + 首尾空行剥除。消费方：repo_pending 回流
    命中比对（2026-12-22 裁定：revised = 节正文 → 两侧剥标题后比正文，
    ``_patrol_repo_pending``）。空节（仅标题行）→ 空串。调用方应传
    ``normalize_doc`` 归一后的文本（与 ``section_text`` 同侧纪律）。"""
    lines = content.split("\n")
    return "\n".join(lines[span.start + 1:span.end + 1]).strip("\n")


def prepare_errata_payload(vault_dir: Path, payload: dict) -> dict | str:
    """提案期服务端抽取 section_current——两通道共用的**单实现**（agent 工具
    ``propose_errata`` 与 MCP ``_mcp_propose`` errata 分支；spec 2026-12-09
    §3.1 开问 6 裁）。

    薄包装：读 target 文档 → ``normalize_doc`` → ``extract_unique_section``
    → ``section_text``，并入 payload 的**副本**返回（入参不改动；agent 供给
    的 ``section_current`` 一律被覆盖——服务端不信任，重抽覆写，
    ``extra="allow"`` 挡不住它）。存储值为**归一后**节文本（与
    Task 4 命中校验同一套归一/span 逻辑——两侧对齐）。

    结构拒 → 错误串（``Error: `` 前缀——两通道原样返回 → 拒形逐字一致）。
    **绝不静默产无 section_current 的提案**——那会让 executor 盲改（Review
    Focus #4 陷阱）：target/section 缺失、路径不安全、文档缺失/不可读、
    节未找到、节歧义多命中，全部拒收，错误串点名问题 + 可行动出路。

    调用方先行 pydantic 校验（target/section 已保证非空串）；防御分支
    （缺键/非串）兜直调形态，不得 KeyError 崩溃。
    """
    target = payload.get("target")
    section = payload.get("section")
    if not isinstance(target, str) or not target.strip():
        return ("Error: errata payload requires a non-empty string 'target' "
                "(server-side section extraction needs the document path)")
    if not isinstance(section, str) or not section.strip():
        return ("Error: errata payload requires a non-empty string 'section' "
                "(server-side section extraction needs the section identifier)")
    rel = safe_rel_path(target)
    if rel is None:
        return (f"Error: errata target is not a safe vault-relative path: "
                f"'{target}' — use a vault-relative path (no '..', not "
                f"absolute, no .sync/.trash) and re-propose")
    fp = vault_dir / rel
    if not fp.is_file():
        return (f"Error: errata target document not found: '{target}' — the "
                f"section cannot be extracted; verify the document path "
                f"(list_files / search_docs) and re-propose with the correct "
                f"target")
    try:
        content = fp.read_bytes().decode("utf-8")  # strict（F10 纪律：非 UTF-8 不得混抽取）
    except (OSError, UnicodeDecodeError) as e:
        return (f"Error: errata target document could not be read: "
                f"'{target}' ({e}) — the section cannot be extracted; fix or "
                f"replace the document and re-propose")
    normalized = normalize_doc(content)
    hit = extract_unique_section(normalized, section)
    if hit is None:
        return (f"Error: errata section not found in '{target}': "
                f"'{section}' — the server extracts the current section text "
                f"at proposal time and requires a unique heading match; check "
                f"the heading text and level ('## X' matches level-strictly, "
                f"bare text matches any level) and re-propose")
    if isinstance(hit, Ambiguous):
        return (f"Error: errata section matches multiple sections in "
                f"'{target}': '{section}' — ambiguous (better to leave it "
                f"unreplaced than replace wrongly); qualify the section with "
                f"a heading prefix (e.g. '## <title>') so exactly one "
                f"section matches, and re-propose")
    return {**payload, "section_current": section_text(normalized, hit)}


def replace_section(content: str, span: SectionSpan, revised: str) -> str:
    """[标题行, 最后内容行] 替换——双形态（2026-12-22 用户裁定，§3.3 修订记录）。

    契约面：``section_revised`` = 节**正文**，按设计不含标题行（目标节
    ``section`` 字段已锁定标题，不冗余）。

    - revised 首行是标题行且归一后等于 span 标题 → **整换**：[标题行,
      最后内容行] 整体换为 revised（带标题旧载荷兼容，避免双标题——
      ``revised_carries_heading`` 判定）。
    - 否则（**body-only**）→ 保留标题行 + 标题后紧邻空行结构（span 内
      标题行后、首内容行前的空行），只把 [标题行之后…最后内容行] 换为
      revised；revised 以空行开头则其首空行充当分隔（原空行结构不另保留，
      不另补空行）；revised 空/纯空白 → 只剩标题行（正文区整体塌缩）。

    逐字节契约（§3.3 拼接边界，两形态同）：周围空行（标题前/最后内容行
    后）原样保留，其余字节不变（含尾换行形态——split/join 严格互逆）。"""
    lines = content.split("\n")
    revised_lines = revised.split("\n")
    # ① 带标题旧载荷兼容：首行标题行且归一后等于 span 标题 → 整换。
    if revised_carries_heading(revised, span.heading):
        return "\n".join(lines[:span.start] + revised_lines
                          + lines[span.end + 1:])
    # ② 空/纯空白 revised → 只剩标题行（正文区整体塌缩，周围空行原样）。
    if not revised.strip():
        return "\n".join(lines[:span.start + 1] + lines[span.end + 1:])
    # ③ body-only：保留标题行 + 标题后紧邻空行结构，只换正文。
    # 首内容行 = span 内标题行后第一个非空行；其前空行 = 空行结构（原样
    # 保留）。revised 自身以空行开头 → 其首空行充当分隔，原空行结构不另
    # 保留（不另补空行——避免双空行）。
    first_content = span.start + 1
    while first_content <= span.end and not lines[first_content].strip():
        first_content += 1
    head = lines[:span.start + 1]
    if revised_lines[0].strip():
        head += lines[span.start + 1:first_content]
    return "\n".join(head + revised_lines + lines[span.end + 1:])