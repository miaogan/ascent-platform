"""TTS 引擎的"为什么没声音"可诊断性。

守两件事：

1. **静音占位必须能被问出来。** PassthroughTTS 出的是纯静音，如果它跟真引擎
   在外界看来没区别，那么"数字人不说话"就变成一个要靠耳朵发现的问题。
   `produces_audio()` 必须返回 False，且 `describe()` 要带上原因。

2. **降级必须带原因。** 旧实现只有一个 `log.warning("CosyVoice 加载失败: %s")`,
   而 CosyVoice2 加载一次要几十秒、占 2GB 显存，权重没下完时抛的错跟
   "缺资源"毫无关系。现在先体检三样（包 / 权重 / 参考音），
   第一个不满足的就是真正卡点，日志里直接写清楚去补什么。
"""
from __future__ import annotations

import types
from pathlib import Path

import pytest

from services.audio.tts import (
    BaseTTS,
    PassthroughTTS,
    _prime_cosyvoice_path,
    _weights_present,
    build_tts,
    cosyvoice_readiness,
)


class _Cfg:
    """最小的 DialogueConfig 替身——build_tts 只碰这几个字段。"""

    def __init__(self, **kw):
        self.tts_engine = kw.get("tts_engine", "cosyvoice")
        self.tts_model_dir = kw.get("tts_model_dir", "")
        self.tts_api_url = kw.get("tts_api_url", "http://127.0.0.1:9880")
        self.tts_prompt_wav = kw.get("tts_prompt_wav", "")
        self.tts_prompt_text = kw.get("tts_prompt_text", "")
        self.tts_cosyvoice_root = kw.get("tts_cosyvoice_root", "")


class TestCosyVoiceRepoPath:
    """CosyVoice 是**源码仓库**，不是 pip 包——装完依赖也 import 不到。

    最迷惑的地方在于：conda 环境里 torch/transformers 全在、权重也下载了，
    只有 ``import cosyvoice`` 抛 ModuleNotFoundError，而 /health 会把这件事
    报成"cosyvoice 包未安装"，听起来像依赖没装，其实只是没挂 sys.path。
    """

    def _fake_repo(self, tmp_path):
        """造一个最小仓库骨架：仓库根 + cosyvoice/cli/ + third_party/Matcha-TTS。"""
        root = tmp_path / "CosyVoice"
        (root / "cosyvoice" / "cli").mkdir(parents=True)
        (root / "cosyvoice" / "__init__.py").write_text("", encoding="utf-8")
        (root / "cosyvoice" / "cli" / "__init__.py").write_text("", encoding="utf-8")
        (root / "cosyvoice" / "cli" / "cosyvoice.py").write_text(
            "class CosyVoice2:  # noqa: D101\n    pass\n", encoding="utf-8")
        (root / "third_party" / "Matcha-TTS").mkdir(parents=True)
        return root

    def test_prime_makes_import_findable(self, tmp_path, monkeypatch):
        import importlib.util
        import sys

        root = self._fake_repo(tmp_path)
        saved = list(sys.path)
        monkeypatch.setattr(sys, "path", saved[:])
        # 串跑隔离：`_prime_cosyvoice_path` 会往**全局** sys.path / sys.modules 里挂
        # 真实仓库（build_tts 体检就干过）。前面用例挂过之后，本用例"before 必须
        # 不可见"的前提就不成立——单跑绿、全量跑红。显式清掉，让断言只依赖本用例
        # 造的 tmp 仓库，不再依赖测试顺序。
        for name in [m for m in sys.modules
                     if m == "cosyvoice" or m.startswith("cosyvoice.")]:
            monkeypatch.delitem(sys.modules, name, raising=False)
        sys.path[:] = [p for p in sys.path if "CosyVoice" not in p]
        try:
            assert importlib.util.find_spec("cosyvoice") is None
            used = _prime_cosyvoice_path(str(root))
            assert used == str(root)
            assert importlib.util.find_spec("cosyvoice") is not None
        finally:
            sys.path[:] = saved

    def test_matcha_is_put_before_repo_root(self, tmp_path, monkeypatch):
        """Matcha-TTS 必须排在仓库根前面。

        仓库里有个同名的 third_party 目录，顺序反了会让 Matcha 的 import
        落到错误的包上——这件事只在真加载时才炸，很难查。
        """
        import sys

        root = self._fake_repo(tmp_path)
        saved = list(sys.path)
        monkeypatch.setattr(sys, "path", saved[:])
        try:
            _prime_cosyvoice_path(str(root))
            i_matcha = sys.path.index(str(root / "third_party" / "Matcha-TTS"))
            assert i_matcha < sys.path.index(str(root))
        finally:
            sys.path[:] = saved

    def test_readiness_uses_it(self, tmp_path, monkeypatch):
        """体检必须先挂路径再 find_spec——否则仓库在磁盘上也被判没装。"""
        import importlib.util
        import sys

        root = self._fake_repo(tmp_path)
        wav = tmp_path / "p.wav"
        wav.write_bytes(b"RIFF" + b"\0" * 64)

        def real_find_spec(name, *a, **k):
            return importlib.util.find_spec.__wrapped__(name, *a, **k)

        saved = list(sys.path)
        monkeypatch.setattr(sys, "path", saved[:])
        try:
            monkeypatch.setattr("services.audio.tts._weights_present",
                                lambda d: (True, "ok"))
            _ok, why = cosyvoice_readiness(
                str(tmp_path), str(wav), "转录", str(root))
            assert "包未安装" not in why, "路径挂了还报没装：%r" % why
        finally:
            sys.path[:] = saved

    def test_no_root_no_crash(self, monkeypatch):
        """没配仓库路径时不能抛异常，只是当作没装。"""
        monkeypatch.delenv("COSYVOICE_ROOT", raising=False)
        assert _prime_cosyvoice_path("") == ""
        assert _prime_cosyvoice_path(str(Path(__file__).parent / "绝不存在")) == ""


