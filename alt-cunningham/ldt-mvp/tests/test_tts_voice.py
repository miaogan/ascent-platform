# -*- coding: utf-8 -*-
"""EdgeTTS 兜底引擎 + 音频下发通道的测试。

核心防线：**CosyVoice 起不来时必须退到"会出声"的引擎，而不是静音占位。**
这是整条数字人链路最容易悄悄死掉的点——cosyvoice 包在 Windows 上
装不上是常态，如果 build_tts 在那里直接退静音，产品就永远没声音，
而且 /health 之外的任何地方都看不出问题。

注意：涉及真联网合成的用例全部 skip（CI 没网也不能慢），
这里只锁 API 契约与降级路径。

关于"CosyVoice 为什么没跑起来"：不是 Windows 不支持，是它必须走 conda——
pynini 在 Windows 上任何 Python 版本都没有 PyPI wheel（实测 3.9~3.13 全无），
conda-forge 才有。详见 services/audio/tts.py 顶部的实测说明。
"""
import re
from types import SimpleNamespace

import numpy as np
import pytest

from services.audio.tts import BaseTTS


def _dialogue(**kw):
    d = SimpleNamespace(
        tts_engine="cosyvoice", tts_model_dir="models/tts/CosyVoice2-0.5B",
        tts_api_url="http://127.0.0.1:9880", tts_prompt_wav="", tts_prompt_text="",
        tts_voice="zh-CN-XiaoyiNeural",
    )
    for k, v in kw.items():
        setattr(d, k, v)
    return d


@pytest.fixture(scope="module")
def edge_ready():
    from services.audio.tts import edge_tts_readiness
    ok, why = edge_tts_readiness()
    if not ok:
        pytest.skip("edge-tts 未安装（%s）" % why)
    return True


class TestEdgeTTS:
    def test_is_a_real_engine(self, edge_ready):
        """EdgeTTS 必须申报会出声——它是替代静音占位的存在，
        如果它也谎报 produces_audio()=False，链路就永远无人声。"""
        from services.audio.tts import EdgeTTS
        e = EdgeTTS()
        assert e.produces_audio() is True
        assert "EdgeTTS" in e.describe()
        assert e.voice  # 音色必须已定，空音色会在运行时随机失败

    def test_voice_override(self, edge_ready):
        from services.audio.tts import EdgeTTS
        assert EdgeTTS("zh-CN-YunxiNeural").voice == "zh-CN-YunxiNeural"
        assert EdgeTTS("").voice == EdgeTTS.DEFAULT_VOICE

    def test_stream_contract(self, edge_ready):
        """stream 必须产出非空 float32 PCM。真联网的用例手动跑，
        这里只锁产出物形状（若 CI 有网它也能过）。"""
        from services.audio.tts import EdgeTTS
        try:
            chunks = list(EdgeTTS("zh-CN-XiaoyiNeural").stream("你好", 48000))
        except Exception as e:                                # noqa: BLE001
            pytest.skip("联网合成不可用（离线环境正常）: %s" % e)
        assert chunks and all(c.dtype == np.float32 for c in chunks)
        assert sum(c.size for c in chunks) > 0


class TestFallback:
    def test_cosyvoice_down_falls_to_voice_not_silence(self, edge_ready):
        """最重要的用例：CosyVoice 起不来 → 必须退到**会出声**的引擎。"""
        from services.audio.tts import build_tts
        t = build_tts(_dialogue(tts_model_dir=" nowhere "), log=None)
        assert t.produces_audio(), \
            "CosyVoice 不可用时退到了静音占位——整条链路会永远无人声"
        assert "EdgeTTS" in t.describe()

    def test_engine_edge_direct(self, edge_ready):
        from services.audio.tts import build_tts
        t = build_tts(_dialogue(tts_engine="edge"), log=None)
        assert t.produces_audio()
        assert "EdgeTTS" in t.describe()

    def test_engine_none_is_explicitly_silent(self):
        """显式配 none 才允许静音——这是用户的选择，不是意外。"""
        from services.audio.tts import PassthroughTTS, build_tts
        t = build_tts(_dialogue(tts_engine="none"), log=None)
        assert isinstance(t, PassthroughTTS)
        assert t.produces_audio() is False


