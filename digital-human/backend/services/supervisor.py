"""进程编排器：一键拉起全部服务，支持 MIRROR / AVATAR 两种模式。

用法
----
    python -m services.supervisor --config configs/default.yaml --mode mirror
    python -m services.supervisor --config configs/default.yaml --mode avatar
    python -m services.supervisor --config configs/default.yaml --dry-run

进程与显存
----------
8GB 显存放不下"换脸 + RVC + TTS + 口型驱动"四套模型。因此：

    MIRROR 链路：capture → video(换脸) ／ audio_in → audio(RVC) → sync → output
    AVATAR 链路：avatar(口型，底图 + TTS) ／ audio_in → dialogue(ASR+LLM+TTS) → sync → output

audio_in / sync / output 三条链路共用；
capture 只服务 MIRROR / DUET —— AVATAR / SINGING 由 avatar 从底图渲染，不读 raw_frames，
强开摄像头只会白采一帧帧，还让没摄像头的机器连 AVATAR 都起不来；
video 与 avatar+dialogue **互斥运行**，切换时先释放对方显存。
"""
from __future__ import annotations

import argparse
import ctypes
import multiprocessing as mp
import multiprocessing.util as mp_util
import sys
import time

from libs.config import AppConfig, load_config
from libs.mode import Mode, Profile, SharedState
from libs.queues import LatestQueue
from services.base import service_entry, setup_logging

# 队列名 → 容量。视频类 2 帧（丢旧），音频类 8 块（约 80–170ms）
QUEUE_SIZES = {
    "raw_frames": 2,         # capture → video（仅 MIRROR / DUET）
    "swapped_frames": 2,     # video / avatar → sync（模式互斥，不会双写）
    "video_ready": 2,        # sync → output
    "raw_audio": 8,          # audio_in → audio(RVC) / dialogue(ASR) / singing(可选)
    # —— 音频 fan-out（A-1 修复）——
    # converted_audio 由 sync 独占消费（送去扬声器），
    # converted_audio_mouth 由 avatar 独占消费（驱动口型）。
    # audio / dialogue / singing 三个生产者都同时 put 两份，各条链路互不抢数据。
    "converted_audio": 8,
    "converted_audio_mouth": 8,
    "singing_audio": 8,      # singing → sync（当 singing.out_queue=singing_audio 时用）
    "audio_ready": 8,        # sync → output
    "audio_clock": 1,        # sync → avatar：当前播放时刻（纳秒），只留最新值
}

# 模式 → 该链路上独有的进程。
# capture 归在模式进程而非 SHARED_PROCS：只有 MIRROR / DUET 的 video 需要摄像头。
# AVATAR / SINGING 走 avatar 从底图渲染，raw_frames 无人消费；采集会白跑，
# 而且 capture 打不开设备即 fatal，把摄像头塞进共享进程会连累这两个模式起不来。
MODE_PROCS = {
    Mode.MIRROR: ["capture", "video", "audio"],
    Mode.AVATAR: ["avatar", "dialogue"],
    Mode.SINGING: ["avatar", "singing"],         # 唱歌复用 avatar 做口型，不进 dialogue
    Mode.DUET: ["capture", "video", "audio", "avatar", "singing"],   # 你唱(RVC) + 分身唱(SVC)，8GB 紧张
}
SHARED_PROCS = ["audio_in", "sync", "output"]

_SPEC_CACHE: dict[str, type] = {}


def _spec(name: str) -> type:
    """延迟导入：AVATAR 分支不 import torch/insightface，避免无谓的 CUDA 初始化。"""
    if name in _SPEC_CACHE:
        return _SPEC_CACHE[name]
    if name == "capture":
        from services.capture.main import CaptureService as C
    elif name == "audio_in":
        from services.audio.capture import AudioCaptureService as C
    elif name == "sync":
        from services.sync.main import SyncService as C
    elif name == "output":
        from services.output.main import OutputService as C
    elif name == "video":
        from services.video.main import VideoService as C
    elif name == "audio":
        from services.audio.main import AudioService as C
    elif name == "avatar":
        from services.avatar.main import AvatarService as C
    elif name == "dialogue":
        from services.dialogue.main import DialogueService as C
    elif name == "singing":
        from services.singing.main import SingingService as C
    else:
        raise KeyError(name)
    _SPEC_CACHE[name] = C
    return C


