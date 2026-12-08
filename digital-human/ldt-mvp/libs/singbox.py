"""点歌台请求盒：/sing/request 的校验 + 排队，独立于传输层可单测。

为什么单独一个模块
------------------
点歌有两层容易糊在一起的东西，这里拆开：

* **校验与排队**（本模块，纯逻辑、零依赖、可单测）：歌词文本怎么切成
  ``LyricLine``、时长怎么按字数均分估算、最多排几首、重复提交怎么去重。
* **真正触达唱歌进程**（services/api 侧）：唱歌是多进程的，
  ``svc_cmds["singing"]`` 队列在 supervisor 进程里，API 是另一个进程——
  本模块**不假装能跨进程**，只把请求验好、排好，交一个干净的 ``SongTrack``
  给调用方；调用方能不能真把它送进 singing 进程，由它如实上报。

与 test_singing_commands.py 里 sample_track_dict() 的关系
-------------------------------------------------------
那个测试钉住了 supervisor→singing 的 payload 形状（lyrics/melody 都是 dict）。
本模块产出的 ``SongTrack.to_job_dict()`` 走同一个形状，保证**一旦接上进程，
payload 不用改**——演示模式与真接管之间只差"谁来消费这个 dict"。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

MAX_TITLE_CHARS = 60
MAX_LYRIC_LINES = 64
MAX_LINE_CHARS = 60
DEFAULT_LINE_SEC = 3.0      # 一行歌词的估算时长（无旋律时的兜底）
MAX_QUEUE = 8               # 点歌队列上限，满了拒收


class SingRequestError(ValueError):
    """点歌请求不合法（空标题/歌词空/超上限）。"""


@dataclass(frozen=True)
class SingJob:
    """一条已校验的点歌请求。``track`` 是可进 singing 的 SongTrack dict。"""

    job_id: int
    title: str
    track: dict           # SongTrack dict 形状（lyrics/melody 都是 dict）
    submitted_ms: int
    source: str = "web"   # web / danmaku / admin

    @property
    def line_count(self) -> int:
        return len(self.track.get("lyrics") or [])


def _split_lyrics(text: str) -> list[str]:
    """把用户粘贴的歌词文本切成行：按换行/中文句号/分号断，去空白行。"""
    import re
    raw = re.split(r"[\n\r。；;！!？?]+", text or "")
    lines = [ln.strip() for ln in raw if ln and ln.strip()]
    return lines


def build_track(title: str, lyrics_text: str, *, line_sec: float = DEFAULT_LINE_SEC) -> dict:
    """把"歌名 + 一段歌词文本"做成 SongTrack dict（行级对齐，时长按行均分估算）。

    无旋律信息（f0）时走 notes 兜底：这是演示/占位路径，真唱歌要后期补
    旋律（forced alignment / 用户上传 MIDI）。校验失败抛 SingRequestError。
    """
    title = (title or "").strip()
    if not title:
        raise SingRequestError("歌名不能为空")
    if len(title) > MAX_TITLE_CHARS:
        raise SingRequestError(f"歌名超长（>{MAX_TITLE_CHARS} 字）")

    lines = _split_lyrics(lyrics_text)
    if not lines:
        raise SingRequestError("歌词为空——请粘贴至少一行歌词")
    if len(lines) > MAX_LYRIC_LINES:
        raise SingRequestError(f"歌词行数超上限（>{MAX_LYRIC_LINES} 行）")
    for ln in lines:
        if len(ln) > MAX_LINE_CHARS:
            raise SingRequestError(f"有歌词行超 {MAX_LINE_CHARS} 字：{ln[:20]}…")

    lyrics, t = [], 0.0
    for ln in lines:
        dur = max(1.5, min(line_sec * max(1, len(ln)) / 6.0, 8.0))  # 长行多给点时间
        lyrics.append({"text": ln, "start_s": round(t, 2), "end_s": round(t + dur, 2),
                       "voice": "avatar"})
        t += dur
    # 旋律占位：整段一个 notes 段，引擎按自己 schema 消费/降级
    melody = [{"start_s": 0.0, "end_s": round(t, 2), "f0_mode": "notes", "f0": "C4",
               "tempo_bpm": 120.0}]
    return {"title": title, "lyrics": lyrics, "melody": melody,
            "source_dry_path": "", "duration_s": round(t, 2)}


@dataclass
class SingBox:
    """点歌队列（单进程内）。线程安全交给调用方（API 侧已单线程 event loop）。"""

    max_queue: int = MAX_QUEUE
    _seq: int = 0
    _queue: list[SingJob] = field(default_factory=list)
    _recent_titles: dict[str, int] = field(default_factory=dict)  # title → 上次提交 ms

    def submit(self, title: str, lyrics_text: str, *, source: str = "web",
               now_ms: int | None = None) -> SingJob:
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        track = build_track(title, lyrics_text)              # 先校验（可能抛错）
        if len(self._queue) >= self.max_queue:
            raise SingRequestError(f"点歌队列已满（{self.max_queue} 首），请等主播唱完")
        # 同一首歌 60s 内重复点 → 去重（防刷屏），不算错误，返回已存在那条
        last = self._recent_titles.get(track["title"], 0)
        if now - last < 60_000:
            for j in self._queue:
                if j.title == track["title"]:
                    return j
        self._seq += 1
        job = SingJob(job_id=self._seq, title=track["title"], track=track,
                      submitted_ms=now, source=source)
        self._queue.append(job)
        self._recent_titles[track["title"]] = now
        return job

    def pop_next(self) -> SingJob | None:
        """取队列里最早一首（消费端用；演示模式下只是看看）。"""
        return self._queue.pop(0) if self._queue else None

    def list_queue(self) -> list[SingJob]:
        return list(self._queue)

    def clear(self) -> None:
        self._queue.clear()
        self._recent_titles.clear()

    def __len__(self) -> int:
        return len(self._queue)


def make_box(max_queue: int = MAX_QUEUE) -> SingBox:
    return SingBox(max_queue=max_queue)


# ---------------------------------------------------------------- 弹幕点歌口令（E）
def parse_song_request(text: str) -> str | None:
    """从弹幕文本识别点歌口令，返回歌名；不是点歌弹幕返回 None。

    支持：
      点歌《光辉岁月》 / 点歌 光辉岁月 / 点一首《X》 / 来首 X / 想听 X
    只提取歌名（弹幕给不出歌词），歌词由接管端后补——见 services/api 的
    弹幕点歌分支（占位歌词 + 如实标 queued）。
    """
    import re
    t = (text or "").strip()
    if not t:
        return None
    # 书名号优先（最明确）：口令词 + 《歌名》
    m = re.search(r"(?:点歌|点一首|来一首|来首|想听|唱一?首?)\s*[《「](.+?)[》」]", t)
    if m:
        return m.group(1).strip() or None
    # 无书名号：口令词 + 裸歌名（取到行尾，去掉尾随语气词）
    m = re.search(r"(?:点歌|点一首|来一首|来首|想听|唱一?首?)\s+(.+)$", t)
    if m:
        name = re.sub(r"[~～!！。.\s]+$", "", m.group(1).strip())
        return name or None
    return None