class TestWavEncoding:
    def test_roundtrip(self):
        """音频下发通道的编码器：float32 PCM → wav/b64，解码回来要对得上。"""
        from services.api.main import _pcm_to_wav_b64
        sr = 48000
        t = np.arange(sr, dtype=np.float32) / sr      # 1 秒
        pcm = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        b64 = _pcm_to_wav_b64(pcm, sr)

        import base64
        import io
        import wave
        raw = base64.b64decode(b64)
        with wave.open(io.BytesIO(raw)) as w:
            assert w.getframerate() == sr
            assert w.getnchannels() == 1
            assert w.getsampwidth() == 2
            x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        assert len(x) == len(pcm)
        # 波形不能糊掉：相关系数要高
        back = x.astype(np.float32) / 32767.0
        corr = float(np.corrcoef(pcm, back)[0, 1])
        assert corr > 0.99, "WAV 编解码后波形失真（corr=%.3f）" % corr

    def test_clips_out_of_range(self):
        """超范围值必须被裁剪——别让一个尖峰把整段音频变成爆音。"""
        from services.api.main import _pcm_to_wav_b64
        pcm = np.array([2.0, -2.0, 0.5], dtype=np.float32)
        b64 = _pcm_to_wav_b64(pcm, 16000)
        import base64
        import io
        import wave
        raw = base64.b64decode(b64)
        with wave.open(io.BytesIO(raw)) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        assert np.max(np.abs(x)) <= 32767


class TestEdgeProsodyKnobs:
    """Edge 的三件套字符串：格式错了 edge-tts 直接抛 ValueError 把整句搞挂。"""

    _PCT = re.compile(r"^[+-]\d+%$")
    _HZ = re.compile(r"^[+-]\d+Hz$")

    def _knobs(self, emo, k=1.0):
        from libs.expression import prosody_for
        from services.audio.tts import EdgeTTS
        return EdgeTTS("zh-CN-XiaoyiNeural")._prosody_knobs(prosody_for(emo, intensity=k))

    def test_format_matches_edge_validation(self, edge_ready):
        # edge_tts 用正则卡 rate/volume=^[+-]\d+%$、pitch=^[+-]\d+Hz$
        for emo in ("neutral", "positive", "excited", "curious",
                    "hesitant", "tired", "negative", "angry"):
            rate, vol, pitch = self._knobs(emo)
            assert self._PCT.match(rate), "%s 的 rate=%r 非法" % (emo, rate)
            assert self._PCT.match(vol), "%s 的 volume=%r 非法" % (emo, vol)
            assert self._HZ.match(pitch), "%s 的 pitch=%r 非法" % (emo, pitch)

    def test_none_prosody_is_neutral(self, edge_ready):
        assert self._knobs("neutral", 0.0) == ("+0%", "+0%", "+0Hz")

    def test_excited_vs_tired_are_actually_different(self, edge_ready):
        """幅度太小等于没做：兴奋和疲惫必须在三个旋钮上都拉开。"""
        er, ev, ep = self._knobs("excited")
        tr, tv, tp = self._knobs("tired")
        assert int(er[:-1]) - int(tr[:-1]) >= 20, "语速只差 %s/%s，听不出来" % (er, tr)
        assert int(ep[:-2]) - int(tp[:-2]) >= 20, "音高只差 %s/%s，听不出来" % (ep, tp)
        assert int(ev[:-1]) - int(tv[:-1]) >= 20, "音量只差 %s/%s，听不出来" % (ev, tv)

    def test_engine_declares_it_takes_prosody(self, edge_ready):
        from services.audio.tts import EdgeTTS
        assert EdgeTTS("zh-CN-XiaoyiNeural").takes_prosody() is True


class TestTrimSilence:
    """Edge 每句送 160~220ms 前导 + 730~1060ms 尾部空白（实测）。"""

    def test_cuts_both_edges(self):
        from services.audio.tts import trim_silence
        sr = 48000
        x = np.zeros(sr, dtype=np.float32)
        x[1000:5000] = 0.5                      # 中间一段有声
        out = trim_silence(x, sr)
        assert out.size < x.size
        assert out.size < 5000 - 1000 + 2 * 1440 + 1   # 只留 keep_ms 余量

    def test_keeps_the_speech(self):
        from services.audio.tts import trim_silence
        sr = 48000
        x = np.zeros(sr, dtype=np.float32)
        x[1000:5000] = 0.5
        out = trim_silence(x, sr)
        assert float(np.max(np.abs(out))) == 0.5

    def test_all_silent_returns_empty(self):
        from services.audio.tts import trim_silence
        # 全空白说明合成没出东西，留着会让口型在空白里张合
        assert trim_silence(np.zeros(4800, dtype=np.float32), 48000).size == 0

    def test_empty_input_is_safe(self):
        from services.audio.tts import trim_silence
        assert trim_silence(np.zeros(0, dtype=np.float32), 48000).size == 0


