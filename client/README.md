# client — 轮询同步客户端

md-sync 的客户端：本地 Obsidian vault 的同步端。轮询服务端，每轮全量上报本地 Markdown 文件清单，按服务端比对结果执行 **pull / push / delete / 冲突隔离**，并把服务端回包里的 background-agent 通知落到本地日志。无 Web、无 agent，纯同步 + 通知落地；另承担 vault 归档飞轮的 client 侧——`client-archiver` 自动壳（daemon 线程）与 `md-archive` 手动 CLI，把仓库文档经 server API 幂等镜像进 vault。

入口：`python -m client.main`（缺省读机器级 `~/.config/md-repo/client.yaml`；旧 `config.yaml` 的 `client:` 节经解析器兜底兼容；启动后进入无限轮询循环）。

## 模块结构

| 文件 | 职责 |
|------|------|
| `main.py` | 入口：`load_client_config` → 建 `<vault>/.sync/` → `run_polling_loop`；捕获 `KeyboardInterrupt` 干净退出 |
| `config.py` | `ClientConfig` 数据类 + `resolve_config_path`/`load_client_config`：读机器级 `client.yaml`（扁平）或旧 `config.yaml` 的 `client:` 节（兼容支） |
| `sync.py` | 核心：`scan_local_files` / `sync_once` / `run_polling_loop`（含同步协议执行 + 日志设置） |
| `state.py` | 本地同步状态持久化：`load_state` / `save_state`（`<vault>/.sync/state.json`） |
| `archive.py` | client-archiver 自动壳：归档步挂 client 主循环的独立 daemon 线程，planner 本地组清单 + server `/plan`/`/apply` 权威分类，对本地 vault 零读写 |
| `archive_cli.py` | `md-archive` 手动壳 CLI：永远 API 客户端，`--offline` 灾备直写为唯一例外 |
| `__init__.py` | 空（包标记） |

## 公共 API

### config.py

```python
@dataclass
class ClientConfig:
    server_url: str      # 服务端 base URL（load 时 rstrip("/") 去尾斜杠）
    vault_dir: Path      # 本地 vault 绝对路径（相对路径相对 config 文件所在目录解析）
    device_name: str     # 设备名（冲突文件命名 {stem}.conflict-{device_name}{suffix} 用）
    poll_interval: int   # 轮询间隔秒（config 缺省 300）

def load_client_config(config_path: str) -> ClientConfig
```

### state.py

```python
def load_state(state_path: Path) -> dict
# 返回 {"last_sync": <iso>, "files": {relpath: sha256}}；文件缺失 / 坏 JSON / 非 dict → {}

def save_state(state_path: Path, state: dict) -> None
# 建父目录，JSON 写（ensure_ascii=False, indent=2）
```

### sync.py

```python
def scan_local_files(vault_dir: Path) -> dict[str, str]
# 遍历 vault_dir 下所有 *.md，排除 .sync/ 路径；返回 {相对路径(forward slash): sha256}

def sync_once(config: ClientConfig, state: dict) -> dict
# 一轮同步。返回更新后的 state dict。
# 服务端 409（另一设备持有 sync 锁）→ 原样返回 state，静默等下轮。
# 网络错误 → 抛给调用方（由 run_polling_loop 兜底）。

def run_polling_loop(config: ClientConfig) -> None
# 无限循环：load_state → sync_once → save_state → sleep(poll_interval)。
# 捕获除 KeyboardInterrupt 外的一切异常，记 warning 后继续下一轮 —— 永不因错误崩溃。
# 启动时 _setup_logging 把 root logger 接到 .sync/logs/sync.log（文件 + stdout）。
```

### archive.py

