# TTS tee 续传 + 熔断 + 状态归位 设计草稿

> 日期：2026-11-30 · 状态：**DRAFT 送审** · 母案：`2026-11-29-tts-tee-integration-design.md`（本案为其 §4/§7 修订与扩展）
> 交稿前提：用户已认可问题定性（run 粒度恢复体验差 / 无熔断 / 状态散件），本案给实现设计。

## 0. 三项联动改动（一个 lane）

1. **分段续传 + 有界补洞**（取代 §4「run 中途腿断=不续传」——旧条款按旧域模型 run=一条话 写的，run=任务 后不成立）
2. **每 session 连接熔断**（指数退避 / degraded 态 / 日志收声 / 半开不死），补「≤1/s 只是速率上限不是治理」的缺口
3. **状态归位**（连接域状态收进 ConnState 对象；段状态归 Segment；文件拆分设触发线不提前拆）

三者互锁：续传放大重连 churn → 必须有熔断；熔断状态需要归属 → 顺手完成归位。

## 1. ConnState：连接域状态单源

```python
class ConnState:          # 每 session 一个，_conns: dict[sid, ConnState] 单源
    ws, reader, dead      # 现状三件
    next_try: float       # 下次允许试探时刻（吸收 _next_try 表，废除）
    fails: int            # 连续失败计数（成功即清零）
    degraded: bool        # 日志收声旗标
```

**治理参数**（模块常量）：`BASE_RETRY=1.0`（契约上限，退避只会更稀，合法）· `BACKOFF_MAX=60.0` · `DEGRADE_AFTER=5`。

**行为**：
- 失败：`fails+=1`；`next_try = now + min(BASE_RETRY * 2^(fails-1), 60)`（曲线 1,2,4,8,16,32,60…）。
- `fails` 跨过 5 → `degraded=True`，打**一条** warning（`tts tee degraded, backing off to 60s probes`）。
- degraded 期间逐次失败降为 **debug**（治日志刷）。
- 成功：`fails=0, degraded=False`；若刚从 degraded 恢复 → 打一条 warning（`tts tee recovered after N attempts`）。
- **半开不死**：degraded 不永拒，退避曲线顶格 60s 即慢节奏半开——保住「tts 拉起自动复活、零人工开关」的既有优点。

## 2. 分段续传（核心）

### 2.1 原则

断链不再是「本 run 弃音到终态」，而是**等恢复、开新段、从断点续**；「已推过的文本永不重推」「no-backfill（跨 run 不吃旧 run 内容）」两条铁律原样保留，被修订的只有「不续传」一条。

### 2.2 段（segment）模型

- 每 run 的音频分为段：段 1 = 原 `run_id`（**首段无后缀**，常规路径 id 零变化）；断链恢复后段 n≥2 用 tee 自造 **`{run_id}~{n}`**（对 tts 就是一个同 session 新 run，协议今天即合法：dup_hello 只查同 run_id，hello 到达=抢占式建立，会话状态机 speaking→speaking 已有路径）。
- 段数上限 **5/run**（防 tts 反复 flapping 分段刷屏）；触顶 → 本 run 退回旧行为（静默到终态）+ 一条 warning；run 终了段计数随段对象作废。
- `~` 分隔符避开 `[A-Za-z0-9_-]` 惯例，`/health`、`/debug` 里一眼识别为续传段（可观测性备案）。

### 2.3 补洞 = 重订阅，不造新缓存

断点时刻的 token 都还在 RunHub ring buffer 里。恢复机制完全复用 RunHub 回放面，**零自造缓冲**：

1. 帧发送失败 → `conn.dead`，订阅腿**不退出**，继续消费帧但只数不推，记录 `last_sent_seq`（最近一次**成功发送**的帧 seq）。
2. 腿见后续任一帧到达（帧驱动，天然与「有话可说」同步；agent 静默期本就无声，不必抢）→ 经 `_conn_for` 尝试恢复（受 §1 退避闸门）。
3. 连接活 → 新段开始：`aclose()` 旧生成器 → `subscribe(sid, run_id=rid, cursor=last_sent_seq)` **重新订阅** → 先发 `hello{run_id: "{rid}~n"}` → 回放自动带出洞内 missed 帧（**恰好一次**，ring 语义保证）→ 转 live。
4. cursor 已被 trim（`resync{}`）→ 降级尽力补：经既有备案只读 seam 读 `runhub._runs[sid].buffer[-1]["seq"]` 取当前尾 seq，以 `cursor=尾` 重新订阅从「现在」续（run 已不在 `_runs` → 直接静默收腿）；洞留在声音里（视觉权威兜底）。
5. **run 在断链期间已终了**：重订阅回放会带出洞内帧直至终帧 → 中段补完、`run_end{msg_id}` 照发，**正常收尾**；若 run 已被 evict（超保留期）→ `resync{}` → 静默收腿。
6. 断链期间 run 终了且**连接始终未回**：什么都不发；tts 侧该段滞留 speaking——**可接受残留**（下一个 hello 抢占即清，抢占事务自带 interrupted 记账，听过的部分不丢）。备案。

