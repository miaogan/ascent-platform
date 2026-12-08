"""Cortex 认知核心（合并奥创 Cortex 设计 + backend 人格/记忆/反思）。

这是「模拟人类进行对话的智能体」的决策环——把奥创的 Planner → Reasoner → Dispatcher
→ Reflector 四态状态机，落到 backend 已有的 persona / memory / reflect 资产上。

为什么叫 Cortex：奥创设计里的 Cortex 是 ULTRON 的大脑，负责规划、推理、反思；
而 backend 的人格内核（L1–L5）提供了"它是谁"的硬边界。两者合起来就是"有边界的自治决策"。

四态状态机（mermaid 图在 __main__ docstring 里）：

    Planning  ──任务分解──▶  Reasoning
         ▲                     │
         │                     ▼
     Reflecting ◀──评估结果──  Action ──执行──▶（工具/TTS）

设计要点
--------
1. **纯 Python、零大依赖**：状态机本身不碰 LLM，只暴露 Reasoner 接口；HeuristicReasoner
   是零依赖降级，LLMReasoner 是 OpenAI 兼容封装（与 libs/reflect.py 风格一致）。
2. **三问三约束**：继承 backend 的三条硬约束（不编造未发生对话 / 隐私一律不记 /
   幅度受限），新增奥创的 BlackICE 护栏（风险分级 + 工具白名单 + 审计留痕）。
3. **可插拔 Reasoner**：默认 HeuristicReasoner（零依赖跑通闭环），可切 LLM；失败自动回退。
4. **审计**：每次状态迁移 + 每次工具调用都带 trace_id，写入 memory_audit 或独立 cortex_audit。

与 dialogue/main.py 的关系：dialogue 是"流式语音对话管线"（ASR→LLM→TTS），
Cortex 是"自治决策环"（目标→子任务→工具→评估→下一轮）。两者可以并存：
dialogue 做普通问答，Cortex 做复合任务 / 工具调用。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import logging
import ssl
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

log = logging.getLogger("cortex")


def _run_blocking(coro):
    """在同步上下文里跑一个协程。

    Cortex.run() 是同步的（由对话 worker 线程调用），而 Ghost Agent 的
    Orchestrator.dispatch() 是 async 的。没有 running loop 时直接 asyncio.run；
    已有 running loop（比如 Cortex 被 async 上层调用）时不能嵌套 asyncio.run，
    就另起一个守护线程跑独立事件循环，避免 ""coroutine was never awaited"" 或
    死锁。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: dict[str, Any] = {}

    def _worker() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:      # noqa: BLE001 —— 原样带回主线程重抛
            box["error"] = exc

    th = threading.Thread(target=_worker, name="cortex-orchestrator", daemon=True)
    th.start()
    th.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


# ================================================================ 状态机
class CortexState(str, Enum):
    PLANNING = "planning"
    REASONING = "reasoning"
    ACTION = "action"
    REFLECTING = "reflecting"


class ActionStatus(str, Enum):
    OK = "ok"
    TOOL_BLOCKED = "tool_blocked"
    TOOL_ERROR = "tool_error"
    NO_TOOL_NEEDED = "no_tool_needed"
    FAILED_RETRY = "failed_retry"
    FAILED_TERMINAL = "failed_terminal"


class RiskLevel(str, Enum):
    """奥创 BlackICE 风险分级（纯 str Enum，支持数值比较）。

    风险等级：LOW（只读） < MEDIUM（受控写） < HIGH（危险/网络外发） < BLOCKED（硬拦截）。
    用 ``_RANK`` 做数值比较，保持 .name / .value 可读。
    """
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    BLOCKED = "blocked"

    def rank(self) -> int:
        return _RISK_RANK[self.value]

    def __lt__(self, other: "RiskLevel") -> bool:
        return self.rank() < other.rank()

    def __le__(self, other: "RiskLevel") -> bool:
        return self.rank() <= other.rank()

    def __gt__(self, other: "RiskLevel") -> bool:
        return self.rank() > other.rank()

    def __ge__(self, other: "RiskLevel") -> bool:
        return self.rank() >= other.rank()


_RISK_RANK: dict[str, int] = {"low": 0, "medium": 1, "high": 2, "blocked": 3}


# ================================================================ 数据模型
@dataclass
class ToolCall:
    """奥创 ActionRequest：reasoner 产出的一次工具调用请求。"""
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    task_id: str = ""
    risk_level: RiskLevel = RiskLevel.LOW

    def fingerprint(self) -> str:
        h = hashlib.sha256()
        h.update(self.tool.encode())
        h.update(json.dumps(self.args, sort_keys=True, default=str).encode())
        return h.hexdigest()[:16]


@dataclass
class SubTask:
    """Planner 产出的子任务 DAG 节点。"""
    id: str
    description: str
    depends_on: tuple[str, ...] = ()
    goal: str = ""
    # 可选：该子任务若声明了 capability，且 Cortex 挂了 Orchestrator，
    # 就交给对应的 Ghost Agent 执行（见 Cortex.run 的 Planning 段）。
    capability: str = ""


