# Digital Human 本地实时数字人 · 架构文档

> 当前产品名：**Digital Human / 数字人**；历史代号 `LDT-MVP`
> （Local Digital Twin MVP）继续用于兼容目录和代码标识符。
> 目标硬件：单台 RTX 4070 Laptop（8GB VRAM）+ 32GB RAM
> 用途：**技术研究与直播推流实验**
> 原则：只使用本人肖像与声音；本地处理；默认不联网；不用于未授权冒充。

---

## 1. 目标与非目标

### 1.1 目标

| # | 目标 | 验收口径 |
|---|---|---|
| G1 | 摄像头实时换脸为"模型化的自己" | 720p ≥ 25fps，身份相似 |
| G2 | 麦克风实时变声为"克隆音色的自己" | 端到端 ≤ 150ms |
| G3 | 音视频同步输出到 OBS 虚拟摄像头 + 虚拟声卡 | 漂移 < 40ms |
| G4 | 端到端延迟 | P95 ≤ 250ms |
| G5 | 模块可插拔 | 后续可加口型同步、ASR/LLM/TTS |

### 1.2 非目标

- 不训练换脸模型，只做**推理型**换脸
- 不做多人脸、多目标切换
- 不做云端推理
- 不做照片级 4K 超分
- **不实现**"规避平台检测"或伪造他人身份

---

## 2. 总体架构

```text
┌──────────────┐      ┌────────────────────────────────────────────┐
│  摄像头       │─────▶│ Video Pipeline                             │
└──────────────┘      │ Capture → Detect/Align → Swap → Paste      │
                      │        → Frame Queue                       │
┌──────────────┐      ├────────────────────────────────────────────┤
│  麦克风       │─────▶│ Audio Pipeline                             │
└──────────────┘      │ Capture → Denoise/VAD → RVC → Audio Queue  │
                      ├────────────────────────────────────────────┤
                      │ Sync / Compositor                          │
                      │ 音频为主时钟，视频帧限队列，超时丢旧帧        │
                      ├────────────────────────────────────────────┤
                      │ Output                                     │
                      │ pyvirtualcam → OBS 虚拟摄像头               │
                      │ VB-Audio Cable → OBS 音频输入               │
                      └────────────────────────────────────────────┘
                                      │
                                      ▼
                              OBS → 直播平台
```

**控制面**：本地 FastAPI/Web UI，负责启动/停止、模型选择、音高、缓冲、日志、健康检查。

---

## 3. 模块设计

### 3.1 视频流水线

| 阶段 | 作用 | 推荐实现 | 备注 |
|---|---|---|---|
| Capture | 读摄像头帧 | OpenCV / GStreamer | 720p@30 起步 |
| Detect/Align | 检测人脸、5点/68点对齐 | InsightFace `buffalo_l`（RetinaFace） | 单脸模式，取最大脸 |
| Swap | 身份注入生成新脸 | `inswapper_128.onnx` | 128×128 生成 |
| Enhance（可选） | 超分修复 | GFPGAN / CodeFormer | 实时默认关闭 |
| Paste | 贴回原帧并融合 | 泊松融合 / 遮罩混合 | 匹配边缘光照 |
| Frame Queue | 帧缓冲 | 有界队列，最多 2 帧 | 满则丢旧帧 |

**实时策略**：默认关闭增强；若开启，分辨率降到 720p 并接受帧率下降。

### 3.2 音频流水线

| 阶段 | 作用 | 推荐实现 | 备注 |
|---|---|---|---|
| Capture | 麦克风采集 | sounddevice / PortAudio | 48kHz mono |
| Denoise/VAD | 降噪、静音检测 | RNNoise / Silero VAD | 可选 |
| Voice Conversion | 实时变声 | RVC 实时推理 | 需离线训练本人音色模型 |
| Audio Queue | 环形缓冲 | 60–120ms | 音频为主时钟 |

**两种声音路线**

- **A. 实时 RVC 变声（MVP 推荐）**：保留你的语调、节奏、情绪，只换音色；延迟约 50–150ms。
- **B. TTS 克隆音色（自主数字人路线）**：ASR → LLM → TTS，延迟更高，但可自主说话。

### 3.3 同步与合成

- 音频为主时钟，视频帧带单调递增 PTS。
- 音频环形缓冲 60–120ms；视频队列最多 2 帧。
- 音画漂移超过 40ms 时丢旧视频帧或微调缓冲。
- 所有包带 `pts_ns`，禁止用系统时间直接混用。