class Supervisor:
    def __init__(self, config_path: str) -> None:
        self.config_path = config_path
        self.log = setup_logging("supervisor")
        self.stop_event = mp.Event()
        self.queues = {name: LatestQueue(size) for name, size in QUEUE_SIZES.items()}

        # 跨进程共享量
        self._pitch = mp.Value("i", 0)
        self._mute = mp.Value("b", False)
        self._buffer_ms = mp.Value("i", 80)
        # 注意：mp.Value("s", ...) 在 Python 3.11 上会抛 TypeError（"s" 无固定长度，
        # 无法算出共享内存大小）。必须给 ctypes 定长数组；也不要用 c_char_p，
        # 那是裸指针，跨进程后子进程读到的是野地址。16 字节足够容纳三个 Mode 值。
        # 数组类型不接受初始值，只能创建后赋值（切片赋值，不越界）。
        self._mode = mp.Value(ctypes.c_char * 16)
        self._mode.value = Mode.IDLE.value.encode()
        # 人格面具：与 mode 正交的第二个维度（private / public）。
        # 同样用定长 c_char 数组承载字符串；dialogue 每轮从 state.profile 读当前面具。
        self._profile = mp.Value(ctypes.c_char * 16)
        self._profile.value = Profile.PRIVATE.value.encode()
        self.state = SharedState(self._pitch, self._mute, self._buffer_ms,
                                 self._mode, self._profile)
        # 每服务一条控制命令队列：控制面命令需要"投递到某个子进程里执行"
        # （supervisor 拿不到子进程实例）。子进程在 step() 里自取。
        # 目前只有 singing 需要（submit_song / stop_song）；可扩展。
        self.svc_cmds = {name: LatestQueue(8) for name in ("singing",)}
        # 只传封装好的 SharedState：各服务统一用 self.state.xxx 读取。
        # （曾经额外塞了一个 "mode": self._mode，结果 avatar/sync/dialogue 三个服务
        #   都写成 self.shared.mode，拿到的是 SharedState 而不是 mp.Value，
        #   一进 step() 就 AttributeError 崩掉。不要再往这里加裸 Value。）
        self.shared = {"state": self.state, "cmds": self.svc_cmds}

        self.procs: dict[str, mp.Process] = {}
        self.mode = Mode.IDLE
        self._lock = __import__("threading").RLock()
        # close() 是终态：一旦释放了队列与信号量，就不能再 start()（见 close）。
        self._closed = False

    # -- 生命周期 --------------------------------------------------------
    def start(self, mode: Mode) -> None:
        if self._closed:
            raise RuntimeError("Supervisor 已 close()，不能再 start()")
        cfg: AppConfig = load_config(self.config_path)
        self.state.pitch = cfg.audio.pitch
        self.state.mute = cfg.audio.mute
        self.state.buffer_ms = cfg.sync.audio_buffer_ms
        self.state.profile = Profile(cfg.dialogue.profile)   # 面具维度，可与 mode 自由组合
        self.mode = mode

        for name in SHARED_PROCS:
            self._spawn(name)
        self._spawn_mode_procs(mode)

        # mode 必须在渲染进程起来之后再置位，避免服务读到 IDLE 空转
        self.state.mode = mode
        self.log.info("all services up, mode=%s", mode.value)

    def _spawn(self, name: str) -> None:
        p = mp.Process(
            target=service_entry,
            args=(_spec(name), self.config_path, self.queues, self.stop_event, self.shared),
            name=name, daemon=False,
        )
        p.start()
        self.procs[name] = p
        self.log.info("spawned %-8s pid=%d", name, p.pid)

    def _spawn_mode_procs(self, mode: Mode) -> None:
        for name in MODE_PROCS.get(mode, []):
            self._spawn(name)

    def _kill(self, name: str, timeout: float = 3.0) -> None:
        p = self.procs.pop(name, None)
        if p is None:
            return
        p.join(timeout=timeout)
        if p.is_alive():
            self.log.warning("%s 未响应，terminate", name)
            p.terminate()
            p.join(timeout=1.5)
        self.log.info("stopped %s", name)

    def switch_mode(self, target: Mode) -> None:
        """热切换：先停旧链路释放显存，再起新链路，最后改共享 mode。"""
        with self._lock:
            if target is self.mode:
                return
            self.log.info("switch %s → %s", self.mode.value, target.value)

            # 1) 先置 IDLE，让在跑的进程停下并行处理
            self.state.mode = Mode.IDLE
            time.sleep(0.2)

            # 2) 停旧链路（先停消费者 audio/avatar 再停生产者 video/dialogue）
            for name in reversed(MODE_PROCS.get(self.mode, [])):
                self._kill(name)

            # 3) 清残帧，避免切换瞬间画面/声音串台
            for q in ("swapped_frames", "converted_audio", "video_ready", "audio_ready", "raw_audio"):
                self.queues[q].clear()

            self.mode = target
            self._spawn_mode_procs(target)
            self.state.mode = target
            self.log.info("mode now %s", target.value)

    def stop(self, force: bool = False) -> None:
        self.state.mode = Mode.IDLE
        self.stop_event.set()
        deadline = time.time() + (0.5 if force else 6)
        for name in list(self.procs):
            p = self.procs.pop(name)
            p.join(timeout=max(0.1, deadline - time.time()))
            if p.is_alive():
                p.terminate()
                p.join(timeout=1.0)

    def close(self, force: bool = False) -> None:
        """终态收尾：停掉所有子进程，并释放全部跨进程资源。

        与 ``stop()`` 的区别：``stop()`` 只停子进程，队列保持可用，之后还能再
        ``start()``；``close()`` 则连队列管道和信号量一起释放，之后不可再 ``start()``。
        进程真正退出前（尤其是 ``os._exit`` / 被 SIGKILL 的路径）必须走这一条。

        为什么非做不可：``mp.Queue`` / ``mp.Value`` / ``mp.Event`` 的信号量都注册在
        ``resource_tracker`` 上，正常退出时由解释器的 atexit 终结器注销；而
        ``os._exit()`` / SIGKILL 会跳过这些终结器，``resource_tracker`` 于是在退出时
        打印一堆 "leaked semaphore"（实测 37 个）。提前显式注销就没有这条噪音。
        """
        self.stop(force=force)
        self._release_ipc()

    def _release_ipc(self) -> None:
        if self._closed:
            return
        self._closed = True
        # 1) 关掉每条队列的底层 mp.Queue：断开管道、取消 feeder 线程 join。
        for q in list(self.queues.values()) + list(self.svc_cmds.values()):
            try:
                q.close()
            except Exception:                    # noqa: BLE001 - 退出路径不该再抛
                pass
        # 2) 显式跑一遍 multiprocessing 的终结器（优先级 >= 0），注销本进程注册的
        #    全部信号量。这与解释器 atexit 里 _exit_function 做的事完全一样，
        #    只是提前到此刻执行，好让随后的 os._exit 不再留下未注销的信号量。
        try:
            mp_util._run_finalizers(0)
        except Exception:                        # noqa: BLE001
            pass

    # -- 观测 ------------------------------------------------------------
    def metrics(self) -> list:
        from libs.packets import StageStatus

        alive = bool(self.procs) and all(p.is_alive() for p in self.procs.values())
        return [
            StageStatus(name=n, running=alive, queue_depth=len(q), dropped=q.dropped)
            for n, q in self.queues.items()
        ]

    def health(self) -> dict:
        return {
            "mode": self.mode.value,
            "profile": self.state.profile.value,
            "pitch": self.state.pitch,
            "mute": self.state.mute,
            "processes": {n: p.is_alive() for n, p in self.procs.items()},
            "queues": {n: {"depth": len(q), "dropped": q.dropped} for n, q in self.queues.items()},
        }

    def send(self, cmd: str, payload: dict) -> None:
        if cmd == "set_pitch":
            self.state.pitch = int(payload.get("value", 0))
        elif cmd == "mute":
            self.state.mute = bool(payload.get("value", True))
        elif cmd == "set_buffer":
            self.state.buffer_ms = int(payload.get("ms", 80))
        elif cmd == "set_mode":
            self.switch_mode(Mode(payload.get("mode", "mirror")))
        elif cmd == "set_profile":
            # 面具切换是廉价的：只改共享 profile，dialogue 下一轮读取即生效，
            # 不重建进程、不重载模型（见 ../docs/research/persona-core-design.md §3.3）。
            try:
                self.state.profile = Profile(payload.get("profile", "private"))
            except ValueError:
                self.log.warning("非法 profile: %r（只接受 private/public）",
                                 payload.get("profile"))
        elif cmd == "set_model":
            # 权重热替换在 8GB 显存下不划算：进程重建 3–5s，比 OOM 重试可靠
            self.log.info("set_model 需重建进程，建议直接切换模式或重启")
        elif cmd == "submit_song":
            # payload: {track: SongTrack dict} —— 委托给 singing 进程
            self._delegate_singing(cmd, payload)
        elif cmd == "stop_song":
            self._delegate_singing(cmd, payload)
        elif cmd == "set_singing_engine":
            # payload: {engine: "passthrough"|"svc_rvc_sing"|"svs_fishspeech"}
            self.log.info("set_singing_engine 需要重启 singing 进程")
        else:
            self.log.warning("unknown cmd %s", cmd)

    def monitor_loop(self) -> None:
        while not self.stop_event.is_set():
            for name, p in list(self.procs.items()):
                if not p.is_alive():
                    self.log.error("%s 退出 exitcode=%s；触发全停", name, p.exitcode)
                    self.stop()
                    return
            time.sleep(1.0)

    # ---------------------------------------------------------------- 委托子进程
    def _delegate_singing(self, cmd: str, payload: dict) -> None:
        """把唱歌命令投递到 singing 进程的命令队列里执行。

        supervisor 与 singing 是两个进程，拿不到对方实例；用一条 LatestQueue
        传递 ControlCommand 式的 dict，singing 在 step() 里自取并落到
        ``submit_song`` / ``cancel_current``。与 libs/packets.ControlCommand
        是同一条语义（见 contracts/services.json 的 commands）。
        """
        q = self.svc_cmds.get("singing")
        if q is None:
            self.log.warning("%s: 无 singing 命令队列，忽略", cmd)
            return
        dropped = q.put({"cmd": cmd, "payload": payload})
        if dropped:
            self.log.warning("%s: singing 命令队列已满，丢弃了更早的一条", cmd)
        self.log.info("委托 singing: %s payload=%s", cmd, payload)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="configs/default.yaml")
    ap.add_argument("--mode", choices=["mirror", "avatar", "singing", "duet"], default="mirror")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    try:
        cfg = load_config(args.config)
    except (OSError, ValueError) as e:
        # 原来这里没有 try：配置文件写错时用户看到的是一整屏裸 traceback，
        # 最后一行才是真正原因。校验错误现在都是带修法的 ValueError，
        # 直接把它说清楚，别再让人从栈底往上翻。
        print(f"配置加载失败：{args.config}\n  {type(e).__name__}: {e}\n"
              "修法：对照 configs/default.example.yaml 检查字段；"
              "新 clone 可先复制 example 生成 default.yaml。", file=sys.stderr)
        raise SystemExit(2) from None
    print(f"config OK: {cfg.video.width}x{cfg.video.height}@{cfg.video.fps}; "
          f"audio {cfg.audio.sample_rate}Hz; mode={args.mode}; "
          f"control {cfg.control.host}:{cfg.control.port}")
    if args.dry_run:
        return

    sup = Supervisor(args.config)
    try:
        sup.start(Mode(args.mode))
        sup.monitor_loop()
    except KeyboardInterrupt:
        pass
    finally:
        sup.close()


if __name__ == "__main__":
    mp.set_start_method("spawn", force=True)
    main()
