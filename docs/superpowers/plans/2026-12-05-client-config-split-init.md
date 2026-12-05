# client 配置机器级分家 + md-archive init 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 client 配置从源码仓库 `config.yaml` 分家到机器级 `~/.config/md-repo/client.yaml`（扁平化），并新增 `md-archive init` 真命令初始化新仓库归档配置（扫描/骨架 + 注册 + manifest）。

**Architecture:** 新解析器 `resolve_config_path` 给 `client.main` 与 `md-archive` 共用一条查找链（`-c` > 机器级 > cwd client.yaml > cwd config.yaml 旧形态 > 报错）；`load_client_config` 改读扁平顶层键（旧 `client:` 外壳走兼容支）。`md-archive init` 是真命令（裸词分发），扫描/生成 manifest、把仓库原子注册进 client.yaml 的 `archive.repos`（保注释、输出再验），再写 manifest。安装器 client 角色随修（模板 + 交互收集全键 + 注入 client.yaml），新机器一键部署到位。

**Tech Stack:** Python 3.11 · PyYAML · argparse · pytest；PowerShell（install.ps1）+ bash（install.sh）。

**Spec:** `docs/superpowers/specs/2026-12-05-client-config-split-init-design.md`（v4，含 D1–D14 + §6.1 安装器修正）

## Global Constraints

- 不引 platformdirs（`~/.config` 跨平台惯例，手写）。
- 不改归档语义（manifest 契约 / planner / applier / 判定链 / token 门全原样）。
- 不动 server 启动（`python -m server.main config.yaml` 原样；server 配置仍是 config.yaml）。
- src/dst 一律 `.as_posix()`；manifest 用 `yaml.safe_dump` 发射（歧义标量自动引号）；写 UTF-8。
- client.yaml 含 `api_token` → 一切写入走 tmp + `os.replace` 原子写，且 `os.replace` 前对完整文本再过一次 `yaml.safe_load`（输出再验），失败丢 tmp、原文件零改动。
- install.ps1 保持 UTF-8 BOM；client.yaml 创建走 `Copy-Item`（字节保留）或 Python（`encoding="utf-8"`），禁 `Set-Content`/`Out-File` 默认编码。
- 测试一律走缝（`_machine_config_dir` 可 patch + env `MD_REPO_CONFIG`/`MD_REPO_HOME`）；零真实 home 触碰。
- 退出码：0=成功 / 3=错误 / 2=argparse usage error。
- 提交到当前分支 `feat/client-server-split`（不切新分支）。
- Python 用 `D:\anaconda3\python.exe`（PATH 上 `python` 是坏 stub）；pytest 同理。

## Review Focus

spec §5 测试面已很密；下列是任务测试未直接钉住、最可能咬人的残余失效模式：

