# -*- coding: utf-8 -*-
"""多人格 TTS 参考音热切换的测试（①单引擎热切换方案）。

核心防线：**激活哪个人格，就用哪个人格的参考音；缺素材时退回全局配置，绝不静音。**

方案背景：CosyVoice 引擎只加载一次（几十秒 + 2GB 显存，开不起多实例），
零样本克隆的音色完全由 ``(prompt_wav, prompt_text)`` 这一对决定。换音色 =
换参考音，不重载模型权重。所以切换是轻量的文件路径替换，不是引擎重建。

这里锁的是 ``services/api/main.py`` 的三段逻辑：
- ``_prompt_for_active()``  按激活人格解析参考音（含缺素材回退）；
- ``_sync_tts_prompt()``    参考音变了才切、没变不重复 set；
- 切换 + 合成在 ``_TTS_PROMPT_LOCK`` 内原子（并发别用错音色）。

不碰真实 ``data/voices/xb3/``——monkeypatch ``_XB3_VOICES_DIR`` 到临时目录，
也不真起 CosyVoice 引擎（用带 set_prompt 的假引擎录调用）。
"""
from types import SimpleNamespace

import pytest

from services.api import main as api_main


# ---------------------------------------------------------------- 工具

def _fake_config(prompt_wav: str = "", prompt_text: str = "") -> SimpleNamespace:
    """最小 config：_prompt_for_active 只读 config.dialogue 的两个字段。"""
    return SimpleNamespace(
        dialogue=SimpleNamespace(tts_prompt_wav=prompt_wav, tts_prompt_text=prompt_text)
    )


@pytest.fixture()
def voices_root(tmp_path, monkeypatch):
    """把多人格参考音根目录指到临时目录，隔离真实素材。"""
    root = tmp_path / "voices" / "xb3"
    root.mkdir(parents=True)
    monkeypatch.setattr(api_main, "_XB3_VOICES_DIR", root)
    return root


@pytest.fixture()
def cfg_state(monkeypatch):
    """往 _state 塞一个可控 config，返回设置函数。

    默认给全局参考音，方便断言「回退全局」；用例可覆盖。
    """
    def _set(prompt_wav: str = "global.wav", prompt_text: str = "全局转录"):
        api_main._state["config"] = _fake_config(prompt_wav, prompt_text)
    _set()
    yield _set
    api_main._state.pop("config", None)


def _set_active(monkeypatch, pid: str, team: str = "_default"):
    """替换 _active_scope，假装激活了某人格。"""
    monkeypatch.setattr(api_main, "_active_scope", lambda: (pid, team))


def _put_prompt(root, pid: str, transcript: str = "人格参考音转录"):
    """在临时 voices 根下造一对 prompt.wav + prompt.txt。"""
    d = root / pid
    d.mkdir(parents=True)
    wav = d / "prompt.wav"
    txt = d / "prompt.txt"
    wav.write_bytes(b"\x00" * 64)          # 假 wav，存在即可
    txt.write_text(transcript, encoding="utf-8")
    return str(wav), transcript


class _FakeEngine:
    """录下 set_prompt 调用的假引擎（模拟 CosyVoiceTTS 的热切换口）。"""

    def __init__(self, prompt_wav: str = "init.wav", prompt_text: str = "init"):
        self.prompt_wav = prompt_wav
        self.prompt_text = prompt_text
        self.set_calls: list[tuple[str, str]] = []

    def set_prompt(self, prompt_wav: str, prompt_text: str) -> None:
        self.prompt_wav = prompt_wav
        self.prompt_text = prompt_text
        self.set_calls.append((prompt_wav, prompt_text))


# ---------------------------------------------------------------- _prompt_for_active

