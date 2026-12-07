"""TTS tee 测试钉（spec docs/superpowers/specs/2026-11-29-tts-tee-integration-design.md §6，16 钉）。

md-repo → 本机 tts-server 的进程内帧转发器（server/agent/ttstee.py）：RunHub 的
第二订阅者，龙头铁律只推 token 帧（hello/token/msg_end/run_end/interrupt/pong
词汇表，msg_end 为 2026-11-30 协议增量，法源 md-repo-connector-guide.md §3）；
反向收 interrupted（JSONL 落账）/interrupt（程序化停跑）/error/ping。

不连真实 WS 服务端：fake WS 替身 + 真 RunHub（先例 tests/test_runhub.py）。
仓库风格：无 pytest-asyncio，async 场景用 asyncio.run() 包同步测试函数。
"""
from __future__ import annotations

import asyncio
import json
import time

from fastapi.testclient import TestClient

from server.agent.events import Event
from server.agent.ttstee import TtsTee
from server.config.tts import TtsTeeConfig, load_tts


# ── fake 骨架（RunHub 侧借鉴 tests/test_runhub.py；WS 侧自造替身）──────────


class FakeAgent:
    """脚本驱动的 Agent.chat() 替身（test_runhub.py 同款骨架）。
    步骤 (type, data) → Event；("wait", ev) → 挂起；("raise", exc) → 炸出。"""

    def __init__(self, script=None, default=None):
        self.script = script or {}
        self.default = default if default is not None else [
            ("token", {"text": "ok"}), ("done", {})]
        self.messages = []

    async def chat(self, message, **kwargs):
        self.messages.append({"role": "user", "content": message})
        parts = []
        for step in self.script.get(message, self.default):
            if step[0] == "wait":
                await step[1].wait()
                continue
            if step[0] == "raise":
                raise step[1]
            t, data = step
            if t == "token":
                parts.append(data.get("text", ""))
            yield Event(t, data)
        self.messages.append({"role": "assistant", "content": "".join(parts)})


class Hub:
    """真 RunHub + FakeAgent 的最小 harness（persist/load 走内存 store）。"""

    def __init__(self, agent):
        from server.agent.runhub import RunHub

        self.agent = agent
        self._locks = {}
        self.store = {}
        self.hub = RunHub(
            get_agent=lambda sid: self.agent,
            get_lock=self._get_lock,
            persist=lambda sid: self.store.__setitem__(sid, list(self.agent.messages)),
            load_messages=lambda sid: self.store.get(sid, []),
            prepare_doc=lambda raw: {},
        )

    def _get_lock(self, sid):
        return self._locks.setdefault(sid, asyncio.Lock())

    async def wait_idle(self, sid):
        for _ in range(2000):
            r = self.hub._runs.get(sid)
            if r is None or (r.state != "running" and r.task.done()):
                return
            await asyncio.sleep(0)
        raise AssertionError(f"run {sid} never reached idle")


class FakeWS:
    """WS 替身：send 记录解析后的 JSON 帧（fail_after 注入腿断），
    recv 阻塞于 inbox 队列，push 投反向帧，close 投 None 哨兵结束 reader。"""

    def __init__(self, fail_after=None):
        self.sent: list[dict] = []
        self._inbox: asyncio.Queue = asyncio.Queue()
        self._fail_after = fail_after
        self.closed = False

    async def send(self, raw):
        if self._fail_after is not None and len(self.sent) >= self._fail_after:
            raise ConnectionError("injected send failure")
        self.sent.append(json.loads(raw))

    async def recv(self):
        item = await self._inbox.get()
        if item is None:
            raise ConnectionError("inbox closed")
        return item

    def push(self, obj):
        self._inbox.put_nowait(json.dumps(obj))

    async def close(self):
        if not self.closed:
            self.closed = True
            self._inbox.put_nowait(None)


def make_tee(hub, tmp_path, *, voice=None, scan=0.02, ws_factory=None,
             clock=None):
    """TtsTee + fake connect（每次连接新建 FakeWS 并记账 urls）。"""
    created: list[FakeWS] = []
    urls: list[str] = []

    async def _connect(url):
        urls.append(url)
        ws = ws_factory(url) if ws_factory else FakeWS()
        created.append(ws)
        return ws

    kw = {"now": lambda: clock[0]} if clock is not None else {}
    tee = TtsTee(hub.hub, url="ws://127.0.0.1:6006/ws", voice=voice,
                 log_path=tmp_path / "tts_interrupted.jsonl",
                 ws_connect=_connect, scan_interval=scan, **kw)
    return tee, created, urls


