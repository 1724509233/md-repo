"""提示词↔实现↔配置口径一致性回归钉（2026-11-24 审计修复；2026-12-02 瘦身）。

瘦身规则（与「换位思考」判据同一把尺）：
- 负向钉（禁字/禁模式）：保留——对措辞免疫，只守底线（v1 残骸、退役签名、病句模式）。
- 体积棘轮：保留——防提示词膨胀（stuffed prompt 反模式）。
- 机制已兜的正向钉：删除——工具 schema/validator 已向模型教学并硬拦，
  prompt 复述属第二真相源（schema 复读反模式），钉复述=钉冗余。
- 退化人读得见的正向钉：删除——报告/提案卡质量退化直接在产出里可见，
  正向短语钉只会向每次润色收税，且润色者最可能连钉带义务一起删。
- 无机制、缺席半静默的正向钉：保留并逐条标注「为何无机制」。
"""
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return (_REPO / rel).read_text(encoding="utf-8")


# ── 负向钉：v1 残骸 / 退役签名 / 已摘 workaround 禁复活 ──────────────────

def test_abort_analyzer_no_truncation_workaround():
    """旧句「工具按 id 序只回最早 20 条…」是工具缺陷的 prompt 侧义务化，
    list_proposals 改最新在前（Task 1）后必须摘除。"""
    t = read("server/prompts/abort-analyzer.md")
    assert "最早 20 条" not in t


def test_narrator_no_readback_fiction():
    """narrator 无回读注入（readback 仅 consolidator/proofreader 通道）；
    曾指向永不会注入的「回读」当数据源——禁复活，全篇至多一处澄清字样。"""
    t = read("server/prompts/narrator.md")
    assert t.count("回读") <= 1


def test_system_prompt_kernel_negatives():
    """system.md 内核化（2026-11-28）：提案段/few-shot/理念段已删，
    真相归 schema + 工具层闸门；v1 残骸禁字。"""
    t = read("server/prompts/system.md")
    assert "投影" not in t              # v1 残骸禁字延续
    assert "零文件落" not in t          # 提案段确已删


def test_copy_batch_negatives():
    # recent_changes source 词表含 executor（机制侧词表，非 prompt 钉）
    assert "executor" in read("server/agent/tools/recent_changes.py")
    # budget_max_proposals 无机制拦截 → proofreader 文案不得暗示机制在场
    assert "对应 budget_max_proposals" not in read("server/prompts/proofreader.md")
    # 「退役」措辞归还 link/correction/archive，不得挂在 reminder 上
    assert "reminder 动词退役" not in read("config.example.yaml")
    # executor.md v1 残骸（扫描 suggestions/、主记忆区落地）——禁字
    assert "扫描" not in read("server/prompts/executor.md")


def test_prompts_no_retired_signature_negatives():
    """退役的泛型 propose( / propose(type 签名不得复活（D6：工具面无 retired
    入口）；报告角色（sentinel/narrator）提案词汇整体退出调用面（2026-12-02
    纯输出修订）。工具名教学本身不需正向钉——注册名经 schema 直达模型。"""
    assert "propose(" not in read("server/prompts/consolidator.md")
    assert "propose(" not in read("server/prompts/proofreader.md")
    assert "propose(type" not in read("server/prompts/abort-analyzer.md")

    sent = read("server/prompts/sentinel.md")
    assert "propose" not in sent

    narr = read("server/prompts/narrator.md")
    # 唯一允许的 propose 字样 = list_proposals（只读积压查询，非提案动词）。
    assert "propose" not in narr.replace("list_proposals", "")


# ── 正向钉：无机制 + 缺席半静默的义务（逐条标注为何无机制）────────────────

def test_system_prompt_kernel_present():
    """指针退役（2026-12-04 context_docs）：[[个人记忆]]/[[AGENTS]] 两行指针
    职责移交 harness 注入——机制钉在 test_context_docs.py，正向复述钉退役；
    此处留负向底线：指针字样禁回流内核（第二真相源）。
    旁白：工具调用间旁白（2026-11-29 用户点名；链路 runtime token 帧 +
    chatRestore 块）——行为契约只存在于 prompt，无机制强制模型开口。"""
    t = read("server/prompts/system.md")
    assert "个人记忆" not in t
    assert "维护指南" not in t
    assert "旁白" in t