### 2.4 帧词汇在段上的规则

| 帧 | 规则 |
|---|---|
| `hello` | 段 hello 先于该段一切 token（协议硬序不变）；voice 同 config 重发 |
| `token` | 补洞回放 + live，seq 恰好一次 |
| `msg_end` | 规则不变，`run_id` 换当前段 id；**合成计数器与 `last_msg_id` 是 run 级状态**，跨段延续（挂段对象，不随腿重建） |
| `run_end{msg_id?}` / `interrupt{msg_id?}` | 规则不变（真 id 纯度条款继承）；`last_msg_id` 取 run 级最新值，可来自前段 |
| `pong` / 反向帧 | 腿随连接重建；`interrupted`（旧段被抢占回推）照旧全帧透收 JSONL——**免费获得「断链瞬间听到哪」精确快照**，是本案的意外红利 |

### 2.5 生命周期收口

`stop()`（shutdown）照旧 cancel 一切腿与 reader；等待恢复中的腿同样受 `runhub._runs` 蒸发守卫管辖（sweep 按 run_id 匹配段腿）。

## 3. 状态归位汇总

```
TtsTee
├─ _conns: dict[sid, ConnState]      ← §1 单源
├─ 监视/认领/蒸发守卫                  ← 现状不动
└─ _attach(sid, rid, cursor)         ← 持有 Segment 态（本 run 局部对象）：
     seg_no / last_sent_seq / last_msg_id / synth_seq / narration_open
```

**文件拆分触发线**（备案制）：本文件 > 400 行，或出现第三类域状态时，把连接层拆 `ttstee_conn.py`（对指南「1 文件」足迹届时正式备案）。当前预估 ~380 行，不提前拆。

## 4. 测试钉（TDD；现 16 钉全保留，pin5 预期按新契约强制改写并标注）

17. 退避曲线钉：连败 fake connect → 断言 next_try 间隔 1,2,4,8…封顶 60。
18. 降级/恢复日志钉（caplog）：第 5 连败恰一条 degraded warning；期间失败仅 debug；成功恰一条 recovered。
19. 帧驱动续传钉：token 发送炸 → 新帧到达触发恢复 → 断言 段2 `hello{rid}~2` 先于后续 token，`~` 段 id 格式正确。
20. **补洞恰好一次钉**：断链期 buffer 累积 N 帧 → 恢复后收帧集 = 断点后全部帧，无双发无漏发。
21. trim 降级钉：cursor 被剪 → resync → 从「现在」续，不抛。
22. 段上限钉：第 6 次断链 → 本 run 静默到终态 + warning，无段 6。
23. 断链期 run 终了钉：恢复 → 补洞 → 终帧 → `run_end`（msg_id 为 run 级最后真 id，哪怕 done 在前段）。
24. 跨段 msg 状态钉：前段 synth_seq 计到 n3 → 后段合成 id 从 n4 续；`last_msg_id` 后段 done 更新后 run_end 用新值。
25. 结构单源钉：`_next_try` 表不存在；连接域状态全部可经 ConnState 到达（防散件回潮）。

全量 `pytest tests/ -q` 保持全绿（基线 1912）。

## 5. 契约同步义务（跨仓，用户在 tts 侧执行）

1. **对接文档 §7「不续传」条款改写**为「允许分段续传（`{run_id}~{n}` 段 id、帧驱动、补洞受 ring 深度限界）」——本案获批后由用户在 tts 侧落笔；改写前 md-repo 不合码。
2. tts 侧**零代码改动**预判（待审确认）：段 hello 走既有 hello 抢占路径；dup_hello 只查同 run_id；消息级 fuse 走 msg_end 正常路径。
3. tts 侧联调新增验收场景：段 2 hello 抢占旧段时回推旧段 `interrupted{reason:preempt}` —— tee 侧只透收，**不得**触发停跑（那是 `interrupted` 不是 `interrupt`，现有分发已天然区分，联调复核即可）。

## 6. 风险备案

- **补洞致音频落后文本**：由消息级 fuse 自动裁决（积压超软顶弃最老已完成旁白，最终总结永不弃）——两机制天然咬合，本案刻意不自设追赶策略。
- **`/debug` 段 id 困惑**：`~` 标记 + spec 备案可解释性。
- **退避 vs 契约 ≤1/s**：契约是速率**上限**，退避只降频，合法（§1 已注）。
- **抢占语义双段窗口**：断链期 tts 播旧段残留 + 新段开播之间的间隙，由 tts 抢占事务原子性兜底（其测试面内），我方验收清单覆盖即可。