class TestPromptForActive:
    def test_active_persona_with_prompt_uses_own_voice(self, voices_root, cfg_state, monkeypatch):
        """激活人格且素材齐全 → 用该人格的参考音（不是全局）。"""
        wav, transcript = _put_prompt(voices_root, "alpha")
        _set_active(monkeypatch, "alpha")
        got_wav, got_text = api_main._prompt_for_active()
        assert got_wav == wav
        assert got_text == transcript
        assert got_wav != "global.wav"     # 没用全局兜底

    def test_missing_prompt_falls_back_to_global(self, voices_root, cfg_state, monkeypatch):
        """激活人格但没放素材 → 回退全局配置（旧行为，不静音）。"""
        _set_active(monkeypatch, "beta")    # beta 目录都没建
        assert api_main._prompt_for_active() == ("global.wav", "全局转录")

    def test_wav_without_transcript_uses_cross_lingual(self, voices_root, cfg_state, monkeypatch):
        """只有 prompt.wav 没有 prompt.txt → 用该人格音色，转录为空（走跨语种）。"""
        d = voices_root / "gamma"
        d.mkdir(parents=True)
        wav = d / "prompt.wav"
        wav.write_bytes(b"\x00" * 64)
        # 故意不放 prompt.txt
        _set_active(monkeypatch, "gamma")
        assert api_main._prompt_for_active() == (str(wav), "")

    def test_empty_transcript_still_uses_wav(self, voices_root, cfg_state, monkeypatch):
        """prompt.txt 是空的/只有空白 → 等同没转录，仍用该人格音色（跨语种）。"""
        wav, _ = _put_prompt(voices_root, "echo", transcript="   \n  ")
        _set_active(monkeypatch, "echo")
        assert api_main._prompt_for_active() == (wav, "")

    def test_default_active_uses_global(self, voices_root, cfg_state, monkeypatch):
        """无激活人格（_default 单机）→ 走全局配置，多人格机制无感。"""
        from libs import personas as _ps
        _set_active(monkeypatch, _ps.DEFAULT_ACTIVE)
        assert api_main._prompt_for_active() == ("global.wav", "全局转录")

    def test_active_scope_error_falls_back(self, voices_root, cfg_state, monkeypatch):
        """_active_scope 抛错（人格系统异常）→ 也要回退全局，绝不让 TTS 崩。"""
        def _boom():
            raise RuntimeError("personas 系统挂了")
        monkeypatch.setattr(api_main, "_active_scope", _boom)
        assert api_main._prompt_for_active() == ("global.wav", "全局转录")


# ---------------------------------------------------------------- _sync_tts_prompt

class TestSyncTtsPrompt:
    def test_switches_when_prompt_changed(self, voices_root, cfg_state, monkeypatch):
        """激活人格变了 → set_prompt 被调一次，引擎参考音更新。"""
        wav, transcript = _put_prompt(voices_root, "delta")
        _set_active(monkeypatch, "delta")
        eng = _FakeEngine()                # 初始 init.wav ≠ delta 的 wav
        api_main._sync_tts_prompt(eng)
        assert eng.set_calls == [(wav, transcript)]
        assert eng.prompt_wav == wav

    def test_no_repeat_when_prompt_same(self, voices_root, cfg_state, monkeypatch):
        """参考音没变 → 不重复 set_prompt（避免每句重设）。"""
        wav, transcript = _put_prompt(voices_root, "zeta")
        _set_active(monkeypatch, "zeta")
        eng = _FakeEngine(prompt_wav=wav, prompt_text=transcript)   # 已是这个音色
        api_main._sync_tts_prompt(eng)
        assert eng.set_calls == []         # 一次都没调

    def test_second_sync_after_first_is_noop(self, voices_root, cfg_state, monkeypatch):
        """连续两次 sync：第一次切，第二次参考音已同 → 不再调。"""
        wav, transcript = _put_prompt(voices_root, "alpha")
        _set_active(monkeypatch, "alpha")
        eng = _FakeEngine()
        api_main._sync_tts_prompt(eng)
        api_main._sync_tts_prompt(eng)
        assert eng.set_calls == [(wav, transcript)]   # 只切了一次

    def test_persona_switch_resets_to_new_voice(self, voices_root, cfg_state, monkeypatch):
        """换人格：alpha → beta，引擎参考音应跟到 beta。"""
        wav_n, txt_n = _put_prompt(voices_root, "alpha")
        wav_m, txt_m = _put_prompt(voices_root, "beta", transcript="Beta的转录")
        eng = _FakeEngine()
        _set_active(monkeypatch, "alpha")
        api_main._sync_tts_prompt(eng)
        _set_active(monkeypatch, "beta")
        api_main._sync_tts_prompt(eng)
        assert eng.set_calls == [(wav_n, txt_n), (wav_m, txt_m)]
        assert eng.prompt_wav == wav_m

    def test_engine_without_set_prompt_is_untouched(self, voices_root, cfg_state, monkeypatch):
        """引擎不支持 set_prompt（EdgeTTS 等）→ 直接跳过，不报错。"""
        _set_active(monkeypatch, "alpha")
        eng = SimpleNamespace(prompt_wav="whatever")   # 没有 set_prompt
        api_main._sync_tts_prompt(eng)                  # 不应抛
        assert eng.prompt_wav == "whatever"

    def test_fallback_syncs_to_global_when_persona_lacks_prompt(
        self, voices_root, cfg_state, monkeypatch
    ):
        """人格缺素材 → sync 应把引擎切到全局参考音（保持旧行为）。"""
        cfg_state(prompt_wav="global.wav", prompt_text="全局转录")
        _set_active(monkeypatch, "beta")                # beta 无素材
        eng = _FakeEngine(prompt_wav="someone_else.wav")
        api_main._sync_tts_prompt(eng)
        assert eng.set_calls == [("global.wav", "全局转录")]
