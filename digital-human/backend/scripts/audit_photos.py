# -*- coding: utf-8 -*-
"""批量照片打分 + 自动挑最佳底图。默认只看不改，一个字节都不动原始照片。

为什么需要它
------------
SOP 第 3 节要拍 30–60 张，然后"低于 70 分的删掉"。逐张跑
``prepare_portrait.py --check-only`` 有两个问题：

1. **口径不对**。``--check-only`` 评估的是**原图**，而"脸宽占比 26%–34%""嘴部留白"
   这类判据只在**裁切后的底图**上才成立。手机原图里脸通常只占画面宽度 10%–20%，
   会被成批判成"脸偏小"——可这些照片裁一下就是合格底图。
2. **慢**。``detect_face`` 每次调用都重新加载 buffalo_l（已在 ``libs/face_roi.py``
   里加了实例缓存），60 张照片要加载 120 次。

所以这里对每张照片**在内存里跑一遍和 prepare_portrait 完全相同的预处理**
（调脸占比 → 裁 16:9 → 缩放 → 白平衡），再调它的 ``inspect()`` 打分，
保证批量口径与最终底图一致。判据、阈值、建议文案全部复用，不重新实现。

用法
----
    # 整批打分（递归扫描），只看不改
    python scripts/audit_photos.py data/raw/photos

    # 同时把视频也抽最清晰一帧参与评选
    python scripts/audit_photos.py data/raw/photos --with-videos

    # 机器可读报告
    python scripts/audit_photos.py data/raw/photos --json /tmp/photos.json

    # 直接用最佳那张生成底图（此时才写文件）
    python scripts/audit_photos.py data/raw/photos --generate

排序规则
--------
通过率优先；同分时依次比清晰度、脸宽占比离理想值（30%）的偏差、姿态偏转绝对值之和。
完全相同的内容（sha256 相同）只标出重复，不参与排名，也不会被选成"最佳"。

两点口径说明
------------
- **色温是在白平衡之后判的**：白平衡默认开启，所以偏色照片的"色温"项通常不会失败
  ——最终底图本来就会被校正，判的是校正后的结果。想看原图色温就加 ``--no-white-balance``。
- **检不出人脸时项数会变少**：脸宽、姿态、关键点、嘴部留白这些项不会产生，
  只剩清晰度/曝光/高光/色温/背景等与脸无关的项，所以通过率的分母不同。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT))

from prepare_portrait import (  # noqa: E402
    IDEAL_FACE_W_RATIO,
    MIN_SHORT_SIDE,
    crop_to_aspect,
    fit_face_ratio,
    gray_world_white_balance,
    inspect,
    load_image,
)
from libs.face_roi import detect_face, face_box_from_face  # noqa: E402

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
IDEAL_FACE_W = sum(IDEAL_FACE_W_RATIO) / len(IDEAL_FACE_W_RATIO)


@dataclass
class PhotoResult:
    path: Path
    readable: bool = True
    error: str = ""
    score: float = 0.0
    passed: int = 0
    total: int = 0
    sharpness: float = 0.0
    face_w: float = 0.0
    pose_abs: float = 999.0
    face_found: bool = False
    fails: list[str] = field(default_factory=list)
    sha256: str = ""
    dup_of: str = ""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _resize(img, width: int, height: int):
    import cv2

    interp = cv2.INTER_AREA if img.shape[1] > width else cv2.INTER_CUBIC
    return cv2.resize(img, (width, height), interpolation=interp)


def evaluate(path: Path, args) -> PhotoResult:
    """对一张照片跑「预处理 + 检查」，返回打分结果。不写任何文件。"""
    r = PhotoResult(path=path)
    try:
        r.sha256 = _sha256(path)
    except OSError as exc:
        r.readable = False
        r.error = f"读不到：{exc}"
        return r

    try:
        img = load_image(path, args.pick_sharpest)
    except Exception as exc:  # noqa: BLE001 —— 坏文件不该让整批崩
        r.readable = False
        r.error = f"读不到：{exc}"
        return r

    # 原图尺寸必须在预处理之前记下来：后面会统一缩放到 --width×--height，
    # inspect() 里的"分辨率"项在缩放后**永远通过**，等于把糊图放大了也算合格。
    orig_h, orig_w = img.shape[:2]
    orig_short = min(orig_w, orig_h)

    # 与 prepare_portrait.run() 相同的构图流程：先按脸占比裁，再裁宽高比。
    face = None
    try:
        f = detect_face(img, args.model_root)
        if f is not None:
            face = face_box_from_face(f, img.shape[1], img.shape[0])
    except Exception as exc:  # noqa: BLE001
        # 检测器不可用不是致命错误：inspect() 里会把"人脸检测"记成不通过，
        # 但清晰度/曝光/色温/背景这些与脸无关的项仍然有意义。
        r.error = f"人脸检测器不可用：{exc}"

    if face is not None:
        img, _ = fit_face_ratio(img, face, args.face_ratio)
        face = None                        # 裁切后位置失效，与 prepare_portrait 一致
    img = crop_to_aspect(img, args.width / args.height, face)
    img = _resize(img, args.width, args.height)
    if args.white_balance:
        img = gray_world_white_balance(img)

    res = inspect(img, (args.width, args.height), args.model_root)
    items = list(res["items"])
    # 补一项按**原图**判的分辨率：inspect() 看到的是缩放后的底图，那一项恒为通过。
    items.append({
        "name": "原图分辨率",
        "ok": orig_short >= MIN_SHORT_SIDE,
        "detail": f"{orig_w}×{orig_h}（短边 {orig_short}）",
        "fix": "" if orig_short >= MIN_SHORT_SIDE else
               f"原图短边 <{MIN_SHORT_SIDE}：放大到 {args.width}×{args.height} 只会变糊，"
               "换原图或重拍",
    })
    r.total = len(items)
    r.passed = sum(1 for it in items if it["ok"])
    r.score = r.passed / r.total if r.total else 0.0
    r.sharpness = float(res.get("sharpness", 0.0))
    r.fails = [it["name"] for it in items if not it["ok"]]

    box = res.get("face")
    if box is not None:
        r.face_found = True
        r.face_w = float(box.w)
        r.pose_abs = abs(box.yaw) + abs(box.pitch) + abs(box.roll)
    return r


def rank_key(r: PhotoResult) -> tuple:
    """通过率 → 清晰度 → 脸宽占比偏差 → 姿态偏差。"""
    return (
        -round(r.score, 4),
        -round(r.sharpness, 1),
        round(abs(r.face_w - IDEAL_FACE_W) if r.face_found else 1.0, 4),
        round(r.pose_abs, 2),
        str(r.path),
    )


def mark_duplicates(results: list[PhotoResult]) -> int:
    """按 sha256 标出内容完全相同的照片，返回重复组数。

    组数按哈希计一次：三张相同照片是 1 组，不是 2 组。
    """
    seen: dict[str, PhotoResult] = {}
    counted: set[str] = set()
    groups = 0
    for r in results:
        if not r.readable or not r.sha256:
            continue
        first = seen.get(r.sha256)
        if first is None:
            seen[r.sha256] = r
            continue
        r.dup_of = first.path.name
        if r.sha256 not in counted:
            counted.add(r.sha256)
            groups += 1
    return groups


def iter_inputs(targets: list[str], with_videos: bool) -> list[Path]:
    exts = set(IMAGE_EXTS)
    if with_videos:
        exts |= VIDEO_EXTS
    out: list[Path] = []
    for t in targets:
        p = Path(t)
        if p.is_file():
            if p.suffix.lower() in exts:
                out.append(p)
        elif p.is_dir():
            out += [f for f in sorted(p.rglob("*"))
                    if f.is_file() and f.suffix.lower() in exts]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="批量照片打分 + 自动挑最佳底图")
    ap.add_argument("targets", nargs="+", help="照片目录或文件")
    ap.add_argument("--with-videos", action="store_true", help="把视频也纳入（抽最清晰一帧）")
    ap.add_argument("--pick-sharpest", action="store_true", default=True,
                    help="输入是视频时抽最清晰一帧（默认开）")
    ap.add_argument("--min-score", type=float, default=0.70,
                    help="达标线，默认 0.70（SOP 的 70 分）")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--face-ratio", type=float, default=0.30)
    ap.add_argument("--no-white-balance", dest="white_balance", action="store_false",
                    default=True)
    ap.add_argument("--model-root", default="models/face",
                    help="InsightFace 模型目录（buffalo_l 所在处，相对 backend/）")
    ap.add_argument("--json", default="", help="机器可读报告落盘路径")
    ap.add_argument("--quiet", action="store_true", help="只打印汇总")
    ap.add_argument("--generate", action="store_true",
                    help="用最佳那张调用 prepare_portrait 生成底图（此时才写文件）")
    args = ap.parse_args()

    files = iter_inputs(args.targets, args.with_videos)
    if not files:
        print("没有找到照片（支持 "
              f"{sorted(IMAGE_EXTS | (VIDEO_EXTS if args.with_videos else set()))}）")
        return 2

    results = [evaluate(p, args) for p in files]
    readable = [r for r in results if r.readable]
    if not readable:
        print("所有文件都读不了：")
        for r in results:
            print(f"  ❌ {r.path.name} —— {r.error}")
        return 2

    dup_groups = mark_duplicates(readable)
    dups = [r for r in readable if r.dup_of]
    # 重复内容不参与排名，也不允许被选成"最佳"——否则最佳可能只是同一张照片的副本。
    ranked = sorted([r for r in readable if not r.dup_of], key=rank_key)
    if not ranked:                      # 兜底：全部互相重复时仍要能出结果
        ranked = sorted(readable, key=rank_key)
    ok = [r for r in ranked if r.score >= args.min_score]
    best = ranked[0]
    unreadable = [r for r in results if not r.readable]

    if not args.quiet:
        print(f"\n=== 照片质检：{len(files)} 个文件，可读 {len(readable)} ===\n")
        print("| # | 文件 | 通过率 | 清晰度 | 脸宽占比 | 姿态 | 主要问题 |")
        print("|---|---|---|---|---|---|---|")
        for i, r in enumerate(ranked, 1):
            mark = "✅" if r.score >= args.min_score else "⚠️"
            face = f"{r.face_w:.0%}" if r.face_found else "—"
            pose = f"{r.pose_abs:.0f}°" if r.face_found else "—"
            issues = "、".join(r.fails[:3]) or "—"
            if len(r.fails) > 3:
                issues += f" 等 {len(r.fails)} 项"
            print(f"| {i} | {mark} {r.path.name} | {r.score:.0%}（{r.passed}/{r.total}）"
                  f" | {r.sharpness:.0f} | {face} | {pose} | {issues} |")
        if dups:
            print("\n### 内容重复（不参与排名）\n")
            for r in dups:
                print(f"- {r.path.name} 与 {r.dup_of} 内容完全相同")
        unreadable_rows = [r for r in results if not r.readable]
        for r in unreadable_rows:
            print(f"| — | ❌ {r.path.name} | — | — | — | — | {r.error} |")

        # 问题分布：告诉用户"这批照片最该重拍哪一类"
        counts: dict[str, int] = {}
        for r in readable:
            for name in r.fails:
                counts[name] = counts.get(name, 0) + 1
        if counts:
            print("\n### 问题分布（按出现次数）\n")
            for name, n in sorted(counts.items(), key=lambda kv: -kv[1]):
                print(f"- {name}：{n} 张")

    print(f"\n达标（≥{args.min_score:.0%}）{len(ok)}/{len(ranked)} 张"
          + (f"，重复 {len(dups)} 张（{dup_groups} 组）" if dups else "")
          + (f"，读不了 {len(unreadable)} 个" if unreadable else ""))
    print(f"最佳：{best.path}  通过率 {best.score:.0%}  清晰度 {best.sharpness:.0f}")

    if best.score < args.min_score:
        print(f"\n❌ 最好的那张也没到 {args.min_score:.0%}——建议按上面的问题分布重拍，"
              "而不是硬挑一张用。")

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({
            "min_score": args.min_score,
            "total_files": len(files),
            "readable": len(readable),
            "passed": len(ok),
            "duplicate_groups": dup_groups,
            "best": str(best.path),
            "duplicates": [{"path": str(r.path), "dup_of": r.dup_of} for r in dups],
            "photos": [{
                "path": str(r.path), "score": r.score, "passed": r.passed,
                "total": r.total, "sharpness": r.sharpness, "face_w": r.face_w,
                "pose_abs": r.pose_abs, "face_found": r.face_found,
                "fails": r.fails, "dup_of": r.dup_of, "error": r.error,
            } for r in ranked],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"报告 → {out}")

    if args.generate:
        cmd = [sys.executable, str(SCRIPTS / "prepare_portrait.py"),
               "--input", str(best.path), "--model-root", args.model_root,
               "--width", str(args.width), "--height", str(args.height),
               "--face-ratio", str(args.face_ratio), "--preview"]
        if not args.white_balance:
            cmd.append("--no-white-balance")
        print(f"\n生成底图：{' '.join(cmd)}")
        proc = subprocess.run(cmd, cwd=str(ROOT))
        if proc.returncode != 0:
            print("❌ prepare_portrait 失败")
            return 1

    return 0 if best.score >= args.min_score else 1


if __name__ == "__main__":
    sys.exit(main())