- **真实迁移对账**（§2）：一次性机器操作、无自动化测试；逐字段对账清单 + 验收命令是唯一保险（Task 5 执行时逐条核）。
- **install.sh 不可真机验证**（§7）：本机无 bash/WSL，Unix 路径（`mkdir -p ~/.config/md-repo`、`$HOME` 解析、`md-archive` 定位）全未验证；最低 `bash -n` 语法检查，真机验证列发布前置（Task 3 Step 9）。
- **Windows 路径归一**：`D:/` vs `D:\` vs `~/` vs 大小写——追加器幂等归一必须叠 `os.path.normcase`；Task 2 parametrize 钉，但真实迁移（Task 5）需复核 repos 两条路径归一后不重复。
- **flow-style repos 输出再验**：`repos: ['a','b']` 追加块式项 → 非法 YAML；Task 2 钉「exit 3 且原文件字节不变」。
- **dev 角色 config.yaml**（§6.1.C.6）：角色条件化不得弄坏 dev 收尾提示（`python -m server.main $ConfigPath`）；Task 3 需人工走查 ps1/sh 的 dev 分支。

---

### Task 1: 配置解析器 + loader 改造 + 接线 + 测试缝

**Files:**
- Modify: `client/config.py`（加 `_machine_config_dir`、`resolve_config_path`；改 `load_client_config`）
- Modify: `client/main.py:15`（接线解析器）
- Modify: `client/archive_cli.py:395-396`（`-c` 默认 → None）、`:438`（接线解析器）
- Modify: `tests/conftest.py`（autouse fixture：`MD_REPO_HOME` → tmp 子目录）
- Modify: `tests/test_config.py`（扩展：解析器 + 扁平 loader + D13；现有 `test_load_client_config:97` 旧形态经兼容支应仍绿）
- Modify: `tests/test_client_archive.py:796`（`-c` 帮助文本钉同步）

**Interfaces:**
- Consumes: 无（基础任务）。
- Produces:
  - `_machine_config_dir() -> Path`：默认 `Path.home()/".config"/"md-repo"`；env `MD_REPO_HOME` 非空则覆盖。
  - `resolve_config_path(explicit: str | None) -> Path`：五档链（见下）；env `MD_REPO_CONFIG` 仅次于 `explicit`。
  - `load_client_config(config_path: str | Path) -> ClientConfig`：签名放宽；读扁平顶层键；旧 `client:` mapping 兼容；机器级来源 + 相对 `vault_dir` → 报错（D13）。

- [ ] **Step 1: 写失败测试——解析器优先级链**（加到 `tests/test_config.py`）

```python
def test_resolve_explicit_wins(tmp_path, monkeypatch):
    # explicit 路径存在 → 直接返回，无视机器级/cwd
def test_resolve_md_repo_config_env(tmp_path, monkeypatch):
    # MD_REPO_CONFIG 直指文件 → 仅次于 explicit，压过机器级
def test_resolve_machine_level_default(tmp_path, monkeypatch):
    # MD_REPO_HOME→tmp子目录；放入 client.yaml → 命中机器级
def test_resolve_cwd_client_yaml_fallback(tmp_path, monkeypatch):
    # 机器级无、cwd 有 client.yaml → 命中 cwd
def test_resolve_cwd_config_yaml_legacy(tmp_path, monkeypatch, capsys):
    # 机器级/cwd client.yaml 皆无、cwd 有 config.yaml → 命中 + 打迁移提示
def test_resolve_all_miss_raises(tmp_path, monkeypatch):
    # 全 miss → 报错消息列出找过的全部路径
```

- [ ] **Step 2: 跑测试验证失败** — `D:\anaconda3\python.exe -m pytest tests/test_config.py -k resolve -v` → FAIL（函数未定义）

- [ ] **Step 3: 实现 `_machine_config_dir` + `resolve_config_path`**（`client/config.py`）
  - `_machine_config_dir()`：`Path(os.environ.get("MD_REPO_HOME") or (Path.home()/".config"/"md-repo"))`。
  - `resolve_config_path(explicit)` 顺序：① `explicit` 非空 → 用（`Path(explicit)`，不存在 → 报错）；② env `MD_REPO_CONFIG` 非空 → 用；③ `_machine_config_dir()/"client.yaml"` 存在 → 用；④ `Path.cwd()/"client.yaml"` 存在 → 用；⑤ `Path.cwd()/"config.yaml"` 存在 → 用 + 打一行「读到旧版 config.yaml，建议迁移到 ~/.config/md-repo/client.yaml」；⑥ 全 miss → 报错，消息列出③④⑤找过的全部路径。

- [ ] **Step 4: 写失败测试——loader 扁平 + 兼容 + D13**

```python
def test_load_client_config_flat(tmp_path):
    # 顶层扁平键（无 client: 外壳）→ 读对 server_url/vault_dir/device_name/poll_interval/archive
def test_load_client_config_legacy_client_section(tmp_path):
    # 顶层是 client: mapping → 从其内读（兼容支）
def test_load_client_config_machine_relative_vault_dir_raises(tmp_path, monkeypatch):
    # MD_REPO_HOME→tmp子目录；机器级 client.yaml 含相对 vault_dir → 报错（D13）
