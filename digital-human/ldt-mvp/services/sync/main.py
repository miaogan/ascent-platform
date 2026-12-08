"""同步合成器：音频为主时钟，视频按 PTS 放行，支持双向漂移补偿。

模式差异
--------
MIRROR：音频来自 RVC，实时性最重要 → 音频永不丢，视频丢帧/拨时钟。
AVATAR：音频来自 TTS，是**已经完整的句子**，可以整体缓存后再播 →
        此时"拨时钟"实现为在 TTS 音频流前插入静音，对延迟无影响。

拨时钟的实现
------------
主时钟 = 最近送出音频块的 pts + 时长。
需要 DELAY_AUDIO 时，向 audio_ready 插入一段静音包，并把
`audio_clock_ns` 同步前移，使视频与新的音频位置重新对齐。
静音包本身必须带正确的 pts，否则下游虚拟声卡会报时序错乱。
"""
from __future__ import annotations

import numpy as np

from libs.mixer import Mixer, build_duet_mixer
from libs.mode import Mode
from libs.packets import AudioPacket, now_ns
from libs.sync_core import ClockAction, Decision, SyncCore
from services.base import BaseService


class SyncService(BaseService):
    name = "sync"

    def setup(self) -> None:
        s = self.cfg.sync
        self.core = SyncCore(
            drift_tolerance_ms=s.drift_tolerance_ms,
            skip_threshold_ms=s.skip_threshold_ms,
            max_video_ahead_ms=s.max_video_ahead_ms,
        )
        self.video_in = self.queues["swapped_frames"]
        self.audio_in = self.queues["converted_audio"]
        self.audio_out = self.queues["audio_ready"]
        self.video_out = self.queues["video_ready"]
        # DUET：第二路音频（分身唱）单独走 singing_audio，由本服务混音后再出口。
        # 注意：只有当 singing.out_queue=singing_audio 时这里才拿得到；默认
        # converted_audio 时两路会在同一队列里排队而非叠加（见 configs 注释）。
        self.singing_in = self.queues.get("singing_audio")
        self.mixer: Mixer = build_duet_mixer(
            avatar_gain_db=getattr(self.cfg.singing, "duet_mix_db", 0.0),
        )
        # 主时钟对外发布：AVATAR 的口型驱动按"现在听到哪儿"采样音频。
        # 容量 1，只保留最新值，读侧用 get_latest()。
        self.clock_q = self.queues.get("audio_clock")

        self.audio_clock_ns = 0
        self._pending_video = None
        self._audio_seq = 0
        self._shift_pending_ns = 0
        self._last_mode = None
        self._duet = False
        self._mixed_blocks = 0
        self._last_buffer_ms = s.audio_buffer_ms
        self.buffer_ns = 0
        self._sync_buffer_ms(s.audio_buffer_ms)
        self.log.info("sync ready: tol=%dms skip=%dms buffer=%dms duet_mix=%sdB",
                      s.drift_tolerance_ms, s.skip_threshold_ms, s.audio_buffer_ms,
                      getattr(self.cfg.singing, "duet_mix_db", 0.0))

    def _sync_buffer_ms(self, ms: int) -> None:
        """缓冲可在运行时调整（控制面 set_buffer），这里保持与共享状态一致。"""
        self.buffer_ns = int(ms * 1e6)

    # ------------------------------------------------------------------
    def step(self) -> None:
        mode = self.state.mode
        if mode is not self._last_mode:
            self.log.info("mode -> %s", mode.value)
            self._last_mode = mode
            # 切模式时清掉残帧，避免上一个模式的画面漏出去
            self._pending_video = None
            # DUET 才需要混音；其它模式走单路直通
            self._duet = mode is Mode.DUET and self.singing_in is not None

        # 缓冲被控制面改动时同步刷新（控制在 10–300ms 内，避免突发抖动）
        bm = getattr(self.state, "buffer_ms", self.cfg.sync.audio_buffer_ms)
        if bm != self._last_buffer_ms:
            self._last_buffer_ms = bm
            self._sync_buffer_ms(bm)

        self._drain_audio()
        self._drain_video()

    # -- 音频：永远是最高优先级 -----------------------------------------
    def _drain_audio(self) -> None:
        if self._duet:
            self._drain_audio_duet()
            return
        # 一次尽量多取，避免音频在队列里积压成延迟
        for _ in range(4):
            apkt = self.audio_in.get(timeout=0.0)
            if apkt is None:
                return
            self._emit_audio(apkt)

    def _drain_audio_duet(self) -> None:
        """DUET：把麦克风(RVC) 与分身(SVC) 两路按块配对混音后再出口。

        配对策略：每轮各取一块；都取到就叠加，只有一路就直通。
        块长不一致由 mixer 零填充对齐（逐块漂移由主时钟收敛）。
        """
        for _ in range(4):
            mic = self.audio_in.get(timeout=0.0)
            avatar = self.singing_in.get(timeout=0.0)
            if mic is None and avatar is None:
                return
            if mic is None:
                self._emit_audio(avatar)
                continue
            if avatar is None:
                self._emit_audio(mic)
                continue
            mixed = self.mixer.mix_pair(mic.samples, avatar.samples).samples
            self._mixed_blocks += 1
            self._emit_audio(AudioPacket(
                pts_ns=mic.pts_ns, seq=mic.seq, sample_rate=mic.sample_rate,
                channels=mic.channels, samples=mixed,
            ))

    def _emit_audio(self, apkt: AudioPacket) -> None:
        """送出一块音频；若有待执行的时钟拨动，先插静音。"""
        if self._shift_pending_ns > 0:
            shift_ms = self._shift_pending_ns / 1e6
            n = max(1, int(apkt.sample_rate * shift_ms / 1000))
            self._audio_seq += 1
            pad = AudioPacket(
                pts_ns=self.audio_clock_ns,
                seq=self._audio_seq,
                sample_rate=apkt.sample_rate,
                channels=apkt.channels,
                samples=np.zeros((n, apkt.channels), dtype="float32"),
                silent=True,
            )
            self.audio_out.put(pad)
            self.audio_clock_ns += int(n / apkt.sample_rate * 1e9)
            self._shift_pending_ns = 0

        self.audio_out.put(apkt)
        # 主时钟 = "这一块音频被送出去的进度"，取"块已播完"与"现在"的较大者。
        #
        # 不能用 now + buffer 外推：那是把未来的播放位置提前算进来，时钟会超前
        # 真实进度，视频被恒定判成落后 → 每三帧丢一帧（实测帧率 19.8/30）。
        # buffer 的影响交给 decides 的容差吸收，不在时钟里预先加。
        done_ns = apkt.pts_ns + int(apkt.duration_ms * 1e6)
        self.audio_clock_ns = max(done_ns, now_ns())

    def _publish_clock(self) -> None:
        if self.clock_q is not None and self.audio_clock_ns:
            self.clock_q.put(self.audio_clock_ns)

    # -- 视频：按漂移决策 -----------------------------------------------
    def _drain_video(self) -> None:
        # 关键：每轮必须把管道里积压的帧全部裁决完，而不是一轮一帧。
        # 一轮一帧时，同步服务的循环速率会变成整条链路的帧率上限
        # （冒烟测试里出现过 30fps 产出只剩 0.25fps 的情况）。
        #
        # 另外必须用「先阻塞等一帧、再非阻塞清空」的模式：
        # 只轮询不阻塞时，sync 会空转把 CPU 吃满，反而拖慢同机其它进程。
        self._publish_clock()
        pkt = self.video_in.get(timeout=0.005)
        while pkt is not None:
            self._pending_video = pkt
            if self.audio_clock_ns == 0:
                return                    # 音频未起，先不放画面
            if not self._judge(pkt):
                return                    # HOLD：保留到下一轮
            pkt = self.video_in.get_latest()

    def _judge(self, pkt) -> bool:
        """返回 True 表示这一帧已处理完（放行或丢弃），可以继续下一帧。"""
        decision, action, shift_ns = self.core.decide(pkt.pts_ns, self.audio_clock_ns)

        if action is ClockAction.DELAY_AUDIO:
            self._shift_pending_ns += shift_ns
            self.audio_clock_ns += shift_ns

        if decision is Decision.EMIT:
            self.video_out.put(pkt)
            self._pending_video = None
            return True
        if decision is Decision.HOLD:
            return False
        # SKIP / RESYNC / DROP_TOO_EARLY
        self.metrics.mark_drop()
        self._pending_video = None
        return True

    # ------------------------------------------------------------------
    def teardown(self) -> None:
        st = self.core.stats
        self.log.info(
            "sync summary: emit=%d skip=%d resync=%d early=%d "
            "drift_p95=%.1fms max=%.1fms injected=%.0fms mixed_duet=%d",
            st.emitted, st.skipped, st.resyncs, st.dropped_early,
            st.drift_p95_ms, st.max_abs_drift_ms, st.injected_ms, self._mixed_blocks,
        )