# ---------------------------------------------------------------- 韵律接线
class _RecordingTTS(BaseTTS):
    """假引擎：只记录"收到了什么"，供断言链路是否真的把韵律传下来了。

    parts 是它声称自己**原生接管**的维度：给全量三个就是"我全吃"，
    给空集就是"我什么都不吃"（上层得全程在 PCM 上落），
    给 {"rate"} 就是 CosyVoice 那种只控语速的。
    """

    def __init__(self, *, takes_prosody: bool = True,
                 parts: "set[str] | None" = None) -> None:
        self.calls: list[dict] = []
        self._takes = takes_prosody
        self._parts = ({"rate", "pitch", "energy"} if parts is None and takes_prosody
                       else set(parts or ()))

    def produces_audio(self) -> bool:
        return True

    def takes_prosody(self) -> bool:
        return self._takes

    def prosody_parts(self) -> set[str]:
        return self._parts

    def describe(self) -> str:
        return "RecordingTTS"

    def stream(self, text, sample_rate, *, prosody=None):
        self.calls.append({"text": text, "prosody": prosody})
        t = np.arange(int(sample_rate * 0.3)) / float(sample_rate)
        yield (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)


@pytest.fixture
def recording_engine():
    """把一个假引擎塞进 API 的全局状态，用完还原（别污染其它用例）。"""
    import services.api.main as api_main
    saved = dict(api_main._state)
    api_main._state.clear()
    api_main._load_state()
    # 本组测的是韵律接线，与合规语音提示无关：提示会给首句多插一次合成，
    # 把"每句一次"的调用数打乱。语音提示的契约在 test_compliance_audio.py 单独锁。
    api_main._state["config"].compliance.audio_announce = False
    eng = _RecordingTTS()
    api_main._state["tts_engine_obj"] = eng
    api_main._state["tts_built"] = True
    try:
        yield eng
    finally:
        api_main._state.clear()
        api_main._state.update(saved)


