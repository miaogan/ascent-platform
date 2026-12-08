"""表达层：情感韵律映射 + 多语言切换路由。

定位
----
感知层（libs/perception.py）负责"听懂了什么情绪"；Cortex / dialogue 负责"要说什么"；
本层负责最后一公里——**把「文本 + 情绪 + 语言」翻译成 TTS 能直接消费的韵律参数与音色**。

没有这一层，人格再像，声音也是平的：开心和生气都用同一套语速语调，
观众立刻听出"这是念稿"。

两件事
------
1. **情感韵律映射**：emotion（沿用感知层的标签集）→ ``Prosody``（语速 / 音高 / 能量 / 停顿）。
   表驱动，intensity 只在"偏离中性"的幅度上做缩放——强度为 0 时退回中性。
2. **多语言切换路由**：``detect_language`` 从文本推断语种，``route_voice`` 按语种
   选音色。这样同一句里中英混排也能落到最合适的音色（见 backends.OpenAICompatTTS.voice_map）。

零依赖降级
----------
只依赖标准库 + numpy。``apply_prosody`` 是给"本地引擎不吃韵律参数"时用的兜底：
直接在 float32 PCM 上做增益 + 变速 + 变调（廉价相位无关实现，不保共振峰）。
云端/本地引擎若支持 speed/pitch 参数，直接走 ``SpeechPlan.tts_kwargs()`` 更精确。

与其它模块的关系
----------------
    perception.TextEmotionResult.label → prosody_for(label, confidence) → SpeechPlan
    SpeechPlan → dialogue._speak_sentence / OpenAICompatTTS.voice_map
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

# 与 libs/perception.py 的 EMOTION_LABELS 对齐（少一个都会让 mapping 落空）
EMOTION_LABELS = frozenset({
    "positive", "negative", "curious", "excited",
    "neutral", "tired", "hesitant", "angry",
})

SUPPORTED_LANGUAGES = ("zh", "en", "ja", "ko", "other")
DEFAULT_LANGUAGE = "zh"          # 本产品以中文人格为主，识别不出时按 zh 兜底


# ---------------------------------------------------------------- 情感韵律
@dataclass(frozen=True)
class Prosody:
    """一组可直接喂给 TTS 引擎的韵律参数。

    ``rate``：相对语速倍率（1.0 = 原速，>1 更快）。
    ``pitch_semitones``：相对音高偏移（半音，>0 更高）。
    ``energy``：相对能量倍率（1.0 = 原响度）。
    ``pause_ms``：句间建议停顿（毫秒）。
    """

    rate: float = 1.0
    pitch_semitones: float = 0.0
    energy: float = 1.0
    pause_ms: int = 120
    emotion: str = "neutral"
    intensity: float = 1.0

    def is_neutral(self) -> bool:
        return (abs(self.rate - 1.0) < 1e-6 and abs(self.pitch_semitones) < 1e-6
                and abs(self.energy - 1.0) < 1e-6)


# emotion → (rate, pitch_semitones, energy, pause_ms) 的"满强度"基准。
# 中性是原点：intensity 只在偏离中性的幅度上缩放（0 → 完全中性）。
#
# 幅度是**刻意调大的**。真人说话的兴奋/疲惫，语速与基频能差到 ±20~30%，
# 而早先这张表只给 ±5%（positive 1.05），落到 Edge 上就是 "+3% 语速 +3Hz"，
# 人耳根本分辨不出——那正是"念旁白"的听感来源。宁可稍微夸张，也不要没差别。
_NEUTRAL = (1.0, 0.0, 1.0, 120)
_EMOTION_TABLE: dict[str, tuple[float, float, float, int]] = {
    "neutral":  _NEUTRAL,
    "positive": (1.08, 1.5, 1.12, 100),
    "excited":  (1.18, 4.0, 1.30, 60),
    "curious":  (1.02, 1.5, 1.06, 150),
    "hesitant": (0.86, -1.0, 0.92, 260),
    "tired":    (0.80, -3.0, 0.80, 220),
    "negative": (0.94, -1.5, 0.93, 180),
    "angry":    (1.12, 2.5, 1.35, 70),
}

_RATE_MIN, _RATE_MAX = 0.5, 2.0
_PITCH_MIN, _PITCH_MAX = -12.0, 12.0
_ENERGY_MIN, _ENERGY_MAX = 0.2, 2.0
_PAUSE_MIN, _PAUSE_MAX = 0, 1000


def prosody_for(emotion: str, *, intensity: float = 1.0) -> Prosody:
    """把情绪标签 + 强度映射成韵律参数。

    ``intensity`` 只缩放"偏离中性"的部分：0 → 中性，1 → 表里的满强度基准。
    未知情绪按中性处理（不编造，不崩）。
    """
    emo = emotion if emotion in _EMOTION_TABLE else "neutral"
    k = _clamp(float(intensity), 0.0, 1.0)
    base = _EMOTION_TABLE[emo]
    rate = _NEUTRAL[0] + (base[0] - _NEUTRAL[0]) * k
    pitch = _NEUTRAL[1] + (base[1] - _NEUTRAL[1]) * k
    energy = _NEUTRAL[2] + (base[2] - _NEUTRAL[2]) * k
    pause = _NEUTRAL[3] + (base[3] - _NEUTRAL[3]) * k
    return Prosody(
        rate=round(_clamp(rate, _RATE_MIN, _RATE_MAX), 4),
        pitch_semitones=round(_clamp(pitch, _PITCH_MIN, _PITCH_MAX), 3),
        energy=round(_clamp(energy, _ENERGY_MIN, _ENERGY_MAX), 4),
        pause_ms=int(_clamp(pause, _PAUSE_MIN, _PAUSE_MAX)),
        emotion=emo, intensity=k,
    )


# ---------------------------------------------------------------- 多语言路由
_SCRIPT_RANGES: tuple[tuple[str, tuple[tuple[int, int], ...]], ...] = (
    ("zh", ((0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0xF900, 0xFAFF))),   # CJK 汉字
    ("ja", ((0x3040, 0x309F), (0x30A0, 0x30FF))),                     # 平/片假名
    ("ko", ((0xAC00, 0xD7A3), (0x1100, 0x11FF))),                     # 谚文
    ("en", ((0x41, 0x5A), (0x61, 0x7A))),                             # 拉丁字母
)


def intensity_from_confidence(confidence: float) -> float:
    """把感知层的置信度换成韵律强度。

    不能直接拿 confidence 当强度：感知层给的是**归一化占比**，8 个标签各有
    0.1 的底分，于是"一句毫无情绪标记的话"也有 0.125 的置信度，而"带 2 个
    正向词的话"只有 0.46。直接用的后果是：所有情绪都停在半强度以下，
    兴奋和疲惫听不出差别——正是"念旁白"的来源。

    这里把 [0.15, 0.50] 线性拉到 [0, 1]（两端夹紧）：

        0 个情绪标记 ≈ 0.125 → 0.00（完全中性）
        1 个情绪标记 ≈ 0.33  → 0.51
        2 个情绪标记 ≈ 0.46  → 0.89
        3 个情绪标记 ≈ 0.55  → 1.00
    """
    return _clamp((float(confidence) - 0.15) / 0.35, 0.0, 1.0)


# ---------------------------------------------------------------- 句子切分
# 为什么按句切：整段话只套一套韵律，就是"念稿"——同一句话里前半句在感叹、
# 后半句在叹气，用一套 rate/pitch 是念不出来的。切成句，每句自己一套韵律，
# 再拼回去，段落里才有起伏。
#
# 顺带解决停顿：每句都带句末标点，Edge 自己会在标点处留出自然停顿，
# 不需要我们往 PCM 里塞静音——塞了反而会让口型在静音里继续动。
_MAX_SENTENCE_PARTS = 5          # 超过就合并，别为一长段发十几次合成请求
_COMMA_SPLIT_MIN_LEN = 30        # 超过这么长的句子才在逗号处再切（一口气念不完）
_COMMA_PART_MIN_LEN = 12         # 逗号切出来的碎片短于此就并回去：
                                 # 太短的片段单独合成会各起一次调，听着像报流水账

_SENT_END_CHARS = "。！？!?…；;\n"
_SENT_END_CLUSTER = "。！？!?…；;"      # 「……」「？！」这种连着的一起切


def split_sentences(text: str, *, max_parts: int = _MAX_SENTENCE_PARTS) -> list[str]:
    """按句末标点切句，保留标点。切不动就整段返回。

    刻意**不在**，、：处切——那是语气停顿，切开会破坏句子内部的连贯；
    切开了每句又会各自重新起调，反而更碎。
    """
    t = (text or "").strip()
    if not t:
        return []
    parts: list[str] = []
    buf = ""
    i, n = 0, len(t)
    while i < n:
        buf += t[i]
        if t[i] in _SENT_END_CHARS:
            j = i + 1
            while j < n and t[j] in _SENT_END_CLUSTER:
                buf += t[j]
                j += 1
            parts.append(buf.strip())
            buf = ""
            i = j
        else:
            i += 1
    if buf.strip():
        parts.append(buf.strip())

    # 太短的碎片（"嗯"、"好"）并回上一句：为它单独发一次合成请求不值，
    # 而且单独成句会被重新起调，听着一字一顿。
    merged: list[str] = []
    for p in parts:
        if merged and len(p) <= 2:
            merged[-1] += p
        else:
            merged.append(p)

    # 超长句（一口气念不完）才在逗号处再切一次。短句不切——
    # 切开的每一段都会被重新起调，短句切碎了听着一字一顿。
    expanded: list[str] = []
    for p in merged:
        if len(p) > _COMMA_SPLIT_MIN_LEN and ("，" in p or "," in p):
            expanded.extend(_split_long_on_commas(p))
        else:
            expanded.append(p)
    merged = expanded

    if max_parts > 0 and len(merged) > max_parts:
        head = merged[:max_parts - 1]
        head.append("".join(merged[max_parts - 1:]))
        merged = head
    return merged


# ---------------------------------------------------------------- 文本整形
# 对 Edge / Azure 这类"只认 rate/pitch/volume"的引擎，**标点比参数更管用**：
# 文本会被 XML 转义（edge-tts 没有 SSML 透传），想塞 <emphasis> 是行不通的；
# 但"今天天气不错"和"今天天气不错！"念出来是两个语调——前者就是念稿。
# 这一层在文本进引擎之前，把它摆成"能念出语气"的样子。
_TONE_TAIL: dict[str, str] = {
    "excited": "！",
    "angry": "！",
    "positive": "！",
    "curious": "？",
    "hesitant": "……",
    "tired": "……",
    "negative": "……",
}
_HAS_TAIL = "。！？!?…"
# 强度门槛：不到这个份上就别乱加感叹号，否则每句话都在喊
_TAIL_MIN_INTENSITY = 0.60
_UPGRADE_MIN_INTENSITY = 0.75
# 长句没有任何逗号 → 一口气念完，听着就是旁白。在这些连接词前补一个。
_BREAK_WORDS = ("但是", "不过", "然后", "因为", "所以", "而且",
               "如果", "其实", "后来", "还有", "虽然", "接着")
_BREAK_MIN_LEN = 22


def shape_text(text: str, prosody: "Prosody | None" = None) -> str:
    """按韵律把一句摆成"能念出语气"的样子。只动标点，不动字词。

    两步：
      1. 长句且没有逗号 → 在连接词前补一个逗号（给一口气喘的机会）
      2. 句末没有标点 → 按情绪补；已有句号且情绪够强 → 升级成 ！/？

    ``prosody`` 为 None 时只做第 1 步（纯排版，不加情绪色彩）。
    """
    t = (text or "").strip()
    if not t:
        return t
    t = _insert_breath(t)
    if prosody is None:
        return t

    emo = prosody.emotion
    k = prosody.intensity
    tail = _TONE_TAIL.get(emo, "。")
    last = t[-1]
    if last not in _HAS_TAIL:
        # 情绪不到位就退成句号——"嗯。"比"嗯！"安全得多
        if k < _TAIL_MIN_INTENSITY:
            tail = "。"
        t += tail
    elif last == "。" and k >= _UPGRADE_MIN_INTENSITY and tail in ("！", "？"):
        # 已经自己带了句号，但情绪够强：陈述句也要念出感叹/疑问的调子。
        # 已经是 ！？… 的就不动，别把别人的标点改掉。
        t = t[:-1] + tail
    return t


def _split_long_on_commas(t: str) -> list[str]:
    """长句按逗号再切一刀，逗号留在前一段末尾。

    贪心累积：攒够 ``_COMMA_PART_MIN_LEN`` 才切。直接按每个逗号切会把
    "我昨天去了海边，看到了一只鲸鱼"切成两段 8 字，各自单独合成＝各起一次调，
    听着像报流水账；攒够再切，切出来的才是一口完整的气。
    """
    parts: list[str] = []
    buf = ""
    for ch in t:
        buf += ch
        if ch in ("，", ","):
            parts.append(buf)
            buf = ""
    if buf:
        parts.append(buf)
    if len(parts) < 2:
        return [t]

    merged: list[str] = []
    acc = ""
    for i, p in enumerate(parts):
        acc += p
        if len(acc) >= _COMMA_PART_MIN_LEN and i < len(parts) - 1:
            merged.append(acc)
            acc = ""
    if acc:
        if merged and len(acc) < _COMMA_PART_MIN_LEN:
            merged[-1] += acc          # 尾巴太短就并回上一段
        else:
            merged.append(acc)
    return merged or [t]


def _insert_breath(t: str) -> str:
    """长句没逗号时，在第一个位置合适的连接词前补一个逗号。只补一个。"""
    if len(t) < _BREAK_MIN_LEN:
        return t
    if any(c in t for c in "，,、；;：:！!？?"):
        return t
    for w in _BREAK_WORDS:
        i = t.find(w)
        # 太靠前/太靠后都不切：切了会变成"开场半句 + 结尾半句"
        if 4 <= i <= len(t) - 6:
            return t[:i] + "，" + t[i:]
    return t


def detect_language(text: str) -> str:
    """从文本推断语种，返回 ``zh`` / ``en`` / ``ja`` / ``ko`` / ``other``。

    规则（够用且确定）：
      · 出现假名 → ja（日文即便夹汉字也优先判日）
      · 否则出现谚文 → ko
      · 否则按汉字/拉丁字母的字符数比多少取众
      · 都没有（纯符号/数字）→ 回落到 DEFAULT_LANGUAGE
    """
    t = text or ""
    if not t:
        return DEFAULT_LANGUAGE
    counts: dict[str, int] = {lang: 0 for lang, _ in _SCRIPT_RANGES}
    for ch in t:
        cp = ord(ch)
        for lang, ranges in _SCRIPT_RANGES:
            if any(lo <= cp <= hi for lo, hi in ranges):
                counts[lang] += 1
                break
    if counts["ja"] > 0:
        return "ja"
    if counts["ko"] > 0:
        return "ko"
    best = max(("zh", "en"), key=lambda k: counts[k])
    if counts[best] == 0:
        return DEFAULT_LANGUAGE
    return best


def route_voice(language: str, voice_map: dict[str, str] | None, default: str = "") -> str:
    """按语种选音色。命中不了就回落到 default。"""
    if not voice_map:
        return default
    return voice_map.get(language, default)


# ---------------------------------------------------------------- 语音计划
@dataclass(frozen=True)
class SpeechPlan:
    """一次发声的完整描述：说什么、什么语言、用什么音色、带什么韵律。"""

    text: str
    language: str
    voice: str
    prosody: Prosody
    emotion: str = "neutral"
    intensity: float = 1.0
    extra: dict = field(default_factory=dict)

    def tts_kwargs(self) -> dict:
        """给 TTS 引擎的关键字参数（支持 speed/pitch 的引擎直接用）。"""
        kw: dict = {"voice": self.voice}
        if abs(self.prosody.rate - 1.0) >= 1e-6:
            kw["speed"] = self.prosody.rate
        if abs(self.prosody.pitch_semitones) >= 1e-6:
            kw["pitch"] = self.prosody.pitch_semitones
        kw.update(self.extra)
        return kw


def plan_speech(text: str, *, emotion: str = "neutral", intensity: float = 1.0,
                language: str | None = None,
                voice_map: dict[str, str] | None = None,
                default_voice: str = "") -> SpeechPlan:
    """组装一次发声计划：自动推断语种 + 路由音色 + 映射韵律。"""
    text = text or ""
    lang = language or detect_language(text)
    voice = route_voice(lang, voice_map, default_voice)
    return SpeechPlan(
        text=text, language=lang, voice=voice,
        prosody=prosody_for(emotion, intensity=intensity),
        emotion=emotion, intensity=intensity,
    )


# ---------------------------------------------------------------- PCM 兜底
def apply_prosody(samples: np.ndarray, sample_rate: int, prosody: Prosody,
                  parts: "set[str] | None" = None) -> np.ndarray:
    """在 float32 PCM 上落韵律（给不吃韵律参数的本地引擎兜底）。

    顺序：变调（保时长）→ 变速 → 增益 → 削波。

    变调/变速有两条实现路径，自动择优：
      * **pyrubberband**（装了就用）：Rubber Band 库，**保共振峰**——升调不会
        "花栗鼠化"、降调不发闷。CosyVoice 整段合成后才落韵律（stream=False），
        是离线一次性处理，匹配它的 subprocess 开销。
      * **线性重采样兜底**（没装时）：廉价相位无关实现，不保共振峰，
        对短句语气增强够用但音高变化会带音色失真。

    需要更自然就走引擎原生 speed/pitch（``SpeechPlan.tts_kwargs``）。

    parts 用来只落其中几项：引擎自己已经接管的维度要从这里剔掉，否则会被
    算两遍。CosyVoice 原生控语速（speed），就传 parts={"pitch","energy"}；
    不传的话三项全落（旧行为，给完全不吃韵律的引擎用）。
    """
    x = np.asarray(samples, dtype="float32").reshape(-1)
    if x.size == 0:
        return x
    want = {"pitch", "rate", "energy"} if parts is None else set(parts)

    do_pitch = "pitch" in want and abs(prosody.pitch_semitones) >= 1e-6
    do_rate = "rate" in want and abs(prosody.rate - 1.0) >= 1e-6

    # 高保真路径：Rubber Band 一次调用同时完成保共振峰的变调 + 变速。
    # 失败（没装/超时/格式问题）静默退回线性兜底，绝不让韵律把整句弄没声。
    if do_pitch or do_rate:
        rb = _try_rubberband(
            x, sample_rate,
            semitones=prosody.pitch_semitones if do_pitch else 0.0,
            rate=prosody.rate if do_rate else 1.0)
        if rb is not None:
            x = rb
            do_pitch = do_rate = False   # 已被高保真路径接管

    # 1) 变调：Rubber Band 不可用时优先走 WORLD（pyworld）——只缩放 F0、
    #    谱包络原样保留，听起来还是同一个人的音色；线性重采样会把共振峰
    #    一起搬走（降调发闷、升调发尖，带金属味），这正是"声音不对"的来源。
    if do_pitch:
        world = _try_world_pitch(x, sample_rate, prosody.pitch_semitones)
        if world is not None:
            x = world
            do_pitch = False

    # 2) 变调（线性兜底）：先按 p 倍重采样（音高变、时长变），再拉回原长（时长还原）
    if do_pitch:
        p = 2.0 ** (prosody.pitch_semitones / 12.0)
        tmp = _resample_linear(x, max(1, int(round(x.size / p))))
        x = _resample_linear(tmp, x.size)

    # 3) 变速（线性兜底）：rate>1 → 更短更快
    if do_rate:
        n_out = max(1, int(round(x.size / prosody.rate)))
        x = _resample_linear(x, n_out)

    # 4) 能量
    if "energy" in want and abs(prosody.energy - 1.0) >= 1e-6:
        x = x * float(prosody.energy)

    # 5) 削波保护：硬 clip 会把能量>1 的句子削成方波（听感是爆音/嘶哑）。
    #    先按峰值压回安全区，保留波形形状。
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if peak > 0.99:
        x = x * (0.99 / peak)
    return x.astype("float32")


def _try_world_pitch(x: np.ndarray, sample_rate: int,
                     semitones: float) -> "np.ndarray | None":
    """用 pyworld 的 WORLD 分解做保共振峰变调。不可用/无浊音时返回 None。

    WORLD 把声音拆成 F0 + 谱包络 + 非周期成分；只缩放 F0 再合成回去，
    音色（共振峰）不变——同一个人的音高变了，而不是换成另一个人。
    长度与输入对齐（WORLD 帧数换算可能有几毫秒出入，裁/补到原长）。
    """
    try:
        import pyworld as pw  # type: ignore
    except Exception:                                  # noqa: BLE001
        return None
    try:
        x64 = np.ascontiguousarray(np.asarray(x, dtype=np.float64))
        if x64.size < sample_rate // 10:               # <100ms 分析不出稳定 F0
            return None
        f0, sp, ap = pw.wav2world(x64, sample_rate, frame_period=10.0)
        if f0.size == 0 or not np.any(f0 > 0):
            return None
        y = pw.synthesize(f0 * (2.0 ** (semitones / 12.0)), sp, ap,
                          sample_rate, frame_period=10.0)
        y = np.asarray(y, dtype=np.float32)
        if y.size == 0:
            return None
        # WORLD 在极短/纯音输入上会给出非有限值（NaN/Inf）。那比"没变调"糟——
        # 一旦混进音频，整句就是爆音。判不了就老实退回线性兜底。
        if not np.all(np.isfinite(y)):
            return None
        if float(np.max(np.abs(y))) < 1e-6:
            return None
        if y.size >= x.size:
            return y[:x.size]
        out = np.zeros_like(x)
        out[:y.size] = y
        return out
    except Exception:                                  # noqa: BLE001
        return None


def _try_rubberband(x: np.ndarray, sample_rate: int, *,
                    semitones: float, rate: float) -> "np.ndarray | None":
    """用 Rubber Band 做保共振峰的变调 + 变速。不可用返回 None（调用方退回兜底）。

    pyrubberband 是 subprocess 调 rubberband 二进制，有固定开销——所以只在
    "整段合成后一次性落韵律"的离线场景用（CosyVoice stream=False 正是如此），
    不在逐块实时流上用。这里不 log：探测失败是常态（没装），不该刷警告。
    """
    try:
        import pyrubberband as pyrb  # type: ignore
    except Exception:                                # noqa: BLE001
        return None
    try:
        out = x
        # 顺序：先变速（时长变、音高不变），再变调（音高变、时长不变）。
        # Rubber Band 的 time_stretch 保音高、pitch_shift 保时长，与线性兜底语义一致。
        if abs(rate - 1.0) >= 1e-6:
            out = pyrb.time_stretch(out, sample_rate, rate)
        if abs(semitones) >= 1e-6:
            out = pyrb.pitch_shift(out, sample_rate, semitones)
        return np.asarray(out, dtype="float32").reshape(-1)
    except Exception:                                # noqa: BLE001
        return None


def _resample_linear(x: np.ndarray, n_out: int) -> np.ndarray:
    """线性插值重采样到 n_out 个样本（与 backends.resample_linear 同策略，这里独立实现避免循环依赖）。"""
    if x.size == 0 or n_out <= 0:
        return np.zeros(max(0, n_out), dtype="float32")
    if n_out == x.size:
        return x.astype("float32")
    idx = np.linspace(0, x.size - 1, n_out)
    return np.interp(idx, np.arange(x.size), x).astype("float32")


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))