async def settle(n=60, dt=0.005):
    for _ in range(n):
        await asyncio.sleep(dt)


async def pump(cond, why, timeout=3.0):
    t0 = time.monotonic()
    while not cond():
        if time.monotonic() - t0 > timeout:
            raise AssertionError(f"timed out waiting for: {why}")
        await asyncio.sleep(0.005)


def ws_for_run(created, rid):
    for ws in created:
        hello = next((f for f in ws.sent if f["type"] == "hello"), None)
        if hello is not None and hello.get("run_id") == rid:
            return ws
    raise AssertionError(f"no hello for run {rid} yet")


async def await_hello(tee, created, rid):
    await tee.start()
    await pump(lambda: created and any(
        f["type"] == "hello" and f.get("run_id") == rid
        for ws in created for f in ws.sent), f"hello for {rid}")
    return ws_for_run(created, rid)


# ── 钉 1：映射表钉 ─────────────────────────────────────────────────────────


def test_pin1_frame_mapping_and_faith_to_the_faucet_law(tmp_path):
    """token→token 转发；reasoning/tool_call/tool_result/user_message/queue_update
    一律不出 WS 帧；hello 含 session_id/run_id 且先于该 run 任何 token 帧；
    出 WS 帧型封闭在协议词汇表内，token 载荷只有 type/text。"""
    async def go():
        g = asyncio.Event()
        agent = FakeAgent(script={
            "m": [("wait", g),
                  ("reasoning", {"text": "think"}),
                  ("token", {"text": "你"}),
                  ("tool_call", {"name": "read_doc"}),
                  ("tool_result", {"ok": True}),
                  ("token", {"text": "好"}),
                  ("round", {"n": 1}),
                  ("token_usage", {"total": 1}),
                  ("done", {})],
        })
        hub = Hub(agent)
        tee, created, urls = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        assert urls == ["ws://127.0.0.1:6006/ws"]
        g.set()
        await pump(lambda: ws.sent and ws.sent[-1]["type"] == "run_end",
                   "run_end")
        types = [f["type"] for f in ws.sent]
        # 2026-11-30 协议增量：tool_call 收旁白行 → 合成 msg_end 一帧（钉 12 系）；
        # done 无 message_id 键 → 不发 done 收行 msg_end，run_end 亦无 msg_id 键
        assert types == ["hello", "token", "msg_end", "token", "run_end"]
        hello = ws.sent[0]
        assert hello["session_id"] == "s1" and hello["run_id"] == rid
        assert [f["text"] for f in ws.sent if f["type"] == "token"] == ["你", "好"]
        assert ws.sent[-1]["run_id"] == rid
        assert "msg_id" not in ws.sent[-1]
        # 龙头铁律：出 WS 的帧型恒在协议词汇表内（hello 先于一切 token 已由
        # types[0] 钉住；runhub 帧型泄漏即越界）
        assert set(types) <= {"hello", "token", "msg_end", "run_end", "interrupt",
                              "pong"}
        assert all(set(f.keys()) == {"type", "text"}
                   for f in ws.sent if f["type"] == "token")
        await hub.wait_idle("s1")
        await tee.stop()

    asyncio.run(go())


# ── 钉 2：终态三态钉 ───────────────────────────────────────────────────────