def test_load_client_config_no_client_surface_message(tmp_path):
    # 文件压根无 client 面（如服务端 config.yaml）→ 报错消息 = 「config.yaml 是服务端配置（无 client 节）；client 配置请放 ~/.config/md-repo/client.yaml」
```

- [ ] **Step 5: 实现 `load_client_config` 改造**（`client/config.py`）
  - 签名 `config_path: str | Path`；`path = Path(config_path)`；不存在 → `FileNotFoundError`（保留）。
  - `data = yaml.safe_load(...) or {}`；若 `isinstance(data.get("client"), dict)` → 从 `data["client"]` 读（兼容支）；否则读扁平顶层键。
  - 无 client 面（既无 `client:` 键、顶层也无 server_url/vault_dir 等）→ 报错区分形态（消息见 Step 4 钉）。
  - `vault_dir` 解析：判 `is_machine = path.parent == _machine_config_dir()`；`is_machine` 且 `vault_dir` 相对 → 报错（D13）；否则相对 → `path.parent / vault`（逻辑不变）。
  - `ClientConfig` 字段不变（`archive` 仍 `dict | None`）。

- [ ] **Step 6: 接线 `client/main.py` + `client/archive_cli.py`**
  - `main.py:15`：`config_path = argv[0] if argv else "config.yaml"` → `config_path = resolve_config_path(argv[0] if argv else None)`（import 跟上）。
  - `archive_cli.py:395`：`-c/--config` `default="config.yaml"` → `default=None`，help 文案改「缺省走解析器（机器级 ~/.config/md-repo/client.yaml 优先）」。
  - `archive_cli.py:438`：`load_client_config(args.config)` → `load_client_config(resolve_config_path(args.config))`。

- [ ] **Step 7: conftest.py 加 autouse fixture**（沿 `:50`/`:63` 先例）
  - `MD_REPO_HOME` → `tmp_path / "machine-home"`（**子目录**，避免与直接往 tmp_path 放 config 的测试撞 D13 判定）；全测试模块生效；钉「零真实 home 触碰」。

- [ ] **Step 8: 同步 `tests/test_client_archive.py:796` 钉**（`-c` 帮助文本不再硬含 "config.yaml"；按新 help 文案改钉）。

- [ ] **Step 9: 跑测试验证通过** — `D:\anaconda3\python.exe -m pytest tests/test_config.py tests/test_client_archive.py -v` → PASS（含现有 `test_load_client_config:97` 旧形态经兼容支仍绿）

- [ ] **Step 10: Commit**
```bash
git add client/config.py client/main.py client/archive_cli.py tests/conftest.py tests/test_config.py tests/test_client_archive.py
git commit -m "feat(client): 配置解析器 resolve_config_path + load_client_config 扁平化 + 机器级分家接线"
```

---

### Task 2: `md-archive init` 真命令

**Files:**
- Create: `client/archive_init.py`（扫描 / manifest 生成 / `register_repo` 追加器 / 原子写helper / 封闭常量）
- Modify: `client/archive_cli.py`（`--name` 参数、init 分发、`_run_init` 编排、`_EPILOG` init 行、`_show_config` 对齐）
- Test: `tests/test_archive_init.py`（新建）

**Interfaces:**
- Consumes: Task 1 的 `resolve_config_path`、`load_client_config`、`_machine_config_dir`；现有 `client/archive.py` 的 `_manifest_error(data) -> str | None`、`load_manifest(repo_path) -> dict | None`、`archive_settings(config, *, honor_enabled=True)`、`validate_targets(settings)`。
- Produces（`client/archive_init.py`）:
  - `JUNK_DIRS: frozenset[str]`、`COMMON_DOC_DIRS: frozenset[str]`（封闭常量，值见 spec §3.2）。
  - `scan_auto(repo: Path) -> list[dict]`（方式 1：顶层一层候选 + 子树递归探 `.md` 资格 + 跳垃圾/点开头/不跟符号链接 + docs 类名优先排序；每项 `{"src": str, "dst": str}`，posix）。
  - `scan_common(repo: Path) -> list[dict]`（方式 2：仅按 `COMMON_DOC_DIRS` 匹配顶层，存在哪些提议哪些，不探内容）。
  - `skeleton_manifest(name: str) -> dict`（方式 3：`name` + 一条示例映射 `docs → 1-项目/<name>/docs` + `exclude: []`）。
  - `build_manifest(name: str, mappings: list[dict]) -> dict`（`{name, mappings, exclude: []}`，src/dst 已 posix）。
  - `register_repo(config_path: Path, repo: Path) -> None`（追加器：幂等归一 / 保注释只增 / 空列表插首项 / 缺节报错引导 / 原子写 + 输出再验 / 旧外壳拒绝）。
  - `_atomic_write_yaml(path: Path, text: str) -> None`（tmp + `os.replace`，replace 前 `safe_load` 再验；供 `register_repo` 与 Task 3 注入器复用）。

- [ ] **Step 1: 写失败测试——init 分发边界**（`tests/test_archive_init.py`）

```python
def test_init_bare_word_real_executes(...):   # 裸词 init 触发真执行（非提示），退出码非 2
def test_init_two_path_tokens_usage2(...):    # `init foo bar`（extras[1:] ≥2）→ usage 2
def test_init_not_first_position_hint(...):   # `foo init`（init 不在首）→ 提示通道 exit 2，消息特判「init 是命令不是旗标，且必须紧跟 md-archive」
def test_init_dash_prefix_token_usage2(...): # `init --bogus`（extras[1] 以 - 开头）→ usage 2
def test_init_deprecated_flag_lenient(...):  # `--init`（.lstrip("-") 归一）→ 分发到 init
def test_name_without_init_usage2(...):      # `--name foo`（无 init）→ usage 2
def test_init_flag_whitelist(...):           # `init --show`/`--all`/`--offline`/`--target`/`--status`/`--stale`/`--dry-run`/`--verbose`/`--server` → usage 2；`-c`/`--name`/`--yes` 放行
```

- [ ] **Step 2: 跑测试验证失败** — `D:\anaconda3\python.exe -m pytest tests/test_archive_init.py -v` → FAIL

- [ ] **Step 3: 实现分发 + 白名单**（`client/archive_cli.py`）
  - 加 `parser.add_argument("--name", metavar="NAME", default=None, help=...)`。
  - `cli_main` 内：`is_init = bool(extras) and extras[0].lower().lstrip("-") == "init"`。
  - `if extras and not is_init:` → 原提示通道，但**对归一后 == `init` 的词特判消息**（r3-P2-e，不说「命令都用 --旗标形式」）；`return EXIT_USAGE`。
  - `if not is_init and args.name:` → usage 2（`--name` 单独用）。
  - `is_init` 时校验 `extras[1:]`：至多 1 个 token 作 PATH 且不以 `-` 开头，否则 usage 2（消息点明「init 至多接一个路径参数；路径含空格请加引号」）。
  - **旗标白名单（自维护）**：遍历 `parser._actions`，allowed dest = `{"config", "name", "yes", "help"}`；其余 dest 若 `getattr(args, dest)` 为真（被显式置位）→ usage 2。`--status`/`--stale` 共享 `dest="stale"` 自动覆盖。
  - `--yes` 告警（`:434`）条件加 `and not is_init`（init 的 `--yes` 是配套跳确认，合法；r3-P2-3）。
  - **init 执行落点**（§3.3 步骤 0）：在 `config = load_client_config(...)` 之后、`archive_settings` 门控与 target 选定之前 `if is_init: return _run_init(config, args, path_token)`。

- [ ] **Step 4: 写失败测试——扫描启发式**

```python
def test_scan_auto_top_level_candidates(...):     # 顶层目录子树含 .md → 入选；每条 src=顶层目录、dst=1-项目/<name>/<srcdir>
def test_scan_auto_junk_excluded(...):            # .git/node_modules/dist/... 不作候选、探测跳过
def test_scan_auto_dotfiles_skipped(...):         # 点开头条目一律跳过
def test_scan_auto_docs_priority(...):            # docs 类名优先排序
def test_scan_auto_nested_no_double_map(...):     # 嵌套 docs 不另成映射（杜绝双份入库，P1-6）
def test_scan_auto_no_symlink_follow(...):        # 不跟随符号链接（防环）
def test_scan_common_closed_list(...):            # 方式 2 仅匹配 COMMON_DOC_DIRS 顶层，不探内容
```

- [ ] **Step 5: 实现扫描**（`client/archive_init.py`）——`JUNK_DIRS`/`COMMON_DOC_DIRS` 封闭常量（值抄 spec §3.2:103-104）；`scan_auto` 只看顶层一层作候选、子树递归探 `.md`（`os.walk` followlinks=False、跳 JUNK_DIRS + 点开头）；docs 类名（COMMON_DOC_DIRS）优先排序；`scan_common` 仅顶层名匹配。

- [ ] **Step 6: 写失败测试——manifest 生成**

```python
@pytest.mark.parametrize("basename", ["2.0", "on", "yes", "3d"])
def test_build_manifest_ambiguous_scalar_quoted(basename, ...):  # safe_dump 发射 → 过 _manifest_error（name 仍是 str）
def test_build_manifest_posix_separators(...):   # src/dst 无反斜杠（.as_posix()）
def test_skeleton_manifest_shape(...):           # name + docs→1-项目/<name>/docs + exclude:[]
def test_generated_manifest_passes_manifest_error(...):  # build_manifest 产物过 client.archive._manifest_error
```

- [ ] **Step 7: 实现 `build_manifest`/`skeleton_manifest`**——`yaml.safe_dump` 发射（歧义标量自动引号）；src/dst `.as_posix()`；产物必过 `_manifest_error`。

- [ ] **Step 8: 写失败测试——`register_repo` 追加器**

```python
def test_register_idempotent_normcase(...):      # D:/x、D:\x、~/x、大小写异 → 归一为同一条，重复注册跳过
def test_register_preserves_comments(...):       # 追加不动其余行（保注释、只增）
def test_register_missing_section_raises(...):   # archive.repos 缺节 → 报错 + 打印可粘贴 YAML 块（含 api_token:"" / enabled:false）
def test_register_atomic_tmp_replace(...):       # 落盘走 tmp+os.replace
def test_register_safe_load_fail_aborts(...):    # 现有文件 safe_load 失败 → 中止不追加、原文件零改动
def test_register_flow_style_output_revalidate(...):  # repos: ['a','b'] flow-style → 追加块式项后 safe_load 失败 → exit 3 且原文件字节不变（r2-P1-2）
def test_register_empty_list_inserts_first(...): # repos: 存在但零项 → 插 repos: 行后作首项（P2-h）
def test_register_legacy_shell_rejected(...):    # 旧 client.archive.repos 两层嵌套 → 拒绝 + 提示先迁移（P2-6）
```

- [ ] **Step 9: 实现 `register_repo` + `_atomic_write_yaml`**（`client/archive_init.py`）
  - **新写追加器，不复用 `_inject_archive_config.py` 正则**（§3.5:135：那脚本要求 `archive:` 前置缩进，扁平文件零列 → 恒 False → 装坏）。针对**扁平 `archive.repos`**。
  - 幂等归一：`Path(...).expanduser().resolve()`，Windows 叠 `os.path.normcase`。
  - 保注释只增：在 `repos:` 列表尾追加 `- <目标绝对路径>`；空列表插 `repos:` 行后作首项；新项缩进取自 `repos:` 下最后一个已有项（空则 `repos:` 缩进 + 2）。
  - 原子写 + 输出再验：`_atomic_write_yaml` tmp + `os.replace`，replace 前对完整文本 `safe_load`，失败丢 tmp、raise（原文件零改动）。
  - 缺节 → 报错 + 打印可粘贴 YAML 块（P2-k 内容定死）；旧外壳 → 拒绝 + 迁移提示。

- [ ] **Step 10: 写失败测试——守卫 + 写序 + EOF + 旧形态**

```python
def test_init_name_collision_guard(...):         # 与已注册仓库 manifest name 撞 → exit 3 + 提示改名/--name（P2-8）
def test_init_existing_manifest_guard(...):      # <PATH>/archive.manifest.yaml 已存在 → 不覆盖、exit 3（任何方式）
def test_init_path_not_dir_exit3(...):           # PATH 非目录 → exit 3
def test_init_eof_aborts_no_write(...):          # 任何交互输入点（菜单/确认）遇 EOF（</dev/null、管道）→ 中止 exit 3，绝不写骨架+改全局（P2-4）
def test_init_menu_invalid_reask_max3(...):      # 非法菜单输入重问，上限 3 次后 exit 3
def test_init_yes_skips_confirm(...):            # --yes 跳过写入确认
def test_init_write_order_register_then_manifest(...):  # 注册成功 + manifest 失败 → repo 优雅跳过、重跑自愈（D11）
def test_init_legacy_form_exit3(...):            # -c config.yaml（旧外壳）跑 init → exit 3 + 迁移提示（P2-6）
def test_init_scan_empty_exit3(...):             # 方式 1/2 扫不到 → 打印「未检测到可归档目录」+ manifest 示例，exit 3（不写半截）
```

- [ ] **Step 11: 实现 `_run_init` 编排**（`client/archive_cli.py`——CLI 命令处理器，类比 `_show_config`；调用 `archive_init.py` 的纯逻辑 scan/build_manifest/register_repo，CLI I/O 与纯逻辑分离）
  - 守卫全部前置（动第一个字节前）：PATH 是目录 / manifest 不存在 / client.yaml 可解析 / `archive.repos` 节存在 / name 不撞 / 扁平形态。
  - 菜单选方式（1/2/3）→ 方式 3 直接骨架；方式 1/2 扫描 → 扫不到 exit 3 / 扫到打印预览（src→dst + dst 分区提示）→ `写入？[y/N]`（`--yes` 跳过）→ y: 注册（先·原子）+ 写 manifest（后）；N: 改写骨架 + 注册（不重跑）。
  - 任何交互输入点 EOF → 中止 exit 3（fail-safe：不写）。
  - 写序铁律：先 `register_repo`（原子）后写 manifest；报错明确报哪步成哪步没成。
  - manifest 写 `<PATH>/archive.manifest.yaml`（UTF-8）。

- [ ] **Step 12: 帮助面 + `_show_config` 对齐**（§8）
  - `_EPILOG`（`:66-74`）示例段加 `md-archive init [PATH]` 一行；`--help` prog 描述提一句 init。
  - `_show_config`（`:348`）`client.archive: <未配置>` 措辞对齐扁平 client.yaml 语义。

- [ ] **Step 13: 跑全部测试验证通过** — `D:\anaconda3\python.exe -m pytest tests/test_archive_init.py tests/test_client_archive.py tests/test_config.py -v` → PASS

- [ ] **Step 14: Commit**
```bash
git add client/archive_init.py client/archive_cli.py tests/test_archive_init.py
git commit -m "feat(client): md-archive init 真命令（扫描/manifest/注册追加器 + 守卫前置）"
```

---

### Task 3: 安装器 client 角色修正（§6.1）

**Files:**
- Modify: `config.example.yaml`（删 `client:` 节，只剩服务端）
- Create: `client.yaml.example`（扁平模板）
- Modify: `.gitignore`（增 `client.yaml` 精确匹配）
- Modify: `scripts/_inject_archive_config.py`（注入目标改 client.yaml + 定位逻辑）
- Modify: `scripts/install.ps1`（角色条件化 + 全键收集 + 硬校验 + 编码 + Python 路径 + 两步验证）
- Modify: `scripts/install.sh`（同 ps1）
- Test: `tests/test_inject_archive_config.py`（新建）+ `.gitignore` 钉

**Interfaces:**
- Consumes: Task 1 的 `_machine_config_dir`；Task 2 的 `_atomic_write_yaml` + `register_repo` 归一/原子/输出再验机制。
- Produces: `client.yaml.example` 模板；注入器 client.yaml 注入（输出协议 `INJECTED:`/`SKIP:`/`TOKEN:`/`ERROR:` 不变）；install.ps1/sh client 角色流程。

- [ ] **Step 1: 写失败测试——注入器**（`tests/test_inject_archive_config.py`）

```python
def test_inject_creates_archive_section(...):    # client.yaml 缺 archive: 节 → 创建（激活态）
def test_inject_api_token_scalar_skip(...):      # api_token 已存在 → SKIP（沿现注入器 :86-92 语义）；缺失 → 写入
def test_inject_repos_append(...):               # repos 追加（复用 Task 2 归一/原子/输出再验）
def test_inject_output_protocol_unchanged(...):  # INJECTED:/SKIP:/TOKEN:/ERROR: 协议不变
def test_inject_client_role_config_points_machine(...):  # role=client 时 --config 指机器级 client.yaml（_machine_config_dir）
```

- [ ] **Step 2: 跑测试验证失败** — `D:\anaconda3\python.exe -m pytest tests/test_inject_archive_config.py -v` → FAIL

- [ ] **Step 3: 改形 `_inject_archive_config.py`**（§6.1.B）
  - **复用 Task 2 写入机制**（`_atomic_write_yaml` 归一/原子/输出再验），**不是追加操作本身**；另写定位逻辑：① `archive:` 节缺失 → 创建；② `api_token` 标量写入（已存在跳过）；③ `repos` 追加（真正复用 Task 2 追加 + 归一）。
  - CLI 契约：输出协议不变；`--config` 对 role=client 改指机器级 client.yaml（路径取 `_machine_config_dir()`）。
  - role=server 路径不碰（仍找 `server:` 块）。

- [ ] **Step 4: `config.example.yaml` 删 `client:` 节 + 新增 `client.yaml.example`**（§6.1.A.1-2）
  - config.example.yaml 只剩 `server:`/`ai:`/`background_agents:`/`notifications:`/`privacy:`。
  - client.yaml.example：`server_url`/`vault_dir`/`device_name`/`poll_interval`/`archive`；**`vault_dir: ""  # 必填：本机 vault 绝对路径`**（绝对占位）；模板头注「机器级配置不接受相对路径（D13）」；**`archive:` 激活态**（非注释）。

