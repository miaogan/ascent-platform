"""跨进程队列契约测试。

背景
----
`LatestQueue` 曾经内部用 ``queue.Queue`` + ``threading.Lock``（**线程级**原语），
拿到 ``multiprocessing.Process`` 里用完全不通：

    fork  子进程拿到 fork 时刻的内存快照，父进程之后的写入完全不可见
    spawn 直接 TypeError: cannot pickle '_thread.lock' object

A-0 已修复：内部改为 ``mp.Queue`` + ``mp.Value`` + 进程内 ``deque`` 双通道。
这组测试现在**全部生效**（不再 xfail），把"队列必须跨进程可用"钉成契约。

    pytest tests/test_ipc_queue.py -q
"""
from __future__ import annotations

import multiprocessing as mp
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.queues import LatestQueue  # noqa: E402


def _ctx():
    """取一个可用的 multiprocessing 上下文。

    原来的写法是硬编码 ``mp.get_context("fork")``——**在 Windows 上直接抛
    ``ValueError: cannot find context for 'fork'``**，于是这组"A-0 是否真的修好"
    的守护测试在目标平台上一次都没跑过（项目目标机是 Windows，见
    ``scripts/run_all.ps1`` / RTX 4070 Laptop）。
    这里按平台取：有 fork 用 fork，没有就退回 spawn。
    spawn 还会顺带验证 ``LatestQueue`` 能被 ForkingPickler 正确序列化——
    这正是 Windows 上的真实传递路径，比 fork 更接近生产。
    """
    try:
        return mp.get_context("fork")
    except ValueError:
        return mp.get_context("spawn")


# ---------------------------------------------------------------- 子进程侧
def _consumer(q, out, seconds: float) -> None:
    """持续消费一段时间，把收到的数量写回。"""
    n = 0
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if q.get(timeout=0.02) is not None:
            n += 1
    out.put(n)


def _producer(q, count: int, gap: float) -> None:
    """持续生产，模拟采集进程。"""
    for i in range(count):
        q.put(i)
        if gap:
            time.sleep(gap)


def _drain_consumer(q, out, stop, idle_limit: int = 20) -> None:
    """一直收到"生产结束 + 连续安静 idle_limit 次"为止，把数量写回。

    为什么不用固定秒数（``_consumer(q, out, 1.0)``）：
    ``time.sleep(0.002)`` 在 Windows 上会被量化到系统时钟粒度（实测 15.6ms），
    于是"父进程 put 200 块"真实耗时不是 0.4s 而是 **3.1s**，而消费者只被给了
    1 秒窗口——它只能见到前 1 秒产出的 60~100 块，测试就红。
    红的是"这台机器的 sleep 粒度"，不是队列。

    改成事件驱动：只依赖"生产完了"这个事实 + 排空缓冲，不依赖墙上时钟。
    （同 ``test_child_to_parent`` 里已经写下的教训：会随负载变色的测试
    比没有测试更糟，它训练你忽略红灯。）
    """
    n = 0
    idle = 0
    while True:
        if q.get(timeout=0.02) is not None:
            n += 1
            idle = 0
        else:
            idle += 1
            # 生产已结束且连续 20 次（≈0.4s）都没东西，才算真的收完
            if stop.is_set() and idle >= idle_limit:
                break
    out.put(n)


