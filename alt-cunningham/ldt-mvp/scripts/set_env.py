#!/usr/bin/env python3
"""把 LLM 降级链的密钥设成用户级环境变量（Windows 用 winreg，其他平台给指引）。

为什么要脚本而不是直接把 key 写进 configs/default.yaml
------------------------------------------------------
那个文件虽然被 .gitignore 忽略，但只要躺在磁盘上，就有被误提交、被同步、
被打包带走的可能。密钥放环境变量里，配置模板（default.example.yaml）
就能安心入库，换机器时也不用翻历史找 key。

配置里这样写就能读到（libs/config.py 的 _expand_env 负责展开）::

    api_key: ${LDT_BAILIAN_KEY}

未设置时展开成空串，并由 ``DialogueConfig._validate_llm_chain`` 明确报错
"云端地址但没有 api_key"——不会带着字面量 "${VAR}" 发出去换一个看不懂的 401。

用法
----
    python scripts/set_env.py --bailian sk-xxx --deepseek sk-yyy
    python scripts/set_env.py --bailian sk-xxx          # 只设一个
    python scripts/set_env.py --show                    # 看当前设了没（打码）
    python scripts/set_env.py --remove                  # 删掉用户级变量

设完之后**新开一个终端**才生效（环境变量不会向已运行的进程广播）。
"""
from __future__ import annotations

import argparse
import os
import sys

KEYS = ("LDT_BAILIAN_KEY", "LDT_DEEPSEEK_KEY")


def _mask(v: str) -> str:
    """只显示前后几位——避免整个 key 落在终端日志或截屏里。"""
    if not v:
        return ""
    head = v[:6]
    tail = v[-4:] if len(v) > 10 else ""
    return head + "..." + tail if tail else head + "..."


def _win_set(name: str, value: str | None) -> bool:
    """写/删 HKCU\\Environment。返回 False 表示非 Windows 或写失败。"""
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment",
                            0, winreg.KEY_SET_VALUE) as k:
            if value is None:
                winreg.DeleteValue(k, name)
            else:
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        return True
    except OSError as e:
        print(f"  写注册表失败: {e}", file=sys.stderr)
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="set_env", description=__doc__.splitlines()[0])
    ap.add_argument("--bailian", default="", help="阿里云百炼（DashScope）API Key")
    ap.add_argument("--deepseek", default="", help="DeepSeek API Key")
    ap.add_argument("--show", action="store_true", help="查看当前状态（打码）")
    ap.add_argument("--remove", action="store_true", help="删除用户级变量")
    args = ap.parse_args(argv)

    if args.show:
        for k in KEYS:
            v = os.environ.get(k) or ""
            print(f"  {k:<18} {'已设置 (' + _mask(v) + ')' if v else '未设置'}")
        print("\n  注意：这里读的是当前进程环境；刚 set 过的话要新开终端才看得到。")
        return 0

    pairs = {"LDT_BAILIAN_KEY": args.bailian, "LDT_DEEPSEEK_KEY": args.deepseek}
    values = {k: v for k, v in pairs.items() if v}

    if args.remove:
        ok = False
        for k in KEYS:
            if _win_set(k, None):
                print(f"  已删除用户级变量 {k}")
                ok = True
            else:
                print(f"  无法删除 {k}（非 Windows 或权限不足）；"
                      f"Windows 上也可手动：系统属性 → 环境变量")
        return 0 if ok else 1

    if not values:
        print("没有传任何 key。")
        print("  python scripts/set_env.py --bailian sk-xxx --deepseek sk-yyy")
        print("  python scripts/set_env.py --show      # 看当前状态")
        return 1

    is_win = sys.platform.startswith("win")
    done = 0
    for k, v in values.items():
        if is_win and _win_set(k, v):
            print(f"  已设置 {k}（{len(v)} 字符）")
            done += 1
        else:
            # 非 Windows：给出手动设置命令，不静默失败
            print(f"  无法自动设置 {k}。请手动 export：")
            print(f"      export {k}='{v}'")

    if done:
        print("\n完成。请【新开一个终端】再启动服务——已运行的进程读不到新环境变量。")
        print("然后验证：python -m services.api.main --dry-run")
    return 0 if done == len(values) else 1


if __name__ == "__main__":
    raise SystemExit(main())
