# TTS tee 续传 + 熔断 + 状态归位 设计草稿

> 日期：2026-11-30 · 状态：**定稿（两轮 oracle 评审 + diff 核验通过，`ses_dd5bf0852ffeJI6ry2gc5Bc63j`）** · 母案：`2026-11-29-tts-tee-integration-design.md`（本案修订其 §4/§7）· 合码门：§5.1 tts 侧 §7 banner 改写先行

## 0. 三项联动改动（一个 lane）

1. **分段续传 + 有界补洞**（取代母案 §4「run 中途腿断=不续传」——旧条款按旧域模型 run=一条话 写的，run=任务 后不成立）
2. **每 session 连接熔断**（指数退避 / degraded 态 / 日志收声 / 半开不死）
3. **状态归位**（连接域状态收进 ConnState 对象；段状态归 attach 腿局部；文件拆分设触发线不提前拆）

## 1. ConnState：连接域状态单源

```python
class ConnState:          # 每 session 一个，_conns: dict[sid, ConnState] 单源（废 _next_try 表）
    ws, reader, dead      # 现状三件
    next_try: float       # 下次允许试探时刻
    fails: int            # 连续失败计数
    degraded: bool        # 日志收声旗标（= fails 的可推导别名，本职是日志沿）
```

**治理参数**：`BASE_RETRY=1.0`（契约是速率**上限**，退避只降频，合法）· `BACKOFF_MAX=60.0` · `DEGRADE_AFTER=5`。

- 失败：`fails+=1`；`next_try = now + min(BASE_RETRY * 2^(fails-1), 60)`（曲线 1,2,4,8,16,32,60…）。
- `fails` 跨过 5 → `degraded=True` 打**一条** warning（文案 `backing off (up to 60s)`——第 5 连败时曲线还在 16/32s 段，不写死 60s）。
- degraded 期间逐次失败降 debug；成功 `fails=0, degraded=False`，刚从 degraded 恢复打一条带 N 的 recovered warning。
- **半开不死**：不设独立态，退避顶格 60s 即慢节奏半开（YAGNI 确认：正确姿态）。
- **run 认领时清零该 session 退避链**（`fails/next_try/degraded` **三字段同清**，且不产 recovered 日志沿；run 边界=用户意图边界）：否则 tts 重启后新任务首帧可迟滞至 60s，相对旧行为（≤1s 重试）是体验倒退。半开顶格只惩罚「同一场静默里连续炸」；段上限负责 flapping 防线。

## 2. 分段续传（核心）

### 2.1 原则

断链不再是「本 run 弃音到终态」，而是**等恢复、开新段、从断点续**。「已推过的文本永不重推」「no-backfill（跨 run 不吃旧 run 内容）」两条铁律原样保留，被修订的只有「不续传」。

### 2.2 段（segment）模型

- 段 1 = 原 `run_id`（首段无后缀，常规路径零变化）；恢复后段 n≥2 用 tee 自造 **`{run_id}-s{n}`**。
  - **v2 修正（评审 M5a）**：弃 `~` 分隔符——指南 §8 建议字符集 `[A-Za-z0-9_-]{1,64}`（硬约束仅避冒号），`-s{n}` 后缀使全串落在建议集内（rid=uuid hex12 不含连字符，无碰撞面），零成本消除「tts 若严校验 run_id → 每段 bad_frame 三振断链」的违例预算赌注。`/debug` 可辨识性靠 `-sN` 后缀 + 本 spec 备案，不押注越界字符。
- 段数上限 **5/run**；**计数时点=hello 成功落地**（hello 炸的原地同 id 重试不重复烧号）；触顶 → 本 run 静默到终态 + 一条 warning；计数随腿消亡。与退避曲线合成约 5 分钟 flapping 容忍再弃音。

### 2.3 恢复算法（帧驱动，重订阅补洞——零自造缓冲）

RunHub 结构依据（评审确认）：buffer 是真相源、waiter 只是实时通道（runhub.py:188-212）；终帧必先于 evict 广播（:416/:429/:438）；evict 仅入口惰性清扫无定时器（:455-462）。