def test_pin2_terminal_tristate_mapping(tmp_path):
    """finished→run_end；stopped→interrupt；error→run_end（帧内 run_id 正确；
    runhub 的 error 帧本身不转发）。"""
    async def go():
        g_fin, g_stop, g_err = asyncio.Event(), asyncio.Event(), asyncio.Event()
        agent = FakeAgent(script={
            "fin": [("wait", g_fin), ("token", {"text": "a"}), ("done", {})],
            "stp": [("wait", g_stop)],
            "err": [("wait", g_err), ("raise", RuntimeError("boom"))],
        })
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        await tee.start()
        rid_fin = hub.hub.submit("s1", "fin", None)
        rid_stp = hub.hub.submit("s2", "stp", None)
        rid_err = hub.hub.submit("s3", "err", None)
        await settle()
        w1 = ws_for_run(created, rid_fin)
        w2 = ws_for_run(created, rid_stp)
        w3 = ws_for_run(created, rid_err)
        g_fin.set()
        assert hub.hub.stop("s2") is True
        g_err.set()
        await pump(lambda: w1.sent[-1]["type"] == "run_end"
                   and w2.sent[-1]["type"] == "interrupt"
                   and w3.sent[-1]["type"] == "run_end", "三态终帧")
        assert w1.sent[-1] == {"type": "run_end", "run_id": rid_fin}
        assert w2.sent[-1] == {"type": "interrupt", "run_id": rid_stp}
        assert w3.sent[-1] == {"type": "run_end", "run_id": rid_err}
        assert not any(f["type"] == "error" for f in w3.sent)  # 龙头铁律
        await tee.stop()

    asyncio.run(go())


# ── 钉 3：no-backfill 钉 ───────────────────────────────────────────────────


def test_pin3_no_backfill(tmp_path):
    """run 已有历史帧时 attach：WS 只拿 attach 起的新帧（EARLY 在 buffer 里
    也不回补），hello 打头，更早 run 的内容绝不复活。"""
    async def go():
        g = asyncio.Event()
        agent = FakeAgent(script={
            "old": [("token", {"text": "OLD1"}), ("token", {"text": "OLD2"}),
                    ("done", {})],
            "new": [("token", {"text": "EARLY"}), ("wait", g),
                    ("token", {"text": "LATER"}), ("done", {})],
        })
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        # 先跑完一个更早的 run（tee 未启动）
        hub.hub.submit("s1", "old", None)
        await hub.wait_idle("s1")
        # 新 run 说过 EARLY 后挂起；tee 此刻才启动（attach 时 EARLY 已在 buffer）
        rid = hub.hub.submit("s1", "new", None)
        await pump(lambda: any(f.get("text") == "EARLY"
                               for f in hub.hub._runs["s1"].buffer),
                   "EARLY buffered")
        ws = await await_hello(tee, created, rid)
        g.set()
        await pump(lambda: ws.sent[-1]["type"] == "run_end", "run_end")
        toks = [f["text"] for f in ws.sent if f["type"] == "token"]
        assert toks == ["LATER"]  # EARLY（attach 起 buffer 之前的存量）不回补
        assert all("OLD" not in t for t in toks)  # 更早 run 内容不复活
        assert ws.sent[0]["type"] == "hello"  # hello 打头
        await tee.stop()

    asyncio.run(go())


# ── 钉 4：同 run 延续钉 ────────────────────────────────────────────────────


def test_pin4_same_run_continuation_single_hello(tmp_path):
    """队列消息出队续跑（同 run_id）不产生第二个 hello，token 同连接续推。"""
    async def go():
        g = asyncio.Event()
        agent = FakeAgent(script={
            "m1": [("wait", g), ("token", {"text": "a"}), ("done", {})],
            "m2": [("token", {"text": "b"}), ("done", {})],
        })
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m1", None)
        ws = await await_hello(tee, created, rid)
        assert hub.hub.submit("s1", "m2", None) == rid  # 同 run 排队
        g.set()
        await pump(lambda: ws.sent[-1]["type"] == "run_end", "run_end")
        assert [f["type"] for f in ws.sent].count("hello") == 1
        assert [f["text"] for f in ws.sent if f["type"] == "token"] == ["a", "b"]
        await hub.wait_idle("s1")
        await tee.stop()

    asyncio.run(go())


# ── 钉 5：降级钉 ───────────────────────────────────────────────────────────


