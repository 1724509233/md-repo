# spec：client 配置机器级分离 + md-archive init

- 日期：2026-12-05
- 状态：**草案 v4（r3 GO-with-fixes 已落实；§6.1 安装器修正完整；待用户终审）**
- 分支：`feat/client-server-split`
- 评审法源：oracle r1+r2+r3（session `ses_db9fe9450ffeTrw2DjSz2KqNKa`）。r1：GO-with-fixes（无 P0 / 6 P1 / 10 P2），全落实。r2：GO-with-fixes（接近 GO；2 新 P1 = extras 多词边界 + 原子写输出再验，已落实；11 P2 已落实；P2-d 安装器矛盾经用户拍板「一步到位」→ §6.1 安装器修正纳入本 spec）。r3：GO-with-fixes（r2 的 13 项全落实；§6.1 安装器修正为新内容，挑出 4 P1 + 7 P2——.gitignore token 回灌 / dev 角色被弄坏 / 四键没人填 / 追加器复用措辞不准——全落实）。
- 缘起：`md-archive init` 需求（新仓库归档配置初始化麻烦）牵出 config.yaml 躺在源码仓库——与「打包分发到新机器」的部署模型冲突。用户拍板：动 client/CLI 解析 + 安装器 client 角色（一步到位）；机器级位置 `~/.config/md-repo/`；client 配置独立成 `client.yaml`（扁平化）；config.yaml 删 `client:` 节彻底分家。
- 关联：`2026-12-01-vault-archive-flywheel-design.md`（§3.1 client.archive 配置、§3.6 manifest 契约）。**本 spec 不改归档语义**（manifest/planner/applier/判定链/token 门原样），只动 client 配置的载体与解析 + 新增 init 初始化壳 + 安装器 client 角色修正。

## 0. 目标与非目标

**目标**
- **G1** client 配置机器级分离：`~/.config/md-repo/client.yaml`（扁平化），与 server 的 `config.yaml` 分家。
- **G2** client/CLI 配置解析：`-c` 显式 > 机器级 > cwd `client.yaml` > cwd `config.yaml`（旧形态兜底）> 报错；`client.main` 与 `md-archive` 共用解析器。
- **G3** 一次性迁移：抽 `client:` 节 → 扁平化进 client.yaml；config.yaml 删 `client:` 节。
- **G4** `md-archive init`：新仓库归档配置初始化（三种生成方式 + 确认 + 注册），任意仓库目录可跑。
- **G5** 安装器 client 角色修正（一步到位，§6.1）：新机器一键安装 = 分家部署到位（创建机器级 client.yaml + 注入归档配置进 client.yaml），不再留已知坏路径。

**非目标**
- **不动 server 启动**（`python -m server.main config.yaml` 原样；server 配置仍是 config.yaml）。
- **不动 server 角色的注入与冒烟、不动依赖安装与 PATH 注册**；config.yaml 创建段的角色条件化（server/dev 生成、client 不生成）在范围内（§6.1.C.6）。
- **不做 init 确认内微调**（用户拍板：不微调；N 落骨架）。
- **不引 platformdirs**（`~/.config` 跨平台惯例，手写）。
- **不改归档语义**（manifest 契约、planner/applier、判定链、token 门全原样）。

## 1. client 配置分离

