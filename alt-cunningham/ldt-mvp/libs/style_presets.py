"""曲风预设：ACE-Step「重新编曲/改曲风」用的可读配置。

只装「人对曲风的描述 → caption + 强度」这一层，不依赖任何模型：
脚本/服务拿到 preset 后传给 ACE-Step 的 cover 任务（``task_type=cover``）。
真正生成伴奏的是 ACE-Step 服务（默认 http://127.0.0.1:8001），本模块不联网。

约定：
    caption   给 ACE-Step 的英文风格描述（模型对英文 caption 更稳）；
    strength  ``audio_cover_strength``：越高越保留原结构，越低越自由；
    accomp_gain  混音时伴奏增益（风格不同，伴奏存在感不同）。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class StylePreset:
    key: str
    label: str          # 中文显示名
    desc: str           # 一句话说明
    caption: str        # 传给 ACE-Step 的风格描述
    strength: float = 0.55
    accomp_gain: float = 0.95


PRESETS: dict[str, StylePreset] = {
    p.key: p
    for p in [
        StylePreset(
            "acoustic", "原声抒情",
            "木吉他 + 钢琴 + 弦乐，贴近人声",
            "acoustic ballad, warm fingerpicked acoustic guitar, soft piano, "
            "subtle strings, intimate and natural, mid tempo",
            0.55, 0.92),
        StylePreset(
            "rock", "摇滚",
            "失真吉他 + 实鼓 + 推进感",
            "energetic rock, distorted electric guitars, driving live drums, "
            "powerful bass, anthemic and dynamic",
            0.50, 0.98),
        StylePreset(
            "electronic", "电子流行",
            "合成器 + 电子鼓 + 低频推进",
            "modern electronic pop, punchy synth bass, arpeggiated synths, "
            "tight electronic drums, energetic",
            0.50, 0.95),
        StylePreset(
            "lofi", "Lo-Fi",
            "低保真、松弛、磁带质感",
            "lo-fi hip hop, mellow electric piano, vinyl crackle, soft boom bap "
            "drums, relaxed and warm, slower feel",
            0.55, 0.88),
        StylePreset(
            "orchestral", "管弦 cinematic",
            "弦乐 + 铜管 + 史诗打击",
            "cinematic orchestral, sweeping strings, french horns, epic "
            "percussion, emotional and wide",
            0.50, 1.00),
        StylePreset(
            "jazz", "爵士",
            "钢琴三重奏、刷鼓、行走贝斯",
            "jazz trio, upright bass, brushed drums, warm piano, swing feel, "
            "intimate club atmosphere",
            0.55, 0.90),
        StylePreset(
            "guofeng", "国风",
            "古筝/笛子/二胡 + 现代鼓组",
            "Chinese traditional pop, guzheng, dizi, erhu, modern pop drums, "
            "elegant and flowing",
            0.50, 0.93),
        StylePreset(
            "synthwave", "Synthwave",
            "复古模拟合成器、80s 门限鼓",
            "retro synthwave, analog synths, gated drums, neon 80s atmosphere, "
            "driving bassline",
            0.50, 0.96),
    ]
}


def get_preset(key: str) -> StylePreset:
    """按 key 取预设；未知 key 抛出带可选列表的 KeyError。"""
    try:
        return PRESETS[key.strip().lower()]
    except KeyError:
        raise KeyError(
            "未知曲风 %r，可选：%s" % (key, ", ".join(sorted(PRESETS)))
        ) from None


def list_presets() -> list[dict]:
    """给前端/API 的预设清单（可直接 JSON 序列化）。"""
    return [asdict(p) for p in PRESETS.values()]
