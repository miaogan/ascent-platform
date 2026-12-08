"""语音时间轴：按"播放时刻"采样音频，而不是按"到达顺序"消费。

为什么需要它
------------
口型驱动有两条天然矛盾：
    * 音频必须**立刻**送去声卡（否则延迟累积、越听越滞后）
    * 嘴必须跟着**正在听到的那一帧**动（否则音画错位）

如果像原先那样"拿到块就驱动"，嘴就永远落后于声音，落后的量等于
队列积压量——TTS 一个长句攒下 2 秒音频时，嘴就慢 2 秒。

正确做法是把这两件事解耦：
    音频块 → 写入时间轴（带 pts）
    每渲染一帧 → 用"现在听到哪儿"去时间轴**采样**那一小段
未来的音频（还没说到）采样结果是静音，嘴自然闭合。

坐标约定
--------
* `play_pts_ns`：这一帧要播放的时刻，来自 sync 的主时钟（不是墙钟）
* 所有 pts 都是 int64 纳秒，单调递增
* 采样窗口 = 1/fps 秒；比窗口短的尾部用静音补齐
"""
from __future__ import annotations

import numpy as np

from libs.packets import AudioPacket


class SpeechTimeline:
    """可寻址的音频缓冲。内存上限定长，靠"已过去就淘汰"来复用空间。"""

    def __init__(
        self,
        sample_rate: int,
        max_seconds: float = 12.0,
        lead_s: float = 0.06,
    ) -> None:
        self.sr = sample_rate
        # 最多缓存 12 秒：够 TTS 一句长话，又不至于吃内存（48k × 12s × 4B ≈ 2.3MB）
        self.cap = int(max_seconds * sample_rate)
        self.buf = np.zeros(self.cap, dtype="float32")
        self.lead_ns = int(lead_s * 1e9)

        # 已写入区间的绝对起点（由第一块决定）与已写长度
        self.origin_ns: int | None = None
        self.n_written = 0          # 相对 origin 已写入的采样数
        self._dropped_blocks = 0

    # ------------------------------------------------------------------ 写入
    def push(self, pkt: AudioPacket) -> None:
        """写入一块音频。乱序或过旧的块直接丢弃（宁缺毋错）。"""
        data = pkt.samples
        if data is None:
            return
        data = np.asarray(data, dtype="float32").reshape(-1)
        if data.size == 0:
            return

        if self.origin_ns is None:
            self.origin_ns = pkt.pts_ns

        start = int(round((pkt.pts_ns - self.origin_ns) * self.sr / 1e9))
        if start < 0:
            # 早于 origin：裁掉前面那段已经错过的音频，再写回起点
            skip = -start
            if skip >= data.size:
                return                    # 整块都过期，直接丢
            data = data[skip:]
            start = 0
        if start >= self.cap:
            # 超出容量：整体平移（只发生在长时间断流后）
            self._reset_to(pkt.pts_ns)
            start = 0

        end = start + data.size
        if end > self.cap:
            data = data[: self.cap - start]
            end = self.cap
        self.buf[start:end] = data
        self.n_written = max(self.n_written, end)

    def _reset_to(self, pts_ns: int) -> None:
        self.origin_ns = pts_ns
        self.n_written = 0
        self.buf.fill(0.0)

    # ------------------------------------------------------------------ 采样
    def sample(self, play_pts_ns: int, n_samples: int) -> tuple[np.ndarray, float]:
        """返回 (音频窗口, 覆盖率 0–1)。

        覆盖率 = 窗口内实际有音频的比例。调用方可用它判断"是否在说话"：
        覆盖率为 0 时嘴应闭合，不必跑模型（省显存、省时间）。
        """
        out = np.zeros(n_samples, dtype="float32")
        if self.origin_ns is None:
            return out, 0.0

        # 提前 lead 一点开始采样：人耳对"嘴比声早"更宽容，反之显得呆
        target_ns = play_pts_ns - self.lead_ns
        s0 = int(round((target_ns - self.origin_ns) * self.sr / 1e9))
        s1 = s0 + n_samples

        lo, hi = max(0, s0), min(self.n_written, s1)
        if hi <= lo:
            return out, 0.0            # 还没说到 / 已经过去

        dst0 = lo - s0
        out[dst0:dst0 + (hi - lo)] = self.buf[lo:hi]
        return out, (hi - lo) / max(1, n_samples)

    # ------------------------------------------------------------------ 维护
    def trim_before(self, play_pts_ns: int) -> None:
        """淘汰已播过的数据，把空间让给后面的音频。

        实现成"整体左移"而不是环形索引，是因为这里每帧只移动一次、
        且只移动未播放部分（通常 < 2 秒），纳秒级开销，换来代码可读。
        """
        if self.origin_ns is None or self.n_written == 0:
            return
        cut = int(round((play_pts_ns - self.lead_ns - self.origin_ns) * self.sr / 1e9))
        # 留 0.5 秒历史，避免采样窗口跨过裁剪边界时出现空洞
        cut -= int(0.5 * self.sr)
        if cut <= 0:
            return
        cut = min(cut, self.n_written)
        keep = self.n_written - cut
        if keep > 0:
            self.buf[:keep] = self.buf[cut:self.n_written]
        self.buf[keep:self.n_written] = 0.0
        self.origin_ns += int(cut * 1e9 / self.sr)
        self.n_written = max(0, keep)

    # ------------------------------------------------------------------ 状态
    @property
    def buffered_s(self) -> float:
        return self.n_written / self.sr

    @property
    def has_audio(self) -> bool:
        return self.n_written > 0
