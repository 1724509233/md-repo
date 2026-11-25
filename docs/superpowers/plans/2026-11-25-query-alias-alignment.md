# R1 词形对齐（查询词形与库内词形对齐）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 双轨修复词形错配零命中——轨 1 ASCII 词形归一规则（双侧镜像 + 索引重建门），轨 2 手工别名族表热更展开（单一收口进四档表达式）。

**Architecture:** 分解规则收在 `segmenter.tokenize_normalized` 单一实现点（索引/查询两侧共用，镜像 by construction）；别名族解析收在 `fs/aliases.py` 纯函数（每查询全量读、无缓存、永不抛）；展开在 `segments_search` 表达式构建层经 `expand_groups` 单点进四档（AND 骨架/NEAR/coverage/OR 前缀算子不动）。

**Tech Stack:** Python 3.12（stdlib + jieba，零新依赖）、SQLite FTS5、pytest。

**Spec:** `docs/superpowers/specs/2026-11-25-query-alias-alignment-design.md`（v3——含 oracle 评审 15 条与 B1 修正；本计划按其 §0–§13 执行，冲突以 spec 为准）

## Global Constraints

- 零新 pip 依赖；FTS 表达式只能出自 `fts_query.py` 白名单组合子（动态拼接禁区）。
- 测试 fixture 写文件一律二进制（`write_bytes`），Windows hash 纪律。
- 检索面永不因词表问题 500：解析 fail-open、路由 tokens 降级 `[]` 的既有纪律保持。
- 既有钉家族 `tests/test_recall_tiers.py`、`tests/test_search_tokens.py`、`tests/test_db.py`、`tests/test_tag_recall.py` **零修改**且每个 commit 全绿（`pytest tests/ -q` 全量亦须绿）。
- `TOKENIZER_VERSION = "2"`（spec §3.3）；`search_meta` 写入必须在 `rebuild_segments_all` 提交**之后**（崩溃方向唯一）。
- 词表上限：族 ≤200（超出忽略+warn）、每族成员 2–10、成员归一后恰 1 token（否则整族忽略+warn，warn 含原始行与成员归一产物）。
- `query_tokens` tokens 键口径（spec §5.1a）：原序原样含重复，成员去重追加尾部；`families=()` 时逐字节等于现状。
- 发布时序契约（spec §3.3，运维手册级）：升级先重启长驻写面（主服务器），再拉起其余新代码进程。
- 提交信息风格随仓库现状（中文 conventional）。

## Review Focus

（本组失败模式各任务测试不直接覆盖；执行者逐条核对并落实括号内动作）

1. **混合版本部署窗口**——新 MCP 进程先起 bump meta、旧版主服务器仍写旧口径 segments：门恒过、索引逐文件劣化。任务 8 演练发布时序（§3.3 契约）并把步骤写进 README 索引维护节。
2. **jieba 版本升级改变分词面**——部件集漂移而门不响。任务 2 在 `TOKENIZER_VERSION` 常量注释立法：升级 jieba 必须 bump 该常量。
3. **真实 Windows 设备 CRLF 词表**——fixture 只能近似。任务 3 以 `\r\n` 字节 fixture 钉；任务 8 在 Windows 真机跑一次 `python scripts/alias_candidates.py` 死行自检。
4. **aliases.md 冲突副本**——`aliases.conflict-*.md` 永不被读取（解析只认固定路径 `index/aliases.md`），两机族集静默分叉属既定意志（spec §4.5）；任务 3 钉「conflict 路径不被加载」。
5. **短部件高亮子串噪声**（"os" 亮在 "cost" 内，spec §5.2 高亮行）——任务 6 完成后浏览器实测一次 `macStudio` 查询的高亮边界；前端非词边界匹配则接受（现状单字查询同病），在任务 6 commit 注明结论。

---

### Task 1: `fts_query.group()` 组合子

**Files:**
- Modify: `server/vault/db/fts_query.py`（`or_expr` 之后新增）
- Test: `tests/test_fts_group.py`（新建）

