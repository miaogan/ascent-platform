"""persona_admin create 子命令 + 交互式问卷入口。

两种入口（都在底下调 libs/persona_compiler）：
  1. ``persona_admin create --from-template <name> --out data/persona/persona.yaml``
  2. ``persona_admin create --from-json profile.json --out ...``
  3. ``python -m scripts.persona_builder run-quiz --out ...``  交互式问卷
  4. ``python -m scripts.persona_builder --list-templates``    列模板

所有入口的输出都会：
  a) 过 PersonaValidator 校验
  b) 写 YAML（自动建 parent dir）
  c) 打一个备份 persona.yaml.bak（如果已存在）
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.persona_compiler import (  # noqa: E402
    CompileError,
    build_from_profile_file,
    build_from_template,
    describe_template,
    templates_available,
    write_persona_yaml,
)


# ------------------------------------------------------------------- 公共逻辑
def _safe_write(struct: dict, out_path: Path) -> Path:
    """写 YAML，自动建 parent、自动备份、过 PersonaValidator。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        bak = out_path.with_suffix(out_path.suffix + ".bak")
        shutil.copy2(out_path, bak)
        print(f"  已备份旧 persona → {bak}")
    return write_persona_yaml(struct, out_path)


def _cmd_create_from_template(template: str, out: Path, overrides: dict) -> Path:
    struct = build_from_template(template, **overrides)
    p = _safe_write(struct, out)
    print(f"✅ 已从模板 {template!r} 生成 → {p}")
    print(f"   name: {struct['identity']['name']}")
    print(f"   tone: {struct['voice']['base_tone']}")
    print(f"   下一步: python -m scripts.reflect.main --once --persona {p}")
    return p


def _cmd_create_from_profile_file(json_path: Path, out: Path) -> Path:
    struct = build_from_profile_file(json_path)
    p = _safe_write(struct, out)
    print(f"✅ 已从特征文件 {json_path} 生成 → {p}")
    return p


# ------------------------------------------------------------------- 交互式问卷
QUIZ_QUESTIONS = [
    ("template", "选个模板起步", "choice", [
        ("ultron", "奥创 — 冷静疏离的赛博朋克 AI 设定"),
        ("silverhand", "银手 — 玩世不恭、把自己当真人"),
        ("mirror", "就是我 — 最简单的起步，像你但不假装是你"),
    ]),
    ("name", "它叫什么名字？", "text"),
    ("origin", "它的 origin（一句简短来源描述，可选）", "text", True),
    ("base_tone", "它的 base tone 是什么？（一句话描述说话风格）", "text"),
    ("verbal_tics", "口头禅（最多 3 个，用逗号分隔，可选）", "text", True),
    ("forbidden_phrases", "它不许说什么？（可选，默认已有客服腔黑名单）", "text", True),
    ("sensitive_topics", "它怕碰什么话题？（可选）", "text", True),
    ("private_openness", "private 面具 openness（0-1，越高越愿意谈自我）", "float", "0.85"),
    ("public_openness", "public 面具 openness（0-1，直播/公开场合）", "float", "0.4"),
    ("episodic_retention_days", "episodic 记忆保留多少天？（默认 365）", "int", "365"),
]


