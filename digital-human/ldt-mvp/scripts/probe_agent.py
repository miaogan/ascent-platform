"""Agent 探针：量一个"OpenAI 兼容 + 流式"的 agent 接口到底有多快。

为什么必须先量
--------------
流式输出只解决"整段等完"，不解决"第一个字什么时候来"。语音链路里
用户说完话到听见第一个音，超过 1.2s 就开始显得卡；而 agent 往往要
先判断"要不要检索" → 检索 → 再送 LLM，这段前置开销全部体现为静默。

所以接之前先拿到三个数：
    TTFT（首包时间）  决定要不要做"思考中"的视觉/语音反馈
    句间间隔          判断流式是真流还是假流（攒够一批才吐）
    整段耗时          决定超时阈值设多少

用法
----
    # 打你自己的 agent（OpenAI 兼容）
    python scripts/probe_agent.py --base-url http://127.0.0.1:8000/v1 --model agent

    # 没落地前先用 mock 验证工具本身
    python scripts/mock_agent_server.py &          # 另开一个终端
    python scripts/probe_agent.py --base-url http://127.0.0.1:8971/v1 --model mock

输出：终端表格 + out/agent_probe.json（含每次请求的逐 token 时间戳）

判据（语音场景）
---------------
| TTFT P95 | 结论 |
|---|---|
| < 800ms      | 直接流式播，不需要任何等待反馈 |
| 800ms–2s     | 需要"思考中"视觉反馈（或一句垫话） |
| > 2s         | 必须做任务式交互：先应答"我去查"，结果回来主动播报 |
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 语音场景下最有代表性的一组问题：短问答 / 需检索 / 需工具 / 开放闲聊
DEFAULT_QUESTIONS = [
    "你好，在吗",
    "今天天气怎么样",
    "帮我查一下这个项目的架构文档里同步是怎么做的",
    "讲讲你自己",
    "1 加 1 等于几",
]


def probe_one(client, model: str, question: str, max_tokens: int,
              temperature: float) -> dict:
    """发一次流式请求，记录每个 chunk 的到达时刻。"""
    t0 = time.perf_counter()
    marks: list[dict] = []
    text_parts: list[str] = []
    first_token_s = None
    last_content_s = None
    first_chunk_chars = 0
    tail_block_s = None
    err = None
    done_s = None

    try:
        stream = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "你是一个简洁的语音助手。"},
                {"role": "user", "content": question},
            ],
            stream=True,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        for chunk in stream:
            now = time.perf_counter() - t0
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            # 有些实现会把思考过程放在 reasoning_content 里，单独记一笔
            reasoning = getattr(delta, "reasoning_content", None)
            content = delta.content or ""
            if reasoning:
                marks.append({"t": round(now, 4), "kind": "reasoning", "len": len(reasoning)})
            if content:
                if first_token_s is None:
                    first_token_s = now
                    first_chunk_chars = len(content)
                last_content_s = now
                text_parts.append(content)
                marks.append({"t": round(now, 4), "kind": "content", "len": len(content)})
            # 有些框架用 finish_reason 之外的字段传工具调用
            if getattr(delta, "tool_calls", None):
                marks.append({"t": round(now, 4), "kind": "tool_call", "len": 0})
        done_s = time.perf_counter() - t0
    except Exception as e:      # noqa: BLE001
        err = f"{type(e).__name__}: {e}"

    total_s = time.perf_counter() - t0
    # 最后一个正文 chunk 之后到流结束之间的空档：agent 收尾阻塞的信号
    if last_content_s is not None and done_s is not None:
        tail_block_s = round(max(0.0, done_s - last_content_s), 4)
    content_marks = [m for m in marks if m["kind"] == "content"]
    gaps = [round(b["t"] - a["t"], 4) for a, b in zip(content_marks, content_marks[1:])]

    return {
        "question": question,
        "ttft_s": None if first_token_s is None else round(first_token_s, 4),
        "total_s": round(total_s, 4),
        "n_chunks": len(content_marks),
        "n_chars": len("".join(text_parts)),
        "first_chunk_chars": first_chunk_chars,
        "max_gap_s": max(gaps) if gaps else None,
        "gaps_s": gaps,
        "tail_block_s": tail_block_s,
        "text": "".join(text_parts),
        "marks": marks,
        "error": err,
    }


def summarize(runs: list[dict]) -> dict:
    ok = [r for r in runs if r["error"] is None and r["ttft_s"] is not None]
    failed = [r for r in runs if r["error"] is not None]

    def pct(vals, p):
        if not vals:
            return None
        s = sorted(vals)
        k = min(len(s) - 1, max(0, int(round((p / 100) * (len(s) - 1)))))
        return s[k]

    ttft = [r["ttft_s"] for r in ok]
    total = [r["total_s"] for r in ok]
    gaps = [g for r in ok for g in (r["gaps_s"] or [])]
    return {
        "n": len(runs),
        "n_ok": len(ok),
        "n_failed": len(failed),
        "ttft_p50": pct(ttft, 50),
        "ttft_p95": pct(ttft, 95),
        "ttft_max": max(ttft) if ttft else None,
        "total_p50": pct(total, 50),
        "total_max": max(total) if total else None,
        "gap_p50": round(statistics.median(gaps), 4) if gaps else None,
        "gap_max": max(gaps) if gaps else None,
        "gap_std": round(statistics.pstdev(gaps), 4) if len(gaps) > 1 else None,
        "chars_per_s": round(
            statistics.mean([r["n_chars"] / r["total_s"] for r in ok if r["total_s"] > 0]), 1
        ) if ok else None,
        "tail_block_s": max((r["tail_block_s"] or 0) for r in ok) if ok else None,
    }


def detect_fake_stream(runs: list[dict]) -> list[str]:
    """识别"假流式"：后端其实攒够一批才吐，看着是流式其实首包就带了半篇文章。

    三个信号：
      1. 首包字符数特别大（>10 字）——真流式首包通常只有 1–2 个 token
      2. 句间间隔几乎为零但不均匀——攒批后一次性 flush
      3. 尾部阻塞：最后一个 chunk 之后到连接关闭之间有空档
    """
    problems: list[str] = []
    ok = [r for r in runs if r["error"] is None and r["n_chunks"] > 0]
    if not ok:
        return problems

    big_first = [r for r in ok if r["first_chunk_chars"] > 10]
    if len(big_first) > len(ok) * 0.5:
        problems.append(
            f"**疑似假流式**：{len(big_first)}/{len(ok)} 次请求的首包就带了 "
            f"{big_first[0]['first_chunk_chars']}+ 个字。真流式首包应只有 1–2 个 token；"
            f"检查 agent 是否在 return 前就 await 了完整结果"
        )

    gaps = [g for r in ok for g in (r["gaps_s"] or [])]
    if len(gaps) > 10:
        std = statistics.pstdev(gaps)
        med = statistics.median(gaps)
        # 真流式间隔应该稳定；攒批则是一串极小值 + 偶发大跳
        near_zero = sum(1 for g in gaps if g < 0.002) / len(gaps)
        if near_zero > 0.4 and std > med * 3:
            problems.append(
                f"**间隔分布异常**：{near_zero:.0%} 的间隔接近 0，但标准差 {std * 1000:.0f}ms "
                f"远大于中位数 {med * 1000:.0f}ms——典型的\"攒一批、突然 flush\""
            )
    return problems


def verdict(s: dict, fake_problems: list[str]) -> tuple[str, list[str]]:
    """按语音场景给出结论与建议。"""
    notes: list[str] = []
    if s["n_ok"] == 0:
        return "❌ 全部失败", ["检查 base_url / api_key / model 名；先跑 mock server 确认脚本本身可用"]

    ttft = (s["ttft_p95"] or 9) * 1000
    if ttft < 800:
        v = "✅ 可直接流式播"
        notes.append(f"首包 P95 {ttft:.0f}ms，用户几乎感觉不到等待，不需要任何垫话")
    elif ttft < 2000:
        v = "⚠️ 需要等待反馈"
        notes.append(f"首包 P95 {ttft:.0f}ms：用户会感到明显停顿")
        notes.append("建议：收到请求立刻进入\"思考中\"状态（视觉上眼神或头部微微动作，或一句垫话）")
    else:
        v = "❌ 必须做任务式交互"
        notes.append(f"首包 P95 {ttft:.0f}ms：超出语音对话可接受范围")
        notes.append("建议：先应答\"我去查一下\"→ 立刻结束本轮 → 结果回来主动播报")
        notes.append("或者：对常见问题走本地小模型快路径，agent 只兜底慢路径")

    if s["n_failed"]:
        notes.append(f"{s['n_failed']}/{s['n']} 次请求失败，先解决稳定性再看延迟")

    notes.extend(fake_problems)

    # 中文 TTS 一般 4–6 字/秒；吐字速率低于 3 字/秒会让 TTS 饿死
    cps = s["chars_per_s"]
    if cps is not None and cps < 3.0:
        notes.append(f"吐字速率仅 {cps} 字/秒（中文正常 4–6 字/秒），TTS 会在句中卡顿等字")

    if s["tail_block_s"] and s["tail_block_s"] > 0.3:
        notes.append(f"尾部有 {s['tail_block_s'] * 1000:.0f}ms 空档：最后一个字到连接关闭之间卡住了，"
                     f"可能是 agent 在收尾（写数据库/记日志），建议异步化")
    return v, notes


def main() -> int:
    ap = argparse.ArgumentParser(description="OpenAI 兼容 agent 接口探针")
    ap.add_argument("--base-url", default="http://127.0.0.1:8971/v1")
    ap.add_argument("--model", default="mock")
    ap.add_argument("--api-key", default="")
    ap.add_argument("--repeat", type=int, default=3, help="每个问题重复次数（测抖动）")
    ap.add_argument("--max-tokens", type=int, default=200)
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--questions", default="", help="自定义问题，用 | 分隔")
    ap.add_argument("--out", default="out/agent_probe.json")
    args = ap.parse_args()

    try:
        import openai
    except ImportError:
        print("需要 openai 客户端：pip install openai")
        return 2

    questions = args.questions.split("|") if args.questions else DEFAULT_QUESTIONS
    client = openai.OpenAI(base_url=args.base_url, api_key=args.api_key or "none")

    print(f"\n=== Agent 探针 ===\n目标: {args.base_url}  model={args.model}")
    print(f"每个问题重复 {args.repeat} 次，共 {len(questions) * args.repeat} 次请求\n")
    print("| 问题 | TTFT | 整段 | chunk 数 | 最大间隔 |")
    print("|---|---|---|---|---|")

    runs: list[dict] = []
    for q in questions:
        for _ in range(args.repeat):
            r = probe_one(client, args.model, q, args.max_tokens, args.temperature)
            runs.append(r)
            if r["error"]:
                print(f"| {q[:24]} | ❌ | — | — | {r['error'][:40]} |")
            else:
                ttft = f"{r['ttft_s'] * 1000:.0f}ms" if r["ttft_s"] is not None else "—"
                mg = f"{r['max_gap_s'] * 1000:.0f}ms" if r["max_gap_s"] is not None else "—"
                print(f"| {q[:24]} | {ttft} | {r['total_s']:.2f}s | {r['n_chunks']} | {mg} |")

    s = summarize(runs)
    fake_problems = detect_fake_stream(runs)
    v, notes = verdict(s, fake_problems)

    print("\n### 汇总\n")
    print("| 指标 | 数值 |")
    print("|---|---|")
    print(f"| 成功 / 总数 | {s['n_ok']} / {s['n']} |")
    print(f"| TTFT P50 / P95 / Max | "
          f"{_fmt(s['ttft_p50'])} / {_fmt(s['ttft_p95'])} / {_fmt(s['ttft_max'])} |")
    print(f"| 整段 P50 / Max | {_fmt(s['total_p50'])} / {_fmt(s['total_max'])} |")
    print(f"| 句间间隔 P50 / Max | {_fmt(s['gap_p50'])} / {_fmt(s['gap_max'])} |")
    print(f"| 吐字速率 | {s['chars_per_s']} 字/秒 |")
    print(f"| 尾部空档 | {_fmt(s['tail_block_s'])} |")
    print(f"\n### 结论：{v}\n")
    for n in notes:
        print(f"- {n}")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": s, "verdict": v, "notes": notes, "runs": runs},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n逐次明细 → {out}")
    return 0 if (s["n_failed"] == 0 and (s["ttft_p95"] or 9) < 2.0) else 1


def _fmt(v) -> str:
    return "—" if v is None else f"{v * 1000:.0f}ms"


if __name__ == "__main__":
    sys.exit(main())