**Interfaces:**
- Produces: `group(parts: list[str]) -> str`——parts 为已渲染子式（`phrase`/`prefix` 输出）。1 项 ⇒ 原样返回（不包括号，保字节等价）；≥2 项 ⇒ `"(a OR b)"` 显式括号（AND 绑定紧于 OR，spec §5.1/S1）；空 ⇒ ValueError。

- [x] **Step 1: 写失败测试**

```python
# tests/test_fts_group.py
from server.vault.db.fts_query import group, phrase
import pytest

def test_group_single_renders_bare():
    assert group([phrase("swift")]) == '"swift"'

def test_group_multi_wraps_or_in_parens():
    assert group([phrase("a"), phrase("b")]) == '("a" OR "b")'

def test_group_empty_raises():
    with pytest.raises(ValueError):
        group([])
```

- [x] **Step 2: 跑红** — `pytest tests/test_fts_group.py -v` ⇒ ImportError/group 未定义。
- [x] **Step 3: 实现**（docstring 注明 S1 括号纪律与单成员裸渲染的字节等价理由）。
- [x] **Step 4: 跑绿** — 同命令 PASS。
- [x] **Step 5: Commit** `git add server/vault/db/fts_query.py tests/test_fts_group.py && git commit -m "feat(fts): group() 组内 OR 组合子（≥2 显式括号/单成员裸渲染）"`

---

### Task 2: 轨 1 · 分解规则 + 共享分词点 + 版本重建门（含 B2 守卫）

**Files:**
- Modify: `server/vault/fs/segmenter.py`
- Modify: `server/vault/db/segments_sql.py`（`_query_tokens`、`_select_t3`、`init_segments` DDL、新增 `get_search_meta`/`set_search_meta`）
- Modify: `server/vault/orchestration/indexer.py`（`ensure_indexed` 门）
- Test: `tests/test_tokenize_decompose.py`（新建）

**Interfaces:**
- Consumes: 既有 `_STOPWORDS`、`jieba.cut_for_search`。
- Produces:
  - `segmenter.TOKENIZER_VERSION: str = "2"`（常量注释含 Review Focus-2 立法）。
  - `segmenter.decompose_ascii(raw: str) -> list[str]`——原形在前；纯 ASCII `[A-Za-z0-9]+` 且含驼峰（小写→大写）或字母↔数字边界时，按 `[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|[0-9]+` 出件、件长 >1 才保留，**件数 <2 不分解**（原形独存）；其余输入恒返回 `[raw]`。输出保留原始大小写（lower 由 `tokenize_normalized` 统一做——lower 前执行是 spec §3.1 承重）。
  - `segmenter.tokenize_normalized(text: str, *, keep_single_cjk: bool = False) -> list[str]`：jieba 切分 → 逐 raw token 过 `decompose_ascii` → `strip().lower()` → 停用词/`len>1` 过滤（`keep_single_cjk` 保留单字 CJK，供 fuzzy 档，口径同现 `_query_tokens`）。
  - `_tokenize_for_index(text)` == `" ".join(tokenize_normalized(text))`；`_query_tokens` 内部分词/过滤改走 `tokenize_normalized(query, keep_single_cjk=...)`——两侧镜像。
  - `_select_t3(tokens)` 守卫（B2）：**纯 ASCII token 当且仅当其真子串幸存数 ≥2 时才被互消掉**（`ios`/`os` ⇒ ios 留；`macstudio`/`mac`/`studio` ⇒ 全形可消）；非 ASCII 行为逐字不变。
  - `segments_sql.get_search_meta(conn, key) -> str | None` / `set_search_meta(conn, key, value) -> None`；表 `search_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)` 进 `init_segments` DDL。
  - `ensure_indexed` 门：空库重建路径成功后 `set_search_meta("tokenizer_version", TOKENIZER_VERSION)`；非空库两查之后比对 meta，不等 ⇒ `rebuild_segments_all` 后（提交后）再写 meta；`sqlite3.OperationalError` ⇒ 重读 meta，已被对端 bump 则返回，否则 raise。

- [x] **Step 1: 写失败测试（分解/口径/守卫单元）**