### 1.1 文件与位置
- **位置**：`~/.config/md-repo/client.yaml`。Windows = `C:\Users\<user>\.config\md-repo\client.yaml`（与既有 `.config\opencode\` 同惯例）；Unix/macOS = `~/.config/md-repo/client.yaml`。
- **结构（扁平化，无 `client:` 外壳）**：
  ```yaml
  server_url: http://192.168.3.237:9888
  vault_dir: D:/md-vault
  device_name: mac
  poll_interval: 300
  archive:
    enabled: false
    interval_minutes: 15
    api_token: "..."
    repos:
      - D:/myProject/md-repo
  ```
- **server 的 `config.yaml`**：删 `client:` 节；保留 `server:` / `ai:` / `background_agents:` / `notifications:` / `privacy:`。

### 1.2 解析顺序（client/CLI 共用）
解析器 `resolve_config_path(explicit: str | None) -> Path`（落 `client/config.py`）：
1. `explicit`（来自 `-c`/argv）——非空直接用（找不到 → 报错）。
2. `~/.config/md-repo/client.yaml`——机器级默认。
3. cwd 的 `client.yaml`——开发兜底（站在含 client.yaml 的目录）。
4. cwd 的 `config.yaml`——**旧形态兜底**（未迁移机器裸跑不炸；命中即打一行「读到旧版 config.yaml，建议迁移到 `~/.config/md-repo/client.yaml`」）。
5. 都没找到 → 报错，**列出找过的全部路径**。

> 选项 (a)（用户拍板）：第 4 档让 §1.3 的旧形态兼容支**承重**（裸跑/`-c config.yaml` 都能命中），未迁移机器过渡期不断。

**测试缝 + env 覆盖**（P1-2）：
- 机器级目录走可 patch 的 `_machine_config_dir() -> Path`（默认 `Path.home()/".config"/"md-repo"`）。
- env 覆盖（与 `MD_VAULT_MCP_WRITE_TOKEN` 同构）：`MD_REPO_CONFIG`（直指完整 config 文件路径，最高优先，仅次于 `-c`）> `MD_REPO_HOME`（指机器级目录，覆盖 `_machine_config_dir()`）。
- **测试一律走这条缝**（monkeypatch `_machine_config_dir` 或设 env）；§5 钉「测试零真实 home 触碰」——任何不带 `-c`/env 的 CLI 测试不得读真人配置里的真 token。

接线：
- `client/main.py`：`argv[0] if argv else "config.yaml"` → `resolve_config_path(argv[0] if argv else None)`。
- `archive_cli.py`：`-c/--config` 默认从 `"config.yaml"` 改为 `None`（交解析器）。

### 1.3 load_client_config 改动
- 签名放宽：`load_client_config(config_path: str | Path)`（解析器返回 `Path`）。
- 读 client.yaml **顶层键**（`server_url`/`vault_dir`/`device_name`/`poll_interval`/`archive`），不再 `data.get("client")`。
- **向后兼容（承重，非死支）**：若文件顶层是 `client:` mapping（旧 config.yaml 形态），从其内读——经 §1.2 第 4 档兜底或显式 `-c config.yaml` 均可达。
- **报错区分两种形态**（r2-P2-a）：解析器命中后 loader 发现无 client 面时，区分「有 `client:` 键但缺字段」vs「压根没有 client 面」（如已删 `client:` 节的服务端 config.yaml）。后者消息 = 「`config.yaml` 是服务端配置（无 client 节）；client 配置请放 `~/.config/md-repo/client.yaml`」，而非笼统「missing 'client' section」。
- `vault_dir` 相对路径解析（P2-5）：
  - 配置来源 = **cwd 文件**（client.yaml/config.yaml）→ 按 config 文件所在目录解析（逻辑不变）。
  - 配置来源 = **机器级 client.yaml** → 相对 `vault_dir` **直接报错**（`./vault` 会漂到 `~/.config/md-repo/vault`，错得安静；机器级配置必须用绝对路径）。迁移写的就是绝对路径（`D:/md-vault`），此支只挡误配。
- `ClientConfig` dataclass 字段不变（`archive` 仍 `dict | None`）。

## 2. 迁移（一次性机器操作，不入代码库）
- 从现有 `D:\myProject\md-repo\config.yaml` 抽 `client:` 节 → 扁平化 → 写 `~\.config\md-repo\client.yaml`。
- config.yaml 删 `client:` 节（彻底分家）。
- **顺序红线**：先建 client.yaml，再从 config.yaml 删 `client:` 节——避免「两边都没有」的窗口（§7）。
- **逐字段对账清单**（P2-10，防「抽漏字段」）：迁移后逐条核对 client.yaml 含且仅含原 `client:` 节的键——`server_url` / `vault_dir` / `device_name` / `poll_interval` / `archive`（及其 `enabled`/`interval_minutes`/`api_token`/`repos`）。`repos` 须含 md-repo + Fairy 两条。
- **迁移后验收命令**：`md-archive --show` 应打出两个 repo（md-repo、Fairy）及各自映射；`python -m client.main`（无参）应能加载（机器级命中）。
- ⚠️ 迁移后 `~/.config/md-repo/client.yaml` 为准；改 client 配置 = 改这份（源码仓库 config.yaml 不再有 client: 节）。
- 这步是一次性机器动作（助手/手动做），**不是代码库一部分**；代码库只提供认 client.yaml 的解析器 + loader。
- **与 §6.1 安装器的边界（每台机器二选一，r3-P2-c）**：已配置机器（如本机）走本节手动迁移；全新机器走 §6.1 安装器。**本机别先跑安装器**（它会用模板建出占位 client.yaml，使本节迁移被跳过）。

## 3. md-archive init

### 3.1 调用
- `md-archive init [PATH] [--name NAME] [--yes]`：`init` 为**真命令**（裸词分发、真执行，非旗标）；PATH = 待初始化仓库（缺省 = cwd）；`--name` 覆盖 manifest name（撞名时用，§3.4）；`--yes` 跳过确认。**纯本地、零网络**（服务器宕机也能跑）；完成提示推荐的 `--status`/`--all` 要联网，挨着说清（P2-i）。
- **分发机制**（P1-1 边界钉死）：`init` 走现有 `parse_known_args` 的 `extras` 裸词通道，但**显式接管**「extras 非空 = 打错」语义（现有代码 extras 非空即 exit 2，:420-429）——
  - `init` 必须 == `extras[0]`（按 `.lstrip("-")` 归一后匹配，故废弃的 `--init` 也分发到 init，宽容肌肉记忆，P2-f）；否则 → 走原提示通道 exit 2。
  - `extras[1:]`：**至多一个** token 作 PATH，且**不得以 `-` 开头**；≥2 个、或首 token 以 `-` 开头 → usage 2（消息点明「init 至多接一个路径参数；路径含空格请加引号」）。0 个 → PATH = cwd。PATH 合法性（是目录）由 §3.3 步骤 1 守卫查。
  - `init` **不进** `_BARE_WORD_HINTS`（其他裸词仍弹提示）；**但提示循环对 `init` 特判**（r3-P2-e）：裸词归一后 == `init` 却不在首位（`md-archive foo init`）时，提示不得说「命令都用 --旗标形式」（说反话），改说「`init` 是命令不是旗标，且必须紧跟 `md-archive`」。
- **旗标白名单**（P2-c，替代黑名单）：`init` 只接受 `-c/--config`、`--name`、`--yes`；**其余任何旗标**（`--show`/`--all`/`--offline`/`--target`/`--status`/`--stale`/`--dry-run`/`--verbose`/`--server`…）→ usage 2。白名单自维护（将来加旗标不漏）。`--status`/`--stale` 共享 `dest="stale"`，实现按 `args.stale` 判即覆盖两者。
- config 经解析器（§1.2）定位——**init 因此能从任意仓库跑**（机器级 client.yaml 恒找到），这正是「cd 进仓库跑 init」诉求的解法。

### 3.2 三种生成方式（菜单选）
| 方式 | 行为 |
|------|------|
| **1 自动扫描** | **只看顶层一层**目录作映射候选；某顶层目录**子树内**含 ≥1 个 `.md` 文件（递归探测，但不跟随符号链接、探测时跳过垃圾目录）即入选；docs 类名（见下封闭清单）优先排序；每个入选顶层目录 = 一条映射（src=该顶层目录，dst=`1-项目/<name>/<srcdir>`）。**嵌套目录不另成映射**（杜绝双份入库，P1-6）。 |
| **2 轻量扫描（常用路径）** | 仅按**封闭**常用文档目录名清单匹配**顶层**目录，存在哪些提议哪些；**不探测内容**，快而干净。 |
| **3 基础示例** | 不扫描；生成骨架（预填 `name` = 目录 basename + 一条示例映射 `docs → 1-项目/<name>/docs`），用户自己填。骨架头部注释点明「`1-项目/` 是本 vault 分区惯例，分区不同请手改 dst」（P2-9）。 |

**封闭常量清单**（可测，P1-6）：
- **垃圾目录**（一律不作映射候选、探测时跳过）：`.git` `node_modules` `dist` `build` `cache` `.venv` `venv` `__pycache__` `.pytest_cache` `vendor` `target` `site-packages` `coverage` `htmlcov` `.idea` `.vscode` `.sync` `.trash` `.obsidian` `.github` `.circleci`；**外加**：一律跳过点开头条目（`.foo`）；**不跟随符号链接**（防环）。
- **常用文档目录名**（方式 2 匹配 + 方式 1 优先排序）：`docs` `doc` `documentation` `wiki` `guide` `guides` `manual` `manuals` `手册` `文档` `说明`。

### 3.3 流程
0. **落点**（P1-3）：`init` 在 `load_client_config` 之后、**archive 门控（`archive_settings`）与 target 选定之前**分支——新机器（client.yaml 还没 archive 节）也能进 `init`。
1. **守卫全部前置**（动第一个字节之前一次性校验完，P1-3）：
   - PATH 是目录（否则 exit 3）。
   - `<PATH>/archive.manifest.yaml` **不存在**（已存在 → exit 3，§3.6）。
   - client.yaml 可解析（`yaml.safe_load` 成功；失败 → exit 3，绝不追加，§3.5）。
   - `archive.repos` 节存在（缺节 → exit 3 + 引导，§3.5）。
   - **name 不撞**（§3.4 撞名守卫）。
   - 配置形态 = 扁平 client.yaml（旧 `client:` 外壳 → exit 3 + 提示先迁移，P2-6）。
2. 菜单选方式（1/2/3）。
3. **方式 3**：生成骨架 → **注册（§3.5，先）→ 写 manifest（后）** → 提示「编辑 `<path>` 填映射」。（显式选了示例，不再多问）
4. **方式 1/2**：扫描出映射 →
   - 扫不到 → 打印「未检测到可归档目录」+ manifest 格式示例，exit 3（**不写半截无效 manifest**；想要骨架改用方式 3）。
   - 扫到 → 打印拟好的 manifest（name / 每条 src→dst / exclude，附 dst 分区提示：`1-项目/` 是本 vault 惯例、分区不同请手改，P2-j）→ `写入？[y/N]（N = 改生成基础骨架，仍会注册）`（`--yes` 跳过；P2-g：N 分支会写骨架 + 改全局 client.yaml，提示语须预告）：
     - **y** → 注册（先）+ 写 manifest（后）→ 完成提示 + 下一步（`--status` 预览 / `--all` 归档）。
     - **N** → **改写基础示例骨架 + 注册**（= 方式 3 产物，**不重跑**）→ 提示「已生成骨架，请自己填映射：`<path>`」。
5. **EOF / 非交互**（P2-4/r2-P2-e）：**任何交互输入点**（步骤 2 菜单选方式 + 步骤 4 写入确认；`< /dev/null`、管道、无 tty）遇 EOF → **中止 exit 3**，提示「非交互环境请加 `--yes` 显式确认」——**绝不因没人应答而写骨架 + 改全局 client.yaml**（fail-safe 方向：不写）。非法菜单输入 → 重问，上限 3 次后 exit 3。

### 3.4 映射与 manifest 生成
- `name` 缺省 = 目标目录 basename；`--name` 可覆盖。
- **撞名前置守卫**（P2-8）：写盘前读 client.yaml `archive.repos` 里各仓库的 manifest `name` 集合；新 name 撞名 → exit 3 + 提示改名（或 `--name`）。理由：重名会让 `validate_targets` **双双拒绝**（本机），跨机重名触发 server `ensure_pin` 的 `PinConflict` → `/plan` 409。
- `dst` 惯例 = `1-项目/<name>/<srcdir>`（沿 vault 项目分区惯例；骨架注释点明分区不同请手改，P2-9）。
- `exclude` 缺省空。
- **分隔符**（P1-5a）：src/dst 一律 `.as_posix()`——manifest 随 checkout 跨机消费（Win 写、mac 读），Windows 反斜杠在 mac 上 `repo_path / m.src` 会变成单个含反斜杠的文件名 → src 全 miss → 空归档却像成功。
- **标量引号**（P1-5b）：发射用 `yaml.safe_dump`（对歧义标量自动加引号）——basename 形如 `2.0`/`3d`/`on`/`yes`/`no` 时裸写会被 YAML 解析成 float/bool → `_manifest_error` 判 `not isinstance(name, str)` → 整个 manifest 被拒。
- 生成的 manifest 必须过 `_manifest_error` 校验（name 非空 / mappings 非空 / src-dst 字符串 / exclude 是 glob 列表）。
- manifest 写 UTF-8。

### 3.5 注册（client.yaml）
- **新写追加器，不复用 `_inject_archive_config.py` 的正则**（P1-4a）：那脚本 `_ARCHIVE_KEY = re.compile(r"^\s+archive:")` **要求前置缩进**（假设 `archive:` 嵌在 `client:` 下）；扁平 client.yaml 里 `archive:` 在零列 → `has_archive()` 恒 False → 会再插一个带缩进的 `archive:` 块 → YAML 炸。`find_block(lines,"client")` 在扁平文件上也返回 None。故新写一个针对**扁平 `archive.repos`** 的小追加器。
- **保注释、只增不改**：在 `archive.repos` 列表尾追加 `- <目标绝对路径>`，不动其余行。**空列表处理**（P2-h）：`repos:` 存在但零项时无「尾」可追——插在 `repos:` 行之后作为首项。
- **幂等归一**（P1-4b）：「已在 repos → 跳过」的比较用 `Path(...).expanduser().resolve()`，Windows 再叠 `os.path.normcase`（大小写不敏感）——`D:/myProject/md-repo` / `D:\myProject\md-repo` / `~/myProject/md-repo` 归一为同一条。理由：字面串比会把同一路径当多条 → `validate_targets` 对重名**全拒** → 归档静默死。
- **防御纵深**（P1-4b）：顺手在 `archive_settings` 对同路径去重（即便追加器漏归一，消费侧也不双载）。
- **原子写**（P1-4c）：client.yaml 是机器级全局配置、内含 `api_token`——落盘走 **tmp + `os.replace`**（与 applier 同款）；现有文件 `yaml.safe_load` 失败即中止、绝不追加。
- **输出再验**（r2-P1-2）：追加后的**完整文本**在 `os.replace` 之前必须再过一次 `yaml.safe_load`——解析失败 → 丢弃 tmp、exit 3、原文件零改动。防「原子地装上坏 YAML」：如 `repos:` 是 flow style（`repos: ['D:/a','D:/b']`）时追加块式项 `- D:/c` 会成非法 YAML，`os.replace` 会把整份 client.yaml（含 token/server_url/vault_dir）干净地装坏。缩进派生：新项缩进取自 `repos:` 下**最后一个已有项**（空列表则取 `repos:` 缩进 + 2）。
- **写序：先注册（原子）、后写 manifest**（P1-4）：注册成功而 manifest 写失败 → `load_manifest` 返回 None → 该 repo 优雅跳过 + 日志，无害，且重跑 `init` 可自愈（manifest 不存在 → 守卫过；注册幂等 → 跳过）；反过来（manifest 先写）则注册失败会留下「manifest 存在但没注册」的半态，且重跑被「manifest 已存在」守卫卡死。
- `archive.repos` 节不存在 → 报错 + 引导（建节是安装器/手动的活，init 只往现有清单追加）。**引导内容定死**（P2-k）：消息里打印可粘贴的 YAML 块（含 `api_token: ""` 占位与 `enabled: false`），别让用户猜建节长什么样。
- **旧形态拒绝**（P2-6）：若配置是旧 `client:` 外壳（repos 在 `client.archive.repos` 两层嵌套）→ 拒绝 + 提示先迁移（追加器只认扁平 `archive.repos`）。

### 3.6 守卫与退出码
- manifest 已存在 → **不覆盖**，提示「已存在，如需重建先删/改」，exit 3（任何方式）。
- 注册幂等；N→骨架 也照常注册（填完映射即生效）。
- **`--yes` 告警修正**（P2-3）：现 `archive_cli.py` 有「`--yes` 仅在 `--all`/`--offline` 写批次时生效」告警；`init --yes` 会吃到这条误导告警——条件须排除 `init`（`init` 的 `--yes` 是配套的跳确认，合法）。
- 退出码：0 = 成功 / 3 = 错误（沿现有 CLI 约定；argparse usage error 恒 2）。

## 4. 已定决策

| # | 决策 | 状态 |
|---|------|------|
| D1 | 范围：client/CLI 解析 + 安装器 client 角色修正（一步到位）；server 启动不碰 | 已定（用户，D1 修订） |
| D2 | 机器级位置 `~/.config/md-repo/`（跨平台惯例，不引 platformdirs） | 已定（用户「.config 就行」） |
| D3 | client 配置文件 `client.yaml`，扁平化（无 `client:` 外壳） | **已定（用户二次确认 = client.yaml；未决标记清除）** |
| D4 | config.yaml 删 `client:` 节（彻底分家） | 已定（用户「删掉 client 节 ok」） |
| D5 | 解析顺序 `-c` > 机器级 client.yaml > cwd client.yaml > **cwd config.yaml（旧形态兜底）** > 报错 | 已定（用户拍板选项 a） |
| D6 | 迁移 = 一次性机器操作（抽 client: → client.yaml），不入代码库 | 已定 |
| D7 | init 三方式（自动扫描/轻量扫描/基础示例）；N 落骨架、不重跑、不微调 | 已定（用户） |
| D8 | init 注册目标 = client.yaml 的 `archive.repos`（新写追加器、保注释、幂等归一、原子写） | 已定 |
| D9 | 安装器 client 角色修正**本次完成**（一步到位）：创建机器级 client.yaml + 注入 client.yaml + config.example.yaml 删 client: 节 + 活体验证用 client.yaml | 已定（用户「一步到位」） |
| D10 | 方式 1 扫描 = 只看顶层一层作映射候选（子树递归探测 `.md` 资格），嵌套不另成映射；垃圾目录/常用名为封闭常量 | 已定（落实 P1-6） |
| D11 | init 写序 = 先注册（原子）后写 manifest；守卫全部前置 | 已定（落实 P1-3/P1-4） |
| D12 | 机器级目录走可 patch `_machine_config_dir()` + env 覆盖 `MD_REPO_CONFIG`/`MD_REPO_HOME`；测试零真实 home | 已定（落实 P1-2） |
| D13 | 机器级配置 + 相对 `vault_dir` → 报错（不静默漂移到 `~/.config`） | 已定（落实 P2-5） |
| D14 | `init` 为**真命令**（裸词分发、真执行），废弃旗标形态（`--init` 经 `.lstrip("-")` 归一宽容）；旗标**白名单** = 只接受 `-c`/`--name`/`--yes`，其余任何旗标 → usage 2 | 已定（用户） |

## 5. 测试
- **解析器**：`-c` 显式 / 机器级命中 / cwd client.yaml 兜底 / **cwd config.yaml 旧形态兜底（+ 迁移提示）** / 全 miss → 报错（列路径）/ env 覆盖（`MD_REPO_CONFIG`、`MD_REPO_HOME`）生效。
- **测试缝钉**（P1-2/r2-P2-b）：加一个 **autouse** fixture（沿 `tests/conftest.py:50/63` 先例）把 `MD_REPO_HOME` 指到 `tmp_path`，全测试模块生效——比逐测试 monkeypatch 强，且天然覆盖「将来新增的不带 `-c` 的测试」；钉「零真实 home 触碰」。
- **load_client_config**：扁平 client.yaml 读对；旧形态（`client:` 外壳）兼容（经兜底/`-c` 可达）；`vault_dir` 相对解析（cwd 来源）；**机器级来源 + 相对 vault_dir → 报错**（D13）。
- **init**：
  - **init 真命令分发**（P1-1 边界）：裸词 `init` 触发 init 逻辑（真执行，非提示）；PATH 位置参数解析（缺省 cwd）；**extras 边界**：`init foo bar`（≥2 token）→ usage 2、`foo init`（init 不在首）→ 提示通道 exit 2、`init --bogus`（`-` 开头）→ usage 2、`--init`（废弃旗标，`.lstrip("-")` 归一）→ 分发到 init；`--name` 单独用（无 init）→ usage error 2。
  - 扫描启发式：方式 1（顶层候选 + 子树 `.md` 探测 + 垃圾目录排除 + docs 优先）；方式 2（封闭常用名清单匹配顶层）。
  - **嵌套 docs 不产生双映射**钉（P1-6）。
  - **posix 分隔符 + 标量引号** parametrize 钉（P1-5）：basename `2.0`/`on`/`yes` 仍生成合法 manifest（过 `_manifest_error`）；src/dst 无反斜杠。
  - 骨架生成（方式 3）+ N→骨架 落（方式 1/2）。
  - 生成 manifest 过 `_manifest_error`。
  - **撞名前置守卫**（P2-8）：与已注册仓库 name 撞 → exit 3。
  - 注册：幂等归一（`D:/` vs `D:\` vs `~/` 同一条）/ 保注释 / `archive.repos` 缺节 → 报错 / **原子写**（tmp+replace）/ `yaml.safe_load` 失败 → 中止不追加 / **输出再验**：flow-style `repos:` → exit 3 且原文件字节不变（r2-P1-2）/ **空列表**：插 `repos:` 行后作首项（P2-h）。
  - **写序**：注册成功 + manifest 失败 → 优雅跳过（重跑自愈）。
  - 已存在 manifest 守卫（不覆盖）。
  - 确认/中止（`--yes` 跳过）；**EOF → 中止 exit 3**（P2-4，不写骨架）。
  - **旗标白名单**（P2-c）：`init` 只接受 `-c`/`--name`/`--yes`；`init` + 其余任何旗标（`--show`/`--all`/`--offline`/`--target`/`--status`/`--stale`/`--dry-run`/`--verbose`/`--server`）→ usage error 2。
  - **旧形态拒绝**（P2-6）：`-c config.yaml`（旧外壳）跑 `init` → exit 3 + 提示迁移。
- **接线**：client.main + archive_cli 走解析器；`load_client_config` 签名放宽（`str | Path`）。
- **安装器注入器**（§6.1）：`_inject_archive_config.py` 改注入 client.yaml，**复用 §3.5 写入机制**（归一/原子/输出再验）+ 另写定位逻辑（archive: 创建 / api_token 标量 / repos 追加，r3-P1-4）；install.ps1 保持 UTF-8 BOM。
- **`.gitignore` 钉**（r3-P1-1）：`git check-ignore` 断言仓库内 `client.yaml` 被忽略、`client.yaml.example` 不被忽略。

## 6. 留置与演进位
- ~~安装器注入目标改~~ / ~~新机器分发闭环~~：**本次 spec 完成**（一步到位，§6.1）——不再是留置位。
- **init 微调**：确认内编辑 name/dst——不做（用户拍板）。
- **platformdirs**：若将来要平台特定 config 目录（`%APPDATA%` 等）——暂不引。

### 6.1 安装器 client 角色修正（一步到位，r2-P2-d 用户拍板；r3 §6.1 专项已落实）
分家不再留「已知坏路径」——安装器 client 角色随本 spec 修正，新机器一键安装 = 分家部署到位。**关键：产出的 client.yaml 必须真能跑**（r3-P1-3：server_url/vault_dir/device_name/poll_interval 四键得有人填、模板别带相对路径撞 D13）。

**A. 模板与 gitignore**
1. **`config.example.yaml`**：删 `client:` 节（只剩服务端：`server:`/`ai:`/`background_agents:`/`notifications:`/`privacy:`）。已核实 server 角色不受影响（`_inject_archive_config.py --role server` 找 `server:` 块；tests 读 config.example.yaml 的三处均不钉 `client:` 节）。
2. **新增 `client.yaml.example`**：`server_url`/`vault_dir`/`device_name`/`poll_interval`/`archive`。**`vault_dir` 必须绝对路径占位**（`vault_dir: ""  # 必填：本机 vault 绝对路径`），模板头注明「机器级配置不接受相对路径（D13）」——沿用 `config.example.yaml:14` 的 `vault_dir: ./vault` 会让装出的 client.yaml 一加载就硬报错。**`archive:` 定死激活态**（非注释态），注入器无需取消注释。
3. **`.gitignore` 增 `client.yaml`**（精确匹配，**非** `client*.yaml`——别忽略 `client.yaml.example`）。§1.2 第 3 档鼓励 cwd 放 client.yaml（含真 token），不忽略则 `git add .` 把 token 回灌 git——打脸本次分家动机（r3-P1-1）。

