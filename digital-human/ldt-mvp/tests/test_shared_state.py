"""共享状态的回归测试。

这两条都是"一启动就崩、但纯逻辑单测发现不了"的缺陷，所以单独钉死：

    BUG-A  Supervisor 往 shared 里塞了 {"mode": mp.Value}，但 avatar / sync /
           dialogue 三个服务读的是 self.shared.mode，拿到的是 dict 而不是对象，
           一进 step() 就 AttributeError: 'dict' object has no attribute 'mode'。

    BUG-B  mp.Value("s", Mode.IDLE.value) 在 Python 3.11 上直接抛 TypeError
           （"s" 没有固定长度，算不出共享内存大小），supervisor 根本起不来。

共同点：**只有真的把服务拉起来才会暴露**，所以这里连构造函数一起测。
"""
from __future__ import annotations

import ctypes
import multiprocessing as mp
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.mode import Mode, NullState, Profile, SharedState  # noqa: E402

CONFIG = str(ROOT / "configs" / "default.yaml")


# ---------------------------------------------------------------- 夹具
def make_state() -> tuple[SharedState, object]:
    """按 supervisor 的真实方式构造一份共享状态，返回 (封装, 裸 mode)。"""
    pitch = mp.Value("i", 0)
    mute = mp.Value("b", False)
    buf = mp.Value("i", 80)
    raw = mp.Value(ctypes.c_char * 16)
    raw.value = Mode.IDLE.value.encode()
    return SharedState(pitch, mute, buf, raw), raw


class StrHolder:
    """模拟"共享量是个普通字符串"的测试替身。"""

    def __init__(self, value: str) -> None:
        self.value = value
        self._lock = threading.Lock()

    def get_lock(self):
        return self._lock


# ---------------------------------------------------------------- BUG-B
class TestModeValueType:
    def test_plain_s_typecode_is_broken_on_311(self):
        """钉死一个事实：mp.Value("s") 不可用。将来谁改回去，这里会炸。"""
        with pytest.raises(TypeError):
            mp.Value("s", Mode.IDLE.value)

    def test_char_array_is_usable(self):
        """定长 c_char 数组是正确替代：能赋值、能读回、能改。"""
        raw = mp.Value(ctypes.c_char * 16)
        raw.value = Mode.IDLE.value.encode()
        assert raw.value == b"idle"

        raw.value = Mode.AVATAR.value.encode()
        assert raw.value == b"avatar"

        raw.value = Mode.MIRROR.value.encode()
        assert raw.value == b"mirror"

    def test_no_c_char_p(self):
        """c_char_p 是裸指针，fork 之后子进程读到野地址。不该出现在代码里。"""
        src = (ROOT / "services" / "supervisor.py").read_text(encoding="utf-8")
        code = "\n".join(
            line.split("#", 1)[0] for line in src.splitlines()
        )
        assert "c_char_p" not in code


# ---------------------------------------------------------------- SharedState
class TestSharedStateMode:
    def test_roundtrip(self):
        st, raw = make_state()
        assert st.mode is Mode.IDLE

        st.mode = Mode.AVATAR
        assert st.mode is Mode.AVATAR
        assert st.is_avatar() and not st.is_mirror()
        assert raw.value == b"avatar"          # 真的写进了共享内存

        st.mode = Mode.MIRROR
        assert st.mode is Mode.MIRROR
        assert st.is_mirror() and not st.is_avatar()

    def test_accepts_plain_string_carrier(self):
        """单测常用字符串替身，不能因此崩。"""
        st = SharedState(StrHolder("0"), StrHolder(False), StrHolder(80),
                         StrHolder("avatar"))
        assert st.mode is Mode.AVATAR

    def test_unknown_value_degrades_to_idle(self):
        st = SharedState(StrHolder("0"), StrHolder(False), StrHolder(80),
                         StrHolder("garbage"))
        assert st.mode is Mode.IDLE

    def test_trailing_nul_is_ignored(self):
        """定长数组没填满时尾部是 \\x00，不能当成值的一部分。"""
        st = SharedState(StrHolder("0"), StrHolder(False), StrHolder(80),
                         StrHolder("mirror\x00\x00\x00"))
        assert st.mode is Mode.MIRROR

    def test_setter_on_string_carrier_is_noop(self):
        holder = StrHolder("idle")
        st = SharedState(StrHolder("0"), StrHolder(False), StrHolder(80), holder)
        st.mode = Mode.AVATAR
        assert holder.value == "idle"           # 不去改测试替身

    def test_null_state_is_idle(self):
        assert NullState().mode is Mode.IDLE
        assert not NullState().is_avatar()

    def test_null_state_profile_is_private(self):
        assert NullState().profile is Profile.PRIVATE