```python
# tests/test_tokenize_decompose.py（单元部分）
from server.vault.fs.segmenter import (TOKENIZER_VERSION, decompose_ascii,
                                       tokenize_normalized)
from server.vault.db.segments_sql import _query_tokens, _select_t3

def test_decompose_camel_and_digit():
    assert decompose_ascii("macStudio") == ["macStudio", "mac", "Studio"]
    assert decompose_ascii("macStudio128G") == ["macStudio128G", "mac", "Studio", "128", "G"]
    assert decompose_ascii("SwiftUI") == ["SwiftUI", "Swift", "UI"]
    assert decompose_ascii("swift") == ["swift"]        # 无边界不分解
    assert decompose_ascii("128G") == ["128G"]          # 件数<2
    assert decompose_ascii("丢链") == ["丢链"]

def test_tokenize_normalized_lower_before_after():
    assert tokenize_normalized("macStudio 128G") == ["macstudio", "mac", "studio", "128g"]
    assert tokenize_normalized("SwiftUI") == ["swiftui", "swift", "ui"]
    # 索引/查询镜像同源（同串同结果）
    assert tokenize_normalized("swiftUI动效指导") == _query_tokens("swiftUI动效指导")

def test_select_t3_guard():
    assert _select_t3(["ios", "os"]) == ["ios", "os"]                       # B2：件<2 全形留
    assert _select_t3(["macstudio", "mac", "studio"]) == ["mac", "studio"]  # 件=2 可消
    assert _select_t3(["搜索引擎", "搜索", "索引", "引擎"]) == ["搜索", "索引", "引擎"]  # 非 ASCII 逐字不变
```

- [x] **Step 2: 跑红** — `pytest tests/test_tokenize_decompose.py -v` FAIL。
- [x] **Step 3: 实现 segmenter（含常量注释：升级 jieba 必须 bump TOKENIZER_VERSION）与 `_query_tokens`/`_select_t3` 委托/守卫。**
- [x] **Step 4: 跑绿** — 单元 PASS；`pytest tests/test_recall_tiers.py tests/test_search_tokens.py -q` 既有钉家族 PASS（fixture 词面 YARA/Recalls/Plain 无分解边界，已核实）。
- [x] **Step 5: 写失败测试（meta 表 + 门 + 重建端到端）**

```python
def test_search_meta_roundtrip(db_conn):
    from server.vault.db.segments_sql import get_search_meta, set_search_meta
    assert get_search_meta(db_conn, "tokenizer_version") is None
    set_search_meta(db_conn, "tokenizer_version", "x"); db_conn.commit()
    assert get_search_meta(db_conn, "tokenizer_version") == "x"

def test_ensure_indexed_rebuilds_on_version_bump(tmp_path, db_conn):
    # 建旧口径行（手工插 segments 行不含部件）→ meta 写 "1" → ensure_indexed
    # → 该文件重切出行含部件 token + meta == TOKENIZER_VERSION
    ...

def test_ensure_indexed_meta_written_after_rebuild_commit(tmp_path, db_conn, monkeypatch):
    # rebuild_segments_all 内插桩：此刻 get_search_meta 仍为旧值（后写序，spec §3.3）
    ...

def test_decompose_end_to_end_matrix_strict(tmp_path, db_conn, vault_dir):
    # fixture 文档含 "macStudio 128G 与 SwiftUI 动效"（write_bytes 二进制写）
    # strict 逐查询断言命中：mac 128G / mac studio / swift / swift-ui / macStudio / SwiftUI / macstudio
    # near 档 iOS 退化钉：fixture 含 "iOS 17" 文档与裸 "os 内核" 文档，
    # 查询 iOS ⇒ 命中前者；结果不含后者（B2）
    ...
```

- [x] **Step 6: 实现 indexer 门 + meta 读写 + busy 重读**（时序与降级按 Interfaces 块；重建耗时顺带打印备 Task 8 入档）。
- [x] **Step 7: 全量跑绿** — `pytest tests/ -q`（既有家族零修改全绿）。
- [x] **Step 8: Commit** `git commit -am "feat(track1): ASCII 词形归一规则双侧生效——decompose+镜像分词点+T3 守卫+tokenizer_version 门（后写序/busy 重读）"`

