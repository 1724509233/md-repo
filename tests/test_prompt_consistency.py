"""提示词↔实现↔配置口径一致性回归钉（2026-11-24 审计修复，法源 issues/2026-11-24-agent-prompt-tool-audit.md）。

钉的是「语义锚」短语（删了用户会立刻察觉的关键陈述），不是整篇文案——
未来正常润色允许，但把 v2a 事实改回 v1 残骸即红。
"""
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return (_REPO / rel).read_text(encoding="utf-8")


# ── Task 3：abort-analyzer payload 契约 + 截断 workaround 摘除（审计 #7 #14）──

def test_abort_analyzer_summary_payload_contract():
    t = read("server/prompts/abort-analyzer.md")
    assert '"form"' in t                       # summary 标准信封在场（写入口硬要求）
    assert "body" in t


def test_abort_analyzer_no_truncation_workaround():
    """旧句「工具按 id 序只回最早 20 条…」是工具缺陷的 prompt 侧义务化，
    list_proposals 改最新在前（Task 1）后必须摘除。"""
    t = read("server/prompts/abort-analyzer.md")
    assert "最早 20 条" not in t


# ── Task 4：notes-organizer 收缩重写 + consolidator verbs 对齐（审计 #1 #10 #5）──

def test_notes_organizer_no_unexecutable_ops():
    """bgagent 通道 delete_doc 硬摘、白名单无 move_docs/delete_doc——
    角色不得再教删除/移动（结构性不可执行 = v1 遗留）；边界必须显式声明。"""
    t = read("server/prompts/notes-organizer.md")
    assert "move_docs" not in t and "delete_doc" not in t
    assert "没有删除与移动工具" in t      # 边界声明句（语义锚）
    assert "只读" in t and "禁写" in t    # 报告目录读授权 + 禁写约束


def test_config_example_consolidator_verbs_match_prompt():
    y = read("config.example.yaml")
    assert "verbs: [entity_index, relatedness, summary]" in y  # errata 不进 consolidator（#5）


# ── Task 5：narrator 数据源统一（审计 #2 #11 #12）──

def test_narrator_data_sources_single_sourced():
    """:13 曾指向永不会注入的「回读」、:24 曾让账本报账本里没有的积压数——
    统一为 list_proposals（积压/失败）+ recent_changes（落地动作）双单源。"""
    t = read("server/prompts/narrator.md")
    assert t.count("回读") <= 1          # 只允许一处「不注入回读」澄清
    assert "list_proposals" in t         # 积压数据源 = 工具
    assert "index/reports/sentinel" in t  # 哨兵报告路径约定在场（#12）


def test_config_example_narrator_has_list_proposals():
    block = read("config.example.yaml").split("#   alias: narrator")[1][:2000]
    assert "list_proposals" in block.split("model:")[0]


# ── Task 6：system.md 提案段（已被 2026-11-28 内核化试验移除，见下）──

# ── 2026-11-28 内核化试验（issues/2026-11-28-prompt-kernel-trial.md）─────
# system.md 收缩为「契约+风格」内核：schema 能自述的不进提示词；
# 提案段（SuggestionsGate 硬闸 + schema 兜底真相）、few-shot、理念段删除。
# 体积棘轮：回填必须先破本钉——破钉即留痕，防止无声膨胀回原状。

def test_system_prompt_kernel_present():
    """2026-11-29 重构：system.md = 指针化内核（执行/输出 + [[个人记忆]]/[[AGENTS]] 委托）。"""
    t = read("server/prompts/system.md")
    assert "[[相对路径]]" in t          # UI 软链渲染契约（静默失败类，不可删）
    assert "[[个人记忆]]" in t          # 委托链在场（指针断线=agent 失明，静默失败类）
    assert "旁白" in t                  # 工具调用间旁白（2026-11-29 用户点名，链路：runtime token 帧 + chatRestore 块）
    assert "投影" not in t              # v1 残骸禁字延续
    assert "零文件落" not in t          # 提案段确已删（真相归 schema + 工具层闸门）


def test_system_prompt_kernel_size_ratchet():
    t = read("server/prompts/system.md")
    assert len(t) < 1000, f"内核已膨胀至 {len(t)} 字符——逐条论证后显式上调本钉"


# ── Task 7：文案对表批（审计 #3 #6 #8 #16）──

def test_copy_batch_consistency():
    # #16: recent_changes source 词表含 executor
    assert "executor" in read("server/agent/tools/recent_changes.py")
    # #6: budget_max_proposals 无机制拦截 → 文案不得暗示机制
    assert "对应 budget_max_proposals" not in read("server/prompts/proofreader.md")
    assert "义务值" in read("server/config/README.md")
    # #8: reminder 拍板=保留，「退役」措辞归还 link/correction/archive
    assert "reminder 动词退役" not in read("config.example.yaml")
    # #3: executor.md v1 残骸（扫描 suggestions/、主记忆区落地）——禁字+正向锚
    ex = read("server/prompts/executor.md")
    assert "扫描" not in ex
    assert "从提案账本" in ex and "机器区" in ex and "DB" in ex
    # #3 计数事实（2026-11-26 D5 更新）：reminder 加 no-op handler（adopt 即
    # merged），共五个
    assert "五个类型 handler" in ex
    assert "no-op" in ex


def test_notes_organizer_report_path_matches_registry():
    """report_dir 缺省解算 = <target_dir>/.reports/<alias>（config/bgagent.py
    loader），notes-organizer 的报告实际在 notes/.reports/ 下——路径钉。"""
    t = read("server/prompts/notes-organizer.md")
    assert "notes/.reports/notes-organizer/" in t


# ── 提案工具分型拆分（spec 2026-11-26 §3.7/§6-11）：prompt 调用面对齐 ──────
# 注：system.md 内核化后不再枚举提案家族（真相归 schema），分型名钉只留 bgagent 角色 prompt。


def test_prompts_use_split_tool_names():
    """角色 prompt 的调用签名 = 分型后注册名；退役动词对模型不再有「propose
    会拒绝」的重定向承诺（内部工具面无 retired 入口，D6）。"""
    cons = read("server/prompts/consolidator.md")
    assert "propose_entity_index" in cons and "propose_summary" in cons
    assert "propose(" not in cons

    proof = read("server/prompts/proofreader.md")
    assert "propose_errata" in proof
    assert "propose(" not in proof

    abort = read("server/prompts/abort-analyzer.md")
    assert "propose_summary" in abort             # 恒 summary（r1.8 收窄延续）
    assert "propose(type" not in abort

    sent = read("server/prompts/sentinel.md")
    assert "propose_*" in sent and "`propose`" not in sent

    narr = read("server/prompts/narrator.md")
    assert "propose_*" in narr and "`propose`" not in narr


def test_config_example_keeps_alias_demo_and_family_note():
    """config.example.yaml 零迁移演示（D4）：tools 样例保留 propose 别名，
    并注明可换写具体 propose_*。"""
    y = read("config.example.yaml")
    assert "recall_stats, propose]" in y          # 别名演示仍在场
    assert "提案工具族别名" in y
    assert "propose_*" in y