### 3.4 输出

- **视频**：`pyvirtualcam` 输出到 OBS 虚拟摄像头。
- **音频**：VB-Audio Cable（Windows）或 BlackHole（macOS）作为虚拟声卡。
- **OBS**：视频采集设备选虚拟摄像头，音频输入选虚拟声卡，编码 NVENC，输出 720p/30fps。

### 3.5 控制面

- 本地 FastAPI，绑定 `127.0.0.1`
- 功能：启动/停止、模型热切换、pitch、缓冲、静音、日志下载、健康检查
- 指标：各阶段延迟、FPS、队列深度、丢帧数、GPU 显存

---

## 4. 数据接口

```python
VideoPacket {
  pts_ns: int64
  frame_id: int64
  width: int
  height: int
  format: "BGR"
  data: ndarray
}

AudioPacket {
  pts_ns: int64
  seq: int64
  sample_rate: int
  channels: int
  samples: float32[]
}

ControlCommand {
  cmd: "start" | "stop" | "set_model" | "set_pitch" | "set_buffer"
  payload: object
}
```

> 实现约定：`pts_ns` 统一由 **单调时钟**（`time.monotonic_ns()`）派生，跨进程必须显式传递，接收端严禁自行取时间作为 PTS。`samples` 为交错（interleaved）float32，shape = `(frames, channels)`。

---

## 5. 技术选型清单

> **核验提示**：本文档中的模型来源与许可证信息来自公开资料，截至 2026 年的具体条款可能已变化，落地前请到官方仓库逐一核对。

| 能力 | 选型 | 说明 |
|---|---|---|
| 人脸检测/对齐 | InsightFace `buffalo_l` | 代码为 MIT，但**预训练模型权重**商用需单独确认 |
| 换脸 | `inswapper_128.onnx` | 官方声明**仅限非商业研究**；权重需从授权渠道获取 |
| 增强 | GFPGAN / CodeFormer | 可选，实时默认关；两者均为独立许可证 |
| 实时变声 | RVC v2 | 离线训练本人模型；代码 MIT，需核对**预训练底模**授权 |
| 虚拟摄像头 | `pyvirtualcam` / OBS Virtual Camera | Windows 可用（OBS 须在运行） |
| 虚拟声卡 | VB-Audio Cable（Windows） | 非商业免费，商用需授权 |
| 推流 | OBS + NVENC | 720p/30fps |
| 控制面 | FastAPI + 轻量 Web UI | 仅绑定 localhost |
| 进程通信 | `multiprocessing.Queue` / ZeroMQ | 有界队列 |
| 口型同步（后续） | MuseTalk / Wav2Lip / LivePortrait | 先不启用 |

---

## 6. 延迟与资源预算（4070 Laptop 8GB）

| 阶段 | 预算 |
|---|---|
| 摄像头采集 | 10–30 ms |
| 人脸检测 | 10–20 ms |
| 换脸生成 | 10–30 ms |
| 贴回融合 | 5–10 ms |
| 音频 RVC | 50–150 ms |
| 同步缓冲 | 60–120 ms |
| **端到端** | **约 120–250 ms** |

**显存策略**

- 换脸 + RVC 同时跑：预留 1–2GB 给 OBS/NVENC。
- 默认关闭 GFPGAN；口型同步与增强不同时开。
- 使用 FP16 推理；TensorRT 可选，但首次构建耗时（10–40min）。
- OOM 时按序降级：降 batch → 降分辨率 → 关增强 → 音视频分进程 / 分时占用 GPU。

---

## 7. 部署拓扑

单机多进程：

```text
capture_service
audio_service
video_service
sync_compositor
output_service
control_api
```

- 音视频独立进程，避免 GIL 与显存争抢。
- 队列有界，满时**丢旧帧**，不阻塞采集。
- 日志按阶段记录 P50/P95 延迟。

**进程与队列关系**

```text
[capture] --raw_frames(Q=2)--> [video] --swapped(Q=2)--> [sync] --video_ready(Q=2)--> [output: vcam]
[audio_in] --raw_audio(Q=8)--> [audio] --converted(Q=8)--> [sync] --audio_ready(Q=8)--> [output: vcable]
[sync] <-- 音频为主时钟，输出 video 帧仅在 PTS 命中时放行（见 libs/sync_core.py）
```

