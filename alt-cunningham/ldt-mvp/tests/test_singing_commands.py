"""唱歌进程的命令消费契约测试（supervisor ↔ singing 是一条链的两端）。

supervisor 拿不到 singing 进程实例，只能把 submit_song / stop_song 投到
``shared["cmds"]["singing"]`` 队列（见 services/supervisor.py::_delegate_singing）。
这里钉住另一端：SingingService 在 step() 里自取该队列并落到实例方法，
且 payload 里的 SongTrack dict 能被正确还原。
"""
from __future__ import annotations

import queue
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.config import AppConfig  # noqa: E402
from libs.mode import Mode  # noqa: E402
from libs.queues import LatestQueue  # noqa: E402
from libs.singing_packets import LyricLine, MelodySegment, SongTrack  # noqa: E402
from services.singing.main import SingingService  # noqa: E402


class SimpleCmdQueue:
    """同进程测试用的最小命令队列：不复制到管道，避免 LatestQueue 双通道
    在同一进程里把同一条命令读两遍（见文件顶部注释）。"""

    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()

    def put(self, item) -> None:
        self._q.put(item)

    def get(self, timeout: float = 0.0):
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def __len__(self) -> int:
        return self._q.qsize()


class FakeState:
    def __init__(self, mode=Mode.SINGING):
        self.mode = mode


def make_singing(mode=Mode.SINGING, with_cmdq=True):
    cfg = AppConfig()
    cfg.singing.engine = "passthrough"
    qs = {
        "converted_audio": LatestQueue(16),
        "converted_audio_mouth": LatestQueue(16),
        "raw_audio": LatestQueue(8),
    }
    cmds = {"singing": SimpleCmdQueue()} if with_cmdq else {}
    svc = SingingService(cfg, qs, threading.Event(), {"state": FakeState(mode), "cmds": cmds})
    svc.setup()
    return svc, qs, cmds


def sample_track_dict() -> dict:
    return {
        "title": "测试曲",
        "lyrics": [{"text": "你好", "start_s": 0.0, "end_s": 1.0, "voice": "avatar"}],
        "melody": [{"start_s": 0.0, "end_s": 1.0, "f0_mode": "notes", "f0": "C4"}],
        "source_dry_path": "/tmp/dry.wav",
        "duration_s": 1.0,
    }


class TestTrackFromDict:
    def test_roundtrip_restores_subobjects(self):
        track = SongTrack.from_dict(sample_track_dict())
        assert track.title == "测试曲"
        assert isinstance(track.lyrics[0], LyricLine)
        assert track.lyrics[0].text == "你好"
        assert isinstance(track.melody[0], MelodySegment)
        assert track.melody[0].f0_mode == "notes"
        assert track.melody[0].f0 == "C4"
        # 还原后应通过基本校验（lyrics / melody 都非空，时间合法）
        assert track.validate() == []

    def test_accepts_already_constructed_subobjects(self):
        track = SongTrack.from_dict({
            "title": "x",
            "lyrics": [LyricLine("a", 0.0, 1.0)],
            "melody": [MelodySegment(0.0, 1.0, "curve_hz", [220.0])],
        })
        assert isinstance(track.lyrics[0], LyricLine)
        assert isinstance(track.melody[0], MelodySegment)