---

### Task 3: 轨 2 · 别名族解析器（fail-open 契约）

**Files:**
- Create: `server/vault/fs/aliases.py`
- Test: `tests/test_aliases_parse.py`（新建）

**Interfaces:**
- Produces:
  - `ALIASES_REL_PATH = "index/aliases.md"`。
  - `parse_alias_families(text: str, warn=logger.warning) -> list[frozenset[str]]`——纯函数，spec §4.1 六条规则：族行 `- a, b[, c…]`（其余行忽略）；成员经 `tokenize_normalized` 归一后恰 1 token 否则整族忽略 + warn（**warn 文案必须含原始行文本 + 各成员归一产物**，I5）；去重后成员 <2 或 >10 ⇒ 忽略+warn；族数 >200 ⇒ 尾部忽略+warn；永不抛。
  - `load_alias_families(vault_dir: Path | str) -> tuple[frozenset[str], ...]`——读 `vault_dir/index/aliases.md`（utf-8、BOM 容忍、CRLF 归一）；文件缺失/任何 IO/解码错 ⇒ `()` + warn（含路径），永不抛。**只认这一个固定路径**（conflict 副本天然不读，Review Focus-4 钉此）。

- [x] **Step 1: 写失败测试**（每条规则一个测试）

```python
def test_parse_basic_and_order():
    fams = parse_alias_families("# t\n\n- 丢链, 断链, 死链\n- 知识, zhishi\n")
    assert fams == [frozenset({"丢链", "断链", "死链"}), frozenset({"知识", "zhishi"})]

def test_zero_token_member_warn_contains_line_and_products(caplog):
    fams = parse_alias_families("- 知识, 热更\n", warn=lambda m: logging.warning("aliases %s", m))
    assert fams == []  # 热更归一后 0 token → 整族忽略
    msg = caplog.text
    assert "知识" in msg and "热更" in msg and "[]" in msg.replace("'", "")  # 原文行 + 归一产物可辨

def test_caps_and_guards():
    assert parse_alias_families("- a, b") == []                       # 成员单 token 后重复/不足
    assert len(parse_alias_families("\n".join(f"- 甲{i}, 乙{i}" for i in range(205)))) == 200
    assert parse_alias_families("- " + ", ".join(f"词{i}" for i in range(11))) == []  # >10

def test_crlf_bom_bytes():
    text = "\ufeff# t\r\n- 丢链, 断链\r\n".lstrip("\ufeff")  # load 层剥 BOM 另测
    assert parse_alias_families(text.replace("\r\n", "\n")) != []

def test_load_never_raises(tmp_path):
    assert load_alias_families(tmp_path) == ()
    (tmp_path / "index").mkdir()
    (tmp_path / "index" / "aliases.md").write_bytes("- 丢链, 断链\r\n".encode())
    assert load_alias_families(tmp_path) == (frozenset({"丢链", "断链"}),)
    (tmp_path / "index" / "aliases.conflict-mac.md").write_bytes("- 甲, 乙\n".encode())
    assert load_alias_families(tmp_path) == (frozenset({"丢链", "断链"}),)  # 只认固定路径
```

- [x] **Step 2: 跑红** → **Step 3: 实现** → **Step 4: 跑绿 + `pytest tests/ -q`** → **Step 5: Commit** `git commit -am "feat(track2): aliases.md 解析/装载纯函数——fail-open 全契约+warn 含原文与归一产物"`

---

### Task 4: 索引面排除回归钉（零生产改动，v3 修正）

**Files:**
- Test: `tests/test_aliases_index_exclusion.py`（新建）

**Interfaces:** Consumes: `conftest` 的 `vault_dir`/`db_conn`、`index_segments`、`file_ops.apply_change`、`rebuild_segments_all`。

- [x] **Step 1: 写测试**（若全绿则说明既有面成立——**绿即为交付**；红即停，spec §4.5 前提被破坏，回报而非改测试）

