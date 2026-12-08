"""Ghost Agent 事件总线（奥创 P7）：进程内 pub/sub + 可选跨进程桥接。

为什么要单独一个 EventBus
------------------------
Cortex 是单一智能体的决策环，但奥创感的下一步是 Ghost Agent 层：
**多个 agent 分工协作**（感知 agent / 检索 agent / 工具 agent / 记忆 agent / 反思 agent），
之间靠事件通知，不靠互相 import。这个总线就是它们通信的底座。

设计取舍（与 contracts.py 的关系）
----------------------------------
contracts.py 管的是"数据面"（摄像头帧/音频块/队列 topic）——这些带 pts_ns、走
shm/mp.Queue、硬约束容量与时序。EventBus 管的是"控制面"（一个 agent 完成了、一个
agent 崩了、需要派活、需要结果）——这些**不带时序约束**、**量极小**、**可以丢**。

两条总线的物理差异：
  contracts 数据面 → mp.Queue / shm，按容量限、按 pts 保序
  EventBus 控制面  → asyncio 本地 + mp.Queue 桥，不做容量硬限，按优先级排

支持两种运行模式
----------------
1. **单进程多 agent**：纯 asyncio，无外部依赖，99% 场景用这个。
2. **跨进程桥接**（可选）：EventBus 内部起一个 mp.Queue 桥接收发，
   每个进程持有 EventBusClient（asyncio 本地队列 + 一个后台线程从 mp.Queue 转发）。
   这个桥接层**不在 MVP 必须**——先跑单进程，跨进程等真需要再加。

三条硬约束（与 BlackICE 对齐）
-----------------------------
1. 所有事件必须带 publisher（agent id）——拒绝无源头事件
2. 所有事件必须带 trace_id——与 cortex.py 的审计链打通
3. 总线本身不做任何业务判断——只转发、不路由、不缓存（除了可选的 replay buffer）
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

# ---------------------------------------------------------------- 事件模型
@dataclass
class Event:
    """Ghost Agent 层的统一事件包。"""

    topic: str                         # 形如 "agent.task.completed" / "perception.audio_chunk"
    publisher: str                     # 发起者 agent id（必须）
    payload: dict[str, Any]            # 任意 JSON 可序列化内容
    trace_id: str = ""                 # 链追踪，打通 cortex 审计
    priority: int = 0                  # 越大越先派发（0=普通，10=紧急）
    ts_ns: int = field(default_factory=lambda: time.time_ns())
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def with_trace(self, trace_id: str) -> "Event":
        """链式绑定 trace_id——方便 publisher 在发起时就挂链。"""
        self.trace_id = trace_id
        return self


# ---------------------------------------------------------------- 订阅者
Handler = Callable[[Event], Any]


@dataclass
class Subscription:
    """一次订阅。pattern 支持 'agent.*' 通配——用 fnmatch，不做 regex 避免复杂。"""

    pattern: str
    handler: Handler
    subscriber_id: str = ""
    priority: int = 0                  # 订阅者执行顺序（越大越先跑）
    filter_fn: Callable[[Event], bool] | None = None  # 可选额外过滤


# ---------------------------------------------------------------- EventBus 本体
class EventBus:
    """进程内 pub/sub 总线。纯 asyncio，零大依赖。

    典型用法：
        bus = EventBus()
        bus.subscribe("agent.task.*", my_handler, subscriber_id="task-aggregator")
        await bus.publish(Event("agent.task.completed", "planner", {"task_id": "t1", "result": ...}))

    可选 replay buffer（``max_replay``）：把最近 N 条事件存下来，
    新订阅者可以 ``subscribe_with_replay`` 拿到历史——这对 agent 冷启动时补上下文有用。
    """

    def __init__(self, *, max_replay: int = 0) -> None:
        self._subs: list[Subscription] = []
        self._lock = asyncio.Lock()
        self._replay: list[Event] = []
        self._max_replay = max_replay

    # -------- 订阅 --------
    def subscribe(self, pattern: str, handler: Handler, *,
                  subscriber_id: str = "", priority: int = 0,
                  filter_fn: Callable[[Event], bool] | None = None) -> None:
        self._subs.append(Subscription(
            pattern=pattern, handler=handler,
            subscriber_id=subscriber_id, priority=priority, filter_fn=filter_fn,
        ))

    def unsubscribe(self, pattern: str | None = None, subscriber_id: str | None = None) -> int:
        """取消订阅。返回实际删除的条数。不给参数=清空全部。"""
        before = len(self._subs)
        if pattern is None and subscriber_id is None:
            self._subs.clear()
        else:
            self._subs = [
                s for s in self._subs
                if not (
                    (pattern is None or s.pattern == pattern)
                    and (subscriber_id is None or s.subscriber_id == subscriber_id)
                )
            ]
        return before - len(self._subs)

    def matching_subscribers(self, topic: str) -> list[Subscription]:
        """返回所有 pattern 匹配 topic 的订阅者（按 priority 降序）。"""
        import fnmatch
        matched = [s for s in self._subs if fnmatch.fnmatch(topic, s.pattern)]
        matched.sort(key=lambda s: s.priority, reverse=True)
        return matched

    # -------- 发布 --------
    async def publish(self, event: Event) -> list[Any]:
        """派发事件给所有匹配订阅者。返回各 handler 的结果列表（异常被捕获并返回 None）。"""
        if not event.publisher:
            raise ValueError("Event.publisher 不能为空（事件必须有源头）")
        if not event.trace_id:
            event.trace_id = uuid.uuid4().hex[:16]

        self._store_replay(event)
        subs = self.matching_subscribers(event.topic)
        results: list[Any] = []
        for sub in subs:
            if sub.filter_fn and not sub.filter_fn(event):
                continue
            try:
                coro = sub.handler(event)
                if asyncio.iscoroutine(coro):
                    r = await coro
                else:
                    r = coro
            except Exception:           # noqa: BLE001 —— 一个 handler 挂了不能杀整条总线
                r = None
            results.append(r)
        return results

    def publish_sync(self, event: Event) -> list[Any]:
        """同步版本——用于非 asyncio 上下文化（比如 ThreadPoolExecutor 回调里）。

        注意：如果当前没有 running loop，会临时起一个；如果有但被占用，会用
        ``loop.call_soon_threadsafe`` + Future 等待。大多数 Ghost Agent 调度走
        asyncio，同步版本只给底层桥接用。
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.publish(event))

        future: asyncio.Future = loop.create_future()

        def _runner():
            asyncio.ensure_future(self.publish(event)).add_done_callback(
                lambda f: future.set_result(f.result())
            )

        loop.call_soon_threadsafe(_runner)
        return future.result(timeout=5.0)

    # -------- replay --------
    def _store_replay(self, event: Event) -> None:
        if self._max_replay <= 0:
            return
        self._replay.append(event)
        if len(self._replay) > self._max_replay:
            self._replay = self._replay[-self._max_replay:]

    def replay(self, pattern: str | None = None) -> list[Event]:
        """返回 replay buffer 中 pattern 匹配的事件（按时间升序）。"""
        if pattern is None:
            return list(self._replay)
        import fnmatch
        return [e for e in self._replay if fnmatch.fnmatch(e.topic, pattern)]

    def replay_last(self, n: int, pattern: str | None = None) -> list[Event]:
        events = self.replay(pattern)
        return events[-n:]

    # -------- 状态 --------
    def subscription_count(self) -> int:
        return len(self._subs)

    def replay_count(self) -> int:
        return len(self._replay)


# ---------------------------------------------------------------- 便捷构造
def make_trace_id() -> str:
    """与 cortex.py 的审计链格式一致的 trace_id。"""
    return uuid.uuid4().hex[:16]
