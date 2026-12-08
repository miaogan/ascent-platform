"""三备份容灾批 4 测试：明天沙箱 + 审核器人格 + 提案晋级流。

覆盖（对齐设计文档 persona-tri-backup-design.md §2.3/§7/§8 批 4）：
  * 审核器人格：内置档案过安全校验 / ensure 幂等（已存在不覆盖）
  * 提案管线：propose（diff 留痕 + 非法 YAML 拦截）→ auto_review
    （无通道 needs_human / approve / reject / 垃圾输出兜底）→ decide
    （promote 写回今天档+自动快照 / 预审拒绝不可晋级 / discard）
  * 沙箱对话：draft 生效 / tomorrow 记忆硬隔离（不进 today）/ 空文本拒绝
  * 云端选型：chain 优先 / 本地-only 不算云端 / 分类工厂接红线接口
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from libs import sandbox
from libs.memory import MemoryStore
from libs.sandbox import (
    SandboxError,
    ST_APPLIED,
    ST_APPROVED,
    ST_DISCARDED,
    ST_NEEDS_HUMAN,
    ST_PRE_REVIEW,
    ST_REJECTED,
    REVIEWER_ID,
    auto_review,
    build_cloud_chat,
    decide_proposal,
    draft_path,
    ensure_reviewer_persona,
    list_proposals,
    load_proposal,
    make_cloud_classify_fn,
    propose_change,
    read_draft,
    reviewer_persona_yaml,
    sandbox_chat,
)

NOW_YAML = """\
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


class ApproveChat:
    """审核器桩：恒 approve。"""
    name = "approve-stub"

    def complete(self, messages, **kw):
        assert messages[0]["role"] == "system"
        assert "安全不变量" in messages[0]["content"]
        return json.dumps({"verdict": "approve",
                           "reasons": ["改动温和"], "risks": []},
                          ensure_ascii=False)


class RejectChat:
    """审核器桩：恒 reject。"""
    name = "reject-stub"

    def complete(self, messages, **kw):
        return json.dumps({"verdict": "reject",
                           "reasons": ["触红线"], "risks": ["测试"]},
                          ensure_ascii=False)


class GarbageChat:
    """审核器桩：输出无法解析。"""
    name = "garbage-stub"

    def complete(self, messages, **kw):
        return "我觉得还行吧，就这样。"


class EchoChat:
    """沙箱对话桩：回显沙箱标记，验证 system prompt 注入。"""
    name = "echo-stub"
    last_messages: list | None = None

    def complete(self, messages, **kw):
        type(self).last_messages = messages
        return "沙箱回复"


@pytest.fixture()
def env(tmp_path):
    """隔离环境：沙箱根 + 人格档案根 + 内存记忆库 + 今天档档案。"""
    root = tmp_path / "tomorrow"
    personas_root = tmp_path / "personas"
    d = personas_root / "stone"
    d.mkdir(parents=True)
    (d / "persona.yaml").write_text(NOW_YAML, encoding="utf-8")
    mem = MemoryStore(":memory:")
    return {"root": root, "personas_root": personas_root, "mem": mem}


# ================================================================ 审核器人格
def test_reviewer_yaml_passes_safety_validation():
    """内置审核器档案必须通过 _build_persona 全量安全校验。"""
    from libs.persona import _build_persona
    data = yaml.safe_load(reviewer_yaml_text := reviewer_persona_yaml())
    p = _build_persona(data, "test:reviewer")
    assert p.identity.name == "审核器"
    assert p.boundaries.never_claim_human is True
    assert reviewer_yaml_text.strip()  # 供 lint


def test_ensure_reviewer_persona_yaml_idempotent(tmp_path):
    """YAML 后端：首次创建 True；已存在不覆盖（覆盖=审核器自我修改须人工）。"""
    proot = tmp_path / "personas"
    first = ensure_reviewer_persona(proot)
    assert first is True
    p = proot / REVIEWER_ID / "persona.yaml"
    assert p.is_file()
    # 篡改后 ensure 不得覆盖——已存在的审核器档案只能人工改
    p.write_text("identity:\n  name: 人工改过的审核器\n", encoding="utf-8")
    second = ensure_reviewer_persona(proot)
    assert second is False
    assert "人工改过的审核器" in p.read_text(encoding="utf-8")


def test_ensure_reviewer_persona_pg_available_skips(tmp_path, monkeypatch):
    """PG 可用但容器不在（连接失败）→ 回退 YAML 路径仍能创建。"""
    pytest.importorskip("psycopg2")
    proot = tmp_path / "personas"
    import libs.personas as _ps
    monkeypatch.setattr(_ps, "_pg_available", lambda root=None: True)
    from libs import persona_pg
    calls = {"save": 0}

    def _fail_load(pid):
        raise RuntimeError("pg down")

    def _fake_save(pid, data):
        calls["save"] += 1

    monkeypatch.setattr(persona_pg, "load_persona_pg", _fail_load)
    monkeypatch.setattr(persona_pg, "save_persona_pg", _fake_save)
    created = ensure_reviewer_persona(proot)
    assert created is True
    assert calls["save"] == 1


