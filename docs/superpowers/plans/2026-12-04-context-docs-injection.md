# context_docs 上下文注入 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把主聊天 agent 的「见[[个人记忆]]/见[[AGENTS]]」提示词指针升级为 harness 注入：`ai.context_docs: off|live`（默认 live），live 档每轮 chat 起点比对文档、变化才追注，附 UI 可见性（头部徽标 + 历史折叠条）。

**Architecture:** 复用既有 reminders 双类机制（live = UserReminder 变化追注，与 DocPathUserReminder 同族去重）；新帧 `context_inject` 经 RunHub 既有 seq/回放通道；框架行前缀集合在四个识别面同步登记（reminders/sessions/chatRestore/interrupts）。

**Tech Stack:** Python 3 / FastAPI / pytest（无 pytest-asyncio，`asyncio.run()` 包同步测试）；前端 Vue 3 CDN SPA 无构建步（node 直 import 行为测试）。

**Spec:** `docs/superpowers/specs/2026-12-04-context-docs-injection-design.md`（rev2，含 oracle r1 评审落账）

## Global Constraints

- 仅主聊天通道（`server/routes/agent.py` 装配面）；bgagent 角色 prompt 不动。
- 值域逐字：`off` / `live`，默认 `live`；标记前缀逐字：`[个人记忆]`、`[维护指南]`；截断尾标逐字：`…（截断）`。
- 前端 JS 禁 Python 串 API（casefold/rstrip 等）；含 select 的字段容器必须 `div.st-field` + `label[for]`（label 容器内禁放 labelable 后代）。
- UI/CSS 改动须用户浏览器目检后才可 commit（仓库规矩：tests pass ≠ UI works）。
- 不 commit 任何未经目检的 UI 改动；后端任务逐任务 commit。
- 每任务收尾跑 `pytest tests/ -x -q` 全量确认无回归。
- 分层红线：`sessions.py` 不 import agent 层；跨目录一致性靠同源钉。

## Review Focus

1. 文档中途被删/不可读 → render 返回 None，不注入不炸，历史旧行留存（Task 2 钉）。
2. `个人记忆.md` 落入隐私目录 → 不注入、无帧、无折叠条、不泄露存在性（Task 2 钉）。
3. 真实用户消息恰以 `[个人记忆]` 开头 → 被当注入行渲染折叠条/豁免计数（D5 已备案接受的债；Task 4/6 钉其**行为**=不炸且按注入行处理，防实施者意外发明不同行为）。
4. 会话中途 off（设置保存）→ 下一条消息起无新注入，存量历史注入行仍在上下文（Task 3 装配钉 + Task 1 校验钉）。
5. 正文恰超 `read_doc_max_chars` 边界 → 截断带尾标、不越界不炸（Task 2 钉）。
6. live 注入后断线重连 snapshot → 折叠条唯一来源=持久化行，不与帧叠加双条（Task 6 钉）。

---

### Task 1: 配置面 `ai.context_docs`

**Files:**
- Modify: `server/config/ai.py`（AIConfig dataclass）
- Modify: `server/config/core.py`（ai 段解析块，约 :104-123）
- Modify: `config.example.yaml`（ai 段）
- Modify: `server/routes/settings.py`（`_AI_KEYS`，约 :79-81）
- Test: `tests/test_context_docs.py`（新建）

**Interfaces:**
- Consumes: 无（首任务）
- Produces: `AIConfig.context_docs: str`（值域 `{off, live}`，默认 `"live"`）；`_AI_KEYS` 含 `"context_docs"`。后续任务经 `ctx.ai_config.context_docs` 消费。

- [ ] **Step 1: 写失败测试**（`tests/test_context_docs.py`，照 `tests/test_config.py` 的 tmp yaml + `load_server_config` 模式）

