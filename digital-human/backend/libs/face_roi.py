"""嘴部 ROI 定位：给人像/视频帧算出"该驱动哪块区域 + 融合遮罩"。

为什么单独成模块
----------------
这件事有三处调用方，必须完全一致，否则改一处忘一处：
    * services/avatar/main.py（AVATAR 模式实时渲染）
    * scripts/prepare_portrait.py（预处理阶段算一次）
    * scripts/lipsync_check.py（验证工具，必须和线上一致才有效）

原先的几何猜测（"上半 2/3 是脸，脸中心下方是嘴"）对非标准构图基本不可用：
   * 头顶留白多 → 嘴框跑到额头
   * 半身照 → 脸只占上方 1/3 → 嘴框跑到胸口
   * 侧脸/歪头 → 框整个偏离
所以这里改成：InsightFace 106 点关键点检测 → 取嘴部轮廓算 bbox → 缓存。

坐标系约定
----------
bbox 一律用 (x, y, w, h) 像素整数；缓存写成"千分比"，这样换分辨率也能复用。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# InsightFace 106 点中嘴巴轮廓的索引区间（含左嘴角→下唇→右嘴角→上唇）
_MOUTH_SLICE = slice(52, 72)


@dataclass
class FaceBox:
    """人脸检测结果，用归一化坐标存，便于跨分辨率复用。"""
    x: float
    y: float
    w: float
    h: float
    yaw: float = 0.0        # 偏航角（度），用于判断是否侧脸
    pitch: float = 0.0
    roll: float = 0.0

    def to_pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        return (int(self.x * width), int(self.y * height),
                int(self.w * width), int(self.h * height))


@dataclass
class MouthROI:
    box: tuple[int, int, int, int]
    source: str                                   # detect | cache | fallback
    face: FaceBox | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def degraded(self) -> bool:
        return self.source == "fallback"


# ---------------------------------------------------------------- 检测
_FACE_APPS: dict[tuple[str, tuple[str, ...]], object] = {}

# landmark_3d_68 不是可选项：``face.pose`` 由它提供，缺了就是 None，
# ``face_box_from_face`` 会把 yaw/pitch/roll 全填 0——prepare_portrait 的
# 「正脸角度」「头部倾斜」两项于是**永远通过**，侧脸和歪头照片全部漏检。
# 2026-12-10 实测：22° 旋转的照片在只加载 detection+2d106 时 pose=None，
# 加上 3d68 后 roll 正确读出 -21°。
FACE_MODULES = ["detection", "landmark_2d_106", "landmark_3d_68"]


def detect_face(frame: np.ndarray, model_root: str = "models/face",
                providers: list[str] | None = None):
    """返回最大那张脸的 insightface Face 对象；检测不到返回 None。

    ``FaceAnalysis`` 每次调用都会重新加载 buffalo_l，批量处理时等于把模型读盘
    成本乘以照片数，所以按 (模型目录, providers) 缓存已 prepare 的实例。
    """
    from insightface.app import FaceAnalysis

    key = (str(model_root),
           tuple(providers or ("CUDAExecutionProvider", "CPUExecutionProvider")))
    app = _FACE_APPS.get(key)
    if app is None:
        app = FaceAnalysis(
            name="buffalo_l",
            root=model_root,
            allowed_modules=list(FACE_MODULES),
            providers=list(key[1]),
        )
        app.prepare(ctx_id=0, det_size=(320, 320))
        _FACE_APPS[key] = app
    faces = app.get(frame)
    if not faces:
        return None
    return max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))


def mouth_box_from_face(face, pad_x: float = 0.35, pad_y: float = 0.50) -> tuple[int, int, int, int]:
    """106 点 → 嘴部 bbox。

    外扩一点很重要：Wav2Lip 看到的嘴角周围要有脸颊作上下文，
    否则生成出来的嘴会和底图肤色/阴影接不上，看着像贴了张纸。
    """
    lmk = face.landmark_2d_106
    mouth = lmk[_MOUTH_SLICE]
    x0, y0 = mouth.min(axis=0)
    x1, y1 = mouth.max(axis=0)
    px = (x1 - x0) * pad_x
    py = (y1 - y0) * pad_y
    return (int(max(0, x0 - px)), int(max(0, y0 - py)),
            int(x1 - x0 + 2 * px), int(y1 - y0 + 2 * py))


def face_box_from_face(face, width: int, height: int) -> FaceBox:
    pose = getattr(face, "pose", None)      # [pitch, yaw, roll]
    return FaceBox(
        x=float(face.bbox[0] / width), y=float(face.bbox[1] / height),
        w=float((face.bbox[2] - face.bbox[0]) / width),
        h=float((face.bbox[3] - face.bbox[1]) / height),
        yaw=float(pose[1]) if pose is not None else 0.0,
        pitch=float(pose[0]) if pose is not None else 0.0,
        roll=float(pose[2]) if pose is not None else 0.0,
    )


# ---------------------------------------------------------------- 回退
def fallback_mouth_box(width: int, height: int, ratio: float = 1.0) -> tuple[int, int, int, int]:
    """没有 InsightFace 时的几何估计。只保证"不崩"，不保证准。"""
    face_h = int(height * 0.55)
    face_w = int(face_h * 0.75)
    mh, mw = int(face_h * 0.30 * ratio), int(face_w * 0.55 * ratio)
    cx, cy = width // 2, int(height * 0.10) + int(face_h * 0.72)
    return max(0, cx - mw // 2), max(0, cy - mh // 2), mw, mh


# ---------------------------------------------------------------- 缓存
def _cache_path(root: str | Path, key: str) -> Path:
    p = Path(root) / f"mouth_cache_{key}.json"
    return p


def save_cache(path: Path, width: int, height: int, box: tuple[int, int, int, int],
               face: FaceBox | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    d = {
        "width": width, "height": height,
        "mouth": [box[0] / width * 1000, box[1] / height * 1000,
                  box[2] / width * 1000, box[3] / height * 1000],
        "face": None if face is None else {
            "x": face.x, "y": face.y, "w": face.w, "h": face.h,
            "yaw": face.yaw, "pitch": face.pitch, "roll": face.roll,
        },
    }
    path.write_text(json.dumps(d, indent=2), encoding="utf-8")


def load_cache(path: Path, width: int, height: int) -> tuple[tuple[int, int, int, int], FaceBox | None] | None:
    """分辨率对不上就作废——千分比换算在大幅缩放时误差不可接受。"""
    if not path.exists():
        return None
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if d.get("width") != width or d.get("height") != height:
        return None
    m = d["mouth"]
    box = (int(m[0] * width / 1000), int(m[1] * height / 1000),
           int(m[2] * width / 1000), int(m[3] * height / 1000))
    fd = d.get("face")
    face = None if not fd else FaceBox(fd["x"], fd["y"], fd["w"], fd["h"],
                                       fd.get("yaw", 0.0), fd.get("pitch", 0.0), fd.get("roll", 0.0))
    return box, face


# ---------------------------------------------------------------- 统一入口
def locate_mouth(
    frame: np.ndarray,
    *,
    cache_dir: str | Path = "data/figure",
    cache_key: str = "portrait",
    model_root: str = "models/face",
    ratio: float = 1.0,
    use_cache: bool = True,
    providers: list[str] | None = None,
    log=None,
) -> MouthROI:
    """给定一帧，返回嘴部 ROI 与人脸框。

    优先级：缓存 → 检测 → 几何回退。任何一步失败都往下退，永不抛异常
    （实时链路上因为定位失败而崩掉整个 AVATAR 模式是不可接受的）。
    """
    h, w = frame.shape[:2]
    cp = _cache_path(cache_dir, cache_key)

    if use_cache:
        hit = load_cache(cp, w, h)
        if hit is not None:
            box, face = hit
            if log:
                log.info("嘴部 ROI 来自缓存: %s", box)
            return MouthROI(box=box, source="cache", face=face)

    try:
        f = detect_face(frame, model_root, providers)
        if f is None:
            raise RuntimeError("未检测到人脸")
        box = mouth_box_from_face(f)
        face = face_box_from_face(f, w, h)
        warns = []
        if abs(face.yaw) > 25:
            warns.append(f"侧脸 {face.yaw:.0f}°：口型驱动效果会明显下降，建议用正面照")
        if abs(face.roll) > 15:
            warns.append(f"头部倾斜 {face.roll:.0f}°：建议摆正")
        # 嘴框贴边说明构图太紧，融合时会切到画面外
        if box[0] <= 1 or box[1] <= 1 or box[0] + box[2] >= w - 1 or box[1] + box[3] >= h - 1:
            warns.append("嘴部框贴到画面边缘：生成区域会被裁切，建议四周留白")
        if log:
            log.info("嘴部 ROI 已检测: %s", box)
        try:
            save_cache(cp, w, h, box, face)
        except OSError as e:
            warns.append(f"缓存写入失败（不影响运行）: {e}")
            if log:
                log.warning("嘴部缓存写入失败: %s", e)
        return MouthROI(box=box, source="detect", face=face, warnings=warns)
    except Exception as e:      # noqa: BLE001 —— 故意兜住所有异常
        if log:
            log.warning("人脸检测不可用(%s)，回退到几何估计。建议跑一遍 "
                        "scripts/prepare_portrait.py", e)
        return MouthROI(
            box=fallback_mouth_box(w, h, ratio),
            source="fallback",
            warnings=[f"人脸检测不可用({e})，使用几何估计，口型位置可能明显偏移"],
        )
