"""对比 MemoryStore(SQLite) 与 MemoryStorePG 的公开接口，找出签名漂移。

背景：PG 后端是后加的，靠人肉保持与 SQLite 后端接口一致。已抓到一次真实事故：
      `MemoryStorePG.add_fact()` 没有 `actor` 参数，而 API 层按 SQLite 的签名传了它，
      导致 `/memory/fact` 直接 500——但全量测试是绿的，因为 conftest 把
      `LDT_USE_PG` 关成了 0，测试根本没走到 PG 这条路径。

本脚本把「接口一致性」变成可执行的检查，而不是靠记忆。

用法：
    python scripts/check_store_parity.py            # 报告漂移
    python scripts/check_store_parity.py --strict   # 有漂移时退出码非 0
"""

from __future__ import annotations

import argparse
import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 只关心被外部（API 层）调用的公开方法
SKIP_PREFIX = ("_",)


def sig_of(obj: object, name: str) -> inspect.Signature | None:
    fn = getattr(obj, name, None)
    if fn is None or not callable(fn):
        return None
    try:
        return inspect.signature(fn)
    except (TypeError, ValueError):
        return None


def public_methods(store: object) -> set[str]:
    return {
        n for n in dir(store)
        if not n.startswith(SKIP_PREFIX) and callable(getattr(store, n, None))
    }


def param_names(sig: inspect.Signature) -> set[str]:
    return set(sig.parameters.keys())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true",
                    help="发现漂移时以非零退出码退出（供 CI 门禁用）")
    args = ap.parse_args(argv)

    from libs.memory import MemoryStore
    from libs.memory_pg import MemoryStorePG

    sq = MemoryStore.__new__(MemoryStore)      # 只取签名，不初始化
    pg = MemoryStorePG.__new__(MemoryStorePG)

    msq, mpg = public_methods(sq), public_methods(pg)

    print("=" * 66)
    print("  MemoryStore(SQLite) vs MemoryStorePG 接口一致性检查")
    print("=" * 66)

    problems: list[str] = []

    only_sq = sorted(msq - mpg)
    only_pg = sorted(mpg - msq)
    if only_sq:
        problems.append(f"PG 缺失方法: {only_sq}")
    if only_pg:
        print(f"  · PG 独有方法（可接受）: {only_pg}")

    for name in sorted(msq & mpg):
        ss, sp = sig_of(sq, name), sig_of(pg, name)
        if ss is None or sp is None:
            continue
        ns, np_ = param_names(ss), param_names(sp)
        missing = ns - np_
        extra = np_ - ns
        if missing or extra:
            detail = []
            if missing:
                detail.append(f"缺 {sorted(missing)}")
            if extra:
                detail.append(f"多 {sorted(extra)}")
            problems.append(f"{name}(): " + ", ".join(detail))

    if problems:
        print("\n  ❌ 发现漂移：")
        for p in problems:
            print(f"     - {p}")
    else:
        print("\n  ✅ 两套后端公开接口完全一致")

    print("=" * 66)
    if args.strict and problems:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