**B. 注入器（`_inject_archive_config.py`）改形**
4. **「复用 §3.5 追加器」收窄**（r3-P1-4）：复用的是**写入机制**（路径归一比较、tmp+`os.replace` 原子写、`os.replace` 前 `safe_load` 输出再验），**不是追加操作本身**。注入器另写定位逻辑：① `archive:` 节缺失 → 创建；② `api_token` **标量写入**（已存在则跳过，沿现注入器 :86-92 SKIP 语义）；③ `repos` **追加**（此处才真正复用 §3.5 的追加 + 归一）。
5. **CLI 契约**（r3-P2-f）：输出协议不变（`INJECTED:`/`SKIP:`/`TOKEN:`/`ERROR:`，install.ps1:131-132/install.sh:97 解析）；仅 `--config` 对 client 角色改指机器级 client.yaml（路径取自 `_machine_config_dir()`，见 C.10）。

**C. install.ps1/install.sh client 角色**
6. **config.yaml 创建改角色条件化**（r3-P1-2）：现创建在角色分支前的共享段（install.ps1:96-103/install.sh:84-91），改为 **`server` 与 `dev` 生成、`client` 不生成**。dev 角色收尾提示（install.ps1:166-167/install.sh:142-143 `python -m server.main $ConfigPath`/`python -m client.main $ConfigPath`）依赖 config.yaml 存在——误删则 dev 工作流断。
7. **交互式收集全键**（r3-P1-3）：除现有 Token/Repos（install.ps1:125/127），**交互收集 `server_url` / `vault_dir`（绝对）/ `device_name`（默认 `$env:COMPUTERNAME`/`hostname`，可覆盖）/ `poll_interval`（默认 300）**。
8. **缺键警告块改读 client.yaml + 硬校验**（r3-P1-3）：现警告块（install.ps1:119-124/install.sh:104-106）读 `$CONFIG`（config.yaml），分家后改读 client.yaml，并**升级为硬校验**（占位符未替换 → 响亮失败，别留给活体验证去撞）；活体验证前加一道「模板占位符残留」检查。
9. **client.yaml 创建编码**（r3-P2-a）：必须走 `Copy-Item`（字节保留，沿 install.ps1:99）或交 Python 注入器（`encoding="utf-8"`）；**禁止 `Set-Content`/`Out-File` 默认编码**（PS 5.1 默认非 UTF-8，中文注释 mojibake）。
10. **机器级路径解析走 Python**（r3-P2-d）：install.ps1/sh 用 `& $Py -c "from client.config import _machine_config_dir; print(_machine_config_dir())"` 取路径（单一真相源，与加载侧 `Path.home()` 一致）；**别硬编码 `$HOME`**（HOME≠USERPROFILE 的机器——Git Bash/MSYS——会写到 A 读自 B）。
11. **活体验证拆两步**（r3-P2-g）：① `md-archive --show`（零网络、零 cwd 依赖，验配置形态）；② 在某已注册仓库目录内跑裸 `md-archive`（验 token/连通）——或给验证调用补 `--target`。裸跑按 cwd 自动选仓（archive_cli.py:468-481），`-Repos` 非 cwd 会误报失败。