def test_proofreader_prompt_teaches_section_revised():
    """承重钉（2026-12-11 返工 Review Focus #2，spec §3.4-10）：proofreader
    提示词必须教写 `section_revised`（完整修订节文）——执行器 adopt 期直改
    本体节，缺该字段的勘误必败（adopt 期结构拒是事后闸门，不是教学面）；
    无机制、缺席半静默，故留正向钉。candidate 已删出字段集（卡时代残留，
    spec 2026-12-11 §3.1）——禁回流提示词。"""
    t = read("server/prompts/proofreader.md")
    assert "section_revised" in t
    assert "candidate" not in t


def test_system_prompt_kernel_size_ratchet():
    t = read("server/prompts/system.md")
    assert len(t) < 1000, f"内核已膨胀至 {len(t)} 字符——逐条论证后显式上调本钉"


# ── 换位思考判据 lint 钉（2026-12-02 审计）：全库 prompt 禁病句模式 ────────
# 判据 1（不写模型世界里没有的东西：缺席声明/幻影路径/幻影参数）：
#   「你没有」「工具面无」「不会被系统拒绝」「会被系统拒绝」「不要臆想」
#   「你不调」「无法执行任何」——否定式缺席声明教模型去怀疑一个不存在的边界。
# 判据 2（不写模型内部不可辨识的时刻）：「最后一轮」「中途不要」。
# 判据 5（调度元语不进模型上下文：触发方式/频率归 README 与 config 注释）：
#   「醒来」「心跳」「cron」「事件触发」「事件驱动」「周频」「低频」。

_GHOST_PATTERNS = [
    "你没有", "工具面无", "不会被系统拒绝", "会被系统拒绝",
    "不要臆想", "你不调", "无法执行任何",
    "最后一轮", "中途不要",
    "醒来", "心跳", "cron", "事件触发", "事件驱动", "周频",
    "低频次", "低频全量", "低频巡查", "低频运行",
]


def test_prompts_free_of_ghost_phrase_patterns():
    """server/prompts/*.md（含 system.md）不得含判据病句模式；
    命中即列出文件:行:模式，供整改或显式破钉留痕。"""
    hits = []
    for p in sorted((_REPO / "server" / "prompts").glob("*.md")):
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            for pat in _GHOST_PATTERNS:
                if pat in line:
                    hits.append(f"{p.name}:{i} [{pat}] {line.strip()}")
    assert not hits, "提示词含判据病句：\n" + "\n".join(hits)


# ── 工具契约面钉（2026-12-26 内容卫生修订，spec 2026-12-09 §3.1 修订记录）──
#
# 实例 = vault issue 2026-12-26（#141/#143 近似重复勘误双双被驳回「勘误
# 痕迹不应进入正文」）：section_revised 的「干净终稿」语义未在工具契约面
# 约束——模型把审计痕迹写进了修订正文。约束落点 = 模型每请求必见的工具
# 描述（propose_tools.py payload 描述 + mcp_server.py propose docstring
# 同款一句）；proofreader.md 不动（角色提示词与工具契约不冲突，避免双源
# 漂移——勿钉它）。

def test_propose_errata_payload_description_clean_final():
    """ProposeErrataArgs.payload 描述含内容卫生条款：干净终稿
    （干净终稿/clean final text）+ 溯源形态分流（excerpts/justification）
    + 审计痕迹禁令（日期戳/勘误元叙述不进任何字段，账本自带审计）。"""
    from server.agent.tools.propose_tools import ProposeErrataArgs
    desc = ProposeErrataArgs.model_fields["payload"].description or ""
    assert "干净终稿" in desc
    assert "clean final text" in desc
    assert "excerpts" in desc and "justification" in desc
    # 审计痕迹禁令标记
    assert "date stamp" in desc.lower()      # 日期戳不进任何字段
    assert "原记" in desc                     # 「原记 X」类审计痕迹禁入正文


def test_mcp_propose_docstring_clean_final():
    """MCP propose docstring 含同款内容卫生句（外部仓库 agent 也走这条
    通道——契约面双通道对齐）。AST 取 docstring（行号无关）。"""
    import ast
    tree = ast.parse(read("server/mcp_server.py"))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
              and n.name == "propose")
    doc = ast.get_docstring(fn) or ""
    assert "干净终稿" in doc
    assert "clean final text" in doc
    assert "excerpts" in doc and "justification" in doc
