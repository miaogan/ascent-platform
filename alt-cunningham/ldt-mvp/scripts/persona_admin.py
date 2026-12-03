"""人格管理 CLI（P6）：查 / 删 / 回滚 / 日报。

它存在的唯一理由，是把设计文档 §8.1 的三个问题变成三条命令——答不上来，
"有边界"就是空话：

    1. 它为什么变成现在这样？   persona_admin.py why
                                （翻 memory_audit + 最近的反思日报）
    2. 能不能退回上周的它？     persona_admin.py snapshot create   # 先存
                                persona_admin.py snapshot restore <名字>
                                （persona.yaml + memory.db 一起回滚）
    3. 它记住了什么我不知道的？ persona_admin.py memory list --since 7d

命令一览::

    persona_admin.py stats                          # 记忆与关系状态概览
    persona_admin.py memory list [--since 7d]       # 看它记住了什么
    persona_admin.py memory show <kind> <id>        # 看一条的完整内容
    persona_admin.py memory delete <kind> <id>      # 让它忘掉一条（--yes）
    persona_admin.py audit [--since 3d]             # 谁、何时、动了什么
    persona_admin.py relational                     # 它现在对你的态度
    persona_admin.py report [list|show [日期]]      # 反思日报
    persona_admin.py snapshot [create|list|restore] # 每日快照与回滚
    persona_admin.py why                            # 一页讲清"为什么变成这样"

全局选项（写在子命令**之前**）：``--config`` / ``--memory`` / ``--persona`` / ``--snapshot-dir``。

**删除与回滚都不可逆**，因此必须要 ``--yes``；不给就只打印"将要发生什么"。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.config import AppConfig, load_config  # noqa: E402
from libs.memory import MemoryStore  # noqa: E402
from libs.persona import PersonaError, load_persona  # noqa: E402

DEFAULT_SNAPSHOT_DIR = ROOT / "data" / "snapshots"
_UNIT_MS = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}


# ---------------------------------------------------------------- 小工具
def parse_since(spec: str | None, now_ms: int | None = None) -> int | None:
    """把 ``7d`` / ``12h`` / ``30m`` / ``2w`` 或纯毫秒时间戳解析成绝对毫秒。

    返回的是"窗口下界"（绝对毫秒），直接喂给 ``MemoryStore.list_memories(since=...)``。
    """
    if spec is None:
        return None
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    s = str(spec).strip().lower()
    if not s:
        return None
    if s.isdigit():
        # 纯数字：长度像毫秒时间戳就当时间戳，否则按"小时"处理（历史习惯）
        return int(s) if len(s) >= 12 else now_ms - int(s) * _UNIT_MS["h"]
    num, unit = s[:-1], s[-1]
    if unit not in _UNIT_MS or not num.isdigit():
        raise ValueError(f"--since 只认 7d / 12h / 30m / 2w 或毫秒时间戳，收到 {spec!r}")
    return now_ms - int(num) * _UNIT_MS[unit]


def fmt_ts(ms: int | None) -> str:
    if not ms:
        return "-"
    return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d %H:%M:%S")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


# ---------------------------------------------------------------- 打开资源
def _load_persona_or_none(path: str):
    """人格文件给记忆过滤器提供 never_remember 禁语表；缺失/非法都不阻断管理操作。"""
    try:
        return load_persona(path)
    except FileNotFoundError:
        return None
    except PersonaError as e:
        print(f"[警告] persona 不合法，将忽略其禁语表：\n{e}", file=sys.stderr)
        return None


def open_memory(cfg: AppConfig, args) -> MemoryStore:
    path = getattr(args, "memory", None) or cfg.dialogue.memory_path
    persona_path = getattr(args, "persona", None) or cfg.dialogue.persona_path
    return MemoryStore(path, persona=_load_persona_or_none(persona_path))


def memory_path_of(cfg: AppConfig, args) -> str:
    return getattr(args, "memory", None) or cfg.dialogue.memory_path


def persona_path_of(cfg: AppConfig, args) -> str:
    return getattr(args, "persona", None) or cfg.dialogue.persona_path


def snapshot_dir_of(args) -> Path:
    return Path(getattr(args, "snapshot_dir", None) or DEFAULT_SNAPSHOT_DIR)


def report_dir_of(cfg: AppConfig, args) -> Path:
    return Path(getattr(args, "report_dir", None) or cfg.reflect.report_dir)


# ---------------------------------------------------------------- 快照
def _consistent_copy_db(src: Path, dst: Path) -> None:
    """用 ``VACUUM INTO`` 复制一个**一致**的 SQLite 副本（WAL 也一起收干净）。"""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    conn = sqlite3.connect(str(src))
    try:
        conn.execute("VACUUM INTO ?", (str(dst),))
    finally:
        conn.close()


def create_snapshot(*, memory_path: str, persona_path: str, snap_dir: Path,
                    label: str = "", now_ms: int | None = None) -> Path:
    """存一份 persona.yaml + memory.db 的快照，答"能不能退回上周的它"。"""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    name = datetime.fromtimestamp(now_ms / 1000).strftime("%Y%m%d-%H%M%S")
    if label:
        name += f"-{label}"
    d = Path(snap_dir) / name
    d.mkdir(parents=True, exist_ok=True)

    files: dict[str, str] = {}
    mp, pp = Path(memory_path), Path(persona_path)
    if mp.exists():
        _consistent_copy_db(mp, d / "memory.db")
        files["memory.db"] = _sha256(d / "memory.db")
    if pp.exists():
        shutil.copy2(pp, d / "persona.yaml")
        files["persona.yaml"] = _sha256(d / "persona.yaml")

    (d / "manifest.json").write_text(
        json.dumps({"created_at": now_ms, "label": label, "files": files},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    return d


def list_snapshots(snap_dir: Path) -> list[dict]:
    snap_dir = Path(snap_dir)
    if not snap_dir.exists():
        return []
    out = []
    for d in sorted(snap_dir.iterdir(), reverse=True):
        if not d.is_dir():
            continue
        mf = d / "manifest.json"
        meta = {}
        if mf.exists():
            try:
                meta = json.loads(mf.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                meta = {}
        out.append({"name": d.name, "path": str(d),
                    "created_at": int(meta.get("created_at", 0)),
                    "label": str(meta.get("label", "")),
                    "files": sorted((meta.get("files") or {}).keys())})
    return out


def restore_snapshot(name: str, *, snap_dir: Path, memory_path: str, persona_path: str,
                     only: str = "all") -> list[str]:
    """把快照内容写回现场（persona.yaml + memory.db）。返回实际恢复的文件名列表。"""
    d = Path(snap_dir) / name
    if not d.is_dir():
        raise FileNotFoundError(f"快照不存在: {name}")
    if only not in ("all", "memory", "persona"):
        raise ValueError(f"only 只能是 all / memory / persona，收到 {only!r}")

    restored: list[str] = []
    mem_src = d / "memory.db"
    if only in ("all", "memory") and mem_src.exists():
        dst = Path(memory_path)
        # 覆盖前清掉可能残留的 WAL 侧文件，否则新旧内容会混在一起
        for side in (f"{dst}-wal", f"{dst}-shm"):
            Path(side).unlink(missing_ok=True)
        shutil.copy2(mem_src, dst)
        restored.append("memory.db")
    per_src = d / "persona.yaml"
    if only in ("all", "persona") and per_src.exists():
        shutil.copy2(per_src, Path(persona_path))
        restored.append("persona.yaml")
    return restored


# ---------------------------------------------------------------- 子命令
def _rel_pid(args) -> str | None:
    """--persona 参数 → relational 分档键（多人格叙事分档；缺省 None=_default）。"""
    return getattr(args, "persona", None)


def cmd_stats(cfg: AppConfig, args) -> int:
    with open_memory(cfg, args) as m:
        st = m.stats()
        rel = m.relational(persona_id=_rel_pid(args))
    if args.json:
        print(json.dumps({**st, "relational": rel}, ensure_ascii=False, indent=2))
        return 0
    print(f"记忆库        {st['path']}")
    print(f"事件记忆      {st['episodic']} 条（归档 {st['archived']}）")
    print(f"事实记忆      {st['semantic']} 条")
    print(f"被拒写入      {st['rejected_writes']} 次（隐私硬过滤拦截）")
    pid_label = f"{_rel_pid(args)}" if _rel_pid(args) else "default"
    print(f"人格范围      {pid_label}")
    print(f"亲密度/信任   {rel['intimacy']:.2f} / {rel['trust']:.2f}")
    print(f"自我叙事      {rel['self_narrative'] or '（尚未生成）'}")
    print(f"未解问题      {rel['open_questions'] or '（无）'}")
    print(f"禁语表        {', '.join(st['never_remember']) or '（空）'}")
    return 0


def cmd_memory_list(cfg: AppConfig, args) -> int:
    since = parse_since(args.since)
    with open_memory(cfg, args) as m:
        rows = m.list_memories(kind=args.kind, since=since, limit=args.limit,
                               profile=args.profile, include_archived=args.all)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("（窗口内没有记忆）")
        return 0
    print(f"{'类型':<8} {'ID':>4}  {'时间':<19} {'标记':<16}内容")
    for r in rows:
        tags = []
        if r["kind"] == "episodic":
            tags.append(f"sal={r['salience']:.2f}")
        else:
            tags.append(f"conf={r.get('confidence', 0.0):.2f}")
        if r["shareable"]:
            tags.append("可分享")
        if r.get("archived"):
            tags.append("已归档")
        print(f"{r['kind']:<8} {r['id']:>4}  {fmt_ts(r['ts']):<19} "
              f"{','.join(tags) or '-':<16}{r['text']}")
    print(f"\n共 {len(rows)} 条。删除某条：persona_admin.py memory delete <类型> <ID> --yes")
    return 0


def cmd_memory_show(cfg: AppConfig, args) -> int:
    with open_memory(cfg, args) as m:
        row = m.get_memory(args.kind, args.id)
    if row is None:
        print(f"没有找到 {args.kind} #{args.id}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(row, ensure_ascii=False, indent=2, default=str))
        return 0
    for k, v in row.items():
        if k in ("embedding",) or (isinstance(v, bytes)):
            v = f"<{len(v)} bytes>"
        if k.endswith("_seen") or k in ("ts", "last_seen"):
            v = f"{v} ({fmt_ts(int(v))})" if v else v
        if k == "updated_at":
            v = f"{v} ({fmt_ts(int(v))})" if v else v
        print(f"{k:<14}{v}")
    return 0


def cmd_memory_delete(cfg: AppConfig, args) -> int:
    with open_memory(cfg, args) as m:
        row = m.get_memory(args.kind, args.id)
        if row is None:
            print(f"没有找到 {args.kind} #{args.id}", file=sys.stderr)
            return 1
        if not args.yes:
            print(f"将要删除 {args.kind} #{args.id}：\n  {row.get('summary') or row.get('object')}")
            print("确认无误后加上 --yes 重跑。")
            return 2
        gone = m.delete(args.kind, args.id, actor="user")
    print("已删除，audit 留痕（actor=user）。它现在'不记得'这条了。" if gone else "删除失败")
    return 0


def cmd_audit(cfg: AppConfig, args) -> int:
    since = parse_since(args.since)
    with open_memory(cfg, args) as m:
        rows = m.audit_log(limit=args.limit, since=since)
    if args.action:
        rows = [r for r in rows if r["action"] == args.action]
    if args.actor:
        rows = [r for r in rows if r["actor"] == args.actor]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("（窗口内没有审计记录）")
        return 0
    print(f"{'时间':<19} {'动作':<8} {'对象':<16} {'原因':<24}发起者")
    for r in rows:
        target = f"{r['table_name'] or '-'}#{r['row_id'] if r['row_id'] is not None else '-'}"
        print(f"{fmt_ts(r['ts']):<19} {r['action']:<8} {target:<16} "
              f"{r['reason']:<24}{r['actor']}")
    print(f"\n共 {len(rows)} 条。actor 区分写入来源：dialogue=实时链路，reflect_loop=离线反思。")
    return 0


def cmd_relational(cfg: AppConfig, args) -> int:
    with open_memory(cfg, args) as m:
        rel = m.relational(persona_id=_rel_pid(args))
    if args.json:
        print(json.dumps(rel, ensure_ascii=False, indent=2))
        return 0
    pid_label = _rel_pid(args) or "default"
    print(f"人格     {pid_label}")
    print(f"亲密度   {rel['intimacy']:.2f}")
    print(f"信任     {rel['trust']:.2f}")
    print(f"未解问题 {rel['open_questions'] or '（无）'}")
    print(f"自我叙事 {rel['self_narrative'] or '（尚未生成）'}")
    print(f"更新于   {fmt_ts(rel['updated_at'])}")
    return 0


def cmd_report(cfg: AppConfig, args) -> int:
    d = report_dir_of(cfg, args)
    if args.report_cmd == "list":
        files = sorted(d.glob("*.md"), reverse=True) if d.exists() else []
        if not files:
            print(f"（还没有日报，目录 {d}）")
            return 0
        for f in files:
            print(f"{f.stem}  {f}")
        return 0
    # show：给日期用那天的，给 latest/空 用最新的
    want = args.date or "latest"
    if want == "latest":
        files = sorted(d.glob("*.md")) if d.exists() else []
        if not files:
            print(f"（还没有日报，目录 {d}）", file=sys.stderr)
            return 1
        f = files[-1]
    else:
        f = d / f"{want}.md"
    if not f.exists():
        print(f"没有找到日报：{f}", file=sys.stderr)
        return 1
    print(f.read_text(encoding="utf-8"))
    return 0


def cmd_snapshot(cfg: AppConfig, args) -> int:
    snap_dir = snapshot_dir_of(args)
    if args.snap_cmd == "create":
        d = create_snapshot(memory_path=memory_path_of(cfg, args),
                            persona_path=persona_path_of(cfg, args),
                            snap_dir=snap_dir, label=args.label or "")
        print(f"快照已创建：{d}")
        return 0
    if args.snap_cmd == "list":
        rows = list_snapshots(snap_dir)
        if not rows:
            print(f"（还没有快照，目录 {snap_dir}）")
            return 0
        print(f"{'名字':<28} {'时间':<19} {'标签':<12}内容")
        for r in rows:
            print(f"{r['name']:<28} {fmt_ts(r['created_at'] or None):<19} "
                  f"{r['label'] or '-':<12}{','.join(r['files']) or '-'}")
        return 0
    if args.snap_cmd == "show":
        d = Path(snap_dir) / args.name
        mf = d / "manifest.json"
        if not mf.exists():
            print(f"没有找到快照：{args.name}", file=sys.stderr)
            return 1
        print(mf.read_text(encoding="utf-8"))
        return 0
    # restore
    if not args.name:
        print("restore 需要给出快照名字：persona_admin.py snapshot restore <名字> --yes",
              file=sys.stderr)
        return 1
    if not args.yes:
        print(f"将用快照 {args.name} 覆盖现场：")
        print(f"  记忆库   {memory_path_of(cfg, args)}")
        print(f"  人格文件 {persona_path_of(cfg, args)}")
        print("这会丢弃这些文件当前的内容（不可逆）。确认后加上 --yes 重跑。")
        return 2
    restored = restore_snapshot(args.name, snap_dir=snap_dir,
                                memory_path=memory_path_of(cfg, args),
                                persona_path=persona_path_of(cfg, args), only=args.only)
    print(f"已从快照 {args.name} 恢复：{', '.join(restored) or '（无可恢复文件）'}")
    return 0


def cmd_why(cfg: AppConfig, args) -> int:
    """第一问的一页答案：最近的记忆变动（audit）+ 最新日报的关键段。"""
    with open_memory(cfg, args) as m:
        rows = m.audit_log(limit=args.limit)
        rel = m.relational(persona_id=_rel_pid(args))
    pid_label = _rel_pid(args) or "default"
    print("=" * 60)
    print(f"它为什么变成现在这样（近 %d 条记忆变动 · 人格 {pid_label}）" % args.limit)
    print("=" * 60)
    print(f"\n当前自我叙事：{rel['self_narrative'] or '（尚未生成）'}")
    print(f"当前亲密度/信任：{rel['intimacy']:.2f} / {rel['trust']:.2f}\n")
    print(f"{'时间':<19} {'动作':<8} {'原因':<24}发起者")
    for r in rows:
        print(f"{fmt_ts(r['ts']):<19} {r['action']:<8} {r['reason']:<24}{r['actor']}")
    d = report_dir_of(cfg, args)
    files = sorted(d.glob("*.md")) if d.exists() else []
    if files:
        print(f"\n最新日报：{files[-1]}")
        print("（persona_admin.py report show 看全文）")
    else:
        print("\n（还没有日报；先跑 python -m services.reflect.main --once）")
    return 0


# ---------------------------------------------------------------- 入口
def _common_flags(p: argparse.ArgumentParser) -> None:
    """全局选项挂到主解析器上（因此要写在子命令**之前**）；
    默认值用 SUPPRESS，未显式给出时由各处的 ``getattr(..., default)`` 兜底。"""
    p.add_argument("--config", default=argparse.SUPPRESS, help="配置文件")
    p.add_argument("--memory", default=argparse.SUPPRESS, help="覆盖记忆库路径")
    p.add_argument("--persona", default=argparse.SUPPRESS, help="覆盖人格文件路径")
    p.add_argument("--snapshot-dir", dest="snapshot_dir", default=argparse.SUPPRESS,
                   help="快照目录（默认 data/snapshots）")
    p.add_argument("--report-dir", dest="report_dir", default=argparse.SUPPRESS,
                   help="日报目录（默认取配置 reflect.report_dir）")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="persona_admin.py",
        description="人格管理 CLI（P6）：查 / 删 / 回滚 / 日报",
        epilog=__doc__.split("命令一览::")[-1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _common_flags(p)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("stats", help="记忆与关系状态概览")
    s.add_argument("--json", action="store_true")
    s.add_argument("--persona", default=None,
                   help="看哪个人格的关系记忆（多人格叙事分档；缺省=default）")
    s.set_defaults(fn=cmd_stats)

    s = sub.add_parser("memory", help="查看 / 删除记忆")
    ms = s.add_subparsers(dest="mem_cmd", required=True)
    ml = ms.add_parser("list", help="列出记忆（--since 7d 回答'它记住了什么'）")
    ml.add_argument("--since", default=None, help="时间窗，如 7d / 12h / 30m")
    ml.add_argument("--kind", choices=("all", "episodic", "semantic"), default="all")
    ml.add_argument("--profile", choices=("private", "public"), default=None)
    ml.add_argument("--limit", type=int, default=50)
    ml.add_argument("--all", action="store_true", help="包含已归档")
    ml.add_argument("--json", action="store_true")
    ml.set_defaults(fn=cmd_memory_list)
    mh = ms.add_parser("show", help="看一条记忆的完整内容")
    mh.add_argument("kind", choices=("episodic", "semantic"))
    mh.add_argument("id", type=int)
    mh.add_argument("--json", action="store_true")
    mh.set_defaults(fn=cmd_memory_show)
    md = ms.add_parser("delete", help="删除一条记忆（需 --yes）")
    md.add_argument("kind", choices=("episodic", "semantic"))
    md.add_argument("id", type=int)
    md.add_argument("--yes", action="store_true")
    md.set_defaults(fn=cmd_memory_delete)

    s = sub.add_parser("audit", help="审计日志：谁、何时、动了什么")
    s.add_argument("--since", default=None, help="时间窗，如 3d")
    s.add_argument("--limit", type=int, default=50)
    s.add_argument("--action", choices=("write", "update", "delete", "reject"), default=None)
    s.add_argument("--actor", default=None, help="dialogue / reflect_loop / policy / user / filter")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_audit)

    s = sub.add_parser("relational", help="它现在对你的态度（亲密度/信任/自我叙事）")
    s.add_argument("--json", action="store_true")
    s.add_argument("--persona", default=None,
                   help="看哪个人格的关系记忆（多人格叙事分档；缺省=default）")
    s.set_defaults(fn=cmd_relational)

    s = sub.add_parser("report", help="反思日报")
    rs = s.add_subparsers(dest="report_cmd", required=True)
    rs.add_parser("list", help="列出所有日报").set_defaults(fn=cmd_report)
    rsh = rs.add_parser("show", help="看某天日报（不给日期则看最新）")
    rsh.add_argument("date", nargs="?", default=None, help="如 2026-10-20")
    rsh.set_defaults(fn=cmd_report)
    s.set_defaults(report_cmd="list")

    s = sub.add_parser("snapshot", help="快照：create / list / show / restore")
    ss = s.add_subparsers(dest="snap_cmd", required=True)
    sc = ss.add_parser("create", help="存一份 persona + memory 快照")
    sc.add_argument("--label", default=None)
    sc.set_defaults(fn=cmd_snapshot)
    ss.add_parser("list", help="列出快照").set_defaults(fn=cmd_snapshot)
    ssh = ss.add_parser("show", help="看某个快照的清单")
    ssh.add_argument("name")
    ssh.set_defaults(fn=cmd_snapshot)
    sr = ss.add_parser("restore", help="用快照回滚现场（需 --yes）")
    sr.add_argument("name")
    sr.add_argument("--only", choices=("all", "memory", "persona"), default="all")
    sr.add_argument("--yes", action="store_true")
    sr.set_defaults(fn=cmd_snapshot)

    s = sub.add_parser("why", help="一页讲清'它为什么变成现在这样'")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--persona", default=None,
                   help="看哪个人格的关系记忆（多人格叙事分档；缺省=default）")
    s.set_defaults(fn=cmd_why)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(getattr(args, "config", "configs/default.yaml"))
    args.json = getattr(args, "json", False)
    return args.fn(cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
