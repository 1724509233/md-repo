# TTS tee 集成设计 — md-repo → tts-server v1（T1 进程内 tee，A 态出声）

> 日期：2026-11-29 · 状态：待实现 · 法源：`~/md-vault/1-项目/tts-server-demo/docs/md-repo-connector-guide.md`（下称**指南**，协议以其 `app/protocol.py` 585 测试实现为准）
> 用户拍板：出声形态 = **A 态**（tts-server 本机声卡自动播，md-repo 零播放器代码）。

## 0. 一页纸

md-repo 侧新增一个自包含 tee：订阅 RunHub 的每个新 run，把 agent 说出口的话（仅 `token` 帧）按指南帧词汇转发到本机 tts-server（`ws://127.0.0.1:6006/ws`）。tts-server 负责分句、合成、本地声卡出声、抢占/打断/队列保险丝——**全部在服务端，md-repo 不碰**。agent/runtime/runhub/DB 零改动；`routes/agent.py` 只在装配点加数行；删文件即无痕。

三条行为原则（指南 §1，约束 tee 一切行为）：
1. **龙头铁律**：只推 `token` 帧与 `msg_end` 边界帧（2026-11-30 增量）；reasoning/tool_call（其内容）/tool_result/round/token_usage/confirm_request/user_message/queue_update 永不推。
2. **听觉浏览、视觉权威**：音频可跳可丢可放弃，屏幕兜底；tee 任何故障不得影响 chat 主路径。
3. **后来者抢占 / 被抢即弃 / 队列封顶**：新 run hello 即抢占（服务端事务），tee 不补播。

## 1. 足迹清单（实现即此表，超出即越界）

| 文件 | 动作 | 说明 |
|---|---|---|
| `server/agent/ttstee.py` | 新增 | 全部逻辑：WS 客户端 + 帧映射 + 监视循环 + 降级/重连 + interrupted 落日志。目标 ~150 行内 |
| `server/config/tts.py` | 新增 | `load_tts(config_path) -> TtsTeeConfig`，照 `server/config/search.py` 的 fail-fast 模式（ValueError 前缀 `tts_tee.`） |
| `server/routes/agent.py` | +~6 行 | `runhub` 创建后（:276 附近）装配：enabled 时构造 tee 并挂 `app.add_event_handler("startup"/"shutdown")` |
| `server/routes/__init__.py` | +1 字段 | `WebContext.tts_tee: object \| None = None`（照 `bg_targets` 传递先例，main.py 装填） |
| `server/main.py` | +2 行 | 加载段 `load_tts(config_path)`；`create_app(...)` 实参传入 |
| `config.example.yaml` | +4 行 | `tts_tee:` 三键（见 §5） |
| `pyproject.toml` | +1 行 | 依赖 `websockets`（现 venv 无此库） |
| `tests/test_ttstee.py` | 新增 | 单测钉（§6） |

**对指南足迹的两处备案偏离**（指南写作时不知 md-repo 实际装配位）：
- ① 装配点：指南建议挂 `build_runtime()`（main.py）——但 `RunHub` 实例诞生于 `routes/agent.py:257` 并挂 `app.state.runhub`，`build_runtime` 拿不到它。故 spawn 挂 `routes/agent.py` register 内（startup/shutdown 事件处理器），与指南「config-gated spawn ~3 行」等义。
- ② 配置加载：指南假设 tee 自读 config——本仓约定是每段一个 `server/config/<段>.py` 加载器 + `create_app` 显式传参（`ai_config`/`bg_targets` 先例）。故 +`server/config/tts.py` 一文件。

## 2. 生命周期与状态机

**连接映射**：一个 md-repo session = 一条 WS = 一个 `session_id`（指南 §2 推荐映射；服务端按 (connection, session_id) 双键隔离）。WS 惰性建立（该 session 首个需出声的 run 到达时）。