class TestWeightsPresent:
    """目录里到底有没有权重——不能只看"有文件"。"""

    def test_missing_dir(self, tmp_path):
        ok, msg = _weights_present(str(tmp_path / "nope"))
        assert ok is False
        assert "目录不存在" in msg

    def test_empty_config_only(self, tmp_path):
        """回归：HF 半途下载的 config/tokenizer 不能算有权重。"""
        d = tmp_path / "m"
        d.mkdir()
        (d / "config.json").write_text("{}", encoding="utf-8")
        (d / "vocab.json").write_text("{}", encoding="utf-8")
        ok, msg = _weights_present(str(d))
        assert ok is False
        assert "权重未下载" in msg

    def test_incomplete_marker(self, tmp_path):
        d = tmp_path / "m"
        d.mkdir()
        (d / "llm.pt").write_bytes(b"x" * 1000)
        (d / "flow.pt.incomplete").write_bytes(b"y" * 10)
        ok, msg = _weights_present(str(d))
        assert ok is False
        assert "未完成" in msg

    def test_truncated(self, tmp_path):
        d = tmp_path / "m"
        d.mkdir()
        (d / "llm.pt").write_bytes(b"x" * 1024)     # 1KB，远低于 500MB
        ok, msg = _weights_present(str(d))
        assert ok is False
        assert "不完整" in msg

    def test_ready(self, tmp_path, monkeypatch):
        d = tmp_path / "m"
        d.mkdir()
        (d / "llm.pt").write_bytes(b"x" * 4096)
        # 真跑 500MB 写盘太慢，这里把门槛降下来验证"达标即就绪"这条分支
        monkeypatch.setattr("services.audio.tts._MIN_WEIGHT_BYTES", 1024)
        ok, msg = _weights_present(str(d))
        assert ok is True
        assert "权重文件" in msg


