# TTS tee 复用参考包（vault 快照索引）

> 归档 2026-11-30 · 正主 = md-repo 仓（`~/AI/md-repo`）· 本包供将来第二消费者（跨项目 tee 复用 / 新 agent 接 tts-server）参考。vault 侧为只读快照，有出入以仓库为准。

## 清单

| 文档 | 仓库正主路径 | 快照 commit | 状态 |
|---|---|---|---|
| 母案：T1 进程内 tee 集成设计 | `docs/superpowers/specs/2026-11-29-tts-tee-integration-design.md` | `a5a591c` | 已实现已验收（`fb86cdd`→`fa14280`） |
| 续传+熔断+状态归位 设计 | `docs/superpowers/specs/2026-11-30-tts-tee-resume-breaker-design.md` | `43a34c1` | **定稿未合码**（合码门=对接文档 §7 banner 改写先行） |
| 关键代码快照 ttstee.py（303 行） | `server/agent/ttstee.py` | `fa14280` | 在役 |
| 协议契约法源（tts 侧维护） | `~/md-vault/1-项目/tts-server-demo/docs/md-repo-connector-guide.md` | — | 2026-11-30 版 |

## 三层复用模型

1. **协议层**（帧词汇 hello/token/msg_end/run_end/interrupt/pong + (connection,session) 双键 + 违例预算）：100% 可复用，tts-server 本就是共享嘴服务。
2. **语义映射层**（母案 §2 表：token→token / 轮边界→msg_end 合成 id / done→msg_end 真 id / 终态→run_end·interrupt）：泛用——任何有「轮次/消息/run」三原语的 agent 照抄。
3. **源适配层**（对 RunHub 的私缝直读：`_runs` 扫描、`subscribe(cursor)`、`_get_agent` 读戳）：每源重写，~80–150 行机械工作。

## 适配器最低义务清单（降级梯度）

| 源 agent 提供 | 得到什么 |
|---|---|
| run 诞生信号 + token 流 + 终态 | 最小可用（无 msg_end 的老契约，tts 侧天然兼容） |
| + 轮边界标记 + done 真 id | 完整 msg_end / 消息级 fuse 对齐 |
| + 订阅游标回放（ring buffer） | 分段续传（否则只有段 1，退回收传案前行为） |
| + 「停止生成」控制柄 | barge_in 停跑；没有则退化为纯出声器 |

## 三条形态路径（别都上 tee）

- 常驻进程内 agent → tee 模式（换第三层适配器）。
- 有 HTTP 无常驻订阅面 → 直推 tts-server **ingress** 通道（实测 0.04s 止音）。
- 只有 stdout 的 CLI agent → 几十行小脚本推帧。

## 红线速查

- **部署顺序**：新 tts-server（收 msg_end 的 build）先起，再重启带 msg_end 的 md-repo tee；顺序反了 bad_frame 三振断链。回滚反序。上线前跑 msg_end 容忍度探针（黑盒探针在系统临时目录 `tts_blackbox/`，throwaway）。
- **msg_end 职责闭环**（2026-11-30 推进中）：tts 侧将增加「msg_end 到达 → 该消息 L1 攒句缓冲完整入队（flush）」语义；治「旁白尾句挂起到 run_end」类卡句。md-repo 侧零改动（信号已在位）。
- **别提前抽库**：第二真实消费者出现前不抽包；届时协议层复制、适配层各写。
- **已知非我方缺陷**（归 tts 侧）：barge_in 不掐 A 态声卡（音频播到自然完）；对接文档 §4「done→run_end」行与 run=任务 新域模型自相矛盾。

## 评审方法留档

两案均走「草稿 → oracle 全审 → 最小 diff 复审 → diff 文字核验定稿」链；续传案评审史见其 §7（竞态清单 M1–M5 的模板价值：换源=换时序，四洞会长成另外四个洞，源侧并发语义审计不可省）。