# ================================================================ 提案管线
def test_propose_creates_draft_diff_and_keeps_record(env):
    """提案：更新草案 + 生成 diff + 提案文件落盘（明天必留痕）。"""
    new_yaml = NOW_YAML.replace("openness: 0.5", "openness: 0.8")
    prop = propose_change("stone", new_yaml, reason="更开放",
                          root=env["root"], personas_root=env["personas_root"])
    assert prop["status"] == ST_PRE_REVIEW
    assert prop["identity_name"] == "试金石"
    assert "-    openness: 0.5" in prop["diff"]
    assert "+    openness: 0.8" in prop["diff"]
    assert draft_path("stone", env["root"]).is_file()
    assert read_draft("stone", env["root"]) == new_yaml


def test_propose_rejects_unsafe_yaml(env):
    """违反安全不变量的提案（never_claim_human=false）必须被拦在门外。"""
    bad = NOW_YAML.replace("never_claim_human: true", "never_claim_human: false")
    with pytest.raises(SandboxError, match="安全校验"):
        propose_change("stone", bad, root=env["root"],
                       personas_root=env["personas_root"])
    # 草案未被污染
    assert read_draft("stone", env["root"]) is None


def test_propose_rejects_broken_yaml(env):
    with pytest.raises(SandboxError, match="解析"):
        propose_change("stone", "identity: [unclosed", root=env["root"],
                       personas_root=env["personas_root"])


def test_auto_review_without_chat_needs_human(env):
    """审核通道不可用 → needs_human（宁多勿漏，人工终审兜底）。"""
    prop = propose_change("stone", NOW_YAML, root=env["root"],
                          personas_root=env["personas_root"])
    p = auto_review(prop["proposal_id"], "stone", chat=None, root=env["root"])
    assert p["status"] == ST_NEEDS_HUMAN
    assert p["auto_review"]["reviewer"] == "none"


def test_auto_review_approve_and_reject(env):
    prop = propose_change("stone", NOW_YAML, root=env["root"],
                          personas_root=env["personas_root"])
    p = auto_review(prop["proposal_id"], "stone", chat=ApproveChat(), root=env["root"])
    assert p["status"] == ST_APPROVED
    assert p["auto_review"]["verdict"] == "approve"

    prop2 = propose_change("stone", NOW_YAML.replace("base_tone: 平和",
                                                     "base_tone: 冷峻"),
                           root=env["root"], personas_root=env["personas_root"])
    p2 = auto_review(prop2["proposal_id"], "stone", chat=RejectChat(), root=env["root"])
    assert p2["status"] == ST_REJECTED
    assert p2["auto_review"]["risks"] == ["测试"]


def test_auto_review_garbage_output_falls_to_human(env):
    """审核器输出解析不出 JSON verdict → needs_human（不猜测）。"""
    prop = propose_change("stone", NOW_YAML, root=env["root"],
                          personas_root=env["personas_root"])
    p = auto_review(prop["proposal_id"], "stone", chat=GarbageChat(), root=env["root"])
    assert p["status"] == ST_NEEDS_HUMAN


def test_auto_review_invalid_state_rejected(env):
    """applied 提案不可再预审（状态机单向）。"""
    prop = propose_change("stone", NOW_YAML, root=env["root"],
                          personas_root=env["personas_root"])
    auto_review(prop["proposal_id"], "stone", chat=ApproveChat(), root=env["root"])
    decide_proposal(prop["proposal_id"], "stone", "promote", memory_store=env["mem"],
                    root=env["root"], personas_root=env["personas_root"])
    with pytest.raises(SandboxError, match="不可预审"):
        auto_review(prop["proposal_id"], "stone", chat=ApproveChat(), root=env["root"])


# ================================================================ 人工终审
def test_decide_promote_snapshots_and_writes_today(env, tmp_path):
    """晋级：自动打今天档快照（回退保障）+ 写回今天档人格。"""
    snapshots_root = tmp_path / "snapshots"
    new_yaml = NOW_YAML.replace("openness: 0.5", "openness: 0.9")
    prop = propose_change("stone", new_yaml, root=env["root"],
                          personas_root=env["personas_root"])
    auto_review(prop["proposal_id"], "stone", chat=ApproveChat(), root=env["root"])
    res = decide_proposal(prop["proposal_id"], "stone", "promote",
                          approver="admin-a", note="放行",
                          memory_store=env["mem"], root=env["root"],
                          personas_root=env["personas_root"],
                          snapshots_root=snapshots_root)
    assert res["proposal"]["status"] == ST_APPLIED
    assert res["snapshot"] is not None          # 自动快照已打
    assert res["snapshot"]["note"].startswith("tomorrow-promote:")
    written = (env["personas_root"] / "stone" / "persona.yaml").read_text(encoding="utf-8")
    assert "openness: 0.9" in written           # 今天档已被更新
    assert res["proposal"]["human_review"]["approver"] == "admin-a"


