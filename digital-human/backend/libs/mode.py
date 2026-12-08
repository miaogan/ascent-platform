"""运行模式与共享状态。

数字分身有四种根本不同的工作方式，用同一个 ``Mode`` 贯穿整条管线：

    MIRROR  （实时替身）
        麦克风 → RVC 变声 → 出声。视频：摄像头 → InsightFace 换脸 → 出画。
        人说话，分身跟着说。延迟最低，适合"自己出镜但要换脸/变声"。

    AVATAR  （自主数字人 / 伪视频对话）
        文本/语音 → LLM(对话脑) → TTS → 出声。
        视频：静态人像 → Wav2Lip/MuseTalk 口型驱动 → 出画。
        麦克风只用于采集"提问"（半双工防止自激），不直接出声。

    SINGING （仿声纹唱歌 / 数字歌手）
        歌词 + 旋律(MIDI/F0曲线) → SVC/SVS 引擎 → 出声。
        视频：复用 AVATAR 链路（静态人像 + 口型驱动），或与 MIRROR 组合。
        不占麦克风输入链路；可选开启"人唱干声 → 输出自己音色的同一首"。

    DUET    （你唱 + 分身合）
        实时叠加 MIRROR(你唱 RVC) 与 SINGING(分身 SVC) 两路音频。
        适合直播合唱；8GB 下需关掉 MuseTalk/CosyVoice 等非必要模型。

关键约束：**前三种模式与 DUET 不能同时占用显存**。
每种模式绑定一组专属模型进程（见 ``supervisor.MODE_PROCS``），切换时先停旧进程释放显存。
"""
from __future__ import annotations

from enum import Enum

import numpy as np


class Mode(str, Enum):
    MIRROR = "mirror"
    AVATAR = "avatar"
    SINGING = "singing"
    DUET = "duet"
    IDLE = "idle"


class VoiceSource(str, Enum):
    """音频来源标签——与 Mode 正交，用于日志与排障时区分"声音到底从哪来"。

    Mode 决定"整条链路长什么样"，VoiceSource 决定"converted_audio 里塞的是什么"。
    """

    MIC_RVC = "mic_rvc"       # 麦克风经 RVC 变声 → MIRROR
    TTS_LLM = "tts_llm"       # LLM 对话 → TTS 合成 → AVATAR
    SVC_SING = "svc_sing"     # 歌词+旋律 → SVC 歌声转换 → SINGING
    SVS_ZERO = "svs_zero"     # 歌词+旋律 → Fish-Speech 零样本歌声合成 → SINGING


class Profile(str, Enum):
    """人格面具，与 ``Mode`` **正交**。

    ``Mode`` 决定"用什么链路"（换脸替身 / 自主数字人）；
    ``Profile`` 决定"用什么面具"（私下对话 / 对外直播）。
    两者可自由组合：AVATAR+PUBLIC 是直播，AVATAR+PRIVATE 是私聊。

    见 ../docs/research/persona-core-design.md §7.1。切换只换注入的 prompt 段与策略校验表，
    不改记忆、不改模型。
    """

    PRIVATE = "private"
    PUBLIC = "public"


class SharedState:
    """跨进程共享参数的最小封装，避免各处散落 ``.value`` / ``.get_lock()``。

    ``profile`` 是可选的第 5 个载体：给了就能运行时热切换面具，不给则只读
    ``Profile.PRIVATE``（单测/独立运行时不会因此崩）。
    """

    def __init__(self, pitch, mute, buffer_ms, mode, profile=None) -> None:
        self._pitch = pitch
        self._mute = mute
        self._buffer_ms = buffer_ms
        self._mode = mode
        self._profile = profile

    # pitch -------------------------------------------------------------
    @property
    def pitch(self) -> int:
        return int(self._pitch.value)

    @pitch.setter
    def pitch(self, v: int) -> None:
        with self._pitch.get_lock():
            self._pitch.value = int(v)

    # mute --------------------------------------------------------------
    @property
    def mute(self) -> bool:
        return bool(self._mute.value)

    @mute.setter
    def mute(self, v: bool) -> None:
        with self._mute.get_lock():
            self._mute.value = bool(v)

    # buffer ------------------------------------------------------------
    @property
    def buffer_ms(self) -> int:
        return int(self._buffer_ms.value)

    @buffer_ms.setter
    def buffer_ms(self, v: int) -> None:
        with self._buffer_ms.get_lock():
            self._buffer_ms.value = int(v)

    # mode --------------------------------------------------------------
    @staticmethod
    def _raw_mode(value) -> str:
        """兼容三种承载方式：c_char 数组 / c_char_p / 普通 str。

        mp.Value("s") 在 Python 3.11 上不可用，所以共享量是 ``c_char * 16``；
        而单测里常常直接塞一个字符串进来，这里一并兼容。
        """
        return _read_str(value)

    @property
    def mode(self) -> Mode:
        try:
            return Mode(self._raw_mode(self._mode))
        except ValueError:
            return Mode.IDLE

    @mode.setter
    def mode(self, v: Mode) -> None:
        _write_str(self._mode, v.value if isinstance(v, Mode) else str(v))

    # profile -----------------------------------------------------------
    @property
    def profile(self) -> Profile:
        """当前面具；载体缺失或值非法时回落到 ``PRIVATE``。"""
        if self._profile is None:
            return Profile.PRIVATE
        try:
            return Profile(_read_str(self._profile))
        except ValueError:
            return Profile.PRIVATE

    @profile.setter
    def profile(self, v: Profile | str) -> None:
        if self._profile is None:
            return
        _write_str(self._profile, v.value if isinstance(v, Profile) else str(v))

    # 便捷 --------------------------------------------------------------
    def is_mirror(self) -> bool:
        return self.mode is Mode.MIRROR

    def is_avatar(self) -> bool:
        return self.mode is Mode.AVATAR

    def is_singing(self) -> bool:
        return self.mode is Mode.SINGING

    def is_duet(self) -> bool:
        return self.mode is Mode.DUET


class SingingState:
    """SINGING 模式的歌曲播放状态——与对话 TurnState 独立。

    生命周期：IDLE → PREPARING(对齐歌词) → SYNTHESIZING(送引擎) → PLAYING(音频在播) → DONE
    中途可被 STOP 打断（切 Mode 或用户停止），或被 INTERRUPT（DUET 模式下分身接唱段落）。
    """

    IDLE = "idle"
    PREPARING = "preparing"       # 歌词对齐 + 旋律预处理
    SYNTHESIZING = "synthesizing"
    PLAYING = "playing"
    INTERRUPTED = "interrupted"   # DUET：分身让出麦克风段
    STOPPED = "stopped"
    DONE = "done"
    FAILED = "failed"


def silence(n: int, channels: int = 1) -> np.ndarray:
    return np.zeros((n, channels), dtype="float32")


def _read_str(value) -> str:
    """从共享载体读字符串：c_char 数组 / bytes / 普通 str 都兼容。"""
    if isinstance(value, str):
        return value
    raw = value.value
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "ignore")
    return str(raw or "").rstrip("\x00")


def _write_str(holder, val: str) -> None:
    with holder.get_lock():
        if isinstance(holder.value, str):
            return                          # 单测里的字符串替身，忽略写入
        holder.value = val.encode()


class NullState:
    """独立运行/单测时用的空状态：所有参数只读默认值，mode 固定 IDLE。"""

    pitch = 0
    mute = False
    buffer_ms = 80
    mode = Mode.IDLE
    profile = Profile.PRIVATE

    def is_mirror(self) -> bool:
        return False

    def is_avatar(self) -> bool:
        return False