**run 发现**（无 runhub 改动的监视位）：
- 单一监视任务，每 ~300ms 只读遍历 `runhub._runs`（进程内只读私有面，接受备案：读不写、不改 runhub 一行）。
- 仅认领 `run.state == "running"` 且 tee 从未 hello 过的 `run_id`。终态保留期内 / 已认领 / 非 running 的 run 一律无视——**这就是 no-backfill 的实现**：新 run = 新 buffer、seq 重头（runhub.py:141-143），此时 `subscribe(sid, run_id=..., cursor=0)` 的回放必只含 `run_status{true}` 一帧，天然无旧内容。
- 发现后为该 run spawn 订阅任务：先 `hello` 发送成功，**才**开始转发（hello 先于任何 token 是协议硬序，late_token 计入违例预算）。

**每帧义务**（映射表，指南 §4）：

| RunHub 帧 | tee 动作 |
|---|---|
| `run_status{running:true}` | 无动作（hello 已在订阅前发） |
| `token` | `{"type":"token","text":frame["text"]}`（载荷键 = `text`，runtime.py:327） |
| `tool_call`（消息开放态——本轮已转发过 token——首帧触发；同批后续不触发） | **`{"type":"msg_end","run_id":...,"msg_id":"{run_id}-n{seq}"}`**（旁白行关闭，2026-11-30 协议增量）。msg_id 为 tee **合成串**：tool_call 所随的中间 assistant 行**无真 message_id**（runtime 中间行不带 id，真 id 只在 done 落定），故由 tee 自造 `{run_id}-n{seq}`，seq 每 run 从 1 递增。帧内容本身仍不推（龙头铁律） |
| `done`（带 `message_id` 键） | **`{"type":"msg_end","run_id":...,"msg_id":<真 message_id>}`**（消息完成收行；每个 done 都发，含最终条——协议方「可发可不发」取「发」）。done 帧天然先于终态帧 → msg_end 恒发在 run_end 之前。无 `message_id` 键的 done 不发 |
| `reasoning`/`tool_result`/`round`/`token_usage`/`confirm_request`/`user_message`/`queue_update` | 过滤不推（龙头铁律） |
| `run_status{running:false, state:"finished"}` | `run_end{run_id, msg_id?}`（可选键 msg_id = 该 run 最后一次已知的真 message_id，来自 done 帧；从未有过则整个键省略——**合成 id 不得进 run_end**），订阅任务收工 |
| `run_status{running:false, state:"stopped"}` | `interrupt{run_id, msg_id?}`（用户点停；可选键 msg_id 读 `runhub._get_agent(sid).last_partial_message_id`——中断轮行身份戳，`_append_partial` 取消 unwind 期盖上，见终态帧时已就位；整段读取 fail-open：抛/缺/None → 省略键。静音预算见 §7 备案） |
| `run_status{running:false, state:"error"}`（前有 `error` 帧） | `run_end{run_id, msg_id?}`（残渣值得出完；指南 §4 允许裁量，本设计选 run_end；msg_id 规则同上） |

**msg_end 顺序铁律**：帧流内事件，顺序恒为 旁白 tokens → msg_end → 后续帧；done 的 msg_end 必须先于 run_end。降级路径（suppressed/conn.dead）下 msg_end 与 token 同规则受抑制。合成计数器/读戳异常一律 fail-open（跳过该帧 msg_id 或该 msg_end，绝不打断 token 转发）。

**反向帧（同一条 WS 收到）**：
- `interrupted{run_id,bytes_heard,char_pos,heard_text,msg_id?}` → JSONL 落 `.sync/logs/tts_interrupted.jsonl`（追加行含 ts/session_id/run_id/原帧字段；`char_pos` 坐标系=清洗后文本，续话用途留 ASR 时代，今天只存）。`msg_id` 为 tts 侧 echo 的 tee 出站帧身份（msg_end 的 msg_id），**全帧透收零代码**随行落盘。文档义务：**未完成任务的 id 不存在 → 该字段缺失 → tts 侧退 run_id + heard_text 前缀匹配**——这是 tts 侧语义，tee 只透收不合成不补全。写失败静默（logger.warning）。
- `interrupt{run_id}`（播放器 barge_in 转发）→ 调 `runhub.stop(session_id)`（网页点停的程序化等价，routes/agent.py:428 同函数）。
- `error{code,msg}` → logger.warning；除 `too_many_errors`（服务端随后断链）外不断链、不中断转发。