@dataclass
class CortexContext:
    """每轮 Cortex 循环共享的上下文（类似 LangGraph 的 state）。"""
    trace_id: str
    user_input: str
    goal: str = ""
    subtasks: list[SubTask] = field(default_factory=list)
    current_task: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    results: dict[str, Any] = field(default_factory=dict)
    messages: list[dict[str, str]] = field(default_factory=list)   # 给 LLM 的对话历史
    state: CortexState = CortexState.PLANNING
    retry_count: int = 0
    max_retries: int = 2
    # 现场选人：显式指定本轮用哪份人格（persona_id）。None = 回退全局激活指针（缺省兜底）。
    persona_id: str | None = None
    # 该人格所属团队——memory.recall 的三路检索要用（私密 ∪ 团队 ∪ 全局）。
    team_id: str | None = None


@dataclass
class CortexResult:
    status: ActionStatus
    response_text: str = ""          # 要回给用户的话
    tool_outputs: list[dict[str, Any]] = field(default_factory=list)
    audit_log: list[dict[str, Any]] = field(default_factory=list)
    elapsed_ms: float = 0.0


# ================================================================ 工具注册 + BlackICE
@dataclass
class ToolSpec:
    """工具注册表条目——BlackICE 审查的依据。"""
    name: str
    risk: RiskLevel
    description: str = ""
    handler: Callable | None = None    # 真正的执行函数（None 表示未实现，会被拦截）
    schema: dict[str, Any] = field(default_factory=dict)


class BlackICE:
    """奥创安全护栏：风险分级 + 工具白名单 + 策略引擎。

    简化实现（零依赖）：白名单 + 风险阈值 + 审计。复杂 OPA 策略热更新可留作后续。
    """

    def __init__(self, *, max_risk: RiskLevel = RiskLevel.MEDIUM,
                 allow_network: bool = False, extra_block_tools: tuple[str, ...] = ()) -> None:
        self.max_risk = max_risk
        self.allow_network = allow_network
        self._extra_block = set(extra_block_tools)

    def audit_decision(self, tool: ToolSpec, call: ToolCall, ctx: CortexContext,
                       *, reason: str = "") -> dict[str, Any]:
        return {
            "trace_id": ctx.trace_id,
            "tool": call.tool,
            "fingerprint": call.fingerprint(),
            "actor": "cortex",
            "risk": tool.risk.name.lower(),
            "decision": "pass",
            "reason": reason,
            "ts": int(time.time() * 1000),
        }

    def review(self, tool: ToolSpec | None, call: ToolCall,
              ctx: CortexContext) -> tuple[bool, str, dict[str, Any]]:
        """返回 (放行, 原因, 审计条目)。"""
        if call.tool in self._extra_block:
            audit = self.audit_decision(tool or ToolSpec(call.tool, RiskLevel.BLOCKED,
                                                        "blocked_by_extra"),
                                        call, ctx, reason="extra_blocklist")
            audit["decision"] = "block"
            return False, "在 extra_block_tools 里", audit
        if tool is None:
            audit = self.audit_decision(ToolSpec(call.tool, RiskLevel.BLOCKED, "unknown_tool"),
                                        call, ctx, reason="not_registered")
            audit["decision"] = "block"
            return False, f"工具 {call.tool!r} 未注册", audit
        if tool.handler is None:
            audit = self.audit_decision(tool, call, ctx, reason="not_implemented")
            audit["decision"] = "block"
            return False, f"工具 {call.tool!r} 已注册但未实现 handler", audit
        if tool.risk > self.max_risk:
            audit = self.audit_decision(tool, call, ctx,
                                        reason=f"risk_exceeds_max({tool.risk.value}>{self.max_risk.value})")
            audit["decision"] = "block"
            return False, f"风险等级 {tool.risk.value} 超过上限 {self.max_risk.value}", audit
        if "network" in tool.name.lower() and not self.allow_network:
            audit = self.audit_decision(tool, call, ctx, reason="network_blocked")
            audit["decision"] = "block"
            return False, "网络调用未在 allow_network 里打开", audit
        audit = self.audit_decision(tool, call, ctx)
        return True, "ok", audit