```python
def _ai_cfg(tmp_path, ai_extra: str) -> ...:  # 照 test_config.py 造最小 yaml（server 段 + ai.base_url）
    ...

def test_context_docs_default_live(tmp_path):
    cfg = ...  # ai 段不带 context_docs
    assert cfg.ai.context_docs == "live"

def test_context_docs_off_passes(tmp_path):
    ...  # context_docs: off → cfg.ai.context_docs == "off"

def test_context_docs_invalid_raises(tmp_path):
    ...  # context_docs: once → pytest.raises(ValueError)，match=r"^ai\.context_docs"
```

- [ ] **Step 2: 跑失败** — `pytest tests/test_context_docs.py -v`，Expected: FAIL（AttributeError/断言）
- [ ] **Step 3: 实现** — `ai.py`：AIConfig 加 `context_docs: str = "live"`；`core.py` ai 解析块加 `context_docs=str(ai_raw.get("context_docs", "live")).strip().lower()`，值域校验 `{"off","live"}`，非法 raise `ValueError(f"ai.context_docs must be one of off/live, got {raw!r}")`（消息前缀 = 设置页段名锚，照 parse_sampling 契约）；`settings.py` `_AI_KEYS` 加 `"context_docs"`；`config.example.yaml` ai 段加 `context_docs: live  # off=不注入；live=会话内热更新（文档变化才追注）`
- [ ] **Step 4: 跑绿** — `pytest tests/test_context_docs.py tests/test_config.py -v`
- [ ] **Step 5: 全量 + commit** — `pytest tests/ -x -q`；`git add -A && git commit -m "feat(config): ai.context_docs 两档注入开关（默认 live）"`

---

### Task 2: 渲染 helper + `ContextDocsUserReminder`

**Files:**
- Modify: `server/agent/reminders.py`
- Test: `tests/test_context_docs.py`

**Interfaces:**
- Consumes: `server/core/privacy.py::is_privacy(dirs, path) -> bool`；`UserReminder` 基类（`render(self, agent, ctx)` / `last_injected(self, messages)`）
- Produces:
  - `CONTEXT_DOC_SPECS: tuple[tuple[str, str], ...] = (("个人记忆", "个人记忆.md"), ("维护指南", "AGENTS.md"))`（label, 文件名）
  - `render_context_doc(vault_dir: Path, filename: str, label: str, max_chars: int, privacy_dirs: tuple[str, ...] | None) -> str | None` —— 缺失/隐私命中 → None；剥 frontmatter；超 max_chars 截断加尾标；返回 `f"[{label}]\n{body}"`
  - `class ContextDocsUserReminder(UserReminder)`：`__init__(self, label: str, filename: str)`；属性 `prefix = f"[{label}]"`；`render(agent, ctx)` 从 `agent.spec` 取 vault_dir/read_doc_max_chars/privacy（privacy None → dirs None）；`last_injected(messages)` 反向扫 role=user 且 content 以 `self.prefix` 开头，返回最近一条 content 或 None

- [ ] **Step 1: 写失败测试**（tmp vault 造两篇文档；agent stub 照 `tests/test_privacy_docpath_injection.py` 的构造模式）

```python
def test_render_strips_frontmatter_and_marks(tmp_vault): ...      # 载荷首行 == "[个人记忆]"，无 "---"
def test_render_missing_file_returns_none(tmp_vault): ...
def test_render_truncates_with_tail_marker(...): ...              # len(body) == max_chars + 尾标行
def test_render_privacy_hit_returns_none(...): ...                # privacy_dirs=("0-隐私",)，文件在 0-隐私/ 下 → None
def test_last_injected_dedup(...): ...                            # 相同 → 命中；变化 → 不命中；无前缀行 → None
```