1. **初始化（v2 修正，评审 M3）**：腿启动与**每段起点** `last_sent_seq ≔ 本段起始 cursor`（绝不默认 0——否则「hello 成功但首 token 即炸」形态下 cursor=0 会穿透 `cursor < head-1` 判定，把 attach 点之前的存量帧推出去，违反「attach 起」截断铁律）。
2. **dead 期纪律（v2 修正，评审 M4）**：发送失败（`conn.dead`）后订阅腿**不退出**，继续消费帧但**只观察 seq、不变更任何段状态**（`narration_open/synth_seq/last_msg_id` 一律冻结——重订阅回放会对同一批 tool_call/done 帧**重执行映射**，若 dead 期消费先动了状态，回放会吞 msg_end 或计数错位）。一切映射副作用归回放通道。
3. **恢复触发与守卫（v2 修正，评审 M1——本案最重竞态）**：dead 期任一后续帧到达 → 尝试恢复前，**必须先校验** `_runhub._runs.get(sid)` 存在且 `.run_id == rid`；不符（run 已被新问替换/蒸发）→ **静默收腿，绝不 hello**（否则 A 腿迟到的段 hello 会抢占刚开播的 run B，A 的洞内旧音播出、B 的实时 token 变 late_token 三振断链）。校验通过 → 经 `_conn_for` 尝试连接（受 §1 退避闸门）。
4. **段重建（v3 重排，评审 must-1/must-2）**：连接活 → **发 hello 前先同步复验** `_runhub._runs.get(sid) is not None and .run_id == rid`（建连后的复验：§2.3.3 的守卫罩不住 `_conn_for` 的 await 窗——期间 B 可完成 submit+认领+hello 落地，A 腿迟到的段 hello 将抢占 B、A 终帧后 tts 入 idle、B 的实时 token 变 late_token 三振断链；复验不符 → 静默收腿。此后竞态窗口由回放逐帧复验闭合（§2.3.4 次子条））→ 发 `hello{"run_id":"{rid}-s{n}"}` → **hello 成功才**：`aclose()` 旧生成器 → `subscribe(sid, run_id=rid, cursor=last_sent_seq)` → 消费回放，missed 帧恰好一次带出（ring 语义）→ 转 live。
   - **hello 成功之前绝不 aclose 旧生成器（v3，评审 must-2）**：hello 炸 → 旧腿仍在场、按 §2.3.2 dead 态纪律继续供唤醒源、`last_sent_seq` 冻结、可原样再试（同 id `{rid}-s{n}` 重发对 tts 无害——旧段会话尚未建立）。若先 aclose：新 gen 未消费则 waiter 未注册（runhub.py:192-194 首次 `__anext__` 才注册），旧腿已弃 → 等待腿失聪，只能靠 sweep 收尸——S2 的正确形态即此序。
   - **hello 成功但段内首帧即炸**：等同标准 dead 循环——`conn.dead`、段状态冻结、`last_sent_seq` 保持段起始 cursor（本段零成功发送 ⇒ 下次恢复整洞重放，帧集与本次完全相同，不重不漏）；段号按 hello 落地已烧（空段零出声，残留会话由 tts ping ≤30s 清场，§2.4 模型）。病态「tts 收 hello 即断」每轮烧一个段号，上限 5 封顶转静默到终态——退避曲线 + 段帽双闸自动限死，不设新机制。hello 自身线级 at-least-once（S3）两分支皆有界：未达无残留；已达即空段残留 ≤30s。
   - **回放循环内逐帧复验 `slot==rid`（评审 should-1）**：一次同步 dict 读，顺带罩住「hello 与回放之间的理论微窗」与「回放中途 run 被 evict/discard」（订阅生成器绑在 Run 对象上不吐 resync——resync 仅产生于 subscribe 入口（runhub.py:179-184），此场景由逐帧复验本身收腿，pin26 变体）。
   - 副作用备案：hello 成功到重订阅之间 tts 上下文已切 seg n；若此刻 run 恰好切换 → resync → 静默收腿 → **段 hello 残留由同连接下一次 hello 抢占清场**（入 §6）。
5. **resync → 一律静默收腿（v2 修正，评审 M2 + YAGNI S5a）**：不取尾重试。**整条「读尾降级」砍除**——其有效域是断链横跨 >20000 帧（buffer_max）才触发的 trim，稀有中稀有，却养着「resync 两种来源（run 被替换/cursor 被剪）形态不可区分 + 取尾与重订阅间 run 可被就地蒸发 → 热死循环」两个洞。resync 即静默收腿、屏幕兜底，与 §2.3.7 备案口径同构。
6. **run 在断链期间已终了**（**条件承诺**——完整边界见 §2.6：闸门窗内终了且无后继帧则永不补）：run 仍在保留期 → 新鲜度守卫通过 → 重订阅回放带出洞内帧直至终帧 → 补完、`run_end{msg_id}`（finished）或 `interrupt{msg_id}`（stopped，**迟到但有效的审计**——tts 对段 id 走 stop 事务幂等）照发；超保留期（evict）→ resync → 静默收腿。
7. **断链期 run 终了且连接始终未回**：什么都不发。残留清场**不靠我们**（见 §2.4 模型修正）：旧会话由 tts 自身 ping 超时（≤30s）清场，有界且无需我方兜底。

