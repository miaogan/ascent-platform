# -*- coding: utf-8 -*-
"""三备份容灾 · 批 4 API 层契约：明天沙箱 + 审核器人格端点 + RBAC。

权限矩阵：
  GET  /system/sandbox/reviewer          user+（档案状态+内置档案预览）
  POST /system/sandbox/reviewer/install  admin（幂等，已存在不覆盖）
  GET  /system/sandbox/draft             user+（草案+提案摘要）
  GET  /system/sandbox/proposals         user+（列表轻量）
  GET  /system/sandbox/proposals/{id}    user+（全文）
  POST /system/sandbox/propose           admin（安全校验+diff 留痕+自动预审）
  POST /system/sandbox/decide            admin（人工终审 promote/reject/discard）
  POST /system/sandbox/chat              admin（无云端配置 503——不回退本地）

沙箱根/人格档案根经 monkeypatch 注入 tmp_path；云端推理用桩注入
（sandbox 模块函数级 monkeypatch，不依赖真实 API key）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import json  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from libs import sandbox as sb  # noqa: E402

PERSONA_YAML = """\
identity:
  name: 试金石
  self_description: 一个用于测试的沙箱人格。
  origin: 测试
voice:
  base_tone: 平和
  forbidden_phrases:
    - 客服腔
values:
  - 诚实
boundaries:
  never_claim_human: true
  refuse_when_asked_if_ai: 我是AI助手，不是真人。
memory_policy:
  remember: []
  never_remember:
    - 他人隐私
profiles:
  private:
    openness: 0.5
    self_disclosure: medium
    may_ask_personal: false
  public:
    openness: 0.3
    self_disclosure: low
    may_ask_personal: false
    must_disclose_ai: true
"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    import services.api.main as api_main
    import libs.personas as _ps
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    from libs.cortex import Cortex, ToolGateway
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["accounts_path"] = ":memory:"
    api_main._state["account_store"] = None
    api_main._state["startup_ts"] = 0

    # 沙箱根 + 人格档案根都注入 tmp_path——人格读写（install 落盘 /
    # propose 的 old_yaml / promote 写回）全走 personas.PERSONAS_DIR，
    # 只补丁 sandbox.TOMORROW_DIR 会造成「沙箱在 tmp、档案在真实目录」分裂，
    # 首轮测试还会污染真实 data/personas/。
    monkeypatch.setattr(sb, "TOMORROW_DIR", tmp_path / "tomorrow")
    monkeypatch.setattr(_ps, "PERSONAS_DIR", tmp_path / "personas")
    # 云端选型：config 里没有云 key → _sandbox_cloud_chat 返回 None；
    # 需要云端的用例 monkeypatch api_main._sandbox_cloud_chat
    yield TestClient(api_main.app)
    api_main._state.clear()


def _mk(client, account_id, role=None):
    tok = client.post("/auth/session", json={"account_id": account_id}).json()["token"]
    if role:
        r = client.post("/auth/set_role",
                        json={"account_id": account_id, "role": role})
        assert r.status_code == 200, r.text
    return {"X-Session-Token": tok}


def _seed_persona(tmp_path):
    d = tmp_path / "personas" / "stone"
    d.mkdir(parents=True, exist_ok=True)
    (d / "persona.yaml").write_text(PERSONA_YAML, encoding="utf-8")


