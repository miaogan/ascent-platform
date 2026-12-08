"""服务契约注册表：跨语言（Go/Python）唯一事实源。

为什么要有它
------------
迁移到"单机微服务"后，服务之间的边界靠**契约**而不是靠"同一个进程里彼此知道"。
契约一旦只写在文档里，两处实现（Go 编排器 / Python 宿主）迟早各说各话。
所以把契约做成机器可读的 JSON，两侧各自加载校验，并且由测试与现有代码做防漂移比对。

它校验什么（"可执行"的部分）
-----------------------------
1. 结构合法性：版本号、语言、层级、失败策略取值；
2. **时钟唯一**：全表恰有一个 clock_authority，且与 clock.authority 一致；
3. **同主题多生产者不并发**：同一 topic 两个生产者的 modes 必须两两不相交
   —— 这一条正是原先"swapped_frames/converted_audio 双生产者冲突"的机器化表达；
4. **主题可达**：至少存在一个 mode 让该主题的产销同时在场（否则恒死主题）；
5. **数据面必带时钟**：transport 为 shm/grpc-stream 的载荷必须携带 pts_ns；
6. 引用完整：topic 的 service、payload、transport 都必须已定义。

本模块只依赖标准库，Go 侧 ../control-plane/internal/contracts 做等价校验。
人读版本见 docs/service-contracts.md。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "contracts" / "services.json"

KNOWN_LANGS = frozenset({"python", "go"})
KNOWN_MODES = frozenset({"mirror", "avatar", "singing", "duet"})
KNOWN_TIERS = frozenset({"control", "data", "model"})
KNOWN_POLICIES = frozenset({"drop_oldest"})
FAILURE_KINDS = frozenset({"fatal", "degrade_video", "degrade_audio"})
# 控制面必须支持的最小命令集（含 set_mode：libs/packets.VALID_CMDS 曾漏掉它）
# set_profile 与 set_mode 正交：前者换面具（private/public），后者换链路。
REQUIRED_COMMANDS = frozenset(
    {"start", "stop", "set_mode", "set_model", "set_pitch", "set_buffer", "mute",
     "set_profile", "submit_song", "stop_song", "set_singing_engine"}
)
# 这些 transport 承载数据面，载荷必须带时钟。
# mp_queue 是 shm 落地前的现状实现（ndarray 经 mp.Queue pickle），同样带帧数据。
PTS_TRANSPORTS = frozenset({"shm", "mp_queue", "grpc-stream"})

_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


class ContractError(ValueError):
    """契约注册表不合法：一次性列出全部问题。"""


@dataclass(frozen=True)
class Edge:
    """主题的一端：哪个服务、在哪些模式下参与。"""

    service: str
    modes: frozenset[str]


@dataclass(frozen=True)
class Topic:
    name: str
    capacity: int
    transport: str
    payload: str
    producers: tuple[Edge, ...]
    consumers: tuple[Edge, ...]

    @property
    def producer_modes(self) -> frozenset[str]:
        return frozenset().union(*(e.modes for e in self.producers))

    @property
    def consumer_modes(self) -> frozenset[str]:
        return frozenset().union(*(e.modes for e in self.consumers))

    def live_modes(self) -> frozenset[str]:
        """产销同时在场的模式集合；为空说明该主题恒死。"""
        return self.producer_modes & self.consumer_modes


@dataclass(frozen=True)
class Service:
    id: str
    title: str
    impl: str
    lang: str
    target_lang: str
    tier: str
    modes: frozenset[str]
    failure: str
    clock_authority: bool = False
    transitional: bool = False
    note: str = ""


@dataclass(frozen=True)
class Contracts:
    version: str
    clock_field: str
    clock_api: str
    clock_authority: str
    transports: frozenset[str]
    payloads: dict[str, dict[str, Any]]
    degradation: dict[str, str]
    services: dict[str, Service]
    topics: dict[str, Topic]
    commands: frozenset[str]

    def by_tier(self, tier: str) -> list[Service]:
        return [s for s in self.services.values() if s.tier == tier]

    def topics_of(self, service_id: str) -> list[Topic]:
        """该服务参与（生产或消费）的全部主题。"""
        return [
            t for t in self.topics.values()
            if any(e.service == service_id for e in t.producers + t.consumers)
        ]


# ---------------------------------------------------------------------------
# 加载
# ---------------------------------------------------------------------------
def load_contracts(path: str | Path | None = None) -> Contracts:
    p = Path(path) if path is not None else DEFAULT_PATH
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ContractError(f"契约注册表不存在: {p}") from exc
    except json.JSONDecodeError as exc:
        raise ContractError(f"契约注册表不是合法 JSON: {p}: {exc}") from exc
    return validate(raw)


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def validate(raw: dict[str, Any]) -> Contracts:
    errs: list[str] = []

    def bad(msg: str) -> None:
        errs.append(msg)

    version = raw.get("contract_version")
    if not isinstance(version, str) or not _SEMVER.match(version):
        bad(f"contract_version 必须是 semver，当前 {version!r}")

    transports_raw = raw.get("transports") or {}
    transports = frozenset(transports_raw)
    if not transports:
        bad("transports 不能为空")

    payloads = raw.get("payloads") or {}
    if not payloads:
        bad("payloads 不能为空")
    for pname, pspec in payloads.items():
        if not pspec.get("pts"):
            bad(f"payload {pname} 必须声明 pts 字段")

    degradation = raw.get("degradation") or {}
    if not degradation:
        bad("degradation 不能为空")

    clock = raw.get("clock") or {}
    clock_field = str(clock.get("field") or "")
    clock_api = str(clock.get("api") or "")
    clock_authority = str(clock.get("authority") or "")
    for key, val in (("field", clock_field), ("api", clock_api), ("authority", clock_authority)):
        if not val:
            bad(f"clock.{key} 缺失")
    if not clock.get("rule"):
        bad("clock.rule 缺失（时钟约定必须写明）")

    # -- services --------------------------------------------------------
    services: dict[str, Service] = {}
    for s in raw.get("services") or []:
        sid = str(s.get("id") or "")
        if not sid:
            bad("service 缺少 id")
            continue
        if sid in services:
            bad(f"service id 重复: {sid}")
            continue
        modes = frozenset(s.get("modes") or [])
        if not modes:
            bad(f"{sid}: modes 不能为空")
        elif not modes <= KNOWN_MODES:
            bad(f"{sid}: modes 含未知值 {sorted(modes - KNOWN_MODES)}")
        for key, allowed in (("lang", KNOWN_LANGS), ("target_lang", KNOWN_LANGS)):
            val = s.get(key)
            if val not in allowed:
                bad(f"{sid}: {key}={val!r} 不在 {sorted(allowed)}")
        if s.get("tier") not in KNOWN_TIERS:
            bad(f"{sid}: tier={s.get('tier')!r} 不在 {sorted(KNOWN_TIERS)}")
        if s.get("failure") not in FAILURE_KINDS:
            bad(f"{sid}: failure={s.get('failure')!r} 不在 {sorted(FAILURE_KINDS)}")
        if not s.get("impl"):
            bad(f"{sid}: impl 不能为空")
        services[sid] = Service(
            id=sid,
            title=str(s.get("title") or ""),
            impl=str(s.get("impl") or ""),
            lang=str(s.get("lang") or ""),
            target_lang=str(s.get("target_lang") or ""),
            tier=str(s.get("tier") or ""),
            modes=modes,
            failure=str(s.get("failure") or ""),
            clock_authority=bool(s.get("clock_authority", False)),
            transitional=bool(s.get("transitional", False)),
            note=str(s.get("note") or ""),
        )

    authorities = [s.id for s in services.values() if s.clock_authority]
    if len(authorities) != 1:
        bad(f"clock_authority 必须唯一，当前为 {authorities or '空'}")
    elif clock_authority and authorities[0] != clock_authority:
        bad(f"clock.authority={clock_authority} 与标注的 {authorities[0]} 不一致")

    # 失败策略与层级挂钩：数据/控制面缺一不可（fatal），模型面必须可降级。
    # 这条把"口型崩了不该让音频也停"从口头约定变成机器可查的规则。
    for s in services.values():
        if s.tier == "model":
            if not s.failure.startswith("degrade"):
                bad(f"{s.id}: tier=model 必须可降级（failure 以 degrade 开头），当前 {s.failure!r}")
        elif s.failure != "fatal":
            bad(f"{s.id}: tier={s.tier} 的失败策略必须是 fatal，当前 {s.failure!r}")

    # -- topics ----------------------------------------------------------
    def edges_of(topic_name: str, key: str) -> tuple[Edge, ...]:
        out: list[Edge] = []
        for e in raw_topic.get(key) or []:
            sid = str(e.get("service") or "")
            if sid not in services:
                bad(f"{topic_name}/{key}: 引用了未定义的服务 {sid!r}")
                continue
            modes = frozenset(e.get("modes") or [])
            if not modes:
                bad(f"{topic_name}/{key}: {sid} 的 modes 不能为空")
            elif not modes <= KNOWN_MODES:
                bad(f"{topic_name}/{key}: {sid} 的 modes 含未知值 {sorted(modes - KNOWN_MODES)}")
            if not modes <= services[sid].modes:
                bad(f"{topic_name}/{key}: {sid} 在此的模式 {sorted(modes)} 超出其声明的 {sorted(services[sid].modes)}")
            out.append(Edge(sid, modes))
        return tuple(out)

    topics: dict[str, Topic] = {}
    for raw_topic in raw.get("topics") or []:
        name = str(raw_topic.get("name") or "")
        if not name:
            bad("topic 缺少 name")
            continue
        if name in topics:
            bad(f"topic name 重复: {name}")
            continue
        cap = raw_topic.get("capacity")
        if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
            bad(f"{name}: capacity 必须是不小于 1 的整数，当前 {cap!r}")
            cap = 1
        if raw_topic.get("policy") not in KNOWN_POLICIES:
            bad(f"{name}: policy 必须是 {sorted(KNOWN_POLICIES)}（满了丢最旧）")
        if raw_topic.get("blocking") is not False:
            bad(f"{name}: blocking 必须显式写 false（put 永不阻塞）")
        transport = str(raw_topic.get("transport") or "")
        if transport not in transports:
            bad(f"{name}: transport={transport!r} 未定义")
        payload = str(raw_topic.get("payload") or "")
        if payload not in payloads:
            bad(f"{name}: payload={payload!r} 未定义")
        producers = edges_of(name, "producers")
        consumers = edges_of(name, "consumers")
        if not producers:
            bad(f"{name}: 至少需要一个 producer")
        if not consumers:
            bad(f"{name}: 至少需要一个 consumer")
        topics[name] = Topic(name, cap, transport, payload, producers, consumers)

    # -- topic 不变量 -----------------------------------------------------
    for t in topics.values():
        # 同一 mode 下不允许出现两个生产者：真并发双写需要显式策略（分片/加锁）
        owner: dict[str, str] = {}
        for e in t.producers:
            for m in sorted(e.modes):
                prev = owner.get(m)
                if prev is not None and prev != e.service:
                    bad(f"{t.name}: mode={m} 下 {prev} 与 {e.service} 同时是生产者，"
                        f"存在并发双写（需改用模式互斥或显式分片）")
                owner[m] = e.service
        if not t.live_modes():
            bad(f"{t.name}: 不存在任何 mode 让产销同时在场（恒死主题）")
        if t.transport in PTS_TRANSPORTS and payloads.get(t.payload, {}).get("pts") != "pts_ns":
            bad(f"{t.name}: transport={t.transport} 的载荷 {t.payload} 必须带 pts_ns")

    # -- 数据面/模型面服务必须真正参与某条主题 --------------------------
    for s in services.values():
        if s.tier in ("data", "model") and not any(
            e.service == s.id for t in topics.values() for e in t.producers + t.consumers
        ):
            bad(f"{s.id}: tier={s.tier} 却未参与任何主题（孤儿服务）")

    # -- 失败策略必须已在 degradation 中定义 ----------------------------
    for s in services.values():
        if s.failure not in degradation:
            bad(f"{s.id}: failure={s.failure} 未在 degradation 中定义")

    # -- commands --------------------------------------------------------
    commands = frozenset(
        str(c.get("name") or "") for c in raw.get("commands") or []
    )
    missing = REQUIRED_COMMANDS - commands
    if missing:
        bad(f"commands 缺少必需命令 {sorted(missing)}")
    for c in raw.get("commands") or []:
        cname = str(c.get("name") or "")
        if not cname:
            bad("command 缺少 name")
            continue
        if not c.get("effect"):
            bad(f"command {cname}: 缺少 effect（必须写明副作用）")
        for pname, ptype in (c.get("params") or {}).items():
            if not isinstance(ptype, str) or not ptype:
                bad(f"command {cname}: 参数 {pname} 缺少类型")

    if errs:
        raise ContractError("契约注册表校验失败:\n  - " + "\n  - ".join(errs))

    return Contracts(
        version=str(version),
        clock_field=clock_field,
        clock_api=clock_api,
        clock_authority=clock_authority,
        transports=transports,
        payloads=payloads,
        degradation=degradation,
        services=services,
        topics=topics,
        commands=commands,
    )