---

## 8. 配置示例

```yaml
video:
  source: 0
  width: 1280
  height: 720
  fps: 30
  face_model: models/face/buffalo_l
  swapper: models/face/inswapper_128.onnx
  enhancer: none          # none | gfpgan
  output: pyvirtualcam

audio:
  input_device: "Microphone"
  sample_rate: 48000
  rvc_model: models/rvc/self.pth
  rvc_index: models/rvc/self.index
  pitch: 0
  output_device: "VB-Audio Cable"

sync:
  audio_buffer_ms: 80
  max_video_queue: 2
  drift_tolerance_ms: 40

control:
  host: 127.0.0.1
  port: 8765
```

---

## 9. 目录结构

```text
backend/
├── configs/
│   └── default.yaml
├── models/
│   ├── face/
│   ├── rvc/
│   └── enhancer/
├── services/
│   ├── capture/
│   ├── audio/
│   ├── video/
│   ├── sync/
│   ├── output/
│   └── control/
├── libs/
│   ├── packets.py
│   ├── queues.py
│   └── metrics.py
├── scripts/
│   ├── download_models.sh
│   └── run_all.ps1
├── tests/
├── data/
│   └── consent/
└── docs/
```

---

## 10. 实施里程碑

| 阶段 | 内容 | 验收 |
|---|---|---|
| M0 | 环境、模型、虚拟摄像头/声卡 | OBS 能看到虚拟设备 |
| M1 | 离线声音克隆训练 | 本人音色转换 WAV 可听 |
| M2 | 离线图片换脸 | 单张图换脸自然 |
| M3 | 实时视频换脸 | 720p ≥ 25fps |
| M4 | 实时音频变声 | 延迟 ≤ 150ms |
| M5 | 音视频同步 + OBS 推流 | 30min 稳定，漂移 < 40ms |
| M6（可选） | 口型同步 | 音画口型基本匹配 |
| M7（可选） | 自主对话 | ASR → LLM → TTS → 驱动 |

---

## 11. 测试与验收指标

| 维度 | 指标 | 采集方式 |
|---|---|---|
| 视频 | 720p ≥ 25fps，30min 无崩溃 / 无内存泄漏 | `metrics` 帧计数 + `tracemalloc` 采样 |
| 延迟 | 端到端 P95 ≤ 250ms | 各阶段 PTS 差值直方图 |
| 音画同步 | 10min 漂移 < 40ms | `SyncCore` 漂移统计 |
| 音频 | 主观相似度、无爆音、无金属感 | 盲听 + 频谱检查 |
| 人脸 | 身份相似、边界无痕、光照一致 | 目视 + 侧脸/大角度抽帧 |
| 资源 | 显存 < 7GB，OBS 不丢帧 | `nvidia-smi` + OBS 状态栏 |
| 合规 | 仅本人/授权素材；本地日志；一键停止 | consent 记录 + `/api/stop` |

---

## 12. 风险与合规

1. **模型许可证**：InsightFace/inswapper、GFPGAN、RVC 底模均需核对商用/研究限制。
2. **肖像与声音授权**：只使用本人或书面授权素材；在 `data/consent/` 保留签署记录。
3. **平台规则**：直播平台可能要求标注 AI 生成内容，提前确认。
4. **隐私**：默认不联网、不上传；控制面只绑 localhost（代码层强制拒绝非回环地址）。
5. **滥用边界**：不提供他人身份冒充、规避检测、误导性内容能力。

---

## 13. 最小启动顺序

1. 安装 OBS、VB-Audio Cable、`pyvirtualcam`
2. 跑通离线 RVC 本人模型
3. 跑通单张图换脸
4. 启动视频实时换脸 → 虚拟摄像头
5. 启动音频实时变声 → 虚拟声卡
6. OBS 合成推流
7. 加同步缓冲与延迟监控
8. 再考虑口型同步 / 自主对话


---

## 14. 实施修订（v0.2，基于双模式目标）

> 原文档描述的是 MIRROR 单模式。用户的目标是"克隆我自己，做数字人"，
> 因此追加 AVATAR 链路，并按实跑结果修订了三处设计缺陷。

### 14.1 同步：从"只丢帧"改为"双向补偿"

原设计"超时丢旧帧"存在死循环：视频持续落后时每帧都丢，永远追不上。

