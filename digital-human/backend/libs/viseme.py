"""viseme 层：把文本变成「什么时候张嘴、张成什么形状」。

为什么要有它
------------
之前口型只有 RMS 能量包络：嘴巴会跟着响度同步张合，但**永远是同一个形状**。
听者能看出"在响"，看不出"在说什么"——差的就是这一层。

虚拟主播的做法是 viseme：每个音素对应一个嘴形（VRM 规范给了五个预设
aa/ih/ou/ee/oh），按音素的时间点逐个放出来。这样"你好"和 "啊" 的嘴形
明显不同，跟嘴感就出来了。

三件事
------
1. **G2P**（字 → 音素）：中文走 pypinyin（没装则退回按字/按字母的粗切分），
   英文走字母规则。都不追求语音学正确——追求**确定、可测、零依赖兜底**。
2. **时间轴**：音素按"字数占比"分摊到总时长。标点处插一个静音段，
   于是口型会在逗号句号处真正闭上——这是"有标点感"的关键。
3. **插值**：相邻音素之间 30ms 交叉淡变，避免嘴形跳变。

为什么不用 forced alignment（音频→音素对齐）
------------------------------------------
那是精度最高的做法（Whisper 的 word timestamps 就能做），但它把口型
**绑死在了音频上**：没有音频就没有口型，合成兜底（SyntheticDrive）会失效。
而且 TTS 换引擎就要重调。文本驱动的 viseme 虽然精度低一档，
但两条链路（真音频 / 合成）都能用，且换 TTS 引擎零成本。
等以后要精度，可以在 ``VisemeTrack`` 上加一个 aligner 钩子，协议不变。
**这个钩子已实现**：见文末 ``align_with_word_timestamps()``——上层拿到 TTS
音频后用 faster-whisper 的 word timestamps 把「字数分摊」的边界拉齐到真实
词边界；不给就退回现有字数分摊，合成兜底链路完全不受影响。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from libs.lipsync import VISEME_KEYS

# 静音也用"权重全 0"表示，不引入第六个 key —— 前端拿到全 0 就知道闭嘴。
ZERO_VISEME: Mapping[str, float] = {k: 0.0 for k in VISEME_KEYS}


def _zero() -> dict[str, float]:
    return {k: 0.0 for k in VISEME_KEYS}


# ---------------------------------------------------------------- 音素 → viseme
# VRM 五预设的形状约定（注释写给做前端的人，映射错了嘴会很怪）：
#   aa  张最大、口型偏圆            "啊"
#   ih  横向咧开、露齿              "一/诶"
#   ou  圆唇嘟嘴、开口小            "乌/喔"
#   ee  咧嘴、中等开口              "诶（微笑状）"
#   oh  圆唇、中等开口              "哦"
#
# 每组给 (aa, ih, ou, ee, oh)。同一音素可以给多个非零权重——
# 真实发音多数是混合形，纯单权重会显得很机械。
_FINAL_GROUPS: dict[str, tuple[float, float, float, float, float]] = {
    # 含 a：大开口
    "a":  (1.0, 0.0, 0.0, 0.0, 0.0),
    "ai": (0.9, 0.1, 0.0, 0.0, 0.0),
    "an": (0.85, 0.15, 0.0, 0.0, 0.0),
    "ang": (0.9, 0.0, 0.0, 0.0, 0.1),
    "ao": (0.7, 0.0, 0.3, 0.0, 0.2),
    "ia": (1.0, 0.0, 0.0, 0.0, 0.0),
    "ua": (1.0, 0.0, 0.0, 0.0, 0.0),
    "uai": (0.85, 0.15, 0.0, 0.0, 0.0),
    "uan": (0.8, 0.2, 0.0, 0.0, 0.0),
    "uang": (0.85, 0.0, 0.0, 0.0, 0.15),
    "ian": (0.75, 0.25, 0.0, 0.0, 0.0),
    "iang": (0.9, 0.0, 0.0, 0.0, 0.1),
    "ai0": (0.9, 0.1, 0.0, 0.0, 0.0),
    # 含 i/ie：横向咧开露齿
    "i": (0.0, 0.95, 0.0, 0.3, 0.0),
    "ie": (0.0, 0.9, 0.0, 0.25, 0.0),
    "iu": (0.1, 0.6, 0.2, 0.0, 0.3),
    "in": (0.0, 0.9, 0.0, 0.25, 0.0),
    "ing": (0.0, 0.85, 0.0, 0.25, 0.0),
    "ei": (0.0, 0.75, 0.0, 0.45, 0.0),
    "ui": (0.1, 0.6, 0.2, 0.0, 0.3),
    "ue": (0.0, 0.9, 0.0, 0.25, 0.0),
    "ve": (0.0, 0.9, 0.0, 0.25, 0.0),
    "vn": (0.0, 0.9, 0.0, 0.25, 0.0),
    "v": (0.0, 0.9, 0.0, 0.25, 0.0),
    "un": (0.0, 0.55, 0.25, 0.0, 0.35),
    # 含 o/u：圆唇
    "o": (0.0, 0.0, 0.95, 0.0, 0.35),
    "uo": (0.0, 0.0, 0.9, 0.0, 0.4),
    "ou": (0.0, 0.0, 0.85, 0.0, 0.45),
    "u": (0.0, 0.0, 0.55, 0.0, 0.85),
    "ong": (0.0, 0.0, 0.45, 0.0, 0.9),
    "ueng": (0.0, 0.0, 0.45, 0.0, 0.9),
    "uon": (0.0, 0.0, 0.6, 0.0, 0.75),
    "uei": (0.1, 0.6, 0.2, 0.0, 0.3),
    "iou": (0.1, 0.6, 0.2, 0.0, 0.3),
    "uen": (0.0, 0.0, 0.5, 0.0, 0.8),
    "iong": (0.0, 0.0, 0.5, 0.0, 0.85),
    # 含 e：咧嘴中等
    "e": (0.15, 0.0, 0.0, 0.9, 0.0),
    "en": (0.15, 0.0, 0.0, 0.9, 0.0),
    "eng": (0.2, 0.0, 0.0, 0.85, 0.0),
    "er": (0.2, 0.0, 0.0, 0.85, 0.0),
    "ai~": (0.9, 0.1, 0.0, 0.0, 0.0),
}

# 英文：字母组合 → viseme。粗规则，但比"全都张成 aa"强得多。
_EN_GROUPS: dict[str, tuple[float, float, float, float, float]] = {
    "ee": (0.0, 0.9, 0.0, 0.3, 0.0),
    "ea": (0.0, 0.85, 0.0, 0.3, 0.0),
    "ie": (0.0, 0.85, 0.0, 0.3, 0.0),
    "y": (0.0, 0.9, 0.0, 0.25, 0.0),
    "i": (0.0, 0.9, 0.0, 0.3, 0.0),
    "a": (1.0, 0.0, 0.0, 0.0, 0.0),
    "ah": (1.0, 0.0, 0.0, 0.0, 0.0),
    "ar": (0.85, 0.0, 0.0, 0.0, 0.2),
    "al": (0.85, 0.0, 0.0, 0.0, 0.2),
    "oo": (0.0, 0.0, 0.5, 0.0, 0.9),
    "o": (0.0, 0.0, 0.9, 0.0, 0.4),
    "oh": (0.0, 0.0, 0.75, 0.0, 0.55),
    "ou": (0.0, 0.0, 0.85, 0.0, 0.45),
    "ow": (0.0, 0.0, 0.8, 0.0, 0.5),
    "u": (0.0, 0.0, 0.55, 0.0, 0.85),
    "w": (0.0, 0.0, 0.55, 0.0, 0.85),
    "r": (0.2, 0.0, 0.0, 0.85, 0.0),
    "er": (0.2, 0.0, 0.0, 0.85, 0.0),
    "e": (0.15, 0.0, 0.0, 0.9, 0.0),
    "m": (0.0, 0.0, 0.0, 0.0, 0.0),      # 双唇闭合 —— 闭嘴是对的
    "b": (0.0, 0.0, 0.0, 0.0, 0.0),
    "p": (0.0, 0.0, 0.0, 0.0, 0.0),
    "f": (0.0, 0.6, 0.0, 0.5, 0.0),      # 上齿咬下唇：横向微张
    "v": (0.0, 0.6, 0.0, 0.5, 0.0),
    "th": (0.0, 0.5, 0.0, 0.4, 0.0),
    "s": (0.0, 0.7, 0.0, 0.2, 0.0),
    "z": (0.0, 0.7, 0.0, 0.2, 0.0),
    "sh": (0.0, 0.5, 0.0, 0.2, 0.2),
    "l": (0.15, 0.0, 0.0, 0.85, 0.0),
    "n": (0.15, 0.0, 0.0, 0.85, 0.0),
    "d": (0.15, 0.0, 0.0, 0.85, 0.0),
    "t": (0.15, 0.0, 0.0, 0.85, 0.0),
    "g": (0.15, 0.0, 0.0, 0.85, 0.0),
    "k": (0.15, 0.0, 0.0, 0.85, 0.0),
    "h": (0.5, 0.0, 0.0, 0.3, 0.0),
    "j": (0.0, 0.8, 0.0, 0.25, 0.0),
    "ch": (0.0, 0.5, 0.0, 0.2, 0.2),
    "zh": (0.0, 0.5, 0.0, 0.2, 0.2),
    "ng": (0.0, 0.0, 0.45, 0.0, 0.9),
}

# 声母到 viseme 的补充（中文）。pypinyin 给的是完整音节，这里拆声母+韵母
# 后分别查表；声母主要影响"起口"那一小段。
_INITIAL_GROUPS: dict[str, tuple[float, float, float, float, float]] = {
    "b": (0.0, 0.0, 0.0, 0.0, 0.0),
    "p": (0.0, 0.0, 0.0, 0.0, 0.0),
    "m": (0.0, 0.0, 0.0, 0.0, 0.0),
    "f": (0.0, 0.6, 0.0, 0.5, 0.0),
    "d": (0.15, 0.0, 0.0, 0.85, 0.0),
    "t": (0.15, 0.0, 0.0, 0.85, 0.0),
    "n": (0.15, 0.0, 0.0, 0.85, 0.0),
    "l": (0.15, 0.0, 0.0, 0.85, 0.0),
    "g": (0.15, 0.0, 0.0, 0.85, 0.0),
    "k": (0.15, 0.0, 0.0, 0.85, 0.0),
    "h": (0.5, 0.0, 0.0, 0.3, 0.0),
    "j": (0.0, 0.8, 0.0, 0.25, 0.0),
    "q": (0.0, 0.8, 0.0, 0.25, 0.0),
    "x": (0.0, 0.8, 0.0, 0.25, 0.0),
    "zh": (0.0, 0.5, 0.0, 0.2, 0.2),
    "ch": (0.0, 0.5, 0.0, 0.2, 0.2),
    "sh": (0.0, 0.5, 0.0, 0.2, 0.2),
    "r": (0.2, 0.0, 0.0, 0.85, 0.0),
    "z": (0.0, 0.7, 0.0, 0.2, 0.0),
    "c": (0.0, 0.7, 0.0, 0.2, 0.0),
    "s": (0.0, 0.7, 0.0, 0.2, 0.0),
    "y": (0.0, 0.9, 0.0, 0.25, 0.0),
    "w": (0.0, 0.0, 0.55, 0.0, 0.85),
}

# pypinyin 声母表（含 zh/ch/sh 两字符优先）
_ZH_INITIALS = ("zh", "ch", "sh", "b", "p", "m", "f", "d", "t", "n", "l", "g",
                "k", "h", "j", "q", "x", "r", "z", "c", "s", "y", "w")

_PUNCT_CHARS = set("，。！？；：、,.!?;:…—~·「」『』（）()【】[]《》<>\"'` \n\t\r-–—/|")

# 认不出音节时的兜底口型：自然张口（"啊" 的形状）。
# 宁可口型不准，也不能闭着嘴念稿——见 _viseme_of_zh 里的注释。
_FALLBACK_OPEN = (0.7, 0.0, 0.0, 0.15, 0.0)


def _strip_tone(syllable: str) -> str:
    """去掉 pypinyin 的声调数字（hao3 → hao）。"""
    return syllable.rstrip("0123456789").replace("ü", "v").replace("ê", "e")


def _split_initial(syllable: str) -> tuple[str, str]:
    """拆声母 / 韵母。零声母（a/o/e）声母返回 ''。"""
    s = syllable
    for ini in _ZH_INITIALS:
        if s.startswith(ini) and len(s) > len(ini):
            return ini, s[len(ini):]
    return "", s


def _viseme_of_zh(syllable: str) -> dict[str, float]:
    """一个拼音音节 → viseme 权重。

    声母占 1/4、韵母占 3/4（真实发音里韵母才是主要口型）。
    **不做 max 归一化**：归一化会把"双唇闭合声母"的信息抹掉——
    "ba" 归一化后 aa 变 1.0，看上去和 "啊" 一样全张，
    而真实起口是闭住嘴唇再弹开。保留 0.75 这个幅度差才有那一下"闭-开"。
    """
    s = _strip_tone(syllable or "")
    if not s:
        return _zero()
    ini, fin = _split_initial(s)
    out = _zero()
    # 有鼻音/舌根声母时韵母只占 3/4；零声母音节（a/o/e/ai…）没有起口，
    # 韵母拿满权重——否则"啊"会被打七五折，听起来像没张满。
    fin_w = 0.75 if ini else 1.0
    ini_w = 0.25 if ini else 0.0
    if fin:
        w = _FINAL_GROUPS.get(fin) or _FINAL_GROUPS.get(fin[:2]) or _FINAL_GROUPS.get(fin[:1])
        if w:
            for i, k in enumerate(VISEME_KEYS):
                out[k] = w[i] * fin_w
    if ini:
        w = _INITIAL_GROUPS.get(ini)
        if w:
            for i, k in enumerate(VISEME_KEYS):
                out[k] += w[i] * ini_w
    # 查不到就**不能返回全 0**。pypinyin 没装时 _zh_syllables 会退回原始汉字，
    # 而"你"不是拼音，上面两次查表全落空——结果是整句话嘴一动不动，
    # 而且**不报错**：日志里干干净净，只有画面上一个面瘫的娃娃。
    # 认不出来的音节一律给个自然张口（a），宁可口型不准，也不能闭着嘴念稿。
    if not any(out.values()):
        for i, k in enumerate(VISEME_KEYS):
            out[k] = _FALLBACK_OPEN[i]
    return {k: round(min(1.0, max(0.0, v)), 4) for k, v in out.items()}


def _viseme_of_en_cluster(cluster: str) -> dict[str, float]:
    """英文字母组合 → viseme。优先匹配最长的 key。"""
    s = (cluster or "").lower()
    if not s:
        return _zero()
    for n in (3, 2, 1):
        if s[:n] in _EN_GROUPS:
            w = _EN_GROUPS[s[:n]]
            out = _zero()
            for i, k in enumerate(VISEME_KEYS):
                out[k] = float(w[i])
            return out
    # 没命中（数字/符号/生僻字母）→ 中性微张，别归零也别乱张
    return {k: (0.2 if k == "ee" else 0.0) for k in VISEME_KEYS}


# ---------------------------------------------------------------- 音素序列
@dataclass(frozen=True)
class Viseme:
    """一个时间片上的口型。``is_silence`` 让前端/后端都能区分"闭嘴"和"无数据"。"""

    t_start_ms: int
    t_end_ms: int
    weights: Mapping[str, float] = field(default_factory=_zero)
    is_silence: bool = False

    def at(self, t_ms: int) -> float:
        """t 是否落在本片内（含端点）。"""
        return self.t_start_ms <= t_ms < self.t_end_ms


def _segments(text: str) -> list[tuple[str, bool]]:
    """把文本切成 (片段, 是否标点)。标点单独成段，后面用来插静音。"""
    out: list[tuple[str, bool]] = []
    buf = ""
    for ch in text or "":
        if ch in _PUNCT_CHARS:
            if buf:
                out.append((buf, False))
                buf = ""
            out.append((ch, True))
        else:
            buf += ch
    if buf:
        out.append((buf, False))
    return out


def _zh_syllables(chunk: str) -> list[str]:
    """中文块 → 拼音音节列表。pypinyin 不在则按字粗分。"""
    try:
        from pypinyin import lazy_pinyin, Style
        return [p for p in lazy_pinyin(chunk, style=Style.NORMAL) if p]
    except Exception:                                      # noqa: BLE001
        return list(chunk)


def build_viseme_track(text: str, total_ms: int, *,
                       zh_ratio: float = 0.0) -> list[Viseme]:
    """文本 → 带时间戳的 viseme 序列。

    ``total_ms`` 这段文本预计说多久。按"每字符/每音节等权"分摊，
    标点占一小段时间并置为静音。

    ``zh_ratio`` 0=全按英文、1=全按中文。留这个参数是为了让
    **测试能确定性跑两条语言路径**而不必改环境变量。
    """
    text = text or ""
    if total_ms <= 0 or not text.strip():
        return []

    segs = _segments(text)
    if not segs:
        return []

    # 每个非标点段的"权重"：中文按音节数，英文按字符数。
    # 标点给固定的小权重（停顿），保证句子有呼吸感。
    weights: list[float] = []
    for chunk, is_punct in segs:
        if is_punct:
            weights.append(1.5)               # 标点 ≈ 1.5 个音节的停顿
        elif zh_ratio >= 0.5:
            weights.append(max(1, len(_zh_syllables(chunk))))
        else:
            weights.append(max(1, len(chunk)))
    total_w = sum(weights) or 1.0

    track: list[Viseme] = []
    seg_start = 0
    for (chunk, is_punct), w in zip(segs, weights):
        seg_end = seg_start + max(1, int(round(total_ms * w / total_w)))
        seg_end = min(seg_end, int(total_ms))          # 绝不越界

        if is_punct:
            track.append(Viseme(seg_start, seg_end, _zero(), is_silence=True))
            seg_start = seg_end
            continue

        units: list[str] = (_zh_syllables(chunk) if zh_ratio >= 0.5
                            else _en_clusters(chunk))
        if not units:
            track.append(Viseme(seg_start, seg_end, _zero(), is_silence=True))
            seg_start = seg_end
            continue

        # 均匀切分，**余数补给前面的片**，并把最后一片的末尾对齐到段尾。
        # 这里必须用整数分配 + 末片兜底：早先写法 `per = dur // len(units)`
        # 在 dur < len(units) 时 per 退成 1，片会一路越界到 total_ms 之外，
        # 前端按 total_ms 对轴时尾帧就丢了。
        n = len(units)
        span = seg_end - seg_start
        base = span // n
        rem = span - base * n
        t = seg_start
        for i, u in enumerate(units):
            d = base + (1 if i < rem else 0)
            t2 = seg_end if i == n - 1 else min(seg_end, t + d)
            w_ = (_viseme_of_zh(u) if zh_ratio >= 0.5 else _viseme_of_en_cluster(u))
            track.append(Viseme(t, t2, w_))
            t = t2
        seg_start = seg_end

    # 末片末尾硬对齐到 total_ms——累积舍入可能差几毫秒，
    # 而"总时长必须精确"是前端对轴的前提。
    if track:
        last = track[-1]
        track[-1] = Viseme(last.t_start_ms, int(total_ms), last.weights, last.is_silence)
    return track


_EN_VOWELS = set("aeiouy")


def _en_clusters(chunk: str) -> list[str]:
    """英文块切成 2–3 字母的音素组。规则：元音起头的一组吃到一个辅音为止。"""
    s = re.sub(r"[^A-Za-z]", "", chunk or "").lower()
    if not s:
        return []
    out: list[str] = []
    i = 0
    while i < len(s):
        j = i
        # 吃掉元音
        while j < len(s) and s[j] in _EN_VOWELS:
            j += 1
        # 后面最多跟一个辅音（形成 CV 结构，避免一组太长嘴不动）
        if j < len(s) and j - i < 3:
            j += 1
        out.append(s[i:j])
        i = j
    return out


# ---------------------------------------------------------------- 播放器
class VisemeAnimator:
    """按时间播放 viseme 序列，带交叉淡变。

    直接按"当前落在哪个片"取值会在片边界跳变——嘴角啪地跳一下非常出戏。
    这里在相邻片之间做 ``crossfade_ms`` 的线性插值。
    """

    def __init__(self, *, crossfade_ms: int = 30) -> None:
        if crossfade_ms < 0:
            raise ValueError("crossfade_ms 不能为负")
        self.crossfade_ms = int(crossfade_ms)
        self.track: list[Viseme] = []
        self._t0_ms: int | None = None

    def start(self, text: str, ts_ms: int, duration_ms: int, *,
              zh_ratio: float = 0.0) -> int:
        """装载一段文本的 viseme。返回实际时长（毫秒）。"""
        self._t0_ms = int(ts_ms)
        self.track = build_viseme_track(text, duration_ms, zh_ratio=zh_ratio)
        return int(duration_ms)

    def stop(self) -> None:
        self.track = []
        self._t0_ms = None

    @property
    def active(self) -> bool:
        return bool(self.track) and self._t0_ms is not None

    def weights(self, t_ms: int) -> dict[str, float]:
        """t 时刻的 viseme 权重（五元组）。无数据时全 0。"""
        if not self.track or self._t0_ms is None:
            return _zero()
        rel = int(t_ms) - self._t0_ms
        if rel < 0:
            return _zero()
        # 找到当前片
        idx = -1
        for i, v in enumerate(self.track):
            if v.at(rel):
                idx = i
                break
        if idx < 0:
            # 超出末尾：句尾留一个短闭口，别突然硬切
            if rel >= self.track[-1].t_end_ms and rel < self.track[-1].t_end_ms + 200:
                return _zero()
            self.stop()
            return _zero()

        cur = self.track[idx]
        # 后一个片的淡入（只在 crossfade 窗口内）
        if self.crossfade_ms > 0 and idx + 1 < len(self.track):
            nxt = self.track[idx + 1]
            window = self.crossfade_ms
            if nxt.t_end_ms - nxt.t_start_ms > window and cur.t_end_ms - rel <= window:
                k = (cur.t_end_ms - rel) / max(1, window)
                return _mix(cur.weights, nxt.weights, 1.0 - k)
        return dict(cur.weights)


def _mix(a: Mapping[str, float], b: Mapping[str, float], k: float) -> dict[str, float]:
    """两个 viseme 按 k 插值（k=0 → a，k=1 → b）。"""
    k = max(0.0, min(1.0, k))
    return {key: round(float(a.get(key, 0.0)) * (1 - k) + float(b.get(key, 0.0)) * k, 4)
            for key in VISEME_KEYS}


def viseme_fn_factory(anim: "VisemeAnimator | None" = None, *,
                      crossfade_ms: int = 30):
    """造一个能塞进 ``DriveTracker.viseme_fn`` 的闭包（双参数签名）。

    返回 ``(fn, anim)``：fn 给 DriveTracker 用，anim 给上层
    （api / dialogue）用来 ``start()`` 装载新句子。

    用法::

        anim = VisemeAnimator()
        fn = lambda text, ts: anim.weights(ts)
        tracker = DriveTracker(viseme_fn=fn)
    """
    if anim is None:
        anim = VisemeAnimator(crossfade_ms=crossfade_ms)

    def _fn(text: str, ts_ms: int) -> dict[str, float]:
        return anim.weights(int(ts_ms))

    return _fn, anim


# ---------------------------------------------------------------- forced alignment
def align_with_word_timestamps(
    track: Sequence[Viseme],
    words: Sequence[tuple[str, int, int]],
    total_ms: int,
) -> list[Viseme]:
    """用 Whisper 的 word timestamps 把「字数分摊」的边界拉齐到真实词边界。

    这是 docstring 里说的那个 aligner 钩子。``build_viseme_track`` 按字符数
    均分时长，是**估算**；而 TTS 合成出音频后，faster-whisper 能给出每个词
    的真实 ``(start, end)``。本函数把每个**非静音**片的边界吸附到对应词的
    真实边界上，片数、顺序、权重、``is_silence`` 全部不变——只动时间轴。

    参数
    ----
    track
        ``build_viseme_track`` 的产物（相对时间轴，0 起）。
    words
        ``[(word, start_ms, end_ms), ...]``，按时间升序。来自
        faster-whisper ``transcribe(..., word_timestamps=True)`` 的
        ``segments[*].words``。允许为空——空则原样返回。
    total_ms
        整段总时长（毫秒），末片末尾仍硬对齐到它。

    设计约束（为什么不能更激进）
    --------------------------
    - **词数 ≠ 片数**。中文一个字一个片，而 whisper 把「你好」当一个词；
      英文一簇辅音一个片，whisper 把「hello」当一个词。所以**不做一一对应**，
      只把「第 i 个词的时间段」按片在字数上的落点插值进去——本质是
      「用真实词边界做分段线性重映射」，而不是逐片替换。
    - **单调不回退**：若某词时间戳比前一个还早（whisper 偶发），夹住不小于
      前一片末尾，保证时间轴严格递增、不出现负时长片。
    - **任何异常都不炸主链路**：调用方应把它当可选增强——传进来的 words
      不可靠时直接别调。本函数本身纯函数、零依赖、不碰 whisper。
    """
    track = list(track or [])
    if not track:
        return []
    if not words:
        return list(track)

    # 把词时间轴归一化成递增的控制点序列 [(word_end_char_ratio, end_ms)]
    # char_ratio：该词结束时覆盖了全文的多少（按词文字数累计）。
    words = [(w, int(s), int(e)) for w, s, e in words if int(e) > int(s)]
    if not words:
        return list(track)

    total_chars = sum(max(1, len(w.strip())) for w, _, _ in words) or 1
    ctrl: list[tuple[float, int]] = []          # (累计字数比, 该词结束时刻)
    acc = 0
    for w, s, e in words:
        acc += max(1, len(w.strip()))
        ctrl.append((acc / total_chars, e))
    # 起点补 (0, 第一个词的开始)，终点补 (1, total_ms)，便于两端插值。
    first_start = words[0][1]
    ctrl = [(0.0, max(0, first_start))] + ctrl + [(1.0, int(total_ms))]

    def _charpos_to_ms(ratio: float) -> int:
        """字数比 → 真实时刻（在控制点间线性插值，单调夹住）。"""
        ratio = max(0.0, min(1.0, ratio))
        for (r0, t0), (r1, t1) in zip(ctrl, ctrl[1:]):
            if r0 <= ratio <= r1:
                if r1 <= r0:
                    return int(t1)
                k = (ratio - r0) / (r1 - r0)
                return int(round(t0 + k * (t1 - t0)))
        return int(ctrl[-1][1])

    # 用「片边界在原估算轴上的位置占总长的比」当作字数比，映射到真实时刻。
    # 即假设字数在原轴上均匀分布（build_viseme_track 本来就是均分的），
    # 把这个均匀轴弯折到真实词边界上。
    span = max(1, int(total_ms))
    out: list[Viseme] = []
    prev_end = 0
    for i, v in enumerate(track):
        r_start = v.t_start_ms / span
        r_end = v.t_end_ms / span
        ns = _charpos_to_ms(r_start)
        ne = _charpos_to_ms(r_end)
        # 单调夹住：不早于前一片末尾，不晚于 total_ms。
        ns = max(prev_end, ns)
        ne = max(ns, min(int(total_ms), ne))
        out.append(Viseme(ns, ne, v.weights, v.is_silence))
        prev_end = ne
    # 末片末尾硬对齐 total_ms，与 build_viseme_track 的不变式一致。
    if out:
        last = out[-1]
        out[-1] = Viseme(last.t_start_ms, int(total_ms), last.weights, last.is_silence)
    return out
