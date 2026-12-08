# -*- coding: utf-8 -*-
"""零素材底图模式（portrait_source=synthetic）的契约测试。

背景：用户不想提供本人照片/录音时，底图可以是 VRoid 渲染图或生成的动漫形象。
InsightFace 检不出动漫脸，所以这条链路必须：
  1. 不再依赖 InsightFace；
  2. 嘴部 ROI 从配置 / 缓存来，不能静默退化成“嘴在脸上乱动”；
  3. 缺 ROI 时带原因降级到几何估计（和 real 模式的失败口径一致）。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from libs.face_roi import save_cache
from services.avatar.main import AvatarService


def _svc() -> AvatarService:
    """只测 _locate_mouth_synthetic，绕开 BaseService.__init__（不碰 cv2）。"""
    obj = object.__new__(AvatarService)
    obj.log = MagicMock()
    return obj


def _frame(w: int = 1280, h: int = 720) -> np.ndarray:
    return np.zeros((h, w, 3), dtype=np.uint8)


class TestExplicitROI:
    def test_uses_config_roi_without_face_detection(self):
        svc = _svc()
        a = SimpleNamespace(mouth_roi=(100, 200, 300, 80), mouth_ratio=1.0)
        roi = svc._locate_mouth_synthetic(_frame(), a, cache_dir="nowhere")
        assert roi.box == (100, 200, 300, 80)
        assert roi.source == "synthetic"
        assert roi.degraded is False

    def test_clamps_out_of_bounds(self):
        svc = _svc()
        a = SimpleNamespace(mouth_roi=(-10, 700, 2000, 100), mouth_ratio=1.0)
        roi = svc._locate_mouth_synthetic(_frame(), a, cache_dir="nowhere")
        x, y, w, h = roi.box
        assert x >= 0 and y >= 0
        assert x + w <= 1280 and y + h <= 720
        assert roi.source == "synthetic"


class TestCacheAndFallback:
    def test_reads_synthetic_cache(self, tmp_path: Path):
        svc = _svc()
        a = SimpleNamespace(mouth_roi=None, mouth_ratio=1.0)
        # 1280×720 下 (0,0,128,72) 的千分比恰好整除，回读不丢精度
        save_cache(tmp_path / "mouth_cache_synthetic.json",
                   1280, 720, (0, 0, 128, 72), None)
        roi = svc._locate_mouth_synthetic(_frame(), a, cache_dir=str(tmp_path))
        assert roi.box == (0, 0, 128, 72)
        assert roi.source == "cache"

    def test_falls_back_with_reason_when_nothing_configured(self, tmp_path: Path):
        svc = _svc()
        a = SimpleNamespace(mouth_roi=None, mouth_ratio=1.0)
        roi = svc._locate_mouth_synthetic(_frame(), a, cache_dir=str(tmp_path))
        assert roi.source == "fallback"
        assert roi.degraded is True
        assert any("synthetic" in w for w in roi.warnings)
        svc.log.warning.assert_called_once()


class TestConfigContract:
    """YAML 读出来的 mouth_roi 是 list，字段标的是 tuple —— 归一化必须发生在配置层。

    这里刻意用 list 走一遍 AvatarConfig，因为线上真正出问题的形态就是 list：
    类型标注说 tuple、运行时是 list，一旦有人在消费侧写 roi[4:] 之类的逻辑就会踩坑。
    """

    def test_yaml_list_normalized_to_tuple(self):
        from libs.config import AvatarConfig
        a = AvatarConfig(mouth_roi=[570, 404, 136, 56])
        assert a.mouth_roi == (570, 404, 136, 56)
        assert isinstance(a.mouth_roi, tuple)

    def test_absent_roi_stays_none(self):
        from libs.config import AvatarConfig
        assert AvatarConfig().mouth_roi is None

    def test_wrong_arity_rejected_at_load_time(self):
        """少写一个数时，报错要指向配置，而不是 _locate_mouth_synthetic 的解包行。"""
        import pytest
        from libs.config import AvatarConfig
        with pytest.raises(ValueError, match="需要 4 个整数"):
            AvatarConfig(mouth_roi=[1, 2, 3])

    def test_non_positive_size_rejected(self):
        import pytest
        from libs.config import AvatarConfig
        with pytest.raises(ValueError, match="宽高必须为正数"):
            AvatarConfig(mouth_roi=[1, 2, 0, 40])


@pytest.mark.skipif(
    not (
        Path(__file__).resolve().parents[1]
        / "data"
        / "figure"
        / "portrait_synthetic.jpg"
    ).is_file(),
    reason="public snapshot excludes local portrait assets",
)
class TestShippedSyntheticAsset:
    """随仓库提供的虚构角色底图 + ROI 缓存必须自洽。

    加这组断言的原因：底图一旦被重新裁剪/缩放（比如换了构图），
    缓存里的千分比还指着旧位置，口型会歪到下巴上，而日志一片干净。
    """

    ROOT = Path(__file__).resolve().parents[1]
    FIGURE = ROOT / "data" / "figure"
    PORTRAIT = FIGURE / "portrait_synthetic.jpg"
    CACHE = FIGURE / "mouth_cache_synthetic.json"

    def test_assets_exist(self):
        assert self.PORTRAIT.exists(), f"缺少随仓库提供的底图: {self.PORTRAIT}"
        assert self.CACHE.exists(), f"缺少 ROI 缓存: {self.CACHE}"

    def test_cache_resolution_matches_video_output(self):
        """底图分辨率必须等于输出分辨率：setup() 先按原图定位再缩放到输出，
        两者相同时 _scale_box 是恒等映射，缓存坐标可以直接当输出坐标用。

        注意：这里只解析 YAML 的 video 段，不走 load_config() 全量加载——
        全量加载会校验 dialogue 的 api_key，在没配 key 的机器上必炸；
        而 configs/default.yaml 本身是 gitignored 的，新 clone 里不存在，
        所以缺它时回退到入库的 default.example.yaml。
        """
        import json
        import yaml
        from libs.config import VideoConfig, _build

        path = self.ROOT / "configs" / "default.yaml"
        if not path.exists():
            path = self.ROOT / "configs" / "default.example.yaml"
        cfg = _build(VideoConfig, yaml.safe_load(path.read_text(encoding="utf-8"))["video"])
        d = json.loads(self.CACHE.read_text(encoding="utf-8"))
        assert (d["width"], d["height"]) == (cfg.width, cfg.height), (
            f"底图/缓存分辨率 {d['width']}x{d['height']} 与输出 "
            f"{cfg.width}x{cfg.height} 不一致，口型坐标会整体偏移")

    def test_cache_roundtrip_gives_shipped_roi(self):
        from libs.face_roi import load_cache
        hit = load_cache(self.CACHE, 1280, 720)
        assert hit is not None
        box, face = hit
        assert box == (570, 404, 136, 56)
        assert face is None          # synthetic 没有 InsightFace 人脸框

    def test_roi_lands_on_lower_middle_of_face(self):
        """粗粒度的几何自检：嘴不可能在画面上半部分，也不可能贴边。"""
        x, y, w, h = 570, 404, 136, 56
        assert 0.5 < y / 720 < 0.85          # 竖直方向在下半脸
        assert 0.35 < (x + w / 2) / 1280 < 0.65   # 水平方向居中
        assert x > 0 and y > 0 and x + w < 1280 and y + h < 720
