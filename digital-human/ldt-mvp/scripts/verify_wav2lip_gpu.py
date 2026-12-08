# -*- coding: utf-8 -*-
"""Wav2Lip GPU 真机验证：底图 + 真实语音 → 逐帧口型 → 成片。

为什么要有这个脚本
------------------
`check_gpu_env.py` 只能证明"环境就绪、权重能加载"，证明不了"嘴巴真的会动"。
这两件事在历史上恰好是分开失效的：

  * 网络结构写错 → 权重加载失败 → 静默降级成静态人像（嘴不动，日志只有一行 WARNING）；
  * 权重正常但 6 通道输入接错 → 只送 3 通道 → 不报错，但生成的嘴是错的；
  * 权重与通道都对，但**喂的是嘴部条带而非整脸** → 唇线几乎不动、嘴下出斑块。

所以这里不看"有没有报错"，而是量三个可证伪的指标：

  1. **嘴部区域帧间差异**：连续两帧 ROI 的平均绝对差。全为 0 = 嘴没动。
  2. **嘴部区域相对底图的差异**：证明模型确实改写了像素，而不是原样返回。
  3. **差异与音频能量的相关性**：静音段应该接近闭嘴，出声段才张开。
     只看前两项会被"每帧都输出同一张怪嘴"骗过去，第三项才证明它跟声音有关。

两种驱动区域（`--mode`）
-----------------------
  * ``face``：整脸正方形框 → 96×96 → 推理 → 只贴回下半脸。**这是 Wav2Lip 的正确用法**
    （它训练时输入就是整张对齐脸，遮下半部）。
  * ``roi``：嘴部条带（宽高比 ~2:1）→ 拉成 96×96 → 推理 → 贴回嘴部。
    几何上是畸变的，保留只为对比与兜底（合成底图取不到脸框时只能走它）。
  * ``auto``：有整脸框走 face，否则 roi。``ab``：两条都跑，出成片与对比图。

走的是项目真实代码路径：`AvatarService.setup()`（含 ROI/整脸框解析）
→ `Wav2LipEngine.infer()` → `AvatarService._composite_face()` / `_composite()`。

用法
----
    # 用 Kokoro 现合成一句中文（零素材，最省事）
    .venv-ml/Scripts/python.exe scripts/verify_wav2lip_gpu.py --tts --seconds 3
    # 指定音频
    .venv-ml/Scripts/python.exe scripts/verify_wav2lip_gpu.py --audio path.wav
    # 两条路径都跑，出 A/B 对比
    .venv-ml/Scripts/python.exe scripts/verify_wav2lip_gpu.py --tts --mode ab --save-frames
"""
from __future__ import annotations

import argparse
import json
import logging
import queue
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

WINDOW_SEC = 0.20          # Wav2Lip 要 16 帧 mel ≈ 200ms


def build_service(cfg, log):
    """构造 AvatarService 并跑 setup()，复用真实的 ROI 解析与引擎加载。

    绕过 BaseService.__init__（它要拉起进程/队列等运行期依赖），只补上
    setup() 实际会碰到的三样：cfg / log / queues。
    """
    from services.avatar.main import AvatarService

    svc = object.__new__(AvatarService)
    svc.cfg = cfg
    svc.log = log
    svc.queues = {
        "converted_audio_mouth": queue.Queue(),
        "converted_audio": queue.Queue(),
        "swapped_frames": queue.Queue(maxsize=8),
    }
    svc.setup()
    return svc


def load_audio(path: Path, seconds: float, sr: int) -> np.ndarray:
    import librosa
    y, _ = librosa.load(str(path), sr=sr, mono=True, duration=seconds)
    return np.asarray(y, dtype="float32")


def tts_audio(text: str, out_path: Path, voice: str = "zm_009",
              port: int = 9881, timeout: float = 60.0) -> Path:
    """调本地 Kokoro 服务合成一句中文，落成 wav。

    为什么不留着 samples/ 里那几条现成 wav：它们是第三方 IP 的素材，
    验证脚本不该依赖它。用自家 TTS 现合成，谁 clone 都能跑。
    """
    body = json.dumps({
        "model": "kokoro", "input": text, "voice": voice,
        "response_format": "wav",
    }).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/audio/speech", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    if raw[:4] != b"RIFF":
        raise RuntimeError(f"Kokoro 返回的不是 wav（前 4 字节 {raw[:4]!r}）")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw)
    return out_path


