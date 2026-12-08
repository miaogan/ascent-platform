"""代码提案流水线：隔离 → 生成 → 校验 → 门禁 → 裁决 → 合入/回滚。

它为什么长这样
--------------
「让 AI 改自己的代码」最难的部分从来不是生成，而是**失效时怎么办**。所以这里
每个环节都按「它会怎么坏」设计，而不是按 happy path 设计：

  * 生成在 **git worktree** 里做，主工作区一行都不动；坏了大不了删掉 worktree。
  * 改动量**不采信模型的自我汇报**，一律由 ``git diff --numstat`` 统计——
    模型说"只改了三行"而实际删了半个文件，这种事一定会发生。
  * 门禁在**提案侧**跑 pytest，把输出原文存进证据；不看模型说"测试通过了"。
  * 合入用 ``git apply`` 补丁，不用文件复制——补丁失败就整笔不生效，天然原子。
  * 回滚是删 worktree + 不 apply，主工作区从未被污染，所以"回滚"不需要额外代码。

测试放松检测（``detect_test_relaxation``）
-----------------------------------------
允许改测试是危险的：把 ``assert x == 5`` 改成 ``assert x == x``、加
``pytest.mark.skip``、删掉断言，都能让红变绿而什么都没修好。激进人格被允许改测试
（见 engineering_policy），所以这里必须把「放松型改动」单独识别出来，升级为
必须人工确认的高风险项——而不是笼统算作"改了测试文件"。

与 flake8/pylint 的区别
-----------------------
它不判断"代码写得好不好"，只判断**这笔改动有没有越界**：路径、体量、测试方向。
风格好坏交给人和后续的测试去回答。
"""
from __future__ import annotations

import difflib
import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from libs.engineering_policy import is_intent_doc

ROOT = Path(__file__).resolve().parents[1]     # backend/
REPO = ROOT.parent                              # 仓库根（git 根）
WORKTREE_BASE = ROOT / "data" / "backups" / "tomorrow"
# 提案落盘目录。放 data/ 而不是 out/：out/ 是临时产物（跑脚本就可能被清），
# 提案要跨会话存活。整个目录 gitignore——提案里有大段 diff，且属于本地状态。
PROPOSAL_DIR = ROOT / "data" / "proposals"

# 测试文件的识别：只看路径，不看内容（内容用来判断改动的方向）
_TEST_PATH_RE = re.compile(r"(^|/)(tests?)/|(^|/)test_[^/]*\.py$|_test\.py$")
# "放松"信号：新增 skip/xfail、注释掉断言、把比较改成恒真
_RELAX_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"^\+\s*@pytest\.mark\.(skip|skipif|xfail)", "新增 skip/xfail 标记"),
    (r"^\+\s*(pytest\.skip|pytest\.xfail)\(", "新增运行时跳过"),
    (r"^-\s*assert\s", "删除了断言"),
    (r"^\+\s*#\s*assert\s", "把断言注释掉"),
    (r"^\+\s*assert\s+(\w+)\s*==\s*\1\s*$", "断言被改成恒真形式（两边同一标识符）"),
    (r"^\+\s*assert\s+True\b", "新增恒真断言"),
)
# "加强"信号：新增断言 / 新增测试函数 → 是好事，不算放松
_STRENGTHEN_RE = re.compile(r"^\+\s*(assert |def test_|async def test_)")


class ProposalError(RuntimeError):
    """流水线无法继续（环境/参数问题），与"提案被门禁拒绝"区分开。"""


@dataclass
class TestGate:
    """pytest 门禁结果。"""

    ran: bool = False
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    returncode: int = -1
    output_tail: str = ""
    targets: tuple[str, ...] = ()

    @property
    def green(self) -> bool:
        return self.ran and self.returncode == 0 and self.failed == 0 and self.errors == 0

    def summary(self) -> str:
        if not self.ran:
            return "未运行"
        return (f"{'通过' if self.green else '未通过'} "
                f"({self.passed} passed / {self.failed} failed / "
                f"{self.errors} error / {self.skipped} skipped)")