class ToolGateway:
    """工具网关：注册表 + 路由执行 + BlackICE 审查。

    ``memory_path`` 传进来后，``memory.recall`` 工具会调 libs/memory.py 的真实检索。
    不传就是 stub（可单测）。
    """

    def __init__(self, blackice: BlackICE | None = None, *,
                 memory_path: str | None = None,
                 store_getter: Callable[[], Any] | None = None,
                 allowed_roots: tuple | None = None,
                 knowledge_search: Callable[..., Any] | None = None) -> None:
        from libs.tools import make_tool_handlers   # 延迟 import 防循环依赖
        self._registry: dict[str, ToolSpec] = {}
        self._blackice = blackice or BlackICE()
        tool_h = make_tool_handlers(allowed_roots=allowed_roots,
                                    allow_network=self._blackice.allow_network)
        # 内置白名单工具——echo / memory.recall 始终可用
        self.register(ToolSpec("echo", RiskLevel.LOW, "回显 args 里的 text",
                               handler=lambda text="": f"echo: {text}"))
        self.register(ToolSpec("memory.recall", RiskLevel.LOW,
                               "检索长期记忆",
                               handler=self._make_memory_recall_handler(
                                   memory_path, store_getter)))
        if knowledge_search is not None:
            self.register(ToolSpec(
                "knowledge.search", RiskLevel.LOW, "检索 NexusFlow 知识库",
                handler=knowledge_search,
            ))
        # 真实 handler：file.read / file.write / calendar 始终可用；network.search 默认 stub
        self.register(ToolSpec("file.read", RiskLevel.LOW, "只读文件",
                               handler=tool_h["file.read"]))
        self.register(ToolSpec("file.write", RiskLevel.MEDIUM, "写工作区内文件",
                               handler=tool_h["file.write"]))
        self.register(ToolSpec("calendar.now", RiskLevel.LOW, "返回当前时间",
                               handler=tool_h["calendar.now"]))
        self.register(ToolSpec("calendar.diff", RiskLevel.LOW,
                               "计算时间偏移（如 3 小时后）",
                               handler=tool_h["calendar.diff"]))
        self.register(ToolSpec("network.search", RiskLevel.HIGH, "联网搜索",
                               handler=tool_h["network.search"]))

    @staticmethod
    def _make_memory_recall_handler(memory_path: str | None,
                                    store_getter: Callable[[], Any] | None = None):
        """延迟构造 handler——避免 cortex.py 在 import 时就拉 sqlite 连接。

        人格隔离：handler 标记 ``wants_ctx``，由 ``execute()`` 把本轮 CortexContext
        注入进来，召回据此按 persona_id/team_id 三路收窄（私密 ∪ 团队 ∪ 全局）。
        不注入上下文时退回全库检索，与本轮改造前行为一致，老调用方无感。

        ``store_getter`` 给的是「服务进程正在用的那个记忆库」——不传才自己开
        sqlite。API 进程传 ``_mem()`，避免 chat 走 sqlite、/memory/* 走 PG 的分叉。
        """
        if not memory_path and store_getter is None:
            return None

        def _recall(query: str, top_k: int = 3, *, _ctx=None) -> str:
            try:
                pid = getattr(_ctx, "persona_id", None) if _ctx is not None else None
                tid = getattr(_ctx, "team_id", None) if _ctx is not None else None
                scope = {"persona_id": pid, "team_id": tid} if (pid or tid) else {}
                if store_getter is not None:
                    res = store_getter().recall(query=query, top_k=top_k, **scope)
                else:
                    from libs.memory import MemoryStore
                    with MemoryStore(memory_path) as m:
                        res = m.recall(query=query, top_k=top_k, **scope)
                return res.text
            except Exception as e:                          # noqa: BLE001
                from libs.nexusflow import NexusFlowError
                if isinstance(e, NexusFlowError):
                    raise
                return f"memory.recall 出错: {e}"

        _recall.wants_ctx = True
        return _recall

    def register(self, spec: ToolSpec) -> None:
        self._registry[spec.name] = spec

    def has(self, name: str) -> bool:
        return name in self._registry

    def specs(self) -> list[ToolSpec]:
        return list(self._registry.values())

    def execute(self, call: ToolCall, ctx: CortexContext) -> tuple[ActionStatus, Any, dict[str, Any]]:
        spec = self._registry.get(call.tool)
        ok, reason, audit = self._blackice.review(spec, call, ctx)
        if not ok:
            return ActionStatus.TOOL_BLOCKED, {"blocked_reason": reason}, audit
        try:
            handler = spec.handler
            # 需要看本轮上下文的 handler（目前只有 memory.recall）显式声明 wants_ctx
            if getattr(handler, "wants_ctx", False):
                result = handler(_ctx=ctx, **call.args)
            else:
                result = handler(**call.args) if call.args else handler()
        except Exception as e:                # noqa: BLE001 —— 工具异常不能杀掉 Cortex
            from libs.nexusflow import NexusFlowError
            if isinstance(e, NexusFlowError):
                raise
            return ActionStatus.TOOL_ERROR, {"error": str(e)}, audit
        return ActionStatus.OK, result, audit


# ================================================================ 计划 / 推理 / 反思
class Planner:
    """把 goal 拆成子任务 DAG。HeuristicPlanner 是零依赖默认实现。"""

    def plan(self, goal: str, ctx: CortexContext) -> list[SubTask]:      # noqa: BLE001
        raise NotImplementedError