**保活**：服务端每 15s 发应用层 JSON 帧 `{"type":"ping"}` → tee 必须对每个回 `{"type":"pong"}`（应用层，非 WS 协议层 ping/pong）。漏两拍=服务端断链，按 §4 降级路径走。

## 3. 停止与抢占（md-repo 侧事实修正）

- **用户点停止** = `runhub.stop(sid)` → 取消 unwind → 终态帧 `state:"stopped"` → tee 发 `interrupt`。
- **md-repo 无「新问抢占」**：新问进同 run 队列（`queue_update`，同 run_id 延续）→ 同 run 继续推 token，**不重发 hello**。指南 §5 抢占分支在 md-repo 侧天然为空；真正的「新 run」只发生在终态之后，走 §2 新 hello，服务端自动抢占上位。
- 一切 stop/hello 组合服务端幂等兜底，tee 不发明额外时序。

## 4. 降级与重连（硬约束，指南 §7）

- tts-server 未启动/崩溃/断链：tee 静默降级——**chat 主路径零影响**（订阅任务不向 runhub 抛任何东西）；重连节流 **≤1 次/s**。
- **run 中途摄取腿断 = 不续传**：该 run 标记 suppressed，抑制（丢 token）直到见到它的终态帧；期间不重 hello、不补 token。下一 run 正常另起 hello。
- **已推过的文本永不重推**（跨重连、跨 run）。实现位：per-run 的 `hello_sent` 标志 + suppressed 集合即可，无需文本级去重（run 粒度天然成立）。
- **run 蒸发守卫**：订阅任务挂在已 `discard` 的 run 上可能永挂（DELETE 会话路径）。监视循环每轮核对手上 attached run：`run_id` 已不在 `runhub._runs` 对应槽 → cancel 该订阅任务 + 对该 WS 补发 `run_end{run_id}`（服务端清场事务幂等）。
- 违例预算（bad_frame/late_token 累计 3 → too_many_errors 断链）：正确实现恒零——**测试里出现即当 bug**。

## 5. 配置（默认关，boot-only）

```yaml
tts_tee:
  enabled: false
  url: "ws://127.0.0.1:6006/ws"
  voice: null            # null = tts 预置默认音色；填注册名（白名单 [a-z0-9_-]{1,32}）
```

- `load_tts` fail-fast：段非 mapping / url 非 ws(s):// 开头 / voice 非 null 且不合白名单 → `ValueError("tts_tee...")`（照 search.py 模式，供设置路由 422 定位）。
- **不进设置页热生效面**（v1 明确排除；改开关需重启）——演进位 §8。

## 6. 测试钉（`tests/test_ttstee.py`，TDD 先行；仓库风格：无 pytest-asyncio，`asyncio.run()` 包同步测试）

fake WS（send/recv 队列替身）+ fake runhub（真 RunHub + 假 `_get_agent` 产 Event 流，先例 tests/test_runhub.py），不连真服务端：

1. **映射表钉**：token→token 转发；reasoning/tool_call/tool_result/user_message/queue_update 一律不出 WS 帧；hello 帧含 session_id/run_id 且先于该 run 任何 token 帧。
2. **终态三态钉**：finished→run_end；stopped→interrupt；error→run_end（帧内 run_id 正确）。
3. **no-backfill 钉**：run 已有历史帧时 attach，WS 收到的 token 集 = attach 起 buffer 内容且以 hello 打头，无更早 run 内容。
4. **同 run 延续钉**：队列消息出队续跑（同 run_id）不产生第二个 hello。
5. **降级钉**：hello 发送失败 / 中途 send 抛错 → 该 run 抑制至终态，期间零帧出 WS；chat 主路径无异常（断言 run 正常 finished）。
6. **重连节流钉**：断链重连尝试频率 ≤1/s（假时钟计数）。
7. **反向帧钉**：收 interrupted → JSONL 落行（tmp_path）；收 interrupt → `runhub.stop` 被调且真停；收 error → 不断链不抛。
8. **ping/pong 钉**：收 `{"type":"ping"}` 回 `{"type":"pong"}`。
9. **蒸发守卫钉**：run 从 _runs 移除 → 订阅任务被 cancel 且补发 run_end。
10. **配置钉**：默认关（无段=关）；非法值 raise 前缀 `tts_tee.`；enabled=false 时装配点零任务零连接（回归：默认形态与现状逐比特同形）。
11. **voice 钉**：voice=null → hello 无 voice 键；voice 填名 → 透传。
12. **旁白 msg_end 钉**（2026-11-30 增量）：token×N → 同批 tool_call×2 → 恰 1 帧 msg_end（合成 id `{run_id}-n1`，位置在 tokens 后），后续 token 转发继续；同 run 第二条旁白 → `-n2`。
13. **done msg_end 钉**：done{message_id} → msg_end{msg_id=真 id} 且先于 run_end。
14. **run_end 带 id 钉**：done 后 finished → run_end 含 msg_id=真 id；无 done 的 run → run_end 无 msg_id 键。
15. **interrupt 带 id 钉**：取消 unwind 期盖 `last_partial_message_id` + stopped 终态 → interrupt 含该 id；属性缺失/None/读戳抛错 → 无键。
16. **interrupted echo 透收钉**：注入带 msg_id 的 interrupted 反向帧 → JSONL 行含 msg_id。