def test_pin5_degrade_hello_fail_and_midrun_fail(tmp_path):
    """hello 发送失败 / 中途 send 抛错 → 该 run 抑制至终态（期间零帧出 WS），
    且 chat 主路径零影响（run 正常 finished）。"""
    async def go():
        # 情形 A：hello 发不出 → 本 run 零帧，run 正常 finished
        gA = asyncio.Event()
        agentA = FakeAgent(script={"m": [("wait", gA), ("token", {"text": "t"}),
                                         ("done", {})]})
        hubA = Hub(agentA)
        teeA, createdA, _ = make_tee(hubA, tmp_path,
                                     ws_factory=lambda url: FakeWS(fail_after=0))
        await teeA.start()
        ridA = hubA.hub.submit("s1", "m", None)
        await settle()
        gA.set()
        await hubA.wait_idle("s1")
        assert hubA.hub._runs["s1"].state == "finished"
        assert createdA[0].sent == []  # hello 失败：零帧出 WS
        await teeA.stop()

        # 情形 B：hello + 首 token 成功后腿断 → 其后零帧（run_end 也不发），
        # run 照常 finished
        g0, gB = asyncio.Event(), asyncio.Event()
        agentB = FakeAgent(script={"m": [("wait", g0), ("token", {"text": "first"}),
                                         ("wait", gB),
                                         ("token", {"text": "second"}),
                                         ("done", {})]})
        hubB = Hub(agentB)
        teeB, createdB, _ = make_tee(hubB, tmp_path,
                                     ws_factory=lambda url: FakeWS(fail_after=2))
        await teeB.start()
        ridB = hubB.hub.submit("s1", "m", None)
        wsB = await await_hello(teeB, createdB, ridB)
        g0.set()
        await pump(lambda: len(wsB.sent) >= 2, "first token forwarded")
        gB.set()
        await hubB.wait_idle("s1")
        assert hubB.hub._runs["s1"].state == "finished"  # chat 主路径无异常
        assert wsB.sent[1] == {"type": "token", "text": "first"}
        typesB = [f["type"] for f in wsB.sent]
        assert typesB == ["hello", "token"]  # 断后抑制至终态，零帧
        await teeB.stop()

    asyncio.run(go())


# ── 钉 6：重连节流钉 ───────────────────────────────────────────────────────


def test_pin6_reconnect_throttle_le_1_per_sec(tmp_path):
    """断链重连尝试频率 ≤1/s（假时钟计数，扫描循环照常 20ms 空转）。"""
    async def go():
        clock = [0.0]
        gates = {n: asyncio.Event() for n in ("m1", "m2", "m3")}
        agent = FakeAgent(
            script={k: [("wait", v), ("done", {})] for k, v in gates.items()})
        hub = Hub(agent)

        def refuse(url):
            raise ConnectionRefusedError("tts down")

        tee, created, urls = make_tee(hub, tmp_path, ws_factory=refuse,
                                      clock=clock)
        await tee.start()
        hub.hub.submit("s1", "m1", None)
        await pump(lambda: len(urls) >= 1, "first connect attempt")
        gates["m1"].set()
        await hub.wait_idle("s1")
        # 假时钟未推进：扫描轮次再多也不得产生新的连接尝试
        hub.hub.submit("s1", "m2", None)
        await settle(n=120)  # ≈6 个扫描间隔（真实时间），假时钟纹丝不动
        assert len(urls) == 1
        gates["m2"].set()
        await hub.wait_idle("s1")
        # 越过 1s 窗口 → 下一次尝试放行
        clock[0] = 1.05
        hub.hub.submit("s1", "m3", None)
        await pump(lambda: len(urls) >= 2, "second attempt past throttle window")
        assert len(urls) == 2
        gates["m3"].set()
        await hub.wait_idle("s1")
        await tee.stop()

    asyncio.run(go())


# ── 钉 7：反向帧钉 ─────────────────────────────────────────────────────────


def test_pin7a_interrupted_frame_lands_jsonl(tmp_path):
    """收 interrupted{run_id,bytes_heard,char_pos,heard_text} → JSONL 落行
    （含 ts/session_id/run_id/原帧字段）。"""
    async def go():
        g = asyncio.Event()
        agent = FakeAgent(script={"m": [("wait", g), ("done", {})]})
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        ws.push({"type": "interrupted", "run_id": rid, "bytes_heard": 4800,
                 "char_pos": 3, "heard_text": "你好呀"})
        log_path = tmp_path / "tts_interrupted.jsonl"
        await pump(lambda: log_path.exists()
                   and log_path.read_text(encoding="utf-8").strip(),
                   "interrupted jsonl row")
        row = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
        assert row["session_id"] == "s1" and row["run_id"] == rid
        assert row["heard_text"] == "你好呀" and row["char_pos"] == 3
        assert row["bytes_heard"] == 4800
        assert isinstance(row["ts"], float)
        g.set()
        await hub.wait_idle("s1")
        await tee.stop()

    asyncio.run(go())