```python
def test_aliases_md_never_segmented_incremental(vault_dir, db_conn):
    p = vault_dir / "index" / "aliases.md"; p.parent.mkdir(); p.write_bytes("- 丢链, 断链\n".encode())
    apply_change(db_conn, vault_dir, "index/aliases.md", "add")
    assert db_conn.execute("SELECT count(*) FROM segments WHERE path='index/aliases.md'").fetchone()[0] == 0
    p.write_bytes("- 丢链, 断链, 死链\n".encode()); db_conn.commit()
    apply_change(db_conn, vault_dir, "index/aliases.md", "modify")
    assert db_conn.execute("SELECT count(*) FROM segments WHERE path='index/aliases.md'").fetchone()[0] == 0

def test_aliases_md_never_segmented_full_rebuild(vault_dir, db_conn):
    (vault_dir / "index").mkdir(); (vault_dir / "index" / "aliases.md").write_bytes("- 甲, 乙\n".encode())
    rebuild_segments_all(db_conn, vault_dir); db_conn.commit()
    assert db_conn.execute("SELECT count(*) FROM segments WHERE path LIKE 'index/%'").fetchone()[0] == 0
```

- [x] **Step 2: 跑并确认绿；若 `apply_change` 的 action 名与现网词汇（如 `"add"`）不符，按 `file_ops.py` 实际常量对齐后复跑。**
- [x] **Step 3: Commit** `git commit -am "test(aliases): index/ 索引面排除回归钉（EXCLUDED_INDEX_DIRS 既有面行为证明）"`

---

### Task 5: 展开选择层（`expand_groups` / `query_token_groups` / `query_tokens` 扩展）

**Files:**
- Modify: `server/vault/db/segments_sql.py`
- Test: `tests/test_alias_expansion.py`（新建，单元部分）

**Interfaces:**
- Consumes: `RECALL_TIERS`、`_query_tokens`、`_select_t2/_select_t3`；Task 3 的 `frozenset` 族形。
- Produces:
  - `expand_groups(selected: list[str], preselection: list[str], families: tuple[frozenset[str], ...]) -> list[list[str]]`——每选中 token 一组：`[head] + sorted(成员)`，成员 = 命中 head 的族 ∪ **命中 preselection 中任一「含 head 的全形」的族**（I3 全形保留；全形判定 = `head != f and head in f`）；成员去重、不含 head、排序稳定。
  - `query_token_groups(query: str, tier: str, families: tuple = ()) -> list[list[str]]`——档位选词（现 `query_tokens` 的选词序列）后过 `expand_groups`（`preselection` = 档位选择前 `_query_tokens` 全列）。
  - `query_tokens(query, tier, *, fuzzy_keep_single_cjk=True, families=()) -> list[str]`——口径 spec §5.1a：各组 head 原序（含重复）+ 新增成员按组序去重追加。`families=()` ⇒ 逐字节等于现状（各组单成员、无追加）。

- [x] **Step 1: 写失败测试**

```python
FAMS = (frozenset({"丢链", "断链"}), frozenset({"swift", "swiftui"}))

def test_expand_head_membership_and_fullform_merge():
    # I3：T3 选中 [swift, ui]，全形 swiftui（preselection）所属族并入 swift 组
    g = expand_groups(["swift", "ui"], ["swiftui", "swift", "ui"], FAMS)
    assert g[0] == ["swift", "swiftui"] and g[1] == ["ui"]

def test_expand_no_family_singletons_order():
    assert expand_groups(["甲", "乙"], ["甲", "乙"], FAMS) == [["甲"], ["乙"]]

def test_query_tokens_extension_empty_byte_identity():
    q = "macStudio 设计 设计"
    for tier in ("strict", "near", "relaxed", "fuzzy"):
        assert query_tokens(q, tier, families=()) == query_tokens(q, tier)

def test_query_tokens_originals_then_deduped_members():
    out = query_tokens("丢链", "strict", families=FAMS)
    assert out[0] == "丢链" and set(out[1:]) == {"断链"}
    out2 = query_tokens("甲 甲", "strict", families=())
    assert out2 == ["甲", "甲"]  # 原样含重复（§5.1a）
```