class HeuristicPlanner(Planner):
    """Heuristic：短 goal 直接一个子任务；含疑问词就拆成"查→答"两步。

    零依赖可跑通闭环；复杂 DAG 拆给 LLMPlanner（后续）。
    """

    def plan(self, goal: str, ctx: CortexContext) -> list[SubTask]:
        g = goal.strip() or ctx.user_input.strip()
        if not g:
            return []
        subtasks: list[SubTask] = []
        if any(w in g for w in ("怎么", "如何", "为什么", "查", "搜", "看看",
                                "记得", "以前", "之前", "哪里", "找一找")):
            subtasks.append(SubTask("t1", "搜集相关信息", goal=g))
            subtasks.append(SubTask("t2", "综合信息给出答案", depends_on=("t1",), goal=g))
        else:
            subtasks.append(SubTask("t1", "直接回复用户", goal=g))
        return subtasks


class Reasoner:
    """对当前子任务选择工具 + 参数。"""

    def reason(self, ctx: CortexContext) -> tuple[list[ToolCall], str]:  # noqa: BLE001
        raise NotImplementedError


class HeuristicReasoner(Reasoner):
    """Heuristic：先判断要不要调工具；要就选 echo 或 memory.recall；不要就直接返回空工具 + 占位回复。"""

    def reason(self, ctx: CortexContext) -> tuple[list[ToolCall], str]:
        goal = ctx.goal or ctx.user_input
        task = ctx.current_task
        calls: list[ToolCall] = []
        if "记忆" in goal or "以前" in goal or "记得" in goal:
            calls.append(ToolCall("memory.recall", {"query": goal}))
        elif "说" in goal or "echo" in goal.lower():
            calls.append(ToolCall("echo", {"text": goal}))
        reply = f"（Heuristic）我正在处理：{task or goal}。"
        return calls, reply