@dataclass
class Proposal:
    """一笔待裁决的代码改动。"""

    proposal_id: str
    persona_id: str
    stance: str
    task: str
    worktree: str
    files: tuple[str, ...] = ()
    added: int = 0
    removed: int = 0
    diff: str = ""
    gate_ok: bool = True
    gate_reasons: tuple[str, ...] = ()
    intent_change: bool = False        # 是否动了「项目目标」类文档（元层操作）
    intent_files: tuple[str, ...] = ()
    tests: TestGate = field(default_factory=TestGate)
    risks: tuple[str, ...] = ()
    review: dict[str, Any] = field(default_factory=dict)   # 语义预审裁决（_reviewer）
    snapshot_id: str = ""          # 合入前打的文件快照（回滚依据）
    status: str = "draft"          # draft | rejected | tests_failed | review_rejected | ready | applied | rolled_back | discarded
    created_ts: int = 0

    def to_dict(self) -> dict[str, Any]:
        # worktree 与 diff 必须一起存：界面要展示 diff、裁决后要按 worktree 合入。
        # 曾经只存摘要，结果 API 侧拿不到 diff、也重建不出可 apply 的提案。
        return {
            "proposal_id": self.proposal_id, "persona_id": self.persona_id,
            "stance": self.stance, "task": self.task, "files": list(self.files),
            "worktree": self.worktree, "diff": self.diff,
            "added": self.added, "removed": self.removed,
            "gate_ok": self.gate_ok, "gate_reasons": list(self.gate_reasons),
            "intent_change": self.intent_change,
            "intent_files": list(self.intent_files),
            "tests": {"green": self.tests.green, "summary": self.tests.summary(),
                      "tail": self.tests.output_tail[-2000:]},
            "risks": list(self.risks), "status": self.status,
            "review": dict(self.review), "snapshot_id": self.snapshot_id,
            "created_ts": self.created_ts,
        }


# ---------------------------------------------------------------- git 原语
def _git(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise ProposalError(f"git {' '.join(args)} 失败: {p.stderr.strip()[:300]}")
    return p


def _new_id(persona_id: str) -> str:
    return f"{persona_id}-{time.strftime('%Y%m%d-%H%M%S')}"


def create_worktree(proposal_id: str) -> Path:
    """在 ``data/backups/tomorrow`` 下建一个 detached worktree。

    放在 gitignore 目录里，避免污染主工作区的 ``git status``；detached HEAD 保证
    它不会被人误当分支提交。
    """
    wt = WORKTREE_BASE / proposal_id / "wt"
    if wt.exists():
        raise ProposalError(f"worktree 已存在: {wt}")
    wt.parent.mkdir(parents=True, exist_ok=True)
    _git(["worktree", "add", "--detach", str(wt), "HEAD"], cwd=REPO)
    return wt


def cleanup_worktree(wt: Path) -> None:
    """删 worktree。失败不抛——残留比报错更容易善后（下次 prune 能收）。"""
    if not wt.exists():
        return
    _git(["worktree", "remove", "--force", str(wt)], cwd=REPO, check=False)
    _git(["worktree", "prune"], cwd=REPO, check=False)
    shutil.rmtree(wt, ignore_errors=True)


def diff_stats(wt: Path) -> tuple[str, int, int, tuple[str, ...]]:
    """返回 (完整 diff, 新增行, 删除行, 改动文件列表)。

    改动量**必须**从这里取，不采信模型自述——它说"只改了几行"而实际删了半个
    文件是常态，而且这种谎报是善意的（模型不是在骗人，是真的没数）。

    统计范围是**整个仓库**而不是只 ``backend/``：项目级文档在数字人的 ``docs/``
    （如 VERSION-PLAN），只统计 ``backend`` 会让"目标变更"这类改动凭空消失
    ——2026-11-21 实测踩到，diff 显示 0 行、门禁直接失效。
    worktree 是干净的 HEAD 副本，只有我们动过的文件会出现在 diff 里。
    """
    diff = _git(["diff", "HEAD"], cwd=wt, check=False).stdout
    num = _git(["diff", "--numstat", "HEAD"], cwd=wt, check=False).stdout
    added = removed = 0
    files: list[str] = []
    for line in num.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        a, r, path = parts[0], parts[1], parts[2]
        if a.isdigit():
            added += int(a)
        if r.isdigit():
            removed += int(r)
        files.append(path)
    return diff, added, removed, tuple(files)


def _rel(path: str) -> str:
    """仓库根 → backend 相对路径（策略里的白名单用的是这个口径）。"""
    p = path.replace("\\", "/")
    return p[len("backend/"):] if p.startswith("backend/") else p


# ---------------------------------------------------------------- 测试放松检测
def detect_test_relaxation(diff: str, files: tuple[str, ...]) -> list[str]:
    """识别「把测试改松」的改动。返回人类可读的风险描述（空=没发现）。

    只对测试文件生效：生产代码里出现 ``assert`` 不算（那是运行时校验）。
    """
    test_files = [f for f in files if _TEST_PATH_RE.search(_rel(f))]
    if not test_files:
        return []
    hits: list[str] = []
    current = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[4:].strip()
        if not _TEST_PATH_RE.search(_rel(current)):
            continue
        for pat, desc in _RELAX_PATTERNS:
            if re.search(pat, line):
                hits.append(f"{desc}（{_rel(current)}）：{line.strip()[:90]}")
    # 加强型改动不算风险，但也不掩盖放松型；去重保序
    seen: set[str] = set()
    uniq = [h for h in hits if not (h in seen or seen.add(h))]
    return uniq


# ---------------------------------------------------------------- 完整性校验
def validate_outputs(wt: Path, targets: list[str],
                     originals: dict[str, str]) -> list[str]:
    """模型产出的完整性校验。返回问题列表（空=没问题）。

    这一步比听起来重要：模型最常见的失败**不是改错**，而是**没输出完**——
    输出预算被截断，或者它自己"省略了中间不变的部分"。两种都会让文件变成残片，
    而且 ``git diff`` 只会老实显示"删了 340 行"，不会告诉你这是事故。

    两道最便宜的防线：
      1. 行数不能显著缩水（<70% 基本等于截断）；
      2. Python 文件必须能编译——截断的文件连语法都过不了。
    """
    problems: list[str] = []
    for rel in targets:
        f = wt / rel
        if not f.is_file():
            continue
        new = f.read_text(encoding="utf-8")
        old = originals.get(rel, "")
        n_new, n_old = len(new.splitlines()), len(old.splitlines())
        if n_old and n_new < n_old * 0.7:
            problems.append(
                f"{_rel(rel)} 输出仅 {n_new} 行（原 {n_old} 行，{n_new / n_old:.0%}）"
                f"——疑似输出被截断或模型省略了未改动部分")
        if rel.endswith(".py"):
            try:
                compile(new, rel, "exec")
            except SyntaxError as e:
                problems.append(
                    f"{_rel(rel)} 语法错误（第 {e.lineno} 行: {e.msg}）"
                    f"——通常是输出被截断")
    return problems


# ---------------------------------------------------------------- 生成与补丁
class PatchApplyError(RuntimeError):
    """补丁无法安全应用（片段找不到 / 有歧义 / 格式不对）。"""


_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_+-]*\s*$", re.MULTILINE)