def frame_energy(a: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(a))) + 1e-12)


def run_sequence(svc, audio: np.ndarray, sr: int, fps: int, mode: str):
    """按 mode 跑完整段音频，返回 (frames, mouth_seq, energies, infer_ms)。"""
    import torch

    base = svc.base
    x, y, w, h = svc.mouth_box
    base_roi = base[y:y + h, x:x + w].astype("float32")

    face_crop = None
    if mode == "face":
        face_crop = svc._crop(base, svc.face_box)
    else:
        face_crop = svc._crop(base, svc.mouth_box)

    n_frames = int(len(audio) / sr * fps)
    frames: list[np.ndarray] = []
    mouth_seq: list[np.ndarray] = []
    energies: list[float] = []
    infer_ms: list[float] = []

    torch.cuda.reset_peak_memory_stats()
    t_all = time.perf_counter()

    for i in range(n_frames):
        t = i / fps
        # 取以当前时刻为中心、长 200ms 的窗口；infer 内部只取最后 16 帧 mel
        start = int(max(0.0, t - 0.05) * sr)
        block = audio[start:start + int(WINDOW_SEC * sr)]
        if len(block) < 400:
            continue

        # 用 perf_counter 而不是 monotonic：Python 3.11 在 Windows 上
        # time.monotonic() 的分辨率只有 15.6ms，会把单帧耗时量化成
        # 0 / 15.6 / 31.2，中位数直接变 0.0——假数据比没数据更糟。
        t1 = time.perf_counter()
        if mode == "face":
            patch = svc.engine.infer(block, sr, face_img=face_crop)
        else:
            patch = svc.engine.infer(block, sr, mouth_roi=face_crop)
        infer_ms.append((time.perf_counter() - t1) * 1000)

        if patch is None:
            frame = base
            mouth_seq.append(base_roi)
        else:
            frame = (svc._composite_face(base, patch) if mode == "face"
                     else svc._composite(base, patch))
            mouth_seq.append(frame[y:y + h, x:x + w].astype("float32"))
        frames.append(frame)
        energies.append(frame_energy(block))

    wall = time.perf_counter() - t_all
    peak = torch.cuda.max_memory_allocated() / 1024 ** 2
    return frames, mouth_seq, energies, infer_ms, base_roi, wall, peak


def summarize(mode: str, frames, mouth_seq, energies, infer_ms, base_roi, wall, peak):
    roi_diff = [float(np.abs(mouth_seq[i] - mouth_seq[i - 1]).mean())
                for i in range(1, len(mouth_seq))]
    vs_base = [float(np.abs(r - base_roi).mean()) for r in mouth_seq]

    e = np.asarray(energies[1:], dtype="float64")
    d = np.asarray(roi_diff, dtype="float64")
    corr = (float(np.corrcoef(e, d)[0, 1])
            if d.std() > 0 and e.std() > 0 else float("nan"))

    infer_arr = np.asarray(infer_ms)
    steady = infer_arr[1:] if len(infer_arr) > 1 else infer_arr
    res = {
        "mode": mode,
        "frames": len(frames),
        "wall_s": round(wall, 2),
        "fps_actual": round(len(frames) / wall, 1) if wall else 0,
        "first_infer_ms": round(float(infer_arr[0]), 1) if len(infer_arr) else None,
        "steady_mean_ms": round(float(steady.mean()), 1) if len(steady) else None,
        "steady_p95_ms": round(float(np.percentile(steady, 95)), 1) if len(steady) else None,
        "peak_mem_mib": round(float(peak)),
        "roi_diff_mean": round(float(np.mean(roi_diff)), 3),
        "roi_diff_max": round(float(np.max(roi_diff)), 3),
        "vs_base_mean": round(float(np.mean(vs_base)), 3),
        "vs_base_max": round(float(np.max(vs_base)), 3),
        "corr_energy": round(corr, 3) if np.isfinite(corr) else None,
    }
    res["ok_motion"] = res["roi_diff_mean"] > 0.5
    res["ok_changed"] = res["vs_base_mean"] > 0.5
    res["ok_corr"] = bool(abs(corr) > 0.2) if np.isfinite(corr) else False
    return res