class LLMReasoner(Reasoner):
    """LLM Reasoner：把 persona + memory + 对话历史拼成 system_prompt，调 OpenAI 兼容接口。

    设计：
      - 与 libs.reflect.LLMReasoner 风格一致——OpenAI 兼容（Ollama / vLLM / llama.cpp 都行）
      - prompt 组装 = persona.build_system_prompt() + 对话历史 + 当前用户输入
      - 输出分两种：带 `<call tool=...>` 标签的 → 解析成 ToolCall；纯自然语言 → 直接当回复
      - 失败自动 fallback 到 HeuristicReasoner（零依赖跑通闭环的硬约束）
      - **不内置 HTTP 客户端依赖**——llm_base_url + llm_model 传进来，自己用 urllib 或 http.client
        这样和 HeuristicReasoner 一样零依赖，不会因为没装 httpx 崩掉
    """

    # 标签整体边界：从 <call 到 /> 或 >
    TAG_RE = re.compile(r'<call\s+(.*?)\s*(?:/|)>', re.DOTALL)
    # 带引号的属性（优先级高，因为边界清楚）
    ATTR_Q = re.compile(r'(\w+)\s*=\s*(["\'])(.*?)\2', re.DOTALL)

    def __init__(self, *, llm_base_url: str, llm_model: str, llm_api_key: str = "",
                 persona_path: str | None = None, memory_path: str | None = "",
                 timeout_s: float = 10.0, chat_chain: Any | None = None,
                 fail_closed: bool = False) -> None:
        self.llm_base_url = (llm_base_url or "").rstrip("/")
        self.llm_model = llm_model
        self.llm_api_key = llm_api_key
        self.persona_path = persona_path
        self.memory_path = memory_path
        self.timeout_s = timeout_s
        self._persona_prompt: str | None = None
        # 多人格地基：记录上次构建 prompt 用的人格路径，路径变了（切换激活人格）
        # 就重新加载——切换即时生效，无需额外失效钩子。
        self._persona_key: str | None = None
        self._fallback = HeuristicReasoner()
        # 降级链（libs/backends.build_chat_chain）：传入则优先用它，
        # 于是"百炼挂了自动换 DeepSeek、再换本地 LM Studio"这件事对上层透明。
        # 没传则退回单点请求（向后兼容旧的构造方式）。
        self.chat_chain = chat_chain
        self.fail_closed = bool(fail_closed)

    # ---- prompt 组装 ----
    def _system_prompt(self, user_input: str, memory_hint: str = "",
                       persona_id: str | None = None) -> str:
        """组装完整 system_prompt：persona + memory_hint + 工具说明 + 输出格式约束。

        现场选人：persona_id 显式给了就用该人格；None 回退全局激活指针（缺省兜底）。
        """
        parts: list[str] = []

        # 1. persona（懒加载 + 按人格路径缓存；人格变了→路径变→自动重载）
        #    优先级：构造时锁死的 persona_path > 本轮显式 persona_id > 全局激活指针。
        # 缓存 key 沿用**文件路径**：测试里会用不同的档案根隔离同一批人格 id，
        #    换成 id 当 key 会跨隔离串味（踩过→会写 loader 用 load_persona_by_id，
        #    但 key 保持路径语义，两者各司其职）。
        try:
            from libs import personas as _ps
            if self.persona_path:
                current_key = self.persona_path
            elif persona_id:
                current_key = str(_ps.persona_yaml_path(persona_id))
            else:
                current_key = str(_ps.active_persona_path())
        except Exception:                                      # noqa: BLE001
            current_key = self.persona_path or ("id:" + str(persona_id or "_default"))
        if self._persona_prompt is None or self._persona_key != current_key:
            try:
                from libs.persona import load_persona, load_persona_by_id
                from libs import personas as _ps
                if self.persona_path:
                    persona = load_persona(self.persona_path)
                elif persona_id:
                    # ⚠️ 必须走 load_persona_by_id（PG 优先 + YAML 回退）：
                    #    人格事实源早已迁到 PostgreSQL，六主角只有 PG 一份、
                    #    没有 persona.yaml。原先这里按文件路径加载，现场选人
                    #    选到 PG 人格就 FileNotFoundError → 退化成兜底 prompt，
                    #    "措辞按上台人格来"根本没兑现。
                    persona = load_persona_by_id(persona_id)
                else:
                    persona = load_persona_by_id(_ps.read_active())
                self._persona_prompt = persona.build_system_prompt()
                self._persona_key = current_key
            except Exception as e:                             # noqa: BLE001
                log.warning("LLMReasoner persona 加载失败: %s", e)
                self._persona_prompt = "你是一个冷静、诚实、短句为主的 AI。"
                self._persona_key = current_key
        parts.append(self._persona_prompt)

        # 2. 记忆片段（memory_hint 是 memory.recall 返回的文本，由 Cortex 调了工具后拼）
        if memory_hint:
            parts.append("\n【关于对方，你记得的事】\n" + memory_hint)

        # 3. 工具说明（简洁，给 LLM 识别标签用）
        tool_text = """
【可用工具（只在必要时调用）】
  - echo(text)       回显一段话（测试用）
  - memory.recall(query, top_k)  检索长期记忆
"""
        if "knowledge.search" in getattr(self, "available_tools", set()):
            tool_text += "  - knowledge.search(query, top_k)  检索 NexusFlow 知识库\n"
        tool_text += """

【调用方式】在回复开头用 <call tool="工具名" args='{"key":"val"}' /> 一行，然后自然语言接回复。
不调用工具就直接输出自然语言。
"""
        parts.append(tool_text)

        return "\n".join(parts).strip()

    # ---- 调 LLM ----
    def _complete(self, system_prompt: str, messages: list[dict[str, str]]) -> str:
        """调 /v1/chat/completions——有降级链走链，否则单点直连。零依赖（urllib）。"""
        msgs = [{"role": "system", "content": system_prompt}, *messages]

        if self.chat_chain is not None:
            # 走降级链：invoke_stream 用首个元素探测可用性，
            # 首包超时/报错会自动换下一档，全挂才由调用方 fallback 到 Heuristic。
            return "".join(self.chat_chain.invoke_stream("stream", msgs))

        body = json.dumps({
            "model": self.llm_model,
            "temperature": 0.7,
            "messages": msgs,
            "max_tokens": 256,
        }).encode()
        req = urllib.request.Request(
            self.llm_base_url + "/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                **({"Authorization": f"Bearer {self.llm_api_key}"} if self.llm_api_key else {}),
            },
            method="POST",
        )
        # 允许自签证书（本地 Ollama）
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, timeout=self.timeout_s, context=ctx) as resp:
            data = json.loads(resp.read())
        return data["choices"][0]["message"]["content"]

    # ---- 解析 ----
    @staticmethod
    def _extract_attrs(inner: str) -> dict[str, str]:
        """从标签内部属性串抽取键值对（先带引号，再无引号）。"""
        attrs: dict[str, str] = {}
        for m in LLMReasoner.ATTR_Q.finditer(inner):
            attrs[m.group(1)] = m.group(3)
        consumed = max((m.end() for m in LLMReasoner.ATTR_Q.finditer(inner)), default=0)
        rest = inner[consumed:]
        for m in re.finditer(r'(\w+)\s*=\s*(\{[^<]*?\}|\S+)', rest):
            attrs.setdefault(m.group(1), m.group(2))
        return attrs

    def _parse(self, raw: str) -> tuple[list[ToolCall], str]:
        """从 LLM 输出里抽 <call tool=...> 标签，剩余当回复。"""
        calls: list[ToolCall] = []
        remaining = raw
        for m in self.TAG_RE.finditer(raw):
            inner = m.group(1)
            attrs = self._extract_attrs(inner)
            tool_name = attrs.get("tool")
            args_raw = attrs.get("args", "{}")
            if not tool_name:
                continue
            try:
                # 尝试把 args 解析成 dict；LLM 输出单引号时做一层替换
                args = json.loads(args_raw.replace("'", '"'))
            except Exception:                              # noqa: BLE001
                args = {}
            if not isinstance(args, dict):
                args = {}
            calls.append(ToolCall(tool_name.strip(), args))
            remaining = remaining.replace(m.group(0), "", 1).strip()
        return calls, remaining.strip() or "……"

    # ---- 入口 ----
    def reason(self, ctx: CortexContext) -> tuple[list[ToolCall], str]:
        user_input = ctx.goal or ctx.user_input
        try:
            sys_prompt = self._system_prompt(user_input, persona_id=ctx.persona_id)
            raw = self._complete(sys_prompt, ctx.messages + [{"role": "user", "content": user_input}])
            return self._parse(raw)
        except Exception as e:                             # noqa: BLE001
            from libs.nexusflow import CapabilityUnavailable
            if self.fail_closed or isinstance(e, CapabilityUnavailable):
                raise
            log.warning("LLMReasoner 失败，回退 Heuristic: %s", e)
            return self._fallback.reason(ctx)