| 偏差 | 动作 | 说明 |
|---|---|---|
| \|drift\| ≤ 40ms | 放行 | 正常 |
| 领先 40–120ms | 放行 | 压着不发等于自加延迟 |
| 落后 40–120ms | 丢此帧（SKIP） | 靠丢帧自然追上 |
| 落后 > 120ms | 丢此帧 + 拨时钟（RESYNC） | 向音频通路插静音，主时钟前拨 |
| 领先 > 120ms | 丢弃（DROP_TOO_EARLY） | 判为 PTS 异常 |

实测（`scripts/smoke_test.py`）：720p30 + 25ms 处理，15 秒 447/451 帧送出，
零丢帧、零拨时钟，漂移 P95 76ms（其中 58ms 是采集-处理的固有偏移）。

### 14.2 音频主时钟的定义（原文档未定义，最容易踩的坑）

`pts` 是**采集**时刻，块到手时已过去 block + 推理耗时。主时钟若写成
`pts + duration`，会系统性滞后；若写成 `now + buffer`，会系统性超前
（实测帧率从 29.8 掉到 19.8）。正确做法：`max(pts + duration, now)`，
buffer 的影响交给容差吸收。

### 14.3 同步服务的消费速率

一轮只裁决一帧时，sync 的循环速率就成了全链路帧率上限（实测 0.25fps）。
必须"阻塞等一帧 → 非阻塞清空积压"。

### 14.4 已知限制：RVC 推理 > 120ms 时

此时音频块成为粗粒度的"每 200ms 跳一次"的时钟源，视频被反复判为超前/落后，
帧率掉到 24fps。缓解：把 `block_ms` 降到 20–30ms（块更密），或用
`--simulate-rvc` 复现后调 `drift_tolerance_ms`。
根治方案是音频侧引入独立的采样计数时钟，不依赖块的到达时刻（v0.3 计划）。

### 14.5 AVATAR 链路

详见 `digital-twin-roadmap.md`。要点：静态人像 + Wav2Lip 驱动，
与 MIRROR 分时复用显存，切换由 `Supervisor.switch_mode()` 完成。

> **补注（2026-10-20）**：AVATAR / SINGING 的画面由 `avatar` 从底图
> （`avatar.portrait`）+ TTS 音频渲染，**不经过 `raw_frames`，不需要摄像头**。
> `capture` 只服务 MIRROR / DUET（迁移前记为 `contracts/services.json` 的
> `svc.capture.modes`，该注册表已删除；现在以 `services/supervisor.py` 的 `MODE_PROCS`
> 为准）——原先它被放在常驻进程里，
> 会让没有摄像头的机器连 AVATAR 都起不来。

---

## 15. TTS 服务化接线（2026-10-21，提交 a63cd1e）

> AVATAR 自主对话链路的"声音"从哪来。结论先行：**只走 CosyVoice 零样本克隆
> （zero-shot），停用 instruct2 情感指令通道**；缺件时带原因降级到 EdgeTTS，
> 绝不静默退静音。

### 15.1 引擎选型与降级链

`services/audio/tts.py: build_tts()` 按 `tts_engine` 选引擎。选 `cosyvoice` 时
**先体检再加载**（加载一次要几十秒、吃 ~2GB 显存，不能盲目 load）：

```
build_tts
  ├─ tts_engine == "nexusflow"   → NexusFlowTTS（默认，稳定 ID，共享 VoxCPM2）
  └─ tts_engine == "cosyvoice"   → 显式本地回滚
       ├─ cosyvoice_readiness(模型目录, 参考音, 转录, 源码root) 体检
       │    ├─ 任一缺件 → 带原因退 EdgeTTS（不静默、不静音）
       │    └─ 四样齐备 → CosyVoiceTTS 加载
       ├─ tts_engine == "edge"        → EdgeTTS（联网兜底）
       ├─ tts_engine == "gptsovits"   → GPT-SoVITS（HTTP）
       └─ 其它 / none                 → PassthroughTTS（静音占位）
```

默认 `voice_ref_backend=nexusflow` 时，人格参考音上传只保存共享资产和稳定
Profile/version ID；传 `tts_nexusflow_engine=voxcpm2` 创建 VoxCPM2 版本。
切回 local/CosyVoice 必须在配置中显式选择。

