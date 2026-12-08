"""libs/singbox.py 的单测：点歌请求的校验 + 排队。

形状与 tests/test_singing_commands.py 的 sample_track_dict() 对齐——
保证将来接上 singing 进程时 payload 不用改。
"""
from __future__ import annotations

import pytest

from libs.singbox import (
    MAX_LYRIC_LINES,
    SingBox,
    SingRequestError,
    build_track,
)


class TestBuildTrack:
    def test_basic_shape_matches_singing_contract(self):
        t = build_track("测试曲", "你好世界\n第二行歌词")
        assert t["title"] == "测试曲"
        assert len(t["lyrics"]) == 2 and len(t["melody"]) == 1
        # 与 test_singing_commands 的 sample_track_dict 同一形状
        line = t["lyrics"][0]
        assert {"text", "start_s", "end_s", "voice"} <= set(line)
        assert line["voice"] == "avatar"
        seg = t["melody"][0]
        assert {"start_s", "end_s", "f0_mode", "f0"} <= set(seg)
        assert t["duration_s"] > 0

    def test_empty_title_rejected(self):
        with pytest.raises(SingRequestError, match="歌名不能为空"):
            build_track("  ", "歌词")

    def test_empty_lyrics_rejected(self):
        with pytest.raises(SingRequestError, match="歌词为空"):
            build_track("歌", "   \n\n  ")

    def test_too_many_lines_rejected(self):
        with pytest.raises(SingRequestError, match="行数超上限"):
            build_track("歌", "\n".join(f"第{i}行" for i in range(MAX_LYRIC_LINES + 1)))

    def test_punctuation_splits_lines(self):
        t = build_track("歌", "第一句。第二句；第三句！")
        assert [l["text"] for l in t["lyrics"]] == ["第一句", "第二句", "第三句"]

    def test_timeline_is_monotonic(self):
        t = build_track("歌", "一二三四\n五六七八九十\n一二三")
        ends = [l["end_s"] for l in t["lyrics"]]
        starts = [l["start_s"] for l in t["lyrics"]]
        assert starts == sorted(starts) and all(s < e for s, e in zip(starts, ends))
        assert t["duration_s"] == ends[-1]


class TestSingBoxQueue:
    def test_submit_and_order(self):
        box = SingBox()
        j1 = box.submit("歌A", "歌词一", now_ms=1000)
        j2 = box.submit("歌B", "歌词二", now_ms=2000)
        assert j1.job_id != j2.job_id
        assert [j.title for j in box.list_queue()] == ["歌A", "歌B"]
        assert box.pop_next().title == "歌A"

    def test_queue_full_rejected(self):
        box = SingBox(max_queue=2)
        box.submit("A", "词", now_ms=1000)
        box.submit("B", "词", now_ms=2000)
        with pytest.raises(SingRequestError, match="队列已满"):
            box.submit("C", "词", now_ms=3000)

    def test_duplicate_within_60s_deduped(self):
        box = SingBox()
        j1 = box.submit("同一首", "词", now_ms=1000)
        j2 = box.submit("同一首", "词", now_ms=30_000)   # 30s 内重复
        assert j1.job_id == j2.job_id and len(box) == 1

    def test_duplicate_after_60s_allowed(self):
        box = SingBox()
        j1 = box.submit("同一首", "词", now_ms=1000)
        box.pop_next()                                    # 唱完出队
        j2 = box.submit("同一首", "词", now_ms=70_000)   # 70s 后再点
        assert j2.job_id != j1.job_id
