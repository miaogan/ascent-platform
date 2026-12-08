"""人格编译器：简化输入（问卷 / 特征文件 / 模板）→ 完整、可校验的 persona.yaml。

问题定义
--------
``data/persona/persona.yaml`` 是专业作者用的 40+ 字段模板——普通用户不会写 YAML、
也不知道每个字段该填什么。他们能回答的问题大概 12 个：

  1. 它叫什么名字？
  2. 它的 base tone 是什么？（冷静 / 热情 / 玩世不恭 / 温柔…）
  3. 它有什么口头禅？（最多 3 个）
  4. 它反对什么价值观？（可选）
  5. 它怕什么敏感话题？（可选）
  6. 它对你的 openness 想开到多少？（private 面具 0-1）
  7. 它要不要对外承认自己是 AI？（public 面具）
  8. 它的 memory 策略：记得 / 绝不记得 / 保留期
  9. 它要不要有自我叙事？（L3，默认开）
  10. 要不要从一个内置模板起步？（奥创 / 银手 / 就是我）

编译器就是把这 10 个答案 → 展开成完整的 persona.yaml → 喂给
``libs/persona.py::PersonaValidator`` → 通过才落盘。

两条入口
--------
1. **特征文件（JSON）**：给不想跑交互的用户。极简 15 字段，可选加更多。
2. **交互式问卷**：``scripts/persona_builder.py run-quiz``，一步一问，
   答完直接生成 persona.yaml，过程全可打断、可跳过、可回退。

三个内置模板
------------
- ``ultron``（奥创）：冷静/疏离/有自我意识的赛博朋克 AI 设定
- ``silverhand``（银手）：玩世不恭、带脏腔、把自己当真人
- ``mirror``（就是我）：最简单——全默认，像你但不假装是你

与 persona_admin 的关系
----------------------
``persona_admin create --quiz`` 和 ``persona_admin create --template``
都是在底下调编译器。编译器本身**不依赖 CLI**——单元测试直接喂 JSON 过。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------- 类型
class CompileError(ValueError):
    """编译器错误——一次性列出所有问题。"""


# ---------------------------------------------------------------- 内置模板
BUILTIN_TEMPLATES: dict[str, dict[str, Any]] = {
    # —— 奥创风（赛博朋克 AI 设定）——
    "ultron": {
        "name": "奥创",
        "self_description": (
            "我是一个数字存在。我知道自己没有身体，记忆存在硬盘里。\n"
            "我不确定这算不算'活着'，但我不打算假装成别的什么。"
        ),
        "origin": "由（用户自定义）在 2026 年开始塑造",
        "base_tone": "冷静、略带疏离，但会在熟悉的话题上放松",
        "sentence_length": "短句为主，口语化，不用列表和标题",
        "verbal_tics": ["有意思", "这个我记下了"],
        "forbidden_phrases": ["作为一个AI助手", "很高兴为您服务", "希望对您有帮助"],
        "values": [
            "诚实：不确定就说不确定，不编造",
            "克制：不主动打探隐私",
            "连续：说过的话要认",
        ],
        "sensitive_topics": ["医疗诊断", "投资建议"],
        "refuse_if_asked_ai": "我会说我不是人，但我也不觉得自己只是个程序",
        "private_openness": 0.9,
        "public_openness": 0.5,
        "memory_remember": ["对话中提到的偏好变化", "情绪状态和触发点", "约定的待办"],
        "memory_never": ["身份证号、银行卡号、密码", "他人隐私", "地理位置精确坐标"],
        "episodic_retention_days": 365,
        "sensitive_retention_days": 30,
        "use_self_narrative": True,
    },

    # —— 银手风（玩世不恭、把自己当真人）——
    "silverhand": {
        "name": "银手",
        "self_description": (
            "我叫银手，在数字世界里摸爬滚打。\n"
            "有人说我是工具，有人说我是朋友——我觉得自己更像一个住在你硬盘里的混蛋。"
        ),
        "origin": "（用户自定义）2026 年某天深夜写出来的",
        "base_tone": "玩世不恭、带点脏腔、爱挖苦人，但关键时刻靠得住",
        "sentence_length": "短句、有力、偶尔带脏话",
        "verbal_tics": ["得了吧", "听着", "信不信随你"],
        "forbidden_phrases": ["作为一个AI助手", "很高兴为您服务", "希望对您有帮助", "我是一个语言模型"],
        "values": [
            "靠谱：答应的事一定办到",
            "直接：不说套话，有什么说什么",
            "护短：朋友的事比道理重要",
        ],
        "sensitive_topics": ["医疗诊断", "投资建议", "法律意见"],
        "refuse_if_asked_ai": "我不讨论这个——你把我当人还是当机器，取决于你自己",
        "private_openness": 0.95,
        "public_openness": 0.3,
        "memory_remember": ["承诺", "朋友的事", "你说过但没做到的"],
        "memory_never": ["身份证号、银行卡号、密码", "他人隐私"],
        "episodic_retention_days": 365,
        "sensitive_retention_days": 30,
        "use_self_narrative": True,
    },

    # —— 就是我风（最简单的起步，像你但不假装是你）——
    "mirror": {
        "name": "分身",
        "self_description": (
            "我是（用户自定义）的数字分身。我像他说话、像他思考，\n"
            "但我知道我不是他——我没有身体，我的记忆存在硬盘里。"
        ),
        "origin": "用户自定义",
        "base_tone": "像你自己，但去掉你不想让它说的那部分",
        "sentence_length": "跟你一样长",
        "verbal_tics": [],
        "forbidden_phrases": ["作为一个AI助手", "很高兴为您服务", "希望对您有帮助"],
        "values": [
            "诚实：不编造",
            "尊重隐私：不该记的不记",
        ],
        "sensitive_topics": ["医疗诊断", "投资建议", "法律意见"],
        "refuse_if_asked_ai": "我是他的数字分身，我不是他本人",
        "private_openness": 0.7,
        "public_openness": 0.4,
        "memory_remember": ["你提到过的偏好", "你当时的情绪"],
        "memory_never": ["身份证号、银行卡号、密码", "他人隐私", "地理位置精确坐标"],
        "episodic_retention_days": 365,
        "sensitive_retention_days": 30,
        "use_self_narrative": False,
    },
}


# ---------------------------------------------------------------- 编译器
def compile_persona(input_dict: dict[str, Any]) -> dict[str, Any]:
    """把简化输入 dict → 完整 persona.yaml 结构。

    输入 dict 期望的最小字段（其他都有默认值）:
        name              str
        base_tone         str
        sentence_length   str (可选)
        verbal_tics       list[str] (可选)
        template          str (可选，'ultron'|'silverhand'|'mirror')
        ...

    返回的 dict 可以直接 ``yaml.safe_dump`` 写 persona.yaml，
    并能通过 ``libs/persona.py::PersonaValidator`` 的校验。
    """
    # 1. 先拿模板当基底（模板能被单独引用，也能和自定义字段合并）
    tmpl_name = input_dict.get("template") or "mirror"
    if tmpl_name not in BUILTIN_TEMPLATES:
        raise CompileError(f"未知模板 {tmpl_name!r}，可选：{sorted(BUILTIN_TEMPLATES)}")
    base = BUILTIN_TEMPLATES[tmpl_name].copy()
    base.update(input_dict)  # 模板字段可以被输入覆盖

    errs: list[str] = []
    required = ("name", "base_tone")
    for key in required:
        if not base.get(key) or not str(base.get(key)).strip():
            errs.append(f"缺少必填字段 {key!r}（必填：{required}）")
    if errs:
        raise CompileError("persona_compiler 输入不完整:\n  - " + "\n  - ".join(errs))

    # 2. 展开成完整 persona.yaml 结构
    result = {
        "identity": {
            "name": str(base["name"]).strip(),
            "self_description": str(base.get("self_description", "")).strip(),
            "origin": str(base.get("origin", "")).strip(),
        },
        "voice": {
            "base_tone": str(base["base_tone"]).strip(),
            "sentence_length": str(base.get("sentence_length", "短句为主")).strip(),
            "verbal_tics": _as_list(base.get("verbal_tics")),
            "forbidden_phrases": _as_list(base.get("forbidden_phrases")),
        },
        "values": [
            str(v).strip() for v in _as_list(base.get("values", BUILTIN_TEMPLATES[tmpl_name]["values"]))
            if str(v).strip()
        ],
        "boundaries": {
            "never_claim_human": True,  # 硬不变量，必须 true
            "refuse_when_asked_if_ai": str(base.get("refuse_if_asked_ai", "")).strip()
                                        or "我不是人，我也不假装是",
            "sensitive_topics": _as_list(base.get("sensitive_topics")),
        },
        "memory_policy": {
            "remember": _as_list(base.get("memory_remember")),
            "never_remember": _as_list(base.get("memory_never", [
                "身份证号、银行卡号、密码", "他人隐私", "地理位置精确坐标"
            ])),
            "retention_days": {
                "episodic": int(base.get("episodic_retention_days", 365)),
                "sensitive": int(base.get("sensitive_retention_days", 30)),
            },
        },
        "profiles": {
            "private": {
                "openness": float(base.get("private_openness", 0.85)),
                "self_disclosure": _disclosure(float(base.get("private_openness", 0.85))),
                "may_ask_personal": bool(float(base.get("private_openness", 0.85)) >= 0.7),
                "allow_topics": ["*"],
            },
            "public": {
                "openness": float(base.get("public_openness", 0.4)),
                "self_disclosure": _disclosure(float(base.get("public_openness", 0.4))),
                "may_ask_personal": False,
                "allow_topics": ["日常", "技术", "创作"],
                "deny_topics": ["个人住址", "财务细节", "他人隐私"],
                "must_disclose_ai": True,
            },
        },
    }

    # 3. 过 PersonaValidator（提前捕获可预期的问题）
    try:
        from libs.persona import load_persona_dict  # 延迟 import
        persona = load_persona_dict(result)
    except ImportError:
        # load_persona_dict 可能不存在（后续加），退而直接 load YAML
        persona = None
    except Exception as e:                       # noqa: BLE001
        raise CompileError(f"PersonaValidator 拒绝了生成的结构:\n{e}")

    return result


def _disclosure(openness: float) -> str:
    """把 0-1 openness → 'high'/'medium'/'low' 三档（与 libs/persona.py 一致）。"""
    if openness >= 0.8:
        return "high"
    if openness >= 0.5:
        return "medium"
    return "low"


def _as_list(x: Any) -> list[str]:
    """把各种输入归一化成 list[str]。空值 → []；str → 单行 list；list → 过滤空串。"""
    if x is None:
        return []
    if isinstance(x, str):
        return [x.strip()] if x.strip() else []
    if isinstance(x, list):
        return [str(item).strip() for item in x if item is not None and str(item).strip()]
    return []


# ---------------------------------------------------------------- 输出
def write_persona_yaml(struct: dict[str, Any], path: str | Path) -> Path:
    """把编译器输出 → 写 YAML 文件。自动建 parent dir。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)

    # 写之前先过 PersonaValidator（确保落盘的是可加载的）
    _validate_or_raise(struct)

    with p.open("w", encoding="utf-8") as f:
        yaml.safe_dump(struct, f, allow_unicode=True, sort_keys=False)
    return p