```python
# ── 配置装配与启动期校验 ──
def archive_settings(config, *, honor_enabled: bool = True) -> ArchiveSettings | None
# 从 archive 节装配（client.yaml 顶层；旧 client: 节兼容）：无段 / enabled=false（honor_enabled 时）/ interval 越界 [5,1440] → None
# （手动 CLI 壳传 honor_enabled=False 绕过 enabled 门控——门控独立，只关自动壳）

def validate_targets(settings: ArchiveSettings) -> list[Target]
# 启动期校验：manifest 存在且可解析、本机多仓库 name 唯一；非法 target 跳过 + 日志（不崩 client）

# ── manifest 与组清单（纯本地，零网络） ──
def load_manifest(repo_path: Path) -> dict | None
# 读仓库根 archive.manifest.yaml；缺失/畸形 → None（该 repo 跳过 + 日志）

def collect_items(repo_path: Path, manifest: dict) -> list[Item]
# 扫 mappings 各 src 组清单 [{src, dst, sha}]；exclude glob 过滤；flatten 碰撞 = ArchiveError 硬错误；非 UTF-8 文件跳过

def dst_roots(manifest: dict) -> list[str]
# manifest 提炼的去重子树根集（server 只收 dst_roots，不收 src）

def archive_sha(raw: bytes) -> str
# 幂等键：归一化 UTF-8 字节的 sha256 前 12 位（小写 hex）

def normalize_text(raw: bytes) -> str
# 归一化定义（D3′）：NFC + 行尾统一 LF + 去 BOM + 去行尾空白（路径字符串同样 NFC 归一）

def git_rev(repo_path: Path) -> str
# `git rev-parse HEAD`；失败/非 git/非法形 = "unknown"

def git_dirty(repo_path: Path) -> bool | None
# 脏树探测（CLI warn 用）；非 git 目录 = None

# ── 两步协议（/plan → /apply → /heartbeat） ──
def run_repo_cycle(http: httpx.Client, settings: ArchiveSettings, target: Target) -> dict
# 单仓库一轮：/plan（只传 hashes）→ /apply（仅 verdict≠uptodate 带全文，分批 ≤200）→ /heartbeat

def run_archive_cycle(settings: ArchiveSettings, targets: list[Target]) -> None
# 一轮全仓库；每仓库 try/isolate——单仓失败只日志，不传染他仓，更不触及 sync 轮

def run_archive_loop(settings: ArchiveSettings, *, sleep=time.sleep, max_cycles: int | None = None) -> None
# 独立 interval_minutes 节拍主循环（daemon 线程宿主）；任何异常吞掉降级为日志——归档永不拖垮 sync 轮

@dataclass
class ArchiveSettings: server_url / api_token / interval_minutes / repos
@dataclass
class Target: name / repo_path / manifest
@dataclass
class Item: src / dst / sha
class ArchiveError(Exception): 规划硬错误（flatten 碰撞等）——上报，不静默
```

## 关键设计 / 同步链路

一轮同步（`sync_once`）的协议流程：

```mermaid
sequenceDiagram
    participant C as client
    participant S as server
    C->>S: POST /api/sync {device_name, local_files, logs, last_sync}
    alt 409（另一设备持有 sync 锁）
        S-->>C: 409 — 静默跳过本轮，等下轮
    else 200
        S-->>C: {to_pull, to_push, to_delete, conflicts, notifications}
        C->>C: 落本地日志                    （每条 notification：alias/status/summary/report_path）
        C->>S: GET /api/docs/{path}        （每个 to_pull：下载服务端版本写本地）
        C->>S: POST /api/docs/{path}       （每个 to_push：multipart 上传本地版本）
        C->>S: GET /api/docs/{path}        （每个 conflict：取服务端版本另存，本地版本不动）
        C->>C: 删本地 stale copy            （每个 to_delete：服务端改名后残留的旧路径）
    end
    C->>C: save_state(.sync/state.json)    （循环级：409 分支也存一次 no-op state）
    C->>C: sleep(poll_interval)
```

**不变量：**