def build_generation_prompt(persona: Any, policy: Any, rel_path: str,
                            old: str, task: str, patch_mode: bool = False) -> list[dict]:
    """构造生成用 messages。人格给风格，policy 给边界，两条不能混。

    抽到 libs 是因为 CLI（scripts/propose_code_change.py）和 API（routers/proposal.py）
    都要用——两份 prompt 迟早漂移，而 prompt 一漂移，"同一人格应该产出同类改动"
    这个前提就不成立了。
    """
    head = (
        "\n\n【现在的身份是项目的维护者】\n"
        f"你在改自己的项目{'' if patch_mode else '代码'}。"
        f"{'文件：' if patch_mode else '当前文件：'}{rel_path}\n"
        "\n【这次动手的规矩】\n"
        f"- {policy.tone}\n"
        f"- 最多改 {policy.max_diff_lines} 行"
        + ("" if patch_mode else f"、{policy.max_files} 个文件")
        + "（超了会被门禁直接打回，白干）\n"
    )
    if patch_mode:
        tail = (
            "\n【输出格式】\n"
            "输出**一个 JSON 对象**，不要解释、不要 markdown 围栏：\n"
            '{"patches": [{"old": "要被替换的原文", "new": "替换后的新内容"}]}\n'
            "要求：\n"
            "- `old` 必须是文件里**逐字复制**的片段（含缩进、空行），且在全文只出现一次；\n"
            "- 只提你要改的那几处，没动的地方一个字都不要写；\n"
            "- 一个补丁对应一个改动点，最多 6 个；\n"
            "- `new` 可以为空字符串表示删除该片段。\n"
        )
    else:
        tail = (
            ("- 不允许删除文件\n" if not policy.allow_delete
             else "- 可以删，但删掉的东西得说得出理由\n")
            + ("- 不允许改测试\n" if not policy.allow_test_edit else
               "- 可以改测试，但把测试改松（删断言/加 skip/改恒真）会被单独标成高风险\n")
            + ("- 改完测试必须全绿\n" if policy.require_tests_green
               else "- 允许测试没跑绿就交，但会被标成「未验证」，必须人工确认\n")
            + "\n【输出格式】\n"
            "只输出**修改后的完整文件内容**，从第一行到最后一行，不要解释、不要 diff、"
            "不要 markdown 围栏。代码里不要留 TODO 或省略号。\n"
        )
    sys_prompt = persona.build_system_prompt("private") + head + tail
    user = f"任务：{task}\n\n当前文件全文（{len(old.splitlines())} 行）：\n{old}"
    return [{"role": "system", "content": sys_prompt},
            {"role": "user", "content": user}]


