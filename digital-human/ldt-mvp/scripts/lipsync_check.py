"""口型同步验证：生成一段"节奏已知"的合成语音，驱动头像，输出带时间戳的对比视频。

它检验的不是"像不像"，而是**嘴在第几秒开始动、和声音差多少**。

原理
----
合成语音是一串固定节奏的"音节"（每 0.5 秒一个能量包），口型驱动的输出
应当在同一时刻出现嘴部变化。逐帧计算嘴部区域与底图的像素差异，
得到"嘴动强度曲线"，与音频能量曲线做互相关，峰值的偏移量就是**口型延迟**。

输出
----
    out/lipsync_check.mp4    左上角有毫秒计时器，可直接目测
    out/lipsync_check.csv    每帧：帧号 / 时间 / 音频能量 / 嘴动强度
结果表：口型延迟、最大偏移、静音段是否误动

用法
----
    # 有 GPU + 权重时（真实链路）
    python scripts/lipsync_check.py --portrait data/figure/portrait.jpg

    # 无权重时（验证时间轴逻辑本身，用"嘴动强度=音频能量"替代模型）
    python scripts/lipsync_check.py --portrait data/figure/portrait.jpg --fake-engine
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from libs.face_roi import fallback_mouth_box, locate_mouth  # noqa: E402
from libs.packets import AudioPacket  # noqa: E402
from libs.speech_timeline import SpeechTimeline  # noqa: E402

SR = 48000


# ---------------------------------------------------------------- 合成底图
def synth_portrait(w: int = 1280, h: int = 720) -> np.ndarray:
    """没有本人照片时造一张"假人"：脸是椭圆，嘴是横向椭圆。

    它足够让口型管线跑起来并观察"嘴区像素差异"随时间的变化，
    但显然不能用来判断"像不像自己"。验证时间轴时完全够用。
    """
    import cv2

    img = np.full((h, w, 3), 40, dtype="uint8")
    # 背景渐变，避免纯色导致边缘检测等指标失真
    for y in range(h):
        img[y, :] = (40 + y // 12, 42 + y // 14, 48 + y // 10)

    cx, cy = w // 2, int(h * 0.46)
    fw, fh = int(w * 0.30), int(h * 0.56)
    cv2.ellipse(img, (cx, cy), (fw // 2, fh // 2), 0, 0, 360, (168, 186, 208), -1)   # 脸
    cv2.ellipse(img, (cx - fw // 7, cy - fh // 8), (fw // 14, fh // 22), 0, 0, 360, (60, 60, 60), -1)
    cv2.ellipse(img, (cx + fw // 7, cy - fh // 8), (fw // 14, fh // 22), 0, 0, 360, (60, 60, 60), -1)
    # 嘴：固定在脸的 0.30 高度处，和 fallback_mouth_box 的几何假设一致
    my = cy + int(fh * 0.22)
    cv2.ellipse(img, (cx, my), (int(fw * 0.30), int(fh * 0.055)), 0, 0, 360, (70, 70, 150), -1)
    cv2.ellipse(img, (cx, my), (int(fw * 0.22), int(fh * 0.018)), 0, 0, 360, (40, 40, 90), -1)
    return img


# ---------------------------------------------------------------- 合成语音
def make_speech(seconds: float, sr: int = SR, step: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    """固定节奏的音节串：每 step 秒一个 120ms 的能量包。

    返回 (波形, 逐采样包络)。包络用于事后对齐——它是"标准答案"。
    """
    n = int(seconds * sr)
    wave = np.zeros(n, dtype="float32")
    env = np.zeros(n, dtype="float32")
    t = 0.0
    i = 0
    while t < seconds:
        start = int(t * sr)
        dur = int(0.12 * sr)
        end = min(n, start + dur)
        seg = np.hanning(end - start).astype("float32")
        f0 = 120 + 40 * (i % 3)                   # 三个音高轮换，模拟不同元音
        tt = np.arange(end - start) / sr
        tone = 0.35 * np.sin(2 * np.pi * f0 * tt) + 0.15 * np.sin(2 * np.pi * 2 * f0 * tt)
        wave[start:end] += (seg * tone).astype("float32")
        env[start:end] = seg
        t += step
        i += 1
    return wave, env


def as_blocks(wave: np.ndarray, block_ms: int, sr: int = SR) -> list[AudioPacket]:
    """切成"带 pts 的音频块"，模拟 TTS 流式产出。"""
    n = int(sr * block_ms / 1000)
    out = []
    for i in range(0, len(wave), n):
        out.append(AudioPacket(
            pts_ns=int(i / sr * 1e9),
            seq=i // n + 1,
            sample_rate=sr,
            channels=1,
            samples=wave[i:i + n],
        ))
    return out


# ---------------------------------------------------------------- 假模型
class FakeEngine:
    """没有 Wav2Lip 权重时用它：把音频包络直接画成"嘴张开程度"。

    这样验证的是时间轴 + 合成管线，而不是模型本身。
    嘴部图 = 底图 ROI 上下拉伸，拉伸量与能量成正比。
    """

    ready = True

    def __init__(self) -> None:
        self.last_energy = 0.0

    def infer(self, audio_block, sample_rate, mouth_roi=None):
        e = float(np.sqrt(np.mean(np.square(audio_block)) + 1e-12))
        self.last_energy = e
        if mouth_roi is None:
            return None
        import cv2

        h, w = mouth_roi.shape[:2]
        # 张开量 0–1 → 纵向拉伸 1.0–1.18 倍，等价于"张嘴"
        k = min(1.0, e / 0.25)
        new_h = int(h * (1.0 + 0.18 * k))
        stretched = cv2.resize(mouth_roi, (w, new_h), interpolation=cv2.INTER_LINEAR)
        y0 = max(0, (new_h - h) // 2)
        return stretched[y0:y0 + h, :]


# ---------------------------------------------------------------- 主流程
def run(portrait: str, fake: bool, seconds: float, fps: int, block_ms: int,
        out_dir: Path, engine_name: str, use_cache: bool = True) -> dict:
    import cv2

    out_dir.mkdir(parents=True, exist_ok=True)
    H, W = 720, 1280

    frame = None
    if portrait:
        frame = cv2.imread(portrait, cv2.IMREAD_COLOR)
    if frame is None:
        print(f"! 没有可用的底图（{portrait or '未指定'}），改用合成人像。"
              f"\n  口型延迟结论不受影响，但无法判断像不像本人。")
        frame = synth_portrait(W, H)
        use_cache = False
    frame = cv2.resize(frame, (W, H), interpolation=cv2.INTER_AREA)

    # 嘴部 ROI：与 AvatarService 完全同一套逻辑，否则验证结论对不上线上
    roi = locate_mouth(frame, cache_key="lipsync", use_cache=use_cache)
    mb = roi.box
    print(f"嘴部 ROI = {mb}（来源 {roi.source}）")
    for wm in roi.warnings:
        print(f"  ! {wm}")

    if fake:
        engine = FakeEngine()
    else:
        from services.avatar.wav2lip import Wav2LipEngine
        engine = Wav2LipEngine(f"models/avatar/{engine_name}.pth")
        if not getattr(engine, "ready", False):
            print("! Wav2Lip 权重不可用，自动退回假模型（只验证时间轴）\n"
                  f"  {getattr(engine, 'log_hint', '')}")
            fake = True
            engine = FakeEngine()

    wave, env = make_speech(seconds)
    blocks = as_blocks(wave, block_ms)

    tl = SpeechTimeline(SR, max_seconds=seconds + 2)
    # 模拟"音频立刻送声卡"：这里直接按块顺序推进播放时刻。
    # 关键：一次性把所有块灌进去（模拟 TTS 攒了一整句），
    # 若实现有"嘴等音频"的缺陷，延迟会等于整句时长。
    for b in blocks:
        tl.push(b)

    writer = None
    rows = []
    n_per_frame = int(SR / fps)
    t0 = 0
    bio = None
    try:
        import imageio.v2 as imageio
        writer = imageio.get_writer(str(out_dir / "lipsync_check.mp4"), fps=fps, macro_block_size=8)
    except Exception:
        writer = None

    for fi in range(int(seconds * fps)):
        play_ns = int(fi / fps * 1e9)
        chunk, cov = tl.sample(play_ns, n_per_frame)
        energy = float(np.sqrt(np.mean(np.square(chunk)) + 1e-12))

        out = frame.copy()
        if cov >= 0.15:
            roi = frame[mb[1]:mb[1] + mb[3], mb[0]:mb[0] + mb[2]]
            patch = engine.infer(chunk, SR, mouth_roi=roi)
            if patch is not None:
                patch = cv2.resize(patch, (mb[2], mb[3]))
                mask = np.zeros((mb[3], mb[2]), dtype="float32")
                cv2.ellipse(mask, (mb[2] // 2, mb[3] // 2),
                            (int(mb[2] * 0.46), int(mb[3] * 0.46)), 0, 0, 360, 1.0, -1)
                mask = cv2.GaussianBlur(mask, (0, 0), sigmaX=max(2, mb[2] // 10))[..., None]
                a = out[mb[1]:mb[1] + mb[3], mb[0]:mb[0] + mb[2]].astype("float32")
                out[mb[1]:mb[1] + mb[3], mb[0]:mb[0] + mb[2]] = (
                    a * (1 - mask) + patch.astype("float32") * mask).clip(0, 255).astype("uint8")

        # 嘴动强度：ROI 与底图的差异均值
        diff = float(np.abs(out[mb[1]:mb[1] + mb[3], mb[0]:mb[0] + mb[2]].astype("int16")
                            - frame[mb[1]:mb[1] + mb[3], mb[0]:mb[0] + mb[2]].astype("int16")).mean())

        ms = int(fi / fps * 1000)
        cv2.rectangle(out, (0, 0), (300, 46), (0, 0, 0), -1)
        cv2.putText(out, f"{ms:6d} ms", (10, 34), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 0), 2)
        # 音频能量条：绿色越长代表越响
        cv2.rectangle(out, (310, 12), (310 + int(200 * min(1, energy / 0.25)), 34), (0, 200, 0), -1)

        rows.append((fi, round(fi / fps, 3), round(energy, 4), round(diff, 3)))
        if writer is not None:
            writer.append_data(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
        if fi % 15 == 0:
            tl.trim_before(play_ns)

    if writer is not None:
        writer.close()

    with open(out_dir / "lipsync_check.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["frame", "time_s", "audio_rms", "mouth_diff"])
        w.writerows(rows)

    return analyze(rows, fps)


def analyze(rows, fps: int = 30) -> dict:
    """互相关求口型延迟。

    做法：把"嘴动强度"曲线相对"音频能量"曲线平移，平移多少帧时两者最像，
    那个量就是口型相对声音的错位。

    符号约定（容易搞反，这里写死）
    ----------------------------
    `np.roll(m, lag)` 把 m 向右搬 lag 格。m 被搬向"更晚的时刻"去和 e 对齐，
    说明 m 的响应本来出现得更**早**。所以：

        lag_ms > 0  →  嘴比声音早（嘴抢拍）
        lag_ms < 0  →  嘴比声音晚（嘴慢，最常见）

    绝对值才是"错位量"，判定只看绝对值。
    """
    e = np.array([r[2] for r in rows])
    m = np.array([r[3] for r in rows])
    if e.std() < 1e-6 or m.std() < 1e-6:
        return {"lag_frames": 0, "lag_ms": 0.0, "corr": 0.0, "fps": fps,
                "note": "曲线无变化，可能模型未生效（权重缺失？）"}

    def corr(a, b):
        a = (a - a.mean()) / (a.std() + 1e-9)
        b = (b - b.mean()) / (b.std() + 1e-9)
        return float((a * b).mean())

    best_lag, best_c = 0, -2.0
    for lag in range(-30, 31):        # ±30 帧（30fps 下 ±1 秒）
        shift = np.roll(m, lag)
        c = corr(e, shift)
        if c > best_c:
            best_lag, best_c = lag, c

    lag_ms = round(best_lag / fps * 1000, 1)
    return {
        "lag_frames": best_lag,
        "lag_ms": lag_ms,
        "direction": "嘴抢拍" if lag_ms > 10 else ("嘴慢" if lag_ms < -10 else "同步"),
        "corr": round(best_c, 3),
        "fps": fps,
        "silent_motion": round(float(m[e < 0.01].mean()) if (e < 0.01).any() else 0.0, 3),
        "speech_motion": round(float(m[e > 0.05].mean()) if (e > 0.05).any() else 0.0, 3),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--portrait", default="data/figure/portrait.jpg",
                    help="人像底图；缺失时自动用合成人像（只验证时间轴）")
    ap.add_argument("--fake-engine", action="store_true", help="无权重时验证时间轴逻辑")
    ap.add_argument("--engine", default="wav2lip", choices=["wav2lip"])
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--block-ms", type=int, default=400,
                    help="音频块长；设大以模拟 TTS 攒句子（验证会不会因积压而嘴慢）")
    ap.add_argument("--out", default="out")
    args = ap.parse_args()

    r = run(args.portrait, args.fake_engine, args.seconds, args.fps, args.block_ms,
            Path(args.out), args.engine)

    lag = abs(r["lag_ms"])
    ok = lag <= 40 and r["corr"] > 0.5
    print(f"\n### 口型同步检查（{'假模型' if args.fake_engine else args.engine}，"
          f"块长 {args.block_ms}ms，{args.fps}fps）\n")
    print("| 指标 | 数值 | 判定 |")
    print("|---|---|---|")
    print(f"| 口型错位 | {r['lag_ms']} ms（{r['lag_frames']} 帧，{r.get('direction', '—')}） | "
          f"{'✅' if lag <= 40 else '❌ 超过 40ms'} |")
    print(f"| 音画相关系数 | {r['corr']} | {'✅' if r['corr'] > 0.5 else '❌ 关联弱'} |")
    print(f"| 说话时嘴动强度 | {r.get('speech_motion')} | — |")
    print(f"| 静音时嘴动强度 | {r.get('silent_motion')} | "
          f"{'✅ 应接近 0' if r.get('silent_motion', 9) < 0.5 else '❌ 静音时乱动'} |")
    if r.get("note"):
        print(f"\n> {r['note']}")
    print(f"\n对比视频：{args.out}/lipsync_check.mp4（左上角毫秒计时器可直接目测）")
    print(f"逐帧数据：{args.out}/lipsync_check.csv\n")
    if not ok:
        print("排查顺序：")
        print("  1) 块长改 10ms 重跑——若延迟随之减少，说明实现仍在\"按到达顺序消费\"")
        print("  2) 若静音时嘴动强度不接近 0，说明 mel 补零而非 edge-pad")
        print("  3) 若相关系数很低但延迟正常，多半是底图嘴部 ROI 位置错了\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
