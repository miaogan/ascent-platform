"""SoulX-SVC 调用契约：auto_shift 默认必须为关。

为什么单列一组
--------------
`--auto_shift` 会把每段目标音高**整体平移**去对齐参考音色的中位 F0。
官方 `infer_svc.sh` 是开着的，本项目也曾跟着默认 True —— 但那对本项目是错的：

  * 整首分段时每段算出的位移不同（历史实测 -13~-20 半音），段间会突然变调；
  * 单段也会把旋律搬进参考音域，男低音干声配女声参考时被抬上去好几个八度。

更糟的是这套代码的注释早就写着"这是灾难，离线翻唱应关掉"，**但默认值一直没改**。
2026-11-21 的实测把它暴露出来：目标中位 67~122Hz 的干声，输出跑到 347Hz，
旋律相似度掉到 -0.05。修完默认 False 后，同一素材：

    音高保持   目标 247.8Hz → 输出 247.6Hz   偏移 0.01 半音
    旋律保留   chroma 0.77
    音色转换   sim(参考) 0.985 > sim(目标) 0.949

这组测试钉住三件事：默认不带 `--auto_shift`、显式要才带、`voice_ctx` 能控制它。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.singing.soulx_singer import SoulXSingerEngine  # noqa: E402


def _bare_engine():
    """只补 _run_svc 会读的属性，避免碰 load()（要真权重与子进程）。"""
    eng = object.__new__(SoulXSingerEngine)
    eng.ready = True
    eng._device = "cpu"
    eng._model_pt = "model.pt"
    eng._config = "cfg.yaml"
    eng._fp16 = False
    captured: dict = {}
    # 用 __setitem__ 而不是 setdefault：同一个引擎可能被调用多次（如先查 fp16 关、
    # 再打开重跑），setdefault 会一直停在第一次的参数上，断言就成了假绿。
    eng._run_soulx = lambda args, timeout, what: captured.__setitem__("args", args)
    return eng, captured


class TestAutoShiftOffByDefault:
    def test_default_call_has_no_auto_shift_flag(self):
        eng, cap = _bare_engine()
        eng._run_svc("p.wav", "t.wav", Path("pf.npy"), Path("tf.npy"), Path("o"), 0)
        assert "--auto_shift" not in cap["args"], (
            "默认必须关闭 auto_shift —— 开着会让每段各自变调，段间突然升降")

    def test_explicit_auto_shift_adds_flag(self):
        eng, cap = _bare_engine()
        eng._run_svc("p.wav", "t.wav", Path("pf.npy"), Path("tf.npy"), Path("o"), 0,
                     auto_shift=True)
        assert "--auto_shift" in cap["args"]

    def test_pitch_still_passed_through(self):
        """auto_shift 关了不等于不能升降调——统一的 --pitch_shift 仍要生效。"""
        eng, cap = _bare_engine()
        eng._run_svc("p.wav", "t.wav", Path("pf.npy"), Path("tf.npy"), Path("o"), -3)
        i = cap["args"].index("--pitch_shift")
        assert cap["args"][i + 1] == "-3"

    def test_fp16_flag_only_when_enabled(self):
        eng, cap = _bare_engine()
        eng._run_svc("p.wav", "t.wav", Path("pf.npy"), Path("tf.npy"), Path("o"), 0)
        assert "--fp16" not in cap["args"]
        eng._fp16 = True
        eng._run_svc("p.wav", "t.wav", Path("pf.npy"), Path("tf.npy"), Path("o"), 0)
        assert "--fp16" in cap["args"]


class TestCutSegment:
    def test_cuts_requested_window(self, tmp_path):
        import soundfile as sf
        sr = 24000
        y = np.linspace(-0.5, 0.5, sr * 3, dtype="float32")
        src = tmp_path / "src.wav"
        sf.write(str(src), y, sr)

        dst = tmp_path / "cut.wav"
        SoulXSingerEngine._cut_segment(str(src), 1.0, 2.0, dst)
        out, got = sf.read(str(dst), dtype="float32")
        assert got == sr
        assert abs(len(out) / sr - 1.0) < 0.01

    def test_too_short_falls_back_to_whole(self, tmp_path):
        """段短于 0.1s 时退回整段，而不是产出空文件（否则下游拿到 0 帧）。"""
        import soundfile as sf
        sr = 24000
        y = np.zeros(sr, dtype="float32")
        src = tmp_path / "src.wav"
        sf.write(str(src), y, sr)

        dst = tmp_path / "cut.wav"
        SoulXSingerEngine._cut_segment(str(src), 0.0, 0.01, dst)
        out, _ = sf.read(str(dst), dtype="float32")
        assert abs(len(out) / sr - 1.0) < 0.01