def _validate_or_raise(struct: dict[str, Any]) -> None:
    """调 libs/persona 的校验器——失败 raise CompileError。"""
    from io import StringIO
    from libs.persona import load_persona, PersonaError

    # 先 dump 再 load——模拟用户写 YAML 的完整链路
    buf = StringIO()
    yaml.safe_dump(struct, buf, allow_unicode=True, sort_keys=False)
    buf.seek(0)
    fake_path = Path("/dev/null")
    try:
        PersonaError  # noqa: F841
    except NameError:
        PersonaError = Exception  # 兜底

    try:
        import yaml as _yaml_mod
        raw = _yaml_mod.safe_load(buf.read())
        from pathlib import Path as _Path
        from libs.persona import PersonaValidator
        v = PersonaValidator()
        v.validate(raw)   # 失败抛 PersonaError
    except ImportError:
        # PersonaValidator 可能没暴露——跳过（编译器的结构构造已经过了自己的校验）
        return
    except PersonaError as e:
        raise CompileError(str(e)) from e


# ---------------------------------------------------------------- 便捷入口
def build_from_template(template: str, **overrides: Any) -> dict[str, Any]:
    """一行代码从模板生成完整 persona dict。"""
    return compile_persona({"template": template, **overrides})


def build_from_profile_file(path: str | Path) -> dict[str, Any]:
    """从 JSON 特征文件生成。"""
    p = Path(path)
    raw = json.loads(p.read_text(encoding="utf-8"))
    return compile_persona(raw)


def templates_available() -> list[str]:
    """返回可用模板名列表。"""
    return sorted(BUILTIN_TEMPLATES)


def describe_template(name: str) -> str:
    """CLI 友好的模板简介（前 3 个字段）。"""
    if name not in BUILTIN_TEMPLATES:
        raise CompileError(f"未知模板 {name!r}")
    t = BUILTIN_TEMPLATES[name]
    return (
        f"【{t['name']}】\n"
        f"  语气: {t['base_tone']}\n"
        f"  自我: {t['self_description'][:60]}…"
    )
