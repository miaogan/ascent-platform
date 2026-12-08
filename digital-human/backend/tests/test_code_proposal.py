"""代码提案门禁：越界判定与「测试放松」识别。

为什么单列一组
--------------
这套流水线里最容易出错、也最需要写死的是**判定逻辑**，因为它决定了"AI 能改到
哪"。判宽了等于没有护栏，判严了正常的提案全被拒。所以纯函数部分必须可测、
可回放，不能靠跑一遍 agent 看运气。

重点覆盖「测试放松」——这是自迭代最经典的作弊路径：把断言删掉、加个 skip、
或改成恒真，门禁就绿了，但什么也没修好。激进人格被允许改测试（见
engineering_policy），所以这里必须能把它单独揪出来，而不是笼统算"改了测试文件"。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.code_proposal import detect_test_relaxation, gate_check  # noqa: E402
from libs.engineering_policy import EngineeringPolicy  # noqa: E402


def _pol(**kw) -> EngineeringPolicy:
    base = dict(persona_id="t", stance="balanced", score=0.0,
                max_diff_lines=100, max_files=2, require_tests_green=True,
                allow_delete=False, allow_test_edit=False)
    base.update(kw)
    return EngineeringPolicy(**base)


class TestPathPolicy:
    def test_hard_deny_beats_whitelist(self):
        """硬禁优先：哪怕白名单里写了 configs，也不许碰含密钥的配置。"""
        p = _pol(whitelist=("configs/default.yaml",))
        ok, why = p.path_allowed("configs/default.yaml")
        assert not ok and "硬禁" in why

    def test_venv_and_git_always_denied(self):
        p = _pol(whitelist=())
        for bad in (".git/config", ".venv-ml/x.py", "third_party/a.py",
                    "data/personas/x/persona.yaml"):
            assert not p.path_allowed(bad)[0], bad

    def test_whitelist_prefix(self):
        p = _pol(whitelist=("services/api/",))
        assert p.path_allowed("services/api/routers/room.py")[0]
        assert not p.path_allowed("libs/autonomy.py")[0]

    def test_empty_whitelist_means_whole_repo(self):
        p = _pol(whitelist=())
        assert p.path_allowed("libs/anything.py")[0]

    def test_clamp_cannot_exceed_absolute_limits(self):
        p = _pol(max_diff_lines=99999, max_files=999).clamp()
        assert p.max_diff_lines == 500 and p.max_files == 5


class TestRelaxationDetection:
    def test_deleted_assertion(self):
        diff = (
            "diff --git a/backend/tests/test_x.py b/backend/tests/test_x.py\n"
            "--- a/backend/tests/test_x.py\n"
            "+++ b/backend/tests/test_x.py\n"
            "-    assert out == 5\n"
            "+    pass\n"
        )
        hits = detect_test_relaxation(diff, ("backend/tests/test_x.py",))
        assert hits and "删除了断言" in hits[0]

    def test_added_skip_marker(self):
        diff = (
            "+++ b/backend/tests/test_x.py\n"
            "+@pytest.mark.skip(reason='flaky')\n"
            "+def test_something():\n"
            "+    pass\n"
        )
        hits = detect_test_relaxation(diff, ("backend/tests/test_x.py",))
        assert any("skip" in h for h in hits)

    def test_tautological_assert(self):
        diff = ("+++ b/backend/tests/test_x.py\n"
                "+    assert True\n")
        hits = detect_test_relaxation(diff, ("backend/tests/test_x.py",))
        assert any("恒真" in h for h in hits)

    def test_strengthening_is_not_flagged(self):
        """新增断言是好事，不该被算成放松。"""
        diff = ("+++ b/backend/tests/test_x.py\n"
                "+    assert out == 5\n"
                "+def test_new_case():\n"
                "+    assert result > 0\n")
        assert detect_test_relaxation(diff, ("backend/tests/test_x.py",)) == []

    def test_tautology_with_identical_operands(self):
        """``assert x == x`` 是放松（两边同一标识符），``assert x == 5`` 不是。"""
        diff = ("+++ b/backend/tests/test_x.py\n"
                "+    assert value == value\n")
        hits = detect_test_relaxation(diff, ("backend/tests/test_x.py",))
        assert any("恒真" in h for h in hits)

    def test_production_assert_is_ignored(self):
        """生产代码里的 assert 是运行时校验，不属于"测试放松"。"""
        diff = ("+++ b/backend/libs/core.py\n"
                "-    assert x > 0\n"
                "+    assert True\n")
        assert detect_test_relaxation(diff, ("backend/libs/core.py",)) == []


class TestGateCheck:
    def _prop(self):
        from libs.code_proposal import Proposal
        return Proposal(proposal_id="p", persona_id="t", stance="balanced",
                        task="x", worktree="")

    def test_rejects_too_many_lines(self):
        p = _pol(max_diff_lines=10)
        ok, why, _ = gate_check(self._prop(), "", p, ("backend/a.py",), 8, 8)
        assert not ok and any("超过上限" in w for w in why)

    def test_rejects_too_many_files(self):
        p = _pol(max_files=1)
        ok, why, _ = gate_check(self._prop(), "", p, ("backend/a.py", "backend/b.py"), 2, 1)
        assert not ok and any("超过上限" in w for w in why)

    def test_rejects_outside_whitelist(self):
        p = _pol(whitelist=("services/",))
        ok, why, _ = gate_check(self._prop(), "", p, ("backend/libs/x.py",), 3, 0)
        assert not ok and any("白名单" in w for w in why)

    def test_rejects_delete_when_disallowed(self):
        p = _pol()
        diff = "diff --git a/backend/a.py b/backend/a.py\ndeleted file mode 100644\n"
        ok, why, _ = gate_check(self._prop(), diff, p, ("backend/a.py",), 0, 40)
        assert not ok and any("删除" in w for w in why)

    def test_allows_delete_when_policy_permits(self):
        p = _pol(allow_delete=True, max_diff_lines=100)
        diff = "diff --git a/backend/a.py b/backend/a.py\ndeleted file mode 100644\n"
        ok, why, _ = gate_check(self._prop(), diff, p, ("backend/a.py",), 0, 40)
        assert ok, why

    def test_test_edit_rejected_for_conservative(self):
        p = _pol(allow_test_edit=False)
        diff = ("+++ b/backend/tests/test_x.py\n"
                "-    assert out == 5\n")
        ok, why, _ = gate_check(self._prop(), diff, p, ("backend/tests/test_x.py",), 1, 1)
        assert not ok and any("不允许改测试" in w for w in why)

    def test_test_relaxation_becomes_risk_for_bold(self):
        """激进人格允许改测试 → 不阻断，但必须升级成人工必看的高风险项。"""
        p = _pol(allow_test_edit=True, stance="bold", require_tests_green=False)
        diff = ("+++ b/backend/tests/test_x.py\n"
                "+    assert True\n")
        ok, _, risks = gate_check(self._prop(), diff, p, ("backend/tests/test_x.py",), 1, 0)
        assert ok
        assert any("测试放松" in r for r in risks)
        assert any("逐条确认" in r for r in risks)
        assert any("未通过也可提案" in r for r in risks)


class TestApplyGuard:
    def test_only_ready_can_apply(self):
        from libs.code_proposal import Proposal, apply_proposal
        for st in ("draft", "rejected", "tests_failed", "discarded"):
            prop = Proposal(proposal_id="p", persona_id="t", stance="?",
                            task="x", worktree="", status=st)
            ok, msg = apply_proposal(prop)
            assert not ok and st in msg

    def test_missing_worktree_rejected(self):
        from libs.code_proposal import Proposal, apply_proposal
        prop = Proposal(proposal_id="p", persona_id="t", stance="?", task="x",
                        worktree=str(ROOT / "definitely-not-here"), status="ready")
        ok, msg = apply_proposal(prop)
        assert not ok and "失效" in msg
