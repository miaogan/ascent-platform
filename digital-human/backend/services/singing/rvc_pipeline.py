"""RVC 唱歌流水线——把"一首歌 → 目标音色翻唱成品"的全流程沉淀成可复用函数。

流程（与手工跑通的全曲版一致）：
    1. separate_vocals   karaoke 人声分离：任意歌曲 → 干声 + 伴奏
    2. noise_gate        噪声门：用干声包络当门控，压掉 RVC 在静音段合成的电流声
    3. clean_accompaniment  mid/side 净化：mid×0.18 压掉伴奏里残留的原唱
    4. align_loudness    响度对齐：以原干声为基准，只对有声音段算增益
    5. mix               混音 + 压限 → 成品

设计取舍：
    - 人声分离属 SoulX-Singer 生态（VocalSeparator），与 RVC 推理分属两个
      conda 环境（soulxsinger / rvc）。因此分离默认走**子进程**调用，
      环境路径由 cfg 注入；引擎内部不直接 import，避免环境污染。
    - 噪声门 / 净化 / 响度对齐 / 混音 是纯 numpy/scipy，与引擎同进程。
    - RVC 推理（VC 类）在 rvc_pipeline 之外的引擎里做，这里只管前/后处理。
"""
from __future__ import annotations

import os
import subprocess
import sys

import numpy as np


# --------------------------------------------------------------------------- #
# 工具
# --------------------------------------------------------------------------- #
def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.asarray(x, dtype=np.float64) ** 2)) + 1e-9)


# --------------------------------------------------------------------------- #
# 1. 人声分离（子进程，SoulX karaoke 模型）
# --------------------------------------------------------------------------- #
_SEP_CHILD = r'''
import sys, os
REPO = sys.argv[1]
sys.path.insert(0, REPO); os.chdir(REPO)
import numpy as np, soundfile as sf
from preprocess.tools.vocal_separation.model import VocalSeparator
PRE = os.path.join(REPO, "pretrained_models", "SoulX-Singer-Preprocess")
src, out_voc, out_acc = sys.argv[2], sys.argv[3], sys.argv[4]
m = VocalSeparator(
    sep_model_path=os.path.join(PRE, "mel-band-roformer-karaoke", "mel_band_roformer_karaoke_becruily.ckpt"),
    sep_config_path=os.path.join(PRE, "mel-band-roformer-karaoke", "config_karaoke_becruily.yaml"),
    der_model_path=os.path.join(PRE, "dereverb_mel_band_roformer", "dereverb_mel_band_roformer_anvuew_sdr_19.1729.ckpt"),
    der_config_path=os.path.join(PRE, "dereverb_mel_band_roformer", "dereverb_mel_band_roformer_anvuew.yaml"),
    use_der=False, device="cuda", chunk_length_sec=5,
)
out = m.process(src)
voc = np.asarray(out.vocals_dereverbed); acc = np.asarray(out.accompaniment)
if voc.ndim == 1: voc = voc[None, :]
if acc.ndim == 1: acc = acc[None, :]
sf.write(out_voc, (voc/(np.abs(voc).max()+1e-9)*0.95).T, out.sample_rate)
sf.write(out_acc, (acc/(np.abs(acc).max()+1e-9)*0.95).T, out.sample_rate)
print("SEP_OK sr=%d dur=%.1f" % (out.sample_rate, voc.shape[-1]/out.sample_rate))
'''


def separate_vocals(
    song_path: str,
    out_vocal: str,
    out_accomp: str,
    soulx_repo: str,
    python_exe: str,
    log=None,
) -> None:
    """karaoke 分离：任意歌曲 → 干声 + 伴奏（子进程，soulxsinger 环境）。

    失败抛 RuntimeError；成功会在 out_vocal/out_accomp 落盘 44.1kHz 立体声。
    """
    for p in (song_path, soulx_repo, python_exe):
        if not os.path.exists(p):
            raise RuntimeError(f"分离前置缺失: {p}")
    cmd = [python_exe, "-c", _SEP_CHILD, soulx_repo, song_path, out_vocal, out_accomp]
    if log:
        log.info("[pipeline] 人声分离: %s", os.path.basename(song_path))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0 or not os.path.exists(out_vocal):
        raise RuntimeError(f"人声分离失败: {proc.stdout[-400:]} {proc.stderr[-400:]}")
    if log:
        log.info("[pipeline] 分离完成 -> %s / %s", out_vocal, out_accomp)