- [ ] **Step 2: 跑失败** — `pytest tests/test_context_docs.py -v`
- [ ] **Step 3: 实现** — 按 Interfaces 签名写；frontmatter 剥离：内容以 `---\n` 起 → 找下一个 `\n---\n`，取其后至正文；截断：`body[:max_chars] + "\n…（截断）"`（仅当 `len(body) > max_chars`）
- [ ] **Step 4: 跑绿** — `pytest tests/test_context_docs.py -v`
- [ ] **Step 5: 全量 + commit** — `pytest tests/ -x -q`；`git commit -m "feat(agent): ContextDocsUserReminder 注入渲染与去重"`

---

### Task 3: 装配分派 + `context_inject` 帧

**Files:**
- Modify: `server/routes/agent.py`（`_build_agent_spec`，:102-139）
- Modify: `server/agent/agent.py`（`chat()` reminder 循环，:110-114）
- Modify: `server/agent/events.py`（Event docstring 类型清单加 `context_inject`）
- Test: `tests/test_context_docs.py`

**Interfaces:**
- Consumes: Task 1 `ctx.ai_config.context_docs`；Task 2 `ContextDocsUserReminder`、`CONTEXT_DOC_SPECS`
- Produces: 帧 `Event(type="context_inject", data={"label": str, "content": str})`，仅在实际追注时发；装配：live → `user_reminders` 末尾追加两条（DocPath/Proposal 之后）；off → 不追加

- [ ] **Step 1: 写失败测试**

```python
def test_build_spec_off_has_no_context_reminders(): ...   # _build_agent_spec(ctx stub, context_docs="off") → user_reminders 无 ContextDocsUserReminder
def test_build_spec_live_appends_two_after_proposal(): ...  # 类型序 == [..., DocPath, Proposal, CtxMem, CtxGuide]
def test_chat_yields_frame_only_on_actual_injection(...): ...  # stub runtime（照 test_privacy_docpath_injection 的 chat 驱动模式）：首轮 yield context_inject ×2；同文二轮无帧；改文档三轮再 yield
```

- [ ] **Step 2: 跑失败**
- [ ] **Step 3: 实现** — `_build_agent_spec`：`if ctx.ai_config.context_docs == "live": reminders += [ContextDocsUserReminder(label, fn) for label, fn in CONTEXT_DOC_SPECS]`；`chat()` 循环内追加行后：`if isinstance(r, ContextDocsUserReminder): yield Event("context_inject", {"label": r.label, "content": content})`（ContextDocsUserReminder 存 `self.label`）
- [ ] **Step 4: 跑绿** — `pytest tests/test_context_docs.py tests/test_agent.py tests/test_privacy_docpath_injection.py -v`
- [ ] **Step 5: 全量 + commit** — `pytest tests/ -x -q`；`git commit -m "feat(agent): live 档装配分派与 context_inject 帧"`

---

### Task 4: 登记面——`sessions.py` 前缀集合 + `interrupts.py` + 同源钉

**Files:**
- Modify: `server/vault/db/sessions.py`（:95 常量、`_session_counts`、`_session_title`）
- Modify: `server/bgagent/interrupts.py`（`_is_framework_user`，:224-231）
- Test: `tests/test_db.py`（:384 同源钉）、`tests/test_abort_signals.py`（blob 契约族）

**Interfaces:**
- Consumes: Task 2 的两个标记前缀（字面量）
- Produces: `sessions.REMINDER_PREFIXES: tuple[str, ...] = ("[当前打开:", "[个人记忆]", "[维护指南]")`（取代单常量；`interrupts.py` 改 import 元组）；`_session_counts`/`_session_title`/`_is_framework_user` 对元组任一头匹配即豁免

