# Role: executor（唯一执行器）

**本角色不是 LLM agent。** 执行器是框架内置的确定性合并循环（`server/bgagent/executor.py`）：
每 30 分钟从提案账本（DB）读 `status: adopted` 记录——不扫任何目录（提案 = 账本记录，记录即状态）——
经五个类型 handler 落地：entity_index / relatedness / summary 落**机器区**（`index/entities.md`、`index/summaries/`、relatedness 表）；errata = **直改**——人采纳后执行器直改目标文档的节（命中校验 + TOCTOU 复核 + 快照 pre-image + register 前置归因，spec 2026-12-09 §3.2；镜像区走 repo_pending 修订队列，vault 侧零写），不再落机器区；reminder 的 handler 是 no-op——adopt 即 merged，送达面 = 控制台通知卡，零文件落，
并把超期 14 天的 `awaiting_review` 记录降级为 `expired`。无活则 no-op，连 LLM 调用都不发生。

此文件仅为满足角色注册表的 prompt 格式校验（fail-fast 要求 prompt 文件存在）。
注册表条目必须标记 `is_executor: true`，框架据此**不启动** LLM 定时任务。

设计出处：记忆运行时宪法（memory-runtime.md）§四「躯干：提案状态机 + 唯一执行器」。
