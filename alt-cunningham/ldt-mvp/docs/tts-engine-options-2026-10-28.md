# TTS / 唱歌引擎选型追加：CosyVoice3、Ming-3.0、SoulX（2026-10-28）

> 2026-10-28 复核。本文是 [ming-3.0-evaluation.md](ming-3.0-evaluation.md)（10-22）
> 与 [singing-engine-survey.md](singing-engine-survey.md)（10-22）的**增量**，不推翻
> 它们的结论：Ming 仍然不进实时链路，SoulX 仍是唱歌主线。新增的是
> **CosyVoice3**（同家族升级，代码已支持，只差权重）和 **SoulX-Singer-SVC**
> （2026-03 发布，本地权重已在位）。

## 0. 一句话结论

| 链路 | 结论 |
|---|---|
| **实时说话（直播口型）** | 先做 **CosyVoice2 → CosyVoice3-0.5B** 的 A/B；Ming **不要**上直播 |
| **离线表现力（旁白/情绪/副语言）** | Ming-3.0-tts-0.5B 值得单独 A/B，独立环境、离线生成 |
| **唱歌/翻唱** | **SoulX-Singer-SVC 已经是主线**（本地已接线），RVC 只留实时变声/DUET |
| **语音对话 / ASR** | Fun-ASR（通义百聆同批开源）可补 `/asr` 缺口（本轮未验证） |

## 1. 先分清三个名字

| 名字 | 指什么 | 许可 | 和本项目的关系 |
|---|---|---|---|
| **蚂蚁百灵 Ming-3.0-tts**（inclusionAI，2026-10） | 0.5B dense / 7.9B-MoE TTS，44.1kHz，MIT | 可商用 | 候选，离线表现力 |
| **通义百聆 Fun-CosyVoice3 / Fun-ASR**（阿里，2025-12-16 开源） | CV2 同家族升级（0.5B）+ ASR 系列 | Apache-2.0 | **CV3 = 最低风险升级** |
| **SoulX-Singer / -SVC**（Soul AI Lab，2026-02 / 2026-03-16） | 零样本 SVS + 零样本 SVC | Apache-2.0 | 已在用（`singing.engine=soulx_singer`） |

## 2. 本地可核对事实（决定成本，不是传闻）

| 事实 | 证据 |
|---|---|
| CosyVoice 源码已是 2026-05-26 版，**已含 `CosyVoice3` 类**，`AutoModel` 按 `cosyvoice3.yaml` 自动分派 | `third_party/CosyVoice/cosyvoice/cli/cosyvoice.py:189,228` |
| 本地只下了 **CosyVoice2-0.5B（4.5GB）**，没有 CV3 | `ldt-mvp/models/tts/` |
| ModelScope 可达（HTTP 200），HuggingFace 超时 | 本机实测 |
| CV3 推理必需文件约 **4.9GB**（整包 8.35GB：`llm.rl.pt` 1.93 + TRT onnx 1.26 + batch tokenizer 0.92 可跳过） | ModelScope 文件 API |
| **SoulX-Singer-SVC 已接入**：`model-svc.pt`（2.66GB）在位、`cli/inference_svc.py` 子进程桥、免转录/MIDI | `services/singing/soulx_singer.py`、`configs/default.yaml` |
| 最近 `samples/` 那批是 **Edge 云扬 + RVC** 参数扫描（idx/prot/rms），属于说话链路 | 文件名与 `rvc_cover` 参数一致 |

## 3. 三方案对比

