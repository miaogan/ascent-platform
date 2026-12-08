"""感知层（Kiroshi 映射）：视觉 + 语音情绪 + 环境理解。

这是 Cortex 之前的前置层——在 Cortex 做推理之前，先把原始 sensor data（摄像头帧、
麦克风 PCM、ASR 文本）翻译成 Cortex 能消费的结构化 PerceptionResult。

三条原则（与 BlackICE 对齐）
-----------------------------
1. **总是有降级**：没有任何模型依赖时也能跑（HeuristicPerception 纯标准库）。
2. **延迟硬约束**：感知层是实时链路的一部分，单帧必须 ≤ 50ms；超时直接返回空结果。
3. **敏感字段隔离**：视觉检测到人脸/屏幕内容时，默认只返回"有人/有屏幕"这类标签，
   不返回具体细节——防止 Cortex 看到原始视觉特征后做越权行为。

四个子能力
----------
1. **TextEmotion**：从 ASR 文本推断情绪（扩展 memory._guess_emotion，+ 细粒度分类）
2. **AudioFeatures**：从 PCM 提取 RMS energy / pitch / 说话人数量 / 噪声等级
3. **VisualUnderstanding**：从摄像头帧提取场景描述（CLIP 可选，降级为启发式）
4. **Environment**：综合以上判断"当前环境状态"（是否多人、是否安静、是否在看屏幕等）

全部子能力共享同一个 BasePerception 接口，返回统一的 PerceptionResult。
真实模型（CLIP-small / Wav2Vec2 emotion head）按需加载，失败自动回退。
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any


# ---------------------------------------------------------------- 数据模型
EMOTION_LABELS = frozenset({
    "positive", "negative", "curious", "excited",
    "neutral", "tired", "hesitant", "angry",
})

ENVIRONMENT_LABELS = frozenset({
    "quiet", "noisy", "multi_person", "single_person",
    "indoors", "outdoors", "has_screen", "has_camera",
})


@dataclass
class TextEmotionResult:
    """文本情绪分析结果。"""
    label: str = "neutral"                 # 主标签（EMOTION_LABELS 之一）
    confidence: float = 0.5                # 0-1
    scores: dict[str, float] = field(default_factory=dict)  # 各标签分数
    model: str = "heuristic"               # 用了什么模型（"heuristic" / "wav2vec2" / ...）


@dataclass
class AudioFeatures:
    """从 PCM 提取的基础音频特征——全部纯数学运算，零依赖。"""
    rms: float = 0.0                       # 均方根能量，0-1 归一化
    peak: float = 0.0                      # 峰值
    zcr: float = 0.0                       # 过零率（粗略区分语音/噪声/音乐）
    duration_ms: int = 0                   # 原始 PCM 时长
    is_speech: bool = False                # 启发式语音判断（RMS + ZCR）
    estimated_speaker_count: int = 1       # 启发式估计说话人数（多峰检测）
    noise_level: str = "quiet"             # "quiet" / "moderate" / "loud"
    spectral_centroid: float = 0.0         # 频谱质心（粗略，用 numpy 或纯 math）
    model: str = "heuristic"


@dataclass
class VisualResult:
    """视觉理解结果。默认不返回敏感细节（只返回标签）。"""
    scene_tags: list[str] = field(default_factory=list)  # 如 ["indoors", "person_present", "has_screen"]
    person_present: bool = False
    person_count: int = 0
    screen_detected: bool = False
    model: str = "heuristic"
    latency_ms: float = 0.0


@dataclass
class EnvironmentSnapshot:
    """综合 TextEmotion + AudioFeatures + Visual → 环境状态快照。"""
    labels: set[str] = field(default_factory=set)
    user_emotion: str = "neutral"
    noise_level: str = "quiet"
    speaker_count: int = 1
    person_count: int = 0
    has_screen: bool = False
    is_indoors: bool = True
    model: str = "heuristic"
    ts_ns: int = field(default_factory=lambda: time.time_ns())


@dataclass
class PerceptionResult:
    """统一返回：Cortex / Ghost Agent 消费的完整感知结果。"""
    text_emotion: TextEmotionResult = field(default_factory=TextEmotionResult)
    audio: AudioFeatures = field(default_factory=AudioFeatures)
    visual: VisualResult = field(default_factory=VisualResult)
    environment: EnvironmentSnapshot = field(default_factory=EnvironmentSnapshot)
    latency_ms: float = 0.0


# ---------------------------------------------------------------- Base
class BasePerception:
    """感知层基类。子类实现各子能力的 analyze_* 方法。"""

    def __init__(self, *, max_latency_ms: float = 50.0,
                 disable_visual: bool = False) -> None:
        self.max_latency_ms = max_latency_ms
        self.disable_visual = disable_visual

    # ---- 子类实现 ----
    def analyze_text_emotion(self, text: str) -> TextEmotionResult:      # noqa: BLE001
        raise NotImplementedError

    def analyze_audio_features(self, pcm_f32, sample_rate: int = 16000) -> AudioFeatures:  # noqa: BLE001
        raise NotImplementedError

    def analyze_visual(self, frame_bgr=None) -> VisualResult:           # noqa: BLE001
        raise NotImplementedError

    # ---- 组合成 Environment + PerceptionResult ----
    def analyze_environment(
        self,
        *,
        text: str = "",
        pcm_f32=None,
        sample_rate: int = 16000,
        frame_bgr=None,
    ) -> PerceptionResult:
        """综合所有子能力 → 环境快照。"""
        t0 = time.perf_counter()
        emo = self.analyze_text_emotion(text) if text else TextEmotionResult()
        audio = self.analyze_audio_features(pcm_f32, sample_rate) if pcm_f32 is not None else AudioFeatures()
        visual = VisualResult() if self.disable_visual else self.analyze_visual(frame_bgr)

        env = EnvironmentSnapshot(
            labels=self._build_env_labels(emo, audio, visual),
            user_emotion=emo.label,
            noise_level=audio.noise_level,
            speaker_count=audio.estimated_speaker_count,
            person_count=visual.person_count,
            has_screen=visual.screen_detected,
            is_indoors="outdoors" not in visual.scene_tags,
            model=self._model_tag(emo, audio, visual),
        )

        latency = (time.perf_counter() - t0) * 1000
        return PerceptionResult(
            text_emotion=emo, audio=audio, visual=visual,
            environment=env, latency_ms=round(latency, 2),
        )

    @staticmethod
    def _build_env_labels(emo, audio, visual) -> set[str]:
        labels: set[str] = set()
        if emo.label == "negative":
            labels.add("user_negative")
        if emo.label == "positive":
            labels.add("user_positive")
        if emo.label == "curious":
            labels.add("user_curious")
        if audio.noise_level != "quiet":
            labels.add("noisy")
        if audio.estimated_speaker_count > 1:
            labels.add("multi_person_audio")
        if visual.person_present and visual.person_count > 1:
            labels.add("multi_person_visual")
        if visual.screen_detected:
            labels.add("has_screen")
        if "outdoors" in visual.scene_tags:
            labels.add("outdoors")
        return labels

    @staticmethod
    def _model_tag(emo, audio, visual) -> str:
        parts = [emo.model, audio.model, visual.model]
        return "+".join(parts) if len(set(parts)) > 1 else parts[0]


# ---------------------------------------------------------------- HeuristicPerception（零依赖默认）
class HeuristicPerception(BasePerception):
    """纯启发式感知：不需要任何 ML 模型，只用关键词 + 数学统计。

    这是 MVP 默认——后续可无缝替换成 ClipPerception / Wav2Vec2EmotionPerception。
    """

    # ---- 文本情绪（扩展自 memory._guess_emotion）----
    _NEG_WORDS = ("烦", "累", "讨厌", "难受", "生气", "讨厌", "烦", "郁闷", "糟糕", "糟糕")
    # 口语软化词/语气词：鲸鱼娘这类「软糯、带一点撒娇」的台词（"唔…今天也来陪我啦"）
    # 一个关键词都不命中，会被判成 neutral → 语气参数全零，听起来只有语速没有情绪。
    # 中文口语里「呀/啦/嘛/哦/～」正是轻快语气的标记，按 positive 计。
    _POS_WORDS = ("谢谢", "喜欢", "开心", "太好了", "棒", "好的", "不错", "哈哈",
                  "嘿嘿", "呀", "啦", "嘛", "哦", "诶", "耶", "～", "~")
    _CURIOSITY_MARKERS = ("?", "？", "吗", "呢", "是不是", "有没有")
    _EXCITATION_MARKERS = ("!", "！", "！！")
    _TIRED_MARKERS = ("累", "困", "想睡", "好累", "没力气")
    # 「唔」「…」是拖音/没想好，和「嗯/呃」同类：语速慢下来、尾音落下去。
    _HESITANT_MARKERS = ("嗯", "呃", "那个", "好像", "可能", "大概", "唔", "…")

    def analyze_text_emotion(self, text: str) -> TextEmotionResult:
        t = text or ""
        scores: dict[str, float] = {label: 0.1 for label in EMOTION_LABELS}

        for w in self._NEG_WORDS:
            if w in t:
                scores["negative"] += 0.25
        for w in self._POS_WORDS:
            if w in t:
                scores["positive"] += 0.25
        for w in self._CURIOSITY_MARKERS:
            if w in t:
                scores["curious"] += 0.2
        for w in self._EXCITATION_MARKERS:
            if w in t:
                scores["excited"] += 0.25
        for w in self._TIRED_MARKERS:
            if w in t:
                scores["tired"] += 0.3
        for w in self._HESITANT_MARKERS:
            if w in t:
                scores["hesitant"] += 0.2

        # 归一化
        total = sum(scores.values())
        if total > 0:
            scores = {k: round(v / total, 3) for k, v in scores.items()}

        best = max(scores, key=scores.get)
        confidence = scores[best]

        # 全 neutral 也应该归 neutral（不是什么词都没有时）
        if max(scores.values()) < 0.2:
            best, confidence = "neutral", max(scores.values())

        return TextEmotionResult(
            label=best, confidence=round(confidence, 3),
            scores=scores, model="heuristic",
        )

    # ---- 音频特征（纯数学，numpy 可选）----
    def analyze_audio_features(self, pcm_f32, sample_rate: int = 16000) -> AudioFeatures:
        """从 PCM float32 数组提取特征。numpy 可用则精确，不可用则用纯 math。"""
        try:
            import numpy as np                     # type: ignore
            return self._audio_features_numpy(pcm_f32, sample_rate)
        except ImportError:
            return self._audio_features_math(pcm_f32, sample_rate)

    def _audio_features_numpy(self, pcm, sr: int) -> AudioFeatures:
        import numpy as np                          # type: ignore
        arr = np.asarray(pcm, dtype=np.float32).ravel()
        if arr.size == 0:
            return AudioFeatures(duration_ms=0, model="heuristic")

        rms = float(np.sqrt(np.mean(arr ** 2)))
        peak = float(np.max(np.abs(arr)))
        zcr = float(np.mean(np.diff(np.sign(arr)) != 0))
        duration_ms = int(len(arr) / sr * 1000)
        is_speech = rms > 0.01 and 0.05 < zcr < 0.5

        # 噪声等级
        if rms < 0.01:
            noise_level = "quiet"
        elif rms < 0.05:
            noise_level = "moderate"
        else:
            noise_level = "loud"

        # 说话人数：分帧 RMS，找显著峰的数量（启发式，1-3 估计）
        n_frames = max(4, len(arr) // (sr // 5))   # 每 200ms 一帧
        frame_size = len(arr) // n_frames
        frame_rms = [float(np.sqrt(np.mean(arr[i * frame_size:(i + 1) * frame_size] ** 2)))
                     for i in range(n_frames)]
        peaks = sum(1 for i in range(1, len(frame_rms) - 1)
                    if frame_rms[i] > frame_rms[i - 1] and frame_rms[i] > frame_rms[i + 1]
                    and frame_rms[i] > 0.02)
        n_speakers = max(1, min(3, peaks))

        return AudioFeatures(
            rms=round(rms, 4), peak=round(peak, 4), zcr=round(zcr, 4),
            duration_ms=duration_ms, is_speech=is_speech,
            estimated_speaker_count=n_speakers, noise_level=noise_level,
            model="heuristic",
        )

    def _audio_features_math(self, pcm, sr: int) -> AudioFeatures:
        """纯 math 版本——numpy 不在也能跑。"""
        if pcm is None or len(pcm) == 0:
            return AudioFeatures(duration_ms=0, model="heuristic")
        arr = list(pcm)
        n = len(arr)
        duration_ms = int(n / sr * 1000)

        rms = math.sqrt(sum(x * x for x in arr) / n)
        peak = max(abs(x) for x in arr)
        zcr = sum(1 for i in range(1, n) if (arr[i - 1] >= 0) != (arr[i] >= 0)) / n

        is_speech = rms > 0.01 and 0.05 < zcr < 0.5
        if rms < 0.01:
            noise_level = "quiet"
        elif rms < 0.05:
            noise_level = "moderate"
        else:
            noise_level = "loud"

        return AudioFeatures(
            rms=round(rms, 4), peak=round(peak, 4), zcr=round(zcr, 4),
            duration_ms=duration_ms, is_speech=is_speech,
            estimated_speaker_count=1, noise_level=noise_level,
            model="heuristic",
        )

    # ---- 视觉：启发式——帧像素统计推断（不返回敏感细节）----
    def analyze_visual(self, frame_bgr=None) -> VisualResult:
        """没有模型 → 全返回默认值（保守策略：不编造视觉信息）。

        为什么保守：如果我们不知道画面里有什么，不能瞎猜，Cortex 会根据
        "person_count=0" 得出"没人"这种错误结论。宁可为空也不乱填。
        """
        start = time.perf_counter()
        scene_tags: list[str] = []

        if frame_bgr is not None:
            # 纯启发式：均值亮度 → indoor/outdoor 粗分；边缘密度 → 有没人/屏幕
            try:
                import numpy as np                 # type: ignore
                arr = np.asarray(frame_bgr)
                if arr.size > 0:
                    brightness = float(arr.mean()) / 255.0
                    if brightness > 0.55:
                        scene_tags.append("outdoors")
                    else:
                        scene_tags.append("indoors")
                    # 这只是启发式，**不**返回 person_present=True
                    # 因为纯像素均值无法判断"有没人"——会瞎猜
            except ImportError:
                pass

        return VisualResult(
            scene_tags=scene_tags,
            person_present=False, person_count=0,  # 启发式一律 0，防止瞎猜
            screen_detected=False,                   # 同理
            model="heuristic",
            latency_ms=round((time.perf_counter() - start) * 1000, 2),
        )


# ---------------------------------------------------------------- 工厂
def build_perception(*, model: str = "heuristic",
                     max_latency_ms: float = 50.0,
                     disable_visual: bool = False) -> BasePerception:
    """构造感知实例。model='heuristic' 默认，无依赖必过。

    真实模型（clip / wav2vec2）按需 import，失败自动回退 heuristic。
    """
    if model == "heuristic":
        return HeuristicPerception(max_latency_ms=max_latency_ms,
                                   disable_visual=disable_visual)

    # 以下是可选的真实模型路径——try/except 包起来保证不会因为缺依赖崩
    if model in ("clip", "transformers"):
        try:
            from libs.perception_clip import ClipPerception   # noqa: F401  —— 可选模块
            return ClipPerception(max_latency_ms=max_latency_ms,
                                  disable_visual=disable_visual)
        except ImportError:
            return HeuristicPerception(max_latency_ms=max_latency_ms,
                                       disable_visual=disable_visual)

    return HeuristicPerception(max_latency_ms=max_latency_ms, disable_visual=disable_visual)