# ---------------------------------------------------------------- 契约
class TestCrossProcessDelivery:
    def test_parent_to_child(self):
        """父进程 put，子进程必须能 get 到。

        容量必须**大于生产量**：这里测的是"跨进程能不能通"，不是"满了怎么丢"。
        容量 64 而生产 200 时，"满了丢最旧"会把 136 块挡在管道外，
        子进程最多只见 64 块——那不是队列坏了，是策略生效了。
        （丢帧策略由 TestLatestSemanticMustSurvive 那组专门守。）
        """
        ctx = _ctx()
        q = LatestQueue(256)
        out = ctx.Queue()
        stop = ctx.Event()

        p = ctx.Process(target=_drain_consumer, args=(q, out, stop))
        p.start()
        # gap=0：这里测的是"跨进程能不能通"，不是吞吐。带 sleep 只会在
        # Windows 上凭空多花 3 秒（见 _drain_consumer 注释），对结论没有贡献。
        _producer(q, 200, 0)
        stop.set()                      # 生产结束的信号，代替"再猜 1 秒够不够"
        p.join(15)

        got = out.get(timeout=2) if not out.empty() else 0
        assert got > 150, f"父进程 put 200 块，子进程只收到 {got} 块"

    def test_child_to_parent(self):
        """子进程 put，父进程必须能 get 到（采集进程 → 处理进程的方向）。

        **不要用固定时间窗收**。原写法是"父进程忙等 1.2 秒"，这在机器有负载时
        （比如后台在装 torch）会稳定失败——子进程启动慢，1.2 秒内只 put 了几十块，
        于是断言红的其实是"CPU 忙"，不是"队列坏了"。一个会随负载变色的测试
        比没测试更糟：它训练你忽略红灯。

        改成"收到子进程结束 + 排空残留"，只依赖事件顺序，不依赖墙上时钟。
        """
        ctx = _ctx()
        q = LatestQueue(256)

        p = ctx.Process(target=_producer, args=(q, 200, 0.002))
        p.start()

        n = 0
        # 阶段 1：子进程还活着就一直收（超时只是让出 GIL 的空档）
        while p.is_alive():
            if q.get(timeout=0.05) is not None:
                n += 1
        p.join(5)
        # 阶段 2：子进程的 feeder 线程可能还有缓冲没落地，排空它
        idle = 0
        while idle < 5:
            item = q.get(timeout=0.05)
            if item is not None:
                n += 1
                idle = 0
            else:
                idle += 1

        assert n > 100, f"子进程 put 200 块，父进程只收到 {n} 块"

    def test_two_processes_do_not_duplicate(self):
        """两个消费者分食一条队列：不能丢光，也不能重复。

        （断言必须同时卡下界——只卡上界的话，0 块也能"通过"，
          那就会变成一个永远绿的空测试。）

        容量 512 > 生产 300：理由同 test_parent_to_child——测的是竞争消费不丢不重，
        不是丢帧策略。
        """
        ctx = _ctx()
        q = LatestQueue(512)
        out = ctx.Queue()
        stop = ctx.Event()
        ps = [ctx.Process(target=_drain_consumer, args=(q, out, stop)) for _ in range(2)]
        for p in ps:
            p.start()
        _producer(q, 300, 0)
        stop.set()
        for p in ps:
            p.join(15)

        total = 0
        while not out.empty():
            total += out.get()
        assert total > 150, f"两个消费者合计只收到 {total} 块，说明队列没通"
        assert total <= 300, f"收到 {total} 块 > 生产的 300 块，说明重复投递"


class TestSpawnPicklable:
    @pytest.mark.parametrize("maxsize", [1, 2, 8, 64])
    def test_queue_is_not_directly_picklable(self, maxsize):
        """队列**不能**被 ``pickle.dumps`` 直接序列化，只能靠进程继承共享。

        这是 mp 原语（Queue / Value）的既定行为：直接 pickle 会抛
        RuntimeError（"should only be shared between processes through
        inheritance"）。spawn 下 multiprocessing 走的是 ForkingPickler，
        它认识这些原语，所以 ``Process(args=...)`` 传递才是正确路径。
        """
        import pickle
        q = LatestQueue(maxsize)
        with pytest.raises((TypeError, RuntimeError)):
            pickle.dumps(q)

    def test_spawn_can_start(self):
        """修好后应当能在 spawn 下真正启动子进程。"""
        ctx = mp.get_context("spawn")
        q = LatestQueue(8)
        out = ctx.Queue()
        p = ctx.Process(target=_consumer, args=(q, out, 0.5))
        p.start()
        p.join(3)
        assert p.exitcode == 0


# ---------------------------------------------------------------- 语义回归
class TestLatestSemanticMustSurvive:
    """换成 mp.Queue 之后，"满了丢最旧、put 永不阻塞"这条语义不能丢。

    这组测试现在就对（单进程），修 A-0 之后必须继续对。
    """

    def test_put_never_blocks_when_full(self):
        q = LatestQueue(2)
        t0 = time.perf_counter()
        for i in range(1000):
            q.put(i)
        assert (time.perf_counter() - t0) < 0.5

    def test_drops_oldest_keeps_newest(self):
        q = LatestQueue(2)
        for i in range(5):
            q.put(i)
        assert len(q) == 2
        assert q.get(timeout=0) == 3
        assert q.get(timeout=0) == 4

    def test_dropped_counter(self):
        q = LatestQueue(2)
        for i in range(5):
            q.put(i)
        assert q.dropped == 3

    def test_get_on_empty_returns_none(self):
        q = LatestQueue(2)
        assert q.get(timeout=0) is None

    def test_capacity_preserved(self):
        for size in (1, 2, 8):
            assert LatestQueue(size).maxsize == size

    def test_rejects_zero_capacity(self):
        with pytest.raises(ValueError):
            LatestQueue(0)


