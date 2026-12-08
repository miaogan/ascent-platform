# 架构评估 v2：20GB 显存 + 云 API 优先

> 前提变了：**单机 20GB 显存**（原 8GB），且**非必要不走本地推理，优先云厂商 API**。
> 本文件只写"前提变了之后哪些结论要改"，与 `architecture-review.md` 配合阅读。
>
> 结论先行：**资源不再是瓶颈，但架构里有一条"资源稀缺"的假设必须拆掉；
> 拆掉之后 pipeline 反而更简单，同时也多出两个新风险。**

---

## 1. 20GB 解除了哪些限制

### 1.1 显存预算重算

四套模型的实际占用（fp16）。

> **⚠️ 数据可信度说明**：下表的权重体积是按参数量/文件尺寸估算的量级，
> 激活与峰值是经验值，**不是在本机 20GB 卡上实测的**。
> 用途是判断"装不装得下"这种数量级问题（余量有 4GB，估算误差不影响结论），
> **不要**拿它当容量规划依据。真机跑起来后应用 `libs/metrics.py` 的 `nvidia-smi`
> 读数替换本表，见 §6 的验证项。

| 模型 | 权重 | 激活/中间 | 峰值 | 备注 |
|---|---:|---:|---:|---|
| InsightFace buffalo_l + inswapper | ~0.6 GB | <0.3 GB | **0.9 GB** | det 320 + 106 点 |
| RVC（v2，40k） | ~0.2 GB | ~0.3 GB | **0.5 GB** | 相比起来最轻 |
| Wav2Lip | ~0.4 GB | <0.8 GB | **1.2 GB** | 只推嘴部 ROI，很省 |
| MuseTalk | ~2.5 GB | ~1.5 GB | **4.0 GB** | 需要 UNet + VAE + whisper 特征 |
| CosyVoice2-0.5B | ~1.0 GB | ~1.4 GB | **2.4 GB** | 流式合成 |
| GPT-SoVITS | ~0.4 GB | ~0.6 GB | **1.0 GB** | 更轻 |
| faster-whisper large-v3-turbo | ~1.6 GB | ~1.2 GB | **2.8 GB** | int8_float16 可降到 1.0GB |
| Ming-3.0-tts-0.5B | ~3.0 GB | ~1.0 GB | **4.0 GB** | 44.1kHz，MIT |
| so-vits-svc（唱歌） | ~0.3 GB | ~0.4 GB | **0.7 GB** | |

**组合测算**：

| 组合 | 合计峰值 | 8GB | 20GB |
|---|---:|:---:|:---:|
| MIRROR 全开：换脸 + RVC | 1.4 GB | ✅ 本来就够 | ✅ |
| AVATAR 全开：Wav2Lip + CosyVoice + Whisper-turbo | 6.4 GB | ❌ 勉强/易 OOM | ✅ |
| AVATAR + MuseTalk：4.0 + 2.4 + 2.8 | 9.2 GB | ❌ | ✅ |
| **四套同时常驻**：换脸 + RVC + MuseTalk + CosyVoice + Whisper | **11.0 GB** | ❌ | ✅ **有余量** |
| 加 Ming-3.0-tts 替换 CosyVoice | 12.6 GB | ❌ | ✅ |
| 再加唱歌 SVC + 留给 CUDA 上下文/碎片 | **~14 GB** | ❌ | ✅ |

> **结论：20GB 可以四套常驻，不用再互斥。**
> 另需预留 ~1.5–2GB 给 CUDA context、cuDNN workspace 和显存碎片，
> 14GB + 2GB = 16GB，对 20GB 来说仍有余量（4GB 缓冲）。

CUDA 上下文本身按进程算，每个进程约 300–600MB。当前是 7 进程，如果**每个进程都碰 GPU**，
光上下文就要 2–4GB。所以"四套常驻"最好配合"少进程"——见 §2。

### 1.2 对现有架构的三点直接影响

| 原本的约束 | 现在 | 代码上要改什么 |
|---|---|---|
| 两模式必须互斥（`MODE_PROCS` 杀旧起新） | **可以常驻** | `switch_mode` 从"杀进程"改为"切路由"，8–15 秒黑屏消失（A-4 直接消失） |
| `dialogue` 在 MIRROR 下"完全不加载模型" | 可以常驻预热 | 去掉 setup 里的模式门控，首句响应时间从 3–5s（冷启动）降到 <1s |
| 权重热替换"在 8GB 下不划算" | 20GB 下可做 | `set_model` 从"建议重启"改为真实现（仅 RVC 权重需要，约 0.2GB，秒级） |

---

## 2. 云 API 优先：架构需要多一层"路由"

### 2.1 现状盘点

