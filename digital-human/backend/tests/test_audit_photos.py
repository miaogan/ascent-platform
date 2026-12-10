# -*- coding: utf-8 -*-
"""audit_photos.py 的纯逻辑部分：排序与去重。

不测 ``evaluate()``——它要 cv2 + insightface + buffalo_l，CI 里都没有。
这里只锁住"谁排前面""重复照片怎么处理"这两条不依赖图像库的规则。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit_photos.py"


def _load():
    spec = importlib.util.spec_from_file_location("audit_photos_under_test", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    # 必须先注册再执行：模块里有 dataclass，而 `from __future__ import annotations`
    # 让字段类型变成字符串，dataclasses 要回 sys.modules 查模块命名空间来解析。
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


mod = _load()


def _r(name: str, **kw):
    return mod.PhotoResult(path=Path(name), **kw)


def test_通过率优先():
    a = _r("a.jpg", score=0.9, sharpness=10)
    b = _r("b.jpg", score=1.0, sharpness=1)
    assert sorted([a, b], key=mod.rank_key)[0] is b


def test_同分比清晰度():
    a = _r("a.jpg", score=0.9, sharpness=50)
    b = _r("b.jpg", score=0.9, sharpness=200)
    assert sorted([a, b], key=mod.rank_key)[0] is b


def test_同分同清晰度比脸宽占比偏差():
    a = _r("a.jpg", score=0.9, sharpness=50, face_found=True, face_w=0.45, pose_abs=0)
    b = _r("b.jpg", score=0.9, sharpness=50, face_found=True, face_w=0.31, pose_abs=0)
    assert sorted([a, b], key=mod.rank_key)[0] is b


def test_检不出人脸时排在有脸的后面():
    """face_found=False 的脸宽偏差按 1.0 算，不该靠"没有偏差"占便宜。"""
    a = _r("a.jpg", score=0.9, sharpness=50, face_found=False)
    b = _r("b.jpg", score=0.9, sharpness=50, face_found=True, face_w=0.40, pose_abs=0)
    assert sorted([a, b], key=mod.rank_key)[0] is b


def test_重复内容只标一次():
    a = _r("a.jpg", sha256="deadbeef")
    b = _r("b.jpg", sha256="deadbeef")
    c = _r("c.jpg", sha256="deadbeef")
    d = _r("d.jpg", sha256="other")
    groups = mod.mark_duplicates([a, b, c, d])
    assert groups == 1
    assert a.dup_of == "" and d.dup_of == ""
    assert b.dup_of == "a.jpg" and c.dup_of == "a.jpg"


def test_读不了的文件不参与去重():
    a = _r("a.jpg", readable=False, sha256="")
    b = _r("b.jpg", readable=False, sha256="")
    assert mod.mark_duplicates([a, b]) == 0


def test_默认只扫图片():
    d = Path("x")
    files = mod.iter_inputs([str(d)], with_videos=False)
    assert files == []


def test_扩展名白名单(tmp_path):
    (tmp_path / "a.jpg").write_bytes(b"")
    (tmp_path / "b.PNG").write_bytes(b"")       # 大小写不敏感
    (tmp_path / "c.mp4").write_bytes(b"")
    (tmp_path / "d.txt").write_bytes(b"")
    got = {p.name for p in mod.iter_inputs([str(tmp_path)], with_videos=False)}
    assert got == {"a.jpg", "b.PNG"}
    got_v = {p.name for p in mod.iter_inputs([str(tmp_path)], with_videos=True)}
    assert got_v == {"a.jpg", "b.PNG", "c.mp4"}


def test_单个文件也要能扫(tmp_path):
    f = tmp_path / "solo.jpg"
    f.write_bytes(b"")
    assert mod.iter_inputs([str(f)], with_videos=False) == [f]


def test_不存在的路径不报错():
    assert mod.iter_inputs([str(Path("nope-does-not-exist"))], with_videos=False) == []


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
