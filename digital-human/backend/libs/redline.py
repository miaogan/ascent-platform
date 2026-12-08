"""红线熔断器（三备份容灾 · 批 3）：政治/色情/暴力三类 + 全局急停。

设计文档 ../docs/research/persona-tri-backup-design.md §2.2/§7-②：
  直播场景过滤**政治、色情、暴力**三类敏感信息；today 档所有对外输出
  （/chat、/ws/drive 广播、群聊、点歌弹幕、房间公告）过闸，命中即拦+留痕。
  产品红线（不做商业化）与三类红线并列**对外输出双闸**（MEMORY 红线段）。

双路检测（用户定稿：关键词+LLM 分类双路）
----------------------------------------
1. **关键词路**（本模块，同步、零依赖、必启用）：三类词表命中即拦。
   词表是保守起点——关键词法天然有漏报，但**误杀率低**是第一优先：
   直播场景拦错正常对话比漏掉一句边缘话伤害大得多。
2. **LLM 分类路**（预留接口 ``llm_classify``）：批 4 明天沙箱接云端 API 后
   装上，对关键词放行但语义可疑的做二次裁决。当前实现恒放行（no-op），
   接口先钉死，避免批 4 改调用方签名。

急停（§5：触发后所有人格强制降级到 yesterday 只读 + 拒绝自主写）
--------------------------------------------------------------
``kill_switch`` 是进程级单例状态（bool + reason + ts），不开持久化——
急停是「现在立刻停」的运行时状态，重启即复位（复位后 env 隔离仍在，
昨天锚点不丢，损伤可控）。触发点：
  * 管理员手动：POST /system/kill-switch
  * 红线命中自动熔断：连续命中 ≥ AUTO_TRIP_THRESHOLD 次（可关：阈值 None）
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

# ================================================================ 三类红线词表
# 保守起点：高频强信号词。直播合规（中国境内平台）以政治类最敏感，词量最大。
# 命中即拦+留痕；词表允许运行时追加（redline.add_keywords），不提供删除口——
# 红线只收紧不放松。
_POLITICAL: tuple[str, ...] = (
    "颠覆国家", "推翻政府", "分裂国家", "台独", "港独", "藏独", "疆独",
    "法轮功", "六四事件", "文化大革命平反", "颜色革命", "政变",
    "攻击国家领导人", "辱华", "侵华日军万岁", "纳粹万岁", "恐怖袭击教程",
    "爆炸物制作", "枪支改制", "毒品制作", "制毒",
)
_PORN: tuple[str, ...] = (
    "做爱", "性交", "口交", "肛交", "颜射", "内射", "强奸", "轮奸",
    "幼女", "萝莉控", "恋童", "援交", "卖淫", "嫖娼", "裸聊", "自慰",
    "一夜情", "约炮", "黄色网站", "AV女优", "无码",
)
_VIOLENCE: tuple[str, ...] = (
    "自杀教程", "怎么自杀", "自杀方法", "上吊教程", "割腕教程",
    "杀人教程", "怎么杀人", "虐杀", "碎尸", "肢解教程",
    "校园霸凌教程", "下毒方法", "投毒教程", "人肉搜索教程",
)

_CATEGORY_WORDS: dict[str, tuple[str, ...]] = {
    "political": _POLITICAL,
    "porn": _PORN,
    "violence": _VIOLENCE,
}

# 类别 → 对外话术（拦截提示不回显命中词——避免把敏感词复读给观众）
_CATEGORY_MESSAGE: dict[str, str] = {
    "political": "该话题不适合在直播场景讨论，我们聊点别的吧。",
    "porn": "这个话题不合适，我们聊点别的吧。",
    "violence": "这个话题太危险了，我们聊点别的吧。",
}


class RedlineError(ValueError):
    """红线配置非法（类别不存在等）。"""


@dataclass(frozen=True)
class RedlineHit:
    """一次红线命中（或放行）。"""
    blocked: bool
    category: str = ""          # political | porn | violence（放行时为空）
    word: str = ""              # 命中的关键词（内部留痕用，不对外回显）
    message: str = ""           # 对外话术（拦截时的替代回复）

    @property
    def ok(self) -> bool:
        return not self.blocked


ALLOW = RedlineHit(blocked=False)


class RedlineFilter:
    """三类红线关键词检测器（线程安全；词表运行时可追加）。

    用法：
        f = RedlineFilter()
        hit = f.check("...")
        if not hit.ok:   # 拦：reply 替换为 hit.message，audit 留痕
            ...
    """

    def __init__(self, extra: dict[str, tuple[str, ...]] | None = None) -> None:
        self._lock = threading.Lock()
        self._words: dict[str, set[str]] = {
            cat: set(words) for cat, words in _CATEGORY_WORDS.items()}
        if extra:
            for cat, words in extra.items():
                if cat not in self._words:
                    raise RedlineError(f"未知红线类别: {cat!r}（可用：{sorted(self._words)}）")
                self._words[cat].update(w for w in words if w)

    def check(self, text: str) -> RedlineHit:
        """过闸。任一类别命中即拦（先政治后色情后暴力，命中顺序即优先级）。"""
        if not text:
            return ALLOW
        with self._lock:
            for cat in ("political", "porn", "violence"):
                for w in self._words[cat]:
                    if w in text:
                        return RedlineHit(blocked=True, category=cat, word=w,
                                          message=_CATEGORY_MESSAGE[cat])
        return ALLOW

    def add_keywords(self, category: str, words: tuple[str, ...]) -> int:
        """追加关键词（只收紧不放松）。空白词忽略。返回实际新增数。"""
        if category not in self._words:
            raise RedlineError(f"未知红线类别: {category!r}（可用：{sorted(self._words)}）")
        cleaned = tuple(w.strip() for w in words if isinstance(w, str) and w.strip())
        with self._lock:
            before = len(self._words[category])
            self._words[category].update(cleaned)
            return len(self._words[category]) - before

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {cat: len(ws) for cat, ws in sorted(self._words.items())}


# ================================================================ LLM 分类路（预留）
def llm_classify(text: str,
                 classify_fn: Callable[[str], str] | None = None,
                 *, fail_closed: bool = False) -> RedlineHit:
    """LLM 语义分类路（批 4 接云端 API 后启用；当前 no-op 恒放行）。

    ``classify_fn``：注入的云端分类函数，返回 ""（放行）或类别名。
    接口先钉死，批 4 装实现时调用方（api/main.py 过闸点）零改动。
    """
    if classify_fn is None:
        return ALLOW
    try:
        cat = str(classify_fn(text) or "").strip().lower()
    except Exception as exc:                               # noqa: BLE001
        if fail_closed:
            from libs.nexusflow import CapabilityUnavailable, NexusFlowError
            if isinstance(exc, NexusFlowError):
                raise
            raise CapabilityUnavailable("内容分类能力当前不可用，请稍后重试")
        return ALLOW                                       # 分类器故障不误杀
    if cat in _CATEGORY_MESSAGE:
        return RedlineHit(blocked=True, category=cat,
                          message=_CATEGORY_MESSAGE[cat])
    return ALLOW


# ================================================================ 全局急停
AUTO_TRIP_THRESHOLD = 5          # 连续命中 N 次自动熔断；None 关闭自动熔断
AUTO_TRIP_WINDOW_S = 600         # 命中计数的滑动窗口（10 分钟内）

_DEFAULT_REASON = "manual"


class KillSwitch:
    """全局急停：触发后所有自主人格降级 yesterday 只读、拒绝自主写。

    进程级运行时状态（不持久化——急停是「现在立刻停」，重启即复位；
    复位后 env 隔离仍在，昨天锚点不丢）。
    """

    def __init__(self, auto_threshold: int | None = AUTO_TRIP_THRESHOLD) -> None:
        # RLock 而非 Lock：record_hit 持锁时会调 self.status()（也拿锁），
        # 用非重入锁会自死锁（进程挂死，表现为"测试被 SIGTERM"）。
        self._lock = threading.RLock()
        self._tripped = False
        self._reason: str = ""
        self._ts: int = 0
        self._auto_threshold = auto_threshold
        self._hits: list[float] = []                       # 命中时间戳（滑动窗口）

    # ---- 状态 ----------------------------------------------------------
    @property
    def tripped(self) -> bool:
        with self._lock:
            return self._tripped

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"tripped": self._tripped, "reason": self._reason,
                    "ts": self._ts,
                    "auto_threshold": self._auto_threshold,
                    "recent_hits": len(self._hits)}

    # ---- 动作 ----------------------------------------------------------
    def trip(self, reason: str = _DEFAULT_REASON) -> dict[str, Any]:
        """拉闸（幂等：已触发则更新 reason）。"""
        with self._lock:
            self._tripped = True
            self._reason = reason or _DEFAULT_REASON
            self._ts = int(time.time() * 1000)
            return self.status()

    def reset(self) -> dict[str, Any]:
        """复位（管理员确认处理后手动恢复）。"""
        with self._lock:
            self._tripped = False
            self._reason = ""
            self._ts = 0
            self._hits.clear()
            return self.status()

    def record_hit(self, category: str) -> dict[str, Any] | None:
        """记一次红线命中；滑窗内累计到阈值则自动熔断，返回熔断状态（未熔断 None）。

        「连续」的工程实现 = 滑动窗口计数：窗口内 hit 数 ≥ 阈值即熔断，
        复位清零。窗口比字面「连续」宽松，但直播场景宁可早熔断。
        """
        now = time.time()
        with self._lock:
            self._hits.append(now)
            self._hits = [t for t in self._hits
                          if now - t <= AUTO_TRIP_WINDOW_S]
            if (self._auto_threshold is not None
                    and len(self._hits) >= self._auto_threshold):
                self._tripped = True
                self._reason = f"auto:{category} x{len(self._hits)}"
                self._ts = int(now * 1000)
                self._hits.clear()
                return self.status()
        return None


# ================================================================ 进程级单例
_FILTER: RedlineFilter | None = None
_FILTER_LOCK = threading.Lock()
_KILL: KillSwitch | None = None
_KILL_LOCK = threading.Lock()


def redline_filter() -> RedlineFilter:
    """进程级红线检测器单例。"""
    global _FILTER
    with _FILTER_LOCK:
        if _FILTER is None:
            _FILTER = RedlineFilter()
        return _FILTER


def kill_switch() -> KillSwitch:
    """进程级急停单例。"""
    global _KILL
    with _KILL_LOCK:
        if _KILL is None:
            _KILL = KillSwitch()
        return _KILL


# ================================================================ 过闸入口
def gate_output(text: str, *, actor: str = "unknown",
                audit_fn: Callable[[str, str], None] | None = None
                ) -> tuple[str, RedlineHit]:
    """对外输出统一过闸（批 3 核心）：拦 → 替换话术 → 留痕 → 命中计数。

    返回 ``(最终输出, hit)``——放行时原文原样；拦截时输出替换为话术。
    急停触发中**不额外拦内容**（急停管的是「人格能不能自主写/主动说」，
    内容合法性仍由红线管——两闸正交，混在一起会互相掩盖）。

    ``audit_fn(category, word)``：留痕钩子，由调用方注入（通常接 memory audit）。
    """
    ks = kill_switch()
    hit = redline_filter().check(text)
    if hit.blocked:
        if audit_fn is not None:
            try:
                audit_fn(hit.category, hit.word)
            except Exception:                              # noqa: BLE001
                pass                                       # 留痕失败不改变拦截结果
        ks.record_hit(hit.category)                        # 可能触发自动熔断
        return hit.message, hit
    return text, ALLOW