def write_video(frames, fps: int, cfg, out_path: Path, audio_path: Path) -> bool:
    """写视频并贴回音轨。返回是否成功合音。"""
    import cv2

    tmp = out_path.with_name(out_path.stem + "_silent.mp4")
    writer = cv2.VideoWriter(str(tmp), cv2.VideoWriter_fourcc(*"mp4v"),
                             fps, (cfg.video.width, cfg.video.height))
    for f in frames:
        writer.write(f)
    writer.release()

    ff = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(tmp), "-ss", "0",
         "-t", f"{len(frames) / fps:.3f}", "-i", str(audio_path),
         "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(out_path)],
        capture_output=True, text=True)
    if ff.returncode == 0:
        tmp.unlink(missing_ok=True)
        return True
    tmp.rename(out_path)
    print(f"  合音失败（成片仍可用，只是无声音）: {ff.stderr.strip()[:160]}")
    return False


def mouth_strip(frames, box, fps: int, out_path: Path, cols: int = 6) -> None:
    """抽若干帧的嘴部区域横向拼图：一眼看出张嘴/闭嘴差别。"""
    import cv2

    x, y, w, h = box
    picks = np.linspace(0, len(frames) - 1, cols).astype(int)
    tiles = []
    for idx in picks:
        roi = frames[idx][y:y + h, x:x + w]
        big = cv2.resize(roi, (w * 3, h * 3), interpolation=cv2.INTER_NEAREST)
        cv2.putText(big, f"{idx / fps:.2f}s", (4, 16),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1)
        tiles.append(big)
    cv2.imwrite(str(out_path), np.hstack(tiles))