# ---------------------------------------------------------------- Profile 维度
class TestSharedStateProfile:
    """Profile 与 Mode 正交的第二个共享维度（P4）。"""

    @staticmethod
    def make_state_with_profile() -> tuple[SharedState, object]:
        pitch = mp.Value("i", 0)
        mute = mp.Value("b", False)
        buf = mp.Value("i", 80)
        raw = mp.Value(ctypes.c_char * 16)
        raw.value = Mode.AVATAR.value.encode()
        prof = mp.Value(ctypes.c_char * 16)
        prof.value = Profile.PRIVATE.value.encode()
        return SharedState(pitch, mute, buf, raw, prof), prof

    def test_roundtrip(self):
        st, raw = self.make_state_with_profile()
        assert st.profile is Profile.PRIVATE
        st.profile = Profile.PUBLIC
        assert st.profile is Profile.PUBLIC
        assert raw.value == b"public"          # 真的写进了共享内存
        assert st.mode is Mode.AVATAR          # 换面具不影响模式

    def test_absent_carrier_defaults_to_private(self):
        st, _ = make_state()
        assert st.profile is Profile.PRIVATE

    def test_invalid_value_degrades_to_private(self):
        st, _ = self.make_state_with_profile()
        st._profile.value = b"garbage"
        assert st.profile is Profile.PRIVATE

    def test_supervisor_propagates_profile(self):
        from services.supervisor import Supervisor
        sup = Supervisor(CONFIG)
        svc_state = sup.shared.get("state")
        sup.state.profile = Profile.PUBLIC
        assert svc_state.profile is Profile.PUBLIC


# ---------------------------------------------------------------- BUG-A
class TestSupervisorSharedShape:
    def test_shared_carries_state_and_cmds_but_no_raw_value(self):
        """shared 只放封装对象：state(SharedState) + cmds(各服务命令队列)。

        BUG-A 的教训是"不要把裸 mp.Value 塞进 shared"（服务会误把它当 SharedState
        用）。后续新增的 cmds 是命令队列（mp.Queue）而非裸 Value，用于跨进程委托，
        不属于该教训的范畴，故一并允许；但仍要求 state 是封装对象、cmds 是 dict。
        """
        from services.supervisor import Supervisor
        sup = Supervisor(CONFIG)
        assert set(sup.shared.keys()) == {"state", "cmds"}
        assert hasattr(sup.shared["state"], "mode"), "shared['state'] 必须是 SharedState"
        assert isinstance(sup.shared["cmds"], dict)
        for q in sup.shared["cmds"].values():
            assert hasattr(q, "put") and hasattr(q, "get"), "cmds 的值必须是队列"

    def test_services_get_sharedstate_not_dict(self):
        """BaseService 从 shared 里取出来的必须是带 .mode 的对象。"""
        from services.supervisor import Supervisor
        from services.base import BaseService

        sup = Supervisor(CONFIG)
        got = sup.shared.get("state") or NullState()
        assert hasattr(got, "mode"), "shared['state'] 必须是 SharedState，而不是 dict"

        # 复刻 BaseService.__init__ 的取值方式
        class Probe(BaseService):
            name = "probe"

            def setup(self):
                pass

            def step(self):
                pass

        p = Probe.__new__(Probe)
        p.shared = sup.shared
        p.state = p.shared.get("state") or NullState()
        assert p.state.mode in (Mode.IDLE, Mode.MIRROR, Mode.AVATAR)

    def test_mode_propagates_through_supervisor(self):
        """通过 supervisor 切换模式，服务侧应立刻看到。"""
        from services.supervisor import Supervisor
        sup = Supervisor(CONFIG)
        svc_state = sup.shared.get("state")

        sup.state.mode = Mode.AVATAR
        assert svc_state.mode is Mode.AVATAR

        sup.state.mode = Mode.MIRROR
        assert svc_state.mode is Mode.MIRROR


# ---------------------------------------------------------------- 静态防回归
class TestNoSharedModeAccess:
    def test_no_service_reads_shared_mode(self):
        """任何服务都不该写 self.shared.mode —— shared 是 dict，没有 .mode。"""
        offenders = []
        for path in (ROOT / "services").rglob("*.py"):
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]          # 注释里提到不算违规
                if "self.shared.mode" in code:
                    offenders.append(f"{path.relative_to(ROOT)}:{i}")
        assert not offenders, f"这些地方仍在读 self.shared.mode: {offenders}"