class Reflector:
    """评估本轮结果 + 决定下一轮走向。

    决策归一到 OK / FAILED_RETRY / FAILED_TERMINAL 三类：
    - OK              → 可继续 / 可结束（成功统一归一，不在乎是真的 OK 还是 NO_TOOL_NEEDED）
    - FAILED_RETRY    → 回到 Reasoning 阶段重试当前子任务
    - FAILED_TERMINAL → 终止，给用户友好回复
    """

    def reflect(self, ctx: CortexContext, status: ActionStatus) -> tuple[ActionStatus, str]:
        if status in (ActionStatus.OK, ActionStatus.NO_TOOL_NEEDED):
            return ActionStatus.OK, ("无需工具直接回复" if status == ActionStatus.NO_TOOL_NEEDED
                                     else "子任务完成")
        # 失败：TOOL_BLOCKED / TOOL_ERROR 都先算一下能不能重试
        if status == ActionStatus.TOOL_ERROR and ctx.retry_count < ctx.max_retries:
            return ActionStatus.FAILED_RETRY, f"工具失败，第 {ctx.retry_count + 1}/{ctx.max_retries} 次重试"
        # TOOL_BLOCKED 或 TOOL_ERROR 已到上限 → 终止
        return ActionStatus.FAILED_TERMINAL, (f"工具被 BlackICE 拦截"
                                               if status == ActionStatus.TOOL_BLOCKED
                                               else "已超出重试上限，终止")