全量 `pytest tests/ -q` 必须保持全绿（现 1912 钉）。

## 7. 备案与已知非目标

- **部署顺序红线（2026-11-30 msg_end 协议增量）**：**tts-server 必须先升级到能收 `msg_end` 的版本**，再启用带 msg_end 的 md-repo tee——旧版 tts-server 对未知帧型记 `bad_frame`，累计三振 `too_many_errors` 断链（§4 违例预算机制反噬升级方）。回滚顺序同理：先关 tee（或回滚 md-repo）再回滚 tts-server。
- **停止→interrupt 帧延迟**：终态帧在 `_save_and_boundary` 的 persist await 之后（毫秒级）。指南端到端 ≤300ms 静音预算由 md-repo 停止主导——联调实测超预算时，启用指南预留的「stop 路由 +1 行广播」逃生舱（本设计默认不加）。
- **抢占后首音 0.3–1s**：MLX worker 协作式取消，预期行为，不按 <300ms 验收。
- 监视循环 300ms 扫描成本忽略级；`_runs` 只读访问是接受备案的进程内 seam，若未来 runhub 提供公开枚举面则切换。
- 明确不做（指南 §11）：不碰 RunHub/agent/runtime/DB；不加 SSE 端点；不实现 heard 上报；不管 skip 帧；不做打断续说；队列保险丝归服务端。

## 8. 演进位（不实现，只登记）

1. 设置页热生效（`enabled` 开关 + 代际重建，走 2026-11-22 热apply契约）。
2. B 态浏览器播放器（`--no-local` + WebAudio 调度 + ≤50ms 静音 + heard 上报）——仅当出现异机访问或「主机不出声」需求。
3. barge_in 真打断（浏览器 VAD）——上行帧词汇已预留。
4. ~~tts-server 生命周期托管（拉起/探活进监控页）~~ **已否决（2026-11-30 用户拍板）**：tts-server 是独立服务，md-repo 作为客户端不托管其生命周期——运维韧性（常驻/自拉起/端口有主）归 tts-server 自己侧。
5. `interrupted` 快照的回灌用法（ASR 时代的对话状态资产）。
6. 起链前 `/health` 能力位自检（guide 2026-11-30 更新新列 `model/presets/clones`，「可在起链前自检」——可选非义务；价值=音色/模型档位不匹配在 hello 前提前预警）。

## 9. 联调验收（用户手跑，指南 §10 八场景）

前置：`lsof -i :6006` 端口干净（旧 spike server 勿占）；tts-server 默认（A 态）启动（见 tts-server `app/RUNBOOK.md`）；md-repo `config.yaml` 置 `tts_tee.enabled: true` 重启。
八场景表见指南 §10（跟读零出声污染 / 停止静音 / 旧 run 闭嘴 / barge_in 手也停 / tts 挂了 chat 零影响 / 中途断链不复活 / 非法 voice 回落 / 整轮零违例帧）。旁路观察：`GET :6006/health`（`sink_mode` 应为 A 态值）、`/heard?session=`、`/debug/last-run`。
