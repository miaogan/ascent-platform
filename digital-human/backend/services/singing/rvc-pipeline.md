# RVC 唱歌/翻唱流水线

把"一首歌 → 目标音色翻唱成品"的全流程封装成可复用模块 + 一键 CLI。

## 组成

| 文件 | 职责 |
|---|---|
| `services/singing/rvc_pipeline.py` | 纯函数流水线：人声分离(子进程)、噪声门、mid/side 净化、响度对齐、低通、混音 |
| `services/singing/svc_rvc_sing.py` | RVC 唱歌引擎（`svc_rvc_sing` 槽位）。两层：`RVCInferCore`（进程内 torch 内核，ml venv 用）/ `RVCSingEngine`（主进程子进程编排器） |
| `services/singing/rvc_worker.py`   | 子进程 worker：ml venv 下跑一次完整转换，stdout 打 `RVC_WORKER_OK` 标记 |
| `services/singing/rvc_cover.py`    | 端到端 CLI：编排 分离→转换→后处理→混音，一键出成品 |

## 五步流水线

```
歌曲 → [1 karaoke人声分离] → 干声 + 伴奏
     → [2 RVC vc_single 转换] → 目标音色人声
     → [3 低通柔化 + 噪声门]   → 去电音 / 压静音段电流声
     → [4 mid/side 净化伴奏]   → mid×0.18 压残留原唱
     → [5 响度对齐 + 混音]     → 立体声成品
```

## 环境（2026-11-21 起统一为 `.venv-ml`）

- **分离**：SoulX karaoke 模型，走**子进程**（不污染主进程）。
- **RVC 推理 + 后处理**：统一 ML 环境 `.venv-ml`。CLI 翻唱用它进程内跑；
  API 主进程（py313，无 torch）走 `RVCSingEngine` 子进程编排。
- **一键安装**：`scripts\setup_ml_env.bat`；**自检**：`scripts\check_ml_env.py`。
- conda 已卸载，旧文档里的 `soulxsinger` / `rvc` / `.venv-singing` 三个环境不要再照抄。
- 官方版本要求（SoulX torch 2.2.0 / RVC 2.7.1+cu128）在实测中**不是硬约束**：
  两者在 torch 2.6.0+cu124 下 import 与推理都正常，共用一套省去两个 2GB+ 环境。

> **2026-12-10 实测校正**：本机**没有 `.venv-ml`**，而 conda 的 `soulxsinger`
> （py3.10 / torch 2.2.0+cu121）与 `rvc`（py3.12 / torch 2.7.1+cu128）两个环境
> **都还在且可用**——与上面「conda 已卸载」不符。当前复现实测必须用
> `LDT_ML_PYTHON` 分别指向这两个解释器（`libs/pyenv.py` 已移除 conda 自动回退）。
> 换机器前先跑 `scripts/check_singing_env.py` 确认环境，别照这段文字假定。
> 两个引擎的实测对比见
> [`docs/evidence/backend-runtime/singing-engine-bench.md`](../../../docs/evidence/backend-runtime/singing-engine-bench.md)。

## 用法

```bash
PY=.venv-ml/Scripts/python.exe

# ① 一键：任意原曲 → 成品（含人声分离）
$PY -m services.singing.rvc_cover \
    --song  data/raw/singing/teeth.mp3 \
    --model <RVC根>/assets/weights/<voice-model>.pth \
    --out   out/rvc/cover.wav

# ② 已有干声时跳过分离
$PY -m services.singing.rvc_cover --no-separate \
    --dry vocal.wav --accomp accomp.wav \
    --model <...>/<voice-model>.pth --out out/cover.wav --save-vocal

# 常用调参
#   --pitch -2        半音变调（默认0保原调，训练模型自己够高音）
#   --protect 0.5     多保留清辅音/气声，减轻电子味（0~0.5）
#   --index-rate 0.75 索引检索占比（音色更像 vs 音准更稳的权衡）
#   --no-mix          只出纯人声不混伴奏
```

## 引擎调用（代码内）

```python
from services.singing.engine import build_singing_engine
from libs.singing_packets import MelodySegment

class Cfg:
    engine   = "svc_rvc_sing"
    rvc_root = r".../Retrieval-based-Voice-Conversion-WebUI"
    rvc_model = r"assets/weights/<voice-model>.pth"   # 相对 rvc_root
    rvc_index = ""                             # 空=按模型名自动匹配 added 索引
    speaker_id = 0

eng = build_singing_engine(Cfg(), log)          # describe_engine() 应 produces_audio=True
seg = MelodySegment(start_s=0, end_s=30)
ctx = {"source_dry_path": "vocal.wav", "pitch": 0, "f0_method": "rmvpe",
       "index_rate": 0.75, "protect": 0.33}
for chunk in eng.stream(seg, "", ctx):          # float32 mono，40ms/块
    ...
```

## 关键坑（已踩过）

1. **前奏/间奏电流声**：RVC 对静音段也检索索引+硬凑 F0 → 电子嗡鸣。用原干声包络当**噪声门**（`noise_gate`，env>0.01 + 200ms 淡入淡出）压掉。
2. **`vc_single` 返回 int16**：pipeline 末段 `(x*32768).astype(int16)`，引擎已 `/32768` 归一化回 float32。
3. **环境变量**：`weight_root`（模型目录）、`rmvpe_root`（rmvpe.pt 目录）须在 load 前设好；i18n/configs 用相对路径，工作目录须 `chdir(rvc_root)`。
4. **音域物理限制**：低音音色（剑魔70Hz）唱高音歌（319Hz+），零样本 SVC 会发虚跑调；**训练模型**学了各音高样本能"使劲喊高"。音准优先用训练模型 + pitch=0，别用 pitch_shift 硬拉（音色变形）。
5. **torch 依赖**：官方声明 RVC 需 2.7.1+cu128、SoulX 需 2.2.0，实测共用
   torch 2.6.0+cu124 即可（三条链路真跑通过）。**分离仍走子进程**，但用同一个
   `.venv-ml` 解释器——分离模型会 chdir + 改 sys.path，隔离进程避免污染。
6. **输出目录**：`--no-mix` 分支原来不 mkdir，输出目录不存在时推理跑完几十秒才在
   `sf.write` 报 `LibsndfileError`。已修（与混音分支一致）。