- [ ] **Step 1: 写失败测试** — `test_db.py`：新前缀 user 行不计 message_count、不作标题；同源钉（Python 三面版）：`DocPathUserReminder._PREFIX` ∈ `REMINDER_PREFIXES`、`ContextDocsUserReminder("个人记忆",…).prefix` ∈、`interrupts.py` import `REMINDER_PREFIXES`（第四面 chatRestore.js 的前缀镜像钉在 Task 6 补入）。`test_abort_signals.py`：照 `test_framework_rows_never_admit_never_inject` 加 `[个人记忆]` 行变体——锚后仅注入行 = 准入门拒；散布前/后窗 = 信号照常、注入正文绝不进 blob
- [ ] **Step 2: 跑失败**
- [ ] **Step 3: 实现** — `sessions.py`：常量改元组（注释同步「四处集合同源」）；两处消费改 `any(content.startswith(p) for p in REMINDER_PREFIXES)`；grep `REMINDER_PREFIX` 全部 importer 逐一改（预期仅 interrupts.py；有则同改）。`interrupts.py`：`_is_framework_user` 改元组匹配
- [ ] **Step 4: 跑绿** — `pytest tests/test_db.py tests/test_abort_signals.py -v`
- [ ] **Step 5: 全量 + commit** — `pytest tests/ -x -q`；`git commit -m "fix(registry): 框架行前缀集合四处同源（sessions/interrupts/钉）"`

---

### Task 5: `system.md` 瘦身 + prompt 钉翻转

**Files:**
- Modify: `server/prompts/system.md`
- Modify: `tests/test_prompt_consistency.py`（:74-82）

**Interfaces:**
- Consumes: 无
- Produces: system.md 无「个人记忆」「维护指南」字样；体积棘轮（<1000）自然满足

- [ ] **Step 1: 写失败测试** — 翻转 `test_system_prompt_kernel_present`：断言 `"个人记忆" not in t`、`"维护指南" not in t`、`"旁白" in t`；docstring 改写（指针退役归机制，机制钉在 test_context_docs.py）
- [ ] **Step 2: 跑失败**（现 system.md 含指针）
- [ ] **Step 3: 实现** — 删「## 个人记忆」「## 维护指南」两节（含空行归并），其余逐字不动
- [ ] **Step 4: 跑绿** — `pytest tests/test_prompt_consistency.py -v`
- [ ] **Step 5: 全量 + commit** — `pytest tests/ -x -q`；`git commit -m "refactor(prompt): system.md 指针退役归 harness 注入"`

---

### Task 6: 前端——chatRestore 折叠条映射 + chatEvents 帧分支

**Files:**
- Modify: `server/templates/js/utils/chatRestore.js`（:15 常量、:49-53 user 分支）
- Modify: `server/templates/js/utils/chatEvents.js`（applyEvent switch）
- Test: `tests/test_web_ui_audit.py`（尾部追加 node 行为测试，照 :483 `import(path.as_uri())` + `process.exit(n)` 模式）

**Interfaces:**
- Consumes: Task 3 帧形状 `{type:'context_inject', label, content}`；Task 4 前缀字面量
- Produces: 注入描述符 `{role:'inject', label: '个人记忆'|'维护指南', content: <标记行+正文全文>, expanded: false}` —— mapHistory 与 applyEvent 双路同形；`[当前打开:` 行维持全隐藏；system 行零产出

- [ ] **Step 1: 写失败 node 测试** — ① mapHistory：`[个人记忆]` user 行 → inject 描述符（label/content 正确）；`[当前打开:` 行 → 无产出；system 行（主提示词形态）→ 无产出；两次注入 → 两条描述符。② applyEvent：`context_inject` 帧 → ctx 追加同款描述符；未知帧型 → 忽略（既有 default 行为不回归）
- [ ] **Step 2: 跑失败** — `pytest tests/test_web_ui_audit.py -k chat -v`
- [ ] **Step 3: 实现** — chatRestore：`REMINDER_PREFIXES` 数组 + user 分支三分（当前打开→continue；注入前缀→push inject 描述符；其余→照旧）；chatEvents：`case 'context_inject'` 追描述符（照 `user_message` case 模式）
- [ ] **Step 4: 跑绿** — `pytest tests/test_web_ui_audit.py -v`
- [ ] **Step 5: 全量 + commit** — `pytest tests/ -x -q`；`git commit -m "feat(ui): 注入行折叠条映射与 context_inject 帧分发"`