### 2.4 帧词汇在段上的规则 + 对端会话模型（v2 修正，评审 M5b）

**对端身份模型（写错就要改文档的那条）**：tts 以 **(connection, session_id) 双键**持有会话，**断链 = 会话终止**（指南 §2）。因此：重连后 conn_id 已换，**段 hello 是新连接上的常规路径，它看不见、也抢占不到旧连接的会话**——旧会话残留由 tts 自身保活超时（≤30s）清场。由此：
- v1 草稿宣称的「旧段被抢占回推 interrupted 免费红利」**不存在**，撤回；
- 「零代码改动」结论仍立（段 hello = 普通新 run hello，dup_hello 只查同 run_id 且不计预算），但依据换成本模型；
- §7 改写文本必须按此模型表述（残留有界 ≤30s，无需我方动作）。

| 帧 | 规则 |
|---|---|
| `hello` | 段 hello 先于该段一切帧（协议硬序）；发送失败=回等待态（§2.3.4）；voice 同 config 重发 |
| `token` | 补洞回放 + live，seq 恰好一次（RunHub 账面；**线级 at-least-once**，TCP 半死可致重复一词——低概率，消息级 fuse + 视觉权威兜底，备案（评审 S3）） |
| `msg_end` | 规则不变，`run_id`=当前段 id；**`synth_seq`/`last_msg_id` 是 run 级状态，跨段延续**（挂 attach 腿局部对象，回放通道统一变更，dead 期冻结） |
| `run_end{msg_id?}` / `interrupt{msg_id?}` | 真 id 纯度条款继承；`last_msg_id` 取 run 级最新值，可来自前段 |
| `pong` / 反向帧 | 随新连接重建；`interrupted` 全帧透收 JSONL（**只透收，绝不触发停跑**——那是 `interrupted` 不是 `interrupt`，dispatch 已天然区分，pin7b 在守） |

### 2.5 生命周期收口

`stop()`/shutdown、DELETE-discard 蒸发守卫必须能清掉**处于等待恢复态**的腿（契约，测试有牙见 pin31）。

### 2.6 帧驱动触发器的已知边界（备案，评审 S1）

退避闸门关闭窗内到达的首帧被 skip，恢复要等闸门过期后**下一帧**——首字最多迟一个残余退避窗（degraded 态 ≤60s）。**更完整的边界（v3，评审 should-2）**：若闸门关闭窗内 run 恰好终了（终帧是洞内最后一帧）→ 之后再无任何帧 → 唤醒源永绝，该洞**不是迟滞而是永不补**（同 §2.3.7 残留，接受）——故 §2.3.6「保留期内→补完」是**条件承诺**。接受备案，不做「等待腿主动补探」兜底（约 5 行，真疼再加）。新 run 不受影响（认领即清零退避，§1）。

## 3. 状态归位汇总

```
TtsTee
├─ _conns: dict[sid, ConnState]      ← §1 单源（ws/reader/dead/next_try/fails/degraded）
├─ 监视/认领/蒸发守卫                  ← 现状不动（认领时顺带清零该 session 退避链）
└─ _attach(sid, rid, cursor)         ← 腿局部（run 级状态跨段延续）：
     seg_no / last_sent_seq / last_msg_id / synth_seq / narration_open
```

**文件拆分触发线**：>400 行或第三类域状态出现才拆 `ttstee_conn.py`（届时正式备案）。现 303 行 + 预估增量 ~380，不提前拆。

## 4. 测试钉（TDD；现 16 钉全保留；pin5 按新契约强制改写并标注）

