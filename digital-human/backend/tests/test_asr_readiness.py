"""本地 ASR 的加载与降级。

守的是 `_load_asr` 之前的三个坑：
    1. 只 catch ImportError → 权重没下完 / 显存不够都会把服务带崩
    2. device/compute_type 写死 cuda+float16 → 8GB 卡上必然和别的模型抢显存
    3. 降级无声 → 不知道是"没听清"还是"根本没在听"

以及一个接口一致性问题：StubASR.transcribe 返回 str，
真 WhisperModel 返回 (segments, info)。调用方靠 produces_text() 区分，
不能无脑解包。
"""
from __future__ import annotations

import importlib.util
import os

import pytest

from services.audio import asr as asr_mod
from services.audio.asr import (
    StubASR,
    _weights_present,
    asr_readiness,
    build_asr,
    resolve_device,
    resolve_model_path,
    transcribe_guarded,
)


class TestWeightsPresent:
    def test_missing_dir(self, tmp_path):
        ok, msg = _weights_present(str(tmp_path / "nope"))
        assert ok is False and "目录不存在" in msg

    def test_config_only(self, tmp_path):
        d = tmp_path / "m"
        d.mkdir()
        (d / "config.json").write_text("{}", encoding="utf-8")
        ok, msg = _weights_present(str(d))
        assert ok is False and "权重未下载" in msg

    def test_incomplete(self, tmp_path):
        d = tmp_path / "m"
        d.mkdir()
        (d / "model.bin").write_bytes(b"x" * 100)
        (d / "model.bin.incomplete").write_bytes(b"y" * 5)
        ok, msg = _weights_present(str(d))
        assert ok is False and "未完成" in msg

    def test_ready(self, tmp_path, monkeypatch):
        d = tmp_path / "m"
        d.mkdir()
        (d / "model.bin").write_bytes(b"x" * 4096)
        monkeypatch.setattr(asr_mod, "_MIN_WEIGHT_BYTES", 1024)
        ok, msg = _weights_present(str(d))
        assert ok is True and "权重文件" in msg


class TestResolveDevice:
    def test_explicit_cuda_is_respected(self):
        """显式写 cuda 就要给 cuda——不偷偷改成 cpu。"""
        assert resolve_device("cuda")[0] == "cuda"

    def test_explicit_cpu_is_respected(self):
        assert resolve_device("cpu")[0] == "cpu"

    def test_auto_falls_back_without_cuda(self, monkeypatch):
        monkeypatch.setattr(asr_mod, "_cuda_usable", lambda: False)
        dev, why = resolve_device("auto")
        assert dev == "cpu"
        assert "未检测到 CUDA" in why

    def test_auto_uses_cuda_when_present(self, monkeypatch):
        monkeypatch.setattr(asr_mod, "_cuda_usable", lambda: True)
        assert resolve_device("auto")[0] == "cuda"

    def test_empty_string_treated_as_auto(self):
        assert resolve_device("")[0] in ("cpu", "cuda")


class TestAsrReadiness:
    def test_package_missing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(importlib.util, "find_spec", lambda n: None)
        ok, why, _ = asr_readiness(str(tmp_path), "large-v3-turbo")
        assert ok is False and "包未安装" in why

    def test_weights_missing(self, tmp_path, monkeypatch):
        """目录在、但只有配置文件的 HF 半途下载。"""
        monkeypatch.setattr(importlib.util, "find_spec", lambda n: object())
        d = tmp_path / "large-v3-turbo"
        d.mkdir()
        (d / "config.json").write_text("{}", encoding="utf-8")
        ok, why, _ = asr_readiness(str(tmp_path), "large-v3-turbo")
        assert ok is False and "权重未下载" in why

    def test_model_dir_absent_names_the_path(self, tmp_path, monkeypatch):
        """目录压根不存在时，要把完整路径说出来，别只说"权重未下载"。"""
        monkeypatch.setattr(importlib.util, "find_spec", lambda n: object())
        ok, why, _ = asr_readiness(str(tmp_path), "large-v3-turbo")
        assert ok is False and "目录不存在" in why
        assert "large-v3-turbo" in why

    def test_float16_downgraded_on_cpu(self, tmp_path, monkeypatch):
        """CPU 上 int8_float16 没意义（float16 反而更慢），要自动换成 int8。"""
        monkeypatch.setattr(importlib.util, "find_spec", lambda n: object())
        monkeypatch.setattr(asr_mod, "_weights_present", lambda d: (True, "ok"))
        monkeypatch.setattr(asr_mod, "_cuda_usable", lambda: False)
        ok, _why, params = asr_readiness(str(tmp_path), "m", "auto", "int8_float16")
        assert ok is True
        assert params["device"] == "cpu"
        assert params["compute_type"] == "int8"