- [x] **Step 2: 跑红** → **Step 3: 实现** → **Step 4: 跑绿（含 `pytest tests/test_search_tokens.py -q` 零修改绿）** → **Step 5: Commit** `git commit -am "feat(expand): 展开选择层——expand_groups 全形保留(I3)+query_tokens families 扩展(§5.1a 口径)"`

---

### Task 6: 四档表达式接入 + rag_search/路由接线 + e2e

**Files:**
- Modify: `server/vault/db/segments_sql.py`（`segments_search` 加 `families` 参数，四档构建改用 groups + `fts_query.group`）
- Modify: `server/ai/search.py`（`rag_search` 装载 families，两处 `segments_search` 下传）
- Modify: `server/routes/recall.py`（tokens 键 `query_tokens(query, tier, families=...)`；vault_dir 取 `ctx.vault_dir`；降级 except 面不变）
- Test: `tests/test_alias_expansion.py`（追加 e2e/路由部分）

**Interfaces:** Consumes: Task 1 `group()`、Task 3 `load_alias_families`、Task 5 `query_token_groups`。Produces: `segments_search(..., families: tuple[frozenset[str], ...] = ())`。

四档构建（spec §5.2）：strict `and_expr([group([phrase(m) for m in g]) for g in groups])`；near——groups 笛卡尔积组合各 `near_expr([phrase(m)…])` 再 `or_expr`，组合数 = Σ 展开后积 >32 ⇒ **全组降回仅 head**（等价现状表达式）；单组（或全组合退化为单 phrase 项）⇒ 走既有单 token 降级路 + `group()`；relaxed——逐组 `or_expr` MATCH（`exclude_code` 照旧），`seg_tokens`/`best_seg` 键从 token 换 **组下标**，`total = len(groups)`；fuzzy——`or_expr([_fuzzy_part(m) for g in groups for m in g])`。

- [x] **Step 1: 写失败测试（表达式形态 + 覆盖 + 降级 + e2e + 路由）**

```python
def test_near_cap_degrade(...):   # 两族各 6 成员 × 组合 >32 ⇒ 表达式 == 现状 heads 表达式
def test_relaxed_coverage_group_denominator(...):  # 组内任一成员命中 = 该组覆盖
def test_aliases_e2e_strict(vault_dir, db_conn, tmp_path):
    # fixture 正文含「断链」的文档；vault_dir/index/aliases.md 写 "- 丢链, 断链"
    # rag_search(..., recall="strict") 查询 丢链 ⇒ 命中该文档（族经文件装载）
def test_empty_families_all_tiers_identical(vault_dir, db_conn):
    # 同 fixture 无词表：四档结果与 families=() 完全一致（§5.5 展开层等价）
```

（路由测试按 `tests/test_api.py` 现成 app/client fixture 形态：GET `/api/ai/search` 响应 `tokens` 首元素 = head、成员去重追加、异常降级 `[]` 路径不变。）

- [x] **Step 2: 跑红** → **Step 3: 实现四档 + 接线** → **Step 4: 全量跑绿（既有四钉家族零修改）** → **Step 5: 浏览器人工核对高亮边界（Review Focus-5），结论写入 commit 注** → **Step 6: Commit** `git commit -am "feat(expand): 四档表达式接入 families+rag_search/路由接线（near cap 32/coverage 按组/丢链 e2e）"`

---

### Task 7: 盘点 lint 脚本 `scripts/alias_candidates.py`

**Files:**
- Create: `scripts/alias_candidates.py`（stdlib only；argparse：`--vault` 默认 `~/md-vault`）
- Test: `tests/test_alias_candidates.py`（新建；用 `importlib.util.spec_from_file_location` 加载脚本模块）

