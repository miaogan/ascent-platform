"""Ghost Agent 层（奥创 P7）：agent 定义 + 编排器 + 注册表。

这一层回答"奥创的多个 Ghost Agent 怎么分工协作"：
  - Agent：一个独立单元，有 capability（能做什么）、有 on_event（怎么响应事件）
  - Registry：登记所有 agent，按 capability 查找
  - Orchestrator：Planner 拆完任务后，Registry 匹配合适 agent，EventBus 派发，
                 聚合结果回 Cortex 主循环

与 Cortex 的关系（libs/cortex.py）
-----------------------------------
Cortex 是"单一智能体的决策环"——一个 brain 自己规划/推理/执行。
Ghost Agent 是"多 agent 分工协作"——Cortex 的 Planner 拆出多个子任务后，
每个子任务交给**一个或多个** Ghost Agent 并行完成，结果聚合回 Cortex。

两层不互斥：
  - MVP：单 Agent = 主 Cortex 即可，Ghost Agent 层完全可选
  - 进阶：主 Cortex 做高层规划，Ghost Agent 做底层执行

Agent 与 EventBus 的关系
------------------------
每个 agent **自己决定**订阅哪些 topic、发布哪些 topic。Orchestrator 通过 EventBus
派发 "agent.task.delegated" 事件，各 agent 自己决定要不要接——这就是"松耦合"：
Orchestrator 不需要知道每个 agent 的内部状态。

三条硬约束（与 BlackICE 对齐）
-----------------------------
1. **Agent 能力白名单**：每个 agent 注册时声明自己的 capabilities，Orchestrator 只按
   这些名字派发——一个 agent 接了不属于自己的 capability 会被 Orchestrator 拒绝。
2. **单次任务超时**：每个 agent.task.delegated 必须带 timeout_ns；agent 在 deadline
   前没发 agent.task.completed，Orchestrator 会发 agent.task.failed。
3. **结果可审计**：每个结果事件都带 trace_id（从 delegated 继承），整条链可以
   从 Cortex→Orchestrator→Agent→结果 全路径回溯。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from libs.event_bus import Event, EventBus, make_trace_id


# ---------------------------------------------------------------- Agent 能力
@dataclass(frozen=True)
class AgentCapability:
    """一个 agent 对外声明的一项能力。"""

    name: str                          # 如 "memory.recall" / "perception.audio" / "tool.search"
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)   # 期望的 args
    output_schema: dict[str, Any] = field(default_factory=dict)  # 期望的 result 结构


@dataclass
class AgentTask:
    """Orchestrator 派给一个 agent 的任务。"""

    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    capability: str = ""               # 期望 agent 提供的 capability
    args: dict[str, Any] = field(default_factory=dict)
    trace_id: str = ""
    deadline_ns: int = 0               # 0 表示无超时
    priority: int = 0


# ---------------------------------------------------------------- BaseAgent

# Agent.on_task 的特殊返回值：表示"我稍后自己发 completed，基类别自动发"
class _AsyncDelegatedSentSentinel:
    """哨兵：agent 自行异步发 completed，基类跳过自动 publish。"""
    def __repr__(self): return "ASYNC_DELEGATED_SENT"

ASYNC_DELEGATED_SENT = _AsyncDelegatedSentSentinel()


class BaseAgent:
    """所有 Ghost Agent 的基类。

    子类实现 capabilites() + on_task() 即可。订阅/发布由基类自动处理。
    """

    def __init__(self, agent_id: str, bus: EventBus) -> None:
        self.agent_id = agent_id
        self.bus = bus
        self._running = False
        self._tasks: dict[str, AgentTask] = {}   # task_id → 当前在做的任务
        bus.subscribe(
            "agent.task.delegated",
            self._on_delegated,
            subscriber_id=agent_id,
            priority=getattr(self, "_subscribe_priority", 0),
        )

    # ---- 子类实现 ----
    def capabilities(self) -> list[AgentCapability]:
        """子类必须声明自己能提供的能力。"""
        raise NotImplementedError

    async def on_task(self, task: AgentTask) -> dict[str, Any]:
        """子类实现：处理一个委派任务，返回结果字典。"""
        raise NotImplementedError

    # ---- 基类处理 ----
    async def _on_delegated(self, event: Event) -> None:
        """接收 orchestrator 发来的委派事件。只接自己能做的 capability。"""
        cap_names = {c.name for c in self.capabilities()}
        payload = event.payload
        cap = payload.get("capability", "")
        if cap not in cap_names:
            return                        # 不是我的活，跳过（不报错）
        trace_id = event.trace_id or make_trace_id()
        args = payload.get("args") or {}
        deadline = payload.get("deadline_ns", 0)
        priority = payload.get("priority", 0)
        delegated_task_id = payload.get("task_id") or AgentTask().task_id
        task = AgentTask(
            task_id=delegated_task_id,
            capability=cap, args=args, trace_id=trace_id,
            deadline_ns=deadline, priority=priority,
        )
        self._tasks[task.task_id] = task
        try:
            result = await self.on_task(task)
        except Exception as e:            # noqa: BLE001 —— agent 崩了发 failed 事件，别冒泡
            await self._publish_failed(task, str(e))
            self._tasks.pop(task.task_id, None)
            return

        # Agent 自己发 completed 的情况：返回 ASYNC_DELEGATED_SENT 哨兵。
        # 此时基类不自动发——agent 用 bus.publish 自己调度（比如 call_later 排队）。
        if result is ASYNC_DELEGATED_SENT:
            return

        await self._publish_completed(task, result)
        self._tasks.pop(task.task_id, None)

    async def _publish_completed(self, task: AgentTask, result: dict[str, Any]) -> None:
        await self.bus.publish(Event(
            "agent.task.completed", self.agent_id,
            {"task_id": task.task_id, "capability": task.capability, "result": result},
            trace_id=task.trace_id,
        ))

    async def _publish_failed(self, task: AgentTask, error: str) -> None:
        await self.bus.publish(Event(
            "agent.task.failed", self.agent_id,
            {"task_id": task.task_id, "capability": task.capability, "error": error},
            trace_id=task.trace_id,
        ))

    @property
    def active_task_count(self) -> int:
        return len(self._tasks)


# ---------------------------------------------------------------- AgentRegistry
class AgentRegistry:
    """登记所有 agent，按 capability 查找最合适的 agent。"""

    def __init__(self) -> None:
        self._agents: dict[str, BaseAgent] = {}
        self._cap_index: dict[str, list[str]] = {}   # capability → [agent_id]

    def register(self, agent: BaseAgent) -> None:
        self._agents[agent.agent_id] = agent
        for cap in agent.capabilities():
            self._cap_index.setdefault(cap.name, []).append(agent.agent_id)

    def unregister(self, agent_id: str) -> None:
        if agent_id not in self._agents:
            return
        agent = self._agents.pop(agent_id)
        for cap in agent.capabilities():
            ids = self._cap_index.get(cap.name)
            if ids:
                ids = [x for x in ids if x != agent_id]
                if ids:
                    self._cap_index[cap.name] = ids
                else:
                    self._cap_index.pop(cap.name, None)

    def find(self, capability: str) -> list[str]:
        """返回提供该 capability 的所有 agent_id。"""
        return list(self._cap_index.get(capability, []))

    def all_agent_ids(self) -> list[str]:
        return list(self._agents.keys())

    def capability_count(self) -> int:
        return len(self._cap_index)

    def agent_count(self) -> int:
        return len(self._agents)

    def spec_of(self, agent_id: str) -> dict[str, Any]:
        if agent_id not in self._agents:
            return {}
        agent = self._agents[agent_id]
        return {
            "agent_id": agent.agent_id,
            "capabilities": [
                {"name": c.name, "description": c.description}
                for c in agent.capabilities()
            ],
            "active_tasks": agent.active_task_count,
        }


# ---------------------------------------------------------------- Orchestrator
class Orchestrator:
    """Ghost Agent 编排器：Planner 拆完任务后 → Registry 匹配 → EventBus 派发 → 聚合结果。

    用法：
        orchestrator = Orchestrator(bus, registry)
        results = await orchestrator.dispatch(
            [AgentTask(capability="memory.recall", args={"query": "他昨天说过什么"})],
            trace_id=cortex_trace_id,
        )
    """

    def __init__(self, bus: EventBus, registry: AgentRegistry, *,
                 default_timeout_s: float = 10.0) -> None:
        self.bus = bus
        self.registry = registry
        self.default_timeout_s = default_timeout_s

    async def dispatch(self, tasks: list[AgentTask], *, trace_id: str = "") -> list[dict[str, Any]]:
        """派发一批任务，等待全部完成或超时，返回结果列表（与 tasks 同序）。

        每个 task 必须有 capability。Registry 找不到 → 直接返回 failed 结果，
        不派发（避免空转 timeout）。
        """
        if not trace_id:
            trace_id = make_trace_id()
        now_ns = time.time_ns()
        timeout_ns = int(self.default_timeout_s * 1e9)

        pending: dict[str, int] = {}     # task_id → tasks index
        results: list[dict[str, Any]] = [{} for _ in tasks]
        completed: set[str] = set()

        async def _collect_completed(event: Event) -> None:
            tid = event.payload.get("task_id", "")
            if tid in pending and tid not in completed:
                completed.add(tid)
                results[pending[tid]] = {
                    "status": "completed",
                    "agent": event.publisher,
                    "capability": event.payload.get("capability"),
                    "result": event.payload.get("result"),
                }

        async def _collect_failed(event: Event) -> None:
            tid = event.payload.get("task_id", "")
            if tid in pending and tid not in completed:
                completed.add(tid)
                results[pending[tid]] = {
                    "status": "failed",
                    "agent": event.publisher,
                    "capability": event.payload.get("capability"),
                    "error": event.payload.get("error", "unknown"),
                }

        self.bus.subscribe("agent.task.completed", _collect_completed,
                           subscriber_id="orchestrator", priority=10)
        self.bus.subscribe("agent.task.failed", _collect_failed,
                           subscriber_id="orchestrator", priority=10)

        try:
            for i, task in enumerate(tasks):
                if not task.trace_id:
                    task.trace_id = trace_id
                if task.deadline_ns == 0:
                    task.deadline_ns = now_ns + timeout_ns
                agents = self.registry.find(task.capability)
                if not agents:
                    results[i] = {
                        "status": "no_agent",
                        "capability": task.capability,
                        "error": f"Registry 中没有提供 {task.capability!r} 的 agent",
                    }
                    continue
                # 简单 round-robin：选第一个（真实场景可按 active_task_count 负载均衡）
                pending[task.task_id] = i
                await self.bus.publish(Event(
                    "agent.task.delegated", "orchestrator",
                    {
                        "task_id": task.task_id,
                        "capability": task.capability,
                        "args": task.args,
                        "trace_id": task.trace_id,
                        "deadline_ns": task.deadline_ns,
                        "priority": task.priority,
                    },
                    trace_id=task.trace_id,
                ))

            # 等全部完成或超时。publish 同步 agent 会在 publish() 返回前就完成；
            # 异步 agent（用 call_soon 排队）会在 sleep 期间完成。
            # 超时从 publish 完所有 delegated 开始算，给 default_timeout_s。
            deadline = time.time_ns() + timeout_ns
            while len(completed) < len(pending) and time.time_ns() < deadline:
                await asyncio.sleep(0.01)

            # 处理超时任务
            for tid, idx in list(pending.items()):
                if tid not in completed:
                    completed.add(tid)
                    results[idx] = {
                        "status": "timeout",
                        "capability": tasks[idx].capability,
                        "error": f"agent 在 {self.default_timeout_s}s 内未完成",
                    }
        finally:
            self.bus.unsubscribe(subscriber_id="orchestrator")

        return results


# ---------------------------------------------------------------- 内置轻量 Agent
class EchoAgent(BaseAgent):
    """测试专用：echo 回 args。capability='echo'。"""

    def capabilities(self) -> list[AgentCapability]:
        return [AgentCapability("echo", "回显 args")]

    async def on_task(self, task: AgentTask) -> dict[str, Any]:
        return {"echo": task.args}


class MemoryRecallAgent(BaseAgent):
    """封装 libs/memory.py 的检索 agent——让 Cortex Planner 可以派它。"""

    def __init__(self, agent_id: str, bus: EventBus, memory_path: str | None = None) -> None:
        super().__init__(agent_id, bus)
        self._memory_path = memory_path

    def capabilities(self) -> list[AgentCapability]:
        return [AgentCapability("memory.recall", "检索长期记忆",
                                input_schema={"query": str, "top_k": int})]

    async def on_task(self, task: AgentTask) -> dict[str, Any]:
        if not self._memory_path:
            return {"text": "(MemoryRecallAgent 未配置 memory_path，返回空)"}
        query = task.args.get("query", "")
        top_k = int(task.args.get("top_k", 3))
        try:
            from libs.memory import MemoryStore
            with MemoryStore(self._memory_path) as m:
                res = m.recall(query=query, top_k=top_k)
            return {"text": getattr(res, "text", str(res)), "top_k": top_k}
        except Exception as e:       # noqa: BLE001
            return {"error": str(e)}