# ---------------------------------------------------------------- 引擎契约
class TestAvatarEngineContract:
    """口型引擎的"静默失败"防护。

    背景：MuseTalkEngine 现在能加载、ready 可能是 True，但 infer() 无条件返回 None，
    调用方拿到 None 就"保持底图"——画面变成一张不动的照片，日志里却没有任何报错。
    这类失败最难查，所以把契约写死：**要么真能推理，要么明确不可用**。
    """

    def test_musetalk_does_not_claim_ready(self):
        """依赖缺失时必须 ready=False 且给出 hint，而不是假装能用。"""
        from services.avatar.musetalk import MuseTalkEngine
        try:
            import musetalk  # noqa: F401
        except ImportError:
            e = MuseTalkEngine("models/avatar/musetalk")
            assert e.ready is False
            assert e.hint, "不可用时必须给 hint，否则排障时无从下手"

    def test_musetalk_infer_none_means_not_ready(self):
        """infer() 返回 None 时，ready 必须是 False。

        如果哪天 ready=True 而 infer 仍返回 None，就是"静默降级"，这条会红。
        """
        import numpy as np
        from services.avatar.musetalk import MuseTalkEngine

        e = MuseTalkEngine("models/avatar/musetalk")
        roi = np.zeros((80, 120, 3), np.uint8)
        out = e.infer(np.zeros(1920, np.float32), 48000, mouth_roi=roi)
        if out is None:
            assert e.ready is False, (
                "MuseTalkEngine.ready=True 但 infer() 返回 None —— 这会让画面静止且无报错"
            )

    def test_wav2lip_weights_missing_is_explicit(self):
        """Wav2Lip 权重缺失时同样必须 ready=False。"""
        from services.avatar.wav2lip import Wav2LipEngine
        e = Wav2LipEngine("models/avatar/does_not_exist.pth")
        assert e.ready is False

    def test_engines_share_signature(self):
        """两个引擎签名必须一致，supervisor 才能无感替换。"""
        import inspect
        from services.avatar.musetalk import MuseTalkEngine
        from services.avatar.wav2lip import Wav2LipEngine

        a = inspect.signature(Wav2LipEngine.infer)
        b = inspect.signature(MuseTalkEngine.infer)
        assert list(a.parameters) == list(b.parameters), (
            f"签名不一致：wav2lip={list(a.parameters)} musetalk={list(b.parameters)}"
        )


# ---------------------------------------------------------------- 退出清理
class TestShutdownNoSemaphoreLeak:
    """退出路径不得留下 "leaked semaphore"。

    背景：Supervisor 建了 7 条 ``LatestQueue`` 加一堆 ``mp.Value`` / ``mp.Event``，
    每个都带信号量，注册在 multiprocessing.resource_tracker 上。正常退出时解释器的
    atexit 终结器会把它们逐个注销；但控制面 ``/api/shutdown`` 走 ``os._exit()``，
    会跳过终结器，退出时 resource_tracker 就报一堆 "leaked semaphore"（实测 37 个）。

    修法：``Supervisor.close()`` 在停子进程之后显式跑一遍 mp 终结器。
    这条测试用子进程 + ``os._exit(0)`` 复现最恶劣的退出方式（terminate / SIGKILL
    走的也是同一条"跳过终结器"的路径），把修复钉死。
    """

    _CODE = (
        "import multiprocessing as mp, os;"
        "mp.set_start_method('spawn', force=True);"
        "from services.supervisor import Supervisor;"
        "sup = Supervisor('configs/default.yaml');"
        "sup.close();"
        "os._exit(0)"
    )

    def test_close_then_abrupt_exit_does_not_leak(self):
        import subprocess

        r = subprocess.run(
            [sys.executable, "-c", self._CODE],
            cwd=str(ROOT), capture_output=True, text=True, timeout=30,
        )
        combined = r.stdout + r.stderr
        assert "leaked semaphore" not in combined, combined

    def test_close_is_terminal_and_idempotent(self):
        """close() 之后再 close() 是空操作；再 start() 必须明确报错而不是静默炸。"""
        from libs.mode import Mode
        from services.supervisor import Supervisor

        sup = Supervisor(str(ROOT / "configs" / "default.yaml"))
        sup.close()
        sup.close()                              # 幂等：第二次不该抛
        with pytest.raises(RuntimeError):
            sup.start(Mode.MIRROR)
