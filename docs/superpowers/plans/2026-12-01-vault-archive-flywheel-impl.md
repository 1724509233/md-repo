# 实施计划：vault 归档飞轮（纯传送带 v15）

法源 spec：`docs/superpowers/specs/2026-12-01-vault-archive-flywheel-design.md`（v15，D1-D20 全闭合）。分支 `feat/vault-archive-flywheel`。三卡；①② 并行（文件面互斥），③ 依赖 ①。

## 卡片

### 卡① server 内核 + API（主卡）✅ 完成（2041 全绿，2026-12-02）
- [ ] `server/services/archive.py`：planner 库（扫 src/归一化哈希/清单组装）+ applier（守卫→sha 重算→判定链→快照→register→写→MOC→摘要）+ **D15 全局单写者锁** + dst_roots pin 持久化 + 心跳表读写
- [ ] 归一化（D3′）：NFC + LF + 去 BOM + 去行尾空白；路径 NFC；剥离集 = archive frontmatter 块 + tags 机插行
- [ ] 判定链六态（§3.5 三哈希三角表）+ frontmatter 五字段冻结（§3.5）
- [ ] `server/routes/archive.py`：三端点（§3.3.1 出入参逐字实现）+ `X-Archive-Token` 常数时间比对（空=404）+ 配额分域（/apply ≤200、/plan ≤5000、小时字节 429）+ 项级回执
- [ ] 心跳表进 index.db（operational 态）；pin 表进 **ledger.db**（人的配置事实？否——pin 是 server 观察事实，operational，与心跳同库 index.db；实现时按此定）
- [ ] `server/api.py` ROUTE_MODULES 末位注册 + `tests/test_routes_order.py` EXPECTED 快照同 commit 更新
- [ ] 写序照 §3.4：`asyncio.to_thread` 离环；`snapshots.capture`→`ledger.register("archive", batch_id)`→tmp+`os.replace`→finalize/gc fail-open
- [ ] 测试：`tests/test_archive_core.py`（判定链全格矩阵/归一化/横幅往返/同 sha 零写/flatten 碰撞/路径守卫/dry-run 零副作用/MOC 查重）+ `tests/test_archive_api.py`（token/配额/项级回执不连坐/pin 拒绝/心跳落库/路由快照）
- 验收：`pytest tests/test_archive_core.py tests/test_archive_api.py tests/test_routes_order.py` 绿 + 全量套不回归

### 卡② client-archiver + CLI
- [ ] `client/archive.py`：读 manifest → 扫 src 组清单（本地哈希）→ /plan → /apply（仅非 uptodate）→ /heartbeat；**零 vault 读写**；httpx 超时自定值；apply 分批
- [ ] 挂 `client/main.py` 主循环：try/isolate（归档失败绝不影响 sync 轮）；独立 `interval_minutes` 节拍
- [ ] 配置节 `client.archive`（enabled/interval_minutes/api_token/repos）+ 启动期校验（manifest 存在/本机 name 唯一/interval 边界；非法 target 跳过不崩）
- [ ] `md-archive` CLI（pyproject console script）：`--target/--server/--offline/--dry-run/--stale/--all/--yes`；退出码 0/2/3；`--offline` 完整判定链照跑（豁免仅记账/快照/归因）
- [ ] 测试 `tests/test_client_archive.py`：try/isolate 行为钉/零 vault 写/无配置段零动作/repo 非法跳过/interval 节拍/uptodate 零上传/`--stale`=`/plan` 同源
- 禁区：**sync lane 文件零改动**（`client/sync.py` 逻辑不碰，main.py 只加挂载点）
- 验收：`pytest tests/test_client_archive.py` 绿 + 全量套不回归

### 卡③ manifest + 首批 reseed（依赖①，orchestrator 执行）
- [ ] 仓库根 `archive.manifest.yaml`（§3.6 实例：specs/plans/notes/reuse-flatten/AGENTS/GLOSSARY/manifest 自身，exclude preview）
- [ ] 起 server → `md-archive --all` 首批 reseed（存量 3 份旧正文横幅随覆盖清除）→ 核对：archive 行恰一条/快照/心跳/pin 落库
- [ ] 覆盖摘要与 `--stale` 表人工过目

## 并行纪律
- ①② 不得同时写：`server/api.py`、`pyproject.toml`（②独占）、`tests/test_routes_order.py`（①独占）、`client/main.py`（②独占）
- 契约 = spec §3.3.1 逐字；两卡各自跑自己的测试文件；orchestrator 合并后跑全量