class TestBuildAsr:
    def test_returns_stub_when_not_ready(self, tmp_path, monkeypatch):
        monkeypatch.setattr(asr_mod, "asr_readiness",
                            lambda *a, **k: (False, "权重未下载", {}))
        eng, why = build_asr(model_root=str(tmp_path))
        assert isinstance(eng, StubASR)
        assert "权重未下载" in why

    def test_returns_real_model_when_ready(self, tmp_path, monkeypatch):
        monkeypatch.setattr(asr_mod, "asr_readiness",
                            lambda *a, **k: (True, "ok",
                                             {"device": "cpu", "compute_type": "int8"}))

        class Fake:
            def __init__(self, *a, **kw):
                self.kw = kw

        import sys, types
        mod = types.ModuleType("faster_whisper")
        mod.WhisperModel = Fake
        monkeypatch.setitem(sys.modules, "faster_whisper", mod)
        eng, desc = build_asr(model_root=str(tmp_path), model_name="m")
        assert isinstance(eng, Fake)
        assert eng.kw["compute_type"] == "int8"
        assert "WhisperModel" in desc

    def test_load_failure_does_not_raise(self, tmp_path, monkeypatch):
        """以前这里会直接抛——现在必须降级并留下原因。"""
        monkeypatch.setattr(asr_mod, "asr_readiness",
                            lambda *a, **k: (True, "ok",
                                             {"device": "cuda", "compute_type": "float16"}))

        def boom(*a, **kw):
            raise RuntimeError("CUDA out of memory")

        import sys, types
        mod = types.ModuleType("faster_whisper")
        mod.WhisperModel = boom
        monkeypatch.setitem(sys.modules, "faster_whisper", mod)
        eng, why = build_asr(model_root=str(tmp_path), model_name="m")
        assert isinstance(eng, StubASR)
        assert "CUDA out of memory" in why
        assert "体检已过" in why, "要说明体检是过的，别让人再去查权重"


class TestResolveModelPath:
    """faster-whisper 的路径解析坑（实测）。

    传裸模型名 "large-v3-turbo" 时，faster-whisper 会当成 HF repo 去另下
    一个仓库（mobiuslabsgmbh/faster-whisper-large-v3-turbo），
    而不是用已经下好的 models/asr/large-v3-turbo。结果：权重明明在，
    它却重新下载、半途失败、留下坏缓存，报 "model.bin is incomplete"
    ——错误信息和真正原因（路径解析）毫无关系。
    """

    def test_joins_root_and_name_when_dir_exists(self, tmp_path):
        (tmp_path / "m").mkdir()
        p = resolve_model_path(str(tmp_path), "m")
        assert os.path.isdir(p)

    def test_existing_dir_passes_through(self, tmp_path):
        p = str(tmp_path / "m")
        os.makedirs(p)
        assert resolve_model_path("whatever", p) == p

    def test_path_with_separator_passes_through(self):
        assert resolve_model_path("models/asr", "some\\dir") == "some\\dir"

    def test_bare_name_falls_back_when_dir_absent(self, tmp_path):
        """目录不存在就退回原值，让 faster-whisper 自己走 HF——
        别把不存在的目录硬塞进去，那会让路径问题伪装成网络问题。"""
        assert resolve_model_path(str(tmp_path), "nope") == "nope"

    def test_empty_name(self):
        assert resolve_model_path("models/asr", "") == ""