- **服务端权威比对在服务端**：服务端拿 `local_files`（客户端全量 hash 上报）对 `index.db` files 表（`get_all_files`）做 hash 比对，产出四种差异列表。客户端每轮**全量**上报 `local_files`，不依赖 `state.json` 做增量比对：`state.json` 持久化 `last_sync`（下轮上报的 rename 检测 + 通知窗口起点）+ 本地 `files` hash 快照（仅供本地留存，不参与比对）——每轮 fresh 扫描 `local_files` 全量上报，比对与增量决策全在服务端。协议出处见 `~/md-vault/projects/md-repo/specs/2026-09-27-md-sync-design.md`。
- **`last_sync` 双用途（服务端）**：① rename 检测窗口 —— 取 `last_sync` 之后的 `moved` 事件（`recent_moves`），把改名前残留的旧路径移入 `to_delete`，防止客户端把 stale 旧路径 push 回去重新建出来；② 通知回包窗口 —— `notifications` 表里 `read=0 AND ts > last_sync`（cap 50）。change_log 服务端侧见 `~/md-vault/projects/md-repo/specs/2026-10-01-file-change-log-design.md`。
- **409 静默**：服务端 `sync_lock` 同一时刻只放一台设备同步；拿不到锁返回 409，客户端本轮什么都不做、等下轮。sync 锁 stale 300s 自愈（崩溃的 sync 不卡死服务端）。
- **永不崩溃**：`run_polling_loop` 捕获所有非 `KeyboardInterrupt` 异常，记日志继续 —— 网络抖动、服务端临时不可用都不终止循环。

## 依赖方向

```
main.py        ──►  config.py    (load_client_config)
             ├──►  sync.py      (run_polling_loop)
             └──►  archive.py   (archive_settings / run_archive_loop，daemon 线程挂载)
sync.py        ──►  config.py    (ClientConfig)
             └──►  state.py     (load_state / save_state)
archive_cli.py ──►  archive.py   (复用 manifest / 判定链 / 两步协议)
             └──►  config.py    (load_client_config)
archive.py     ──►  仅 stdlib + httpx + yaml（零 vault 读写）
state.py / config.py  ──►  仅 stdlib（config.py 另 import yaml）
```

- **client 包零 server 依赖**：纯 HTTP 客户端，只通过 `httpx` 与服务端 `/api/sync`、`/api/docs/{path}`、`/api/archive/*` 交互，不 import `server` 任何模块。`archive.py` 同为纯 HTTP 客户端且对本地 vault 零读写（`--offline` 灾备直写路径住在 `archive_cli.py`）。
- 外部依赖：`httpx`（HTTP）、`yaml`（config / manifest 解析）。

## 注意事项

- **「删除不同步」是设计**（AGENTS.md 口径）：客户端删掉一个文件，只是下次 sync 不上报它；服务端保留该文件，下一轮它出现在 `to_pull`（服务端有、本地无）。**不要**"修复"成同步删除。
- **冲突文件命名** `{stem}.conflict-{device_name}{suffix}`（如 `notes/test.conflict-mac.md`）：服务端版本另存为冲突副本，**本地版本保持不动**。
- **`vault_dir` 相对路径相对 config 文件所在目录解析**，不是进程 cwd（服务端 `vault_dir` 相对 cwd 解析，见 `server/config/README`）；`~` 会展开，最终 `.resolve()` 成绝对路径。
- **无 auth、无 HTTPS**：LAN only by design。不要建议加认证，除非 spec 变更。
- **409 不是错误**：是"另一设备正持有 sync 锁"，静默跳过本轮即可（sync 锁 stale 300s 自愈），不要重试告警。
- **每轮全量上报 `local_files`**：不要试图用 `state.json` 做增量比对 —— 服务端权威比对在服务端，客户端只负责全量上报 + 按回包执行。
- **两处日志**：客户端本地写 `.sync/logs/sync.log`；服务端另把客户端上报的 `logs` 落到服务端 `<vault>/.sync/logs/{device_name}.log`（device_name 经 `[A-Za-z0-9._-]` 字符白名单净化后拼名）。
- **A5.2 单归档机纪律**：同一 target 仓库的 client-archiver 全网只许一台开（该仓库只列进一台机器的 `archive.repos`）；`enabled` 缺省 false 即显式声明面——纯副本机零配置零动作。
- **镜像语义——仓库绝对权威**：vault 只是归档副本；vault 侧手改会在下一个归档周期被判 tampered 并以仓库内容覆盖（≤1 周期）——悔药 = 覆盖前快照单槽（drifted/tampered 覆盖必拍）。
- **删除不传播**：仓库删文件，vault 副本原地不动（applier 永不删除 vault 文件）；清理归人，走常规删除面/回收站体系。

## 归档 CLI（md-archive）

