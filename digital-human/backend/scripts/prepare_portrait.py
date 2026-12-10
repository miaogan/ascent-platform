"""底图预处理：把一张随手拍的照片变成"能驱动"的数字人底图。

为什么必须先做这一步
--------------------
AVATAR 模式的质量上限由底图决定，而不是模型。喂进一张 480p、侧脸、
头顶顶着画框、背后有窗外强光的自拍，Wav2Lip 再强也只能生成一张
"嘴在前面乱动、脸在后面不动"的鬼片。这个脚本一次性把这些问题暴露出来并修好。

它做四件事
----------
1. **检测**：InsightFace 106 点找嘴和人脸框，量化构图是否达标
2. **裁切与缩放**：按"脸部占画面比例"裁到 16:9 并缩放，
   保证嘴部区域在画面里的位置和大小符合驱动模型训练分布的常识
3. **光照校正**：灰世界白平衡 + 强制统一到中性色温，避免输出帧色偏
4. **输出检查清单**：逐项给出 ✅/❌ 与可执行的修改建议

用法
----
    # 预处理一张照片（默认输出 data/figure/portrait.jpg + 缓存）
    python scripts/prepare_portrait.py --input ~/selfie.jpg

    # 零素材模式：不想提供本人照片时，底图用 VRoid 渲染图或生成的动漫形象。
    # InsightFace 检不出动漫脸，所以必须手动给嘴部 ROI（x y w h，像素）。
    python scripts/prepare_portrait.py --input portrait_synthetic.jpg \
        --synthetic --mouth-roi 512 360 128 72

    # 只检查不修改（对已有底图做评估）
    python scripts/prepare_portrait.py --input data/figure/portrait.jpg --check-only

    # 从视频里抽一帧（找最清晰的一帧）
    python scripts/prepare_portrait.py --input ~/video.mp4 --pick-sharpest

    # 生成底图预览（嘴部框画出来，确认位置对不对）
    python scripts/prepare_portrait.py --input ~/selfie.jpg --preview
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from libs.face_roi import (  # noqa: E402
    FaceBox, detect_face, fallback_mouth_box, face_box_from_face,
    mouth_box_from_face, save_cache,
)

# 各分辨率的推荐值：脸宽占画面宽度的理想比例
IDEAL_FACE_W_RATIO = (0.26, 0.34)     # 低于此脸太小，高于此脸部变形明显
MIN_SHORT_SIDE = 720                  # 短边小于此值放大也没意义，记录警告
MIN_FACE_PX = 200                     # 脸宽至少这么多像素，否则 96×96 嘴部 ROI 信息不足


# ---------------------------------------------------------------- 读图
def load_image(path: Path, pick_sharpest: bool, max_frames: int = 120) -> np.ndarray:
    """读图；视频则抽帧挑最清晰的一帧（拉普拉斯方差最大）。"""
    import cv2

    if path.suffix.lower() not in {".mp4", ".mov", ".avi", ".mkv", ".webm"}:
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            raise FileNotFoundError(f"读不到图片: {path}")
        return img

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise FileNotFoundError(f"读不到视频: {path}")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, total // max_frames) if total else 1

    best, best_score = None, -1.0
    idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step == 0:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            # 拉普拉斯方差：越大越清晰
            score = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            if score > best_score:
                best, best_score = frame, score
        idx += 1
    cap.release()
    if best is None:
        raise RuntimeError(f"视频里没抽到帧: {path}")
    print(f"  从 {idx} 帧中挑出最清晰的一帧（清晰度 {best_score:.0f}）")
    return best


# ---------------------------------------------------------------- 修图
def gray_world_white_balance(img: np.ndarray, strength: float = 0.8) -> np.ndarray:
    """灰世界白平衡：假设画面平均是灰的，按通道均值拉平。

    strength=0.8 而不是 1.0，是因为人像照里背景常是纯色墙，
    全量校正会把肤色拉成病态。留一点原色更安全。
    """
    f = img.astype("float32")
    means = f.reshape(-1, 3).mean(axis=0) + 1e-6
    target = means.mean()
    gain = (target / means) ** strength
    return np.clip(f * gain, 0, 255).astype("uint8")


def crop_to_aspect(img: np.ndarray, aspect: float, face: FaceBox | None) -> np.ndarray:
    """按 aspect 裁切，尽量让人脸居中偏上（留出头顶空间）。"""
    h, w = img.shape[:2]
    cur = w / h
    if abs(cur - aspect) < 1e-3:
        return img

    if cur > aspect:                     # 太宽 → 裁左右
        new_w = int(round(h * aspect))
        cx = int((face.x + face.w / 2) * w) if face else w // 2
        x0 = min(max(0, cx - new_w // 2), w - new_w)
        return img[:, x0:x0 + new_w]

    new_h = int(round(w / aspect))       # 太高 → 裁上下
    if face:
        # 人脸中心放在画面上 45% 处（头顶留白多一点，符合人像习惯）
        cy = int((face.y + face.h / 2) * h)
        y0 = min(max(0, cy - int(new_h * 0.45)), h - new_h)
    else:
        y0 = max(0, (h - new_h) // 2)
    return img[y0:y0 + new_h, :]


def fit_face_ratio(img: np.ndarray, face: FaceBox | None, target: float) -> tuple[np.ndarray, float]:
    """把人脸宽度调到目标占比：裁掉多余背景，或者给脸太小的情况留原样。"""
    if face is None or face.w <= 0:
        return img, 1.0
    h, w = img.shape[:2]
    desired_w = int(face.w * w / target)
    if desired_w >= w:
        return img, 1.0                       # 脸已经够小，不做放大（放大只会变糊）
    scale = desired_w / w
    cx = int((face.x + face.w / 2) * w)
    cy = int((face.y + face.h / 2) * h)
    nw, nh = int(w * scale), int(h * scale)
    x0 = min(max(0, cx - nw // 2), w - nw)
    y0 = min(max(0, cy - int(nh * 0.45)), h - nh)
    return img[y0:y0 + nh, x0:x0 + nw], scale


# ---------------------------------------------------------------- 检查
def inspect(img: np.ndarray, target_size: tuple[int, int],
            model_root: str = "models/face",
            providers: list[str] | None = None) -> dict:
    """核心检查：返回指标 + 逐条建议。"""
    import cv2

    h, w = img.shape[:2]
    res: dict = {"width": w, "height": h, "items": []}

    def item(name: str, ok: bool, detail: str, fix: str = "") -> None:
        res["items"].append({"name": name, "ok": ok, "detail": detail, "fix": fix})

    # 1) 分辨率
    short = min(w, h)
    item("分辨率", short >= MIN_SHORT_SIDE,
         f"{w}×{h}（短边 {short}）",
         "" if short >= MIN_SHORT_SIDE else f"短边 <{MIN_SHORT_SIDE}，嘴部 ROI 会糊；换原图或重拍")

    # 2) 清晰度
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    res["sharpness"] = sharp
    item("清晰度", sharp >= 80, f"拉普拉斯方差 {sharp:.0f}（阈值 80）",
         "" if sharp >= 80 else "照片偏糊：对焦不准或压缩过度，口型会跟着糊")

    # 3) 人脸
    face_obj = None
    try:
        face_obj = detect_face(img, model_root, providers)
    except Exception as e:      # noqa: BLE001
        item("人脸检测", False, f"检测器不可用（{e}）", "pip install insightface onnxruntime-gpu")
        res["face"] = None
    if face_obj is not None:
        face = face_box_from_face(face_obj, w, h)
        mouth = mouth_box_from_face(face_obj)
        res["face"], res["mouth"] = face, mouth

        item("人脸数量", True, "检测到人脸")
        fw_px = face.w * w
        item("脸宽像素", fw_px >= MIN_FACE_PX, f"{fw_px:.0f}px（阈值 {MIN_FACE_PX}）",
             "" if fw_px >= MIN_FACE_PX else "脸太小：靠近拍或裁掉多余背景")

        lo, hi = IDEAL_FACE_W_RATIO
        item("脸宽占比", lo <= face.w <= hi, f"{face.w:.0%}（建议 {lo:.0%}–{hi:.0%}）",
             "" if lo <= face.w <= hi else ("脸太大：退后拍或把画面缩到 16:9 更宽的取景"
                                            if face.w > hi else "脸偏小：靠近拍或裁紧一点"))

        # 4) 姿态
        item("正脸角度", abs(face.yaw) <= 15, f"yaw {face.yaw:+.0f}° / pitch {face.pitch:+.0f}°",
             "" if abs(face.yaw) <= 15 else "侧脸超过 15°：口型会和真实嘴形对不上，请用正面照")
        item("头部倾斜", abs(face.roll) <= 10, f"roll {face.roll:+.0f}°",
             "" if abs(face.roll) <= 10 else "头歪了：正过来重拍")

        # 5) 眼睛可见（闭眼/墨镜/刘海遮眼 → 表情死板）
        lmk = face_obj.landmark_2d_106
        item("关键点完整", len(lmk) >= 72, f"{len(lmk)} 点",
             "" if len(lmk) >= 72 else "关键点不足，检测可能失败")

        # 6) 嘴框贴边
        mx, my, mw, mh = mouth
        margin = min(mx, my, w - (mx + mw), h - (my + mh))
        item("嘴部留白", margin >= 12, f"最小边距 {margin}px",
             "" if margin >= 12 else "嘴贴着画框边缘：融合时会被裁，重新构图留白")

        # 7) 曝光
    # 曝光单独测（与人脸无关）
    mean_v = float(gray.mean())
    item("曝光", 90 <= mean_v <= 185, f"平均亮度 {mean_v:.0f}（建议 90–185）",
         "" if 90 <= mean_v <= 185 else ("偏暗：补光" if mean_v < 90 else "偏亮：减曝光，高光过曝会丢细节"))
    clip = float((gray >= 250).mean())
    item("高光溢出", clip <= 0.03, f"过曝像素 {clip:.1%}（阈值 3%）",
         "" if clip <= 0.03 else "过曝面积大：窗光/闪光灯直打，换个角度")

    # 8) 色温
    f32 = img.astype("float32").reshape(-1, 3)
    b, g, r = f32.mean(axis=0) + 1e-6
    warm = float(r / b)
    item("色温", 0.75 <= warm <= 1.35, f"R/B 比 {warm:.2f}（建议 0.75–1.35）",
         "" if 0.75 <= warm <= 1.35 else ("偏冷/偏蓝" if warm < 0.75 else "偏暖/偏黄，建议做一次白平衡"))

    # 9) 背景复杂度（边缘能量越高越花，融合时越容易露馅）
    edges = cv2.Canny(gray, 60, 180)
    edge_ratio = float((edges > 0).mean())
    item("背景简洁", edge_ratio <= 0.08, f"边缘密度 {edge_ratio:.1%}（阈值 8%）",
         "" if edge_ratio <= 0.08 else "背景太花：换纯色墙，换脸/口型素材里背景会一起动，很出戏")

    res["items"].append({
        "name": "目标输出", "ok": True,
        "detail": f"{target_size[0]}×{target_size[1]}", "fix": "",
    })
    res["score"] = sum(1 for it in res["items"] if it["ok"]) / len(res["items"])
    return res


# ---------------------------------------------------------------- 预览
def draw_preview(img: np.ndarray, mouth, face) -> np.ndarray:
    import cv2

    out = img.copy()
    if face is not None:
        h, w = out.shape[:2]
        x, y = int(face.x * w), int(face.y * h)
        x2, y2 = int((face.x + face.w) * w), int((face.y + face.h) * h)
        cv2.rectangle(out, (x, y), (x2, y2), (255, 160, 0), 2)
        cv2.putText(out, "face", (x + 4, max(16, y - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 160, 0), 2)
    if mouth:
        mx, my, mw, mh = mouth
        cv2.rectangle(out, (mx, my), (mx + mw, my + mh), (0, 220, 0), 2)
        cv2.putText(out, "mouth", (mx + 4, max(16, my - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 220, 0), 2)
        # 椭圆融合区提示
        cv2.ellipse(out, (mx + mw // 2, my + mh // 2),
                    (int(mw * 0.46), int(mh * 0.46)), 0, 0, 360, (0, 255, 255), 1)
    out = cv2.resize(out, (out.shape[1] // 2, out.shape[0] // 2))
    return out


# ---------------------------------------------------------------- 主流程
def run(args) -> int:
    import cv2

    src = Path(args.input)
    print(f"\n=== 底图预处理：{src} ===\n")
    img = load_image(src, args.pick_sharpest)
    print(f"  原始尺寸 {img.shape[1]}×{img.shape[0]}")

    W, H = args.width, args.height

    # ---- 零素材模式：跳过 InsightFace，只做缩放 + ROI 缓存 ----
    if args.synthetic:
        if not args.mouth_roi:
            print("错误：--synthetic 必须配 --mouth-roi X Y W H（像素，原图坐标系）")
            return 2
        x, y, w, h = args.mouth_roi
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > img.shape[1] or y + h > img.shape[0]:
            print(f"错误：--mouth-roi {(x, y, w, h)} 超出原图 {img.shape[1]}×{img.shape[0]}")
            return 2

        sx, sy = W / img.shape[1], H / img.shape[0]
        img = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA if
                         img.shape[1] > W else cv2.INTER_CUBIC)
        if args.white_balance:
            img = gray_world_white_balance(img)
            print("  已做灰世界白平衡（synthetic）")
        roi = (int(x * sx), int(y * sy), int(w * sx), int(h * sy))
        print(f"  synthetic 模式：跳过人脸检测，ROI 原图→输出 "
              f"{(x, y, w, h)} → {roi}")

        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_path), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
        print(f"\n底图 → {out_path}")

        cache_key = "synthetic" if (args.synthetic and args.cache_key == "portrait") else args.cache_key
        cache = Path(args.cache_dir) / f"mouth_cache_{cache_key}.json"
        save_cache(cache, W, H, roi, None)
        print(f"嘴部缓存 → {cache}  (mouth={roi})")

        if args.preview:
            pv = draw_preview(img, roi, None)
            pv_path = out_path.with_name(out_path.stem + "_preview.jpg")
            cv2.imwrite(str(pv_path), pv, [cv2.IMWRITE_JPEG_QUALITY, 92])
            print(f"预览图 → {pv_path}（绿框=嘴部驱动区，黄椭圆=融合羽化区）")

        print("\n下一步：")
        print("  1) python scripts/lipsync_check.py --fake-engine     # 先验证时间轴（不看模型）")
        print("  2) 放入 Wav2Lip 权重后：python scripts/lipsync_check.py   # 验证真实口型")
        print("  3) python -m services.supervisor --config configs/default.yaml\n")
        return 0

    # 1) 先在原图上检测，拿到人脸位置用于构图裁切
    face = None
    try:
        f = detect_face(img, args.model_root)
        if f is not None:
            face = face_box_from_face(f, img.shape[1], img.shape[0])
    except Exception as e:      # noqa: BLE001
        print(f"  ! 人脸检测器不可用（{e}），将跳过构图优化")
        if not args.check_only:
            print("    安装：pip install insightface onnxruntime-gpu")

    # 2) 构图：先调脸占比，再裁到目标宽高比
    if not args.check_only and face is not None:
        img, scale = fit_face_ratio(img, face, args.face_ratio)
        if scale < 1.0:
            print(f"  裁切以调整脸占比（缩放 {scale:.2f}）")
        face = None      # 裁切后位置失效，重新检测

    if not args.check_only:
        img = crop_to_aspect(img, W / H, face)
        img = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA if
                         img.shape[1] > W else cv2.INTER_CUBIC)
        if args.white_balance:
            img = gray_world_white_balance(img)
            print("  已做灰世界白平衡")
        if args.sharpen:
            blur = cv2.GaussianBlur(img, (0, 0), 1.2)
            img = cv2.addWeighted(img, 1.5, blur, -0.5, 0)
            print("  已锐化")
        print(f"  处理后尺寸 {img.shape[1]}×{img.shape[0]}")

    # 3) 检查清单
    res = inspect(img, (W, H), args.model_root)
    print("\n### 检查清单\n")
    print("| 项目 | 结果 | 实测 | 建议 |")
    print("|---|---|---|---|")
    for it in res["items"]:
        print(f"| {it['name']} | {'✅' if it['ok'] else '❌'} | {it['detail']} | {it['fix'] or '—'} |")
    print(f"\n通过率 **{res['score']:.0%}**（{sum(1 for i in res['items'] if i['ok'])}/{len(res['items'])}）")

    mouth = res.get("mouth")
    face_b = res.get("face")

    fails = [i for i in res["items"] if not i["ok"]]
    if fails:
        print("\n### 需要处理的问题\n")
        for i, it in enumerate(fails, 1):
            print(f"{i}. **{it['name']}** —— {it['fix'] or it['detail']}")
    else:
        print("\n全部通过，这张底图可以直接用于口型驱动。")
        print("> 注意：口型驱动只动嘴，眼睛和身体不会动。要更自然的表情，"
              "需要 LivePortrait 这类\"驱动视频\"方案（见 ../docs/research/digital-twin-roadmap.md）。")

    if args.check_only:
        print("\n（--check-only：未写入任何文件）")
        return 0 if res["score"] >= 0.8 else 1

    # 4) 落盘
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    print(f"\n底图 → {out_path}")

    # 5) 缓存嘴部 ROI（与 AvatarService 共用格式）
    if mouth is not None:
        cache = Path(args.cache_dir) / f"mouth_cache_{args.cache_key}.json"
        save_cache(cache, img.shape[1], img.shape[0], mouth, face_b)
        print(f"嘴部缓存 → {cache}  (mouth={mouth})")
    else:
        fb = fallback_mouth_box(img.shape[1], img.shape[0])
        cache = Path(args.cache_dir) / f"mouth_cache_{args.cache_key}.json"
        save_cache(cache, img.shape[1], img.shape[0], fb, None)
        print(f"! 未检测到人脸，写入几何估计的嘴部框 {fb}（口型位置可能偏，仅供跑通）")

    # 6) 预览图
    if args.preview:
        pv = draw_preview(img, mouth, face_b)
        pv_path = out_path.with_name(out_path.stem + "_preview.jpg")
        cv2.imwrite(str(pv_path), pv, [cv2.IMWRITE_JPEG_QUALITY, 92])
        print(f"预览图 → {pv_path}（绿框=嘴部驱动区，黄椭圆=融合羽化区）")

    print("\n下一步：")
    print("  1) python scripts/lipsync_check.py --fake-engine     # 先验证时间轴（不看模型）")
    print("  2) 放入 Wav2Lip 权重后：python scripts/lipsync_check.py   # 验证真实口型")
    print("  3) python -m services.supervisor --config configs/default.yaml\n")
    return 0 if res["score"] >= 0.6 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="底图预处理与检查")
    ap.add_argument("--input", "-i", required=True, help="照片或视频路径")
    ap.add_argument("--output", "-o", default="data/figure/portrait.jpg")
    ap.add_argument("--synthetic", action="store_true",
                    help="零素材模式：底图不是真人照片，跳过 InsightFace，用 --mouth-roi")
    ap.add_argument("--mouth-roi", nargs=4, type=int, metavar=("X", "Y", "W", "H"),
                    help="synthetic 模式的嘴部 ROI，像素坐标")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--face-ratio", type=float, default=0.30,
                    help="希望人脸宽度占画面宽度的比例（默认 0.30）")
    ap.add_argument("--pick-sharpest", action="store_true", help="输入是视频时抽最清晰一帧")
    ap.add_argument("--white-balance", action="store_true", default=True)
    ap.add_argument("--no-white-balance", dest="white_balance", action="store_false")
    ap.add_argument("--sharpen", action="store_true", help="轻度锐化（压缩过的照片可开）")
    ap.add_argument("--check-only", action="store_true", help="只评估不修改")
    ap.add_argument("--preview", action="store_true", help="输出画了框的预览图")
    ap.add_argument("--cache-dir", default="data/figure")
    ap.add_argument("--cache-key", default="portrait")
    ap.add_argument("--model-root", default="models/face",
                    help="InsightFace 模型目录（buffalo_l 所在处，相对 backend/）")
    return run(ap.parse_args())


if __name__ == "__main__":
    sys.exit(main())