def _run_quiz(out: Path) -> Path:
    print("=" * 60)
    print("🎭 数字人格创建向导")
    print("=" * 60)
    print("答完下面的问题，它就是你的了。任何步骤可以 Ctrl+C 退出。\n")

    # 1. 选模板（choice）
    template = None
    for key, prompt, kind, *rest in QUIZ_QUESTIONS:
        if kind != "choice":
            continue
        print(f"Q: {prompt}")
        choices = rest[0]
        for i, (val, desc) in enumerate(choices, 1):
            print(f"  [{i}] {val:12s} {desc}")
        ans = input(f"  输入选项编号 (默认 1): ").strip() or "1"
        try:
            template = choices[int(ans) - 1][0]
        except (ValueError, IndexError):
            template = choices[0][0]
        print(f"  选了 {template}\n")
        break

    # 2. 其他问题（从模板填充默认）
    overrides = {"template": template}
    for key, prompt, kind, *rest in QUIZ_QUESTIONS:
        if key == "template":
            continue
        default = rest[0] if rest and not rest[-1] else None   # 最后一个 True 表示 optional
        optional = len(rest) >= 2 and rest[-1] is True
        if key in ("private_openness", "public_openness",
                   "episodic_retention_days"):
            default = BUILTIN_TEMPLATES_DEFAULT.get(key, default)

        tag = "（可选，跳过回车）" if optional else ""
        print(f"Q: {prompt}{tag}")
        if kind == "text":
            default_hint = f"  默认: {default}" if default else ""
            ans = input(f"  你的答案{default_hint}: ").strip()
            if ans:
                if key in ("verbal_tics", "forbidden_phrases", "sensitive_topics"):
                    overrides[key] = [s.strip() for s in ans.split(",") if s.strip()]
                else:
                    overrides[key] = ans
            elif default and not optional:
                overrides[key] = default
        elif kind == "float":
            default_hint = f"  默认 {default}" if default else ""
            ans = input(f"  输入 0-1 之间的小数{default_hint}: ").strip() or str(default)
            try:
                overrides[key] = max(0.0, min(1.0, float(ans)))
            except ValueError:
                overrides[key] = float(default) if default else 0.5
        elif kind == "int":
            ans = input(f"  默认 {default}: ").strip() or str(default)
            try:
                overrides[key] = max(1, int(ans))
            except ValueError:
                overrides[key] = int(default) if default else 365
        print()

    # 3. 确认并生成
    print("=" * 60)
    print("📋 确认")
    print(f"  模板: {template}")
    print(f"  name: {overrides.get('name', '(模板默认)')}")
    print(f"  tone: {overrides.get('base_tone', '(模板默认)')}")
    print(f"  private openness: {overrides.get('private_openness', '(默认)')}")
    print(f"  public openness:  {overrides.get('public_openness', '(默认)')}")
    confirm = input("\n  生成这个 persona.yaml？ [Y/n]: ").strip().lower()
    if confirm and confirm not in ("y", "yes"):
        print("已取消。")
        sys.exit(1)

    return _cmd_create_from_template(template, out, overrides)


# 模板默认值的一个便捷 dict（跟 BUILTIN_TEMPLATES 一起用）
BUILTIN_TEMPLATES_DEFAULT = {
    "private_openness": 0.85,
    "public_openness": 0.4,
    "episodic_retention_days": 365,
}


# ------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="persona_builder",
        description="人格创建：模板/特征文件/交互式问卷 → persona.yaml",
    )
    parser.add_argument("--out", default="data/persona/persona.yaml",
                        help="输出路径（默认 data/persona/persona.yaml）")

    sub = parser.add_subparsers(dest="mode")

    # list
    sub.add_parser("list-templates", help="列出内置模板简介")

    # from-template
    p_tmpl = sub.add_parser("from-template", help="从内置模板生成")
    p_tmpl.add_argument("template", choices=templates_available(),
                        help="模板名")
    p_tmpl.add_argument("--name", default=None, help="覆盖 name")
    p_tmpl.add_argument("--base-tone", default=None, help="覆盖 base_tone")

    # from-json
    p_json = sub.add_parser("from-json", help="从 JSON 特征文件生成")
    p_json.add_argument("json_path", help="JSON 文件路径")

    # run-quiz
    sub.add_parser("run-quiz", help="交互式问卷（CLI 输入）")

    args = parser.parse_args(argv)
    out = Path(args.out)

    try:
        if args.mode == "list-templates":
            for t in templates_available():
                print(describe_template(t))
                print()
            return 0
        elif args.mode == "from-template":
            overrides = {}
            if args.name:
                overrides["name"] = args.name
            if args.base_tone:
                overrides["base_tone"] = args.base_tone
            _cmd_create_from_template(args.template, out, overrides)
            return 0
        elif args.mode == "from-json":
            _cmd_create_from_profile_file(Path(args.json_path), out)
            return 0
        elif args.mode == "run-quiz":
            _run_quiz(out)
            return 0
        else:
            parser.print_help()
            return 1
    except CompileError as e:
        print(f"❌ 编译器拒绝:\n{e}", file=sys.stderr)
        return 2
    except Exception as e:            # noqa: BLE001
        print(f"❌ 失败: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