| 能力 | 现在 | 云端化难度 |
|---|---|---|
| **LLM** | ✅ 已经是 OpenAI 兼容（`dialogue/main.py:155`，`base_url` 可配） | **零成本**，改配置即可 |
| **TTS** | ⚠️ 三个本地后端（CosyVoice / GPT-SoVITS / Passthrough），**没有云后端** | 加一个 `CloudTTS` 类（约 60 行），但**流式协议各家不同**，是真正的工作量 |
| **ASR** | ⚠️ 本地 faster-whisper | 加 `CloudASR`（约 40 行），但要处理**分段上传 vs 流式**的延迟差 |
| **换脸 / 口型** | ❌ 纯本地模型，云端没有成熟实时服务 | **不建议云化**：一次往返 80ms+ 就毁掉同步 |
| **RVC 变声** | ❌ 纯本地 | 同理，**必须本地** |
| **人格 / 记忆** | ❌ 还没写 | 建议**本地**：这是最私密的数据，不该出机器 |

### 2.2 分层原则（重要）

不要把"云优先"理解成"全部上云"。按**延迟敏感度**和**数据敏感度**分开：

```
┌─────────────────────────────────────────────────────────────────┐
│ 必须本地（延迟 <30ms，或云端不存在）                              │
│   换脸 · 口型驱动 · RVC 变声 · 同步/混流 · 音频输出               │
│   —— 这些放进实时链路，一次网络往返就废掉                          │
├─────────────────────────────────────────────────────────────────┤
│ 建议本地（数据极私密）                                            │
│   人格内核 · 三层记忆 · 对话历史                                  │
│   —— 这些东西一旦上云，等于把你的生活细节交出去                    │
├─────────────────────────────────────────────────────────────────┤
│ 适合云端（延迟容忍 300ms+，质量差距大）                            │
│   LLM · TTS · ASR                                                │
│   —— 云端 LLM 质量远超本地 7B；TTS 云端音质更好                   │
└─────────────────────────────────────────────────────────────────┘
```

**判断标准一句话**：*这个环节如果挂 200ms，用户能不能感觉到？* 能 → 本地。

### 2.3 需要新增的抽象

现在 `dialogue` 里 LLM 是硬编码的 `openai.OpenAI(...)`，TTS 是 `build_tts()` 工厂。
云端化要求把这两处都升级为**可热切换 + 可降级**：

```python
# 建议新增 libs/backends.py
class Backend(Protocol):
    name: str
    def health(self) -> bool: ...

class LLMBackend(Backend):
    def stream(self, messages, **kw) -> Iterator[str]: ...

class TTSBackend(Backend):
    def stream(self, text, sample_rate) -> Iterator[np.ndarray]: ...

class ASRBackend(Backend):
    def transcribe(self, audio, sr) -> list[Segment]: ...
```

配套一个**降级链**（不是"选一个"，是"挂了自动下一个"）：

```yaml
dialogue:
  llm:
    chain:
      - {provider: cloud_a, model: xxx, timeout: 1.2}   # 首选
      - {provider: cloud_b, model: yyy, timeout: 2.0}   # 备选
      - {provider: local,   model: qwen2.5:7b}          # 兜底
    switch_on: [timeout, 5xx, rate_limit]
  tts:
    chain:
      - {provider: cloud, voice: my_voice_id}
      - {provider: local, engine: cosyvoice}            # 断网也能出声
```

**这是本次前提变化带来的最大架构改动，但也是最有价值的**：云端 API 一定会挂、
一定会限流、一定会有尾延迟。没有降级链，直播中途就哑了。

---

## 3. 新前提带来的两个新风险

资源宽松不等于问题变少，风险从"不够用"转成"依赖外部"。

### 🔴 R-1 云端 TTS 的流式延迟会直接毁掉口型

这是最需要警惕的一条。

AVATAR 链路里，TTS 不是"生成一段音频"，而是**边生成边喂给口型驱动**。
本地 CosyVoice 首包约 150–300ms，云端 TTS（尤其带音色克隆的）首包常见 **400–900ms**，
且**方差极大**（P95 可能是 P50 的 3 倍）。

后果：
- 用户说完话 → 等待 1 秒 → 才开口。这个"反应迟钝"比音质差更伤体验。
- 如果云端 TTS 是"整段返回"而不是流式，`SpeechTimeline` 的按播放时刻采样就退化成批处理，
  **口型同步优势直接归零**（要等整段生成完才开始播）。

**必须做的验证**：用 `probe_agent.py` 的同款方法测云端 TTS 的**首包时间分布**，
判据是 **TTFB P95 < 500ms 且 P95/P50 < 2**。不达标就别用云端 TTS 做主路径。

### 🟠 R-2 数据出境与合规

`docs/persona-core-design.md` 里定的原则是"生活细节也记"。如果 LLM 走云端：

- 每条对话、每段记忆摘要都会离开你的机器；
- 多数云厂商的条款允许用 API 数据做"服务改进"（可关闭，但要看清楚）；
- 数字分身的语境下，这些内容包含大量个人信息。

**建议**：记忆的**存储和检索永远本地**，只把"当前这一轮需要的 400 token 上下文"发给云端。
而不是把整份记忆库交给云端做 RAG——那样等于把家底交出去。

---

## 4. 修订后的建议顺序

原顺序（`architecture-review.md` §7）是按"8GB 装不下"排的。现在重排：

