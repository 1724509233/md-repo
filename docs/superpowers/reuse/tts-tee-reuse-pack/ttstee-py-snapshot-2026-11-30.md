> 归档快照 2026-11-30 · git `fa14280` · 正主 `server/agent/ttstee.py` · 303 行 · 在役
> 注意：此为 msg_end 增量版；续传+熔断版（定稿未合码）见 ../specs/2026-11-30-tts-tee-resume-breaker-design.md

```python
"""TTS tee: in-process frame forwarder, md-repo → local tts-server (T1 tee, A 态).

RunHub 的第二订阅者（与网页 SSE 平级）：监视 run 诞生，把 agent 说出口的话
（token 帧 + msg_end 边界帧）按 tts-server 帧词汇转发（hello/token/msg_end/
run_end/interrupt/pong），反向收 interrupted（JSONL 落账）/ interrupt（barge_in
程序化停跑）/ error / ping。分句、合成、声卡出声、抢占、队列保险丝全在服务端
——本模块一概不碰。msg_end 为 2026-11-30 协议增量（spec §2 映射表）：旁白行
关闭（tool_call 首帧，合成 id {run_id}-n{seq}）与消息完成（done 帧真
message_id）两类收行；run_end/interrupt 带可选 msg_id 键。

行为三律（约束 tee 一切行为，spec §0 / 指南 §1）：
1. 龙头铁律：出 WS 的只有 token 与 msg_end 边界帧；reasoning/tool_call/…
   内容永不推。
2. 听觉浏览、视觉权威：tee 一切异常 fail-open（logger.warning），chat 主
   路径零影响——绝不向 RunHub 抛任何东西。
3. 后来者抢占 / 被抢即弃 / 队列封顶：新 run 新 hello（服务端事务）；no-
   backfill——attach 起 cursor 截断，已推文本永不重推，run 中途腿断抑制至
   终态不续传；重连节流 ≤1 次/s。

法源：docs/superpowers/specs/2026-11-29-tts-tee-integration-design.md（帧映射
§2 / 降级 §4），协议词汇以 md-repo-connector-guide.md 为准。装配点
routes/agent.py（RunHub 诞生处，spec §1 备案偏离①）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Callable, Optional

import websockets

logger = logging.getLogger("md-vault.ttstee")


class _Conn:
    """一条 (session, WS) 对 + 其反向帧 reader 任务（一 session 一 WS，指南 §2）。"""

    __slots__ = ("ws", "reader", "dead")

    def __init__(self, ws) -> None:
        self.ws = ws
        self.reader: Optional["asyncio.Task"] = None
        self.dead = False


class TtsTee:
    def __init__(self, runhub, *, url: str = "ws://127.0.0.1:6006/ws",
                 voice: Optional[str] = None, log_path,
                 ws_connect: Optional[Callable[[str], "object"]] = None,
                 scan_interval: float = 0.3,
                 reconnect_min_interval: float = 1.0,
                 now: Callable[[], float] = time.monotonic) -> None:
        self._runhub = runhub
        self._url = url
        self._voice = voice
        self._log_path = Path(log_path)
        self._connect = ws_connect or websockets.connect
        self._scan = scan_interval
        self._throttle = reconnect_min_interval
        self._now = now
        self._watch_task: Optional["asyncio.Task"] = None
        self._seen: set[str] = set()  # 认领过的 run_id：认领即永不重认领（不重 hello）
        self._attaches: dict[str, tuple[str, "asyncio.Task"]] = {}  # run_id → (sid, 订阅任务)
        self._conns: dict[str, _Conn] = {}  # session_id → WS（惰性建立）
        self._next_try: dict[str, float] = {}  # 重连节流：每 session 下次允许尝试时刻

    # ── 生命周期（routes/agent.py 的 startup/shutdown 事件处理器）──────────

    async def start(self) -> None:
        """幂等启动监视循环。"""
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = asyncio.create_task(self._watch())

    async def stop(self) -> None:
        """停机收尾：cancel 监视/订阅/reverse-reader，关 WS。全程 fail-open。"""
        tasks: list["asyncio.Task"] = []
        if self._watch_task is not None:
            self._watch_task.cancel()
            tasks.append(self._watch_task)
        for _sid, t in self._attaches.values():
            t.cancel()
            tasks.append(t)
        self._attaches.clear()
        for conn in self._conns.values():
            if conn.reader is not None:
                conn.reader.cancel()
                tasks.append(conn.reader)
            try:
                await conn.ws.close()
            except Exception:  # noqa: BLE001 — 停机不得被 WS close 咬住
                pass
        self._conns.clear()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._watch_task = None

    # ── 监视循环（run 发现 + 蒸发守卫，spec §2/§4）─────────────────────────

    async def _watch(self) -> None:
        """~300ms 只读遍历 runhub._runs（进程内只读私有面，spec §7 备案）：
        认领新 run + 蒸发守卫。异常不外泄——循环自身续跑。"""
        while True:
            try:
                await asyncio.sleep(self._scan)
                await self._sweep()
                for sid, run in list(self._runhub._runs.items()):
                    rid = run.run_id
                    # 只认领 state==running 且从未认领过的 run；终态保留期/已认领/
                    # 非 running 一律无视（= no-backfill 的第一半，spec §2）
                    if (run.state != "running" or rid in self._seen
                            or rid in self._attaches):
                        continue
                    self._seen.add(rid)
                    # cursor = 认领时刻的 seq：buffer 既有存量不回补（no-backfill
                    # 第二半，spec §6.3「attach 起」——天然无旧内容对迟到发现也成立）
                    self._attaches[rid] = (
                        sid, asyncio.create_task(self._attach(sid, rid, run.seq)))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — 铁律 2：chat 主路径零影响
                logger.warning("tts tee watch iteration failed (chat unaffected)",
                               exc_info=True)

    async def _sweep(self) -> None:
        """蒸发守卫（§4）：手上订阅的 run 已不在 _runs 对应槽（DELETE 会话
        discard 路径）→ cancel 订阅任务 + 补发 run_end（服务端清场幂等）。"""
        for rid, (sid, task) in list(self._attaches.items()):
            if task.done():
                self._attaches.pop(rid, None)
                continue
            run = self._runhub._runs.get(sid)
            if run is None or run.run_id != rid:
                task.cancel()
                self._attaches.pop(rid, None)
                conn = self._conns.get(sid)
                if conn is not None and not conn.dead:
                    await self._send(conn, {"type": "run_end", "run_id": rid})

    # ── 每 run 订阅腿（帧映射，spec §2 表）─────────────────────────────────

    async def _attach(self, sid: str, rid: str, cursor: int) -> None:
        try:
            conn = await self._conn_for(sid)
            if conn is None:  # 连接不可得（拒连/节流）→ 本 run 静默放弃，不重 hello
                return
            hello = {"type": "hello", "session_id": sid, "run_id": rid}
            if self._voice:  # voice=null → 省略键（tts 预置默认音色）
                hello["voice"] = self._voice
            await self._send(conn, hello)  # hello 先于任何 token 是协议硬序
            if conn.dead:  # hello 腿断 → 抑制=零转发，本 run 放弃
                return
            suppressed = False  # run 中途腿断：丢帧至终态，不重 hello 不补 token（§4）
            narration_open = False  # 旁白开放态：本轮已转发过 token（§2 msg_end a）
            synth_seq = 0  # 合成 msg_id 计数器：每 run 从 1 递增（§2 msg_end a）
            last_msg_id = None  # 最后一次已知的真 message_id（done 帧，§2 run_end）
            agen = self._runhub.subscribe(sid, run_id=rid, cursor=cursor)
            try:
                async for frame in agen:
                    ftype = frame.get("type")
                    if ftype == "run_status" and frame.get("running") is False:
                        if not suppressed and not conn.dead:
                            # finished/error→run_end（残渣值得出完）；stopped→interrupt
                            if frame.get("state") == "stopped":
                                out = {"type": "interrupt", "run_id": rid}
                                mid = self._partial_msg_id(sid)
                            else:
                                out = {"type": "run_end", "run_id": rid}
                                mid = last_msg_id
                            if mid:  # 可选键：从未有过真 id 则省略（合成 id 不入）
                                out["msg_id"] = mid
                            await self._send(conn, out)
                        return
                    if ftype == "resync":  # run 被替换：本腿静默收工
                        return
                    # msg_end 旁白行关闭（§2 a）：开放态见该轮首帧 tool_call 即收行
                    # （合成 id；同批后续 tool_call 因开放态已闭不重发）。降级同
                    # token 受抑制；帧内容本身仍不出 WS（龙头铁律）。
                    if ftype == "tool_call" and narration_open:
                        narration_open = False
                        if not suppressed and not conn.dead:
                            synth_seq += 1
                            await self._send(conn, {"type": "msg_end", "run_id": rid,
                                                    "msg_id": f"{rid}-n{synth_seq}"})
                    # msg_end 消息完成（§2 b）：done 带 message_id → 真 id 收行，
                    # 每个 done 都发（含最终条）；done 天然先于终态帧 → 序在 run_end 前
                    elif ftype == "done":
                        narration_open = False
                        mid = frame.get("message_id")
                        if mid:
                            last_msg_id = mid
                            if not suppressed and not conn.dead:
                                await self._send(conn, {"type": "msg_end",
                                                        "run_id": rid,
                                                        "msg_id": mid})
                    # 龙头铁律：除上面终态与 msg_end 外，只有 token 出得了这扇门
                    elif ftype == "token" and not suppressed:
                        await self._send(conn, {"type": "token",
                                                "text": frame.get("text", "")})
                        if conn.dead:
                            suppressed = True
                        else:
                            narration_open = True
            finally:
                await agen.aclose()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — 铁律 2：异常绝不外泄到 runhub/chat
            logger.warning("tts tee attach failed (chat unaffected) "
                           "session_id=%r run_id=%r", sid, rid, exc_info=True)
        finally:
            self._attaches.pop(rid, None)

    def _partial_msg_id(self, sid: str) -> Optional[str]:
        """interrupt 帧的真 id：读 runhub._get_agent(sid).last_partial_message_id
        （中断轮的行身份戳，runtime._append_partial 在取消 unwind 期盖上——见到
        终态帧时已就位；读 runhub 私有面是既有备案只读 seam，spec §7 同族）。
        全程 fail-open：_get_agent 抛 / 属性缺失 / 为 None → None（键省略）。
        合成 id 永不经此路。"""
        try:
            mid = getattr(self._runhub._get_agent(sid),
                          "last_partial_message_id", None)
        except Exception:  # noqa: BLE001 — 读戳失败 = 省略键，interrupt 照发
            return None
        return mid if isinstance(mid, str) and mid else None

    # ── 连接面（惰性建连 + 节流，指南 §7）──────────────────────────────────

    async def _conn_for(self, sid: str) -> Optional[_Conn]:
        conn = self._conns.get(sid)
        if conn is not None and not conn.dead:
            return conn
        now = self._now()
        if now < self._next_try.get(sid, 0.0):
            return None  # 节流：每 session 重连尝试 ≤1 次/s
        self._next_try[sid] = now + self._throttle
        try:
            ws = await self._connect(self._url)
        except Exception as exc:  # noqa: BLE001 — 未启动/崩溃：静默降级
            logger.warning("tts tee connect failed, retry throttled "
                           "(chat unaffected): %s", exc)
            return None
        conn = _Conn(ws)
        self._conns[sid] = conn
        conn.reader = asyncio.create_task(self._reader(sid, conn))
        return conn

    async def _send(self, conn: _Conn, obj: dict) -> None:
        try:
            await conn.ws.send(json.dumps(obj, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001 — 发送失败 = 腿断（调用方处置）
            conn.dead = True
            logger.warning("tts tee send failed (degraded, chat unaffected): %s", exc)

    # ── 反向帧（同一条 WS 收到，spec §2）───────────────────────────────────

    async def _reader(self, sid: str, conn: _Conn) -> None:
        try:
            while True:
                await self._dispatch(sid, conn, await conn.ws.recv())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — 反向腿断：降级，等下一个 run 新 hello
            conn.dead = True
            logger.warning("tts tee reverse leg closed (degraded) session_id=%r",
                           sid, exc_info=True)

    async def _dispatch(self, sid: str, conn: _Conn, raw) -> None:
        try:
            frame = json.loads(raw)
        except (TypeError, ValueError):
            logger.warning("tts tee got non-JSON reverse frame, ignored "
                           "session_id=%r", sid)
            return
        ftype = frame.get("type")
        if ftype == "ping":  # 应用层保活：每 ping 必回 pong（指南 §2）
            await self._send(conn, {"type": "pong"})
        elif ftype == "interrupted":
            self._log_interrupted(sid, frame)
        elif ftype == "interrupt":
            # 「嘴停了手也得停」：网页点停的程序化等价（routes/agent.py 同函数）
            logger.info("tts tee barge_in interrupt: session_id=%r run_id=%r stopped=%s",
                        sid, frame.get("run_id"), self._runhub.stop(sid))
        elif ftype == "error":
            # 只记日志；除 too_many_errors（服务端随后断链）外不断链不中断转发
            logger.warning("tts server error frame: code=%r msg=%r session_id=%r",
                           frame.get("code"), frame.get("msg"), sid)
        else:
            logger.warning("tts tee got unknown reverse frame %r, ignored", ftype)

    def _log_interrupted(self, sid: str, frame: dict) -> None:
        """interrupted 快照落 JSONL（ASR 时代的对话状态资产，今天只存；
        char_pos 坐标系=清洗后文本）。写失败静默（铁律 2）。"""
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            row = {"ts": time.time(), "session_id": sid, **frame}
            with open(self._log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001
            logger.warning("tts tee interrupted-frame log failed (harmless) "
                           "session_id=%r", sid, exc_info=True)

```
