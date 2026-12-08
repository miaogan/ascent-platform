"""服务基类：统一进程生命周期、日志、指标句柄。

每个 service 都是一个独立进程，入口函数签名一致：
    main(config_path: str, queues: dict, stop_event)
用 multiprocessing 的 shared Event 做优雅退出，Ctrl+C 一键全停。
"""
from __future__ import annotations

import logging
import signal
import sys
from abc import ABC, abstractmethod
from typing import Any

from libs.config import AppConfig, load_config
from libs.metrics import StageMetrics
from libs.mode import NullState


def setup_logging(name: str, level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        h = logging.StreamHandler(sys.stdout)
        h.setFormatter(logging.Formatter(
            f"%(asctime)s | %(levelname)-5s | {name:<8} | %(message)s",
            datefmt="%H:%M:%S",
        ))
        logger.addHandler(h)
    logger.setLevel(level)
    return logger


class BaseService(ABC):
    name: str = "service"

    def __init__(self, config: AppConfig, queues: dict[str, Any], stop_event,
                 shared: dict[str, Any] | None = None) -> None:
        self.cfg = config
        self.queues = queues
        self.stop_event = stop_event
        # 跨进程共享参数：pitch / mute / buffer_ms（mp.Value，带锁）
        self.shared = shared or {}
        self.log = setup_logging(self.name)
        self.metrics = StageMetrics(self.name)
        # SharedState 封装（pitch/mute/buffer/mode），见 libs/mode.py
        self.state = self.shared.get("state") or NullState()

    # -- 子类实现 --------------------------------------------------------
    @abstractmethod
    def setup(self) -> None:
        """加载模型、打开设备。失败应抛异常，由 run() 统一捕获。"""

    @abstractmethod
    def step(self) -> None:
        """单次迭代：取一帧数据 → 处理 → 投递。必须快速返回，便于响应 stop。"""

    def teardown(self) -> None:
        """释放设备。默认空实现。"""

    # -- 通用循环 --------------------------------------------------------
    def run(self) -> None:
        self._install_signals()
        self.log.info("starting")
        try:
            self.setup()
            while not self.stop_event.is_set():
                self.step()
        except KeyboardInterrupt:
            pass
        except Exception:
            self.log.exception("crashed")
            raise
        finally:
            self.teardown()
            self.log.info("stopped (p50=%.1fms p95=%.1fms fps=%.1f dropped=%d)",
                          self.metrics.p50, self.metrics.p95,
                          self.metrics.fps, self.metrics.dropped)

    def _install_signals(self) -> None:
        def handler(signum, frame):  # noqa: ANN001
            self.log.info("signal %s -> stopping", signum)
            self.stop_event.set()

        signal.signal(signal.SIGINT, handler)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, handler)


def service_entry(cls, config_path: str, queues: dict, stop_event,
                  shared: dict | None = None) -> None:
    """multiprocessing.Process(target=service_entry, args=(ServiceClass, cfg_path, q, ev, shared))"""
    try:
        cfg = load_config(config_path)
        cls(cfg, queues, stop_event, shared or {}).run()
    except Exception:
        logging.getLogger("bootstrap").exception("service %s failed to start", cls.__name__)
        stop_event.set()
