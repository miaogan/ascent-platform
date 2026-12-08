"""契约注册表的防漂移测试。

它做两件事：

1. **校验器本身有效**：仿造的非法注册表必须被拒（负例）；
2. **注册表与现有代码不漂移**：主题/容量对齐 ``supervisor.QUEUE_SIZES``，
   模式标注对齐 ``MODE_PROCS`` / ``SHARED_PROCS``，impl 路径对齐
   ``supervisor._spec`` 真正加载的模块。

第 2 点是关键：契约一旦与代码脱节，就会退化成一份"看起来对"的文档。
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from libs.contracts import (  # noqa: E402
    DEFAULT_PATH,
    REQUIRED_COMMANDS,
    ContractError,
    load_contracts,
    validate,
)
from libs.packets import VALID_CMDS, now_ns  # noqa: E402
from libs.mode import Mode  # noqa: E402
from services import supervisor as sup  # noqa: E402

# 契约里的服务 ↔ supervisor 真正拉起的进程名（来自 supervisor._spec）
PROC_OF = {
    "svc.capture": "capture",
    "svc.audio_in": "audio_in",
    "svc.sync": "sync",
    "svc.output": "output",
    "svc.video": "video",
    "svc.audio": "audio",
    "svc.avatar": "avatar",
    "svc.dialogue": "dialogue",
    "svc.singing": "singing",
}


def _raw() -> dict:
    return json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))


def _topic(raw: dict, name: str) -> dict:
    return next(t for t in raw["topics"] if t["name"] == name)


@pytest.fixture(scope="module")
def contracts():
    return load_contracts()


# ---------------------------------------------------------------------------
# 正向：注册表合法 + 与代码一致
# ---------------------------------------------------------------------------
def test_registry_is_valid(contracts):
    assert contracts.version == "1.1.0"
    assert contracts.clock_authority == "svc.sync"
    assert len(contracts.services) == 13
    assert len(contracts.topics) == 9
    assert contracts.commands >= REQUIRED_COMMANDS


def test_topics_match_queue_sizes(contracts):
    """主题名与容量必须与 supervisor.QUEUE_SIZES 完全一致。"""
    assert set(contracts.topics) == set(sup.QUEUE_SIZES)
    for name, size in sup.QUEUE_SIZES.items():
        assert contracts.topics[name].capacity == size, f"{name} 容量与 QUEUE_SIZES 不一致"


def test_impl_paths_and_modes_match_supervisor(contracts):
    """每个服务的 impl 必须就是 supervisor._spec 加载的模块，模式必须与进程分组一致。"""
    shared = set(sup.SHARED_PROCS)
    for sid, proc in PROC_OF.items():
        expected = sup._spec(proc).__module__.replace(".", "/") + ".py"
        assert contracts.services[sid].impl == expected, f"{sid} 的 impl 与 _spec 不符"

        if proc in shared:
            allowed = {"mirror", "avatar", "singing", "duet"}
        else:
            allowed = {
                mode.value
                for mode, names in sup.MODE_PROCS.items()
                if proc in names
            }
        assert contracts.services[sid].modes == allowed, f"{sid} 的模式标注与进程分组不符"


def test_capture_is_mode_scoped(contracts):
    """摄像头只能服务真正消费 raw_frames 的模式。

    回归点：capture 曾被放进 SHARED_PROCS，导致 AVATAR / SINGING 也被强行开摄像头——
    而这两个模式根本不读 raw_frames（avatar 从底图渲染），白采一帧帧不说，
    capture 打不开设备即 fatal，没摄像头的机器连 AVATAR 都起不来。
    """
    assert "capture" not in sup.SHARED_PROCS
    for mode in (Mode.MIRROR, Mode.DUET):
        assert "capture" in sup.MODE_PROCS[mode], f"{mode.value} 需要摄像头"
    for mode in (Mode.AVATAR, Mode.SINGING):
        assert "capture" not in sup.MODE_PROCS[mode], f"{mode.value} 不该拉摄像头"

    # 契约里的 raw_frames 消费者必须恰好是提供摄像头的模式所覆盖的那批服务
    consumers = {c.service for c in contracts.topics["raw_frames"].consumers}
    assert consumers == {"svc.video"}, "只有 video 消费 raw_frames"


def test_impl_files_exist(contracts):
    for s in contracts.services.values():
        assert (ROOT / s.impl).is_file(), f"{s.id} 的 impl 文件不存在: {s.impl}"


def test_commands_cover_packet_cmds(contracts):
    """契约命令集必须覆盖 libs.packets 的命令集（含曾被漏掉的 set_mode）。"""
    missing = set(VALID_CMDS) - set(contracts.commands)
    assert not missing, f"契约缺少 packets 支持的命令: {sorted(missing)}"
    assert "set_mode" in contracts.commands, "set_mode 必须出现在契约里"


def test_clock_authority_consistency(contracts):
    assert contracts.services[contracts.clock_authority].clock_authority is True
    assert contracts.clock_field == "pts_ns"
    assert contracts.clock_api == "libs.packets.now_ns()"
    t1, t2 = now_ns(), now_ns()
    assert isinstance(t1, int) and t2 >= t1, "now_ns 必须是单调整数时钟"


def test_degradation_policy_by_tier(contracts):
    """模型面必须可降级，数据/控制面必须 fatal —— 校验器已强制，这里固化预期。"""
    for s in contracts.by_tier("model"):
        assert s.failure.startswith("degrade"), s.id
    for tier in ("data", "control"):
        for s in contracts.by_tier(tier):
            assert s.failure == "fatal", s.id
    assert set(contracts.degradation) == {"fatal", "degrade_video", "degrade_audio"}


def test_flagged_topics_are_mode_safe(contracts):
    """双生产者/双消费者冲突的机器化检查：同一 mode 下不得有两个生产者。"""
    for name in ("swapped_frames", "converted_audio", "raw_frames", "raw_audio"):
        t = contracts.topics[name]
        seen: dict[str, str] = {}
        for e in t.producers:
            for m in e.modes:
                assert m not in seen, f"{name} 在 mode={m} 下有并发生产者 {seen.get(m)}/{e.service}"
                seen[m] = e.service
        assert t.live_modes(), f"{name} 存在恒死的模式组合"


def test_topic_helpers(contracts):
    assert [t.name for t in contracts.topics_of("svc.sync")] == [
        "swapped_frames", "video_ready", "converted_audio", "singing_audio",
        "audio_ready", "audio_clock",
    ]
    assert len(contracts.by_tier("control")) == 4


# ---------------------------------------------------------------------------
# 负向：非法注册表必须被拒
# ---------------------------------------------------------------------------
def _dup_service_id(raw):
    raw["services"].append(copy.deepcopy(raw["services"][0]))


def _dual_producer_same_mode(raw):
    # avatar 也声明在 mirror 生产 swapped_frames → 与 video 并发双写
    _topic(raw, "swapped_frames")["producers"][1]["modes"] = ["mirror"]


def _dead_topic(raw):
    # 生产者只在 mirror、消费者只在 avatar → 没有任何模式产销同时在场
    _topic(raw, "audio_clock")["producers"][0]["modes"] = ["mirror"]
    _topic(raw, "audio_clock")["consumers"][0]["modes"] = ["avatar"]


def _payload_without_pts(raw):
    raw["payloads"]["VideoPacket"]["pts"] = None


def _blocking_true(raw):
    _topic(raw, "raw_frames")["blocking"] = True


def _capacity_zero(raw):
    _topic(raw, "raw_frames")["capacity"] = 0


def _no_clock_authority(raw):
    for s in raw["services"]:
        s.pop("clock_authority", None)


def _drop_required_command(raw):
    raw["commands"] = [c for c in raw["commands"] if c["name"] != "set_mode"]


def _unknown_transport(raw):
    _topic(raw, "video_ready")["transport"] = "carrier-pigeon"


def _edge_modes_exceed_service(raw):
    _topic(raw, "audio_clock")["consumers"][0]["modes"] = ["mirror"]  # avatar 没有 mirror


def _model_marked_fatal(raw):
    for s in raw["services"]:
        if s["id"] == "svc.avatar":
            s["failure"] = "fatal"


def _missing_effect(raw):
    raw["commands"][0].pop("effect", None)


@pytest.mark.parametrize(
    "mutate, expect",
    [
        (_dup_service_id, "service id 重复"),
        (_dual_producer_same_mode, "同时是生产者"),
        (_dead_topic, "同时在场"),
        (_payload_without_pts, "pts"),
        (_blocking_true, "blocking 必须显式写 false"),
        (_capacity_zero, "capacity 必须是"),
        (_no_clock_authority, "clock_authority 必须唯一"),
        (_drop_required_command, "缺少必需命令"),
        (_unknown_transport, "未定义"),
        (_edge_modes_exceed_service, "超出其声明的"),
        (_model_marked_fatal, "必须可降级"),
        (_missing_effect, "缺少 effect"),
    ],
)
def test_invalid_registry_is_rejected(mutate, expect):
    raw = _raw()
    mutate(raw)
    with pytest.raises(ContractError) as ei:
        validate(raw)
    assert expect in str(ei.value), f"期望报错包含 {expect!r}，实际:\n{ei.value}"


def test_error_lists_all_problems():
    """校验应一次列全部问题，而不是遇到第一条就返回。"""
    raw = _raw()
    _capacity_zero(raw)
    _blocking_true(raw)
    with pytest.raises(ContractError) as ei:
        validate(raw)
    msg = str(ei.value)
    assert "capacity 必须是" in msg and "blocking 必须显式写 false" in msg