class TestCommandConsumption:
    # 注意：这里用 SimpleCmdQueue 而不是 LatestQueue——LatestQueue 的双通道
    # （_local + _pipe）在同一进程里会把同一条命令读两遍，导致“stop 后再 submit”
    # 这类顺序敏感用例偶发红。生产环境投递在 supervisor 进程、消费在 singing
    # 子进程，只走 _pipe，不会重复；测试里用单通道队列即可。

    def test_step_consumes_command_and_submits(self):
        svc, qs, cmds = make_singing()
        cmds["singing"].put({"cmd": "submit_song", "payload": {"track": sample_track_dict()}})
        svc.step()
        assert len(cmds["singing"]) == 0        # 命令已被取走
        assert svc._job_seq >= 1
        svc.teardown()

    def test_submit_restores_track(self):
        """直接调 _poll_commands，绕开 worker 轮询 _current 的竞态。"""
        svc, qs, cmds = make_singing()
        cmds["singing"].put({"cmd": "submit_song", "payload": {"track": sample_track_dict()}})
        svc._poll_commands()
        assert svc._current is not None
        assert svc._current.track.title == "测试曲"
        assert svc._current.track.melody[0].f0 == "C4"
        svc.teardown()

    def test_submit_song_accepts_bare_track_payload(self):
        """payload 直接就是 track dict（没有外层 track 键）也应能还原。"""
        svc, qs, cmds = make_singing()
        cmds["singing"].put({"cmd": "submit_song", "payload": sample_track_dict()})
        svc._poll_commands()
        assert svc._job_seq >= 1
        assert svc._current.track.title == "测试曲"
        svc.teardown()

    def test_stop_song_cancels_current(self):
        svc, qs, cmds = make_singing()
        cmds["singing"].put({"cmd": "submit_song", "payload": {"track": sample_track_dict()}})
        svc._poll_commands()
        assert svc._current is not None
        cmds["singing"].put({"cmd": "stop_song", "payload": {}})
        svc._poll_commands()
        assert svc._current is None
        assert svc._cancel.is_set()
        svc.teardown()

    def test_stop_then_submit_works_again(self):
        """stop_song 后必须能再次提交——_cancel 标记不能被永久卡住。"""
        svc, qs, cmds = make_singing()
        cmds["singing"].put({"cmd": "submit_song", "payload": {"track": sample_track_dict()}})
        svc._poll_commands()
        cmds["singing"].put({"cmd": "stop_song", "payload": {}})
        svc._poll_commands()
        assert svc._cancel.is_set()
        before = svc._job_seq
        cmds["singing"].put({"cmd": "submit_song", "payload": {"track": sample_track_dict()}})
        svc._poll_commands()
        assert svc._job_seq > before
        assert not svc._cancel.is_set()      # submit 清掉了旧取消标记
        svc.teardown()

    def test_skip_segments_passed_through(self):
        svc, qs, cmds = make_singing()
        cmds["singing"].put({
            "cmd": "submit_song",
            "payload": {"track": sample_track_dict(), "skip_segments": [0]},
        })
        svc._poll_commands()
        assert svc._current.skip_segments == {0}
        svc.teardown()

    def test_unknown_command_is_ignored_not_crash(self):
        svc, qs, cmds = make_singing()
        cmds["singing"].put({"cmd": "nonsense", "payload": {}})
        svc.step()          # 不应抛异常
        assert svc._job_seq == 0
        svc.teardown()

    def test_bad_payload_does_not_break_step(self):
        svc, qs, cmds = make_singing()
        # track 不是 dict 也不是 SongTrack → from_dict 会 AttributeError，被就地吞掉
        cmds["singing"].put({"cmd": "submit_song", "payload": {"track": 123}})
        svc.step()
        assert svc._job_seq == 0
        svc.teardown()

    def test_without_command_queue_is_noop(self):
        svc, qs, cmds = make_singing(with_cmdq=False)
        assert svc.cmd_q is None
        svc.step()          # 无队列不应崩
        assert svc._job_seq == 0
        svc.teardown()

    def test_command_consumed_even_when_not_singing_mode(self):
        """即便当前不是 SINGING 模式，也先把命令取走，避免投递的命令被漏掉。"""
        svc, qs, cmds = make_singing(mode=Mode.IDLE)
        cmds["singing"].put({"cmd": "submit_song", "payload": {"track": sample_track_dict()}})
        svc.step()
        assert len(cmds["singing"]) == 0        # 队列已清空
        assert svc._job_seq >= 1
        svc.teardown()
