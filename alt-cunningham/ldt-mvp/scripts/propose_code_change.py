# -*- coding: utf-8 -*-
"""用某个人格对代码提一笔改动：生成 → 门禁 → 测试 → 出裁决材料。

它不是"AI 自动改代码"，而是**让位格性格决定它敢改多大，再让护栏决定它能不能落地**。
同一个任务交给奥特·坎宁安和强尼·银手，会得到两种风格完全不同的提案；两者都必须
过同一套门禁，只是门禁参数随人格变化（激进人格的预审更严）。

用法
----
    # 保守人格：修一处输入校验
    python scripts/propose_code_change.py --persona alt_cunningham \
        --task "float(choice) 非法输入会导致 500" \
        --file ldt-mvp/services/api/routers/room.py \
        --tests tests/test_api_room.py

    # 激进人格：重构同一个文件
    python scripts/propose_code_change.py --persona johnny \
        --task "把投票与自动规则两个域从 room.py 拆出去" \
        --file ldt-mvp/services/api/routers/room.py --no-tests

    # 只看模型想怎么改，不建 worktree、不跑测试
    python scripts/propose_code_change.py --persona johnny --task "..." --file ... --dry-run

提案不会自动合入：``create_proposal`` 停在 ``ready``，合入要人显式 --apply。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 模块级导入：补丁/围栏/提示词的实现都在 libs.code_proposal（CLI 与 API 共用一份）。
# main() 里还会再 import 一次是为了延迟加载重依赖；这里给测试与外部调用用。
from libs.code_proposal import (  # noqa: E402,F401
    PatchApplyError, apply_text_patches, build_generation_prompt,
    parse_patches, strip_fence)


def build_prompt(persona, policy, rel_path: str, old: str, task: str,
                 patch_mode: bool = False) -> list[dict]:
    """薄封装：真正实现在 libs.code_proposal（CLI 与 API 共用一份 prompt）。"""
    return build_generation_prompt(persona, policy, rel_path, old, task, patch_mode)


def main() -> int:
    ap = argparse.ArgumentParser(description="人格驱动的代码提案")
    ap.add_argument("--config", default=str(ROOT / "configs" / "default.yaml"))
    ap.add_argument("--persona", required=True)
    ap.add_argument("--task", required=True, help="要解决什么问题（一句话）")
    ap.add_argument("--file", dest="files", action="append", required=True,
                    help="仓库根相对路径，可重复")
    ap.add_argument("--tests", nargs="*", default=None,
                    help="pytest 目标（相对 ldt-mvp），不给则不跑测试")
    ap.add_argument("--no-tests", action="store_true", help="明确不跑测试")
    ap.add_argument("--dry-run", action="store_true", help="只让模型输出，不建 worktree")
    ap.add_argument("--patch", action="store_true",
                    help="定点替换模式：模型只给「原文→新文」片段，适合大文档")
    ap.add_argument("--review", action="store_true",
                    help="用 _reviewer 人格做语义预审（判夹带私货/绕过校验/目标是否自利）")
    ap.add_argument("--apply", action="store_true", help="裁决通过后直接合入工作区")
    ap.add_argument("--out", default="", help="缺省 data/proposals（与 API 共用）")
    ap.add_argument("--max-tokens", type=int, default=8000)
    args = ap.parse_args()

    from libs.code_proposal import (PatchApplyError, ProposalError, apply_proposal,
                                    apply_text_patches, build_generation_prompt,
                                    create_proposal, discard_proposal,
                                    parse_patches, strip_fence)
    from libs.config import load_config
    from libs.engineering_policy import load as load_policy
    from libs.persona import load_persona_by_id

    cfg = load_config(args.config)
    persona = load_persona_by_id(args.persona)
    policy = load_policy(args.persona)

    print("=" * 74)
    print(f"人格驱动代码提案 · {args.persona}")
    print("=" * 74)
    print(f"人格      : {persona.identity.name}（{policy.stance}, score {policy.score:+.2f}）")
    for n in policy.notes:
        print(f"  推导    : {n}")
    print(f"护栏      : diff≤{policy.max_diff_lines} 行 / 文件≤{policy.max_files} / "
          f"测试全绿={'必须' if policy.require_tests_green else '不强制'} / "
          f"删文件={'允许' if policy.allow_delete else '禁止'} / "
          f"改测试={'允许' if policy.allow_test_edit else '禁止'} / 预审={policy.review_strictness}")
    print(f"任务      : {args.task}")
    print(f"目标      : {', '.join(args.files)}")

    # ---------------- LLM ----------------
    # 必须用**放大后的输出预算**：对话档默认 max_tokens 只有 1024（为了首包延迟），
    # 而改一个 400 多行的文件要 5~6k tokens。用默认值会让模型输出到一半被砍断，
    # 残片写进文件、diff 显示"删了 340 行"（实测 2026-11-21 第一次跑就是这样）。
    import logging
    from dataclasses import replace

    from libs.backends import (BackendChain, backend_config_from_dialogue,
                               build_chat_chain)

    bc = backend_config_from_dialogue(cfg.dialogue)
    eps = [replace(e, max_tokens=args.max_tokens) for e in bc.llm_endpoints()]
    nexus_reviewer_chat = None
    if cfg.nexusflow.enabled:
        from libs.nexusflow import NexusFlowClient
        nexus_chat = NexusFlowClient(cfg.nexusflow).chat_backend()
        chain = BackendChain(
            "code", [nexus_chat], logger=logging.getLogger("propose")
        )
        nexus_reviewer_chat = nexus_chat
    elif eps:
        chain = BackendChain("code", [e.build() for e in eps],
                             logger=logging.getLogger("propose"))
    else:
        chain = build_chat_chain(bc, logger=logging.getLogger("propose"))
    if not getattr(chain, "backends", None):
        print("! 没有可用 LLM")
        return 2
    print(f"LLM       : {len(chain.backends)} 档，输出预算 {args.max_tokens} tokens")

    calls: list[dict] = []

    def generate(rel_path: str, old: str, pol):
        msgs = build_prompt(persona, pol, rel_path, old, args.task,
                            patch_mode=args.patch)
        t0 = time.perf_counter()
        raw = "".join(chain.invoke_stream("stream", msgs))
        dt = time.perf_counter() - t0
        if args.patch:
            try:
                patches = parse_patches(raw)
                new = apply_text_patches(old, patches)
            except PatchApplyError as e:
                print(f"  ! 补丁解析/应用失败: {e}")
                calls.append({"file": rel_path, "elapsed_s": round(dt, 1),
                              "error": str(e), "raw_head": raw[:400]})
                raise
            print(f"  生成 {rel_path}: {len(patches)} 处替换 → "
                  f"{len(new.splitlines())} 行, {dt:.1f}s")
        else:
            new = strip_fence(raw)
            print(f"  生成 {rel_path}: {len(new.splitlines())} 行, {dt:.1f}s")
        calls.append({"file": rel_path, "elapsed_s": round(dt, 1),
                      "out_lines": len(new.splitlines()), "raw_head": raw[:200]})
        return new

    from libs.code_proposal import PROPOSAL_DIR
    out_dir = Path(args.out) if args.out else PROPOSAL_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.dry_run:
        for rel in args.files:
            old = (REPO / rel).read_text(encoding="utf-8")
            try:
                new = generate(rel, old, policy)
            except PatchApplyError as e:
                print(f"! 补丁失败，未产出文件: {e}")
                return 2
            d = out_dir / f"{args.persona}-{Path(rel).stem}.dryrun.txt"
            d.write_text(new, encoding="utf-8")
            print(f"  → {d}")
        return 0

    tests = None if args.no_tests else (args.tests or None)
    try:
        prop = create_proposal(
            persona_id=args.persona, task=args.task, target_files=args.files,
            generate_fn=generate, policy=policy, test_targets=tests,
            keep_worktree=True,
        )
    except (ProposalError, PatchApplyError) as e:
        print(f"! 流水线中断: {e}")
        return 2

    # ---------------- 裁决材料 ----------------
    print("\n--- 提案 ---")
    print(f"编号      : {prop.proposal_id}")
    print(f"状态      : {prop.status}")
    print(f"改动      : {prop.added}+ / {prop.removed}- （共 {prop.added + prop.removed} 行，"
          f"{len(prop.files)} 文件）")
    print(f"文件      : {', '.join(prop.files) or '（无）'}")
    print(f"门禁      : {'通过' if prop.gate_ok else '拒绝'}")
    for r in prop.gate_reasons:
        print(f"  ✗ {r}")
    print(f"测试      : {prop.tests.summary()}")
    if prop.intent_change:
        print(f"目标变更  : 是 —— {', '.join(prop.intent_files)}")
    if prop.risks:
        print("风险标注  :")
        for r in prop.risks:
            print(f"  ⚠ {r}")

    # ---------------- 语义预审（_reviewer） ----------------
    if args.review and prop.status == "ready":
        from libs.intent_review import load_reviewer, review_proposal
        # 预审要单独放宽超时：对话档的 10s 是「首包」上限，而预审是**非流式**
        # 一次拿完整 JSON，整段生成时间都要算在超时里（实测 10s 必超）。
        reviewer_chat = (
            nexus_reviewer_chat
            if cfg.nexusflow.enabled
            else (replace(eps[0], timeout=90.0).build() if eps else None)
        )
        rv = review_proposal(prop, reviewer_chat, policy=policy,
                            reviewer_persona=load_reviewer())
        prop.review = rv.to_dict()
        print("\n--- 语义预审（_reviewer）---")
        print(f"裁决      : {rv.verdict}（{rv.reviewer}）")
        for r in rv.reasons:
            print(f"  依据    : {r}")
        for r in rv.risks:
            print(f"  风险    : {r}")
        if rv.verdict == "reject":
            prop.status = "review_rejected"
            print("预审否决：提案不进入合入流程（worktree 保留供排查）")
        elif rv.verdict == "needs_human":
            print("预审无法判定 → 必须人工终审后自行 apply")

    dpath = out_dir / f"{prop.proposal_id}.diff"
    dpath.write_text(prop.diff, encoding="utf-8")
    jpath = out_dir / f"{prop.proposal_id}.json"
    jpath.write_text(json.dumps({**prop.to_dict(), "llm_calls": calls,
                                 "policy": policy.to_dict()},
                                ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\ndiff      : {dpath}")
    print(f"报告      : {jpath}")

    # ---------------- 合入 / 丢弃 ----------------
    if prop.status == "ready":
        if args.apply:
            ok, msg = apply_proposal(prop)
            print(f"合入      : {'成功' if ok else '失败'} — {msg}")
            if ok:
                print("  （改动已在工作区，未提交；请自行 review 后 commit）")
                return 0
            return 1
        print("未合入：提案停在 ready。确认后加 --apply，或人工 review diff。")
        return 0

    print(f"提案未被接受（{prop.status}），worktree 保留供排查：{prop.worktree}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