**零样本四件套缺一不可**：cosyvoice 源码包 + 权重目录 + 5~10 秒干净参考音 +
**参考音的逐字转录**。转录最容易漏也最要命——缺了它模型没有文本-语音对齐锚点，
会整体幻觉（实测吐 12 秒与原文无关的胡话，且静默：有声音但说的不对）。

### 15.2 为什么停用 instruct2 情感指令通道

实测（9 样本稳定复现，Whisper 听写回验）：`inference_instruct2` 会把指令文本
本身当正文念出来（"用兴奋的语气说这句话"被念出来），语速掉一半（5.2→1.9 字/秒）。
疑似根因：`frontend_instruct2` 删掉了 `llm_prompt_speech_token`，LLM 只看到两段
文字、没有声学线索区分"元指令"与"正文"。**结论：情感不交给 LLM 指令，改在
PCM 上用韵律参数落**（见 15.4）。

### 15.3 参考音的两个实测坑

1. **停顿会被学走**：CosyVoice2 的 LLM 从参考音学说话节奏，不只学音色。一段
   15 秒、含 6 段 0.3~0.7s 长停顿的参考音，让合成的每句都拖沓（9 个字说 8 秒、
   插 17~22 段内部停顿，1.1 字/秒）。参考音要短、干净、连贯、无标点。
2. **转录必须一字不差**：留空 = 整体幻觉（见 15.1）。因此 `tts_prompt_text` 被
   做成硬要求，`cosyvoice_readiness` 留空即判不可用。

### 15.4 韵律（情感）怎么落：`prosody_parts()` 粒度契约

上层按句分情绪给出 `Prosody{rate, pitch, energy}`。引擎声明自己**原生接管**的
维度集合，上层只在 PCM 上补差集，避免被算两遍：

| 引擎 | `prosody_parts()` | PCM 兜底补 |
|---|---|---|
| `CosyVoiceTTS` | `{"rate"}`（speed 在 mel 上插值，干净） | `pitch` + `energy` |
| `EdgeTTS` | `{"rate","pitch","energy"}`（全交给 SSML） | 无 |
| 其它 | `{}` | `pitch` + `rate` + `energy` |

`services/api/main.py: _synth_tts` 算 `missing = ALL - tts.prosody_parts()`，
非空调 `libs.expression.apply_prosody(pcm, sr, pros, parts=missing)`。

### 15.5 两个实现细节（踩过的坑）

- **speed 与流式互斥**：`token2wav` 里 `assert speed change only support
  non-stream inference mode`，所以 CosyVoice 恒 `stream=False` 整段合成后下发。
- **generator 一段都不能丢**：`inference_zero_shot` 长文本会切多段逐段 yield，
  只取最后一段会把前半句丢掉（实测丢过一半内容）。

### 15.6 运行环境（本地 conda，已卸载；重负载统一 .venv-ml）

- 独立 conda 环境 `cosyvoice`（Python 3.10.22 + pynini 2.1.6 conda-forge +
  torch 2.3.1+cu121），`numpy` 钉 1.26.4、`opencv-python` 钉 4.10.0.84。
- **CosyVoice 是源码仓库不是 pip 包**：`tts_cosyvoice_root` 指向
  `third_party/CosyVoice` clone，运行前把仓库根 + `third_party/Matcha-TTS`
  挂进 `sys.path`（Matcha 在前），否则 `/health` 误报"包未安装"。
- RTX 4070 Laptop 8GB：模型加载 ~10.3s，显存峰值 ~3.5GB。
- 验收：端到端 3 句（走真链路 `build_tts → 按句分情绪 → 裁空白`）CER 全 0%、
  语速 3.65~4.21 字/秒（`scripts/check_tts_output.py` 用 Whisper 听写回验）。

### 15.7 已知未解

- **wetext 文本前端**被 modelscope 登录墙挡（403），降级为无前端
  （`text_frontend=''`），仅影响数字/日期读法，不影响中文合成。
- **本人参考音未到位**：当前 `data/consent/prompt_10s.wav` 是 EdgeTTS 晓晓
  临时占位，待用户录 5~10 秒干净普通话覆盖并同步 `tts_prompt_text`。

## 16. 唱歌引擎接线（SoulX-Singer SVC，2026-10-22）

> SINGING / DUET 模式的"歌声"从哪来。结论先行：**走 SoulX-Singer 的 SVC
> 免转录路线**（audio-to-audio，音色克隆只要 30s 参考音），用**子进程桥接**
> 调它的独立 conda 环境，不同进程 import。调研与选型见
> `singing-engine-survey.md`。