class TestHallucinationGuard:
    """静音幻觉防线——这是实测出来的，不是理论推测。

    本机喂 3 秒纯静音，Whisper 吐出 "优优独播剧场…"，
    且 no_speech_prob=0.000（对自己极其自信），
    所以 no_speech_threshold 参数救不了，只能靠 vad_filter + 显式过滤。
    """

    class _Seg:
        def __init__(self, text, no_speech=0.0, logprob=-0.2):
            self.text = text
            self.no_speech_prob = no_speech
            self.avg_logprob = logprob

    class _Model:
        def __init__(self, segs):
            self.segs = segs
            self.kw = None

        def transcribe(self, audio, **kw):
            self.kw = kw
            return list(self.segs), {}

    def test_vad_filter_is_forced_on(self):
        """调用方忘了传 vad_filter 也要兜住。"""
        m = self._Model([self._Seg("你好")])
        transcribe_guarded(m, "audio")
        assert m.kw.get("vad_filter") is True

    def test_caller_can_still_override(self):
        m = self._Model([])
        transcribe_guarded(m, "audio", vad_filter=False)
        assert m.kw["vad_filter"] is False

    def test_silence_hallucination_is_dropped(self):
        """高 no_speech_prob 的段必须丢掉，哪怕模型给了文本。"""
        m = self._Model([self._Seg("优优独播剧场", no_speech=0.95)])
        assert transcribe_guarded(m, "audio") == ""

    def test_normal_speech_is_kept(self):
        m = self._Model([self._Seg("你好，今天怎么样", no_speech=0.01)])
        assert transcribe_guarded(m, "audio") == "你好，今天怎么样"

    def test_multiple_segments_concatenated(self):
        m = self._Model([self._Seg("你好", 0.01), self._Seg("很高兴见到你", 0.02)])
        assert transcribe_guarded(m, "audio") == "你好很高兴见到你"

    def test_logprob_filter_off_by_default(self):
        """默认不开：真实噪声语音可能被误杀，等有语料调过再说。"""
        m = self._Model([self._Seg("有点含糊的一句话", 0.01, logprob=-2.5)])
        assert transcribe_guarded(m, "audio") == "有点含糊的一句话"

    def test_logprob_filter_when_enabled(self):
        m = self._Model([self._Seg("含糊", 0.01, logprob=-2.5)])
        assert transcribe_guarded(m, "audio", min_logprob=-1.0) == ""


class TestStubIsHonest:
    def test_produces_text_false(self):
        assert StubASR().produces_text() is False

    def test_describe_carries_reason(self):
        assert "权重未下载" in StubASR("权重未下载").describe()

    def test_transcribe_returns_empty_string(self):
        """注意：返回 str，不是 (segments, info)。调用方靠 produces_text() 区分。"""
        assert StubASR().transcribe("fake") == ""


class TestDeviceDefault:
    def test_config_default_is_auto(self):
        """默认必须是 auto。

        显式 "cuda" 在 resolve_device() 里直接返回、不检测可用性——无 GPU 机器
        加载失败后走 StubASR（静音），用户只会以为麦克风坏了。auto 才会退回 CPU。
        """
        from libs.config import DialogueConfig
        assert DialogueConfig().asr_device == "auto"

    def test_example_config_does_not_pin_cuda(self):
        """样例配置不能写死 cuda，否则会覆盖上面的新默认值。"""
        from pathlib import Path
        p = Path(__file__).resolve().parents[1] / "configs" / "default.example.yaml"
        if p.exists():
            assert "asr_device: cuda" not in p.read_text(encoding="utf-8")
