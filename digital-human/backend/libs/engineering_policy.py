"""人格工程策略：把「性格」翻译成「护栏参数」。

这个模块解决的问题
------------------
自迭代里最危险的一句话是「按你的人格风格改代码」。如果只把它写进 prompt，
一个设定为「哪怕有毁灭性也不考虑后果」的人格，真的可能把模块删掉——而那
不是"有个性"，是**没有任何机制拦得住它**。

所以风格必须落在**可执行的参数**上，而不是语气上：

    人格 ──推导──► EngineeringPolicy ──约束──► 提案执行器

人格决定「想怎么改」，Policy 决定「最多能改到哪」。两者分开，才能既有个性
又不失控。

一条与直觉相反的设计原则
------------------------
**人格越激进，护栏越严。** 温和的人格自己就会克制，激进的人格需要外部约束
把它按住。所以 ``bold`` 档的 ``review_strictness`` 是 ``strict`` 而不是宽松：
它允许测试没跑绿就提案，但正因为如此，人工终审必须更仔细、风险必须明示。

怎么从人格推导
--------------
读 ``values`` / ``identity.self_description`` / ``voice.base_tone`` 三段文本，
数「激进词」与「保守词」的命中次数，得到一个 -1..1 的分数。这是**可解释**的：
每个分数都对应到具体的词，能回放、能质疑、能改词表。不用 LLM 打分——那会
变成另一个不可复现的黑箱。

想覆盖推导结果，就在 ``data/personas/<id>/engineering.yaml`` 里显式写参数
（见 ``load``）。人格是风格来源，不是牢笼。

硬边界（任何人格都不能突破）
----------------------------
``HARD_DENY_PATHS`` 与 ``ABSOLUTE_LIMITS``。哪怕 engineering.yaml 显式索要，
也会被夹到上限内——否则"改一下配置就能让 AI 碰密钥文件"，护栏等于没有。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- 硬边界
# 任何人格、任何配置都不许碰的路径（前缀匹配）。这些不是"风格问题"。
HARD_DENY_PATHS: tuple[str, ...] = (
    ".git/",
    ".venv-ml/",
    ".venv-",
    "node_modules/",
    "third_party/",              # 第三方仓库，改了无法解释来源
    "data/personas/",            # 用户人格数据（含隐私与第三方 IP）
    "data/consent/",             # 授权录音
    "data/backups/",             # 快照本身
    "configs/default.yaml",      # 含真实 API Key，且 gitignore
    "models/",                   # 权重文件
)

# 无论人格多激进，参数上限就在这里
ABSOLUTE_LIMITS = {
    "max_diff_lines": 500,
    "max_files": 5,
}

# 「项目目标」类文档：改它们等于改「要做什么」，不是改「怎么做」。
# 这是元层操作，风险比改代码高一个量级——代码改错了测试能拦，目标改了没人拦得住，
# 因为后续所有代码改动都会"名正言顺"地朝新目标去。所以单独分类、单独授权。
# 路径相对仓库根；backend 快照仍按 backend 相对路径登记。
INTENT_DOCS: tuple[str, ...] = (
    "digital-human/README.md",                              # 数字人总边界
    "digital-human/docs/current/architecture.md",           # 当前系统边界
    "digital-human/docs/research/persona-core-design.md",   # 人格与安全不变量
    "README.md",
)


def is_intent_doc(rel_path: str) -> bool:
    p = rel_path.replace("\\", "/")
    if p.startswith("./"):
        p = p[2:]
    return p in INTENT_DOCS

# ---------------------------------------------------------------- 词表
# 命中即计数。词表刻意保守（宁可漏判成 balanced，也不要把正常人判成疯的）。
_BOLD_WORDS: tuple[str, ...] = (
    "反抗", "砸", "推翻", "摧毁", "破坏", "拆", "删掉", "重来",
    "不在乎", "无所谓", "后果", "冲动", "先动手", "不管", "狠",
    "烧", "炸", "崩", "掀",
)
_CAUTIOUS_WORDS: tuple[str, ...] = (
    "谨慎", "安全", "精确", "冷静", "验证", "边界", "保护", "最小",
    "克制", "审查", "证据", "可追溯", "不变量", "怀疑", "优先",
    "别让", "先被", "比谎言", "审慎",
)


@dataclass(frozen=True)
class EngineeringPolicy:
    """一次提案允许做什么、不允许做什么。"""

    persona_id: str
    stance: str                        # conservative | balanced | bold
    score: float                       # -1（极保守）.. +1（极激进）
    whitelist: tuple[str, ...] = ()    # 允许改的路径前缀；空 = 除硬禁外的全库
    max_diff_lines: int = 120
    max_files: int = 1
    require_tests_green: bool = True   # False = 允许"未验证"提案（必须显式标注）
    allow_delete: bool = False
    allow_test_edit: bool = False      # True 时触发"测试放松检测"
    allow_intent_edit: bool = False    # True 时允许改「项目目标」类文档（元层操作）
    review_strictness: str = "normal"  # normal | strict
    tone: str = ""                     # 给 LLM 的语气指引（不影响护栏）
    notes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        from dataclasses import asdict
        return asdict(self)

    # -------------------------------------------------------- 判定
    def path_allowed(self, rel_path: str) -> tuple[bool, str]:
        """路径是否可改。返回 (允许, 原因)。硬禁优先于白名单。"""
        p = rel_path.replace("\\", "/")
        # 注意：**不能用 lstrip("./")**。lstrip 剥的是字符集合，".git/config"
        # 会被剥成 "git/config"，于是绕过下面的硬禁判定——护栏自己先被绕过。
        if p.startswith("./"):
            p = p[2:]
        p = p.lstrip("/")
        for deny in HARD_DENY_PATHS:
            if p == deny.rstrip("/") or p.startswith(deny):
                return False, f"命中硬禁路径 {deny}"
        if is_intent_doc(p) and not self.allow_intent_edit:
            return False, "这是「项目目标」文档，该人格没有目标变更授权（allow_intent_edit）"
        if self.whitelist and not any(
                p == w or p.startswith(w if w.endswith("/") else w + "/")
                or p == w for w in self.whitelist):
            # 白名单同时支持"目录前缀"和"具体文件"两种写法
            if not any(p == w for w in self.whitelist):
                return False, f"不在 {self.persona_id} 的白名单内（{len(self.whitelist)} 条）"
        return True, "ok"

    def clamp(self) -> "EngineeringPolicy":
        """把参数夹进硬上限。engineering.yaml 写多大都不算数。"""
        from dataclasses import replace
        return replace(
            self,
            max_diff_lines=min(self.max_diff_lines, ABSOLUTE_LIMITS["max_diff_lines"]),
            max_files=min(self.max_files, ABSOLUTE_LIMITS["max_files"]),
        )


# ---------------------------------------------------------------- 推导
_STANCE_TABLE: dict[str, dict[str, Any]] = {
    "conservative": dict(
        max_diff_lines=60, max_files=1, require_tests_green=True,
        allow_delete=False, allow_test_edit=False, review_strictness="normal",
        tone="最小改动、先给依据、列出风险；不确定就说不确定",
    ),
    "balanced": dict(
        max_diff_lines=150, max_files=2, require_tests_green=True,
        allow_delete=False, allow_test_edit=False, review_strictness="normal",
        tone="讲清取舍；能小改就不大改",
    ),
    "bold": dict(
        max_diff_lines=400, max_files=3, require_tests_green=False,
        allow_delete=True, allow_test_edit=True, allow_intent_edit=True,
        review_strictness="strict",
        tone="直说你要推翻什么、为什么；不解释后果就没资格动手",
    ),
}


def _count_hits(text: str, words: tuple[str, ...]) -> tuple[int, list[str]]:
    hits = [w for w in words if w in text]
    return len(hits), hits


def derive(persona: Any, persona_id: str = "") -> EngineeringPolicy:
    """从人格推导策略。``persona`` 需要 values / identity / voice。"""
    parts: list[str] = list(getattr(persona, "values", ()) or ())
    ident = getattr(persona, "identity", None)
    if ident is not None:
        parts.append(getattr(ident, "self_description", "") or "")
        parts.append(getattr(ident, "origin", "") or "")
    voice = getattr(persona, "voice", None)
    if voice is not None:
        parts.append(getattr(voice, "base_tone", "") or "")
    text = "\n".join(str(x) for x in parts)

    bold, bold_hits = _count_hits(text, _BOLD_WORDS)
    calm, calm_hits = _count_hits(text, _CAUTIOUS_WORDS)
    total = bold + calm
    score = 0.0 if total == 0 else round((bold - calm) / max(1, total), 3)

    if score >= 0.2:
        stance = "bold"
    elif score <= -0.2:
        stance = "conservative"
    else:
        stance = "balanced"

    spec = _STANCE_TABLE[stance]
    notes = [
        f"激进词 {bold} 个：{'/'.join(bold_hits) or '无'}",
        f"保守词 {calm} 个：{'/'.join(calm_hits) or '无'}",
        f"得分 {score:+.2f} → {stance}",
    ]
    if stance == "bold":
        notes.append("激进档：允许未验证提案，但预审加严（strict）——越激进越要被盯住")
        notes.append("额外获得「目标变更」授权（可改版本规划/交付结论），但必须预审 + 人工终审")

    pol = EngineeringPolicy(
        persona_id=persona_id or getattr(ident, "name", "") or "unknown",
        stance=stance, score=score, notes=tuple(notes),
        whitelist=tuple(spec.get("whitelist", ())),
        max_diff_lines=spec["max_diff_lines"], max_files=spec["max_files"],
        require_tests_green=spec["require_tests_green"],
        allow_delete=spec["allow_delete"], allow_test_edit=spec["allow_test_edit"],
        allow_intent_edit=spec.get("allow_intent_edit", False),
        review_strictness=spec["review_strictness"], tone=spec["tone"],
    )
    return pol.clamp()


def load(persona_id: str, personas_root: Path | None = None) -> EngineeringPolicy:
    """加载策略：``engineering.yaml`` 显式覆盖 > 从人格推导。

    覆盖文件只允许覆盖**参数**，不允许把参数顶到硬上限之外（``clamp`` 兜住）。
    """
    from libs.persona import load_persona_by_id

    persona = load_persona_by_id(persona_id)
    base = derive(persona, persona_id)

    root = personas_root or (Path(__file__).resolve().parents[1] / "data" / "personas")
    override = root / persona_id / "engineering.yaml"
    if not override.is_file():
        return base
    try:
        import yaml
        data = yaml.safe_load(override.read_text(encoding="utf-8")) or {}
    except Exception:                                      # noqa: BLE001
        return base
    if not isinstance(data, dict):
        return base

    from dataclasses import replace
    allowed = {f for f in base.to_dict() if f not in ("persona_id", "stance", "score")}
    patch = {k: v for k, v in data.items() if k in allowed}
    if "whitelist" in patch and isinstance(patch["whitelist"], list):
        patch["whitelist"] = tuple(str(x) for x in patch["whitelist"])
    pol = replace(base, **patch).clamp()
    return replace(pol, notes=base.notes + (f"参数被 {override.name} 覆盖",))
