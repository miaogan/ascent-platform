"""人格创建向导（v1.2.0 · N1）契约测试。

钉住四件事：
1. 人设补全：没有 LLM 也返回可保存的模板；LLM 返回 JSON 时只合并白名单字段；
2. 完成度：人设没保存 → exists=false；保存后能准确说出还缺形象/音色；
3. 形象：检索候选只收可商用素材、落盘可预览、选定后写 art + 来源/授权标记；
4. 降级：检索/生图服务没配置时返回可读原因，AI 生图退到本地占位图仍能完成。

不跑真 LLM、不联网、不跑真实构图检查（都 monkeypatch 成确定性实现）。
"""
from __future__ import annotations

import base64
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

# 1x1 PNG，够过 magic bytes 校验
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _body(persona_id: str = "ayao-1", name: str = "阿遥") -> dict:
    return {
        "persona_id": persona_id,
        "identity": {
            "name": name,
            "self_description": "一个住在旧书店里、说话慢半拍的观察者",
            "origin": "由人格创建向导塑造",
        },
        "voice": {
            "base_tone": "温和、克制，语速偏慢",
            "sentence_length": "短句为主",
            "verbal_tics": ["嗯……让我想想"],
            "forbidden_phrases": ["作为AI语言模型", "很高兴为您服务"],
            "examples": [],
        },
        "values": ["真诚，不装懂", "不替别人下结论"],
        "boundaries": {
            "refuse_when_asked_if_ai": "我是阿遥，一个 AI 数字人格，不是真人。",
            "sensitive_topics": ["他人隐私"],
        },
        "profile_private": {"openness": 0.8, "self_disclosure": "high"},
        "profile_public": {"openness": 0.4, "self_disclosure": "low"},
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    import libs.personas as ps

    root = tmp_path / "personas"
    root.mkdir()
    monkeypatch.setattr(ps, "PERSONAS_DIR", root)
    # 全部走 YAML，避免连本机 PG 把测试数据写脏
    monkeypatch.setattr(ps, "_pg_available", lambda root=None: False)

    import services.api.main as api_main
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    api_main._state["cortex"] = None
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = 0
    # TestClient 的来源不是 127.0.0.1，显式当本机 admin（与本地浏览器开发一致）
    monkeypatch.setattr(api_main, "_is_local", lambda request: True)

    with TestClient(api_main.app) as c:
        c.personas_root = root
        yield c


class TestDraft:
    def test_template_when_no_llm(self, client):
        r = client.post("/persona/wizard/draft", json={"name": "阿遥", "tagline": "观察者"})
        assert r.status_code == 200
        d = r.json()
        assert d["source"] == "template"
        assert d["draft"]["identity"]["name"] == "阿遥"
        # 模板必须自带足够禁语，第一次保存就能过校验
        assert len(d["draft"]["voice"]["forbidden_phrases"]) >= 4
        assert d["draft"]["values"]
        assert d["draft"]["boundaries"]["refuse_when_asked_if_ai"]

    def test_llm_json_merged_whitelist(self, client):
        import services.api.main as api_main

        class _R:
            response_text = (
                '```json\n'
                '{"identity": {"self_description": "改过的定位", "name": "不该生效的名字"},'
                ' "values": ["好奇", "克制"],'
                ' "voice": {"forbidden_phrases": ["别装人"]}}\n'
                '```'
            )

        class _Fake:
            def run(self, text, **kw):
                return _R()

        api_main._state["cortex"] = _Fake()
        d = client.post("/persona/wizard/draft", json={"name": "阿遥"}).json()
        assert d["source"] == "llm"
        assert d["draft"]["identity"]["self_description"] == "改过的定位"
        assert d["draft"]["identity"]["name"] == "阿遥"        # 名称以用户输入为准
        assert d["draft"]["values"] == ["好奇", "克制"]
        assert d["draft"]["voice"]["forbidden_phrases"] == ["别装人"]

    def test_echoed_prompt_placeholders_fall_back_to_template(self, client):
        """LLM 不可用时启发式会回显整段 prompt；prompt 里带着 '...' 示例 JSON。

        曾经因此把六段全写成 '...' 还标 source=llm——用户保存后得到空壳人格
        （2026-11-21 前端体检实测）。这里钉住：占位符不许覆盖模板值，
        且必须如实报 source=template。
        """
        import services.api.main as api_main

        class _R:
            # 模拟启发式回显：把 prompt（含示例 JSON）原样吐回来
            response_text = "（无 LLM）我听到你说：" + api_main._wizard_prompt("阿遥", "观察者", "")

        class _Fake:
            def run(self, text, **kw):
                return _R()

        api_main._state["cortex"] = _Fake()
        d = client.post("/persona/wizard/draft", json={"name": "阿遥"}).json()
        draft = d["draft"]
        assert d["source"] == "template"                       # 不谎报 llm
        assert "占位" in d["note"] or "示例" in d["note"]
        assert draft["identity"]["self_description"] != "..."
        assert "阿遥" in draft["identity"]["self_description"]   # 模板按名称生成，不是占位符
        assert "..." not in draft["values"]
        assert all("..." not in str(x) for x in draft["voice"]["forbidden_phrases"])
        assert len(draft["voice"]["forbidden_phrases"]) >= 4

    def test_empty_name_rejected(self, client):
        r = client.post("/persona/wizard/draft", json={"name": "   "})
        assert r.status_code == 400


class TestProgress:
    def test_unknown_persona(self, client):
        r = client.get("/persona/ghost/progress")
        assert r.status_code == 200
        d = r.json()
        assert d["exists"] is False and d["ready_to_chat"] is False

    def test_after_persona_saved(self, client):
        assert client.post("/persona", json=_body()).status_code == 200
        d = client.get("/persona/ayao-1/progress").json()
        assert d["exists"] is True
        assert d["ready_to_chat"] is True
        assert "art" in d["missing"] and "voice_ref" in d["missing"]
        assert d["card"]["name"] == "阿遥"
        # 精调音色会给出排队位次（没有任务时第 1 位）
        assert d["voice"]["queue_position"] == 1


class TestArtFlow:
    def test_search_preview_select(self, client, monkeypatch):
        import libs.art_source as art_source
        import libs.portrait_check as portrait_check

        assert client.post("/persona", json=_body()).status_code == 200

        monkeypatch.setattr(art_source, "search_art", lambda q, limit=6, timeout=8.0: {
            "ok": True, "query": q, "provider": "example.com", "reason": "",
            "candidates": [{
                "title": "银发少女", "image_url": "https://example.com/a.png",
                "page_url": "https://example.com/a", "source": "example.com",
                "license": "CC0", "commercial_ok": True,
            }],
        })
        monkeypatch.setattr(art_source, "fetch_image", lambda url, **kw: _TINY_PNG)
        monkeypatch.setattr(portrait_check, "check_image", lambda data, target_size=(1280, 720): {
            "ok": True, "score": 0.82, "width": 1, "height": 1,
            "items": [{"name": "构图", "ok": True, "detail": "居中", "fix": ""}], "reason": "",
        })

        r = client.post("/persona/ayao-1/art/search", json={"query": "银发少女"})
        assert r.status_code == 200
        saved = r.json()["candidates"]
        assert len(saved) == 1
        assert saved[0]["license"] == "CC0" and saved[0]["commercial_ok"] is True
        assert saved[0]["ai_generated"] is False
        cid = saved[0]["candidate_id"]

        img = client.get(saved[0]["preview_url"])
        assert img.status_code == 200
        assert img.headers["content-type"].startswith("image/png")

        sel = client.post("/persona/ayao-1/art/select", json={"candidate_id": cid})
        assert sel.status_code == 200
        d = sel.json()
        assert d["check"]["ok"] is True and d["check"]["score"] == 0.82
        assert (client.personas_root / "ayao-1" / "art.png").is_file()

        prog = client.get("/persona/ayao-1/progress").json()
        meta = prog["card"]["art_meta"]
        assert meta["license"] == "CC0"
        assert meta["origin"] == "search"
        assert meta["ai_generated"] is False
        assert "art" not in prog["missing"]

    def test_search_without_provider_returns_reason(self, client, monkeypatch):
        monkeypatch.delenv("LDT_ART_SEARCH_URL", raising=False)
        assert client.post("/persona", json=_body()).status_code == 200
        d = client.post("/persona/ayao-1/art/search", json={"query": "银发少女"}).json()
        assert d["ok"] is False and d["candidates"] == []
        assert "LDT_ART_SEARCH_URL" in d["reason"]

    def test_generate_saves_ai_candidate(self, client, monkeypatch):
        import libs.image_gen as image_gen

        monkeypatch.setattr(image_gen, "generate", lambda prompt, size="portrait_4_3", n=2: {
            "ok": True, "provider": "stub", "reason": "",
            "candidates": [{"data": _TINY_PNG, "ai_generated": True,
                            "provider": "stub", "note": ""}],
        })
        assert client.post("/persona", json=_body()).status_code == 200
        d = client.post("/persona/ayao-1/art/generate",
                        json={"prompt": "银发少女", "size": "portrait_4_3", "n": 2}).json()
        assert d["ok"] is True
        assert d["candidates"][0]["ai_generated"] is True
        assert d["candidates"][0]["license"] == "AI 生成"


class TestImageGenFallback:
    def test_placeholder_without_provider(self, monkeypatch):
        import libs.image_gen as image_gen

        monkeypatch.delenv("LDT_IMAGE_GEN_URL", raising=False)
        r = image_gen.generate("银发少女", size="portrait_4_3", n=2)
        assert r["ok"] is True
        assert r["provider"] == "local-placeholder"
        assert len(r["candidates"]) == 1
        assert r["candidates"][0]["data"][:8] == b"\x89PNG\r\n\x1a\n"
        assert "占位图" in r["reason"]