vault 归档飞轮的手动壳：把 git 仓库里的 markdown 文档单向归档进知识库（vault）——仓库是唯一权威，vault 只是归档副本。planner 本地跑，写全走 server `/api/archive/*`（永远 API 客户端；`--offline` 灾备直写是唯一例外）。法源：`docs/superpowers/specs/2026-12-01-vault-archive-flywheel-design.md` §3.1/§3.2。

### 安装

`pip install -e .` 后即有 `md-archive` 控制台脚本（`pyproject.toml`：`md-archive = "client.archive_cli:cli_main"`）。

### 配置

两层：机器配置只指路，映射权威在仓库。

**机器配置**（`~/.config/md-repo/client.yaml` 顶层 `archive:` 节，可选；无 archive 段 = 归档关闭）：

```yaml
# ~/.config/md-repo/client.yaml（扁平，无 client: 外壳）
archive:
  enabled: false        # 仅控制自动壳（client-archiver）；手动 CLI 不受影响
  interval_minutes: 15  # 自动壳独立节拍，∈[5,1440]（越界 = 禁用 + 日志）
  api_token: ""         # 对应 server.archive.api_token；server URL 复用 server_url
  repos:
    - ~/AI/md-repo      # 列了 = 本机对该仓库启用；manifest 缺失则跳过 + 日志
```

**仓库根 `archive.manifest.yaml`**（映射与排除策略的唯一权威，随 checkout 走）：

```yaml
name: md-repo
mappings:
  - {src: docs/superpowers/specs, dst: 1-项目/md-repo/specs}
  - {src: docs/superpowers/reuse, dst: 1-项目/md-repo/reference, flatten: true}  # 展平碰撞 = 硬错误
exclude: ["**/*-preview.html"]
```

### 常用命令

| 命令 | 语义 |
|------|------|
| `md-archive`（裸跑） | 看状态：打印 /plan 分类表，零写入（任意目录可敲；cwd 自动选定仓库） |
| `init [PATH]` | 初始化新仓库：扫描/生成 manifest + 注册进 client.yaml（三方式，见下） |
| `--status` | 同裸跑（只读，零写入） |
| `--show` | 打印归档配置（仓库清单/归档映射/开关状态），零网络零写入 |
| `--all` | 执行归档：检查 → 按风险分级确认 → 写入；`--yes` 跳批次确认 |
| `--target NAME` | 只处理指定仓库（名字见 `--show`；缺省按 cwd 自动选定） |
| `--server URL` | 服务器地址（缺省取配置里的 `server_url`） |
| `--offline` | 灾备：服务器不参与，本地检查并直接写入 vault（见下） |
| `--dry-run` | 同裸跑观测（保留功能，已从帮助面隐藏） |
| `--verbose` | 表格 reason 列追加哈希对（outdated 行，排查用） |

分类表 verdict 词：`apply`=新文件将入库 · `outdated`=仓库已更新将覆盖 · `frontmatter_fill`=内容相同仅补归档戳 · `drifted`=来源不明的差异将覆盖 · `tampered`=vault 手改将被仓库内容覆盖。风险分级（确认提示同源）：新建 / 仓库更新覆盖（含补戳，vault 侧编辑零蒸发）/ 销毁性覆盖（tampered+drifted，vault 侧编辑蒸发）。`--stale` 是 `--status` 的旧名别名（与 `--dry-run` 一样 SUPPRESS 隐藏出帮助面，功能保留）。

### `md-archive init`（仓库初始化）

为**新仓库**初始化归档配置：扫描仓库 → 生成仓库根 `archive.manifest.yaml`（映射唯一权威）→ 把仓库注册进机器级 `client.yaml` 的 `archive.repos`。每仓库跑一次。

```bash
md-archive init [PATH]        # PATH 缺省 = cwd
md-archive init --name NAME   # 覆盖仓库名（用于 manifest name + dst 分区）
md-archive init --yes         # 跳过写入确认（菜单选方式仍需终端或管道喂入）
```

**三种方式**（菜单选择；非交互环境请管道喂入编号，如 `echo 3 | md-archive init`）：

| 方式 | 行为 | 适用 |
|------|------|------|
| 1 自动扫描 | 仅取顶层一层作候选，递归探测子目录有无 `.md`（跳过垃圾目录/符号链接），文档类名优先排序；每个合格顶层目录 = 一条映射 | 文档散落的仓库 |
| 2 常用目录 | 仅匹配顶层目录是否落在常用文档目录名封闭清单（docs/doc/wiki/guide/manual/手册/文档…），不探测内容 | 目录规范的仓库 |
| 3 骨架 | 生成 name + 一条示例映射（`docs → 1-项目/<name>/docs`），之后手填 | 想自己写 manifest |