- [ ] **Step 5: `.gitignore` 增 `client.yaml`**（§6.1.A.3，精确匹配、**非** `client*.yaml`——别忽略 `client.yaml.example`）。

- [ ] **Step 6: 写 `.gitignore` 钉测试** — `git check-ignore` 断言仓库内 `client.yaml` 被忽略、`client.yaml.example` 不被忽略（r3-P1-1）。

- [ ] **Step 7: `install.ps1` client 角色修正**（§6.1.C，保持 UTF-8 BOM）
  - **config.yaml 创建角色条件化**（C.6）：现共享段（`:96-103`）改 `server`/`dev` 生成、`client` 不生成；dev 收尾提示（`:166-167`）依赖 config.yaml 存在——勿误删。
  - **交互收集全键**（C.7）：除 Token/Repos，加 `server_url`/`vault_dir`（绝对）/`device_name`（默认 `$env:COMPUTERNAME`，可覆盖）/`poll_interval`（默认 300）。
  - **缺键警告改读 client.yaml + 硬校验**（C.8）：现警告块（`:119-124`）读 `$CONFIG` → 改读 client.yaml + 占位符未替换 → 响亮失败；活体验证前加「模板占位符残留」检查。
  - **编码**（C.9）：client.yaml 创建走 `Copy-Item`（字节保留，沿 `:99`）或 Python 注入器；禁 `Set-Content`/`Out-File` 默认编码。
  - **路径走 Python**（C.10）：`& $Py -c "from client.config import _machine_config_dir; print(_machine_config_dir())"` 取路径，别硬编码 `$HOME`。
  - **活体验证拆两步**（C.11）：① `md-archive --show`（零网络零 cwd）；② 某已注册仓库目录内裸 `md-archive`（验 token）——或补 `--target`。