```
第 1 步  A-0 队列换 mp.Queue              半天    ← 唯一不可跳过的，与资源无关
第 2 步  A-1 converted_audio 拆分          20 分钟
第 3 步  A-3 audio_clock 接线              15 分钟
第 4 步  真机跑一次 smoke                  2 小时  ← 20GB 下可以四套全开跑
───────────────── 以上是"能跑"的分界线 ─────────────────
第 5 步  backends.py + 降级链              2 天    ← 云 API 优先的底座
第 6 步  CloudTTS / CloudASR 实现          2 天    ← 含首包时间实测
第 7 步  persona.yaml + 加载               1 天
第 8 步  三层记忆                         2 天
```

**相对原计划的增减**：
- **删掉**：模式互斥相关的工作（A-4 消失，`switch_mode` 简化为切路由）——省约 0.5 天
- **删掉**：CosyVoice 本地调优（20GB 下可以放心用 fp16 全精度）——省约 1 天
- **新增**：backends 抽象 + 降级链——加 2 天
- **新增**：CloudTTS/CloudASR 适配 + 首包实测——加 2 天
- **净增**：约 2.5 天

原来 28 天顺利 / 33–38 天现实，现在大约 **30–31 天顺利 / 35–40 天现实**。
多出来的时间基本都花在"多后端兼容"上，这是云 API 优先的必然代价。

---

## 5. 可以直接做的配置调整（不影响架构）

既然 20GB 有余量，这几处配置现在可以放开：

```yaml
# 1. 换脸增强器可以开着（画质提升明显，代价 1–2GB + 30ms）
video:
  enhancer: gfpgan            # 原 none

# 2. ASR 可以换成 large-v3（显存不再是问题，精度略高）
dialogue:
  asr_model: large-v3

# 3. 但同步容差不要动：漂移补偿和显存无关，40ms 是人体感知边界
sync:
  drift_tolerance_ms: 40      # 保持不变
```

> 特别提示第 3 条：**显存变大不等于可以放宽同步容差**。40ms 是人类感知音画不同步的阈值，
> 和算力没关系。这是最容易因为"资源变多了"而误改的一项。

### 但 MuseTalk 现在**不能**直接开

我原本想建议把 `avatar.engine` 改成 `musetalk`——20GB 装得下，效果也比 Wav2Lip 好一档。
**查了代码，现在开了会更糟**：

| 问题 | 代码位置 | 后果 |
|---|---|---|
| `infer()` 无条件返回 `None` | `services/avatar/musetalk.py:31-38` | 引擎加载成功但**从不推理**，画面永远是静止底图 |
| 注释说"通过 features 注入"，但调用方没传 | `services/avatar/main.py:137`（`infer(chunk, sr, mouth_roi=roi)`，没有 features 参数） | 没有 whisper 特征，MuseTalk 无法工作 |
| 模型路径配置是目录，但 `avatar.model_path` 默认指向 `.pth` 文件 | `configs/default.yaml:38` | 切过去会加载失败 |

也就是说：`engine: musetalk` 会**静默降级成一张不动的照片**，而且日志里看不出问题
（`ready=True`，只是 `infer` 返回 `None`）。

**要做完 MuseTalk 大约需要 2–3 天**：接 whisper 特征提取、按 MuseTalk 的 blend 流程
（不是简单的 ROI 贴回，它有 latent blending）、对齐它的 25fps 内部帧率。

**在 V1 阶段建议继续用 Wav2Lip**：它的 `infer()` 是真实现的，有 ROI 推理、有 edge-pad mel。
先在真机上看到"嘴真的会动"，再换高质量引擎。别在还没看到能动的画面之前就去接新模型。

---

## 6. 上手后第一件要测的事：真实显存水位

上面的表是估算，真机第一件事应该是把它换成实测值。`libs/metrics.py` 里已经有
`nvidia-smi` 读取，跑起来后：

```bash
# 一边跑一边采样，跑满 60 秒
nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu \
           --format=csv -l 1 | tee /tmp/vram.csv
```

按这四种组合各跑 60 秒，把峰值填回 §1.1 的表里：

| 组合 | 关注点 |
|---|---|
| 只开 capture + output | 基线（CUDA context 本身占多少） |
| + 换脸 + RVC（MIRROR） | 实时链路的真实水位 |
| + MuseTalk + 云端 TTS（AVATAR） | 口型链路的水位 |
| 四套全开 | 是否真的能常驻，有没有触发降频 |

**判断标准**：峰值应 ≤ 16GB（留 4GB 给碎片和驱动）。
如果四套全开超过 16GB，说明"常驻"不成立，要退回"部分互斥"。

---

## 7. 一句话总结

**20GB 把"能不能装下"变成"不需要纠结装不装得下"，但这不改变一个事实：
最难的两件事（同步、口型）已经做对了，而连接器（A-0）还是坏的。**

云 API 优先是对的方向——尤其是在 LLM 和 TTS 上，云端质量确实碾压本地小模型。
但要提前接住两个后果：**云端 TTS 的首包延迟可能毁掉口型**，
**云端 LLM 意味着你的生活细节要出境**。

前者靠实测把关（TTFB P95 < 500ms），后者靠"记忆只存本地、只发 400 token 上下文"控制。

**A-0 依然是第一步，和显存多少无关。**