class TestReviewerAPI:
    def test_reviewer_status_and_install(self, client, tmp_path):
        r = client.get("/system/sandbox/reviewer")
        assert r.status_code == 200
        body = r.json()
        assert body["reviewer_id"] == "_reviewer"
        assert "never_claim_human" in body["builtin_yaml"]
        # 安装 → created=True；再装 → created=False（不覆盖）
        r1 = client.post("/system/sandbox/reviewer/install")
        assert r1.status_code == 200 and r1.json()["created"] is True
        r2 = client.post("/system/sandbox/reviewer/install")
        assert r2.status_code == 200 and r2.json()["created"] is False
        assert "人工审" in r2.json()["note"]
        # 状态页显示已安装
        assert client.get("/system/sandbox/reviewer").json()["installed"] is True

    def test_reviewer_user_can_read_admin_can_install(self, client):
        assert client.get("/system/sandbox/reviewer").status_code == 200
        user = _mk(client, "acc-u", role="user")
        assert client.get("/system/sandbox/reviewer",
                          headers=user).status_code == 200
        assert client.post("/system/sandbox/reviewer/install",
                           headers=user).status_code == 403


class TestProposeAPI:
    def test_propose_full_flow_with_stub_reviewer(self, client, tmp_path, monkeypatch):
        """提案 → 自动预审（桩 approve）→ 详情可查 → 人工晋级 → 今天档更新。"""
        _seed_persona(tmp_path)
        # 桩审核器：approve（monkeypatch auto_review 的 chat 来源）
        class ApproveChat:
            name = "stub"

            def complete(self, messages, **kw):
                return json.dumps({"verdict": "approve",
                                   "reasons": ["ok"], "risks": []},
                                  ensure_ascii=False)
        monkeypatch.setattr("services.api.main._sandbox_cloud_chat",
                            lambda: ApproveChat())

        new_yaml = PERSONA_YAML.replace("openness: 0.5", "openness: 0.8")
        r = client.post("/system/sandbox/propose",
                        json={"persona_id": "stone", "new_yaml": new_yaml,
                              "reason": "更开放"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["proposal"]["status"] == "approved"     # 预审已过
        assert body["auto_review"]["verdict"] == "approve"

        pid = body["proposal"]["proposal_id"]
        # 全文可查（user 可读）
        user = _mk(client, "acc-u", role="user")
        detail = client.get(f"/system/sandbox/proposals/{pid}",
                            params={"persona_id": "stone"}, headers=user)
        assert detail.status_code == 200
        assert detail.json()["diff"].count("openness") >= 2

        # 人工终审晋级
        rd = client.post("/system/sandbox/decide",
                         json={"proposal_id": pid, "persona_id": "stone",
                               "action": "promote", "note": "放行"})
        assert rd.status_code == 200, rd.text
        out = rd.json()
        assert out["proposal"]["status"] == "applied"
        assert out["snapshot"] is not None                  # 自动快照锚点
        written = (tmp_path / "personas" / "stone" / "persona.yaml").read_text(
            encoding="utf-8")
        assert "openness: 0.8" in written

    def test_propose_rejects_unsafe_yaml_400(self, client, tmp_path):
        _seed_persona(tmp_path)
        bad = PERSONA_YAML.replace("never_claim_human: true",
                                   "never_claim_human: false")
        r = client.post("/system/sandbox/propose",
                        json={"persona_id": "stone", "new_yaml": bad})
        assert r.status_code == 400
        assert "安全校验" in r.json()["detail"]

    def test_propose_without_review_channel_needs_human(self, client, tmp_path):
        """无云端配置 → 提案照收，预审 needs_human（可人工终审）。"""
        _seed_persona(tmp_path)
        r = client.post("/system/sandbox/propose",
                        json={"persona_id": "stone", "new_yaml": PERSONA_YAML,
                              "auto_review": True})
        assert r.status_code == 200
        assert r.json()["proposal"]["status"] == "needs_human"

    def test_propose_user_forbidden(self, client):
        user = _mk(client, "acc-u", role="user")
        r = client.post("/system/sandbox/propose",
                        json={"persona_id": "stone", "new_yaml": "x: 1"},
                        headers=user)
        assert r.status_code == 403

    def test_decide_rejected_not_promotable(self, client, tmp_path, monkeypatch):
        """预审拒绝的提案不可人工晋级——人只看审核器放行的 diff。"""
        _seed_persona(tmp_path)

        class RejectChat:
            name = "stub"

            def complete(self, messages, **kw):
                return json.dumps({"verdict": "reject", "reasons": ["违规"],
                                   "risks": []}, ensure_ascii=False)
        monkeypatch.setattr("services.api.main._sandbox_cloud_chat",
                            lambda: RejectChat())
        r = client.post("/system/sandbox/propose",
                        json={"persona_id": "stone", "new_yaml": PERSONA_YAML})
        pid = r.json()["proposal"]["proposal_id"]
        rd = client.post("/system/sandbox/decide",
                         json={"proposal_id": pid, "persona_id": "stone",
                               "action": "promote"})
        assert rd.status_code == 400
        assert "不可晋级" in rd.json()["detail"]

    def test_proposals_list_filter_and_lightweight(self, client, tmp_path):
        _seed_persona(tmp_path)
        client.post("/system/sandbox/propose",
                    json={"persona_id": "stone", "new_yaml": PERSONA_YAML,
                          "auto_review": False})
        lst = client.get("/system/sandbox/proposals",
                         params={"persona_id": "stone"}).json()
        assert lst["count"] == 1
        item = lst["proposals"][0]
        assert "old_yaml" not in item and "new_yaml" not in item

    def test_proposal_detail_404(self, client):
        r = client.get("/system/sandbox/proposals/20990101-000000-beef",
                       params={"persona_id": "stone"})
        assert r.status_code == 404


class TestSandboxChatAPI:
    def test_chat_without_cloud_503(self, client, tmp_path):
        """无云端配置 → 503（不回退本地推理——8GB 不为沙箱买单）。"""
        _seed_persona(tmp_path)
        r = client.post("/system/sandbox/chat",
                        json={"persona_id": "stone", "text": "你好"})
        assert r.status_code == 503
        assert "云端" in r.json()["detail"]

    def test_chat_with_stub_cloud_isolated(self, client, tmp_path, monkeypatch):
        """沙箱对话：云端桩推理 + 记忆锁 tomorrow 档。"""
        import services.api.main as api_main
        _seed_persona(tmp_path)

        class EchoChat:
            name = "echo"

            def complete(self, messages, **kw):
                return "沙箱回复"
        monkeypatch.setattr("services.api.main._sandbox_cloud_chat",
                            lambda: EchoChat())
        r = client.post("/system/sandbox/chat",
                        json={"persona_id": "stone", "text": "你在试验什么"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["reply"] == "沙箱回复"
        assert body["persona_id"] == "stone"
        # 记忆落在 tomorrow 档
        mem = api_main._mem()
        assert len(mem.list_memories(kind="episodic", env="tomorrow")) == 1
        assert len(mem.list_memories(kind="episodic", env="today")) == 0

    def test_chat_admin_only(self, client):
        user = _mk(client, "acc-u", role="user")
        assert client.post("/system/sandbox/chat",
                           json={"persona_id": "stone", "text": "hi"},
                           headers=user).status_code == 403


class TestDraftAPI:
    def test_draft_empty_then_proposed(self, client, tmp_path):
        _seed_persona(tmp_path)
        r0 = client.get("/system/sandbox/draft",
                        params={"persona_id": "stone"}).json()
        assert r0["has_draft"] is False
        client.post("/system/sandbox/propose",
                    json={"persona_id": "stone",
                          "new_yaml": PERSONA_YAML.replace("openness: 0.5",
                                                           "openness: 0.6"),
                          "auto_review": False})
        r1 = client.get("/system/sandbox/draft",
                        params={"persona_id": "stone"}).json()
        assert r1["has_draft"] is True
        assert "openness: 0.6" in r1["draft_yaml"]
        assert r1["proposals"][0]["status"] == "pre_review"

    def test_draft_user_forbidden(self, client):
        guest = _mk(client, "acc-g")
        assert client.get("/system/sandbox/draft",
                          params={"persona_id": "stone"},
                          headers=guest).status_code == 403