- [ ] **Step 8: `install.sh` client 角色修正**（同 ps1 各条；`:84-91` 共享段角色条件化、`:104-106` 警告块、`:142-143` dev 提示）。

- [ ] **Step 9: `bash -n scripts/install.sh` 语法检查**（本机最低验收；真机验证列发布前置——§7）。

- [ ] **Step 10: 跑注入器测试验证通过** — `D:\anaconda3\python.exe -m pytest tests/test_inject_archive_config.py -v` → PASS；人工走查 ps1/sh 的 dev 分支（Review Focus）。

- [ ] **Step 11: Commit**
```bash
git add config.example.yaml client.yaml.example .gitignore scripts/_inject_archive_config.py scripts/install.ps1 scripts/install.sh tests/test_inject_archive_config.py
git commit -m "feat(installer): client 角色分家部署（client.yaml 模板 + 注入 + 角色条件化 + 两步验证）"
```

---

### Task 4: 文档面同步（§8）

**Files:**
- Modify: `AGENTS.md:56`（配置位置陈述）
- Modify: `README.md:106/148`
- Modify: `client/README.md:5/12/185-195/216/253-262`

> 无测试周期；这是一个「文档准确性」评审门。逐处核对失准陈述并改对，含 `init` 新命令文档。

- [ ] **Step 1: `AGENTS.md:56`** — 「both server and client read a single `config.yaml` with both `server:` and `client:` sections」→「server 读 config.yaml；client/CLI 读机器级 `~/.config/md-repo/client.yaml`（旧 config.yaml 经解析器兜底兼容）」。
- [ ] **Step 2: `README.md`**（:106/:148）配置位置/用法更新 + `init` 命令一行。
- [ ] **Step 3: `client/README.md`**（:5/:12/:185-195/:216/:253-262）配置位置/用法 + `md-archive init` 完整文档（三方式 + 注册 + manifest）。
- [ ] **Step 4: Commit**
```bash
git add AGENTS.md README.md client/README.md
git commit -m "docs: client 配置分家 + md-archive init 文档同步"
```