def test_pin7b_barge_in_interrupt_really_stops_run(tmp_path):
    """收 interrupt（播放器 barge_in 转发）→ runhub.stop 被调且真停
    （终态 stopped → tee 另发一帧 interrupt 告知 tts）。"""
    async def go():
        g = asyncio.Event()
        agent = FakeAgent(script={"m": [("wait", g), ("token", {"text": "x"}),
                                        ("done", {})]})
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        ws.push({"type": "interrupt", "run_id": rid})
        await pump(lambda: hub.hub._runs["s1"].state == "stopped",
                   "barge_in really stopped the run")
        # 同步点必须在「帧落地」而非 run 状态：interrupt 帧由 tee 订阅腿
        # （独立任务）在终帧广播后才置就绪——state==stopped 时它可能尚未
        # 获得循环批次（_run_once 就绪队列按固定 nready 计数，批次内新就绪
        # 项排下一轮；Windows 定时器分辨率下测试任务确定性抢跑，wait_idle
        # 首查即真零 yield 放大之）。pin7c 同款范式：泵到最后一帧为止。
        await pump(lambda: ws.sent and ws.sent[-1]["type"] == "interrupt",
                   "interrupt frame landed on the ws")
        await hub.wait_idle("s1")
        assert ws.sent[-1] == {"type": "interrupt", "run_id": rid}
        assert sum(1 for f in ws.sent if f["type"] == "interrupt") == 1
        await tee.stop()

    asyncio.run(go())


def test_pin7c_error_frame_keeps_chain_and_forwards_on(tmp_path):
    """收 error → 记日志不抛不断链：其后 token 照常转发、终帧照发。"""
    async def go():
        g = asyncio.Event()
        agent = FakeAgent(script={"m": [("wait", g), ("token", {"text": "t"}),
                                        ("done", {})]})
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        ws.push({"type": "error", "code": "bad_frame", "msg": "demo"})
        g.set()
        await pump(lambda: ws.sent and ws.sent[-1]["type"] == "run_end",
                   "chain alive: token + run_end forwarded")
        assert [f["type"] for f in ws.sent] == ["hello", "token", "run_end"]
        await hub.wait_idle("s1")
        await tee.stop()

    asyncio.run(go())


# ── 钉 8：ping/pong 钉 ─────────────────────────────────────────────────────


def test_pin8_app_layer_ping_answered_with_pong(tmp_path):
    """收应用层 {"type":"ping"} → 回 {"type":"pong"}（同一条 WS）。"""
    async def go():
        g = asyncio.Event()
        agent = FakeAgent(script={"m": [("wait", g), ("done", {})]})
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        ws.push({"type": "ping"})
        await pump(lambda: {"type": "pong"} in ws.sent, "pong reply")
        g.set()
        await hub.wait_idle("s1")
        await tee.stop()

    asyncio.run(go())


# ── 钉 9：蒸发守卫钉 ───────────────────────────────────────────────────────


def test_pin9_evaporation_guard_cancels_and_backfills_run_end(tmp_path):
    """run 从 _runs 蒸发（DELETE 会话 discard）→ 订阅任务被 cancel 且对该 WS
    补发 run_end{run_id}（服务端清场事务幂等）。"""
    async def go():
        g = asyncio.Event()
        agent = FakeAgent(script={"m": [("wait", g), ("done", {})]})
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        hub.hub.discard("s1")  # 蒸发（run 任务仍在 gate 上挂着）
        await pump(lambda: any(f["type"] == "run_end" and f["run_id"] == rid
                               for f in ws.sent),
                   "run_end backfilled for evaporated run")
        assert ws.sent[-1] == {"type": "run_end", "run_id": rid}
        await pump(lambda: rid not in tee._attaches, "attach task retired")
        g.set()
        await tee.stop()

    asyncio.run(go())


# ── 钉 10：配置钉 ──────────────────────────────────────────────────────────


