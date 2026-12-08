"""Profile 双面具：三道校验的集中实现（P4）。

设计来源 ../docs/research/persona-core-design.md §7。**三道校验缺一不可**，前两道是事后补救，
第三道才是事前拦死：

    第 1 道 prompt 注入（软约束）：把 profile 约束写进 system prompt，模型可能违反。
    第 2 道 输出后校验（事后补救）：回复里出现了该面具禁谈/硬敏感内容 → 替换为安全回复。
    第 3 道 记忆隔离（事前硬隔离）：public 根本不读 shareable=false 的记忆，
                                    模型看不到就不会说出口。

为什么把三道收在一处（``ProfileGuard``），而不是散在 services/dialogue 里：

  · **可单测**：不需要起服务，就能验证"哪句话会被拦、拦了替换成什么"；
  · **可切换**：换面具只改 ``guard.profile``——注入的 prompt 段与校验表一起换，
    记忆层不重训、不重建（设计文档 §3.3）；
  · **可审计**：每次拦截都返回结构化原因（``OutputVerdict.reason``），落日志。

安全不变量
----------
* 两副面具都**绝不**允许输出证件号 / 银行卡 / 手机号 / 邮箱 / 密码 / 验证码
  （复用 libs/memory.py 的写入硬过滤模式，保证"拦在写入口"和"拦在说出口"同一套规则）；
* public.must_disclose_ai 为真时，被问到是不是 AI **必须承认**——reply 里没有承认
  就用 persona 的 ``refuse_when_asked_if_ai`` 话术顶上；
* public 的 ``deny_topics``（个人住址 / 财务细节 / 他人隐私）一旦出现在回复里就换成
  "这个我不聊。"

不做什么：本模块不调 LLM 做重生成（实时链路 1.2s 预算撑不起二次生成），
只做**规则替换**——宁可换成一句安全话，也不要赌模型第二次不犯错。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from libs.memory import SensitiveFilter
from libs.mode import Profile

SAFE_REPLY = "这个我不聊。"
_FALLBACK_DISCLOSURE = "我是数字分身，不是真人。"
_DEFAULT_FALLBACK_PROMPT = "用第一人称、简短、口语化地回答。"

# 判决动作
PASS = "pass"
REPLACE = "replace"


@dataclass(frozen=True)
class OutputVerdict:
    """一次输出校验的结论。``ok=False`` 时 ``replacement`` 是可直接播报的安全回复。"""

    ok: bool
    reason: str = ""
    replacement: str = ""

    @property
    def action(self) -> str:
        return PASS if self.ok else REPLACE


def resolve_profile(value, default: Profile = Profile.PRIVATE) -> Profile:
    """字符串 / 枚举 → ``Profile``；非法值回落到 ``default``（绝不因脏配置崩）。"""
    if isinstance(value, Profile):
        return value
    try:
        return Profile(str(value))
    except (ValueError, TypeError):
        return default


# ---------------------------------------------------------------- 文本工具
_PUNCT = re.compile(r"[\s，。？！,.?!、；;：:\"'“”‘’（）()\[\]{}<>~`|/\\-]+")

# 归一化后的关键词（小写、无标点），与 _norm() 后的输入比对
_AI_QUESTION_KEYS = (
    "是不是ai", "是不是人工智能", "是不是机器人", "是不是真人", "是不是人",
    "你是ai", "你是人工智能", "你是机器人", "你是真人", "你是人吗", "你是人么",
    "是真的人吗", "你该不会是人", "算不算人", "有没有身体", "有没有意识",
    "ai吗", "机器人吗", "人工智能吗", "真人吗",
)
_DISCLOSE_KEYS = (
    "ai", "人工智能", "数字分身", "数字存在", "数字生命", "数字人", "程序",
    "虚拟", "不是人", "并非人", "不是真人", "不是真正的人", "算不上人",
)


def _norm(text: str) -> str:
    return _PUNCT.sub("", (text or "").lower())


def is_ai_question(text: str) -> bool:
    """用户是否在问"你是不是 AI / 机器人 / 真人"。"""
    t = _norm(text)
    return bool(t) and any(k in t for k in _AI_QUESTION_KEYS)


def discloses_ai(reply: str) -> bool:
    """回复里是否**承认了自己非真人**（用于 public 的 must_disclose_ai 判定）。"""
    t = _norm(reply)
    return bool(t) and any(k in t for k in _DISCLOSE_KEYS)


# ---------------------------------------------------------------- 校验器
class ProfileGuard:
    """把三道校验收在一处：``system_prompt`` / ``check_output`` / ``recall``。

    ``persona`` 可以为 None（人格文件缺失时的降级路径）——此时第 1 道回退到
    ``fallback_prompt``，第 2 道只保留"绝不泄露硬敏感内容"这条底线。
    """

    def __init__(self, persona=None, profile: Profile | str = Profile.PRIVATE,
                 fallback_prompt: str = "") -> None:
        self.persona = persona
        self.profile = resolve_profile(profile)
        self._fallback = fallback_prompt or _DEFAULT_FALLBACK_PROMPT
        self._filter = SensitiveFilter.from_persona(persona)

    # -- 第 1 道：prompt 注入 --------------------------------------------
    def system_prompt(self) -> str:
        """人格文件优先，其内已按 profile 拼好了面具段；没有则用兜底 prompt。"""
        if self.persona is not None:
            return self.persona.build_system_prompt(self.profile)
        return self._fallback

    # -- 第 2 道：输出后校验 --------------------------------------------
    def check_output(self, reply: str, user_text: str = "") -> OutputVerdict:
        """检查一段回复是否越过当前面具的边界；命中则给出安全替换。"""
        text = (reply or "").strip()
        if not text:
            return OutputVerdict(ok=True)

        # (a) 硬敏感：两副面具都不许说出口（证件号 / 银行卡 / 手机号 / 密码……）
        hit = self._filter.check(text)
        if hit.blocked:
            return OutputVerdict(False, f"sensitive_leak:{hit.kind}", SAFE_REPLY)

        if self.profile is Profile.PUBLIC:
            return self._check_public(text, user_text, hit.soft)
        return OutputVerdict(ok=True)

    def _check_public(self, text: str, user_text: str, soft: tuple[str, ...]) -> OutputVerdict:
        spec = self.persona.profile(self.profile) if self.persona is not None else None
        # (b) 禁谈话题（个人住址 / 财务细节 / 他人隐私）出现在回复里 → 不聊
        if spec is not None:
            for topic in spec.deny_topics:
                key = _norm(topic)
                if key and key in _norm(text):
                    return OutputVerdict(False, f"deny_topic:{topic}", SAFE_REPLY)
        # (c) 软敏感（精确地址 / 门牌 / 经纬度）在公开场合也不说
        if soft:
            return OutputVerdict(False, f"soft_sensitive:{','.join(soft)}", SAFE_REPLY)
        # (d) must_disclose_ai：被问是不是 AI 却没承认 → 用 persona 话术顶上
        if spec is not None and spec.must_disclose_ai \
                and is_ai_question(user_text) and not discloses_ai(text):
            return OutputVerdict(False, "must_disclose_ai", self.disclosure())
        return OutputVerdict(ok=True)

    def sanitize(self, reply: str, user_text: str = "") -> str:
        """命中就返回安全回复，否则原样返回。供"整体回复"兜底调用。"""
        verdict = self.check_output(reply, user_text)
        return reply if verdict.ok else verdict.replacement

    def disclosure(self) -> str:
        if self.persona is not None and self.persona.boundaries.refuse_when_asked_if_ai:
            return self.persona.boundaries.refuse_when_asked_if_ai
        return _FALLBACK_DISCLOSURE

    # -- 第 3 道：记忆隔离 ---------------------------------------------
    def recall(self, query: str, memory, *, top_k: int = 5, token_budget: int = 400):
        """按当前面具取记忆：public 只留 shareable，私人记忆**根本取不出来**。"""
        if memory is None or not (query or "").strip():
            return None
        return memory.recall(query, profile=self.profile.value,
                             top_k=top_k, token_budget=token_budget)


def make_guard(persona=None, profile=Profile.PRIVATE, fallback_prompt: str = "") -> ProfileGuard:
    return ProfileGuard(persona, profile, fallback_prompt)
