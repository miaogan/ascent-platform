"""视频服务的"缺换脸权重时不崩 + 失败不刷屏"。

两个真实问题：

1. `inswapper_128.onnx` 官方仅限非商业研究、无公开直链，往往是最后才到位
   的那份权重。以前 `setup()` 里直接 `get_model(...)`，缺了就是抛异常 →
   `run()` 记 "crashed" → 整个 video 进程挂掉。于是"只想先调通音频链路"
   也做不到。现在缺权重走直通，但**必须说出来**——否则画面里是别人的脸，
   日志却写 "video pipeline ready"，这是最典型的一种"假装在工作"。

2. 换脸失败原来每帧 `log.exception`。30fps 下持续失败就是每秒 30 条完整
   堆栈：日志被淹、写盘拖慢帧率，而真正有用的第一条反而找不到了。
   现在第一次打完整堆栈，之后只计数、每 100 条汇总一次。
"""
from __future__ import annotations

import logging
import sys
import types

import pytest

from services.video.main import VideoService


class _Log:
    """记录调用，替代 logging.Logger（VideoService 用的是自己造的 logger）。"""

    def __init__(self):
        self.exceptions = 0
        self.warnings: list[str] = []
        self.infos: list[str] = []

    def exception(self, msg, *a):
        self.exceptions += 1

    def warning(self, msg, *a):
        self.warnings.append(msg % a if a else msg)

    def info(self, msg, *a):
        self.infos.append(msg % a if a else msg)


class _Cfg:
    class video:
        def __init__(self, swapper, face_model="models/face/buffalo_l"):
            self.swapper = swapper
            self.face_model = face_model
            self.enhancer = "none"

    def __init__(self, swapper):
        self.video = _Cfg.video(swapper)


class _Queue:
    def __init__(self, items=None):
        self.items = list(items or [])
        self.out = []

    def get(self, timeout=0):
        return self.items.pop(0) if self.items else None

    def put(self, pkt):
        self.out.append(pkt)
        return False


class _Pkt:
    def __init__(self, data="frame"):
        self.data = data
        self.pts_ns = 0
        self._t = {}

    def touch(self, name):
        self._t[name] = 0

    def stage_latency_ms(self, a, b):
        return 1.0


@pytest.fixture
def fake_insightface(monkeypatch):
    """造一个假的 insightface，避免真的去装/加载它。"""
    calls = {"get_model": 0}

    def get_model(path, providers=None):
        calls["get_model"] += 1
        return _Swapper()

    class _Swapper:
        def __init__(self):
            self.fail = False

        def get(self, frame, face, src, paste_back=True):
            if self.fail:
                raise RuntimeError("boom")
            return "swapped:" + str(frame)

    mod = types.ModuleType("insightface")
    mod.model_zoo = types.SimpleNamespace(get_model=get_model)
    app = types.ModuleType("insightface.app")

    class FaceAnalysis:
        def __init__(self, **kw):
            self.kw = kw

        def prepare(self, **kw):
            pass

        def get(self, frame):
            return [_Face()]

    class _Face:
        bbox = [0, 0, 100, 100]

    app.FaceAnalysis = FaceAnalysis
    mod.app = app
    monkeypatch.setitem(sys.modules, "insightface", mod)
    monkeypatch.setitem(sys.modules, "insightface.app", app)
    return calls


def _svc(cfg, queues, log):
    svc = VideoService.__new__(VideoService)
    svc.cfg = cfg
    svc.queues = queues
    svc.log = log
    svc.stop_event = types.SimpleNamespace(is_set=lambda: True)
    from libs.metrics import StageMetrics
    svc.metrics = StageMetrics("video")
    from libs.mode import NullState
    svc.state = NullState()
    svc.shared = {}
    return svc


class TestMissingSwapper:
    def test_missing_weight_means_passthrough_not_crash(self, tmp_path, fake_insightface,
                                                       monkeypatch):
        import numpy as np
        monkeypatch.setattr(np, "load", lambda p: "src_face")
        cfg = _Cfg(str(tmp_path / "inswapper_128.onnx"))   # 文件不存在
        log = _Log()
        svc = _svc(cfg, {"raw_frames": _Queue(), "swapped_frames": _Queue()}, log)

        svc.setup()                       # 以前这里会抛异常把进程带崩
        assert svc.swapper is None
        assert fake_insightface["get_model"] == 0
        assert any("直通" in w for w in log.warnings)
        assert any("直通" in i or "未换脸" in i for i in log.infos)

    def test_present_weight_still_loads(self, tmp_path, fake_insightface, monkeypatch):
        import numpy as np
        monkeypatch.setattr(np, "load", lambda p: "src_face")
        p = tmp_path / "inswapper_128.onnx"
        p.write_bytes(b"\0" * 16)
        cfg = _Cfg(str(p))
        log = _Log()
        svc = _svc(cfg, {"raw_frames": _Queue(), "swapped_frames": _Queue()}, log)

        svc.setup()
        assert svc.swapper is not None
        assert fake_insightface["get_model"] == 1
        assert "on" in " ".join(log.infos)

    def test_load_error_falls_back_to_passthrough(self, tmp_path, fake_insightface,
                                                  monkeypatch):
        import numpy as np
        monkeypatch.setattr(np, "load", lambda p: "src_face")
        p = tmp_path / "inswapper_128.onnx"
        p.write_bytes(b"\0" * 16)

        def boom(path, providers=None):
            raise RuntimeError("invalid onnx")

        mod = sys.modules["insightface"]
        monkeypatch.setattr(mod.model_zoo, "get_model", boom)
        cfg = _Cfg(str(p))
        log = _Log()
        svc = _svc(cfg, {"raw_frames": _Queue(), "swapped_frames": _Queue()}, log)

        svc.setup()                       # 同样不该崩
        assert svc.swapper is None
        assert any("直通" in w for w in log.warnings)


class TestSwapFailureDoesNotFloodLog:
    def test_only_one_full_traceback(self, tmp_path, fake_insightface, monkeypatch):
        """回归：30fps 下持续失败，不能每帧都打完整堆栈。"""
        import numpy as np
        monkeypatch.setattr(np, "load", lambda p: "src_face")
        p = tmp_path / "inswapper_128.onnx"
        p.write_bytes(b"\0" * 16)
        cfg = _Cfg(str(p))
        log = _Log()
        in_q = _Queue([_Pkt("f%d" % i) for i in range(250)])
        out_q = _Queue()
        svc = _svc(cfg, {"raw_frames": in_q, "swapped_frames": out_q}, log)
        svc.setup()
        svc.swapper.fail = True            # 每帧都失败

        for _ in range(250):
            svc.step()

        assert svc._swap_failures == 250
        assert log.exceptions == 1, "完整堆栈只应打一次，实际 %d 次" % log.exceptions
        # 每 100 条给一次汇总，250 次 → 第 100、200 两次
        assert sum("累计失败" in w for w in log.warnings) == 2
        # 画面不能因此断流
        assert len(out_q.out) == 250

    def test_success_path_swaps(self, tmp_path, fake_insightface, monkeypatch):
        import numpy as np
        monkeypatch.setattr(np, "load", lambda p: "src_face")
        p = tmp_path / "inswapper_128.onnx"
        p.write_bytes(b"\0" * 16)
        cfg = _Cfg(str(p))
        log = _Log()
        in_q = _Queue([_Pkt("f1")])
        out_q = _Queue()
        svc = _svc(cfg, {"raw_frames": in_q, "swapped_frames": out_q}, log)
        svc.setup()

        svc.step()
        assert svc._swap_failures == 0
        assert out_q.out[0].data == "swapped:f1"
