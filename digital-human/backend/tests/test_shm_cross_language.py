"""P1.0 技术前提验证：Go 能否按同一布局读取 Python shm_ring 写的帧。

    pytest tests/test_shm_cross_language.py -q

这个测试回答 P1.1 的前置问题，不测性能（性能见 shm-ring-bench.md）：
* Python 创建共享段并按布局写入已知像素；
* 调用 control-plane 的 shmprobe（Go）attach 同一段并输出 JSON；
* 断言 Go 读到的 seq / readers / 像素与 Python 侧一致。

如果 Go 侧未编译，测试会 skip——它验证的是跨语言契约，不负责构建 Go。
手工运行：
    cd ../control-plane && go build -o /tmp/shmprobe ./cmd/shmprobe
    cd ../backend && pytest tests/test_shm_cross_language.py -q
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTROL_PLANE = ROOT.parent / "control-plane"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.shm_ring import ShmRing  # noqa: E402

W, H, SLOTS = 16, 12, 3


def _probe_bin() -> Path | None:
    """取得 Go 探针：环境变量 > 系统 PATH > 自动构建到临时目录。

    不在仓库里保留二进制；CI 有 Go 环境就能自动构建。没有 Go 时 skip，
    因为本测试验证的是跨语言契约，不是 Go 工具链安装。
    """
    env = os.environ.get("LDT_SHMPROBE")
    if env:
        p = Path(env)
        return p if p.is_file() else None

    found = shutil.which("shmprobe")
    if found:
        return Path(found)

    if not shutil.which("go"):
        return None

    import tempfile

    out = Path(tempfile.gettempdir()) / (
        "ldt-shmprobe.exe" if os.name == "nt" else "ldt-shmprobe"
    )
    result = subprocess.run(
        ["go", "build", "-o", str(out), "./cmd/shmprobe"],
        cwd=CONTROL_PLANE,
        capture_output=True,
        text=True,
        timeout=180,
    )
    if result.returncode != 0:
        return None
    return out if out.is_file() else None


def test_go_reads_python_shared_memory():
    probe = _probe_bin()
    if probe is None:
        pytest.skip("Go 探针不可用（没有 go 工具链或构建失败），跳过跨语言验证")

    ring, lock = ShmRing.create(width=W, height=H, slots=SLOTS)
    written: dict[int, tuple[int, int, int]] = {}
    try:
        # 三个槽各写一个可区分的像素值
        for i in range(SLOTS):
            frame = np.zeros((H, W, 3), dtype=np.uint8)
            frame[0, 0] = (10 + i, 20 + i, 30 + i)
            ref = ring.put(frame, pts_ns=1000 + i, frame_id=i)
            assert ref is not None
            written[ref.slot] = (10 + i, 20 + i, 30 + i)

        # 让一个已写入的槽有读者，验证 Go 能读到读者计数（布局对齐的直接证据）。
        # 不再 put 新帧，否则会覆盖上面记录的像素。
        from libs.shm_ring import FrameRef

        held_ref = FrameRef(
            pts_ns=1000, frame_id=0, slot=0, seq=1,
            width=W, height=H, channels=3,
        )
        ring.acquire(held_ref)

        result = subprocess.run(
            [
                str(probe),
                "--name", ring.name,
                "--width", str(W),
                "--height", str(H),
                "--slots", str(SLOTS),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        data = json.loads(result.stdout)

        assert data["total_bytes"] == ring.total_nbytes
        assert data["seq"] == int(ring._seq[0])
        assert len(data["readers"]) == SLOTS
        assert data["readers"] == [int(x) for x in ring._readers]

        for item in data["pixels"]:
            slot = item["slot"]
            assert tuple(item["bgr"]) == written[slot], (
                f"槽 {slot} Go 读到 {item['bgr']}，Python 写入 {written[slot]}"
            )
    finally:
        if "held_ref" in locals() and held_ref is not None:
            try:
                ring.release(held_ref)
            except Exception:
                pass
        ring.close_and_unlink()
