# spec：vault 归档飞轮（planner/applier 双半内核 + 单一 server 写面）

- 日期：2026-12-01
- 状态：**草案 v15（大瘦身轮：探针/哨兵/phase 3 门槛整层废除——召回质量归召回诊断，本 spec 只剩传送带；[v15] 标记）**
- 分支：`feat/vault-archive-flywheel`
- 评审法源：oracle r1-r5（session ses_dd0614575ffeqNLT2AJiT7lYHp；r5 GO-with-fixes 无 P0，P1×4/P2×8 全落 v12）；业界调研（librarian ses_dcf7bc48effe0FaVrjMeNLV646，五方向一手来源，v14 逐项裁决吸收）
- 变更史：v1 → r1 NO-GO → v2 → r2 → v3 → v4 镜像语义+ticker → r3（tampered）→ v5 → v6 多目标+A5 → v7 管道收敛 → r4（四洞）→ v8 → v9 client-archiver 独占 → v10 manifest 契约下放 → v11 两步协议+排名档 → r5 → v12 r5 吸收 → v13 dst_roots 收窄 → v14 调研吸收轮 → **v15 大瘦身（G2/G3/哨兵/门槛全废，纯传送带）**
- 缘起：AGENTS.md 瘦身复盘——终态「AGENTS 零路径索引，召回靠 GLOSSARY + vault 检索」是自递归进化前提；归档无闭环飞轮。
- 实测基线（2026-12-01）：vault `1-项目/md-repo/` 70 份 specs；仓库 `docs/superpowers/` 工作集；旧正文横幅仅 3 份带（2 份旧格式，v14 起随首轮 reseed 清除）；无归档 CLI/API。

## 0. 目标与非目标

**目标**
- G1 镜像传送带（唯一目标）：`docs/superpowers/` → vault 自动化幂等镜像，带溯源 frontmatter/tags/MOC；新鲜度 ≤1 周期；多 target 通用。

**非目标**
- **[v15] 召回体检层整体废除**：探针/law-keywords 词表/kw 标记/失忆哨兵/phase 3 门槛——全不做，**召回质量诊断归召回诊断**（用户拍板：「不做，没用，召回诊断会处理这个问题」）。原 G2/G3、§4/§5、/probe 端点、agent 工具壳、MCP 只读壳随之全删。
- 归档 skill（红线 4）；vault → 仓库反向同步；GLOSSARY 自动改写（[r1-D5][r2]）；per-agent `exclude_sources`（[r3]）；多机仲裁（A5.2 纪律）。
- [v7] CLI 直写 vault 废除（`--offline` 灾备除外，守卫不降级）。
- [v9] ticker 不做（退入 §7 演进位：co-located 零 HTTP 优化，疼痛再议）。
- **[v14] 退役自动化子系统废除**：删除不传播（A4′），vault 侧清理 = 用户手动；legacy/、/retire、退役候选发现、redirect 桩、FTS 归档排除、mass-overwrite 熔断、waive 豁免——全部不采（调研逐项裁决记录见 §2 D6/D18/D19）。
- **[v14] 编辑强制不做**：`archive_frozen` 是纯标志位，applier 写而不读，人/插件可无视。

## 1. 架构：双半内核 + 单一写面

| 半区 | 职责 | 居所 |
|---|---|---|
| **Planner** | 扫 repo、算哈希、读 vault 状态、跑判定链、出计划 | **位置自由**（宿主：client 轮询循环 / CLI 进程 / agent 进程内） |
| **Applier** | 路径守卫、sha 重算强制、判定链重算、快照、`ledger.register` 先记账、写、MOC、覆盖摘要、心跳记录 | **唯一家 = server 进程**，且**唯一写者**（D15 全局单写者锁） |

```
client-archiver（自动壳，repo 机常驻便车）─┐
CLI（手动壳，永远 API 客户端；--offline 灾备）┴→ HTTP /api/archive/* → [Applier @ server：单写者锁] → vault+ledger+索引
                                                     （token 门 + 配额）
```

- **归因单态（D4′）**：一切归档写经 applier 锁内 `register("archive", batch_id)` → 恰一条 `source="archive"`；前提 = 单写者锁（`_registry` per-path 单槽，`ledger.py:55` 覆盖赋值，无锁必漏 watchdog）。
- **教义（[r4-P1-5][r5-P2-3][v15]）**：唯一家是 applier（写面），不是分类器——分类 = **单一实现（planner 库）、多个执行点**（真名单：**offline planner / client 哈希组装 + server `/plan`**；CLI `--stale` 是 `/plan` 的人读投影，非独立执行点）。manifest 诚实性属通道信任：守卫是**事故闸门，非恶意闸门**。
- 裁决全在 server：判定链不在客户端复制，人在哪台机器看都是同一份分类。