def test_pin10a_load_tts_defaults_off(tmp_path):
    """缺段 = 默认关（url 缺省 6006，voice 缺省 null）。"""
    p = tmp_path / "c.yaml"
    p.write_text("server:\n  port: 9888\n", encoding="utf-8")
    cfg = load_tts(str(p))
    assert cfg.enabled is False
    assert cfg.url == "ws://127.0.0.1:6006/ws"
    assert cfg.voice is None
    # 空段 / 全键也走默认
    p.write_text("tts_tee:\n  enabled: true\n  url: wss://x:1/ws\n"
                 "  voice: koko_v2\n", encoding="utf-8")
    cfg = load_tts(str(p))
    assert (cfg.enabled, cfg.url, cfg.voice) == (True, "wss://x:1/ws", "koko_v2")


def test_pin10b_load_tts_fail_fast(tmp_path):
    """非法值 → ValueError 且文案带 tts_tee. 定位前缀（设置路由 422 定位用）。"""
    p = tmp_path / "c.yaml"
    bad_cases = [
        "tts_tee:\n  url: http://127.0.0.1:6006/ws\n",   # 非 ws(s)://
        "tts_tee:\n  url: 6006\n",                        # 非字符串
        "tts_tee:\n  voice: 'Bad Name'\n",               # 白名单不过
        "tts_tee:\n  voice: 7\n",                         # 非 null 非字符串
        "tts_tee: 42\n",                                  # 段非 mapping
        "tts_tee:\n  enabled: 'yes'\n",                   # enabled 非 bool
    ]
    for text in bad_cases:
        p.write_text(text, encoding="utf-8")
        try:
            load_tts(str(p))
            raise AssertionError(f"expected ValueError for: {text!r}")
        except ValueError as exc:
            assert "tts_tee" in str(exc), f"message lacks tts_tee. locator: {exc}"


def test_pin10c_assembly_default_off_zero_footprint(tmp_path, monkeypatch):
    """enabled=false（默认/None）时装配点零任务零连接——默认形态与现状同形。
    以 FakeTee 替身钉装配面：禁用 → 恒不构造（构造即炸）；启用 → 恰一实例
    且 startup/shutdown 各挂一次。"""
    from server.api import create_app

    calls: list = []
    instances: list = []

    class FakeTee:
        def __init__(self, runhub, **kw):
            calls.append(kw)
            self.started = self.stopped = False
            instances.append(self)

        async def start(self):
            self.started = True

        async def stop(self):
            self.stopped = True

    monkeypatch.setattr("server.routes.agent.TtsTee", FakeTee)

    # 默认（无 tts_tee 实参）与显式 enabled=false：装配零动作
    for cfg in (None, TtsTeeConfig(enabled=False)):
        app = create_app(vault_dir=tmp_path, db_conn=None, tts_tee=cfg)
        with TestClient(app) as c:
            assert c.get("/api/agent/settings").status_code == 200
        assert calls == []

    # enabled=true：startup 起、shutdown 停
    app = create_app(vault_dir=tmp_path, db_conn=None,
                     tts_tee=TtsTeeConfig(enabled=True, voice="vv"))
    with TestClient(app):
        assert len(calls) == 1 and calls[0]["voice"] == "vv"
        assert calls[0]["log_path"] == tmp_path / ".sync" / "logs" / "tts_interrupted.jsonl"
        assert len(calls) == 1  # startup 不二次构造
        assert instances[0].started is True  # startup 事件 → tee.start
    assert instances[0].stopped is True  # shutdown 事件 → tee.stop


# ── 钉 11：voice 钉 ────────────────────────────────────────────────────────


def test_pin11_voice_passthrough(tmp_path):
    """voice=null → hello 无 voice 键；voice 填名 → 透传。"""
    async def run_case(voice):
        g = asyncio.Event()
        agent = FakeAgent(script={"m": [("wait", g), ("done", {})]})
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path, voice=voice)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        g.set()
        await hub.wait_idle("s1")
        await tee.stop()
        return ws.sent[0]

    async def go():
        hello = await run_case(None)
        assert "voice" not in hello  # 省略 = tts 预置默认音色
        hello = await run_case("koko")
        assert hello["voice"] == "koko"

    asyncio.run(go())


# ── 钉 12–16：msg_end 协议增量（2026-11-30 表定稿，spec §2 映射表）──────────


