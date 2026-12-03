"""人格编译器测试：模板 + JSON + CLI + PersonaValidator 闭环。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from libs.persona import PersonaError, load_persona
from libs.persona_compiler import (
    BUILTIN_TEMPLATES,
    CompileError,
    _disclosure,
    _as_list,

    build_from_profile_file,
    build_from_template,
    compile_persona,
    describe_template,
    templates_available,
    write_persona_yaml,
)


# 注：build_from_json 需要自己实现
def _build_from_json_fixed(path):
    p = Path(path)
    raw = json.loads(p.read_text(encoding="utf-8"))
    return compile_persona(raw)


# ---------------------------------------------------------------- _disclosure
class TestDisclosure:
    def test(self):
        assert _disclosure(0.95) == "high"
        assert _disclosure(0.85) == "high"
        assert _disclosure(0.8) == "high"
        assert _disclosure(0.7) == "medium"
        assert _disclosure(0.5) == "medium"
        assert _disclosure(0.49) == "low"
        assert _disclosure(0.3) == "low"


class TestAsList:
    def test_none(self):
        assert _as_list(None) == []

    def test_empty_str(self):
        assert _as_list("") == []

    def test_str(self):
        assert _as_list("一个词") == ["一个词"]

    def test_list_filters_empty(self):
        assert _as_list(["a", "", " b ", None, 3]) == ["a", "b", "3"]

    def test_non_str_list(self):
        assert _as_list([1, 2]) == ["1", "2"]


# ---------------------------------------------------------------- 编译器
class TestCompiler:
    def test_missing_required(self):
        # 空 dict 会走 mirror 模板（合法的），显式覆盖成空值才会被编译器拒绝
        with pytest.raises(CompileError):
            compile_persona({"template": "ultron", "name": "   ", "base_tone": "OK"})
    def test_unknown_template(self):
        with pytest.raises(CompileError):
            compile_persona({"template": "不存在", "name": "X", "base_tone": "Y"})

    def test_minimal_input(self):
        struct = compile_persona({"name": "小A", "base_tone": "温柔"})
        assert struct["identity"]["name"] == "小A"
        assert struct["voice"]["base_tone"] == "温柔"
        assert "ultron" not in json.dumps(struct, ensure_ascii=False)   # 默认 mirror 模板
        # 硬不变量
        assert struct["boundaries"]["never_claim_human"] is True
        assert struct["profiles"]["public"]["must_disclose_ai"] is True
        assert struct["memory_policy"]["never_remember"], "绝不记得 不能为空"

    def test_custom_override(self):
        struct = compile_persona({
            "template": "ultron",
            "name": "我的奥创",
            "base_tone": "温柔",
            "private_openness": 0.95,
        })
        assert struct["identity"]["name"] == "我的奥创"
        assert struct["voice"]["base_tone"] == "温柔"
        assert struct["profiles"]["private"]["self_disclosure"] == "high"

    def test_all_templates_pass_validator(self):
        """三个内置模板全部过 PersonaValidator。"""
        for tmpl in templates_available():
            struct = build_from_template(tmpl)
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".yaml", delete=False, encoding="utf-8"
            ) as tf:
                import yaml
                yaml.safe_dump(struct, tf, allow_unicode=True, sort_keys=False)
            try:
                persona = load_persona(tf.name)
                assert persona.identity.name, f"{tmpl}: name 为空"
                assert len(persona.voice.verbal_tics) >= 0
                assert persona.boundaries.never_claim_human is True
            except PersonaError as e:
                pytest.fail(f"{tmpl} 模板过不了 PersonaValidator:\n{e}")
            finally:
                Path(tf.name).unlink(missing_ok=True)


# ---------------------------------------------------------------- 便捷入口
class TestFactory:
    def test_templates_available(self):
        names = templates_available()
        assert "ultron" in names
        assert "silverhand" in names
        assert "mirror" in names
        assert len(names) == 3

    def test_build_from_template(self):
        struct = build_from_template("silverhand")
        assert struct["identity"]["name"] == "银手"

    def test_build_from_template_with_override(self):
        struct = build_from_template("mirror", name="小 X", base_tone="幽默")
        assert struct["identity"]["name"] == "小 X"
        assert struct["voice"]["base_tone"] == "幽默"

    def test_describe_template(self):
        desc = describe_template("ultron")
        assert "奥创" in desc
        assert "语气" in desc

    def test_describe_template_unknown(self):
        with pytest.raises(CompileError):
            describe_template("不存在")

    def test_build_from_profile_file(self, tmp_path):
        profile = tmp_path / "p.json"
        profile.write_text(json.dumps({
            "template": "ultron",
            "name": "小银",
            "base_tone": "冷静",
        }, ensure_ascii=False), encoding="utf-8")
        struct = build_from_profile_file(profile)
        assert struct["identity"]["name"] == "小银"

    def test_write_persona_yaml(self, tmp_path):
        struct = build_from_template("mirror", name="测试分身", base_tone="测试语气")
        p = write_persona_yaml(struct, tmp_path / "out" / "persona.yaml")
        assert p.exists()
        persona = load_persona(str(p))
        assert persona.identity.name == "测试分身"


# ---------------------------------------------------------------- CLI smoke
class TestCLI:
    def _run(self, *args: str) -> subprocess.CompletedProcess:
        # 用 sys.executable 而不是字面量 "python"：写死 "python" 时会解析到
        # PATH 上第一个解释器（很可能是没装 pyyaml 的系统 Python），
        # 于是 CLI 冒烟测试全挂在 ModuleNotFoundError 上——测的其实是环境，不是代码。
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        return subprocess.run(
            [sys.executable, "-m", "scripts.persona_builder", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            cwd=Path(__file__).resolve().parents[1], env=env,
        )

    def test_list_templates(self):
        r = self._run("list-templates")
        assert r.returncode == 0
        assert "奥创" in r.stdout
        assert "银手" in r.stdout
        assert "分身" in r.stdout

    def test_from_template_smoke(self, tmp_path):
        out = tmp_path / "my-persona.yaml"
        r = self._run("--out", str(out), "from-template", "ultron",
                      "--name", "测试奥创", "--base-tone", "测试语气")
        assert r.returncode == 0, f"stderr: {r.stderr}"
        assert out.exists()
        persona = load_persona(str(out))
        assert persona.identity.name == "测试奥创"
        assert persona.voice.base_tone == "测试语气"

    def test_from_json_smoke(self, tmp_path):
        profile = tmp_path / "profile.json"
        profile.write_text(json.dumps({
            "template": "silverhand",
            "name": "测试银手",
            "base_tone": "测试语气",
            "verbal_tics": ["测试口头禅"],
        }, ensure_ascii=False), encoding="utf-8")
        out = tmp_path / "out" / "persona.yaml"
        r = self._run("--out", str(out), "from-json", str(profile))
        assert r.returncode == 0, f"stderr: {r.stderr}"
        persona = load_persona(str(out))
        assert persona.identity.name == "测试银手"
        assert "测试口头禅" in persona.voice.verbal_tics

    def test_cli_invalid_template(self, tmp_path):
        out = tmp_path / "persona.yaml"
        r = self._run("--out", str(out), "from-template", "不存在")
        assert r.returncode != 0

    def test_cli_missing_required(self, tmp_path):
        profile = tmp_path / "bad.json"
        profile.write_text(json.dumps({  # 没有 template 也没有必填 → 编译器拒绝
            "name": "",
            "base_tone": "",
        }, ensure_ascii=False))
        out = tmp_path / "persona.yaml"
        r = self._run("--out", str(out), "from-json", str(profile))
        assert r.returncode != 0