### 三层记忆模型（不变）
执行真相（代码+测试）／工作记忆（仓库 docs/superpowers/）／长期记忆（vault 1-项目/md-repo/，FTS5+relatedness+entity index）。

### 承重公理
- **A1** 冷启动 agent 不搜未知之物：铁律句常驻 AGENTS，机制全文进 vault。（~~A2 召回可靠性先于路径删除~~——[v15] 随 phase 3 废除，召回质量归召回诊断）
- **A3** 归档是低危可逆写，走显式契约（frontmatter 溯源；覆盖前 pre-image；写面 token 门）。
- **A4′ 镜像语义（[v14] 强化定稿）**：**仓库绝对权威，vault = 纯镜像归档**。
  - **执行权全自动**：missing/outdated/补 frontmatter/**drifted/tampered（vault 侧手改）一律自动同步覆盖**——镜像子树 = 禁编辑区（改了 ≤1 周期蒸发；悔药 = 覆盖前快照单槽；要批注写自己的笔记 wikilink 过来）。
  - **删除不传播**：仓库删文件 → vault 副本原地不动，直到用户手动清理——与同步车道既有教义「Deletion is not synced」完全同构，一个哲学两处落地。僵尸副本风险由行为规范兜底（仓库文档不删），机器不养卫兵。
  - **人的决策面** = 手动清理 + 快照恢复，机器不再制造待裁积压。
  - 推论：git 侧回滚深度=git；vault 侧手改不在 git，唯一后悔药 = 覆盖前 pre-image 单槽。
- **A5 部署边界 [v9]**：
  - **A5.1 归档无同机要求**：自动归档 = repo 机上跑着 client 即可（client-archiver）；server 在哪无所谓。纯副本机（无 repos 配置）archive 步自动跳过，被动接收。
  - **A5.2 单归档机纪律**：**同一 target 的 client-archiver 全网只许在一台开**（正主 checkout 机）。双开 + 两台 repo 分叉（分支/未推送）= 交替覆盖 vault 内容 churn；applier 幂等 + 单写者锁保证不损坏，但灯会疯。enabled 默认 false 即显式声明面；仲裁列演进位。
  - ~~A5.3 体检层单租户~~——[v15] 随体检层废除。

## 2. 已定决策

| # | 决策 | 状态 |
|---|---|---|
| D1 | 内核 `server/services/archive.py`，planner/applier 两半；target 描述符 `{name, repo_path, mappings}`（[v10] 来源 = 仓库根 manifest + client 本地路径清单，D17）；严禁双实现 | 已定 |
| **D2′** | **[v14] 溯源 = 纯 frontmatter 形**（正文零注入，正则全面退役）：`archive_sha / archive_repo / archive_git / archive_date / archive_frozen` 五字段冻结；存量 3 份旧正文横幅随首轮 reseed 批清除 | 已定（v14） |
| **D3′** | 幂等键 = 正文哈希前 12 位；**归一化定义 = NFC + 行尾 LF + 去 BOM + 去行尾空白（路径同样 NFC）**；剥离集 = archive frontmatter 块 + tags 机插行（vault 正文 ≡ 仓库正文）；**无版本字段**——哈希定义换代 = 发布级操作 + 全库 reseed 批 runbook（§7） | 已定（v14） |
| D4′ | 单态归因（前提 = D15 锁）；`--offline` 产 watchdog 不计新鲜度 | 已定 |
| D5 | GLOSSARY 正主 = repo；镜像快照随 mappings 落馆（[v15] 「排除集」语义随探针废除） | 已定 |
| ~~D6~~ | ~~退役：legacy/ + ⚠️ + status: retired + /retire~~ | **废止（v14：删除不传播，A4′）** |
| D7 | preview HTML 不归档 | 已定 |
| **D8′** | **[v14] 全自动**：missing/outdated/补 frontmatter/drifted/tampered 一律自动执行（分歧态覆盖前必拍快照）；无人裁队列、无 `--force` | 已定（v14 用户拍板） |
| **D9‴** | [v9][v15] 壳拓扑：自动 = client-archiver 独占；手动 = CLI（永远 API 客户端，`--offline` 灾备）。agent 工具壳/MCP 只读壳随体检层废除。CLI 直写废除（`--offline` 除外） | 已定（v15 更新） |
| D10-D12 | 多目标 targets / 单归档机纪律（[v15] 体检单租户随层废除） | 已定（v6，D12 措辞按 A5.2 更新） |
| D13 | planner/applier 双半内核（planner 位置自由，applier 唯一家） | 已定 |
| D14″ | API 面（**[v15] 三端点：plan/apply/heartbeat**）+ `api_token`（空=404）+ 配额分域 + source 写死 + sha 强制 + 门控独立 | 已定（v15 更新） |
| D15 | applier 全局单写者锁（`register→写` 锁内；MOC RMW 同锁） | 已定（r4） |
| D16 | [v9] client-archiver：归档步挂 client 主循环（`client/archive.py`，try/isolate）；对本地 vault 副本零读写；sync lane 零改动；配置进 `client:` 节 | 已定（v9 用户拍板） |
| D17 | [v10] 归档契约下放仓库：manifest = 映射/排除唯一权威；[v13] server 只收 `dst_roots` 命名空间声明做不变量执法（pin/dst 互斥/漂移告警），恒仓库无关 | 已定（v13） |
| **D18** | **[v14] 分歧态自动覆盖 + `archive_frozen` 标志**（调研项②采纳改造版、③④⑤不采）：tampered/drifted 自动覆盖（快照+摘要），waive/豁免机制不采；redirect 桩、legacy/ FTS 排除、mass-overwrite 熔断均不采（爆炸半径被文件名碰撞率天然卡死 + 「本周期覆盖 N 处」摘要已是观测刹车） | 已定（v14 用户拍板） |
| **D19** | **[v14] 删除不传播**：仓库删除不触发任何 vault 动作；「只留 vault 一份」或「文档无用」= 用户手动维护；僵尸残留为已接受残余（R20） | 已定（v14 用户拍板） |
| **D20** | **[v15] 召回体检层整体废除**：探针/law-keywords/kw 标记/失忆哨兵/phase 3 门槛/agent 工具壳/MCP 只读壳全不做——召回质量归召回诊断（用户拍板）；本 spec 收敛为纯传送带 | 已定（v15 用户拍板） |

## 3. 组件详设

### 3.1 client-archiver（唯一自动壳）[v9]

- **宿主（[v15] 实现定形）**：`client/main.py` 起独立 daemon 线程跑 `run_archive_loop`（sync.py 零改动——`run_polling_loop` 是其内阻塞无限循环，线程挂载隔离更强：归档线程异常结构上不可能触及 sync 轮），**零触碰 sync lane**（baseline/C1 守卫/删除门不感知）。
- **零 vault 访问**：planner 只读 repo + `/plan` 拿权威分类（[v11] 两步协议）；写全走 `/apply` 落 server vault，经正常 to_pull 下发回副本（hash 相等自动静默，无回声问题）。**「client 与 server 同 vault 自同步」病态天然不存在**。
- 配置（`client:` 节，机器本地旋钮——**映射不在这里，在仓库 manifest**，§3.6/D17）：
  ```yaml
  client:
    archive:
      enabled: false          # 默认关（红线 6）；同一仓库只在一台的清单里出现（A5.2）
      interval_minutes: 15    # 独立节拍（与 poll_interval 解耦），∈[5,1440]
      api_token: ""           # [r5-P2-1] 对应 server.archive.api_token；server URL 复用既有 sync 配置
      repos:
        - ~/AI/md-repo        # 列了 = 本机对该仓库启用；manifest 缺失则跳过+日志
        - ~/AI/tts-server
  ```
  **client 启动期校验**：每 repo 的 `archive.manifest.yaml` 存在且可解析、本机多仓库 `name` 唯一、interval 边界——非法 target 跳过并日志（不崩 client）。**dst 跨仓库重叠的全局执法在 server**（§3.3/§3.6——client 启动期只有单机视野）。无 `archive:` 段 = 归档关闭（纯副本机零配置零动作）。
- **HTTP 超时预算（[r5-P2-2]）**：沿用 client 既有 httpx 每请求超时惯例，但**按归档载荷自定值**（不蹭 sync 的 60s）；apply 按 items 分批保证单请求远低于超时；**partial-apply 收敛叙事**：client 超时 ≠ 失败——server 继续写完当批，client 下轮 replan 自动收敛（幂等，已写项 verdict=uptodate）。
- 节拍：独立 `interval_minutes` 计时；每成功一轮上报心跳（§3.3 `/heartbeat`）。
- 通知（[v14] 简化）：**覆盖摘要 server 自记**——每周期「覆盖了 N 处 vault 侧改动/分歧」+ 快照指针，走既有通知通道，**信息性不催办**（无积压概念）；client 零通知职责。
- 版本偏差备案：旧版 client 无此模块 = 不归档，新鲜度灯红可见（R17）。

### 3.2 CLI（手动壳，永远 API 客户端）

```
md-archive [--target NAME] [--server URL] [--offline] [--dry-run] [--verbose] [--status] [--all] [--yes] [--show]
```
- planner 本地跑；写全 POST `--server`（默认 config 端口 localhost）；token 从 config 读。
- 观测入口收敛为两个：**裸跑** 与 `--status`（= `/plan` 分类表，人机同源的观测投影）；`--stale`/`--dry-run` 保留功能但退出帮助面（SUPPRESS 隐藏）。`--verbose` = reason 列追加哈希对（默认人话 reason 不带内部字段名/裸哈希）。`--all` = `/plan` → **分级确认**（新建 / 仓库更新覆盖 / **覆盖 vault 侧编辑**，离线追加「无快照备份！」）→ `/apply`。**[v15] 无 `--force`、无 `--retire`**——分歧态自动覆盖，没有需要人强推的状态。
- **[v15] 离线销毁闸门（用户拍板方案 A）**：`--offline` 遇 tampered/drifted 项，**即使带 `--yes` 也逐项目视确认**（y 才写，否则该项跳过批次继续）——离线无快照，销毁必须过目；在线有快照兜底，`--yes` 照常全豁免。
- 服务器不可达 = 硬失败 3（报错带尝试 URL + 提示 `--offline` 灾备）。
- **`--offline` 灾备（r4-P0-1，[v14] 同步化）**：**完整判定链照跑，守卫与在线等同（分歧态同样自动覆盖，但过上述逐项目视闸门）**；豁免仅限记账/快照/归因（产 watchdog、无 pre-image、不计新鲜度）。兼作全新 vault 无 server 灾备（正常引导 server-first：`main.py` 自举 DB → applier 就位 → CLI 可用；CLI 对 index.db 无依赖）。
- 退出码 **[v15] 0=无事/成功 / 3=错误 / 10=有待处理未执行**（2 恒归 argparse usage error，脚本消费者可区分）；脏树 warn；sha 滞后打印；`--target` cwd 归属自动选定（0 匹配/多匹配分开措辞并给 `--target` 指引）；`.DS_Store`/`Thumbs.db`/`desktop.ini` 硬编码静默排除。（[v15] `--laws`/`--probe` 随体检层废除）

### 3.3 API 面（挂 `server/routes/`，ROUTE_MODULES 末位 + EXPECTED 快照同 commit）

**两步协议（[v11]，/status 砍掉；[v12] dst_roots + git_rev；[v14] 全量自动路由）**：

```
client 每轮：
 1. 读 repo 根 archive.manifest.yaml
 2. 扫每个 src → 组清单 [{src, dst, sha(归一化后)}]                  （纯本地）
 3. POST /plan {target, git_rev, dst_roots:[子树根集], hashes:[{dst, sha}]}
    ← [{dst, verdict: apply|frontmatter_fill|drifted|tampered|uptodate, reason}]
 4. POST /apply {target, git_rev, items:[除 uptodate 外的 {dst, content, sha}], batch_id}
    ← 逐条回执（applier 锁内 sha 重算 + 判定链重验防 TOCTOU，不符 409）
 5. POST /heartbeat {target, batch_id, ok}
```

uptodate 文件**永不上传内容**（清单里只有 sha）；`--stale` = 打印 `/plan` 分类表（无独立端点）。

**[v12-r5-P1-1][v13] 目标命名空间声明与 server 侧 pin**：映射计算全在 client——**server 不收 src↔dst 映射，只收 `dst_roots`（manifest 提炼的去重子树根集）**，src 对 server 是死重。server **首见即 pin `target → dst_roots`**——两个功能由此有原料：① **dst 归属校验**（apply 的 dst 必须落进本 target pin 的子树集——堵死「repo A 的 client 因 manifest 手误写进 repo B 子树」）；② **跨机 dst 重叠执法**（两机器各配不同仓库 dst 撞车 = 拒——全局观察者只有 server）。**dst 集变更 = 映射漂移告警**（顺带治静默改道）。粗白名单（`1-项目/**`+机器区）保留作底线。**教义（[v13]）：server 恒仓库无关**——不知道任何仓库结构，只认命名空间声称；映射权威在仓库、映射计算在 client、命名空间不变量执法在 server。
**[v12-r5-P1-2] git_rev 供给**：frontmatter `archive_git` 字段由 `/plan`（分类记录）与 `/apply`（落档）顶层 `git_rev` 提供——**client 供给、通道信任元数据**（server 无 repo，git HEAD 只有 repo 机知道）；缺省落 `unknown`（离线/非 git 目录）。

| 端点 | 语义 |
|---|---|
| `POST /api/archive/plan` | `{target, git_rev, dst_roots, hashes:[{dst, sha}]}` → planner 库 server 侧**权威分类**（判定链在此跑，客户端不复制）→ 五态 verdict（hashes 谎报只影响报告，良性；dst_roots 谎报受 pin/漂移告警制约） |
| `POST /api/archive/apply` | `{target, git_rev, batch_id, items:[{dst,content,sha}]}`。**sha 服务端重算强等值，不等 = 该项 rejected_sha**（r4-P0-2 项级化，见 §3.3.1）；frontmatter 记计算值 + git_rev；dst ∈ pin 子树集；TOCTOU 重算用计算值 |
| `POST /api/archive/heartbeat` | `{target, batch_id, ok}` → per-target 最近成功时刻（新鲜度灯正源；**仅 ok=true 计数**，[r5-P2-4]） |

#### 3.3.1 出入参格式（[v15] 定稿）

**通用**：全部 `POST`，`Content-Type: application/json`；鉴权头 `X-Archive-Token: <token>`（常数时间比对；服务端 token 空 = 三端点一律 404）。所有 `dst` = vault 根起 POSIX 相对路径（NFC 归一、正斜杠）；`sha` = 小写 12hex；`git_rev` = `^[0-9a-f]{7,40}$` 或 `"unknown"`。请求级错误：401 token 不符 / 400 schema（pydantic）/ 409 pin 冲突（dst_roots 与他 target 撞）/ 429 配额。**破坏性判定一律项级回执，不因单项失败拒整批**。

```jsonc
// POST /api/archive/plan —— 请求
{
  "target": "md-repo",
  "git_rev": "3fa8c2d",
  "dst_roots": ["1-项目/md-repo/specs", "1-项目/md-repo/AGENTS-snapshot.md"],
  "hashes": [
    {"dst": "1-项目/md-repo/specs/2026-12-01-x.md", "sha": "3fa8c2d1e4a7"}
  ]
}
// 200 响应
{
  "target": "md-repo",
  "verdicts": [
    {"dst": "…/x.md", "verdict": "apply|frontmatter_fill|drifted|tampered|uptodate",
     "reason": "vault 正文 ≠ archive_sha", "vault_sha": "9b21f0a3c8d4"}   // vault_sha: 现状剥离哈希，无档则 null
  ],
  "counts": {"apply": 3, "frontmatter_fill": 1, "drifted": 0, "tampered": 2, "uptodate": 95},
  "pin_drift": false                       // true = dst_roots 与本 target pin 不符（已告警，本次照常分类）
}

// POST /api/archive/apply —— 请求（items = /plan 中 verdict ≠ uptodate 的全部）
{
  "target": "md-repo",
  "git_rev": "3fa8c2d",
  "batch_id": "20261201T0930-a1b2",        // client 生成，归因/对账键（ledger batch_id）
  "items": [
    {"dst": "…/x.md", "content": "<全文>", "sha": "3fa8c2d1e4a7"}
  ]
}
// 200 响应（逐项回执；applier 锁内处理，单项失败不影响他项）
{
  "batch_id": "20261201T0930-a1b2",
  "results": [
    {"dst": "…/x.md", "status": "written|skipped_uptodate|rejected_sha|rejected_pin|rejected_toctou|error",
     "detail": "", "snapshot": "pre-image 路径 | null"}                    // 覆盖型写入才有快照
  ],
  "overwritten_vault_edits": 2             // 本批 tampered/drifted 覆盖数（覆盖摘要计数）
}

// POST /api/archive/heartbeat —— 请求
{"target": "md-repo", "batch_id": "20261201T0930-a1b2", "ok": true}
// 200 响应
{"stored": true, "last_ok": "2026-12-01T09:30:12Z"}
```

**项级状态语义**：`rejected_sha` = 申报 sha ≠ 服务端重算（r4-P0-2，拒该项）；`rejected_pin` = dst ∉ 本 target pin 子树集或触粗白名单；`rejected_toctou` = 锁内判定链重算与申报分类不符（client 下轮 replan 自愈；items 可携可选 `verdict` 字段作比对对象，省略则仅按重算态处置）；`skipped_uptodate` = 锁内已 uptodate（重复投递幂等）。

- 鉴权：`server.archive.api_token` 常数时间比对；空 = 全 404。门控独立（r4-P1-3）：`enabled` 只在 client 侧；API 可用性只由 token 决定。
- 配额（**[v12-r5-P1-3] 分域**）：≤200 items 帽**只管 /apply items**；`/plan` hashes 单独大帽（5000）；小时字节配额 429；单请求墙钟 ≤ `_registry` TTL 10s 量级，超限分批（r4-P2-1）。
- **心跳存储与新鲜度灯（[r5-P2-4][v15] 定义收编）**：index.db（operational 态、可重建库放对了地方）；恢复演练丢表 → 灯红 ≤1 interval 自愈。**新鲜度灯 = 最近 ok=true 心跳 ≤ interval + 宽限（G1 的 ≤1 周期观测面）∧ `/plan` 四类（missing/outdated/drifted/tampered）恒空**；灯度量管道健康，不度量内容对 origin 的现势性（正主机不 pull 灯照样绿，`archive_git` 是可见性补丁，[r5-P2-8]）。
- 先例防火墙（r4-P2-7）：archive token 不得援引为其他面加鉴权先例。
- 路径白名单：pin 的 dst 子树集 ∧ 粗白名单（`1-项目/**` + 机器区，`safe_rel_path()` 同族守卫，系统目录恒拒）。

### 3.4 applier 承重句（唯一写面 + 唯一写者）

- **D15 全局单写者锁**：`register → 写` 锁内串行（跨 client-API/agent 工具/手动）；MOC RMW 同锁。D4′ 的兑现条件。
- **离环执行（r4-P1-4）**：批量同步 IO 一律 `asyncio.to_thread`（护 SSE/agent 流）。
- 写序：守卫 → **sha 重算强等值** → 判定链重算（TOCTOU，计算值，不符 409）→（覆盖时）`snapshots.capture` → `ledger.register("archive", batch_id)` → tmp+`os.replace`（同目录）→ `finalize`/`gc_after_capture`（fail-open 照 `_mcp_write`）。
- 补 frontmatter 豁免快照（钉死）；新建不拍；**drifted/tampered 覆盖必拍**（vault 手改的唯一悔药 = pre-image 单槽）。
- **applier 永不删除 vault 文件**（删除不传播，A4′；用户手动清理走常规删除面/回收站体系，不经归档管道）。

### 3.5 溯源 frontmatter 与判定链（[v14] 冻结格式）

```yaml
---
archive_sha: <12hex>        # 归一化正文哈希（幂等键）
archive_repo: <name>        # manifest.name
archive_git: <7+hash|unknown>
archive_date: YYYY-MM-DD
archive_frozen: true        # 纯标志位：镜像冻结语义提示，零强制（applier 写而不读）
---
```

- **正文零注入**：vault 正文 ≡ 仓库正文（剥离集 = archive frontmatter 块 + tags 机插行）。Obsidian 里溯源看 properties；检索 snippet 不带提示——**用户拍板接受的代价**（横幅正文形被否：「这句话很多余」）。
- **归一化定义（D3′）**：哈希前 `NFC(正文)` → 行尾统一 LF → 去 BOM → 去行尾空白；路径字符串同样 NFC（macOS NFD/Windows NFC 对齐）。
- 判定链（互斥完备按序；**分类保留为观测，路由全自动**）：missing →（无 archive frontmatter：哈希等→frontmatter_fill / 不等→drifted）→（有 frontmatter：**vault 正文 ≠ archive_sha → tampered**，先于 outdated）→ uptodate → outdated。除 uptodate 外全部进 /apply。
- **verdict 三哈希三角定义（[v15] 定稿）**——`repo_sha`（仓库现状，client 申报）/ `base_sha`（frontmatter `archive_sha`，上次归档基线）/ `vault_sha`（server 现场算现状）：

| verdict | 条件 | 语义 | 动作 |
|---|---|---|---|
| `missing` | dst 无文件 | 仓库有、馆里没有 | 新建+frontmatter，不拍快照 |
| `frontmatter_fill` | 无 frontmatter ∧ `vault_sha == repo_sha` | 内容一致，只是没盖归档戳 | 只注入 frontmatter，正文零改动、不拍快照 |
| `drifted` | 无 frontmatter ∧ `vault_sha ≠ repo_sha` | 内容不同但**无基线可归因**（手写撞名/远古旧拷贝不分） | 覆盖+拍快照 |
| `tampered` | 有 frontmatter ∧ `vault_sha ≠ base_sha` | **确凿 vault 侧手改**（盖戳后被改，唯一有铁证） | 覆盖+拍快照 |
| `outdated` | 有 frontmatter ∧ `vault_sha == base_sha ≠ repo_sha` | vault 无辜，**仓库变了** | 覆盖+拍快照 |
| `uptodate` | 有 frontmatter ∧ 三方一致 | 一致 | 无动作，内容不上传 |

  承重：`base_sha` 是区分 outdated（仓库动）与 tampered（vault 动）的唯一中介；drifted/tampered 动作同（v14）但分类分开观测（`overwritten_vault_edits` 口径与事后排查）。
- MOC 查重；frontmatter 插入/解析对称钉（YAML 解析，无正则）。
- 存量 3 份旧正文横幅文件：首轮 reseed 批随覆盖清除旧横幅行（旧横幅在 vault 正文 = 与仓库正文不等 → tampered 格 → 自动覆盖，天然消化）。

### 3.6 归档 manifest（[v10] 目标自描述契约）/ 打标 / 工具壳

**仓库根 `archive.manifest.yaml` = 映射与排除策略的唯一权威**（随 checkout 走，机器零重复；自递归：仓库自己声明自己怎么进长期记忆）：

```yaml
name: md-repo
mappings:
  - {src: docs/superpowers/specs, dst: 1-项目/md-repo/specs}
  - {src: docs/superpowers/plans, dst: 1-项目/md-repo/plans}
  - {src: docs/superpowers/notes, dst: 1-项目/md-repo/notes}
  - {src: docs/superpowers/reuse, dst: 1-项目/md-repo/reference, flatten: true}   # 展平碰撞 = 硬错误
  - {src: AGENTS.md,    dst: 1-项目/md-repo/AGENTS-snapshot.md}
  - {src: GLOSSARY.md,  dst: 1-项目/md-repo/GLOSSARY-snapshot.md}
  - {src: archive.manifest.yaml, dst: 1-项目/md-repo/archive-manifest.md}          # 映射谱系入馆
exclude: ["**/*-preview.html"]     # D7 类策略归仓库自declare
```

- **校验分工（[v13] 定稿）**：client 启动期管本机可见面（manifest 存在/解析/本机 name 唯一/interval）；planner 管映射计算/src 存在/flatten 碰撞（硬错误）；**server 管全局不变量**——首见 pin `target→dst_roots`（只收子树根集，不收 src）、跨机 dst 重叠 = 拒、dst 集变更 = 漂移告警、apply dst ∈ pin 集，外加粗白名单底线。原则：**映射权威在仓库、映射计算在 client、命名空间不变量执法在 server**。
- **name 三处同源**：frontmatter `archive_repo`、`/heartbeat` target、`--target` 自动选定，全部取 manifest.name。
- 打标：tags 机插行入剥离集；MOC 查重/同次更新/随 batch 归因。
- ~~agent 工具 / MCP 只读壳~~——[v15] 随体检层废除（读面 = CLI `--stale`；演进位见 §7）。

## 4. AGENTS 归档悖论（不变）

AGENTS/GLOSSARY 快照经归档管道直更不走提案；陈旧性机械化 sha 打印（[v15] 词表/探针/哨兵句随体检层废除）。

## 5. 测试与回归钉计划

- `test_archive_core.py`（多 target 参数化）：**frontmatter 往返**（五字段冻结/剥离 = frontmatter+tags/归一化 NFC+LF+BOM+行尾空白/路径 NFC）；判定链全格矩阵（v2 矛盾格、tampered 格）；同 sha 零写；reuse 展平碰撞硬错；路径守卫样本集；dry-run 零副作用；MOC 查重。
- 单态归因钉（单写者锁前提）：client-API/agent 工具两入口各恰一条 archive；不得产 watchdog/reconcile（`--offline` 除外钉 watchdog 恰一条）。**并发钉**：双入口同窗写同路径 → 单锁下 archive 行各恰一条零 watchdog。
- offline 守卫钉：**offline 对分歧态同样自动覆盖（与在线同构）**；offline 与在线判定链同源（导入同断言）。
- sha 强制钉：申报≠计算 → 400；frontmatter 落计算值；TOCTOU 计算值。
- API 钉：空 token 404；常数时间；配额 429；**项级回执钉（§3.3.1）**：单项 rejected_sha/rejected_pin/rejected_toctou 不拒整批、他项照常；`skipped_uptodate` 重复投递幂等；白名单拒绝集；路由位置+EXPECTED 同步钉；**heartbeat 落库钉**。
- **[v9] client-archiver 钉**：archive 步异常不影响 sync 轮（try/isolate 行为钉）；**零 vault 写静态/行为钉**；无 `archive:` 段 = 零动作；repo_path 非法 = 跳过不崩；interval 独立节拍钉。
- **[v13] manifest/pin 钉**：manifest 缺失/畸形 → 该 repo 跳过+日志；本机 name 冲突拒；flatten 碰撞硬错误；name 三处同源一致性钉；server 粗白名单拒绝集。**pin 钉**：/plan 携 dst_roots 首见即 pin（载荷无 src，server 仓库无关钉）；跨机 dst 重叠 = 拒；dst 集变更 → 漂移告警；apply dst ∉ pin 集 → 拒；manifest 自身入映射落馆。
- **git_rev 钉**：/apply 落 `archive_git` == 请求体 git_rev；缺省 → `unknown`；/plan 分类记录携 git_rev。
- **[v14] 镜像权威钉**：tampered/drifted → 自动覆盖 + 恰一条 live pre-image；applier 零删除；**删除不传播钉**（仓库删文件 → /plan 无该 dst、vault 副本零动作）；`archive_frozen` 随写落档且 applier 不消费。
- 快照钉：outdated/drifted/tampered 覆盖 → 恰一条 live pre-image；补 frontmatter 不拍；新建不拍。
- **两步协议钉**：uptodate 项 `/plan` 返回后 `/apply` 请求体不含其内容；`--stale` 与 `/plan` 同源；verdict 五态全覆盖回执；**配额分域钉**：/plan hashes 超 200 不 429（大帽 5000）、/apply items 超 200 → 429。
- 覆盖摘要计数钉；frontmatter 字段冻结钉；`--target` 自动选定钉。（[v15] 探针钉/哨兵钉/排名档钉/机械前提钉随体检层删除）

## 6. 风险与残余

- R1 漂移窗口 ≤1 周期；R3 source 命名空间（change_log vs recall_log；GC 不涉 delete 不变式；trigger.events 全武装）；R4 充装（周期批、首跑分批）；R8 并发（单写者锁+两段式）；R9 tampered 误报（归一化 NFC/LF/空白挡大部分；残余误报的后果已从「人裁积压」降为「自动覆盖+快照单槽可回」）。（[v15] R2 切词天花板/R6 哨兵出域/R16 毒化哨兵 随体检层删除——毒化场景已被自动覆盖吸收：≤1 周期刷回）
- R12 服务器可用性耦合：server 挂 = 在线归档全停；`--offline` 灾备守卫不降级。
- R13 token 门水位定性：启用开关+滥用控制非机密边界；不得援引为先例；Web 水位迁移 = 用户显式决策（红线 2）。
- R14 远程 planner 副本新鲜度：分类在 server 侧对活 vault 态执行（`/plan`），本地副本过期不影响判定。
- [v9] R17 client 版本偏差：旧版 client 无 archive 模块 = 不归档，新鲜度灯红可见（升级即愈）。
- [v9][v12] R18 双归档机：同 target 双 client-archiver + repo 分叉 = 交替覆盖 churn（不损坏：幂等+锁）。成本：① churn 的 archive 行全武装 → 给 change 触发型 bgagent perpetual 充装药（白烧 LLM 钱，主要代价）；② 灯疯+churn 费配额——A5.2 纪律，疼了再仲裁。
- **[v14] R19 镜像子树 = 禁编辑区**：vault 侧手改 ≤1 周期蒸发，悔药仅快照单槽（下一次同路径覆盖即顶掉）。用户拍板接受的语义；批注工作流 = 自己的笔记 wikilink 镜像。
- **[v14] R20 僵尸残留**：仓库删文档 → vault 副本原地留存继续被检索（删除不传播，D19）。由行为规范兜底（仓库文档不删）；真发生时手动清理。

## 7. 遗留演进位

- **ticker**（co-located 进程内直调零 HTTP 优化）——v9 裁掉，client-archiver 疼痛再立项。
- **召回体检层**（探针/词表/哨兵/agent 工具壳/MCP 只读壳）——[v15] 用户拍板废除，召回质量归召回诊断；若召回诊断实证覆盖不到「归档可达性」再议。
- **哈希定义/剥离规则换代 reseed runbook**（发布级操作：改归一化/剥离规则必带全库 reseed 批——无机器预留，流程兜底，D3′）。
- `search_docs` exclude 参数；DB-backed attribution（动机仅剩不存在的 MCP 写壳）；per-agent `exclude_sources`；多机归档仲裁；`--offline` 增强。