def apply_text_patches(old: str, patches: list[dict]) -> str:
    """把「原文片段 → 新片段」逐条替换进文件。

    为什么需要这条路：让模型输出**完整文件**时，token 消耗与文件大小成正比，
    改一个 689 行文档里的一小节也要吐 689 行——既贵又容易被输出上限截断
    （实测两次：87/422 行、331/689 行，都是这么断的）。定点替换把成本压到和
    **改动量**成正比，顺带把截断风险降到几乎为零。

    代价是必须严格：片段找不到或多处命中都直接拒绝，不做模糊匹配——
    模糊匹配会改到不该改的地方，比失败糟糕得多。
    """
    if not patches:
        raise PatchApplyError("模型没有给出任何替换片段")
    out = old
    for i, p in enumerate(patches, 1):
        if not isinstance(p, dict):
            raise PatchApplyError(f"第 {i} 个补丁不是对象")
        old_text = p.get("old") or ""
        new_text = p.get("new")
        if not old_text or new_text is None:
            raise PatchApplyError(f"第 {i} 个补丁缺少 old/new")
        n = out.count(old_text)
        if n == 0:
            raise PatchApplyError(
                f"第 {i} 个补丁的 old 片段在文件里找不到（前 60 字：{old_text[:60]!r}）")
        if n > 1:
            raise PatchApplyError(
                f"第 {i} 个补丁的 old 片段出现 {n} 次，有歧义，拒绝替换")
        out = out.replace(old_text, str(new_text), 1)
    return out


def parse_patches(raw: str) -> list[dict]:
    """从模型输出里解析补丁列表。容忍围栏与前后废话。"""
    t = raw.strip()
    t = _FENCE_RE.sub("", t)
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    data = None
    try:
        data = json.loads(t)
    except Exception:                                      # noqa: BLE001
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            try:
                data = json.loads(m.group(0))
            except Exception:                          # noqa: BLE001
                data = None
    if isinstance(data, dict):
        data = data.get("patches")
    if not isinstance(data, list):
        raise PatchApplyError("模型输出不含 patches 数组")
    return data


def strip_fence(text: str) -> str:
    """剥掉模型爱加的 markdown 围栏。模型几乎一定会加，剥不掉就会写坏文件。"""
    t = text.strip()
    if not t.startswith("```"):
        return text
    lines = t.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    while lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 门禁
def gate_check(prop: Proposal, diff: str, policy: Any,
               files: tuple[str, ...], added: int, removed: int) -> tuple[bool, list[str], list[str]]:
    """白名单 + 体量 + 删除 + 测试放松。返回 (通过, 拒绝原因, 风险提示)。"""
    reasons: list[str] = []
    risks: list[str] = []

    if not files:
        reasons.append("没有任何改动")
    if len(files) > policy.max_files:
        reasons.append(f"改动 {len(files)} 个文件，超过上限 {policy.max_files}")
    total = added + removed
    if total > policy.max_diff_lines:
        reasons.append(f"改动 {total} 行，超过上限 {policy.max_diff_lines}")

    for f in files:
        ok, why = policy.path_allowed(_rel(f))
        if not ok:
            reasons.append(f"{_rel(f)}: {why}")

    if "deleted file mode" in diff and not policy.allow_delete:
        reasons.append("包含删除文件，但该人格不允许删除")

    relax = detect_test_relaxation(diff, files)
    if relax:
        if not policy.allow_test_edit:
            reasons.append("修改了测试文件且该人格不允许改测试")
        else:
            # 允许改测试的人格：不阻断，但每一条都要人工确认
            risks.extend(f"测试放松：{x}" for x in relax)
            risks.append("上述测试改动会让门禁变松，人工终审时必须逐条确认")

    if not policy.require_tests_green:
        risks.append("该人格允许「测试未通过也可提案」——合入前必须人工确认测试结论")

    # 目标变更：改的是「要做什么」，不是「怎么做」。
    # 代码改错测试能拦；目标改错没人拦得住——后续所有改动都会朝新目标去。
    intent = [_rel(f) for f in files if is_intent_doc(_rel(f))]
    if intent:
        risks.append(f"目标变更（intent_change）：涉及 {'、'.join(intent)}")
        risks.append("目标变更会改变后续所有改动的判断基准——必须人工终审，"
                     "并写清「把什么目标改成什么、为什么」")

    return (not reasons), reasons, risks