def test_pin12_narration_msg_end_on_first_tool_call(tmp_path):
    """旁白行关闭：token×2 → 同批 tool_call×2 → 恰 1 帧 msg_end（合成 id
    {run_id}-n1，位置在旁白 tokens 之后），后续 token 转发继续；同 run 第二条
    旁白再遇 tool_call → -n2。"""
    async def go():
        g = asyncio.Event()
        agent = FakeAgent(script={
            "m": [("wait", g),
                  ("token", {"text": "你"}), ("token", {"text": "好"}),
                  ("tool_call", {"name": "read_doc"}),
                  ("tool_call", {"name": "search_docs"}),  # 同批：不得重发
                  ("tool_result", {"ok": True}),
                  ("token", {"text": "继续"}),
                  ("tool_call", {"name": "list_files"}),
                  ("token", {"text": "收"}),
                  ("done", {})],  # 无 message_id → done 收行不发（run_end 无键）
        })
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        g.set()
        await pump(lambda: ws.sent and ws.sent[-1]["type"] == "run_end", "run_end")
        types = [f["type"] for f in ws.sent]
        # 位置钉：n1 恰在首段旁白 tokens 之后、「继续」token 之前；n2 同构
        assert types == ["hello", "token", "token", "msg_end", "token",
                         "msg_end", "token", "run_end"]
        ends = [f for f in ws.sent if f["type"] == "msg_end"]
        assert len(ends) == 2  # 同批双 tool_call 只触发第一帧
        assert [f["msg_id"] for f in ends] == [f"{rid}-n1", f"{rid}-n2"]
        assert all(set(f.keys()) == {"type", "run_id", "msg_id"} for f in ends)
        await hub.wait_idle("s1")
        await tee.stop()

    asyncio.run(go())


def test_pin13_done_msg_end_uses_real_message_id(tmp_path):
    """done 帧带 message_id → msg_end{msg_id=真 id}，且先于 run_end；合成 id
    不得出现在这条 msg_end 上。"""
    async def go():
        g = asyncio.Event()
        mid = "ca11ab00d1e2"
        agent = FakeAgent(script={"m": [("wait", g), ("token", {"text": "n"}),
                                        ("done", {"reason": "final",
                                                  "message_id": mid})]})
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        g.set()
        await pump(lambda: ws.sent and ws.sent[-1]["type"] == "run_end", "run_end")
        types = [f["type"] for f in ws.sent]
        assert types == ["hello", "token", "msg_end", "run_end"]
        assert ws.sent[2] == {"type": "msg_end", "run_id": rid, "msg_id": mid}
        assert types.index("msg_end") < types.index("run_end")  # 帧流内顺序硬序
        await hub.wait_idle("s1")
        await tee.stop()

    asyncio.run(go())


def test_pin14_run_end_carries_last_message_id(tmp_path):
    """run_end 可选键：done 落过真 id → run_end 带 msg_id=真 id；从未有 done
    （崩溃终态）→ run_end 无 msg_id 键。"""
    async def go():
        # A：done 带 message_id → finished → run_end 带键
        gA = asyncio.Event()
        midA = "deadbeefcafe"
        agentA = FakeAgent(script={"m": [("wait", gA), ("token", {"text": "a"}),
                                         ("done", {"reason": "final",
                                                   "message_id": midA})]})
        hubA = Hub(agentA)
        teeA, createdA, _ = make_tee(hubA, tmp_path)
        ridA = hubA.hub.submit("s1", "m", None)
        wsA = await await_hello(teeA, createdA, ridA)
        gA.set()
        await pump(lambda: wsA.sent and wsA.sent[-1]["type"] == "run_end",
                   "run_end A")
        assert wsA.sent[-1] == {"type": "run_end", "run_id": ridA, "msg_id": midA}
        await hubA.wait_idle("s1")
        await teeA.stop()

        # B：崩溃终态无 done → run_end 无 msg_id 键
        gB = asyncio.Event()
        agentB = FakeAgent(script={"m": [("wait", gB),
                                         ("raise", RuntimeError("boom"))]})
        hubB = Hub(agentB)
        teeB, createdB, _ = make_tee(hubB, tmp_path)
        ridB = hubB.hub.submit("s1", "m", None)
        wsB = await await_hello(teeB, createdB, ridB)
        gB.set()
        await pump(lambda: wsB.sent and wsB.sent[-1]["type"] == "run_end",
                   "run_end B")
        assert wsB.sent[-1] == {"type": "run_end", "run_id": ridB}  # 键省略
        await teeB.stop()

    asyncio.run(go())