# ================================================================ Cortex 主循环
class Cortex:
    """奥创 Cortex 认知核心：Planning → Reasoning → Action → Reflecting 四态。"""

    def __init__(self, planner: Planner | None = None, reasoner: Reasoner | None = None,
                 reflector: Reflector | None = None, gateway: ToolGateway | None = None,
                 orchestrator=None, max_tool_rounds: int = 3) -> None:
        self.planner = planner or HeuristicPlanner()
        self.reasoner = reasoner or HeuristicReasoner()
        self.reflector = reflector or Reflector()
        self.gateway = gateway or ToolGateway()
        # 可选的 Ghost Agent 编排器（libs/ghost_agent.Orchestrator）。挂了它之后，
        # Planner 拆出的、声明了 capability 的子任务会先交给对应 agent 执行；
        # 不挂就完全走原来的本地 reason/action 路径（零回归）。
        self.orchestrator = orchestrator
        # 单个子任务内允许的工具轮次上限。LLM 常见"先查记忆再回答"，需要 ≥2；
        # 上限是为了防模型反复请求同一工具把循环卡死。
        self.max_tool_rounds = max(1, int(max_tool_rounds))

    def _summarize_results(self, results: dict[str, Any]) -> str:
        """工具轮次用尽时的兜底话术。

        只在 LLM 一句话都没说出来（或没有 LLM）时才会走到这里，
        所以用"人话"而不是"我查到了：<工具原文>"那种机械台词——
        后者会把记忆库的内部格式直接念给用户听。
        """
        if not results:
            return ""
        vals = [str(v) for v in list(results.values())[:3]]
        joined = "；".join(vals)
        return f"我想了想，大概是这样：{joined}"

    def run(self, user_input: str, *, goal: str = "",
            trace_id: str | None = None,
            persona_id: str | None = None,
            team_id: str | None = None,
            history: list[dict[str, str]] | None = None) -> CortexResult:
        """真正的四态状态机循环。

        现场选人：persona_id 显式指定本轮用哪份人格；None 回退全局激活指针（缺省兜底）。

        ``history``：**前几轮**的 [{"role": "user"/"assistant", "content": ...}]。
        LLMReasoner 已经会把它拼在 system prompt 之后（``ctx.messages + [当前输入]``），
        所以多轮指代/自我介绍能不能接上，取决于调用方有没有把这段填进来：
        API 的 ``/chat`` 按 session_id 维护环形缓冲后传入（2026-11-21 前一直是空的，
        症状是「刚说完名字，下一句就问'你叫什么'」）。

        伪代码：
            Planning → for 每个 subtask:
                Reasoning → Action → Reflecting
                if 决策 == FAILED_RETRY: 回到 Reasoning（同一 subtask, retry_count++）
                if 决策 == FAILED_TERMINAL: break
        """
        t0 = time.perf_counter()
        ctx = CortexContext(
            trace_id=trace_id or self._new_trace_id(),
            user_input=user_input,
            goal=goal or user_input,
            persona_id=persona_id,
            team_id=team_id,
            # 复制一份：调用方的缓冲还在被 trim，不能共享同一个可变对象
            messages=[dict(m) for m in (history or [])],
        )
        result = CortexResult(status=ActionStatus.NO_TOOL_NEEDED)

        try:
            # --- Planning ---
            ctx.state = CortexState.PLANNING
            ctx.subtasks = self.planner.plan(ctx.goal, ctx)
            log.info("[%s] planned %d subtasks for %r", ctx.trace_id, len(ctx.subtasks), ctx.goal)
            if not ctx.subtasks:
                result.response_text = "你想说什么？我没太听清。"
                return result

            # --- Ghost Agent 编排（可选）：Planner 拆完 → Orchestrator.dispatch ---
            # 声明了 capability 的子任务先交给对应 agent；已完成的子任务在下面
            # 的主循环里跳过，交给本地 reason/action 的那部分不受影响。
            agent_done: dict[str, dict[str, Any]] = {}
            if self.orchestrator is not None:
                agent_done = self._dispatch_agents(ctx, result)
                if agent_done and result.status == ActionStatus.NO_TOOL_NEEDED:
                    result.status = ActionStatus.OK

            # LLM 在 tool call 之外说的自然语言（人格在这一层）。
            # 提到 for 外面：被 Ghost Agent 接走的子任务不会进下面的 while，
            # 收尾时仍要能读到上一轮留下的话。
            last_reply = ""
            for st in ctx.subtasks:
                if st.id in agent_done:
                    # 该子任务已由 Ghost Agent 完成，无需本地再推理/调工具
                    log.info("[%s] subtask %s 由 Ghost Agent 完成，跳过本地执行",
                             ctx.trace_id, st.id)
                    continue
                ctx.current_task = st.description
                ctx.retry_count = 0           # 每个子任务独立计数
                # 工具轮次：LLM 可能要"先查记忆再开口"，也就是连续多轮 tool call。
                # 上限兜底防止模型反复请求同一个工具导致死循环。
                tool_rounds = 0
                while True:
                    # --- Reasoning ---
                    ctx.state = CortexState.REASONING
                    calls, reply = self.reasoner.reason(ctx)
                    if reply and reply != "……":
                        last_reply = reply
                    ctx.tool_calls = calls

                    # --- Action ---
                    ctx.state = CortexState.ACTION
                    if not calls:
                        # 不需要工具：直接回复，相当于 TTS 输出
                        ctx.state = CortexState.REFLECTING
                        decision, why = self.reflector.reflect(ctx, ActionStatus.NO_TOOL_NEEDED)
                        if decision == ActionStatus.OK:
                            result.status = ActionStatus.NO_TOOL_NEEDED
                            result.response_text = last_reply or f"好的，我来处理：{st.description}"
                            break              # 结束当前 subtask
                        # FAILED_RETRY / FAILED_TERMINAL 在无工具时都不该发生
                        log.warning("[%s] Reflector returned %s with no tools", ctx.trace_id,
                                    decision.value)
                        break

                    tool_ok = True
                    for call in calls:
                        status, out, audit = self.gateway.execute(call, ctx)
                        result.audit_log.append(audit)
                        ctx.results[call.tool + ":" + call.fingerprint()] = out
                        result.tool_outputs.append({"tool": call.tool,
                                                    "status": status.value, "output": out})
                        if status != ActionStatus.OK:
                            tool_ok = False
                            break
                        # 工具成功：把输出拼进下一轮 messages，
                        # 让 LLM 基于查询结果组织自然语言（而不是把结果直接念出来）
                        ctx.messages.append({"role": "assistant",
                                             "content": f"工具 {call.tool} 结果: {out}"})

                    ctx.state = CortexState.REFLECTING
                    # Reflector 只关心最终聚合结果（哪个工具挂了就用哪个的 status）
                    final_status = ActionStatus.OK if tool_ok else status
                    decision, why = self.reflector.reflect(ctx, final_status)

                    if decision == ActionStatus.OK:
                        if tool_ok:
                            # 工具查完了：**再推理一轮**，让 LLM 用查到的东西说话。
                            # 旧实现在这里直接 break，收尾时用「我查到了：<工具原文>」
                            # 拼一句——于是数字人嘴里出来的永远是机械台词，
                            # 人格、语气、LLM 全都白接。
                            tool_rounds += 1
                            if tool_rounds >= self.max_tool_rounds:
                                result.status = final_status
                                result.response_text = (
                                    last_reply
                                    or self._summarize_results(ctx.results)
                                    or f"好的，我来处理：{st.description}")
                                break
                            continue            # 回到 Reasoning，带着工具结果再想一次
                        # 工具失败：不必再转一轮，直接把已知信息给出去
                        result.status = final_status
                        result.response_text = (
                            last_reply
                            or f"这部分我没处理好（{why}），先聊别的吧。")
                        break

                    if decision == ActionStatus.FAILED_RETRY:
                        ctx.retry_count += 1
                        tool_rounds += 1
                        log.warning("[%s] retry %d after %s", ctx.trace_id, ctx.retry_count, why)
                        if tool_rounds >= self.max_tool_rounds:
                            result.status = ActionStatus.FAILED_TERMINAL
                            result.response_text = f"抱歉，{ctx.current_task} 这步试了几次都没成。"
                            break
                        continue                # 回到 while True 顶端，重新 Reasoning

                    # FAILED_TERMINAL
                    result.status = ActionStatus.FAILED_TERMINAL
                    result.response_text = (f"抱歉，{ctx.current_task} 这步没做成（{why}）。"
                                            f"你换种说法试试？")
                    result.tool_outputs.append({"tool": "__cortex__",
                                                "status": decision.value, "output": why})
                    break

                # 若 FAILED_TERMINAL 从内层 break 出来，也要终止外层
                if result.status == ActionStatus.FAILED_TERMINAL:
                    break

            # 收尾：成功但 response_text 还没填 → 从工具结果拼一个
            if result.status != ActionStatus.FAILED_TERMINAL and not result.response_text:
                if last_reply:
                    # 优先用 LLM 在 tool call 之外说的自然语言（人格在这一层）
                    result.response_text = last_reply
                elif ctx.results:
                    result.response_text = self._summarize_results(ctx.results)
                else:
                    result.response_text = f"好的，我记住了：{ctx.user_input}"

        except Exception as exc:              # noqa: BLE001 —— Cortex 不能让整轮崩掉
            from libs.nexusflow import NexusFlowError
            if isinstance(exc, NexusFlowError):
                raise
            log.exception("[%s] cortex crashed", ctx.trace_id)
            result.status = ActionStatus.FAILED_TERMINAL
            result.response_text = "抱歉，我脑子卡了一下。要不你再说一遍？"

        result.elapsed_ms = (time.perf_counter() - t0) * 1000.0
        log.info("[%s] done status=%s elapsed=%.1fms", ctx.trace_id, result.status.value,
                 result.elapsed_ms)
        return result

    # ------------------------------------------------------------ Ghost Agent
    def _dispatch_agents(self, ctx: CortexContext,
                         result: CortexResult) -> dict[str, dict[str, Any]]:
        """把声明了 capability 的子任务派给 Ghost Agent，返回"已完成"子任务映射。

        与本地 reason/action 是并列的两条执行路径：这条走 Orchestrator（多 agent
        并行协作 + 自带超时/失败语义），返回的 results 与 tasks 同序。任何异常都
        不能拖垮 Cortex——调度层挂了就当它没派出去，退回本地路径。
        """
        from libs.ghost_agent import AgentTask          # 延迟 import：无 agent 时零开销

        targets = [st for st in ctx.subtasks if st.capability]
        if not targets:
            return {}
        tasks = [
            AgentTask(
                capability=st.capability,
                args={"goal": st.goal or ctx.goal, "description": st.description},
                trace_id=ctx.trace_id,
            )
            for st in targets
        ]
        try:
            results = _run_blocking(self.orchestrator.dispatch(tasks, trace_id=ctx.trace_id))
        except Exception as e:                          # noqa: BLE001
            log.warning("[%s] orchestrator 调度失败，回退本地执行: %s", ctx.trace_id, e)
            return {}

        done: dict[str, dict[str, Any]] = {}
        for st, r in zip(targets, results):
            status = r.get("status", "unknown")
            output = r.get("result", r.get("error"))
            result.tool_outputs.append({
                "tool": f"agent:{st.capability}",
                "status": status,
                "output": output,
            })
            result.audit_log.append({
                "trace_id": ctx.trace_id,
                "tool": f"agent:{st.capability}",
                "actor": "cortex.orchestrator",
                "decision": status,
                "agent": r.get("agent", ""),
                "reason": r.get("error", ""),
            })
            ctx.results[f"agent:{st.id}"] = output
            if status == "completed":
                done[st.id] = r
        return done

    # ------------------------------------------------------------ 小工具
    @staticmethod
    def _new_trace_id() -> str:
        h = hashlib.sha256()
        h.update(str(time.time_ns()).encode())
        h.update(str(id(object())).encode())
        return h.hexdigest()[:16]

    @staticmethod
    def _default_reply(ctx: CortexContext) -> str:
        if ctx.tool_outputs:
            parts = [f"（工具 {o['tool']}: {o['output']}）" for o in ctx.tool_outputs]
            return "我查到了：" + "；".join(parts)
        return f"好的，我记住了：{ctx.user_input}"


# ================================================================ CLI（调试用）
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cortex", description="Cortex 认知核心调试")
    parser.add_argument("goal", nargs="?", default="你好")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--max-risk", default="medium",
                        choices=("low", "medium", "high"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)-5s | %(message)s")

    cortex = Cortex(gateway=ToolGateway(BlackICE(max_risk=RiskLevel(args.max_risk))))
    result = cortex.run(args.goal)
    if args.json:
        print(json.dumps({
            "status": result.status.value,
            "response": result.response_text,
            "tools": result.tool_outputs,
            "audit": result.audit_log,
            "elapsed_ms": round(result.elapsed_ms, 1),
        }, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"[{result.status.value}] {result.response_text}")
        print(f"elapsed: {result.elapsed_ms:.1f}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