| 方案 | 质量/克隆证据 | 实时性 | 8GB 可行性 | 接入成本 | 结论 |
|---|---|---|---|---|---|
| **Fun-CosyVoice3-0.5B-2512** | 官方评测全面优于 CV2：中文 CER 1.21 / SS 78.0，英文 SS **71.8 vs 65.9**；RL 版 CER 0.81 | 继承 `stream=True`（24kHz） | 与 CV2 同档 | **低**：下权重 + `tts_model_dir` 换目录（代码已支持） | ✅ 首选 |
| **Ming-3.0-tts-0.5B** | Artificial Analysis Controlled Voice 开源第一（1069 Elo）、发音鲁棒 93.2% 第一；44.1kHz；14 标签/情绪/方言/导演 | ❌ 无渐进流式（SGLang `stream=true` 仍整段返回）；无音素时间戳 | ~3.4GB，但**只测过 H800/H20** | 中：独立 env（torch2.6/CUDA12.4/pynini）+ 参考音逐字稿 | 🟡 离线 A/B |
| **SoulX-Singer-SVC** | 零样本 SVC，免转录/MIDI，42k 小时训练 | ❌ 离线 1~10× | <8GB（已下） | **已完成** | ✅ 翻唱主线 |
| RVC | 需训练；实时 40~50ms | ✅ 实时唯一 | 4~6GB | 已有 | 只留实时 DUET |
| Fun-ASR（可选） | 93% 准确、31 语种、歌词/说唱识别 | 待验证 | — | 中 | 补 `/asr` |

## 4. 为什么 Ming 不进直播链路（5 条硬约束）

1. **没有渐进式流式**：SGLang-Omni `stream=true` 是整段合成后返回，无首包延迟指标。
2. **不给音素/词级时间戳**：喂不了 viseme；口型仍要靠 RMS 或事后对齐。
3. **消费卡零验证**：官方 H800/H20，无 4090/8GB 数据；0.5B 与 CV2 **同档显存、只能替换**。
4. **任务模式互斥**：克隆 / 情绪 / 方言 / 导演是不同 task，不能一次调用全给。
5. **克隆要逐字稿**：aatrox 的 115 条英文 ogg 没有 `.txt`；跨语种（英→中）也无官方承诺。

结论：Ming 适合「离线生成一批台词/情绪样本，走现有 TTS outbox 播」，不进实时路径。

## 5. 推荐路线

### P0 · 30~60 分钟：CosyVoice3 A/B（不需要用户耳朵也能先跑指标）

```bash
# 1) 下权重（跳过 RL/TRT，~4.9GB；ModelScope 可达）
python scripts/fetch_cosyvoice3.py

# 2) 同一参考音、同一批句子，CV2 vs CV3
python scripts/cosyvoice_ab.py \
    --model-a models/tts/CosyVoice2-0.5B \
    --model-b models/tts/Fun-CosyVoice3-0.5B-2512 \
    --prompt-wav data/voices/aatrox_en/aatrox_en_prompt_24k.wav
# 产物在 outputs/cosyvoice-ab/{a,b}/，summary.json 含加载/RTF/峰值显存

# 3) 人耳 A/B + 单句 CER 回验
python scripts/check_tts_output.py outputs/cosyvoice-ab/b/1.wav "原句文本"
```

判据（先写死，避免事后改口）：**RTF < 1 且首块 < 300ms** 才有资格进直播；否则只离线用。
通过则改 `configs/default.yaml` 的 `tts_model_dir` 指 CV3；CV2 目录保留回退。

> 代码侧：`services/audio/tts.py` 已按 `cosyvoice3.yaml` 自动分派 `AutoModel`，
> **换目录即切引擎**；CV2 行为保持不变（有单测锁）。

### P1 · 半天：RVC 从「离线翻唱」退到「实时 DUET」

同一首 `_src.mp3` + 同一 aatrox 参考音，跑 SoulX-SVC 与 `samples/` 里最好的 RVC 参数
做盲听；SVC 胜 → 停掉 RVC 离线调参支线（RVC 只服务实时变声）。

### P2 · 1~2 天（可选）：Ming 离线 A/B / Fun-ASR

- Ming：独立 conda env 跑 0.5B，只评「离线旁白/情绪/标签」，不接实时；
- Fun-ASR：补 `/asr`、打通语音对话，也可当 TTS 回验器。

## 5.1 2026-10-28 本机实测（已跑，RTX 4070 Laptop 8GB）

条件：同一段剑魔 24k 参考音（39s，按 30s 上限裁到前 20s）、同 3 句文本、
生产路径 `stream=False`、两引擎**分进程**跑（见坑 2）。