def ab_sheet(frames_a, frames_b, box, out_path: Path) -> None:
    """同一时刻两个路径并排：左=整脸(feature)，右=嘴部ROI(legacy)。"""
    import cv2

    x, y, w, h = box
    pad = 60
    picks = np.linspace(0, len(frames_a) - 1, 4).astype(int)
    rows = []
    for idx in picks:
        ra = frames_a[idx][max(0, y - pad):y + h + pad, max(0, x - pad):x + w + pad]
        rb = frames_b[idx][max(0, y - pad):y + h + pad, max(0, x - pad):x + w + pad]
        gap = np.full((ra.shape[0], 8, 3), 255, dtype="uint8")
        rows.append(np.hstack([ra, gap, rb]))
    top = np.full((28, rows[0].shape[1], 3), 255, dtype="uint8")
    cv2.putText(top, "LEFT: face (correct)   RIGHT: mouth-roi (legacy)",
                (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
    cv2.imwrite(str(out_path), np.vstack([top] + rows))


def main() -> int:
    ap = argparse.ArgumentParser(description="Wav2Lip GPU 真机验证")
    ap.add_argument("--config", default=str(ROOT / "configs" / "default.yaml"))
    ap.add_argument("--audio", default="", help="留空且不给 --tts 则用 Kokoro 现合成")
    ap.add_argument("--tts", action="store_true", help="用本地 Kokoro 合成语音")
    ap.add_argument("--text", default="你好，我是你的数字分身。今天过得怎么样？要不要一起聊一会儿。")
    ap.add_argument("--voice", default="zm_009")
    ap.add_argument("--seconds", type=float, default=3.0, help="取音频前 N 秒")
    ap.add_argument("--mode", choices=["auto", "face", "roi", "ab"], default="auto")
    ap.add_argument("--out", default=str(ROOT / "out" / "gpu-verify"))
    ap.add_argument("--save-frames", action="store_true", help="额外存嘴部 ROI 拼图")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("verify")

    import torch
    from libs.config import load_config

    cfg = load_config(args.config)
    print("=" * 72)
    print("Wav2Lip GPU 真机验证")
    print("=" * 72)
    print(f"底图      : {cfg.avatar.portrait} ({cfg.avatar.portrait_source})")
    print(f"输出尺寸  : {cfg.video.width}x{cfg.video.height} @ {cfg.video.fps}fps")

    t0 = time.monotonic()
    svc = build_service(cfg, log)
    print(f"setup()   : {(time.monotonic() - t0) * 1000:.0f} ms")
    print(f"ROI 来源  : {svc.roi.source}  mouth={svc.mouth_box}")
    print(f"整脸框    : {svc.face_box}")
    print(f"引擎就绪  : {svc.engine.ready}")
    if not svc.engine.ready:
        print(f"引擎不可用: {svc.engine.hint}")
        return 2

    # ---------------- 音频 ----------------
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.audio:
        audio_path = Path(args.audio)
        if not audio_path.exists():
            print(f"音频不存在: {audio_path}")
            return 2
    else:
        audio_path = out_dir / "tts_input.wav"
        print(f"\n合成语音  : Kokoro {args.voice} → {audio_path.name}")
        tts_audio(args.text, audio_path, args.voice)
    print(f"音频      : {audio_path.name}")

    sr = cfg.audio.sample_rate
    audio = load_audio(audio_path, args.seconds, sr)
    print(f"输入      : {len(audio) / sr:.2f}s @ {sr}Hz")

    # ---------------- 选 mode ----------------
    mode = args.mode
    if mode == "auto":
        mode = "face" if svc.face_box is not None else "roi"
        print(f"自动选择  : {mode}"
              f"{'（没有整脸框，只能退回嘴部 ROI）' if mode == 'roi' else ''}")
    if mode in ("face", "ab") and svc.face_box is None:
        print("\n! 底图没有整脸框，无法走 face 路径。"
              "\n  先用写实底图跑：scripts/prepare_portrait.py --input <图> "
              "--output data/figure/portrait.jpg")
        return 2

    modes = ["face", "roi"] if args.mode == "ab" else [mode]
    results = []
    frame_bank = {}
    for m in modes:
        print(f"\n--- 推理（{m}）---")
        frames, mouth_seq, energies, infer_ms, base_roi, wall, peak = run_sequence(
            svc, audio, sr, cfg.video.fps, m)
        if not frames:
            print("没有生成任何帧")
            return 2
        res = summarize(m, frames, mouth_seq, energies, infer_ms, base_roi, wall, peak)
        results.append(res)
        frame_bank[m] = frames

        print(f"帧数            : {res['frames']}")
        print(f"总耗时          : {res['wall_s']}s  →  {res['fps_actual']} fps")
        print(f"首帧（含 CUDA 初始化）: {res['first_infer_ms']}ms")
        print(f"稳态推理耗时    : 均值 {res['steady_mean_ms']}ms  P95 {res['steady_p95_ms']}ms")
        print(f"显存峰值        : {res['peak_mem_mib']} MiB")
        print(f"嘴部帧间差异    : 均值 {res['roi_diff_mean']}  最大 {res['roi_diff_max']}")
        print(f"嘴部 vs 底图差异: 均值 {res['vs_base_mean']}  最大 {res['vs_base_max']}")
        print(f"差异~音频能量   : 相关系数 {res['corr_energy']}")
        print(f"[{'OK' if res['ok_motion'] else 'FAIL'}] 嘴部在动"
              f"   [{'OK' if res['ok_changed'] else 'FAIL'}] 改写了像素"
              f"   [{'OK' if res['ok_corr'] else 'WARN'}] 与声音相关")

        video = out_dir / f"wav2lip_{m}.mp4"
        write_video(frames, cfg.video.fps, cfg, video, audio_path)
        print(f"成片            : {video}")
        if args.save_frames:
            strip = out_dir / f"mouth_strip_{m}.png"
            mouth_strip(frames, svc.mouth_box, cfg.video.fps, strip)
            print(f"嘴部拼图        : {strip}")

    if args.mode == "ab":
        sheet = out_dir / "_ab_face_vs_roi.png"
        ab_sheet(frame_bank["face"], frame_bank["roi"], svc.mouth_box, sheet)
        print(f"\nA/B 对比图      : {sheet}")

    (out_dir / "report.json").write_text(
        json.dumps({"portrait": str(cfg.avatar.portrait),
                    "face_box": svc.face_box, "mouth_box": svc.mouth_box,
                    "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(f"报告            : {out_dir / 'report.json'}")

    return 0 if all(r["ok_motion"] and r["ok_changed"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
