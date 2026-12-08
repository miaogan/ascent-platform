#!/usr/bin/env python3
"""虚拟摄像头探测：真的打开设备并推一帧，而不是只看注册表。

为什么要有它
------------
`check_assets.py` 用注册表 CLSID 判断"虚拟摄像头装没装"，那很快但只证明
**设备注册了**。真正要推流，还得能打开设备、能把帧送进去——这两件事
会因为 OBS 没运行、分辨率不被支持、像素格式不匹配等原因失败，
而注册表检查完全看不出来。

所以本脚本做**实测**：打开 → 推一帧 → 报告实际协商出的分辨率/帧率/格式。

用法
----
    python scripts/probe_vcam.py                    # 默认 1280x720@30
    python scripts/probe_vcam.py --width 1920 --height 1080 --fps 60
    python scripts/probe_vcam.py --device "OBS Virtual Camera"
    python scripts/probe_vcam.py --pattern          # 推彩条并在 OBS 里看

前置条件
--------
1. OBS 的虚拟摄像头必须**已注册**（管理员运行一次
   <OBS-INSTALL>\\data\\obs-plugins\\win-dshow\\virtualcam-install.bat）
2. OBS 需要**正在运行**，否则设备可能打得开但没有消费者
   （表现为 OBS 里看不到画面，但本脚本不报错）

退出码：0 成功 / 1 失败。
"""
from __future__ import annotations

import argparse
import sys

import numpy as np

DEFAULT_DEVICE = "OBS Virtual Camera"


def color_bars(w: int, h: int) -> np.ndarray:
    """标准彩条，方便在 OBS 里一眼确认画面确实来了。"""
    frame = np.zeros((h, w, 3), dtype=np.uint8)
    bands = [
        (255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0),
        (255, 0, 255), (255, 0, 0), (0, 0, 255), (0, 0, 0),
    ]
    bw = max(1, w // len(bands))
    for i, bgr in enumerate(bands):
        frame[:, i * bw:(i + 1) * bw] = bgr
    # 底部加一条渐变，确认不是静止的
    frame[h // 2:, :] = frame[h // 2:, :] // 2
    return frame


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="probe_vcam", description=__doc__.splitlines()[0])
    ap.add_argument("--device", default=DEFAULT_DEVICE)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--frames", type=int, default=3, help="推送多少帧")
    ap.add_argument("--pattern", action="store_true", help="推彩条而不是纯色")
    args = ap.parse_args(argv)

    try:
        import pyvirtualcam
    except ImportError:
        print("未安装 pyvirtualcam。pip install pyvirtualcam", file=sys.stderr)
        return 1

    try:
        cam = pyvirtualcam.Camera(
            width=args.width, height=args.height, fps=args.fps,
            device=args.device, fmt=pyvirtualcam.PixelFormat.BGR)
    except Exception as e:                                  # noqa: BLE001
        print("打开虚拟摄像头失败: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        print("\n排查顺序：", file=sys.stderr)
        print("  1. 虚拟摄像头是否注册？python scripts/check_assets.py 看那一项",
              file=sys.stderr)
        print("  2. OBS 是否正在运行？（设备打得开但 OBS 里没画面，通常是这个）",
              file=sys.stderr)
        print("  3. 换个分辨率试试：--width 640 --height 360", file=sys.stderr)
        return 1

    with cam:
        print("设备      : %s" % cam.device)
        print("协商结果  : %dx%d @ %d fps" % (cam.width, cam.height, cam.fps))
        print("像素格式  : %s（请求 BGR，实际可能不同）" % cam.native_fmt)
        frame = (color_bars(cam.width, cam.height) if args.pattern
                 else np.zeros((cam.height, cam.width, 3), np.uint8))
        if not args.pattern:
            frame[:] = (40, 60, 90)
        for i in range(max(1, args.frames)):
            cam.send(frame)
            cam.sleep_until_next_frame()
        print("已推送    : %d 帧 ✓" % args.frames)

    print("\n如果 OBS 里看不到画面：")
    print("  · 确认 OBS 已启动（虚拟摄像头需要 OBS 进程存在）")
    print("  · OBS → 来源 → 添加「视频采集设备」→ 选 OBS Virtual Camera")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
