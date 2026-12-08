#!/usr/bin/env python3
"""成本估算：云 API vs 本地推理，按你的实际用量算月账单。

为什么要有它
------------
"用云要多少钱"这个问题没有统一答案，取决于三件事：
每天跑多久、多久交互一次、回复多长。本脚本把这三件变成参数，
其余（token 构成、计费单位换算）按本项目的真实配置算，不拍脑袋。

用量模型（来自 configs/default.yaml 的真实约束）
------------------------------------------------
每轮 LLM 输入 token 的构成：
    人格 system prompt  ~500   （libs/persona.py 组装：身份/语气/价值观/边界）
    记忆摘要段          ~400   （dialogue.memory_token_budget）
    历史 6 轮 × ~80     ~480   （dialogue.history_turns=6）
    当前用户输入        ~30
    ────────────────────────
    合计               ~1410 token/轮

每轮输出：项目要求"2 句话以内"，实测 ~80 token。

**计费陷阱（本脚本已处理，手算最容易错在这里）**
* TTS 按字符收费时 **1 个汉字 = 2 个字符**（阿里云明确说明）。50 字回复 = 100 计费字符。
* ASR 按小时收费，直播时流式通道是**常开**的，按直播时长算，不是按说话时长算。

价格来源与时效
--------------
价格为 2026-10-20 查询的公开挂牌价（含阿里云百炼、火山方舟、DeepSeek 官方）。
**云厂商调价频繁**（DeepSeek 2026-08 单次上调最高 1100%），
动手前请用脚本里的 URL 复核。本脚本只做量级判断，不做报价。

用法
----
    python scripts/estimate_cost.py                     # 三档默认场景
    python scripts/estimate_cost.py --hours 4           # 每天 4 小时
    python scripts/estimate_cost.py --hours 2 --interval 20 --reply-chars 80
    python scripts/estimate_cost.py --json
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 价格表
# LLM：元 / 每百万 token
LLM = {
    "qwen-plus-character（角色扮演专用·推荐）": (0.8, 2.0, "阿里百炼"),
    "deepseek-v4-flash":                       (1.0, 2.0, "火山方舟"),
    "doubao-seed-2.1-turbo":                   (3.0, 15.0, "火山方舟"),
    "deepseek-v4-pro（低谷）":                  (4.5, 13.5, "DeepSeek 官方"),
    "doubao-seed-2.1-pro":                     (6.0, 30.0, "火山方舟"),
    "glm-5.2":                                 (8.0, 28.0, "阿里百炼"),
    "deepseek-v4-pro（高峰）":                  (9.0, 27.0, "DeepSeek 官方"),
}

# TTS：元 / 每万字符（1 汉字 = 2 字符）
TTS = {
    "本地 CosyVoice2-0.5B（推荐）":  (0.0,   "本地 · 2.4GB 显存"),
    "cosyvoice-v3.5-flash":        (0.8,   "阿里百炼"),
    "cosyvoice-v3-flash":          (1.0,   "阿里百炼"),
    "cosyvoice-v3.5-plus":         (1.5,   "阿里百炼"),
    "minimax-speech-2.8-turbo":    (2.0,   "阿里百炼 · 复刻音色另收 9.9 元"),
}

# ASR：元 / 每小时
ASR = {
    "本地 faster-whisper（推荐）": (0.0,   "本地 · large-v3-turbo 1.6GB 显存"),
    "paraformer（百炼）":          (0.288, "阿里百炼"),
    "豆包 ASR 2.0 流式":           (1.0,   "火山方舟"),
    "阿里云实时语音识别":           (3.5,   "阿里云智能语音交互"),
}

PRICE_URLS = [
    "DeepSeek: https://api-docs.deepseek.com/quick_start/pricing",
    "阿里百炼: https://help.aliyun.com/zh/model-studio/model-pricing",
    "火山方舟: https://www.volcengine.com/docs/82379/1544106",
]


@dataclass
class Usage:
    """一个使用场景。"""

    name: str
    hours_per_day: float        # 每天运行时长
    days_per_month: int = 30
    interval_s: int = 30        # 平均每多少秒一次交互
    reply_chars: int = 50       # 每次回复多少汉字
    input_tokens: int = 1410    # 每轮输入 token（构成见模块 docstring）
    output_tokens: int = 80     # 每轮输出 token

    # ---- 派生
    @property
    def hours_per_month(self) -> float:
        return self.hours_per_day * self.days_per_month

    @property
    def turns_per_month(self) -> int:
        return int(self.hours_per_day * 3600 / self.interval_s) * self.days_per_month

    @property
    def llm_in_tokens(self) -> float:
        return self.turns_per_month * self.input_tokens

    @property
    def llm_out_tokens(self) -> float:
        return self.turns_per_month * self.output_tokens

    @property
    def tts_chars(self) -> float:
        """1 汉字 = 2 计费字符。"""
        return self.turns_per_month * self.reply_chars * 2

    def summary(self) -> dict:
        return {
            "场景": self.name,
            "每月时长": "%.0f 小时" % self.hours_per_month,
            "每月轮次": "%d 轮" % self.turns_per_month,
            "LLM 输入": "%.1f M token" % (self.llm_in_tokens / 1e6),
            "LLM 输出": "%.1f M token" % (self.llm_out_tokens / 1e6),
            "TTS 字符": "%.0f 万字符" % (self.tts_chars / 1e4),
            "ASR 时长": "%.0f 小时" % self.hours_per_month,
        }


def cost_llm(u: Usage, name: str) -> float:
    pin, pout, _ = LLM[name]
    return u.llm_in_tokens / 1e6 * pin + u.llm_out_tokens / 1e6 * pout


def cost_tts(u: Usage, name: str) -> float:
    p, _ = TTS[name]
    return u.tts_chars / 1e4 * p


def cost_asr(u: Usage, name: str) -> float:
    p, _ = ASR[name]
    return u.hours_per_month * p


# ---------------------------------------------------------------- 方案
@dataclass
class Plan:
    name: str
    llm: str
    tts: str
    asr: str
    note: str = ""
    vram_gb: float = 0.0
    flags: list[str] = field(default_factory=list)


PLANS = [
    Plan("全云 · 省钱档", "qwen-plus-character（角色扮演专用·推荐）",
         "cosyvoice-v3.5-flash", "paraformer（百炼）",
         "全部走云，本地只渲染", vram_gb=1.2,
         flags=["云端 TTS 首包延迟可能毁掉口型同步（见 architecture-v2.md §R-1）"]),
    Plan("全云 · 质量档", "doubao-seed-2.1-pro",
         "cosyvoice-v3.5-plus", "豆包 ASR 2.0 流式",
         "效果最好，账单也最高", vram_gb=1.2,
         flags=["同上：云端 TTS 延迟风险", "对话内容全部出境"]),
    Plan("混合 · 推荐", "qwen-plus-character（角色扮演专用·推荐）",
         "本地 CosyVoice2-0.5B（推荐）", "本地 faster-whisper（推荐）",
         "LLM 上云（质量敏感），TTS/ASR 本地（延迟敏感 + 零成本）", vram_gb=5.8,
         flags=["TTS 本地 → 口型同步不受网络抖动影响",
                "需 8GB 显存下做好进程互斥"]),
    Plan("全本地", "本地 qwen2.5:7b（Ollama）",
         "本地 CosyVoice2-0.5B（推荐）", "本地 faster-whisper（推荐）",
         "零月费、零出境，但 7B 模型要抢显存", vram_gb=10.5,
         flags=["8GB 显存装不下：7B(4.7GB) + CosyVoice(2.4) + Whisper(1.6) + Wav2Lip(1.2) ≈ 10.5GB",
                "需换 3B 模型或升级显卡"]),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="estimate_cost", description="Digital Human 成本估算")
    ap.add_argument("--hours", type=float, default=None, help="每天运行小时数（不给则跑三档）")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--interval", type=int, default=30, help="平均多少秒一次交互")
    ap.add_argument("--reply-chars", type=int, default=50, help="每次回复多少汉字")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.hours is not None:
        scenes = [Usage("自定义 %.1fh/天" % args.hours, args.hours, args.days,
                        args.interval, args.reply_chars)]
    else:
        scenes = [
            Usage("轻度 · 偶尔玩 0.5h/天", 0.5),
            Usage("中度 · 每天聊 2h/天", 2.0),
            Usage("重度 · 每天直播 4h/天", 4.0),
        ]

    out = []
    for u in scenes:
        rows = []
        for p in PLANS:
            if p.llm.startswith("本地"):
                c_llm = 0.0
            else:
                c_llm = cost_llm(u, p.llm)
            rows.append({
                "方案": p.name, "LLM": p.llm, "TTS": p.tts, "ASR": p.asr,
                "LLM 费用": round(c_llm, 1),
                "TTS 费用": round(cost_tts(u, p.tts), 1),
                "ASR 费用": round(cost_asr(u, p.asr), 1),
                "月合计": round(c_llm + cost_tts(u, p.tts) + cost_asr(u, p.asr), 1),
                "显存": p.vram_gb, "提示": p.flags,
            })
        out.append({"usage": u.summary(), "plans": rows})

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print("\n" + "=" * 96)
    print("Digital Human 成本估算（价格采集于 2026-10-20，云厂商调价频繁，动手前请复核）")
    print("=" * 96)

    for block in out:
        u = block["usage"]
        print("\n【%s】" % u["场景"])
        print("  用量：%s ｜ %s ｜ LLM 输入 %s / 输出 %s ｜ TTS %s ｜ ASR %s"
              % (u["每月时长"], u["每月轮次"], u["LLM 输入"], u["LLM 输出"],
                 u["TTS 字符"], u["ASR 时长"]))
        print("  " + "-" * 92)
        print("  %-14s %8s %8s %8s %10s  %s" % ("方案", "LLM", "TTS", "ASR", "月合计", "显存"))
        print("  " + "-" * 92)
        for r in block["plans"]:
            print("  %-14s %8.1f %8.1f %8.1f %9.1f元  %.1f GB"
                  % (r["方案"], r["LLM 费用"], r["TTS 费用"], r["ASR 费用"],
                     r["月合计"], r["显存"]))
        print("  " + "-" * 92)
        for r in block["plans"]:
            for f in r["提示"]:
                print("  ! %s → %s" % (r["方案"], f))

    print("\n" + "=" * 96)
    print("账单结构（中度场景 · 混合方案拆解）")
    print("=" * 96)
    u = Usage("x", 2.0)
    print("  LLM 输入 %.1f M × 0.8 元  = %.1f 元" % (u.llm_in_tokens / 1e6, cost_llm(u, PLANS[2].llm)))
    print("  TTS     %.0f 万字符        = 0 元（本地）" % (u.tts_chars / 1e4))
    print("  ASR     %.0f 小时          = 0 元（本地）" % u.hours_per_month)
    print("\n  注意：输入 token 里每轮固定重发人格(500) + 记忆(400) + 6 轮历史(480)，")
    print("        占了输入侧的 98%。这是唯一值得优化的地方（见 --help 外的 README 建议）。")

    print("\n" + "=" * 96)
    print("价格复核链接")
    print("=" * 96)
    for u_ in PRICE_URLS:
        print("  " + u_)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