**D. 与 §2 迁移的边界（每台机器二选一，r3-P2-c）**
- **已配置机器**（已有 config.yaml 的 `client:` 节，如本机）→ 走 **§2 手动迁移**（保住 server_url/vault_dir/device_name）。
- **全新机器** → 走 **§6.1 安装器**（模板 + 交互收集）。
- ⚠️ **本机别先跑安装器**：client.yaml 尚不存在，安装器会用模板建出占位 client.yaml，使 §2 迁移被跳过或撞车。

**E. 不再有已知坏路径**：新机器装完 → client.yaml 全键到位 → 活体验证过 → md-archive 直接可用。原「注入进死文件」「硬失败」两条路都被消除。

⚠️ 残余边界：不动 server 角色的注入与冒烟、不动依赖安装与 PATH 注册；config.yaml 创建段的角色条件化在范围内（见 C.6）。install.ps1 保持 UTF-8 BOM（PowerShell 5.1 GBK 坑，指脚本自身源文件）。install.sh 本机无法实跑 → 见 §7 风险表（发布前置）。

## 7. 风险与边界
- **迁移窗口**：config.yaml 删 `client:` 节后若 client.yaml 还没建，client/CLI 找不到配置（解析报错）。迁移必须**先建 client.yaml 再删节**（§2 顺序红线）。
- **双配置漂移**：迁移后源码仓库 config.yaml（server）与 `~/.config/md-repo/client.yaml`（client）是两份；server 配置改动不影响 client，反之亦然——这正是分家目标，但要知道「改 client 配置 = 改 client.yaml」。
- **cwd 兜底歧义**：cwd 与机器级都有 client.yaml 时，机器级优先（解析顺序）；开发要用本地那份得 `-c` 显式指。
- **旧形态兜底的过渡性**：§1.2 第 4 档（cwd config.yaml）是**过渡兜底**——迁移完成后机器级 client.yaml 恒命中，第 4 档不再触发；它只为未迁移机器裸跑不断 + 让 §1.3 兼容支承重。
- **init 写两处**：manifest（目标仓库）+ 注册（client.yaml）是两个写面。**写序 = 先注册（原子）后写 manifest**（D11）：注册成功 + manifest 失败 → repo 优雅跳过（`load_manifest` 返回 None）+ 日志，重跑自愈；报错须明确报哪步成了哪步没成。守卫全部前置（§3.3 步骤 1）杜绝半态。
- **全局配置写入风险**：client.yaml 含 `api_token`——追加器必须原子写（tmp+replace）+ `safe_load` 失败即中止（§3.5），绝不中途砸坏整份配置。
- **install.sh 本机不可实跑**（r3-P2-b）：无 bash/WSL，Unix 路径（`mkdir -p ~/.config/md-repo`、`$HOME` 解析、`md-archive` 脚本定位）完全未验证。最低验收 = `bash -n` 语法检查；**真机验证列为发布前置条件**（别埋在 §6.1 子章节）。