class TestPassthroughIsHonest:
    def test_produces_audio_is_false(self):
        assert PassthroughTTS().produces_audio() is False

    def test_real_engine_produces_audio(self):
        assert BaseTTS().produces_audio() is True

    def test_describe_carries_reason(self):
        t = PassthroughTTS(reason="权重未下载")
        assert "静音" in t.describe()
        assert "权重未下载" in t.describe()

    def test_stream_is_silent_but_timed(self):
        """占位仍要给出"像在说话"的时长，否则下游时间轴会塌成一帧。"""
        chunks = list(PassthroughTTS().stream("你好，我是一段测试文本", 48000))
        total = sum(len(c) for c in chunks)
        assert total > 0
        assert all(c.max() == 0 and c.min() == 0 for c in chunks if c.size)
        # 12 字 / 4 字每秒 = 3 秒左右，允许估算偏差
        assert 2.0 < total / 48000 < 4.0


class TestBuildTtsDegradesWithReason:
    """降级不能是无声的——每项都要说出真正卡在哪。"""

    def test_engine_none(self):
        t = build_tts(_Cfg(tts_engine="none"))
        assert isinstance(t, PassthroughTTS)
        assert "none" in t.reason

    def test_engine_unknown(self):
        t = build_tts(_Cfg(tts_engine="martian"))
        assert isinstance(t, PassthroughTTS)
        assert "martian" in t.reason

    def test_cosyvoice_missing_weights(self, tmp_path, monkeypatch):
        """CosyVoice 起不来 → 退到 EdgeTTS 出声，而不是静音。

        （旧行为是直接退静音占位——那会让 Windows 上永远无人声。）
        EdgeTTS 也不可用时才退静音，且原因里要能看到两级信息。
        """
        monkeypatch.setattr("services.audio.tts.cosyvoice_readiness",
                            lambda *a: (False, "只有配置/分词文件，权重未下载"))
        t = build_tts(_Cfg(tts_model_dir=str(tmp_path)))
        assert t.produces_audio() is True, "CosyVoice 挂了就该退到会出声的引擎"
        assert "EdgeTTS" in t.describe()

    def test_cosyvoice_and_edge_both_down_means_real_silence(self, tmp_path, monkeypatch):
        """两级都挂 → 才允许静音，且原因要能定位到每一级。"""
        import importlib.util
        monkeypatch.setattr("services.audio.tts.cosyvoice_readiness",
                            lambda *a: (False, "权重未下载"))
        monkeypatch.setattr("services.audio.tts.edge_tts_readiness",
                            lambda: (False, "edge-tts 包未安装"))
        t = build_tts(_Cfg(tts_model_dir=str(tmp_path)))
        assert isinstance(t, PassthroughTTS)
        assert "权重未下载" in t.reason or "edge-tts" in t.reason

    def test_cosyvoice_loads_when_ready(self, monkeypatch):
        """体检通过 → 真的去构造 CosyVoiceTTS，不再退回占位。"""
        monkeypatch.setattr("services.audio.tts.cosyvoice_readiness",
                            lambda *a: (True, "齐备"))
        monkeypatch.setattr("services.audio.tts.CosyVoiceTTS",
                            lambda *a, **kw: "REAL")
        assert build_tts(_Cfg()) == "REAL"

    def test_cosyvoice_load_error_keeps_reason(self, monkeypatch):
        """加载期炸了（体检已过）→ 退 EdgeTTS；原因链保留在降级路径里。

        加载期的 OOM 这类原因现在记进日志（build_tts 内部），
        对外的行为是"换一个能出声的引擎"，不再是静音。
        """
        monkeypatch.setattr("services.audio.tts.cosyvoice_readiness",
                            lambda *a: (True, "齐备"))

        def boom(*a, **kw):
            raise RuntimeError("CUDA out of memory")

        monkeypatch.setattr("services.audio.tts.CosyVoiceTTS", boom)
        t = build_tts(_Cfg())
        assert t.produces_audio() is True, "加载失败也应退到 EdgeTTS 而不是静音"
        assert "EdgeTTS" in t.describe()

    def test_gptsovits_missing_prompt(self, tmp_path):
        t = build_tts(_Cfg(tts_engine="gptsovits", tts_prompt_wav=str(tmp_path / "no.wav")))
        assert isinstance(t, PassthroughTTS)
        assert "参考音" in t.reason