---

### Task 7: 设置页下拉（AI 卡）

**Files:**
- Modify: `server/templates/js/components/SettingsPage.js`（AI 卡字段区、hydrate、buildPayload）
- Test: `tests/test_web_ui_audit.py`（静态钉，照采样六键的镜像钉模式）

**Interfaces:**
- Consumes: Task 1 `ai.context_docs`（GET 带出 / PUT 回传）
- Produces: AI 卡下拉「记忆与指南注入」，选项逐字：`不注入`（off）/ `会话内热更新`（live）；hydrate 缺省回填 `live`；payload 写 `ai.context_docs`

- [ ] **Step 1: 写失败静态钉** — SettingsPage 源码含 `context_docs` 选项数组（两值逐字）、hydrate 镜像 `context_docs: (ai && ai.context_docs) || 'live'`、payload 含 `ai.context_docs`；**label 红线钉**：该字段容器为 `div.st-field` + `label[for]` 形态（不得是含 select 的 `label.st-field`）
- [ ] **Step 2: 跑失败**
- [ ] **Step 3: 实现** — 照 `reasoning_effort` select 模式（`data-fk="ai.reasoning_effort"` 族的收集通路）；错误绑定 `err('ai.context_docs')` 同族
- [ ] **Step 4: 跑绿** — `pytest tests/test_web_ui_audit.py -v`；`node --check server/templates/js/components/SettingsPage.js`
- [ ] **Step 5: 全量 + commit** — `pytest tests/ -x -q`；`git commit -m "feat(settings): AI 卡 context_docs 下拉"`

---

### Task 8: 前端——AIChatPanel 徽标 + 折叠条渲染 + 设置联动

**Files:**
- Modify: `server/templates/js/components/AIChatPanel.js`（头部区 + 消息渲染）
- Modify: `server/templates/js/app.js` 或 `SettingsPage.js`（保存成功后刷新联动——先查既有钩子如 settingsOpenSeq/state 版本号，能复用则复用，不新造机制）
- Test: `tests/test_web_ui_audit.py`（静态钉）+ **用户浏览器目检（commit 前置条件）**

**Interfaces:**
- Consumes: Task 6 inject 描述符；`GET /api/settings` → `data.ai.context_docs`
- Produces: 徽标（mode≠off 显示「已注入：个人记忆 · 维护指南」，tooltip 注「会话内热更新」语义）；折叠条（细灰、默认收起、点开看正文）；设置保存 → 徽标档位联动刷新

- [ ] **Step 1: 静态钉**（test_web_ui_audit）——徽标文案逐字、`context_docs` 拉取与联动存在、折叠条渲染分支存在
- [ ] **Step 2: 实现**（视觉细节 @designer 定稿：细灰条形态、开合交互、徽标位置与既有头部层级不打架；z 层序照壳层表。刷新联动复用 Task 7 下拉保存成功的同一钩子——两任务先后串行，SettingsPage.js 写面不并行）
- [ ] **Step 3: 跑绿** — `pytest tests/test_web_ui_audit.py -v`；`node --check` 涉改 JS
- [ ] **Step 4: 用户目检** — 起服务（`python -m server.main config.yaml`），浏览器核对：off/live 切换徽标、注入折叠条开合、`[当前打开:` 仍隐藏、移动端不溢出。**目检通过前不 commit**
- [ ] **Step 5: commit** — `git commit -m "feat(ui): 注入徽标与历史折叠条"`

---

## 收尾

- [ ] 全量 `pytest tests/ -x -q` 绿
- [ ] spec §6 十钉逐条对表（每条指认所在测试名）
- [ ] 按仓库沉淀规则评估是否需要 issues/ 复盘（一次性修好则不立文）