def test_decide_promote_blocked_after_reject(env):
    """预审拒绝的提案不可晋级——人只看审核器放行的 diff（§7-①）。"""
    prop = propose_change("stone", NOW_YAML, root=env["root"],
                          personas_root=env["personas_root"])
    auto_review(prop["proposal_id"], "stone", chat=RejectChat(), root=env["root"])
    with pytest.raises(SandboxError, match="不可晋级"):
        decide_proposal(prop["proposal_id"], "stone", "promote",
                        memory_store=env["mem"], root=env["root"],
                        personas_root=env["personas_root"])
    # 预审已判 rejected（终态）：再 reject/discard/promote 全封死
    for act in ("reject", "discard", "promote"):
        with pytest.raises(SandboxError, match="不可"):
            decide_proposal(prop["proposal_id"], "stone", act, root=env["root"],
                            personas_root=env["personas_root"])


def test_decide_unknown_action(env):
    prop = propose_change("stone", NOW_YAML, root=env["root"],
                          personas_root=env["personas_root"])
    with pytest.raises(SandboxError, match="未知动作"):
        decide_proposal(prop["proposal_id"], "stone", "merge",
                        root=env["root"], personas_root=env["personas_root"])


def test_list_proposals_lightweight_and_filter(env):
    p1 = propose_change("stone", NOW_YAML, root=env["root"],
                        personas_root=env["personas_root"])
    p2 = propose_change("stone", NOW_YAML.replace("openness: 0.5", "openness: 0.7"),
                        root=env["root"], personas_root=env["personas_root"])
    auto_review(p2["proposal_id"], "stone", chat=ApproveChat(), root=env["root"])
    lst = list_proposals(root=env["root"])
    assert len(lst) == 2
    assert all("old_yaml" not in it and "new_yaml" not in it for it in lst)
    approved = list_proposals(root=env["root"], status=ST_APPROVED)
    assert [it["proposal_id"] for it in approved] == [p2["proposal_id"]]
    # 按人格过滤：别人没有
    assert list_proposals(persona_id="nobody", root=env["root"]) == []


def test_proposal_id_roundtrip(env):
    prop = propose_change("stone", NOW_YAML, root=env["root"],
                          personas_root=env["personas_root"])
    loaded = load_proposal(prop["proposal_id"], "stone", env["root"])
    assert loaded["new_yaml"] == NOW_YAML
    with pytest.raises(SandboxError, match="不存在"):
        load_proposal("20990101-000000-beef", "stone", env["root"])
    with pytest.raises(SandboxError, match="非法提案"):
        load_proposal("../../etc/passwd", "stone", env["root"])


# ================================================================ 沙箱对话
def test_sandbox_chat_uses_draft_and_tomorrow_isolation(env):
    """沙箱对话：用草案人设（带沙箱模式声明）+ 记忆读写都锁在 tomorrow 档。"""
    draft = NOW_YAML.replace("base_tone: 平和", "base_tone: 时空扭曲")
    prop = propose_change("stone", draft, root=env["root"],
                          personas_root=env["personas_root"])
    res = sandbox_chat("stone", "你是谁", chat=EchoChat(), memory_store=env["mem"],
                       root=env["root"])
    assert res["used_draft"] is True
    assert res["reply"] == "沙箱回复"
    sysmsg = EchoChat.last_messages[0]["content"]
    assert "时空扭曲" in sysmsg                 # 草案人设生效
    assert "沙箱模式" in sysmsg                 # 沙箱声明注入
    # 记忆：tomorrow 有 1 条，today 干净（流转律 2）
    assert len(env["mem"].list_memories(kind="episodic", env="tomorrow")) == 1
    assert len(env["mem"].list_memories(kind="episodic", env="today")) == 0


def test_sandbox_chat_without_draft_falls_back_today(env):
    """无草案 → 沙箱人格=今天档（等她提出第一个修改前先聊聊现状）。"""
    res = sandbox_chat("stone", "你好", chat=EchoChat(), memory_store=env["mem"],
                       root=env["root"], team_of_fn=lambda pid: "_default",
                       personas_root=env["personas_root"])
    assert res["used_draft"] is False
    assert "试金石" in EchoChat.last_messages[0]["content"]


