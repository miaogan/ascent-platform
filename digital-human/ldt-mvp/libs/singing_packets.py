"""唱歌相关的数据包定义——歌词、旋律 F0 曲线、分段。

与 packets.py 分离是因为唱歌场景的元数据（时间戳对齐、音高、气口）
远多于普通音频块，但数据包必须是纯逻辑依赖（无 torch/cv2），方便
在任意进程（包括控制面 Go 侧）里做解析与日志。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class LyricLine:
    """一行歌词 + 起止时间（秒，float）。

    可选字段可用于逐字对齐（多了 char_spans：[(char, start_s, end_s)]），
    没有就是"行级对齐"，由歌词强制对齐器（Whisper / MFA / 手动）填充。
    """

    text: str
    start_s: float = 0.0
    end_s: float = 0.0
    char_spans: list[tuple[str, float, float]] = field(default_factory=list)
    # DUET 标注：这一段是"人唱"(USER) / "分身唱"(AVATAR) / "合"(BOTH)
    voice: str = "avatar"


@dataclass
class MelodySegment:
    """一段旋律。f0 可以是 MIDI note 名（'C4'）、semitone int（60=C4=A4）、
    或连续 F0 曲线 Hz。引擎按自己的 schema 消费——这里只做"原样传递 + 校验"。
    """

    start_s: float = 0.0
    end_s: float = 0.0
    # f0_mode: "notes" | "semitone" | "curve_hz"
    f0_mode: str = "curve_hz"
    f0: Any = None  # list[float] | list[int] | str
    tempo_bpm: float = 120.0


@dataclass
class SongTrack:
    """一首完整歌曲的描述：歌词 + 旋律 + 可选伴奏（参考音频）。

    这是 SingingService 的输入契约。引擎（SVC/SVS）在 setup() 阶段加载，
    在 step() 里按当前播放进度取对应段合成。
    """

    title: str
    lyrics: list[LyricLine] = field(default_factory=list)
    melody: list[MelodySegment] = field(default_factory=list)
    # 伴奏参考音（用于对齐节奏 / SVS 音高引导）。纯数据，不进队列。
    accompaniment_path: str = ""
    # SVC 场景：参考人声干声（原始音高，需要引擎内部做 pitch shift）
    source_dry_path: str = ""
    # 全歌时长（秒）——由对齐器填充，不是输入必须
    duration_s: float = 0.0

    def total_lyric_chars(self) -> int:
        return sum(len(l.text) for l in self.lyrics)

    @classmethod
    def from_dict(cls, data: dict) -> "SongTrack":
        """从控制面传来的 dict 还原 SongTrack（跨进程委托用）。

        控制面命令走 JSON，SongTrack 的 dataclass 子对象（LyricLine / MelodySegment）
        必须先由 dict 还原。已经是子对象时原样使用，便于单测直接构造。
        """
        lyrics: list[LyricLine] = []
        for item in data.get("lyrics") or []:
            if isinstance(item, LyricLine):
                lyrics.append(item)
                continue
            lyrics.append(LyricLine(
                text=str(item.get("text", "")),
                start_s=float(item.get("start_s", 0.0)),
                end_s=float(item.get("end_s", 0.0)),
                char_spans=[tuple(x) for x in (item.get("char_spans") or [])],
                voice=str(item.get("voice", "avatar")),
            ))
        melody: list[MelodySegment] = []
        for item in data.get("melody") or []:
            if isinstance(item, MelodySegment):
                melody.append(item)
                continue
            melody.append(MelodySegment(
                start_s=float(item.get("start_s", 0.0)),
                end_s=float(item.get("end_s", 0.0)),
                f0_mode=str(item.get("f0_mode", "curve_hz")),
                f0=item.get("f0"),
                tempo_bpm=float(item.get("tempo_bpm", 120.0)),
            ))
        return cls(
            title=str(data.get("title", "")),
            lyrics=lyrics,
            melody=melody,
            accompaniment_path=str(data.get("accompaniment_path", "")),
            source_dry_path=str(data.get("source_dry_path", "")),
            duration_s=float(data.get("duration_s", 0.0)),
        )

    def validate(self) -> list[str]:
        """基本校验；返回问题列表（空 = OK）。不抛异常。"""
        problems: list[str] = []
        if not self.lyrics:
            problems.append("lyrics 为空")
        if not self.melody:
            problems.append("melody 为空")
        last_end = 0.0
        for i, seg in enumerate(self.lyrics):
            if seg.start_s >= seg.end_s:
                problems.append(f"lyric[{i}] start_s >= end_s")
            if seg.start_s < last_end - 0.5:
                problems.append(f"lyric[{i}] 与上一段重叠（gap < -0.5s）")
            last_end = seg.end_s
        return problems