17. 退避曲线钉：连败 → next_try 间隔 1,2,4,8…封顶 60。
18. 降级/恢复日志钉（caplog）：第 5 连败恰一条 degraded warning（文案不写死 60s）；期间仅 debug；成功恰一条 recovered 带 N。
19. 帧驱动续传钉：token 发送炸 → 新帧到达 + run 新鲜 → 段 2 `hello{"{rid}-s2"}` 先于后续 token。
20. 补洞恰好一次钉：断链期 buffer 累积 N 帧 → 恢复后收帧集 = 断点后全部帧，无双发无漏发。
21. ~~trim 降级钉~~（**v2 砍除**：取尾降级路径已删，resync 行为并入 pin27）。
22. 段上限钉：第 6 次断链 → 本 run 静默到终态 + warning，无段 `-s6`。
23. 断链期 run 终了钉（保留期内）：恢复 → 补洞 → 终帧 → `run_end`/`interrupt`（msg_id=run 级最后真 id，哪怕 done 在前段）。
24. 跨段 msg 状态钉：前段计到 `-n3` → 后段从 `-n4` 续；`last_msg_id` 跨段更新后终帧用新值。
25. 结构单源钉：`_next_try` 表不存在；连接域状态全部经 ConnState 可达。
26. **新鲜度守卫钉（M1 + must-1）**：A 终帧触发恢复 vs 新问 B 认领竞态 → 断言守卫钉在「**建连后、发段 hello 前**」的复验位：A 腿收腿不 hello、B 的流不受扰；变体：回放中途 run 被 evict/discard → 逐帧复验收腿（should-1）。
27. **resync 即收腿钉（M2，含 run 被替换与 cursor 被剪两形态）**：一次静默收腿，无重订阅循环。
28. **段 2 不越 attach 点钉（M3）**：attach 前有存量帧 + hello 后首个 send 即炸 → 恢复后首推帧 = attach 截断点之后（且整洞重放帧集与炸前一轮完全相同）；段号按 hello 落地烧、重试同 id 不重复计数。
29. **dead 期状态纪律钉（M4）**：dead 期 tool_call 帧 → 恢复回放后恰一条 msg_end、synth_seq 不双进。
30. **hello 失败回等待钉（S2）**：段重建 hello 炸 → 不消费回放、`last_sent_seq` 不变、可再试不丢帧。
31. **等待腿清场钉（S6-vi）**：`stop()`/shutdown 与 DELETE-discard 各自清掉等待恢复态腿。
32. **断链期点停钉（S6-vii，契约§2.3.6：回放补发 interrupt）**：stopped 终帧进洞 → 恢复回放于段 n 发出 `interrupt{msg_id}`（tts 幂等接）；超保留期 → 静默收腿不补。
33. **认领清零钉（v3，评审 should-4/S4）**：degraded 态下新 run 被认领 → 首次恢复尝试 ≤1s，且不产 recovered 日志沿（三字段同清）。

全量 `pytest tests/ -q` 保持全绿（基线 1912）。

## 5. 契约同步义务（跨仓，用户在 tts 侧执行）

1. **对接文档 §7「不续传」改写**为：允许分段续传（段 id `{run_id}-s{n}`，帧驱动恢复，补洞受 ring 深度限界，resync 即弃段；旧段残留由服务端自身保活超时清场，连接器无兜底动作）——**按 §2.4 修正后的 (conn,session) 模型表述**；改写前 md-repo 不合码。
2. tts 侧**零代码改动**预判成立（依据换为 §2.4 模型；段 id 已入建议字符集 §8，M5a 消除）。
3. 联调新增验收场景：断链→重连→段 2 hello 出声；观察旧会话在 ≤30s 内被 tts ping 超时清场（`/health`/日志可见，非我方动作）。

## 6. 风险备案（v2 汇总）

- 补洞落后音频由**消息级 fuse** 裁决，不自设追赶（分工正确，评审确认）。
- 线级 at-least-once（S3）：极低概率重复一词，兜底=fuse+视觉权威。
- 帧驱动触发的残余退避窗迟滞（S1/§2.6）。
- 旧会话残留 ≤30s（tts ping 超时清场，我方无动作，§2.4）。
- **段 hello 残留**（v3）：hello 成功→重订阅之间 run 切换致 resync 收腿时，tts 上 seg n 已建——由同连接下一次 hello 抢占清场，我方无动作（§2.3.4）。
- `/debug` 出现 `-sN` 段 id：本 spec 备案可解释性。
- 退避 vs ≤1/s 契约：上限语义，合法（评审确认；「第 5 连败即 60s」文案瑕疵已修）。

## 7. 评审史

- v1 DRAFT → oracle `ses_dd5bf0852ffeJI6ry2gc5Bc63j` 全审：**需修订后再审**；M1–M5 全部吸收于上（各节标注），S1/S2/S4/S5a/S6 采纳，S3 备案，S5b/c/d 确认保留。
- v2 → 同 lane 复审（文字级 + S6 钉单核对）：**最小 diff 后定稿，无需三轮全审**。must-1（建连后发 hello 前复验——await 窗未罩）、must-2（hello 成功前绝不 aclose 旧腿——否则等待腿失聪，pin30 钉对文错）、should-1（回放逐帧复验）、should-2（§2.6 永不补边界）、should-3（degraded 旗标同清）、should-5（§2.3.5 引号笔误）与钉单调整（pin26 改钉位、新增 pin33）**已全落本文 = v3**。
- 定稿门：oracle 按 diff 文字核验。**核验结果：定稿**——两条 must 正确落位无新矛盾；三条 should 措辞级残留已随定稿 commit 落文（§2.3.4 删 ≥300ms 下界断言改「逐帧复验闭合」、evict/discard 收腿机制改「逐帧复验」非 resync、§2.3.6 加条件承诺回指）。派工对照基准：pin26 变体措辞为准。