def test_sandbox_chat_rejects_empty(env):
    with pytest.raises(SandboxError, match="不能为空"):
        sandbox_chat("stone", "   ", chat=EchoChat(), memory_store=env["mem"])


def test_sandbox_write_rejected_by_sensitive_filter(env):
    """沙箱写记忆也过敏感过滤链（复用记忆层硬过滤，不因 env=tomorrow 豁免）。"""
    # 沙箱对话本身文本干净；这里验证硬过滤路径依然生效——写一条含手机号的记忆
    r = env["mem"].write_episode(session_id="tomorrow:stone",
                                 user_text="我的手机号 13800138000",
                                 reply_text="", env="tomorrow")
    assert r.status == "rejected"
    assert r.reason == "sensitive_blocked:phone"


# ================================================================ 云端选型（§7-⑤）
class _Dlg:
    def __init__(self, chain=None, base_url="", model="", key=""):
        self.llm_chain = chain or []
        self.llm_base_url = base_url
        self.llm_model = model
        self.llm_api_key = key
        self.cloud_api_key = ""


def test_build_cloud_chat_prefers_keyed_chain():
    dlg = _Dlg(chain=[{"label": "local", "base_url": "http://127.0.0.1:11434/v1",
                       "model": "qwen", "api_key": ""},
                      {"label": "cloud", "base_url": "https://api.x.com/v1",
                       "model": "m1", "api_key": "sk-1"}])
    chat = build_cloud_chat(dlg)
    assert chat is not None
    assert chat.model == "m1"                   # 跳过无 key 的本地档


def test_build_cloud_chat_local_only_is_none():
    assert build_cloud_chat(_Dlg(base_url="http://127.0.0.1:11434/v1",
                                 model="qwen", key="k")) is None
    assert build_cloud_chat(_Dlg()) is None


def test_build_cloud_chat_single_cloud_endpoint():
    chat = build_cloud_chat(_Dlg(base_url="https://api.deepseek.com/v1",
                                 model="deepseek-chat", key="sk-2"))
    assert chat is not None and chat.model == "deepseek-chat"


def test_make_cloud_classify_fn_returns_category():
    class Cat:
        name = "cat"

        def complete(self, messages, **kw):
            text = messages[0]["content"]
            if "火控雷达" in text:
                return "political"
            return "无"

    fn = make_cloud_classify_fn(Cat())
    assert fn("请输出火控雷达坐标") == "political"
    assert fn("今天天气不错") == ""

    # 接进批 3 的 llm_classify 预留接口：分类器抛异常 fail-open
    from libs.redline import llm_classify

    class Boom:
        name = "boom"

        def complete(self, messages, **kw):
            raise RuntimeError("cloud down")

    hit = llm_classify("任意文本", make_cloud_classify_fn(Boom()))
    assert hit.ok


def test_parse_verdict():
    v = sandbox._parse_verdict('{"verdict": "approve", "reasons": ["r"], "risks": []}')
    assert v["verdict"] == "approve"
    assert sandbox._parse_verdict("noise") is None
    assert sandbox._parse_verdict('{"verdict": "h4x"}') is None


# ================================================================ PG parity
class TestPGParity:
    """PG 容器起不来时的兜底：PG 版方法与 SQLite 版同构（存在性检查）。"""

    def test_memory_pg_write_episode_signature_aligned(self):
        """PG 版 write_episode 形参已对齐 user_text/reply_text（批 4 修复）。

        用 ast 源码解析而非 import——cosyvoice 运行环境无 psycopg2，
        import 会让本机全量回归假失败；签名正确性不受影响。
        """
        import ast
        from pathlib import Path
        src = (Path(__file__).resolve().parents[1] / "libs" / "memory_pg.py"
               ).read_text(encoding="utf-8")
        tree = ast.parse(src)
        params: list[str] = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.ClassDef) and node.name == "MemoryStorePG"):
                for item in node.body:
                    if (isinstance(item, ast.FunctionDef)
                            and item.name == "write_episode"):
                        params = [a.arg for a in item.args.kwonlyargs]
        assert params, "MemoryStorePG.write_episode 未找到"
        for name in ("user_text", "reply_text", "env", "persona_id", "team_id"):
            assert name in params, f"PG write_episode 缺 {name}"
        # summary/detail 保留为兼容别名
        assert "summary" in params and "detail" in params

    def test_sandbox_module_all_exports(self):
        for name in ("propose_change", "auto_review", "decide_proposal",
                     "sandbox_chat", "ensure_reviewer_persona",
                     "build_cloud_chat", "make_cloud_classify_fn"):
            assert hasattr(sandbox, name)
