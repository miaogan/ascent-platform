"""TTS 引擎分派：按模型目录里的官方 yaml 选 CosyVoice2 / CosyVoice3。

锁三件事（都不需要 GPU / 权重）：
    1. ``_is_cosyvoice3_dir`` 只认磁盘上真实存在的 ``cosyvoice3.yaml``；
    2. CV2 目录仍走原来的 ``CosyVoice2(model_dir, load_jit=False, ...)``
       —— 不能因为加 CV3 支持而改坏 CV2 的构造参数（CV3 没有 load_jit）；
    3. CV3 目录走 ``AutoModel(model_dir=..., fp16=True)``。

之所以要单独钉：tts.py 里这段是"按目录分叉"的隐式契约，靠人眼 review 很容易
在后续重构里把某条分支漏掉，而漏掉的症状是**只有真加载模型时才炸**
（在 8GB 机器上还要等几十秒下载/加载），单测必须在这里拦住。
"""
from __future__ import annotations

import sys
import types

import numpy as np
import pytest

import services.audio.tts as tts


class _FakeSpeech:
    """模拟 ``tts_speech``：只实现 stream() 用到的 squeeze/cpu/numpy。"""

    def squeeze(self, *_a):
        return self

    def cpu(self):
        return self

    def numpy(self):
        return np.zeros(240, dtype="float32")


class _FakeModel:
    """记录 inference_* 调用；yield 一个可被 stream() 消费的输出。"""

    def __init__(self, calls: dict) -> None:
        self.calls = calls
        self.sample_rate = 24000

    def _record(self, name, *args, **kwargs):
        self.calls[name] = (args, kwargs)
        yield {"tts_speech": _FakeSpeech()}

    def inference_zero_shot(self, *args, **kwargs):
        return self._record("zero_shot", *args, **kwargs)

    def inference_cross_lingual(self, *args, **kwargs):
        return self._record("cross_lingual", *args, **kwargs)


def _install_fake_cosyvoice(monkeypatch, calls: dict) -> None:
    """把 cosyvoice 包换成只记录构造/推理调用的假模块（同时隔离真 torch）。"""
    class FakeCosyVoice2:
        def __init__(self, *args, **kwargs):        # noqa: D401
            calls["cv2"] = (args, kwargs)
            self.inner = _FakeModel(calls)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    class FakeAutoModel(_FakeModel):
        def __init__(self, *args, **kwargs):
            super().__init__(calls)
            calls["auto"] = (args, kwargs)

    inner = types.ModuleType("cosyvoice.cli.cosyvoice")
    inner.CosyVoice2 = FakeCosyVoice2
    inner.AutoModel = FakeAutoModel

    monkeypatch.setitem(sys.modules, "cosyvoice", types.ModuleType("cosyvoice"))
    monkeypatch.setitem(sys.modules, "cosyvoice.cli", types.ModuleType("cosyvoice.cli"))
    monkeypatch.setitem(sys.modules, "cosyvoice.cli.cosyvoice", inner)
    monkeypatch.setitem(sys.modules, "torch", types.ModuleType("torch"))
    monkeypatch.setattr(tts, "_prime_cosyvoice_path",
                        lambda root="": root or "fake-root")


@pytest.mark.parametrize("filename, expected", [
    ("cosyvoice3.yaml", True),
    ("cosyvoice2.yaml", False),
    ("cosyvoice.yaml", False),
])
def test_is_cosyvoice3_dir(tmp_path, filename, expected):
    (tmp_path / filename).write_text("{}", encoding="utf-8")
    assert tts._is_cosyvoice3_dir(str(tmp_path)) is expected


def test_is_cosyvoice3_dir_missing_dir_false(tmp_path):
    assert tts._is_cosyvoice3_dir(str(tmp_path / "nope")) is False
    assert tts._is_cosyvoice3_dir("") is False


def test_cv2_dir_keeps_the_original_constructor(monkeypatch, tmp_path):
    (tmp_path / "cosyvoice2.yaml").write_text("{}", encoding="utf-8")
    calls: dict = {}
    _install_fake_cosyvoice(monkeypatch, calls)

    tts.CosyVoiceTTS(str(tmp_path), "w.wav", "转录", log=None)

    assert "cv2" in calls and "auto" not in calls, "CV2 目录不许走 AutoModel"
    args, kwargs = calls["cv2"]
    assert args[0] == str(tmp_path)
    assert kwargs == {"load_jit": False, "load_trt": False, "fp16": True}, (
        "CV2 的构造参数被改动了：%r" % (kwargs,))


def test_cv3_dir_uses_automodel_without_load_jit(monkeypatch, tmp_path):
    (tmp_path / "cosyvoice3.yaml").write_text("{}", encoding="utf-8")
    calls: dict = {}
    _install_fake_cosyvoice(monkeypatch, calls)

    tts.CosyVoiceTTS(str(tmp_path), "w.wav", "转录", log=None)

    assert "auto" in calls and "cv2" not in calls, "CV3 目录必须走 AutoModel"
    _args, kwargs = calls["auto"]
    assert kwargs["model_dir"] == str(tmp_path)
    assert kwargs["fp16"] is True
    assert "load_jit" not in kwargs, (
        "CosyVoice3.__init__ 没有 load_jit 参数，传了会 TypeError")


def test_cv3_zero_shot_prefixes_prompt_text(monkeypatch, tmp_path):
    """CV3 零样本必须把系统前缀拼在参考音逐字稿前面（官方 example 格式）。

    缺 <|endofprompt|> 时 CosyVoice3LM 在后台线程 assert，主线程只会等结果——
    表现为"合成卡死"，所以在适配层钉死。
    """
    (tmp_path / "cosyvoice3.yaml").write_text("{}", encoding="utf-8")
    calls: dict = {}
    _install_fake_cosyvoice(monkeypatch, calls)

    eng = tts.CosyVoiceTTS(str(tmp_path), "w.wav", "参考音逐字稿", log=None)
    list(eng.stream("你好", 48000))

    args, _kwargs = calls["zero_shot"]
    prompt_text = args[1]
    assert prompt_text.startswith(tts._CV3_SYS_PREFIX)
    assert prompt_text.endswith("参考音逐字稿")
    assert "cross_lingual" not in calls


def test_cv3_cross_lingual_prefixes_text(monkeypatch, tmp_path):
    """CV3 跨语种没有 prompt_text，前缀必须拼在正文前面，否则同样卡死。"""
    (tmp_path / "cosyvoice3.yaml").write_text("{}", encoding="utf-8")
    calls: dict = {}
    _install_fake_cosyvoice(monkeypatch, calls)

    eng = tts.CosyVoiceTTS(str(tmp_path), "w.wav", "", log=None)
    list(eng.stream("你好", 48000))

    args, _kwargs = calls["cross_lingual"]
    tts_text = args[0]
    assert tts_text.startswith(tts._CV3_SYS_PREFIX)
    assert tts_text.endswith("你好")
    assert "zero_shot" not in calls


def test_cv2_does_not_get_the_cv3_prefix(monkeypatch, tmp_path):
    """CV2 目录的行为必须逐字节不变：不拼 CV3 系统前缀。"""
    (tmp_path / "cosyvoice2.yaml").write_text("{}", encoding="utf-8")
    calls: dict = {}
    _install_fake_cosyvoice(monkeypatch, calls)

    eng = tts.CosyVoiceTTS(str(tmp_path), "w.wav", "转录", log=None)
    list(eng.stream("你好", 48000))

    args, _kwargs = calls["zero_shot"]
    assert args[1] == "转录", "CV2 的 prompt_text 被改动了：%r" % (args[1],)