---

### Task 5: 一次性机器迁移（§2）

> ⚠️ **一次性机器操作，非代码、无测试**；涉真 token，敏感——由 Orchestrator 直接执行、用户在场见证。**前置：Task 1-3 已提交**（解析器/loader 须已认 client.yaml）。**本机别先跑安装器**（§6.1.D：会建占位 client.yaml 使本迁移被跳过）。

- [ ] **Step 1: 预检** — 确认 `~/.config/md-repo/client.yaml`（即 `C:\Users\17245\.config\md-repo\client.yaml`）**不存在**；若存在 → 停下查清（别覆盖）。
- [ ] **Step 2: 抽 `client:` 节** — 读 `D:\myProject\md-repo\config.yaml` 的 `client:` 节，扁平化（`server_url`/`vault_dir`/`device_name`/`poll_interval`/`archive`）。
- [ ] **Step 3: 写 client.yaml** — 建目录 `C:\Users\17245\.config\md-repo\` → 写 `client.yaml`（UTF-8）；**逐字段对账**（P2-10）：含且仅含原 `client:` 节的键——`server_url`/`vault_dir`/`device_name`/`poll_interval`/`archive{enabled/interval_minutes/api_token/repos}`；`repos` 须含 md-repo + Fairy 两条。
- [ ] **Step 4: 从 config.yaml 删 `client:` 节**（**仅在 Step 3 写成功之后**——顺序红线，避免「两边都没有」窗口）。
- [ ] **Step 5: 验收** — `md-archive --show` 打出两个 repo（md-repo、Fairy）及各自映射；`D:\anaconda3\python.exe -m client.main`（无参）能加载（机器级命中）。
- [ ] **Step 6:（可选）Fairy manifest 补** — 在 `D:/myProject/Fairy` 跑 `md-archive init` 补缺失 manifest（Fairy 已在 repos）。
```