| 指标 | CV2 | CV3 |
|---|---|---|
| 加载 / 峰值显存 | 8.7s / 2.65GB | 10.4s / 3.53GB |
| RTF（3 句） | 1.49 / 1.26 / 1.61 | 2.24 / 1.23 / 2.37 |
| Whisper CER | 21%（繁体字误判）/ 0% | 0% / 0% |
| CAM++ 相似度（vs 参考） | 0.643 / 0.502（均值 0.57） | 0.674 / 0.643（均值 0.66） |
| 零样本（3s 参考 + 逐字稿） | — | RTF 0.98，0% CER |

端到端（uvicorn + `POST /tts/speak`，CV3 零样本）：返回 **4094ms** 音频，
日志 RTF 1.08；服务启动到首次合成可用约 25s（含模型加载）。

**结论：切 CV3**（音色相似度 +0.09，官方指标全面更好），代价是显存 +0.9GB、短句 RTF 略慢。
本机 `configs/default.yaml` 已切；CV2 权重保留，回退一行。

### 实测踩到的四个坑（都已处理/记录）

1. **CV3 系统前缀**：`You are a helpful assistant.<|endofprompt|>` 必须拼进输入
   （零样本拼 `prompt_text`、跨语种拼正文）。缺了 → CosyVoice3LM 在后台线程 assert，
   主线程一直等结果，表现像"合成卡死"。`services/audio/tts.py` 已按版本自动拼。
2. **CV3 的 `stream=True` 路径很慢**：实测 RTF 7~20；`stream=False`（生产路径）只有 1.2~2.4。
   别拿 stream=True 的指标下结论。
3. **两个引擎不能同进程共存**：同进程先 CV2 再 CV3 时峰值 6.18GB、RTF 7~14×
   （8GB 卡上 CUDA 分配器压力）；分开进程 CV3 只有 3.53GB / RTF 1.2~2.4。
   A/B 必须一引擎一进程。
4. **参考音 ≤30s 是硬上限**：tokenizer 直接 assert（剑魔 24k 参考音 39s 会踩）。
   `/persona/{id}/voice-ref` 上传原本允许 60s，已收紧到 30s 并在入库前拒绝。

### 听感待确认

CV3 在句 1 的语速明显更快（2.8s vs CV2 5.12s，约 6.79 字/秒），句 2 正常。
人耳听 `outputs/cosyvoice-ab/prod-{a,b}/` 后再定是否用 `speed` 压语速。

## 6. 时间戳缺口（换引擎解决不了）

三个候选都**不提供音素/词级时间戳**。要更准的口型，得在合成音频上做强制对齐
（Fun-ASR / WhisperX），或继续用现有 viseme 文本启发式 + 音频 RMS 混合。
这是独立议题，别指望换 TTS 一步到位。

## 7. 风险与回退

| 风险 | 处理 |
|---|---|
| CV3 下载 4.9GB、盘上已有 CV2 4.5GB | 盘余量 175GB，够；CV2 不删 |
| CV3 跨语种（英参考→中文）实测可能不如预期 | 保留 CV2 回退；A/B 用同一句判 |
| Ming 需要第二套 env | 只建独立 env，不进主环境；不设默认引擎 |
| 同时上 CV3 + Ming 维护/显存双负担 | 只让一个当默认；另一个离线 |
| 真实 TTS 用例在 8GB 机器上会跑很久 | 跑全量测试时 `--deselect test_tts_path_uses_real_duration`，并单独记录未执行项 |

## 8. 来源

- [Ming-3.0-tts 官方仓库](https://github.com/inclusionAI/Ming-3.0-tts)、[Ming 本地部署评测](https://aireiter.com/zh/blog/ming-3-0-tts-review-local-deployment)
- [SoulX-Singer 官方仓库](https://github.com/Soul-AILab/SoulX-Singer)（SVC 发布于 2026-03-16）
- [Fun-CosyVoice3-0.5B-2512（ModelScope）](https://www.modelscope.cn/models/FunAudioLLM/Fun-CosyVoice3-0.5B-2512)
- [通义百聆语音双子星开源（2025-12-16）](https://developer.aliyun.com/article/1693370)