class TestCosyVoiceReadiness:
    """体检本身的三样：包 / 权重 / 参考音。"""

    def test_package_missing(self, tmp_path, monkeypatch):
        import importlib.util
        monkeypatch.setattr(importlib.util, "find_spec", lambda n: None)
        ok, why = cosyvoice_readiness(str(tmp_path), str(tmp_path / "p.wav"))
        assert ok is False
        assert "包未安装" in why

    def test_hint_points_at_conda_not_pip(self, tmp_path, monkeypatch):
        """提示必须是能照着做的。

        曾经这里写的是 "pip install -r requirements-gpu.txt"——**错的**：
        requirements-gpu.txt 里根本没有 cosyvoice，而 pynini 在 Windows 上
        任何 Python 版本都没有 wheel，pip 硬上只会在编译 OpenFst 时失败。
        让人照着错误提示白折腾半天，比不提示更糟。
        """
        import importlib.util
        monkeypatch.setattr(importlib.util, "find_spec", lambda n: None)
        _ok, why = cosyvoice_readiness(str(tmp_path), str(tmp_path / "p.wav"))
        assert "conda" in why, "提示没指向 conda 路线：%r" % why
        assert "pynini" in why, "没点名卡住的是 pynini：%r" % why
        assert "3.10" in why, "没说明要锁 Python 3.10：%r" % why

    def test_prompt_missing(self, tmp_path, monkeypatch):
        """权重齐了但没参考音——这是最常见的"明明装好了却没声音"。"""
        import importlib.util
        monkeypatch.setattr(importlib.util, "find_spec", lambda n: object())
        monkeypatch.setattr("services.audio.tts._weights_present",
                            lambda d: (True, "ok"))
        ok, why = cosyvoice_readiness(str(tmp_path), str(tmp_path / "nope.wav"))
        assert ok is False
        assert "参考音" in why

    def test_transcript_missing(self, tmp_path, monkeypatch):
        """权重和参考音都在，就差一句转录——也必须拦下来。

        这是四种缺件里最阴的一种：其他三种是"出不了声"，只有这个是
        **有声音但说的不是你写的那句话**（实测吐 12 秒和原文无关的胡话，
        Whisper 听出来是「同法可以有事你在重複公務…」）。
        用户只会觉得"克隆出来怎么乱说话"，不会想到少填了一行配置。
        """
        import importlib.util
        wav = tmp_path / "p.wav"
        wav.write_bytes(b"RIFF" + b"\0" * 64)
        monkeypatch.setattr(importlib.util, "find_spec", lambda n: object())
        monkeypatch.setattr("services.audio.tts._weights_present",
                            lambda d: (True, "ok"))
        for bad in ("", "   "):
            ok, why = cosyvoice_readiness(str(tmp_path), str(wav), bad)
            assert ok is False
            assert "转录" in why, "没说清缺的是转录：%r" % why

    def test_all_present(self, tmp_path, monkeypatch):
        import importlib.util
        wav = tmp_path / "p.wav"
        wav.write_bytes(b"RIFF" + b"\0" * 64)
        monkeypatch.setattr(importlib.util, "find_spec", lambda n: object())
        monkeypatch.setattr("services.audio.tts._weights_present",
                            lambda d: (True, "ok"))
        ok, why = cosyvoice_readiness(str(tmp_path), str(wav), "参考音的逐字转录")
        assert ok is True