# --------------------------------------------------------------------------- #
# 2. 噪声门（压掉 RVC 在静音段合成的电流声）
# --------------------------------------------------------------------------- #
def noise_gate(
    vocal: np.ndarray,
    ref_dry: np.ndarray,
    sr: int,
    thresh: float = 0.01,
    fade_s: float = 0.2,
) -> np.ndarray:
    """用参考干声包络当门控，静音段把 vocal 压到 0（带淡入淡出）。

    vocal    : RVC 合成的人声（mono）
    ref_dry  : 原始干声（mono，静音段应为真 0）
    """
    n = min(len(vocal), len(ref_dry))
    vocal = vocal[:n]
    ref_dry = ref_dry[:n]
    hop, fl = 512, 2048
    env = np.array([_rms(ref_dry[i:i + fl]) for i in range(0, len(ref_dry), hop)])
    gate = (env > thresh).astype(np.float32)
    win = max(int(fade_s * sr / hop), 1)
    kernel = np.ones(win) / win
    gate_s = np.convolve(gate, kernel, mode="same")
    gate_full = np.repeat(gate_s, hop)[:n]
    if len(gate_full) < n:
        gate_full = np.pad(gate_full, (0, n - len(gate_full)))
    return vocal * gate_full, gate_full


# --------------------------------------------------------------------------- #
# 3. mid/side 净化伴奏
# --------------------------------------------------------------------------- #
def clean_accompaniment(accomp: np.ndarray, mid_gain: float = 0.18) -> np.ndarray:
    """mid/side 分解，mid×mid_gain 强衰减（压中置残留原唱），side 全保留。

    accomp : (2, N) 立体声；返回同形状净化后的立体声。
    """
    if accomp.ndim == 1:
        accomp = np.stack([accomp, accomp])
    L, R = accomp[0], accomp[1]
    mid_c = (L + R) * 0.5 * mid_gain
    side = (L - R) * 0.5
    return np.stack([mid_c + side, mid_c - side])


# --------------------------------------------------------------------------- #
# 4. 响度对齐
# --------------------------------------------------------------------------- #
def align_loudness(
    vocal: np.ndarray,
    ref_dry: np.ndarray,
    gate_full: np.ndarray | None = None,
    target_ratio: float = 1.05,
) -> np.ndarray:
    """以原干声为基准对齐响度，只对有声音段算增益。"""
    n = min(len(vocal), len(ref_dry))
    vocal = vocal[:n]
    ref_dry = ref_dry[:n]
    if gate_full is not None:
        voiced = gate_full[:n] > 0.5
    else:
        voiced = np.ones(n, dtype=bool)
    base = _rms(ref_dry[voiced]) if voiced.any() else _rms(ref_dry)
    cur = _rms(vocal[voiced]) if voiced.any() else _rms(vocal)
    gain = base / cur * target_ratio if cur > 1e-6 else 1.0
    return vocal * gain


# --------------------------------------------------------------------------- #
# 5. 低通柔化 + 混音
# --------------------------------------------------------------------------- #
def lowpass(vocal: np.ndarray, sr: int, cutoff: float = 9000.0, order: int = 4) -> np.ndarray:
    from scipy.signal import butter, filtfilt
    b, a = butter(order, cutoff / (sr / 2), btype="low")
    return filtfilt(b, a, vocal)


def mix(
    vocal: np.ndarray,
    accomp_clean: np.ndarray,
    accomp_gain: float = 0.95,
    limit: float = 0.98,
) -> np.ndarray:
    """人声 + 净化伴奏 → 立体声成品（压限）。"""
    if accomp_clean.ndim == 1:
        accomp_clean = np.stack([accomp_clean, accomp_clean])
    n = min(len(vocal), accomp_clean.shape[1])
    out = vocal[:n][np.newaxis, :] + accomp_clean[:, :n] * accomp_gain
    peak = np.abs(out).max()
    if peak > limit:
        out = out * (limit / peak)
    return out