**Interfaces:**
- Produces（脚本内可测纯函数）：`normalized_shape(s) -> str`（lower + 去 `[-_ ]`）；`collect_vocab(vault_dir) -> list[tuple[str, str]]`（TAGS.md 词表行 + index/entities.md `## ` 标题 + 全库 frontmatter `title:`/首 `# ` 行 → (term, source)）；`zero_hit_queries(index_db_path) -> list[str]`（`mode=ro` 打开 `recall_queries`：`hits=0 AND traffic != 'synthetic'`）；`dead_lines(aliases_text) -> list[tuple[int, str]]`（复用 Task 3 `parse_alias_families` 的忽略判定报告死行：行号 + 原文）；`main()` 输出分组候选清单（(a) 受控面同形碰撞对；(b) 零命中词 × 受控面归一化包含/相等近碰撞）+ 死行节。全程只读（sqlite `mode=ro` URI、不写 vault）。

- [x] **Step 1: 写失败测试**（tmp vault：TAGS.md/entities.md/带零命中行的 index.db 手写 fixture + aliases.md 死行；断言候选对与死行报告）
- [x] **Step 2: 跑红** → **Step 3: 实现脚本** → **Step 4: 跑绿** → **Step 5: 对真实 vault 试跑一次（只读，人眼过一遍输出，候选质量备注进 commit）** → **Step 6: Commit** `git commit -am "feat(lint): alias_candidates 只读盘点——同形碰撞/零命中近碰撞/词表死行自检"`

---

### Task 8: 真库验收 + 重建耗时入档 + 发布时序演练

**Files:**
- Modify: `docs/superpowers/plans/2026-11-25-query-alias-alignment.md`（本文件——勾验收框、贴实测数据）

- [x] **Step 1:** 停全部服务 → 起新版主服务器，记录启动日志中门重建耗时（TOKENIZER_VERSION 首 bump 触发），把 `rebuild_segments_all @真库 = X ms` 记入本文件；确认启动后 `index/%` 零 segments 行、meta == TOKENIZER_VERSION。
- [x] **Step 2:** 发布时序演练（Review Focus-1）：按 §3.3 顺序重启全部进程，把 runbook 步骤补进 `server/templates/README.md` 或 README 索引维护节。
- [x] **Step 3:** spec §8 验收清单逐条真库执行（strict：`swift`/`swift-ui`/`mac 128G`/`mac studio` 命中期望；`丢链`/`zhishi` 先在真库 `index/aliases.md` 各登记一行，重查热更秒级生效并零自命中），结果贴本文件。
- [ ] **Step 4:** Windows 真机（如有）跑 `python scripts/alias_candidates.py` 死行自检（Review Focus-3）。—— 本机为 macOS，Windows 真机轮待用户侧执行（脚本平台无关，CRLF/BOM 面已有单测钉）。
- [x] **Step 5:** 提交验收记录：`git commit -am "docs(plans): R1 真库验收记录（重建耗时/验收矩阵/发布时序 runbook）"`
- [ ] **Step 6:** 下一哨兵周期核对 repeat-failure 清单 `swift`/`丢链` 消失（异步判据，不阻塞合并）。—— 待下一哨兵 run（bgagent 无 `write_doc` 旧疾见交接件 §122，报告若仍走 `待办/` 承载则人工核该节）。

---

## 自审备忘（计划作者）

- spec 覆盖：§3/§3.2→T2；§4/§4.1/§4.5→T3+T4；§5.1/§5.1a/§5.3/§5.5→T5+T6；§5.2→T6；§6 lint→T7；§3.3/§8 真库面→T8；§10/§11 无实现物。
- 类型一致性核对点：`frozenset[str]` 族形贯穿 T3→T5→T6；`group()` 单成员裸渲染是 T2 表达式字节等价与 T6 四档共用的同一函数。

---

## 验收记录（2026-11-25 执行期回填）

**真库门重建**：`ensure_indexed` @真库（10672 segments / rglob 全扫，无 meta 行首触发）= **4731 ms**（进程含 jieba 前缀字典加载 ~0.25s）。重建后 meta == `2`，含 `swiftui`+部件 `swift` 的段 69 行；`index/%` 零 segments 行复核通过。

**验收矩阵**（HTTP `/api/ai/search`，真库 + `index/aliases.md` 登记 `丢链,断链,死链,孤链` 与 `知识,zhishi` 两行后）：