class TestProsodyIsActuallySent:
    """最重要的一组：整条链路必须真的把韵律送到引擎。

    表达层的情绪表早就存在了，但一直没接到 TTS 上——EdgeTTS 恒用 +0%/+0Hz，
    于是听起来像念旁白。这组用例锁的就是"接上了"，不是"表里有值"。
    """

    def test_one_call_per_sentence(self, recording_engine):
        import services.api.main as api_main
        hub = api_main._DriveHub()
        hub.speak("谢谢你的夸奖。我好累。")
        assert len(recording_engine.calls) == 2, recording_engine.calls

    def test_each_sentence_gets_its_own_prosody(self, recording_engine):
        """整段只套一套韵律就是念稿——每句要有自己的。"""
        import services.api.main as api_main
        hub = api_main._DriveHub()
        hub.speak("谢谢你的夸奖。我好累。")
        a, b = [c["prosody"] for c in recording_engine.calls]
        assert a is not None and b is not None
        assert a != b, "两句用了同一套韵律，等于没做情感"
        assert a.emotion != b.emotion, (a.emotion, b.emotion)

    def test_text_is_shaped_not_raw(self, recording_engine):
        """送进引擎的文本是整形过的（补了句末标点），不是原文。"""
        import services.api.main as api_main
        hub = api_main._DriveHub()
        hub.speak("谢谢你的夸奖。我好累。")
        for c in recording_engine.calls:
            assert c["text"].endswith(("。", "！", "？", "…")), c["text"]

    def test_forced_expr_wins_over_automatic(self, recording_engine):
        """前端显式选了表情，就不能被逐句分析盖掉——那是用户在指定语气。"""
        import services.api.main as api_main
        hub = api_main._DriveHub()
        hub.speak("谢谢你的夸奖。我好累。", expr="angry")
        assert len(recording_engine.calls) == 2
        for c in recording_engine.calls:
            assert c["prosody"].emotion == "angry"
        assert hub._expr == "angry"

    def test_expression_disabled_falls_back_to_one_plain_call(self, recording_engine):
        import services.api.main as api_main
        api_main._state["config"].dialogue.expression_enabled = False
        hub = api_main._DriveHub()
        hub.speak("谢谢你的夸奖。我好累。")
        assert len(recording_engine.calls) == 1
        assert recording_engine.calls[0]["prosody"] is None

    def test_pause_is_inserted_between_sentences(self, recording_engine):
        """句间停顿要算进总时长，否则口型和声音会错位。"""
        import services.api.main as api_main
        hub = api_main._DriveHub()
        dur = hub.speak("谢谢你的夸奖。我好累。")
        # 两段 0.3s 音频 + 中间一次停顿（60~260ms）
        assert dur > 600, dur
        assert dur < 600 + 260 + 60, "尾部不该再拖一坨空白：%d ms" % dur

    def test_non_prosody_engine_gets_pcm_fallback(self):
        """引擎不吃参数时，韵律要在 PCM 上落——不许悄悄丢掉。"""
        import services.api.main as api_main
        saved = dict(api_main._state)
        api_main._state.clear()
        api_main._load_state()
        api_main._state["config"].compliance.audio_announce = False
        api_main._state["tts_engine_obj"] = _RecordingTTS(takes_prosody=False)
        api_main._state["tts_built"] = True
        try:
            hub = api_main._DriveHub()
            # 兴奋说得快 → 音频更短；疲惫说得慢 → 音频更长
            fast = hub.speak("我好累", expr="excited", intensity=1.0)
            slow = hub.speak("我好累", expr="tired", intensity=1.0)
        finally:
            api_main._state.clear()
            api_main._state.update(saved)
        assert fast < slow, "PCM 兜底没生效：兴奋(%d) 应短于疲惫(%d)" % (fast, slow)

    def test_rate_owning_engine_is_not_sped_up_twice(self):
        """引擎自己控了语速（CosyVoice 的 speed），PCM 就**不许**再变一遍。

        两边都变速的后果是一句话被加速两次，快到听不清。这条锁的是
        "按 prosody_parts() 取差集"，不是笼统的 takes_prosody()。
        """
        import services.api.main as api_main
        saved = dict(api_main._state)
        api_main._state.clear()
        api_main._load_state()
        api_main._state["config"].compliance.audio_announce = False
        api_main._state["tts_engine_obj"] = _RecordingTTS(parts={"rate"})
        api_main._state["tts_built"] = True
        try:
            hub = api_main._DriveHub()
            # 引擎已经按 rate 变速了，PCM 那段若再变一次，时长会再缩一档
            dur = hub.speak("我好累", expr="excited", intensity=1.0)
        finally:
            api_main._state.clear()
            api_main._state.update(saved)
        # 0.3s 素材，只按引擎那次 rate（兴奋约 1.2 倍）缩短，约 250ms
        assert dur > 240, "rate 被算了两遍，音频被压到 %d ms" % dur

    def test_rate_owning_engine_still_gets_pcm_pitch(self):
        """只接管 rate 的引擎，pitch/energy 那两样不能跟着一起没了。"""
        from libs.expression import apply_prosody, prosody_for
        sr = 48000
        x = (0.3 * np.sin(2 * np.pi * 220 * np.arange(sr * 0.3) / sr)
             ).astype(np.float32)
        p = prosody_for("excited", intensity=1.0)
        once = apply_prosody(x, sr, p, parts={"pitch", "energy"})
        # 能量被抬起来了（兴奋更响），但长度没动——rate 没被 PCM 碰过
        assert abs(len(once) - len(x)) < 2, "PCM 不该再改时长：%d vs %d" % (
            len(once), len(x))
        assert float(np.abs(once).max()) > float(np.abs(x).max())