**注册与写序**：先原子写 `client.yaml`（注册仓库，幂等——`expanduser().resolve()+normcase` 归一，复跑不重复添加），再写 manifest。注册成功而 manifest 写失败 → 该仓库被优雅跳过，复跑自愈。

**守卫前置**（任何字节写入前检查，任一不过 = 退出码 3 零写入）：PATH 是目录 / 目标无既存 `archive.manifest.yaml` / `client.yaml` 可解析 / `archive.repos` 节存在（缺失则打印可粘贴 YAML 引导）/ 名字不冲突 / 配置为扁平形态（旧 `client:` 外壳 → 提示先迁移）。

**Manifest**：`src`/`dst` 一律 posix 分隔符（随 checkout 跨机器）；`yaml.safe_dump` 发射（`2.0`/`on`/`yes` 等歧义标量自动加引号）；须过 `_manifest_error` 契约。`dst` 缺省落 `1-项目/<name>/<srcdir>` 分区（分区不同请手改）。

### 退出码

| 码 | 含义 |
|----|------|
| 0 | 无事/成功 |
| 2 | 参数用法错误（argparse 恒 2；裸词误用如 `md-archive status` 会给 did-you-mean 建议旗标） |
| 3 | 错误（config 错误 / 无可归档仓库 / 服务器不可达或 HTTP 错误 / 写入失败） |
| 10 | 有待处理未执行（裸跑/`--status`/`--dry-run` 有待办；或 `--all` 确认被拒） |

### 典型工作流

```bash
md-archive              # 看状态：分类表 + 待办数（退出码 10 = 有待办）
md-archive --all --yes  # 归档（跳批次确认）
md-archive              # 复跑确认：待归档 0（退出码 0）
```

### 排障

- **「工作区有未提交改动」**：脏树警告，信息性不阻断——归档按当前工作区内容照跑。
- **「dst 命名空间漂移」**（server 报 `pin_drift`）：server pin 的旧 dst 集与 manifest 新申报不符，信息性不拒写（照常分类）。有意的映射变更后 pin 不自动重钉：出路 = 删 server `index.db` 的 `archive_pins` 表对应行，下轮 `/plan` 自愈重钉（pin 是可重建观察态，与心跳同库）。
- **服务器不可达**：硬失败，退出码 3，报错带尝试 URL 与 `--offline` 灾备提示。

### --offline 灾备语义

完整判定链照跑（六态分类、守卫与在线等同——分歧态同样自动覆盖），但**无快照备份**：豁免仅限记账/快照/归因（watchdog 兜底记账、无 pre-image、不计新鲜度）。**销毁性覆盖（tampered/drifted）即使 `--yes` 也逐项目视确认**（y 才写，否则该项跳过）；在线有快照兜底，`--yes` 照常全豁免。兼作全新 vault 无 server 灾备（CLI 对 index.db 无依赖）。

## 使用示例

```bash
# 1. 服务端配置：从模板生成
cp config.example.yaml config.yaml

# 2. 客户端配置：机器级 client.yaml（扁平；模板 client.yaml.example）
mkdir -p ~/.config/md-repo
cp client.yaml.example ~/.config/md-repo/client.yaml
#    server_url: http://<server>:9888
#    vault_dir: /abs/path/my-vault   # 机器级须绝对路径
#    device_name: mac
#    poll_interval: 60            # 缺省 300

# 3. 启动轮询（缺省读机器级 client.yaml；Ctrl-C 干净退出）
python -m client.main

# 4. 归档 CLI：初始化仓库 → 看状态 → 归档 → 复跑确认（详见「归档 CLI（md-archive）」节）
md-archive init [PATH]    # 初始化新仓库：扫描/生成 manifest + 注册进 client.yaml
md-archive                # 裸跑 = 分类表，零写入（退出码 10 = 有待办）
md-archive --all --yes    # 按风险分级确认 → 写入；复跑裸跑直到退出码 0
```