def run_tests(wt: Path, targets: list[str], timeout: int = 900) -> TestGate:
    """在 worktree 里跑 pytest 子集。

    解释器用当前进程的 ``sys.executable``：主进程是 py313（测试基线就是它跑的），
    worktree 里没有虚拟环境也不需要——依赖装在解释器里，不在仓库里。

    cwd 必须是 ``<worktree>/backend``：pytest 的 rootdir 与 conftest 都在这一层，
    指到仓库根会找不到 ``tests/``（实测会直接 0 收集，看起来像"全绿"——比报错更糟）。
    """
    import sys

    if not targets:
        return TestGate(ran=False, output_tail="未指定测试目标")
    run_dir = wt / "backend"
    if not run_dir.is_dir():
        return TestGate(ran=False, output_tail=f"worktree 缺少 backend 目录: {run_dir}")
    cmd = [sys.executable, "-m", "pytest", *targets, "-q", "--no-header"]
    try:
        p = subprocess.run(cmd, cwd=str(run_dir), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return TestGate(ran=True, returncode=-9, output_tail=f"超时（>{timeout}s）",
                        targets=tuple(targets))
    out = (p.stdout or "") + (p.stderr or "")
    # 从 pytest 的汇总行解析计数；解析不出就全部留 0（此时 green 会因 returncode 判负）
    def _n(pat: str) -> int:
        m = re.search(pat, out)
        return int(m.group(1)) if m else 0
    return TestGate(
        ran=True,
        passed=_n(r"(\d+) passed"),
        failed=_n(r"(\d+) failed"),
        errors=_n(r"(\d+) error"),
        skipped=_n(r"(\d+) skipped"),
        returncode=p.returncode,
        output_tail=out[-4000:],
        targets=tuple(targets),
    )


# ---------------------------------------------------------------- 主流程
def create_proposal(
    *,
    persona_id: str,
    task: str,
    target_files: list[str],
    generate_fn: Callable[[str, str, Any], str],
    policy: Any,
    test_targets: list[str] | None = None,
    keep_worktree: bool = False,
) -> Proposal:
    """一笔提案的完整流程。

    ``target_files``：仓库根相对的路径，如 ``backend/services/api/routers/room.py``
    ``generate_fn(rel_path, old_content, policy) -> new_content``：LLM 出口注入。
    只负责产出**文件内容**，不负责产出 diff —— diff 由 git 算，模型无权自述。
    """
    pid = _new_id(persona_id)
    prop = Proposal(proposal_id=pid, persona_id=persona_id,
                    stance=getattr(policy, "stance", "?"), task=task,
                    worktree="", created_ts=int(time.time() * 1000))

    # 先做路径预检：没有授权的目标不该浪费一次 LLM 调用（也避免"生成完才拒绝"
    # 给人"已经改了"的错觉）。这里只拦硬性无权，体量与内容留给后面的门禁。
    for rel in target_files:
        ok, why = policy.path_allowed(_rel(rel))
        if not ok:
            prop.gate_ok = False
            prop.gate_reasons = (f"{_rel(rel)}: {why}",)
            prop.status = "rejected"
            return prop

    wt = create_worktree(pid)
    prop.worktree = str(wt)
    originals: dict[str, str] = {}
    try:
        for rel in target_files:
            f = wt / rel
            if not f.is_file():
                raise ProposalError(
                    f"目标文件不在 worktree 里: {rel}\n"
                    f"  worktree 基于 HEAD 创建，**未提交的新文件不在其中**。"
                    f"先把当前改动 commit，再提案；否则基线与提案对象对不上。")
            old = f.read_text(encoding="utf-8")
            originals[rel] = old
            new = generate_fn(_rel(rel), old, policy)
            if new is None:
                raise ProposalError(f"模型没有为 {rel} 产出内容")
            if new.strip() == old.strip():
                continue                      # 没改动，跳过（不制造空提案）
            f.write_text(new, encoding="utf-8")

        diff, added, removed, files = diff_stats(wt)
        prop.diff, prop.added, prop.removed, prop.files = diff, added, removed, files
        prop.intent_files = tuple(_rel(f) for f in files if is_intent_doc(_rel(f)))
        prop.intent_change = bool(prop.intent_files)

        ok, reasons, risks = gate_check(prop, diff, policy, files, added, removed)
        # 完整性校验与体量门禁并列：截断的文件即使行数没超也要拦下
        integrity = validate_outputs(wt, target_files, originals)
        if integrity:
            ok = False
            reasons = list(reasons) + integrity
        prop.gate_ok, prop.gate_reasons = ok, tuple(reasons)
        prop.risks = tuple(risks)
        if not ok:
            prop.status = "rejected"
            return prop

        if test_targets:
            prop.tests = run_tests(wt, test_targets)
            if not prop.tests.green:
                if policy.require_tests_green:
                    prop.status = "tests_failed"
                    return prop
                prop.risks = prop.risks + (
                    f"测试未通过（{prop.tests.summary()}），但该人格允许以未验证状态提案",)
        prop.status = "ready"
        return prop
    finally:
        if not keep_worktree and prop.status in ("rejected", "tests_failed"):
            cleanup_worktree(wt)
            prop.worktree = ""


def apply_proposal(prop: Proposal, repo: Path = REPO) -> tuple[bool, str]:
    """把提案合入主工作区。失败整笔不生效（git apply 是原子的）。

    合入**前**先打文件快照（``libs/snapshots.py``）：改动只停在工作区、不自动 commit，
    想撤销时 ``git checkout`` 会把用户自己的未提交改动一起冲掉。快照只备份这笔提案
    碰过的文件，回滚时也只动它们。
    """
    if prop.status != "ready":
        return False, f"状态 {prop.status} 不允许合入（只有 ready 可以）"
    wt = Path(prop.worktree)
    if not wt.exists():
        return False, "worktree 已不存在，提案失效"

    # 目标文件在主工作区必须干净，否则补丁可能打到半截
    dirty = _git(["status", "--porcelain"], cwd=repo, check=False).stdout
    touched = {_rel(f) for f in prop.files}
    conflicts = [ln for ln in dirty.splitlines()
                 if _rel(ln[3:].strip()) in touched]
    if conflicts:
        return False, ("主工作区这些文件有未提交改动，拒绝合入（避免打半截）："
                       + "; ".join(c[:80] for c in conflicts[:3]))

    patch = _git(["diff", "HEAD"], cwd=wt, check=False).stdout
    if not patch.strip():
        return False, "提案没有内容"

    # 先打快照再合入。顺序反了就没得退——这是唯一一个"做错就补不回来"的顺序点。
    try:
        from libs import snapshots
        snap = snapshots.take(prop.proposal_id, prop.persona_id, list(prop.files),
                              note=prop.task[:120])
        prop.snapshot_id = snap.snap_id
    except Exception as e:                                 # noqa: BLE001
        return False, f"合入前打快照失败，为安全起见不执行：{e}"

    # 必须用**二进制**喂给 git apply：Windows 下 text=True 会把 stdin 的 \n
    # 转成 \r\n，而仓库里是 LF（.gitattributes 强制 eol=lf），于是每一条 hunk
    # 都对不上，报 "patch does not apply" —— 实测踩到，diff 本身完全正确。
    p = subprocess.run(["git", "apply", "--3way", "-"], cwd=str(repo),
                       input=patch.encode("utf-8"), capture_output=True)
    if p.returncode != 0:
        err = (p.stderr or p.stdout).decode("utf-8", "replace").strip()
        return False, f"git apply 失败：{err[:300]}"
    prop.status = "applied"
    return True, "已合入工作区（未提交，需人工 commit）"


def discard_proposal(prop: Proposal) -> None:
    """丢弃提案。因为改动一直在 worktree 里，这里只需要删目录——没有"撤销"代码。"""
    if prop.worktree:
        cleanup_worktree(Path(prop.worktree))
        prop.worktree = ""
    prop.status = "discarded"
