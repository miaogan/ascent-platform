"""AVATAR 模式渲染：静态人像 → 口型驱动 → 出画。

核心设计：**嘴追播放时刻，不等音频到达**
----------------------------------------
原先的实现是"从队列取一块音频 → 驱动一帧"，这会让嘴永远落后声音
一个"队列积压量"。现在：

    converted_audio ──► SpeechTimeline（带 pts 的时间轴）
                              ▲
    每渲染一帧 ──► 用 sync 的主时钟（现在听到哪儿）去采样那段音频

音频照常立刻送去声卡，嘴按"正在播放的位置"取音频，两者天然对齐。
还没说到的部分是静音 → 嘴闭合；覆盖率低时跳过模型推理，省下算力。

嘴部 ROI 由 InsightFace 一次性检测后缓存
----------------------------------------
原先是几何猜测（"上半 2/3 是脸"），对非标准构图基本不可用。
现在启动时检测一次 106 点关键点，取嘴角/上下唇算 bbox，
结果缓存到 `data/figure/mouth_cache_portrait.json`，下次启动直接复用。
检测逻辑放在 `libs/face_roi.py`，与 `scripts/prepare_portrait.py`、
`scripts/lipsync_check.py` 共用——三处必须完全一致，否则验证结论对不上线上行为。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from libs.face_roi import (
    MouthROI,
    fallback_mouth_box,
    load_cache,
    locate_mouth,
)
from libs.mode import Mode
from libs.packets import VideoPacket, now_ns
from libs.speech_timeline import SpeechTimeline
from services.base import BaseService


def _scale_box(box, src_wh, dst_wh):
    """把 (x,y,w,h) 从 src 分辨率换算到 dst 分辨率。"""
    sx = dst_wh[0] / max(1, src_wh[0])
    sy = dst_wh[1] / max(1, src_wh[1])
    x, y, w, h = box
    return (int(x * sx), int(y * sy), int(w * sx), int(h * sy))


def square_box(box, img_wh):
    """把 (x,y,w,h) 以中心为准扩成正方形并夹紧到画面内。

    Wav2Lip 按 96×96 正方形整脸训练。InsightFace 的检测框通常近似正方形但不严格，
    直接用会把一点点比例差带进模型；先正方形化再喂，等于把"构图畸变"这个变量消掉。
    夹紧到画面边缘时保持正方形（宁可少看一点脸，也不要变形）。
    """
    W, H = img_wh
    x, y, w, h = box
    side = max(int(w), int(h))
    cx, cy = x + w // 2, y + h // 2
    x = cx - side // 2
    y = cy - side // 2
    # 越界平移而不是缩小：缩小会改变脸在框内的占比，模型对占比敏感
    x = max(0, min(x, W - side)) if side <= W else 0
    y = max(0, min(y, H - side)) if side <= H else 0
    side = min(side, W, H)
    return (x, y, side, side)


class AvatarService(BaseService):
    name = "avatar"

    # ---------------------------------------------------------------- setup
    def setup(self) -> None:
        a = self.cfg.avatar
        self.width, self.height = self.cfg.video.width, self.cfg.video.height
        self.fps = self.cfg.video.fps
        self.sample_rate = self.cfg.audio.sample_rate

        # 1) 底图。注意顺序：先按原分辨率定位，再缩放。
        #    检测器在原图上更准；缩到 720p 后按比例换算 ROI 即可。
        import cv2
        raw = cv2.imread(a.portrait, cv2.IMREAD_COLOR)
        if raw is None:
            raise FileNotFoundError(
                f"找不到底图: {a.portrait}。请先运行 "
                f"python scripts/prepare_portrait.py --input <图片>"
            )
        src_h, src_w = raw.shape[:2]

        # 2026-11-16：零素材模式。用户不想提供本人照片/录音时，
        # 底图可以是 VRoid 渲染的虚构角色或生成的动漫形象。
        # InsightFace 检不出动漫脸，这里跳过检测，直接用配置里的 ROI。
        if getattr(a, "portrait_source", "real") == "synthetic":
            self.roi = self._locate_mouth_synthetic(raw, a)
        else:
            self.roi = self._locate_mouth(raw, a)
        self.mouth_box = _scale_box(self.roi.box, (src_w, src_h), (self.width, self.height))
        # 整脸框：Wav2Lip 的正确输入。synthetic 模式（动漫底图）检不出脸时为 None，
        # 那时只能退回嘴部 ROI——几何上是错的，但至少链路不断。
        self.face_box = None
        if self.roi.face is not None:
            fb = _scale_box(self.roi.face.to_pixels(src_w, src_h),
                            (src_w, src_h), (self.width, self.height))
            self.face_box = square_box(fb, (self.width, self.height))
        self.base = cv2.resize(raw, (self.width, self.height), interpolation=cv2.INTER_AREA)

        if self.roi.degraded:
            self.log.warning("口型位置使用几何估计（降级模式），建议先跑 "
                             "scripts/prepare_portrait.py 生成底图与缓存")

        # 2) 驱动模型
        self.engine = self._build_engine(a.engine)
        # 引擎不可用时**必须说清楚**：以前 wav2lip 缺网络定义 / musetalk 未实现
        # 都会静默变成"一张不动的照片"，日志干净得看不出问题。
        # 这里把原因提到 setup 阶段打出来，而不是等用户盯着画面猜。
        if not getattr(self.engine, "ready", False):
            hint = getattr(self.engine, "hint", "") or "未知原因"
            self.log.warning("=" * 60)
            self.log.warning("口型引擎 %s 不可用 → 画面将是静止底图（嘴不会动）", a.engine)
            self.log.warning("原因: %s", hint)
            self.log.warning("=" * 60)
        else:
            self.log.info("口型引擎 %s 已就绪", a.engine)

        # 3) 语音时间轴
        self.timeline = SpeechTimeline(self.sample_rate, max_seconds=a.timeline_seconds)
        # A-1 fan-out：优先读 converted_audio_mouth（独占消费，与 sync 不抢），
        # 队列不存在则降级读 converted_audio（旧拓扑，可能丢数据但不崩）。
        self.audio_in = self.queues.get("converted_audio_mouth") or self.queues["converted_audio"]
        self.video_out = self.queues["swapped_frames"]

        self._frame_id = 0
        self._silent_frames = 0
        self._last_mouth: np.ndarray | None = None
        self.log.info("avatar ready: engine=%s mouth=%s face=%s roi_source=%s",
                      a.engine, self.mouth_box, self.face_box, self.roi.source)
        if self.face_box is None:
            self.log.warning(
                "底图没有整脸框（%s 模式或检测失败）→ 口型退回嘴部 ROI 驱动。"
                "Wav2Lip 按整脸训练，ROI 驱动会畸变；要画质请换写实底图并走 "
                "prepare_portrait.py 走一遍 InsightFace。", a.portrait_source)

    def _build_engine(self, name: str):
        if name == "wav2lip":
            from services.avatar.wav2lip import Wav2LipEngine
            return Wav2LipEngine(self.cfg.avatar.model_path, self.cfg.avatar.checkpoint,
                                 fp16=getattr(self.cfg.avatar, "fp16", False))
        if name == "musetalk":
            from services.avatar.musetalk import MuseTalkEngine
            return MuseTalkEngine(self.cfg.avatar.model_path)
        raise ValueError(f"unknown avatar engine: {name}")

    # -- 嘴部定位 -------------------------------------------------------
    def _locate_mouth(self, frame: np.ndarray, a):
        """缓存 → InsightFace 检测 → 几何回退，与预处理脚本共用同一套逻辑。

        ``cache_key`` 必须**跟着底图文件名走**：以前硬编码 "portrait"，
        换了底图（如 portrait_virtual.jpg）仍会读到 mouth_cache_portrait.json ——
        load_cache 只校验宽高不校验内容，同一分辨率下会拿到上一张脸的嘴，
        表现为"嘴动的地方不对"，而且完全不报错。
        """
        key = Path(a.portrait).stem or "portrait"
        roi = locate_mouth(
            frame,
            cache_dir="data/figure",
            cache_key=key,
            model_root=self.cfg.video.face_model.rsplit("/", 1)[0] or "models/face",
            ratio=a.mouth_ratio,
            log=self.log,
        )
        for wmsg in roi.warnings:
            self.log.warning("底图检查: %s", wmsg)
        return roi

    def _locate_mouth_synthetic(self, frame: np.ndarray, a,
                                 cache_dir: str = "data/figure") -> MouthROI:
        """零素材底图：跳过 InsightFace，用配置 ROI / 缓存 / 几何回退。"""
        h, w = frame.shape[:2]

        # 1) 配置里显式给了 ROI（最可靠，跑 prepare_portrait --synthetic 时写入）
        roi = getattr(a, "mouth_roi", None)
        if roi:
            x, y, rw, rh = (int(v) for v in roi)
            if x < 0 or y < 0 or rw <= 0 or rh <= 0 or x + rw > w or y + rh > h:
                self.log.warning(
                    "avatar.mouth_roi %s 超出底图范围 %dx%d，已夹紧到画面内",
                    (x, y, rw, rh), w, h)
                x, y = max(0, x), max(0, y)
                rw, rh = min(rw, w - x), min(rh, h - y)
            return MouthROI(box=(x, y, rw, rh), source="synthetic")

        # 2) 读 synthetic 缓存（scripts/prepare_portrait.py --synthetic 生成）
        cache = Path(cache_dir) / "mouth_cache_synthetic.json"
        hit = load_cache(cache, w, h)
        if hit is not None:
            box, _face = hit
            self.log.info("嘴部 ROI 来自 synthetic 缓存: %s", box)
            return MouthROI(box=box, source="cache")

        # 3) 几何回退（不崩，但位置可能明显偏）
        box = fallback_mouth_box(w, h, getattr(a, "mouth_ratio", 1.0))
        self.log.warning(
            "synthetic 底图未配置 avatar.mouth_roi，且没有 "
            "%s —— 使用几何估计 %s，"
            "建议跑 scripts/prepare_portrait.py --synthetic --mouth-roi x y w h",
            cache, box)
        return MouthROI(box=box, source="fallback",
                        warnings=["synthetic 模式缺 ROI，使用几何估计"])

    # ----------------------------------------------------------------- step
    def step(self) -> None:
        if self.state.mode is not Mode.AVATAR:
            self.queue_idle(self.audio_in)
            return

        # 1) 先把所有待播音频写进时间轴（不阻塞，不为等音频而等）
        for _ in range(8):
            pkt = self.audio_in.get(timeout=0.0)
            if pkt is None:
                break
            self.timeline.push(pkt)

        # 2) 需要一帧音频的时长，但采样依据是"播放时刻"而非到达顺序
        n = int(self.sample_rate / self.fps)
        play_ns = self._play_pts()
        chunk, coverage = self.timeline.sample(play_ns, n)

        # 3) 静音段：保持底图，不跑模型
        if coverage < self.cfg.avatar.min_speech_coverage:
            self._silent_frames += 1
            self._emit(self.base)
            if self._silent_frames % 30 == 0:
                self.timeline.trim_before(play_ns)
            return

        self._silent_frames = 0
        t0 = now_ns()
        if self.face_box is not None:
            # 正确路径：整脸进、整脸出，只采纳下半部
            face = self._crop(self.base, self.face_box)
            pred = self.engine.infer(chunk, self.sample_rate, face_img=face)
        else:
            # 降级路径：没有整脸框时的嘴部 ROI（畸变，仅保证能动）
            roi = self._crop(self.base, self.mouth_box)
            pred = self.engine.infer(chunk, self.sample_rate, mouth_roi=roi)
        self.metrics.observe((now_ns() - t0) / 1e6)

        if pred is None:
            self._emit(self.base)
        else:
            self._last_mouth = pred
            if self.face_box is not None:
                self._emit(self._composite_face(self.base, pred))
            else:
                self._emit(self._composite(self.base, pred))

        if self._frame_id % 15 == 0:
            self.timeline.trim_before(play_ns)

    # -- 播放时刻：优先用 sync 的主时钟，独立运行时退化为墙钟 -------------
    def _play_pts(self) -> int:
        clock = self.queues.get("audio_clock")
        if clock is not None:
            v = clock.get_latest()
            if v is not None:
                return int(v)
        return now_ns()

    # -- 合成 ------------------------------------------------------------
    @staticmethod
    def _crop(img: np.ndarray, box) -> np.ndarray:
        x, y, w, h = (int(v) for v in box)
        x, y = max(0, x), max(0, y)
        H, W = img.shape[:2]
        w, h = min(w, W - x), min(h, H - y)
        return img[y:y + h, x:x + w]

    def _composite(self, base: np.ndarray, mouth_patch: np.ndarray) -> np.ndarray:
        """椭圆羽化融合：只在嘴部混合，边界权重渐变，避免方形接缝。

        降级路径专用（没有整脸框时）。几何上仍是错的——见 ``_composite_face``。
        """
        import cv2

        x, y, w, h = self.mouth_box
        patch = cv2.resize(mouth_patch, (w, h), interpolation=cv2.INTER_LINEAR)
        out = base.copy()
        mask = np.zeros((h, w), dtype="float32")
        cv2.ellipse(mask, (w // 2, h // 2), (int(w * 0.46), int(h * 0.46)), 0, 0, 360, 1.0, -1)
        mask = cv2.GaussianBlur(mask, (0, 0), sigmaX=max(2, w // 10))[..., None]
        roi = out[y:y + h, x:x + w].astype("float32")
        out[y:y + h, x:x + w] = (
            roi * (1 - mask) + patch.astype("float32") * mask
        ).clip(0, 255).astype("uint8")
        return out

    def _composite_face(self, base: np.ndarray, face_patch: np.ndarray) -> np.ndarray:
        """整脸贴回：**只采纳下半部**，椭圆羽化过渡，贴前做颜色对齐。

        为什么不用整张：Wav2Lip 会重建整张脸，但它在眼睛、发丝、眉毛上的产物
        通常不如原图干净（细节被 96×96 抹平后放大回来必然发虚）。我们只需要嘴，
        上面 42% 直接不要——这样眼睛永远是原图，不会出现"眼珠子变了"的观感。

        为什么必须颜色对齐：模型输入把下半脸遮成 0（训练时就这样），它会
        "猜"下半脸的肤色。猜出来的嘴唇/口腔比原图偏黄绿，直接贴上去就是
        **嘴中央一块黄绿色斑**（2026-11-21 A/B 实测）。这里把输出下半部的
        通道均值/方差拉回到底图同一区域的统计量（Reinhard 迁移），
        色偏立刻消失，而帧间张合差异仍然保留（目标统计量取底图，恒定不闪）。

        几何：模型输出 96×96 → 先锐化补偿上采样 → resize 回整脸框边长 → 混合。
        """
        import cv2

        x, y, w, h = self.face_box
        patch = cv2.resize(face_patch, (w, h), interpolation=cv2.INTER_CUBIC)

        # 96×96 → 人脸框通常放大 3~6 倍，双三次插值后细节全糊。
        # 轻度 unsharp 把唇线边缘找回来一点，不追求锐利（过头会出白边）。
        blur = cv2.GaussianBlur(patch, (0, 0), sigmaX=max(1.0, w / 320.0))
        patch = cv2.addWeighted(patch, 1.35, blur, -0.35, 0)

        out = base.copy()
        region = out[y:y + h, x:x + w]
        cut = int(h * 0.42)
        lower = patch[cut:].astype("float32")
        ref = region[cut:].astype("float32")
        for c in range(3):
            p, r = lower[..., c], ref[..., c]
            ps, rs = float(p.std()), float(r.std())
            if rs <= 1e-3:
                # 纯色/极低方差区域（比如合成底图的色块）没有方差可比，
                # 只做均值平移。以前这里直接跳过对齐，结果整块保持模型色偏。
                patch[cut:, :, c] = np.clip(
                    p - p.mean() + r.mean(), 0, 255).astype("uint8")
            elif ps > 1e-3:
                patch[cut:, :, c] = np.clip(
                    (p - p.mean()) * (rs / ps) + r.mean(), 0, 255).astype("uint8")

        # 全局统计对齐只能把整体色温拉回来，管不住**局部**色偏——张嘴时模型凭空
        # 生成的口腔内部会是一片黄绿，Reinhard 之后它仍然在（实测 2026-11-21：
        # 嘴中央明显黄绿色块）。所以再做一次分通道处理：
        #   Y（亮度/结构）→ 全部用模型的，嘴形变化的全部信息都在这里；
        #   Cr/Cb（色度）→ 65% 用底图，把肤色按原图锁住。
        # 系数 0.35 是折中：再低唇色会发灰，再高黄绿又会透出来。
        patch_ycc = cv2.cvtColor(patch, cv2.COLOR_BGR2YCrCb).astype("float32")
        base_ycc = cv2.cvtColor(region, cv2.COLOR_BGR2YCrCb).astype("float32")
        for c in (1, 2):
            patch_ycc[..., c] = 0.35 * patch_ycc[..., c] + 0.65 * base_ycc[..., c]
        patch = cv2.cvtColor(patch_ycc.clip(0, 255).astype("uint8"),
                             cv2.COLOR_YCrCb2BGR)

        # 融合区收窄到嘴周：覆盖唇部与下巴过渡，不碰鼻翼（那里也是糊的）
        mask = np.zeros((h, w), dtype="float32")
        cv2.ellipse(mask, (w // 2, int(h * 0.74)),
                    (int(w * 0.34), int(h * 0.24)), 0, 0, 360, 1.0, -1)
        mask = cv2.GaussianBlur(mask, (0, 0), sigmaX=max(2, w // 22))[..., None]
        # 截断必须在模糊**之后**：先置 0 再模糊，权重会从下半扩散回来，
        # 上半脸就不是原图像素了（幅度小到肉眼看不出，但"不动上半脸"是硬承诺）。
        mask[: int(h * 0.48)] = 0.0

        out[y:y + h, x:x + w] = (
            region.astype("float32") * (1 - mask) + patch.astype("float32") * mask
        ).clip(0, 255).astype("uint8")
        return out

    def _emit(self, frame: np.ndarray) -> None:
        self._frame_id += 1
        self.video_out.put(VideoPacket(
            pts_ns=now_ns(), frame_id=self._frame_id,
            width=frame.shape[1], height=frame.shape[0], format="BGR", data=frame,
        ))

    # ------------------------------------------------------------------ 观测
    def stats(self) -> dict:
        # engine_ready / engine_hint 让控制面也能看到"嘴到底会不会动"——
        # 以前只能靠盯着画面判断，而静止画面和"模型没跑"在日志上长得一样。
        return {
            "buffered_s": round(self.timeline.buffered_s, 2),
            "silent_frames": self._silent_frames,
            "infer_ms_p95": round(self.metrics.p95, 1),
            "engine": self.cfg.avatar.engine,
            "engine_ready": bool(getattr(self.engine, "ready", False)),
            "engine_hint": ("" if getattr(self.engine, "ready", False)
                            else getattr(self.engine, "hint", "未知原因")),
            # drive_region 一眼看出走的是正确路径还是降级路径
            "drive_region": "face" if self.face_box is not None else "mouth_roi",
            "face_box": list(self.face_box) if self.face_box else None,
        }