class TestCosyVoiceZeroShot:
    """CosyVoice 只走零样本通道，而且**必须带上参考音的逐字转录**。

    这两条不是从文档抄的，是 2026-10-21 在 RTX 4070 Laptop 8GB 上拿
    Whisper 把合成结果听写回来、跟原文对比得出的：
      ① instruct2 通道会把指令本身念出来（9 个样本无一例外，换官方祈使句也一样），
         所以情感通道整个停用，只走零样本；
      ② 零样本不传 prompt_text 会让模型跑满 max_len，吐 12 秒和原文无关的胡话。
    这台机器平时装不上 CosyVoice（必须走 conda，见 tts.py 文件头），
    所以用假模型锁住接线。假模型签名**逐字照抄**真源码——上一版是凭资料
    臆想的参数名，测试全绿而真机一调用就 TypeError。
    """

    class _T:                                   # 假 tts_speech（免装 torch）
        def __init__(self, n=1600):
            self._a = (0.2 * np.sin(np.arange(n) / 8.0)).astype(np.float32)

        def squeeze(self, *a, **k):
            return self

        def cpu(self):
            return self

        def numpy(self):
            return self._a

        def astype(self, t):
            return self._a.astype(t)

    def _make(self, monkeypatch, *, chunks=1, with_instruct2=True,
              prompt_text="参考音的逐字转录"):
        import sys
        import types

        fake = types.ModuleType("cosyvoice")
        cli = types.ModuleType("cosyvoice.cli")
        inner = types.ModuleType("cosyvoice.cli.cosyvoice")

        # 签名**逐字照抄** third_party/CosyVoice/cosyvoice/cli/cosyvoice.py
        class Model:
            sample_rate = 16000

            def __init__(self):
                self.calls = []

            def inference_zero_shot(self, tts_text, prompt_text, prompt_wav,
                                     zero_shot_spk_id='', stream=False,
                                     speed=1.0, text_frontend=True):
                self.calls.append(("zero_shot", tts_text, prompt_text,
                                   prompt_wav, speed, stream))
                # 长文本会被切成多段逐段 yield，和真引擎一样
                return [{"tts_speech": TestCosyVoiceZeroShot._T(1600)}
                        for _ in range(chunks)]

            def inference_cross_lingual(self, tts_text, prompt_wav,
                                        zero_shot_spk_id='', stream=False,
                                        speed=1.0, text_frontend=True):
                self.calls.append(("cross_lingual", tts_text, prompt_wav,
                                   speed, stream))
                return [{"tts_speech": TestCosyVoiceZeroShot._T(1600)}
                        for _ in range(chunks)]

            def inference_instruct2(self, tts_text, instruct_text, prompt_wav,
                                     zero_shot_spk_id='', stream=False,
                                     speed=1.0, text_frontend=True):
                self.calls.append(("instruct2", tts_text, instruct_text,
                                   speed, stream))
                return [{"tts_speech": TestCosyVoiceZeroShot._T()}]

        model = Model()
        if not with_instruct2:
            del Model.inference_instruct2

        inner.CosyVoice2 = lambda *a, **k: model
        monkeypatch.setitem(sys.modules, "cosyvoice", fake)
        monkeypatch.setitem(sys.modules, "cosyvoice.cli", cli)
        monkeypatch.setitem(sys.modules, "cosyvoice.cli.cosyvoice", inner)
        monkeypatch.setitem(sys.modules, "torch", types.ModuleType("torch"))

        from services.audio.tts import CosyVoiceTTS
        return CosyVoiceTTS("x", "w.wav", prompt_text, log=None), model

    def test_instruct2_is_never_used(self, monkeypatch):
        """哪怕有情绪、有 instruct2 接口，也**不许**走 instruct2。

        因为它会把「用兴奋的语气说这句话」当成正文念出来。锁死这条，
        免得以后有人看接口在那儿又把它接回去。
        """
        from libs.expression import prosody_for
        for emo in ("excited", "tired", "angry", "curious"):
            eng, model = self._make(monkeypatch)
            list(eng.stream("你好", 48000,
                            prosody=prosody_for(emo, intensity=1.0)))
            kinds = [c[0] for c in model.calls]
            assert kinds == ["zero_shot"], "%s 走了 %s" % (emo, kinds)

    def test_transcript_reaches_the_engine(self, monkeypatch):
        """转录必须真的传到 inference_zero_shot——它是 prompt_text 参数。

        漏了它模型就整体幻觉，而这个失败是**静默**的（听起来有人说话，
        只是说的不是你写的那句），所以必须在这里钉死。
        """
        eng, model = self._make(monkeypatch)
        list(eng.stream("你好", 48000))
        _kind, _text, prompt_text, _wav, _speed, _stream = model.calls[0]
        assert prompt_text == "参考音的逐字转录"

    def test_no_transcript_switches_to_cross_lingual(self, monkeypatch):
        """没有逐字稿（外语原声素材）→ 走跨语种通道，只借音色。

        不能"空转录硬走零样本"：实测会跑满 max_len 吐十几秒胡话。
        跨语种通道本来就把 prompt 文本从 LLM 里删掉，正好对应这种素材。
        """
        eng, model = self._make(monkeypatch, prompt_text="")
        list(eng.stream("你好", 48000))
        kind, _text, prompt_wav, _speed, _stream = model.calls[0]
        assert kind == "cross_lingual"
        assert prompt_wav == "w.wav"

    def test_every_chunk_is_kept(self, monkeypatch):
        """长文本会被切成多段 yield，一段都不能丢。

        真机上取最后一段会直接丢掉前半句——这个 bug 我犯过，而且它不报错，
        只是话说到一半就没了。
        """
        eng, _model = self._make(monkeypatch, chunks=3)
        got = [c for c in eng.stream("一句很长的话", 48000) if c.size]
        assert len(got) == 3, "只收到 %d 段，剩下的被丢了" % len(got)

    def test_speed_is_passed_and_forces_non_streaming(self, monkeypatch):
        """CosyVoice 的 speed 与流式互斥。

        源码 token2wav 里有一句
        ``assert speed change only support non-stream inference mode``
        ——变速还开着 stream 会直接 AssertionError。
        """
        from libs.expression import prosody_for
        eng, model = self._make(monkeypatch)
        list(eng.stream("你好", 48000, prosody=prosody_for("excited", intensity=1.0)))
        kind, *_rest, speed, stream = model.calls[0]
        assert kind == "zero_shot"
        assert speed > 1.0, "兴奋应加速，收到 speed=%r" % speed
        assert stream is False, "变速时必须关掉流式，否则引擎会断言失败"

    def test_tired_is_slower_than_excited(self, monkeypatch):
        from libs.expression import prosody_for

        def speak(emo):
            eng, model = self._make(monkeypatch)
            list(eng.stream("你好", 48000, prosody=prosody_for(emo, intensity=1.0)))
            return model.calls[0][4]

        assert speak("tired") < 1.0 < speak("excited")

    def test_neutral_does_not_change_speed(self, monkeypatch):
        from libs.expression import prosody_for
        eng, model = self._make(monkeypatch)
        list(eng.stream("你好", 48000, prosody=prosody_for("neutral", intensity=0.0)))
        assert model.calls[0][4] == 1.0, "中性不该变速"

    def test_prosody_parts_is_rate_only(self, monkeypatch):
        """只认 rate（speed），pitch/energy 得让上层在 PCM 上补。

        这不是"它什么都吃"也不是"它什么都不吃"——说成后者会让 PCM 把 rate
        再变一遍，一句话被变速两次。
        """
        eng, _model = self._make(monkeypatch)
        assert eng.prosody_parts() == {"rate"}
        assert eng.takes_prosody() is True

    def test_zero_shot_signature_matches_real_source(self, monkeypatch):
        """零样本通路的签名也要和真源码一致（第一个参数是 tts_text）。"""
        eng, model = self._make(monkeypatch, with_instruct2=False)
        list(eng.stream("你好", 48000))
        kind, tts_text, _pt, _wav, speed, _stream = model.calls[0]
        assert kind == "zero_shot" and tts_text == "你好"
        assert abs(speed - 1.0) < 1e-6


