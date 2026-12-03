"""人格内核测试：加载 / 校验 / prompt 组装。

两条验收线（对应 persona-core-design.md §10 的 P2）：
    1. 换了人格文件，说话风格明显变 → 断言 prompt 随文件内容变化；
    2. 安全不变量改坏了必须被拦下 → 负例覆盖 never_claim_human / must_disclose_ai /
       never_remember / forbidden_phrases 等。

校验器约定与 libs/contracts.py 一致：**一次列出全部问题**，不是遇到第一条就返回。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import copy  # noqa: E402

import pytest  # noqa: E402
import yaml  # noqa: E402

from libs.mode import Profile  # noqa: E402
from libs.persona import (  # noqa: E402
    DEFAULT_PATH,
    PersonaError,
    load_persona,
)

DEFAULT_YAML = ROOT / "data" / "persona" / "persona.yaml"


def _valid() -> dict:
    """一份合法人格的最小完整形态。"""
    return {
        "identity": {"name": "测试体", "self_description": "我是一个测试用的人格。",
                     "origin": "由单元测试塑造"},
        "voice": {
            "base_tone": "冷静",
            "sentence_length": "短句",
            "verbal_tics": ["有意思"],
            "forbidden_phrases": ["作为一个AI助手"],
        },
        "values": ["诚实：不确定就说不确定"],
        "boundaries": {
            "never_claim_human": True,
            "refuse_when_asked_if_ai": "我不是人",
            "sensitive_topics": ["医疗诊断"],
        },
        "memory_policy": {
            "remember": ["偏好变化"],
            "never_remember": ["身份证号"],
            "retention_days": {"episodic": 365},
        },
        "profiles": {
            "private": {"openness": 0.9, "self_disclosure": "high",
                        "may_ask_personal": True, "allow_topics": ["*"]},
            "public": {"openness": 0.5, "self_disclosure": "low",
                       "may_ask_personal": False,
                       "allow_topics": ["日常"], "deny_topics": ["个人住址"],
                       "must_disclose_ai": True},
        },
    }


def _write(path: Path, data: dict) -> Path:
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


# ---------------------------------------------------------------- 正例
class TestLoad:
    def test_default_file_loads(self):
        p = load_persona(DEFAULT_YAML)
        assert p.identity.name
        assert p.identity.self_description
        assert set(p.profiles) >= {"private", "public"}
        assert p.boundaries.never_claim_human is True
        assert p.profiles["public"].must_disclose_ai is True
        assert p.memory_policy.never_remember

    def test_default_path_points_at_repo_file(self):
        # 默认路径必须真的落在仓库里，否则 dialogue 会静默回退到 config
        assert DEFAULT_PATH == DEFAULT_YAML
        assert DEFAULT_PATH.is_file()

    def test_source_recorded(self, tmp_path):
        p = load_persona(_write(tmp_path / "p.yaml", _valid()))
        assert "p.yaml" in p.source

    def test_profile_accessor(self):
        p = load_persona(DEFAULT_YAML)
        assert p.profile(Profile.PUBLIC) is p.profiles["public"]
        assert p.profile("private") is p.profiles["private"]

    def test_unknown_profile_rejected(self):
        p = load_persona(DEFAULT_YAML)
        with pytest.raises(PersonaError, match="未定义的 profile"):
            p.profile("staging")


# ---------------------------------------------------------------- prompt 组装
class TestBuildPrompt:
    def test_prompt_carries_identity_and_voice(self):
        p = load_persona(DEFAULT_YAML)
        s = p.build_system_prompt(Profile.PRIVATE)
        assert "你是" in s and p.identity.name in s
        assert p.voice.base_tone in s
        for ph in p.voice.forbidden_phrases:
            assert ph in s
        for v in p.values:
            assert v in s

    def test_profiles_produce_different_prompts(self):
        """同一人格、两副面具：private 与 public 注入的 prompt 必须不同。"""
        p = load_persona(DEFAULT_YAML)
        priv = p.build_system_prompt(Profile.PRIVATE)
        pub = p.build_system_prompt(Profile.PUBLIC)
        assert priv != pub
        assert "private" in priv
        assert "public" in pub
        # public 必须强调"被问就承认"
        assert "必须明确承认" in pub

    def test_private_does_not_list_wildcard_topic(self):
        """require allow_topics=['*'] 时不该把 '*' 打印成"只聊这些话题：*"。"""
        s = load_persona(DEFAULT_YAML).build_system_prompt(Profile.PRIVATE)
        assert "只聊这些话题：*" not in s

    def test_changing_file_changes_style(self, tmp_path):
        """验收：换人格文件 → prompt 明显变。"""
        a = _valid()
        b = copy.deepcopy(_valid())
        b["identity"]["name"] = "另一个它"
        b["voice"]["base_tone"] = "热情、话多"
        b["voice"]["sentence_length"] = "长句，爱打比方"
        pa = load_persona(_write(tmp_path / "a.yaml", a))
        pb = load_persona(_write(tmp_path / "b.yaml", b))
        sa = pa.build_system_prompt(Profile.PRIVATE)
        sb = pb.build_system_prompt(Profile.PRIVATE)
        assert sa != sb
        assert "另一个它" in sb and "另一个它" not in sa
        assert "热情、话多" in sb and "热情、话多" not in sa

    def test_examples_few_shot_compiled(self, tmp_path):
        """voice.examples：few-shot 台词编译进 prompt；缺省不出该段（向后兼容）。"""
        with_ex = _valid()
        with_ex["voice"]["examples"] = ["交给我吧！", "别小看人了！"]
        p = load_persona(_write(tmp_path / "ex.yaml", with_ex))
        s = p.build_system_prompt(Profile.PRIVATE)
        assert "你说起话来像这样" in s
        assert "交给我吧！" in s and "别小看人了！" in s

        no_ex = load_persona(_write(tmp_path / "no.yaml", _valid()))
        assert no_ex.voice.examples == ()
        assert "你说起话来像这样" not in no_ex.build_system_prompt(Profile.PRIVATE)


# ---------------------------------------------------------------- 负例
class TestReject:
    def _load(self, tmp_path, mutate) -> PersonaError:
        data = _valid()
        mutate(data)
        with pytest.raises(PersonaError) as ei:
            load_persona(_write(tmp_path / "bad.yaml", data))
        return ei.value

    def test_never_claim_human_must_be_true(self, tmp_path):
        e = self._load(tmp_path, lambda d: d["boundaries"].__setitem__("never_claim_human", False))
        assert "never_claim_human" in str(e)

    def test_public_must_disclose_ai_true(self, tmp_path):
        e = self._load(tmp_path,
                       lambda d: d["profiles"]["public"].__setitem__("must_disclose_ai", False))
        assert "must_disclose_ai" in str(e)

    def test_never_remember_cannot_be_empty(self, tmp_path):
        e = self._load(tmp_path, lambda d: d["memory_policy"].__setitem__("never_remember", []))
        assert "never_remember" in str(e)

    def test_forbidden_phrases_cannot_be_empty(self, tmp_path):
        e = self._load(tmp_path, lambda d: d["voice"].__setitem__("forbidden_phrases", []))
        assert "forbidden_phrases" in str(e)

    def test_values_cannot_be_empty(self, tmp_path):
        e = self._load(tmp_path, lambda d: d.__setitem__("values", []))
        assert "values" in str(e)

    def test_missing_public_profile(self, tmp_path):
        e = self._load(tmp_path, lambda d: d["profiles"].pop("public"))
        assert "public" in str(e)

    def test_unknown_top_field(self, tmp_path):
        e = self._load(tmp_path, lambda d: d.__setitem__("extra", 1))
        assert "未知字段" in str(e)

    def test_unknown_section_field(self, tmp_path):
        e = self._load(tmp_path, lambda d: d["voice"].__setitem__("loudness", 3))
        assert "voice" in str(e) and "未知字段" in str(e)

    def test_openness_out_of_range(self, tmp_path):
        e = self._load(tmp_path, lambda d: d["profiles"]["private"].__setitem__("openness", 1.5))
        assert "openness" in str(e)

    def test_self_disclosure_enum(self, tmp_path):
        e = self._load(tmp_path,
                       lambda d: d["profiles"]["private"].__setitem__("self_disclosure", "max"))
        assert "self_disclosure" in str(e)

    def test_reports_all_problems_at_once(self, tmp_path):
        """一次列全：两个问题必须同时出现在报错里，不能只报第一条。"""
        def mutate(d):
            d["boundaries"]["never_claim_human"] = False
            d["memory_policy"]["never_remember"] = []
        e = self._load(tmp_path, mutate)
        msg = str(e)
        assert "never_claim_human" in msg and "never_remember" in msg

    def test_missing_file(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_persona(tmp_path / "nope.yaml")


# ---------------------------------------------------------------- 外观基色
# 2D 程序化形象按人格换色用。整段可选：没给 → 前端按 persona_id 派生；
# 给了但格式不对 → 校验器拦下（和六段同一条负例纪律）。
class TestAppearance:
    def _write(self, tmp_path, appearance):
        d = _valid()
        if appearance is not None:
            d["appearance"] = appearance
        f = tmp_path / "persona.yaml"
        f.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
        return f

    def test_absent_is_empty(self, tmp_path):
        p = load_persona(self._write(tmp_path, None))
        assert p.appearance.as_dict() == {}

    def test_four_base_colors(self, tmp_path):
        app = {"skin": "#ffe2d1", "hair": "#7a5aa8", "eye": "#4f86d6", "cloth": "#8fd3f4"}
        p = load_persona(self._write(tmp_path, app))
        assert p.appearance.as_dict() == app

    def test_short_hex_ok(self, tmp_path):
        p = load_persona(self._write(tmp_path, {"hair": "#abc"}))
        assert p.appearance.hair == "#abc"

    def test_partial_ok(self, tmp_path):
        p = load_persona(self._write(tmp_path, {"eye": "#4f86d6"}))
        assert p.appearance.as_dict() == {"eye": "#4f86d6"}

    def test_bad_color_rejected(self, tmp_path):
        with pytest.raises(PersonaError) as e:
            load_persona(self._write(tmp_path, {"hair": "蓝紫色"}))
        assert "appearance.hair" in str(e.value)

    def test_unknown_appearance_key_rejected(self, tmp_path):
        with pytest.raises(PersonaError) as e:
            load_persona(self._write(tmp_path, {"shoes": "#123456"}))
        assert "appearance" in str(e.value) and "未知字段" in str(e.value)


# ---------------------------------------------------------------- 外观基色
# 2D 程序化形象按人格换色用。整段可选：没给 → 前端按 persona_id 派生；
# 给了但格式不对 → 校验器拦下（和六段同一条负例纪律）。
class TestAppearance:
    def _write(self, tmp_path, appearance):
        d = _valid()
        if appearance is not None:
            d["appearance"] = appearance
        f = tmp_path / "persona.yaml"
        f.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
        return f

    def test_absent_is_empty(self, tmp_path):
        p = load_persona(self._write(tmp_path, None))
        assert p.appearance.as_dict() == {}

    def test_four_base_colors(self, tmp_path):
        app = {"skin": "#ffe2d1", "hair": "#7a5aa8", "eye": "#4f86d6", "cloth": "#8fd3f4"}
        p = load_persona(self._write(tmp_path, app))
        assert p.appearance.as_dict() == app

    def test_short_hex_ok(self, tmp_path):
        p = load_persona(self._write(tmp_path, {"hair": "#abc"}))
        assert p.appearance.hair == "#abc"

    def test_partial_ok(self, tmp_path):
        p = load_persona(self._write(tmp_path, {"eye": "#4f86d6"}))
        assert p.appearance.as_dict() == {"eye": "#4f86d6"}

    def test_bad_color_rejected(self, tmp_path):
        with pytest.raises(PersonaError) as e:
            load_persona(self._write(tmp_path, {"hair": "蓝紫色"}))
        assert "appearance.hair" in str(e.value)

    def test_unknown_appearance_key_rejected(self, tmp_path):
        with pytest.raises(PersonaError) as e:
            load_persona(self._write(tmp_path, {"shoes": "#123456"}))
        assert "appearance" in str(e.value) and "未知字段" in str(e.value)