### 16.1 为什么是子进程桥接而不是同进程 import

SoulX-Singer 官方锁定 `torch==2.2.0`，本项目 CosyVoice 用 `torch 2.3.1`——
两个 torch 版本不能装进同一个 Python 进程。因此 SoulX 跑在**独立 venv**
`soulxsinger`（Python 3.10.22 + torch 2.2.0+cu121），主进程通过
`services/singing/soulx_singer.py: SoulXSingerEngine` 做编排 +
`subprocess` 调它的解释器跑 `cli.inference_svc`。与
`libs/expression._try_rubberband` 用 subprocess 调 rubberband 是同一思路。

环境装通后实测：**主推理路径零 Linux-only 依赖**（torch/numpy/librosa/soundfile/
scipy/omegaconf/accelerate/transformers/tqdm/einops），`sageattention` 仅预处理
人声分离可选、缺失自动回退 SDPA——网传的"Runs on Linux"对 SVC 推理不成立，
Windows 直接 `python -m cli.inference_svc` 即可。

### 16.2 为什么走 SVC 而不是 SVS

| 路线 | 输入 | 现状 |
|---|---|---|
| SVS（`cli.inference`） | prompt_metadata + target_metadata（歌词逐字转录 + MIDI 音符对齐） | 由重量级 preprocess 管线产出，自动对齐常错位需 MIDI Editor 手校——**首版不接** |
| **SVC（`cli.inference_svc`）** | prompt_wav(本人音色) + target_wav(任意人唱干声) + 两段 F0 | **免转录**，note-timing 由目标干声保证——**首版走这条** |

F0 用官方 `preprocess/tools/f0_extraction.F0Extractor`（RMVPE，自包含无 pyworld）
现场提取；RMVPE 权重在 `SoulX-Singer-Preprocess/rmvpe/rmvpe.pt`（181MB），
SVC 本体在 `SoulX-Singer/model-svc.pt`（2.79GB）。**只下这两个文件即可跑 SVC**，
不需要整套 25 文件的 Preprocess（其余是 SVS 人声分离/转录用）。

### 16.3 引擎契约与降级

`build_singing_engine(cfg)` 新增 `soulx_singer` 分支。`SoulXSingerEngine`：

- **离线、非实时**：SoulX 是整段扩散合成（n_steps 步 flow-matching，1~10×实时），
  `stream()` 对每段：同步跑完子进程 → 读 24kHz wav → 按 40ms 块 yield。
  `SingingService._run_job` 逐段消费，段内同步等待是预期。
- **启动期就绪体检**：`load()` 在 SoulX 解释器下做一次轻量 import
  （`SoulXSingerSVC` + `F0Extractor`），缺依赖/缺件在启动阶段就抛
  `SingingEngineError` 并带 stderr，由工厂降级 passthrough——绝不假装 ready。
- **`IMPLEMENTED = True`**：与占位引擎（svc_rvc_sing / svs_fishspeech 的
  `IMPLEMENTED=False`）不同，这一个**真的会出声**。
- 采样率：SoulX 固定 24kHz，与 `audio.sample_rate`(48k) 不一致时由下游
  sync/mixer 重采样，本层如实上报（与 svc_rvc_sing 同一约定）。

### 16.4 输入契约（voice_ctx）

- `source_dry_path`：目标干声（任意人唱的原调），必填，SVC 的内容来源；
- `prompt_wav`：本人参考音色（~30s 干净人声），缺省回落 `singing.soulx_prompt_wav`
  ——**可复用 TTS 那段 30s 参考音**，v0.2 的素材一次到位两处用；
- `pitch`：半音整体升降调，映射官方 `--pitch_shift`（配 `--auto_shift`）。

### 16.5 配置项（`singing.soulx_*`）

`soulx_repo / soulx_python / soulx_model / soulx_rmvpe` 缺省全部自动定位
（third_party/SoulX-Singer 与 .venv-ml）；`soulx_prompt_wav`
指本人参考音；`soulx_device=cuda`、`soulx_fp16=true`（8GB 显存建议开）。
测试见 `tests/test_soulx_singer.py`（monkeypatch 假子进程，钉住缺件/体检/
40ms 分块/工厂降级契约，不依赖真实权重）。
