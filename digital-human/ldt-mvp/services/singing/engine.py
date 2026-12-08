"""唱歌引擎抽象层。

为什么要抽象
-----------
用户的"仿声纹唱歌"有两条根本不同的技术路线，引擎参数、输入、显存都不一样：

    SVC（歌声转换）：你给一段别人的唱歌干声 → 输出你的音色唱的同一首。
        优点：成熟（so-vits-svc / RVC singing）、开源、效果好。
        缺点：需要你先有"自己的歌声模型"（30min 以上干净干声训练）。

    SVS（歌声合成）：你给歌词 + 旋律（MIDI/F0 曲线）+ 30s 参考音色
        → 输出你音色唱的歌。
        优点：零训练、音色克隆只要一段音频。
        缺点：开源生态刚起来（Fish-Speech / Minimax / Ming-3.0-tts），
        长旋律稳定性不如 SVC。

本层用一个统一接口 ``stream(segment, voice_ctx) -> Iterator[np.ndarray]``
把两条路线包起来，服务层不关心底下是 so-vits 还是 Fish-Speech。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Iterator

import numpy as np

from libs.singing_packets import MelodySegment


class SingingEngineError(Exception):
    """唱歌引擎错误——不应该在初始化阶段让进程崩掉，引擎层把任何加载/推理失败
    都转成这个异常，让服务层决定降级策略（静音 / 切回对话模式）。"""


class BaseSingingEngine(ABC):
    """唱歌引擎的最小接口。

    引擎必须是**流式、可取消**的：``stream`` 是生成器，消费端可以在迭代
    中途 break 来停止合成（DUET 场景，分身让出某一段麦克风）。
    """

    engine_name: str = "base"

    # 是否**真的会合成声音**。默认 True；占位实现必须显式设为 False。
    # 为什么需要这个常量：只看 ``ready`` 分不清"模型加载好了"和"模型加载好了
    # 但推理没接线"。后者曾经让 svc_rvc_sing / svs_fishspeech 表现为
    # "引擎就绪、任务成功、输出一片寂静"——比直接报错难排查得多。
    IMPLEMENTED: bool = True

    def __init__(self, log=None):
        self.log = log
        self.ready = False
        self._hint = ""  # 未就绪时的人类可读原因

    def produces_audio(self) -> bool:
        """这个引擎当前会不会真的出声（ready 且非占位）。"""
        return bool(self.ready) and bool(self.IMPLEMENTED)

    @abstractmethod
    def load(self, cfg) -> None:
        """加载模型权重 / 引擎上下文。失败必须 raise SingingEngineError。"""

    @abstractmethod
    def stream(
        self,
        segment: MelodySegment,
        lyrics_text: str,
        voice_ctx: dict | None = None,
    ) -> Iterator[np.ndarray]:
        """流式合成一段。yield float32 mono 块，每块 20–50ms。

        voice_ctx 是引擎特定的额外参数，SVC 场景传 source_dry_path + f0_method，
        SVS 场景传 prompt_wav + prompt_text。统一成 dict 避免接口膨胀。
        """

    @property
    def hint(self) -> str:
        return self._hint

    def close(self) -> None:
        """释放显存 / 关闭引擎。默认空实现，子类按需要覆写。"""


class PassthroughSingingEngine(BaseSingingEngine):
    """没装任何引擎时的占位：输出等长静音，保证链路不崩，便于调试下游。

    与 ``audio.tts.PassthroughTTS`` 同思路。
    """

    engine_name = "passthrough"
    IMPLEMENTED = False      # 明确声明：这一个本来就不出声

    def load(self, cfg) -> None:
        self.ready = True
        self._hint = "唱歌引擎未就绪 → 输出静音占位"
        if self.log:
            self.log.warning(self._hint)

    def stream(self, segment, lyrics_text, voice_ctx=None):
        sr = (voice_ctx or {}).get("sample_rate", 48000)
        dur = max(0.5, segment.end_s - segment.start_s)
        n = int(sr * dur)
        step = int(sr * 0.04)   # 40ms 一块，与 audio.block_ms 对齐
        for i in range(0, n, step):
            yield np.zeros(min(step, n - i), dtype="float32")

    def close(self) -> None:
        pass


def build_singing_engine(cfg, log=None) -> BaseSingingEngine:
    """按配置构建引擎。加载失败自动降级到 PassthroughSingingEngine，不抛异常。"""
    name = getattr(cfg, "engine", "passthrough")
    if name == "svc_rvc_sing":
        try:
            from services.singing.svc_rvc_sing import RVCSingEngine
            e = RVCSingEngine(log=log)
            e.load(cfg)
            _warn_if_silent(e, log)
            return e
        except SingingEngineError as exc:
            if log:
                log.warning("RVC singing 加载失败: %s → 降级 passthrough", exc)
        except ImportError as exc:
            if log:
                log.warning("rvc-python 未安装: %s → 降级 passthrough", exc)
    elif name == "soulx_singer":
        try:
            from services.singing.soulx_singer import SoulXSingerEngine
            e = SoulXSingerEngine(log=log)
            e.load(cfg)
            _warn_if_silent(e, log)
            return e
        except SingingEngineError as exc:
            if log:
                log.warning("SoulX-Singer 加载失败: %s → 降级 passthrough", exc)
    elif name == "svs_fishspeech":
        try:
            from services.singing.svs_fishspeech import FishSpeechSvsEngine
            e = FishSpeechSvsEngine(log=log)
            e.load(cfg)
            _warn_if_silent(e, log)
            return e
        except SingingEngineError as exc:
            if log:
                log.warning("Fish-Speech 加载失败: %s → 降级 passthrough", exc)
        except ImportError as exc:
            if log:
                log.warning("fish-speech 未安装: %s → 降级 passthrough", exc)
    else:
        if log:
            log.info("singing.engine=%s 未识别 → passthrough", name)
    e = PassthroughSingingEngine(log=log)
    e.load(cfg)
    return e


def _warn_if_silent(e: BaseSingingEngine, log) -> None:
    """引擎"加载成功"但推里没接线时，必须在启动阶段就把话说清楚。

    否则用户点了唱歌，听到一片寂静，日志里却写着任务完成——
    这种"假成功"比报错难排查得多。
    """
    if not log or e.produces_audio():
        return
    log.warning("=" * 60)
    log.warning("唱歌引擎 %s 已加载，但**推理未接线** → 输出将是静音",
                getattr(e, "engine_name", "?"))
    log.warning("原因: %s", e.hint or "未说明")
    log.warning("=" * 60)


def describe_engine(e: BaseSingingEngine) -> dict:
    """给控制面用的引擎状态：能否出声、为什么不能。

    唱歌链路最容易出现的"假成功"是：引擎 ready=True、任务报完成，
    但输出全是静音。这里把 ``produces_audio()`` 和 hint 一起暴露，
    让控制面一眼能看出"现在是不是真的会响"。
    """
    return {
        "engine": getattr(e, "engine_name", "?"),
        "ready": bool(getattr(e, "ready", False)),
        "implemented": bool(getattr(e, "IMPLEMENTED", True)),
        "produces_audio": bool(e.produces_audio()) if hasattr(e, "produces_audio") else False,
        "hint": getattr(e, "hint", "") or "",
    }