## 8. 文档面与测试钉改动清单（P2-7，实现时同步）
- `AGENTS.md:56`「both server and client read a single `config.yaml` with both `server:` and `client:` sections」——**直接变假**，须改为「server 读 config.yaml；client/CLI 读机器级 `~/.config/md-repo/client.yaml`（旧 config.yaml 经兜底兼容）」。
- `README.md:106/148`、`client/README.md:5/12/185-195/216/253-262`——配置位置/用法失准，须更新（含 `init` 新命令文档）。
- `_show_config`（`archive_cli.py:353`）打印的 `client.archive: <未配置>` 措辞——须对齐扁平 client.yaml 语义。
- **CLI 帮助面**（r2-P2-j）：`archive_cli.py` 的 `_EPILOG`（:66-74）示例段与 `--help` 加 `init` 一行；`prog` 描述也可提一句。
- `tests/test_client_archive.py:796` 钉了 `assert "config.yaml" in out`（`-c` 帮助文本）——改 `-c` 默认值与帮助语**会红**，须同步改钉。
- `load_client_config(config_path: str)` 签名 → `str | Path`（解析器返回 `Path`），调用方跟着放宽。
- **安装器面**（§6.1）：install.ps1/install.sh 用法说明同步 client 角色改动（创建 client.yaml + 注入 client.yaml + 活体验证用裸 `md-archive`）；config.example.yaml 删 `client:` 节；新增 `client.yaml.example` 模板。
- **`.gitignore`**（r3-P1-1）：增 `client.yaml`（精确匹配、别忽略 `client.yaml.example`）——§1.2 第 3 档鼓励 cwd 放 client.yaml（含 token），不忽略则 token 回灌 git。