| 查询 | 档 | 结果 |
|---|---|---|
| `swift` | strict | 命中（m1-plan/评审 等，`swift` 部件入索引） |
| `swift-ui` / `SwiftUI` | strict | `swift-ui动效指导.md`/`swift-ui样式指导.md` 命中（此前零） |
| `丢链` | strict/near | 8 篇，含**仅含「死链/断链」字样**的《修正记录-2026-11》《迁移映射表》（族展开生效） |
| `zhishi` | strict/relaxed | 命中《第一性原理》《L1-在线化》等（此前零） |
| `mac 128G` / `mac studio` / `macStudio128G` | strict | **库内无含 macStudio/128G 词形的文档**（FTS `macstudio` 零行、grep 全库无「Mac Studio」）——内容缺失非词形缺口；机制在合成库矩阵钉（`test_tokenize_decompose::test_matrix_strict_hits`）覆盖 |

**高亮目检（Review Focus-5）**：搜索抽屉搜「丢链」，首命中底色 + 同句 `断链/死链/孤链` 加粗分层渲染正确（截图 `.openchamber/screenshots/alias-marks-2026-11-25T06-35-29-957.jpg`）；前端 alternation 不分大小写、长词优先（既有钉），无词边界事故。**用户复核二次返工（5e70811）**：交接件首卡「丢链」未高亮——原文全部反引号包裹被「代码内不标」旧契约吞掉；翻转半契约（代码/粗体内命中词进 mark，星号免疫保留），node 探针翻钉 + 目检/DOM inspect 双证。

**发布时序（Review Focus-1）**：按 §3.3 演练——停旧主服务器 → 门重建 → 起新版，全程单一写者。runbook 已入 README「索引」节（代际升级先停长驻写面再起新版）。**遗留**：长驻 MCP stdio 进程仍跑旧代码（宿主管理，重载后查询侧展开才生效；索引侧部件对新旧代码同时可见，无断裂）。

**验收期实现修正**：存量真库无 `search_meta` 表（该表 DDL 挂在 `init_segments` 而 `open_index_db` 不跑 init）→ `ensure_indexed` 门读前先跑幂等 `init_segments`（`search_meta` 先于门读存在）；测试 fixture 走 `init_db` 全程未见此洞，真库首碰即显形——门自身对存量库健壮。

**lint 试跑（Task 7）**：真库 578 受控词 × 361 零命中，`swift` 类近碰撞如期显形；fragment 噪声（`-rep`/`swi`）属候选清单性质，人审收敛。零命中台账含本次验收自产 mac 三行（web human 流量，下轮哨兵若引用需知悉）。

**整枝独立审查（oracle 子会话 `ses_dee9143caffeFV6zEWjVhAqV8q`，结论「修后合并」→ 已修口 `efd82f6`，复跑 1764 全绿）**：

- Major-1 **near 档字节等价破口**：HEAD 曾用 `phrase(m)` 渲染 NEAR 参数（main 为裸 token）——修正回裸渲染，families=() 四档表达式逐字节不变式恢复字面成立（计划接口块与 spec §5.5 冲突，采 spec 侧；此即该 erratum 备案）。
- Major-2 **组合封顶物化洞**：`list(product(*groups))` 在 cap 检查前物化全笛卡尔积（词表合法上限 10 成员×7 head = 10⁷ 元组 ⇒ HTTP 可达 DoS）——改乘法先判、product 零调用钉在案。
- 两项偏离均裁**成立**：pairs 血缘签名「严格优于计划」（裸子串判据会把无关包含误并族）；NEAR 自对组合「需两次出现」前提经真 FTS5 实验证伪（同一短语两侧偏移重合，单出现即匹配），I3 每部件组并族语义维持。
- Minor 随手修口：aliases 缺失 warn-once（计划契约 vs 无表用户刷屏）、lint utf-8-sig/NULL traffic、虚哨测试改原语链独立参照、§8-6 补 relaxed/fuzzy 判别钉、全角逗号口径焊死。
- 审查确认无恙：后写序/busy 重读/幂等 init 时序链、B2 守卫（CJK 路径逐字不变、rest 回退双侧死码）、fail-open 全链、接线、lint 只读纪律、钉家族零修改（diff 0 行实锤）。


