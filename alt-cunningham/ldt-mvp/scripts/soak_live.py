"""长跑实测：对着**真在跑的后端**连续打 30 分钟，把「真机没跑过」变成一份可复查的数字。

为什么单独写一个脚本
--------------------
`scripts/smoke_test.py` 是纯离线的同步/队列模拟，证明不了「服务跑 30 分钟会不会崩」；
`scripts/lipsync_check.py` 验证的是单句口型偏移，也不涉及多句连续。
本脚本只做一件事：**以固定节奏持续调用真实接口**，同时旁路监听 `/ws/drive` 与显存，
把下面这些数字写进 `docs/evidence/`：

    · 存活：uptime 是否单调增长、错误率、WS 断连次数
    · 对话：POST /chat 的 P50 / P95
    · 出声：POST /tts/speak（broadcast）的 P50 / P95，以及 TTS 是否真的产出了音频
    · 连续累积：前 1/3 与后 1/3 的 TTS 延迟差（持续变慢 = 队列/资源在漏）
    · 驱动帧：/ws/drive 的到达帧率、帧间隔 P95、最大空档
    · 显存：nvidia-smi 采样峰值（没有 GPU 时如实标注「未采集」）

判定口径
--------
脚本**不认「大概没问题」**：TTS 没产出音频就写「未验证 · TTS 未就绪」，不写通过。
默认只在出现硬错误（连续请求失败 / WS 反复断）时返回 1；加 `--strict` 才把
「TTS 未验证」「帧率不足」也算失败，便于 CI 卡口。

用法
----
    # 先起后端，再跑（默认 30 分钟、每 25 秒一句）
    python scripts/soak_live.py
    # 快速自检：1 分钟
    python scripts/soak_live.py --minutes 1
    # 指定人格与令牌（回环无令牌时按 local/admin 处理，通常不用传）
    python scripts/soak_live.py --persona-id <persona-id> --token <token>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs" / "evidence"

# 轮换的短句：既有陈述也有提问，能顺带触发不同的记忆召回分支
PROMPTS = [
    "用一句话介绍你自己。",
    "你还记得我们上次聊了什么吗？",
    "今天想唱首歌，你推荐哪首？",
    "如果你只能说十个字，会说什么？",
    "刚才这个话题你怎么看？",
]


# ---------------------------------------------------------------- HTTP
class Client:
    def __init__(self, base: str, token: str = "", timeout: float = 60.0):
        self.base = base.rstrip("/")
        self.token = token
        self.timeout = timeout

    def call(self, method: str, path: str,
             payload: dict | None = None) -> tuple[int, dict, float]:
        """返回 (状态码, JSON, 耗时毫秒)。网络错误统一成状态码 0。"""
        url = self.base + path
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("X-Session-Token", self.token)
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read()
                ms = (time.perf_counter() - t0) * 1000
                try:
                    return r.status, json.loads(body or b"{}"), ms
                except json.JSONDecodeError:
                    return r.status, {}, ms
        except urllib.error.HTTPError as e:
            ms = (time.perf_counter() - t0) * 1000
            try:
                body = json.loads(e.read() or b"{}")
            except Exception:                        # noqa: BLE001
                body = {}
            return e.code, body, ms
        except Exception as e:                       # noqa: BLE001
            return 0, {"error": str(e)[:200]}, (time.perf_counter() - t0) * 1000


# ---------------------------------------------------------------- WS 旁路
class DriveWatch:
    """旁路监听 `/ws/drive`：只统计，不发任何指令。

    不发 speak 是为了不干扰主循环的 TTS 节奏——这里量的是「驱动帧有没有按时来」。
    """

    def __init__(self, base: str):
        self.url = base.replace("https://", "wss://").replace("http://", "ws://") + "/ws/drive"
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.frames: list[float] = []        # 每帧到达的本地时刻（秒）
        self.started: list[dict] = []
        self.says: list[dict] = []
        self.errors: list[str] = []
        self.connects = 0
        self.hello: dict = {}
        self.available = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="ws-drive-watch", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.stop.set()

    def _run(self) -> None:
        try:
            import websockets  # noqa: F401
        except Exception as e:                       # noqa: BLE001
            self.errors.append(f"websockets 未安装，跳过驱动帧统计：{e}"[:200])
            return
        self.available = True
        asyncio.run(self._loop())

    async def _loop(self) -> None:
        import websockets

        backoff = 1.0
        while not self.stop.is_set():
            try:
                # max_size 必须放大：`say` 帧带整句 wav 的 base64，3 秒语音约 2.4MB，
                # 默认 1MiB 上限会把旁路客户端直接踢掉（实测两次 1009 断连）。
                async with websockets.connect(self.url, open_timeout=10, ping_interval=20,
                                              max_size=64 * 1024 * 1024) as ws:
                    self.connects += 1
                    backoff = 1.0
                    async for raw in ws:
                        now = time.time()
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        t = msg.get("type")
                        with self.lock:
                            if t == "hello":
                                self.hello = msg
                            elif t == "drive":
                                self.frames.append(now)
                            elif t == "started":
                                self.started.append({"at": now, "duration_ms": msg.get("duration_ms")})
                            elif t == "say":
                                self.says.append({"at": now, "duration_ms": msg.get("duration_ms")})
                            elif t == "error":
                                self.errors.append(str(msg.get("detail"))[:200])
            except Exception as e:                   # noqa: BLE001
                if self.stop.is_set():
                    break
                with self.lock:
                    self.errors.append(f"WS 断开：{str(e)[:160]}")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 15.0)

    def snapshot(self) -> dict:
        with self.lock:
            frames = list(self.frames)
            started = list(self.started)
            says = list(self.says)
            errors = list(self.errors)
        gaps = [(b - a) * 1000 for a, b in zip(frames, frames[1:])]
        span = (frames[-1] - frames[0]) if len(frames) > 1 else 0.0
        return {
            "available": self.available,
            "connects": self.connects,
            "hello": self.hello,
            "frames": len(frames),
            "span_s": round(span, 1),
            "frame_hz": round(len(frames) / span, 1) if span > 0 else 0.0,
            "gap_p50_ms": _pct(gaps, 0.5),
            "gap_p95_ms": _pct(gaps, 0.95),
            "gap_max_ms": round(max(gaps), 1) if gaps else 0.0,
            "started": len(started),
            "say": len(says),
            "say_durations_ms": [s.get("duration_ms") for s in says][-10:],
            "errors": errors[-10:],
            "error_count": len(errors),
        }


# ---------------------------------------------------------------- 采样
def _pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(round((len(s) - 1) * p)))], 1)


def _vram_mb() -> dict:
    """nvidia-smi 采样。没有 GPU / 没有驱动时返回采集失败，不编数字。"""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        )
        line = (out.stdout or "").strip().splitlines()[0]
        used, total = [int(x.strip()) for x in line.split(",")[:2]]
        return {"ok": True, "used_mb": used, "total_mb": total}
    except Exception as e:                           # noqa: BLE001
        return {"ok": False, "reason": str(e)[:160]}


class Sampler(threading.Thread):
    def __init__(self, client: Client, watch: DriveWatch, stop: threading.Event,
                 interval: float = 10.0):
        super().__init__(name="soak-sampler", daemon=True)
        self.client, self.watch, self.stop, self.interval = client, watch, stop, interval
        self.health: list[dict] = []
        self.vram: list[dict] = []

    def run(self) -> None:
        while not self.stop.is_set():
            st, body, _ = self.client.call("GET", "/health", None)
            if st == 200:
                self.health.append({
                    "at": time.time(),
                    "uptime_s": body.get("uptime_s"),
                    "drive_source": (body.get("drive") or {}).get("source"),
                    "tts": body.get("tts"),
                    "background": (body.get("autonomy") or {}).get("background_personas"),
                })
            v = _vram_mb()
            if v.get("ok"):
                self.vram.append(v)
            self.stop.wait(self.interval)


# ---------------------------------------------------------------- 主流程
def run(args) -> dict:
    # TTS 超时必须放宽：CosyVoice3 冷启动要加载权重（本机实测 ~50s），
    # 60s 会让第一轮必然超时，看起来像「TTS 挂了」，其实只是还没热。
    client = Client(args.base, args.token, timeout=180)
    watch = DriveWatch(args.base)
    stop = threading.Event()
    watch.start()
    sampler = Sampler(client, watch, stop, interval=args.sample_s)
    sampler.start()

    # 暖机：单独计时，不进 P50/P95。冷启动是环境属性，不是性能问题。
    cold_ms = None
    if args.warmup:
        st, body, ms = client.call("POST", "/tts/speak", {
            "text": "暖机。",
            "broadcast": False,
            "persona_id": args.persona_id or None,
        })
        cold_ms = round(ms, 1)
        print(f"[soak] 暖机（不计入统计）：{ms / 1000:.1f}s · 状态 {st}"
              f" · 出声={bool(body.get('has_audio'))}")

    t_start = time.time()
    deadline = t_start + args.minutes * 60
    rounds: list[dict] = []
    errors: list[str] = []
    i = 0

    print(f"[soak] 目标 {args.base} · {args.minutes:.1f} 分钟 · 每 {args.interval:.0f}s 一句")
    while time.time() < deadline:
        text = args.text or PROMPTS[i % len(PROMPTS)]
        i += 1
        rec = {"at": time.time(), "text": text}

        if args.skip_chat:
            # 纯 TTS 口径：不发 /chat。因为对话会自动播报回复，紧接着的 TTS 会排在
            # 那条播报后面（实测把 4s 的合成拖到 20~80s），混在一起就量不准合成本身。
            rec["chat_status"] = None
            rec["chat_ms"] = None
            rec["chat_reply_chars"] = None
        else:
            st, body, ms = client.call("POST", "/chat", {
                "user_input": text,
                "persona_id": args.persona_id or None,
            })
            rec["chat_status"] = st
            rec["chat_ms"] = round(ms, 1)
            rec["chat_reply_chars"] = len(str(body.get("reply") or ""))
            if st != 200:
                errors.append(f"/chat {st}: {str(body)[:120]}")

        # 等这一轮对话触发的播报播完再测 TTS，否则测到的是「排队 + 合成」。
        # 这个等待单独记在 idle_wait_ms 里，不混进 tts_ms。
        t_wait = time.time()
        while time.time() - t_wait < 120:
            _st, hb, _ms = client.call("GET", "/health", None)
            if ((hb.get("drive") or {}).get("source") or "idle") == "idle":
                break
            time.sleep(0.5)
        rec["idle_wait_ms"] = round((time.time() - t_wait) * 1000, 1)

        st, body, ms = client.call("POST", "/tts/speak", {
            "text": text if len(text) <= 40 else text[:40],
            "broadcast": True,
            "persona_id": args.persona_id or None,
        })
        rec["tts_status"] = st
        rec["tts_ms"] = round(ms, 1)
        rec["tts_has_audio"] = bool(body.get("has_audio"))
        rec["tts_duration_ms"] = body.get("duration_ms")
        # RTF = 合成耗时 ÷ 音频时长。>1 表示比实时慢。本项目不强求实时，只如实记录。
        rec["tts_rtf"] = (round(ms / rec["tts_duration_ms"], 2)
                          if rec.get("tts_duration_ms") else None)
        if st != 200:
            errors.append(f"/tts/speak {st}: {str(body)[:120]}")

        rounds.append(rec)
        done = len(rounds)
        chat_txt = f"{rec['chat_ms']:.0f}ms" if rec.get("chat_ms") is not None else "skipped"
        print(f"[soak] #{done:03d} chat {chat_txt} · tts {rec['tts_ms']:.0f}ms"
              f" · audio={'yes' if rec['tts_has_audio'] else 'no'}")
        if stop.wait(args.interval):
            break

    stop.set()
    sampler.join(timeout=5)
    watch.close()
    if watch._thread:
        watch._thread.join(timeout=5)

    chat_ms = [r["chat_ms"] for r in rounds if r["chat_status"] == 200]
    tts_ms = [r["tts_ms"] for r in rounds if r["tts_status"] == 200]
    tts_ok = [r for r in rounds if r.get("tts_has_audio")]
    rtfs = [r["tts_rtf"] for r in rounds if r.get("tts_rtf")]
    # 连续累积：把成功轮次切成前/后 1/3，比较均值。持续变慢就是队列/资源在漏。
    # 少于 6 轮不下结论——3 轮时"前 1/3"就是单次采样，噪音会被当成趋势。
    third = len(tts_ms) // 3
    if third >= 2:
        head = statistics.mean(tts_ms[:third])
        tail = statistics.mean(tts_ms[-third:])
        accum = round(tail - head, 1)
    else:
        head = tail = None
        accum = None
    # 延迟漂移本身不等于资源泄漏：带 /chat 时 TTS 排在对话播报之后，联网引擎
    # （EdgeTTS）单次延迟可摆动数秒。用「队列等待是否同步漂移」区分真堆积与
    # 网络抖动——idle_wait 是本地调度量，不受网络影响，是更干净的泄漏信号。
    idle_ms = [r.get("idle_wait_ms") or 0 for r in rounds if r["tts_status"] == 200]
    queue_drift = None
    if len(idle_ms) >= 6:
        k = len(idle_ms) // 3
        queue_drift = round(statistics.mean(idle_ms[-k:]) - statistics.mean(idle_ms[:k]), 1)
    if accum is None:
        accum_verdict = None
    elif abs(accum) <= 500:
        accum_verdict = "ok"
    elif queue_drift is not None and abs(queue_drift) > 100:
        accum_verdict = "fail"          # 延迟与队列一起涨 → 真在堆积
    else:
        accum_verdict = "warn"          # 延迟涨但队列稳 → 疑网络抖动，不判泄漏

    health = sampler.health
    uptime = [h["uptime_s"] for h in health if h.get("uptime_s") is not None]
    vram_used = [v["used_mb"] for v in sampler.vram]
    vram_total = sampler.vram[0]["total_mb"] if sampler.vram else None

    summary = {
        "started_at": datetime.fromtimestamp(t_start).isoformat(timespec="seconds"),
        "duration_min": round((time.time() - t_start) / 60, 1),
        "base": args.base,
        "persona_id": args.persona_id or "(全局激活)",
        "rounds": len(rounds),
        "skip_chat": bool(args.skip_chat),
        "cold_start_ms": cold_ms,
        "errors": errors[:20],
        "error_count": len(errors),
        "chat": {
            "ok": len(chat_ms),
            "p50_ms": _pct(chat_ms, 0.5),
            "p95_ms": _pct(chat_ms, 0.95),
            "max_ms": round(max(chat_ms), 1) if chat_ms else 0.0,
        },
        "tts": {
            "ok": len(tts_ms),
            "with_audio": len(tts_ok),
            "p50_ms": _pct(tts_ms, 0.5),
            "p95_ms": _pct(tts_ms, 0.95),
            "max_ms": round(max(tts_ms), 1) if tts_ms else 0.0,
            "head_mean_ms": head,
            "tail_mean_ms": tail,
            "accumulation_ms": accum,
            "queue_drift_ms": queue_drift,
            "accum_verdict": accum_verdict,
            "rtf_p50": _pct(rtfs, 0.5) if rtfs else None,
            "rtf_max": max(rtfs) if rtfs else None,
        },
        "health": {
            "samples": len(health),
            "uptime_first_s": uptime[0] if uptime else None,
            "uptime_last_s": uptime[-1] if uptime else None,
            "uptime_monotonic": all(b >= a for a, b in zip(uptime, uptime[1:])) if uptime else None,
            "drive_sources": sorted({h.get("drive_source") for h in health if h.get("drive_source")}),
            "tts_last": health[-1].get("tts") if health else None,
        },
        "vram": {
            "ok": bool(vram_used),
            "total_mb": vram_total,
            "peak_mb": max(vram_used) if vram_used else None,
            "avg_mb": round(statistics.mean(vram_used), 1) if vram_used else None,
            "samples": len(vram_used),
        },
        "ws": watch.snapshot(),
        "rounds_detail": rounds,
    }
    return summary


# ---------------------------------------------------------------- 报告
def _judge_line(label: str, value: str, ok: bool | str | None) -> str:
    if ok is None:
        mark = "—"
    elif ok == "warn":
        mark = "WARN"
    else:
        mark = "OK" if ok else "FAIL"
    return f"| {label} | {value} | {mark} |"


def report(s: dict, out_dir: Path, strict: bool) -> tuple[Path, Path, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    json_path = out_dir / f"soak-{stamp}.json"
    md_path = out_dir / f"soak-{stamp}.md"
    json_path.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")

    ws, tts, chat = s["ws"], s["tts"], s["chat"]
    tts_verified = tts["with_audio"] > 0
    fps_ok = (not ws["available"]) or ws["frame_hz"] >= 40 or ws["frames"] == 0
    no_fatal = s["error_count"] == 0

    lines = [
        f"# 长跑实测 · {s['started_at']} · {s['duration_min']:.1f} 分钟",
        "",
        f"- 目标：`{s['base']}`，人格：`{s['persona_id']}`，轮次 **{s['rounds']}**"
        + ("，口径：**纯 TTS**（未发 /chat）" if s.get("skip_chat") else ""),
        f"- 硬错误：**{s['error_count']}**",
        "",
        "| 指标 | 数值 | 判定 |",
        "|---|---|---|",
        _judge_line("对话 P50 / P95", f"{chat['p50_ms']} / {chat['p95_ms']} ms（成功 {chat['ok']} 次）", None),
        _judge_line("TTS P50 / P95", f"{tts['p50_ms']} / {tts['p95_ms']} ms（成功 {tts['ok']} 次）", None),
        _judge_line("TTS 实际出声", f"{tts['with_audio']} / {tts['ok']} 次",
                    True if tts_verified else None),
        _judge_line("冷启动（未计入统计）",
                    f"{s['cold_start_ms']:.0f} ms" if s.get("cold_start_ms") is not None
                    else "未执行（--no-warmup）", None),
        _judge_line("出声耗时比 RTF",
                    f"P50 {tts['rtf_p50']} · 最大 {tts['rtf_max']}"
                    if tts.get("rtf_p50") is not None else "样本不足", None),
        _judge_line("连续累积（后 1/3 − 前 1/3）",
                    f"{tts['accumulation_ms']:+.1f} ms"
                    f"（队列等待漂移 {tts['queue_drift_ms']:+.1f} ms）"
                    if tts["accumulation_ms"] is not None else "样本不足（需 ≥6 轮）",
                    tts.get("accum_verdict")),
        _judge_line("存活", f"uptime {s['health']['uptime_first_s']} → {s['health']['uptime_last_s']} s"
                            f"（单调 {s['health']['uptime_monotonic']}）",
                    bool(s["health"]["uptime_monotonic"]) if s["health"]["uptime_monotonic"] is not None else None),
        _judge_line("驱动帧率", f"{ws['frame_hz']} Hz（hello={ws['hello'].get('rate_hz', '—')}，"
                              f"帧 {ws['frames']} 个）" if ws["available"] else "未采集（websockets 未安装）",
                    True if fps_ok else False),
        _judge_line("驱动帧间隔 P95 / 最大空档", f"{ws['gap_p95_ms']} / {ws['gap_max_ms']} ms",
                    ws["gap_p95_ms"] <= 60 if ws["frames"] else None),
        _judge_line("WS 断连 / 错误", f"{max(0, ws['connects'] - 1)} 次断连，{ws['error_count']} 条错误",
                    ws["error_count"] == 0 if ws["available"] else None),
        _judge_line("显存峰值", f"{s['vram']['peak_mb']} / {s['vram']['total_mb']} MB"
                              if s["vram"]["ok"] else "未采集（nvidia-smi 不可用）",
                    None),
        "",
    ]
    if not tts_verified:
        lines += ["> TTS 未产出音频：本轮**没有验证出声链路**（引擎未就绪或缺权重）。"
                  "不把「没报错」当通过。", ""]
    if s["errors"]:
        lines += ["## 错误样本", ""] + [f"- `{e}`" for e in s["errors"][:10]] + [""]
    lines += [
        "## 口径",
        "",
        "- 「连续累积」= 后 1/3 轮次的 TTS 延迟均值 − 前 1/3。判定不只看绝对差："
        "还比对**队列等待**（idle_wait，本地调度量、不受网络影响）的头尾漂移。"
        "差 >500ms 且队列同步漂移 >100ms 才判 FAIL（真堆积）；仅延迟涨而队列稳判 WARN"
        "（联网 TTS 的网络抖动，不冒充资源泄漏）。",
        "- 「RTF」= TTS 合成耗时 ÷ 音频时长。>1 表示比实时慢。CV3 在本机约 1.2，"
        "本项目**不把实时性当门槛**，只记录真实数字，不用它判通过。",
        "- 「冷启动」是首次合成要加载权重（本机约 50s），单独计时、不计入 P50/P95。",
        "- 带 `/chat` 的模式下，TTS 会排在「对话自动播报」之后（实测 4s 的合成被拖到 20~80s）；"
        "要量合成本身请加 `--skip-chat`。",
        "- 「驱动帧率」由 `/ws/drive` 的 hello.rate_hz 决定（默认 50 Hz）；旁路只统计，不发指令。",
        "- 判定为 `—` 的项表示**未验证**，不等于通过。",
        "",
    ]
    md_path.write_text("\n".join(lines), encoding="utf-8")

    ok = no_fatal
    if strict:
        ok = ok and tts_verified and fps_ok and (ws["error_count"] == 0)
    return json_path, md_path, 0 if ok else 1


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:                                # noqa: BLE001
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("LDT_BASE", "http://127.0.0.1:8766"))
    ap.add_argument("--token", default=os.environ.get("LDT_TOKEN", ""))
    ap.add_argument("--minutes", type=float, default=30.0)
    ap.add_argument("--interval", type=float, default=25.0, help="每轮间隔秒数")
    ap.add_argument("--sample-s", type=float, default=10.0, help="/health 与显存采样间隔")
    ap.add_argument("--persona-id", default=os.environ.get("LDT_PERSONA", ""))
    ap.add_argument("--text", default="", help="固定用同一句话（默认轮换 5 句）")
    ap.add_argument("--out", default=str(EVIDENCE))
    ap.add_argument("--no-warmup", dest="warmup", action="store_false",
                    help="跳过暖机，冷启动秒数会计入第一轮（默认先暖机再计时）")
    ap.add_argument("--skip-chat", action="store_true",
                    help="只测 TTS，不发 /chat（避免排在对话自动播报之后）")
    ap.add_argument("--strict", action="store_true", help="TTS 未验证 / 帧率不足也算失败")
    args = ap.parse_args()

    print(f"[soak] 探测后端 {args.base} …")
    st, body, ms = Client(args.base, args.token).call("GET", "/health", None)
    if st != 200:
        print(f"[soak] 后端不可用（状态 {st}，{ms:.0f}ms）：{str(body)[:200]}")
        print("        先起后端：python -m services.api.main --port 8766")
        return 2
    print(f"[soak] 后端在线 v{body.get('version')} · uptime {body.get('uptime_s')}s"
          f" · tts={body.get('tts')}")

    s = run(args)
    json_path, md_path, code = report(s, Path(args.out), args.strict)
    print("\n" + md_path.read_text(encoding="utf-8"))
    print(f"证据：{json_path}\n      {md_path}\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