def test_pin15_interrupt_carries_partial_message_id(tmp_path):
    """stopped 终态 → interrupt 帧带 msg_id=agent.last_partial_message_id
    （取消 unwind 期盖的行身份戳）；戳为 None / 读戳面抛错 → 键省略（fail-open）。"""
    class StampingAgent(FakeAgent):
        """仿 runtime._append_partial：取消 unwind 期给 agent 盖中断轮身份戳。"""

        def __init__(self, stamp, **kw):
            super().__init__(**kw)
            self._stamp = stamp

        async def chat(self, message, **kwargs):
            try:
                async for ev in super().chat(message, **kwargs):
                    yield ev
            except asyncio.CancelledError:
                self.last_partial_message_id = self._stamp
                raise

    async def go():
        # A：盖了戳 → interrupt 帧带真 id
        g = asyncio.Event()
        stamp = "ab12cd34ef56"
        agent = StampingAgent(stamp, script={"m": [("wait", g)]})
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        ws.push({"type": "interrupt", "run_id": rid})
        await pump(lambda: hub.hub._runs["s1"].state == "stopped", "stopped")
        await pump(lambda: any(f["type"] == "interrupt" for f in ws.sent),
                   "interrupt frame")
        assert ws.sent[-1] == {"type": "interrupt", "run_id": rid, "msg_id": stamp}
        await tee.stop()

        # B：戳恒 None（普通 agent，runhub 开跑清零即此形）→ 无键
        gB = asyncio.Event()
        agentB = FakeAgent(script={"m": [("wait", gB)]})
        hubB = Hub(agentB)
        teeB, createdB, _ = make_tee(hubB, tmp_path)
        ridB = hubB.hub.submit("s1", "m", None)
        wsB = await await_hello(teeB, createdB, ridB)
        wsB.push({"type": "interrupt", "run_id": ridB})
        await pump(lambda: hubB.hub._runs["s1"].state == "stopped", "stopped B")
        await pump(lambda: any(f["type"] == "interrupt" for f in wsB.sent),
                   "interrupt B")
        assert wsB.sent[-1] == {"type": "interrupt", "run_id": ridB}  # 键省略
        await teeB.stop()

        # C：读戳面异常（_get_agent 炸）/属性缺失 → fail-open 得 None
        class BoomHub:
            _runs = {}

            def _get_agent(self, sid):
                raise RuntimeError("agent cache gone")

        teeC = TtsTee(BoomHub(), url="ws://127.0.0.1:6006/ws",
                      log_path=tmp_path / "c.jsonl")
        assert teeC._partial_msg_id("s9") is None

        class Bare:
            pass

        class BareHub:
            _runs = {}

            def _get_agent(self, sid):
                return Bare()

        teeD = TtsTee(BareHub(), url="ws://127.0.0.1:6006/ws",
                      log_path=tmp_path / "d.jsonl")
        assert teeD._partial_msg_id("s9") is None

    asyncio.run(go())


def test_pin16_interrupted_echo_keeps_msg_id(tmp_path):
    """反向帧 interrupted 带 msg_id（tts 侧 echo 的 tee 出站帧身份）→ 全帧透收
    JSONL，msg_id 随行落盘（零代码覆盖，钉的是透收契约）。"""
    async def go():
        g = asyncio.Event()
        agent = FakeAgent(script={"m": [("wait", g), ("done", {})]})
        hub = Hub(agent)
        tee, created, _ = make_tee(hub, tmp_path)
        rid = hub.hub.submit("s1", "m", None)
        ws = await await_hello(tee, created, rid)
        ws.push({"type": "interrupted", "run_id": rid, "msg_id": "ff00ee11dd22",
                 "bytes_heard": 4800, "char_pos": 3, "heard_text": "你好呀"})
        log_path = tmp_path / "tts_interrupted.jsonl"
        await pump(lambda: log_path.exists()
                   and log_path.read_text(encoding="utf-8").strip(),
                   "interrupted jsonl row")
        row = json.loads(log_path.read_text(encoding="utf-8").splitlines()[0])
        assert row["msg_id"] == "ff00ee11dd22"
        assert row["run_id"] == rid and row["heard_text"] == "你好呀"
        g.set()
        await hub.wait_idle("s1")
        await tee.stop()

    asyncio.run(go())
