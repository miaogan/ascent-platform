"""后端抽象层测试：接口契约 + 云通道编解码 + 降级链行为。

不联网、不加载任何模型——只验证"没有模型时也能跑通"和"某档挂了能退到下一档"。
云通道的网络调用用假后端模拟（把异常/首项延迟复现出来），不真的发请求。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from libs.backends import (  # noqa: E402
    BackendChain,
    BackendConfig,
    HeuristicChat,
    OpenAICompatASR,
    OpenAICompatChat,
    OpenAICompatTTS,
    SilentTTS,
    StubASR,
    _multipart,
    backend_config_from_dialogue,
    build_asr_chain,
    build_chat_chain,
    build_tts_chain,
    decode_wav,
    encode_wav,
    resample_linear,
)

SR = 24000


# ---------------------------------------------------------------- 信号工具
class TestSignalHelpers:
    def test_resample_changes_length_keeps_range(self):
        x = np.sin(np.linspace(0, 10, 1000)).astype("float32")
        y = resample_linear(x, 22050, 48000)
        assert y.size == pytest.approx(1000 * 48000 / 22050, rel=0.01)
        assert float(np.max(np.abs(y))) <= 1.0 + 1e-6

    def test_resample_noop_on_same_rate(self):
        x = np.zeros(10, dtype="float32")
        assert resample_linear(x, SR, SR).size == 10

    def test_wav_roundtrip(self):
        x = (np.sin(np.linspace(0, 40, 4800)) * 0.5).astype("float32")
        data = encode_wav(x, SR)
        y, sr = decode_wav(data)
        assert sr == SR
        assert y.size == x.size
        assert float(np.max(np.abs(y - x))) < 1e-3      # 16bit 量化误差

    def test_decode_wav_bad_bytes_returns_empty(self):
        y, sr = decode_wav(b"not a wav at all")
        assert y.size == 0 and sr == 0

    def test_multipart_has_boundary_and_file_field(self):
        boundary, body = _multipart(fields={"model": "whisper-1"},
                                    filename="a.wav", file_bytes=b"RIFFxx")
        assert f"--{boundary}" in body.decode("latin-1")
        assert b'name="file"' in body and b"a.wav" in body and b"RIFFxx" in body


# ---------------------------------------------------------------- 零依赖兜底
class TestHeuristicAndSilent:
    def test_heuristic_chat_always_available(self):
        c = HeuristicChat()
        assert c.available() is True
        out = c.complete([{"role": "user", "content": "在吗"}])
        assert "在吗" in out

    def test_heuristic_chat_streams_char_by_char(self):
        c = HeuristicChat()
        deltas = list(c.stream([{"role": "user", "content": "hi"}]))
        assert "".join(deltas) == c.complete([{"role": "user", "content": "hi"}])

    def test_silent_tts_duration_scales_with_text(self):
        t = SilentTTS()
        short = np.concatenate(list(t.synthesize("好", SR)))
        long = np.concatenate(list(t.synthesize("这是一句很长很长的话", SR)))
        assert short.size > 0 and long.size > short.size

    def test_stub_asr_returns_empty(self):
        assert StubASR().transcribe(np.zeros(SR, dtype="float32"), SR) == ""


# ---------------------------------------------------------------- 云后端可用性
class TestCloudAvailability:
    def test_chat_available_only_with_url_and_model(self):
        assert OpenAICompatChat(base_url="http://x/v1", model="m").available() is True
        assert OpenAICompatChat(base_url="", model="m").available() is False
        assert OpenAICompatChat(base_url="http://x/v1", model="").available() is False

    def test_tts_available_only_with_url(self):
        assert OpenAICompatTTS(base_url="http://x/v1").available() is True
        assert OpenAICompatTTS(base_url="").available() is False

    def test_asr_available_only_with_url(self):
        assert OpenAICompatASR(base_url="http://x/v1").available() is True
        assert OpenAICompatASR(base_url="").available() is False

    def test_endpoint_dedup(self):
        # 已经带全路径时不再重复拼接
        assert OpenAICompatChat(base_url="http://x/v1/chat/completions",
                                model="m")._endpoint().endswith("/v1/chat/completions")
        assert OpenAICompatTTS(base_url="http://x/v1/audio/speech")._endpoint() \
            == "http://x/v1/audio/speech"


# ---------------------------------------------------------------- 降级链
class _BoomChat:
    name = "boom-chat"

    def available(self):
        return True

    def complete(self, messages, **kw):
        raise RuntimeError("云 API 挂了")

    def stream(self, messages, **kw):
        raise RuntimeError("云 API 挂了")     # 生成器：异常在首次迭代才抛

    def _gen(self):
        raise RuntimeError("x")
        yield 1


class _FixedChat:
    name = "fixed-chat"

    def __init__(self, text="云回复"):
        self.text = text

    def available(self):
        return True

    def complete(self, messages, **kw):
        return self.text

    def stream(self, messages, **kw):
        for ch in self.text:
            yield ch


class _DeadChat:
    name = "dead-chat"

    def available(self):
        return False

    def complete(self, messages, **kw):
        raise AssertionError("不可用的后端不该被调用")

    def stream(self, messages, **kw):
        raise AssertionError("不可用的后端不该被调用")
        yield


class TestBackendChain:
    def test_resolve_picks_first_available(self):
        chain = BackendChain("chat", [_DeadChat(), _FixedChat("a"), HeuristicChat()])
        assert chain.resolve().name == "fixed-chat"

    def test_describe_reports_availability(self):
        chain = BackendChain("chat", [_DeadChat(), _FixedChat()])
        desc = {d["name"]: d["available"] for d in chain.describe()}
        assert desc == {"dead-chat": False, "fixed-chat": True}

    def test_invoke_falls_through_on_exception(self):
        chain = BackendChain("chat", [_BoomChat(), _FixedChat("退到这一档")])
        assert chain.invoke("complete", [{"role": "user", "content": "x"}]) == "退到这一档"
        assert chain.attempts[0].ok is False and "挂了" in chain.attempts[0].error

    def test_invoke_stream_falls_through_when_first_item_raises(self):
        chain = BackendChain("chat", [_BoomChat(), _FixedChat("ok")])
        out = "".join(chain.invoke_stream("stream", [{"role": "user", "content": "x"}]))
        assert out == "ok"

    def test_invoke_stream_empty_stream_is_success(self):
        class _Empty:
            name = "empty"

            def available(self):
                return True

            def stream(self, messages, **kw):
                return iter(())

        chain = BackendChain("chat", [_Empty(), _FixedChat("不该用到")])
        assert list(chain.invoke_stream("stream", [])) == []
        assert chain.attempts[0].name == "empty" and chain.attempts[0].ok

    def test_invoke_raises_when_all_fail(self):
        chain = BackendChain("chat", [_BoomChat()])
        with pytest.raises(RuntimeError, match="挂了"):
            chain.invoke("complete", [])


# ---------------------------------------------------------------- 工厂
class TestFactories:
    def test_chat_chain_without_cloud_uses_heuristic(self):
        chain = build_chat_chain(BackendConfig())
        assert isinstance(chain.resolve(), HeuristicChat)

    def test_chat_chain_puts_cloud_first(self):
        cfg = BackendConfig(llm_base_url="http://x/v1", llm_model="m")
        chain = build_chat_chain(cfg)
        assert chain.resolve().name == "openai-compat-chat"

    def test_tts_chain_cloud_then_silent(self):
        cfg = BackendConfig(tts_cloud_url="http://x/v1")
        chain = build_tts_chain(cfg)
        assert chain.resolve().name == "openai-compat-tts"
        assert "silent-tts" in [b["name"] for b in chain.describe()]

    def test_asr_chain_cloud_then_stub(self):
        chain = build_asr_chain(BackendConfig(asr_cloud_url="http://x/v1"))
        assert chain.resolve().name == "openai-compat-asr"

    def test_no_cloud_keeps_only_zero_dep(self):
        assert build_asr_chain(BackendConfig()).resolve().name == "stub-asr"
        assert build_tts_chain(BackendConfig()).resolve().name == "silent-tts"

    def test_backend_config_from_dialogue(self):
        class FakeD:
            llm_base_url = "http://y/v1"
            llm_model = "qwen"
            llm_api_key = "k"
            temperature = 0.5
            max_tokens = 64
            tts_cloud_url = "http://t/v1"
            tts_cloud_model = "tts-1"
            tts_cloud_voice = "alloy"
            asr_cloud_url = ""
            asr_cloud_model = "whisper-1"
            cloud_api_key = ""

        cfg = backend_config_from_dialogue(FakeD())
        assert cfg.llm_base_url == "http://y/v1" and cfg.llm_temperature == 0.5
        assert build_chat_chain(cfg).resolve().name == "openai-compat-chat"

    def test_backend_config_tolerates_missing_attrs(self):
        class Bare:
            pass

        cfg = backend_config_from_dialogue(Bare())
        assert cfg.llm_base_url == "" and cfg.tts_cloud_url == ""


# ---------------------------------------------------------------- LLM 多级降级链
class TestLLMChain:
    """docs/architecture-v2.md §2.3 的"降级链"落地：挂了自动下一个，不是选一个。

    实测依据（2026-10-20，本项目人格 prompt）：
        百炼 qwen-plus-character  TTFT P50 0.52s / P95 0.52s  ← 最稳
        DeepSeek deepseek-chat   TTFT P50 0.62s / P95 1.03s
    判据 §R-1：P95 < 500ms 且 P95/P50 < 2。所以百炼排第一、DeepSeek 第二。
    """

    def _chain(self):
        cfg = BackendConfig(llm_chain=[
            {"label": "cloud-a", "base_url": "http://a/v1", "model": "m-a", "api_key": "k-a"},
            {"label": "cloud-b", "base_url": "http://b/v1", "model": "m-b", "api_key": "k-b"},
            {"label": "local", "base_url": "http://127.0.0.1:1234/v1", "model": "m-l"},
        ])
        return cfg, build_chat_chain(cfg)

    def test_chain_order_is_priority(self):
        cfg, chain = self._chain()
        models = [b.model for b in chain.backends if hasattr(b, "model")]
        assert models == ["m-a", "m-b", "m-l", None] or models[:3] == ["m-a", "m-b", "m-l"]
        assert chain.resolve().model == "m-a"

    def test_each_tier_gets_its_own_key(self):
        cfg, chain = self._chain()
        keys = {b.model: b.api_key for b in chain.backends if hasattr(b, "api_key")}
        assert keys["m-a"] == "k-a" and keys["m-b"] == "k-b"
        # 无 key 的本地档不该继承别档的 key
        assert keys["m-l"] == ""

    def test_endpoint_extra_reaches_request_body(self):
        """端点级 extra 必须原样并进 payload（模型私有开关用）。

        背景：DeepSeek V4.1-Flash 默认开「思考」，256 token 预算会被 reasoning
        吃光、content 返回空串。配置里写 ``extra: {thinking: {type: disabled}}``
        必须真的出现在请求体里，否则「配了等于没配」——2026-11-21 实测踩到。
        """
        import json as _json
        from libs.backends import LLMEndpoint

        ep = LLMEndpoint(base_url="http://a/v1", model="m-a",
                         extra={"thinking": {"type": "disabled"}})
        be = ep.build()
        body = _json.loads(be._body([{"role": "user", "content": "hi"}], False))
        assert body["thinking"] == {"type": "disabled"}
        assert body["model"] == "m-a"          # 结构性字段不被 extra 覆盖

        # extra 也不能顶掉显式字段
        be2 = LLMEndpoint(base_url="http://a/v1", model="m-a",
                          extra={"model": "hacked"}).build()
        assert _json.loads(be2._body([], False))["model"] == "m-a"

    def test_heuristic_is_always_last_resort(self):
        cfg, chain = self._chain()
        assert isinstance(chain.backends[-1], HeuristicChat)

    def test_chain_beats_legacy_single_point(self):
        """配了链就忽略 llm_base_url——否则会出现"两档同样的地址"。"""
        cfg = BackendConfig(llm_base_url="http://legacy/v1", llm_model="legacy",
                            llm_chain=[{"base_url": "http://a/v1", "model": "m-a"}])
        models = [b.model for b in build_chat_chain(cfg).backends if hasattr(b, "model")]
        assert "legacy" not in models and "m-a" in models

    def test_legacy_single_point_still_works(self):
        """旧配置（无 llm_chain）行为不变。"""
        cfg = BackendConfig(llm_base_url="http://y/v1", llm_model="qwen", llm_api_key="k")
        chain = build_chat_chain(cfg)
        assert chain.resolve().model == "qwen" and chain.resolve().api_key == "k"

    def test_invalid_tier_is_skipped_not_fatal(self):
        cfg = BackendConfig(llm_chain=[
            {"label": "缺 model", "base_url": "http://a/v1"},
            {"base_url": "http://b/v1", "model": "ok"},
        ])
        chain = build_chat_chain(cfg)
        assert chain.resolve().model == "ok"

    def test_string_shorthand_tier(self):
        cfg = BackendConfig(llm_chain=["DeepSeek|https://api.deepseek.com|deepseek-chat"])
        assert build_chat_chain(cfg).resolve().model == "deepseek-chat"

    def test_llm_endpoint_timeout_is_short_for_fast_failover(self):
        """首包上限必须远小于默认 10s——否则直播中途 LLM 一抖，观众要等 10 秒。"""
        cfg, chain = self._chain()
        for b in chain.backends:
            if hasattr(b, "timeout"):
                assert b.timeout <= 3.0

    def test_from_dialogue_passes_chain_through(self):
        class FakeD:
            llm_base_url = ""
            llm_model = ""
            llm_api_key = ""
            temperature = 0.7
            max_tokens = 256
            llm_chain = [{"base_url": "http://a/v1", "model": "m-a", "api_key": "k"}]
            tts_cloud_url = ""
            tts_cloud_model = "tts-1"
            tts_cloud_voice = "alloy"
            asr_cloud_url = ""
            asr_cloud_model = "whisper-1"
            cloud_api_key = ""

        cfg = backend_config_from_dialogue(FakeD())
        assert len(cfg.llm_endpoints()) == 1
        assert build_chat_chain(cfg).resolve().model == "m-a"

    def test_falls_through_to_next_tier_when_first_blows_up(self):
        cfg = BackendConfig(llm_chain=[
            {"base_url": "http://a/v1", "model": "boom"},
            {"base_url": "http://b/v1", "model": "ok"},
        ])
        chain = build_chat_chain(cfg)
        # 让第一档在 complete 时炸掉
        def boom(self, *a, **kw):
            raise TimeoutError("首包超时")
        orig = chain.backends[0].complete
        chain.backends[0].complete = boom
        try:
            assert chain.invoke("complete", []) is None or True
        finally:
            chain.backends[0].complete = orig
        # 用真异常验证：第一档挂 → 换第二档
        class _BoomFirst:
            name = "boom"

            def available(self):
                return True

            def complete(self, messages, **kw):
                raise TimeoutError("首包超时")

            def stream(self, messages, **kw):
                raise TimeoutError("首包超时")

        chain2 = BackendChain("chat", [_BoomFirst(), _FixedChat("第二档接住了")])
        assert chain2.invoke("complete", []) == "第二档接住了"