class TestVisemeTiming:
    def test_tts_path_uses_real_duration(self, edge_ready):
        """speak 有人声时，viseme 轨必须用真实音频时长铺。

        口型和声音不同步是最伤体验的问题——嘴先动完/声音先停都不行。
        这里不起真服务，直接调 hub.speak 后检查时间窗。
        """
        import services.api.main as api_main

        # test_api_drive 的 fixture 会直接 clear() 全局 _state 且不还原，
        # 残留的半套状态会让 _load_state() 短路（"非空即跳过"），
        # 于是 config 缺失、_tts() 构造失败。这里必须清干净重建。
        api_main._state.clear()
        api_main._load_state()      # hub.speak → _tts() 需要全局 config
        # 时间窗用例断言的是"音频时长 = 口型窗口"，提示会多出几秒，与本例无关
        api_main._state["config"].compliance.audio_announce = False
        hub = api_main._DriveHub()
        text = "你好呀，我是吃白饭的大肥鱼！今天也要好好干饭。"
        try:
            dur = hub.speak(text)
        except Exception as e:                                # noqa: BLE001
            pytest.skip("TTS 合成不可用（离线环境正常）: %s" % e)
        assert dur > 2000, "一句话 %d ms 太短，疑似还在用估算时长" % dur
        est = int(len(text) / hub.synth.chars_per_sec * 1000)
        # 真实时长和 4.5 字/秒的估算几乎不可能恰好相等；
        # 相等说明 TTS 没接上、走了估算
        assert abs(dur - est) > 150, "时长与文本估算几乎相同，疑似没走 TTS 真实时长"
        now = api_main._now_ms()
        assert now < hub._tts_until_ms, "speak 后应处于人声播放窗口内"
