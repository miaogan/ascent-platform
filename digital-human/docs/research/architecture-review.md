# 架构现状核对（2026-10-20）

> 这份文档是对**当前代码**的实测盘点，不是设计意图。设计意图见 `architecture.md`，
> 两者不一致的地方在本文件第 4 节逐条列出。
>
> 结论先行：**逻辑层（时间轴 / 同步 / 对话）已经能跑通并有 79 个用例守着；
> 但进程装配层有三个结构性缺陷，导致真实启动时一条链路都走不通。**

---

## 1. 代码规模

| 层 | 文件 | 行数 | 说明 |
|---|---:|---:|---|
| `libs/` 核心库 | 9 | 1,142 | 无第三方重依赖，纯逻辑，可单测 |
| `services/` 服务 | 24 | 1,987 | 每个服务一个进程，`BaseService` 统一生命周期（含 `__init__.py`） |
| `scripts/` 工具 | 5 | 1,349 | 验证 / 预处理 / 探针，全部可无硬件运行 |
| `tests/` 测试 | 6 | 1,009 | 79 用例，2.3 秒跑完，不需要 GPU |
| **Python 合计** | **44** | **5,487** | |
| 文档 `docs/` + README | 10 | ~2,700 | 含本文件 |
| 配置 | 1 | 68 | `configs/default.yaml` 单一真源 |

---

## 2. 进程拓扑（代码实际形态）

```
                    ┌───────────────────────── supervisor.py ─────────────────────────┐
                    │  建 7 个 LatestQueue + 1 个 SharedState，按 mode 决定拉起哪些进程   │
                    └──────────────────────────────────────────────────────────────────┘

  进程归属：常驻 audio_in / sync / output；MIRROR / DUET 额外拉起 capture
  ┌──────────┐  raw_frames   ┌────────┐  swapped_frames   ┌──────┐  video_ready  ┌────────┐
  │ capture  │──────────────▶│        │──────────────────▶│      │──────────────▶│ output │
  └──────────┘               │        │                   │ sync │               └────────┘
                             │  模式  │                   │      │  audio_ready  ──┘
  ┌──────────┐  raw_audio    │  内服务│  converted_audio  │      │
  │audio_in  │──────────────▶│        │──────────────────▶│      │  audio_clock
  └──────────┘               └────────┘                   └──────┘──────▶ avatar
                                                                    （只留最新一个值）

  MIRROR 独有：  capture（摄像头） video（换脸）  audio（RVC 变声）
  AVATAR 独有：  avatar（口型） dialogue（ASR→LLM→TTS）

  显存约束：两套同时加载需要 TTS + 口型 + RVC + 换脸 ≈ 12GB，8GB 装不下
           → 必须互斥，切换时先杀后起（supervisor._kill + _spawn_mode_procs）
```

> **2026-10-20 变更**：`capture` 已从常驻进程移入 `MODE_PROCS`，只服务 MIRROR / DUET。
> AVATAR / SINGING 的画面由 `avatar` 从底图（`avatar.portrait`）渲染，**不读 `raw_frames`**，
> 所以不为这两个模式拉摄像头；`capture` 打不开设备即 `fatal`，放进常驻进程会让没摄像头的
> 机器连 AVATAR 都起不来。上面这行"常驻"注解已按此更新。迁移前的服务注册表
> `backend/contracts/services.json` 已随 Web-only 收敛删除，现状以
> `services/supervisor.py` 的 `MODE_PROCS` 为准。

### 队列清单（`supervisor.QUEUE_SIZES`）

| 队列 | 容量 | 生产 → 消费 | 单位换算 |
|---|---:|---|---|
| `raw_frames` | 2 | capture → video（mirror·duet） | 2 帧 ≈ 66ms @30fps |
| `swapped_frames` | 2 | video / avatar → sync | 同上 |
| `video_ready` | 2 | sync → output | 同上 |
| `raw_audio` | 8 | audio_in → audio / dialogue | 8 × 40ms ≈ 320ms |
| `converted_audio` | 8 | audio / dialogue → sync + avatar | 同上 |
| `audio_ready` | 8 | sync → output | 同上 |
| `audio_clock` | 1 | sync → avatar | 纳秒时间戳，只留最新 |

容量设计原则：**按"能容忍多少延迟"定，不按"能存多少"定**。视频 2 帧是为了最多攒 66ms
就必须丢掉旧的；音频 8 块是因为 RVC 单块推理可能到 120ms，需要几个块的余量。

---

## 3. 三条链路的实际数据流

### MIRROR：人说话 → 分身跟着说

```
麦克风 ──▶ audio_in ──raw_audio──▶ audio(RVC) ──converted_audio──▶ sync ──▶ output ──▶ 虚拟声卡
摄像头 ──▶ capture ──raw_frames──▶ video(换脸) ──swapped_frames──▶ sync ──▶ output ──▶ 虚拟摄像头
```

延迟预算（实测口径，见 `smoke_test.py`）：音频块 40ms + RVC 推理 60–120ms + 缓冲 80ms ≈ **180–240ms**。
超过 250ms 人说话会有明显"回声感"。

### AVATAR：LLM 说话 → 口型跟着动

```
麦克风 ──▶ audio_in ──raw_audio──▶ dialogue
                                    ├─ ASR（faster-whisper）
                                    ├─ LLM（OpenAI 兼容，流式）
                                    ├─ TTS（逐句流式合成）
                                    └──converted_audio──┬──▶ sync ──▶ output
                                                        └──▶ avatar ──swapped_frames──▶ sync
                                                              ▲
                                              audio_clock ────┘（播放时刻，60ms 前瞻）
```

**关键设计**：avatar 不按"音频到达顺序"驱动嘴，而是按 **sync 播到哪一刻**（`audio_clock`）
去 `SpeechTimeline` 里采样那一段音频。这样"嘴慢一个队列积压量"的问题从根上消失。
实测错位 0.0ms，而旧实现是 −900ms。

### 唱歌分支（尚未实现）

设计上是一个独立链路：`歌声音频 → SVC(so-vits-svc) → converted_audio → sync → output`，
视频侧复用 AVATAR 的口型驱动。**目前没有任何代码**，只是 `ming-3.0-evaluation.md` 里有评估。

> **2026-12-10 复核：上面这段已过时。** 唱歌分支现在有完整实现——
> `services/singing/svc_rvc_sing.py`（420 行，`IMPLEMENTED=True`）与
> `soulx_singer.py`（303 行），都不是占位；历史上跑通过全曲翻唱。
> 两个引擎的实测对比见
> [唱歌引擎实测](../evidence/backend-runtime/singing-engine-bench.md)。
> 选型结论与本节设想的 so-vits-svc 不同：实测走的是 RVC + SoulX-Singer。

---

## 4. 现状与设计不一致的地方（真实缺陷）

### 🔴 A-0 队列在跨进程场景下完全不通（最严重）

| | |
|---|---|
| **现象** | `LatestQueue` 内部是 `queue.Queue` + `threading.Lock`，是**线程级**原语，不是进程级 |
| **实测** | 父进程 `put` **489 块**，子进程 `get` 到 **0 块** |
| **平台差异** | `fork`：子进程拿到的是 fork 时刻的内存副本，**父进程之后的写入完全不可见**（父写 489 → 子读 0）；`spawn`（Windows/macOS 默认）：直接 `TypeError: cannot pickle '_thread.lock' object` |
| **附加坑** | `qsize()` 也是各进程独立计数，子进程读到的永远是它自己那份副本 → 监控数据全是假的 |
| **连带的** | A-2 描述的"服务在 `setup()` 里绑定队列"不是主因——**即便在 `supervisor` 里就绑定好，也一样不通**。这两条是同一个根因 |
| **后果** | **整条管线没有任何数据流动**。此前所有"跑通"的验证（`smoke_test` / `test_core` / `test_dialogue`）都是**单进程**跑的，绕过了这个缺陷 |
| **修法** | `LatestQueue` 内部换成 `mp.Queue(maxsize=N)`，保留"满了丢最旧"的语义（`mp.Queue` 的 `put_nowait` 满了会抛 `Full`，捕获后 `get_nowait` 一次再 put）。约 30 行改动 + 需要处理 `qsize()` 在 macOS 上不可用的问题（改用 `mp.Value("i")` 自维护计数）。**半天** |

> **这条推翻了"逻辑层已经能跑通"的判断。** 逻辑层（时间轴、同步补偿、对话状态机）确实是对的，
> 但它们之间的**连接器是坏的**。就像发动机造好了，传动轴是塑料的。
>
> 好在这条修起来最便宜：只改 `libs/queues.py` 一个文件，上层全不用动。

---

### 🔴 A-1 `converted_audio` 有两个消费者，数据被抢

| | |
|---|---|
| **现象** | AVATAR 模式下，`sync` 和 `avatar` 都 `get()` 同一个 `converted_audio`（容量 8） |
| **代码** | `services/sync/main.py:81` 和 `services/avatar/main.py:116` |
| **后果** | 队列是**竞争消费**语义（谁先 `get` 谁拿到），两个进程各拿到约一半音频块。sync 送出去的音频千疮百孔（一半丢失），avatar 的 `SpeechTimeline` 也缺数据，**口型会随机跳动** |
| **为什么测试没抓到** | `test_speech_timeline` 直接调 `timeline.push()`，绕过了队列；`test_core` 测的是 `LatestQueue` 单消费者行为 |
| **修法** | `sync` 在把音频送去 output 的同时，`put` 到一条新队列 `avatar_audio`（容量 8），avatar 只读这条。改动约 20 行 |

> 这条是**设计文档里画对、代码里做错**的典型：架构图上是 `converted_audio → sync → avatar`，
> 实现时图省事让 avatar 直接读源头。
>
> 注意：这条**必须在 A-0 修好之后才有意义**——队列本身不通的时候，讨论谁抢谁没有意义。

### 🟠 A-2 服务在 `setup()` 里才绑定队列

`supervisor` 建好 7 条队列放进 `self.queues`，各服务在 `setup()` 里
`self.in_q = self.queues["raw_audio"]` 才绑定。

本身不算错——只要队列对象是进程安全的，在哪儿绑定都一样。它的价值在于**放大 A-0**：
看起来"父进程建好了、传进去了"，实际子进程拿到的是一个静态快照。
统一到 `supervisor` 里建、`SharedState` 里传，会让 A-0 修好后更难出错。

### 🟠 A-3 `supervisor` 从不写 `audio_clock`，没接进共享状态

`audio_clock` 是 `sync → avatar` 的队列，已在 `QUEUE_SIZES` 里、sync 也在往里 put，
但 avatar 的 `_play_pts()` 在拿不到时会退化到 `time.monotonic_ns()`。功能上不致命
（时间轴仍按播放时刻采样），但 sync 的缓冲量就没被 avatar 感知，**sync 调 buffer_ms 时嘴会错位**。

### 🟡 A-4 `MODE_PROCS` 只杀不重建，切回来要重新加载模型

`MODEL_PROCS` 的切换逻辑是"杀掉对方 → 起自己"。MIRROR↔AVATAR 来回切一次要重新加载
InsightFace + RVC（约 8–15 秒）。直播中途切模式会黑屏十几秒。设计文档里提过"预热"，代码里没有。

---

## 5. 已经验证过的部分（单进程内，有测试守着）

| 模块 | 验证方式 | 结果 |
|---|---|---|
| `speech_timeline` 按播放时刻采样 | 对照实验（旧实现 vs 新实现） | 旧 −900ms / 新 **0.0ms**，相关 0.992 |
| `sync_core` 双向漂移补偿 | 8 用例含收敛性 | 40ms 内放行、40–120ms 丢帧、>120ms 拨钟，三轮内收敛 |
| `face_roi` 嘴部定位 | 缓存 → InsightFace 106 点 → 几何回退 | 永不抛异常，退化时带 `warnings` |
| `dialogue` 三轮对话 | 14 用例（假 ASR/LLM/TTS） | 历史裁剪、非阻塞、半双工全部通过 |
| 共享状态 | 13 用例（含静态扫描） | `shared.mode` 与 `mp.Value("s")` 两个启动即崩的问题已钉死 |
| 端到端同步（无硬件） | `smoke_test.py` | 29.85/30fps，漂移 P95 76.4ms，0 丢帧 |
| agent 接口 | `probe_agent.py` + mock | TTFT P95 1038ms，吐字 25.7 字/秒 |

### 这些验证的共同盲区

**全部是单进程跑的。** 所有用例要么直接调函数，要么在同一进程内 `put`/`get`。
跨进程这一层——也就是 A-0 那一层——**一次都没被测到**。

这也是为什么 89 个用例全绿，而真实启动一条链路都走不通。

`tests/test_ipc_queue.py` 现在专门守这一层：4 个用例标了 xfail（已知缺陷），
修好 A-0 后会自动 XPASS，届时去掉标记即可。另外 10 个用例验证
"满了丢最旧"的语义，修 A-0 时不能破坏。

**仍然没有验证过的**：真摄像头、真麦克风、真 GPU 推理、跨进程实际吞吐、Windows 平台。

---

## 6. 缺失的模块

| 模块 | 设计文档要求 | 现状 |
|---|---|---|
| `persona/` 人格内核 | L1–L5 分级、persona.yaml 外置 | **完全没写**，只有设计文档 |
| `memory/` 三层记忆 | episodic / semantic / relational + 审计 | **完全没写** |
| `profile/` 双边界 | private / public 记忆隔离 | **完全没写** |
| `agent_client` | OpenAI 兼容客户端 + 降级 | 只有探针工具，没 client |
| `musetalk.py` | MuseTalk 口型引擎 | 38 行骨架，未实现 |
| SVC 唱歌 | so-vits-svc 接入 | **完全没有** |
| `audit_audio.py` | 音频批量质检 | 未写（采集 SOP 里列了） |
| RVC 推理 | `audio/main.py:39` `_load_rvc` | 依赖缺失时降级为直通（有 try/except） |

> **2026-12-10 复核：上表全部 8 行都已过时，保留原文仅为记录当时的盘点。**
> · **`persona/`**：已实现。`libs/persona.py`（498 行）+ `persona_compiler.py`（324 行）
>   + `persona_pg.py`（381 行），`persona.yaml` 外置加载与一次性列全校验。
> · **`memory/`**：已实现。`libs/memory.py`（1518 行）+ `memory_pg.py`（954 行），
>   episodic / semantic / relational 三表齐备。
> · **`profile/`**：已实现。`libs/profile.py::ProfileGuard`，public 记忆只取
>   `shareable=true`，另含 `must_disclose_ai` 与 `deny_topics` 门禁。
> · **`agent_client`**：已由 `libs/backends.py` 承担——`ChatBackend` 协议 +
>   `OpenAICompatChat` / `HeuristicChat` 降级链，不需要单独的 client 模块。
> · **`musetalk.py`**：仍是骨架且 `IMPLEMENTED=False`（现 75 行，不是 38 行），
>   配 `avatar.engine=musetalk` 会明确报未实现，不会静默出静音。
> · **SVC 唱歌**：已实现，`svc_rvc_sing.py` + `soulx_singer.py` 均 `IMPLEMENTED=True`，
>   实测可出声，见[唱歌引擎实测](../evidence/backend-runtime/singing-engine-bench.md)。
> · **`audit_audio.py`**：已实现（`scripts/audit_audio.py`），七项检测 + 自动切分，
>   见[采集 SOP 第 12 节](../current/capture-sop.md)。
> · **RVC 推理**：唱歌侧走 `svc_rvc_sing.py` 的 `RVCInferCore`，不依赖
>   `audio/main.py`；`audio/main.py` 的直通降级仅影响语音侧。

---

## 7. 如果要动手，建议顺序

按"能不能真跑起来"排，不是按功能重要性排：

```
第 1 步  A-0 队列换 mp.Queue    半天     ← 不做这一步，任何平台都传不了数据
第 2 步  A-1 converted_audio 拆分  20 分钟   ← 不做这一步，口型是随机跳的
第 3 步  A-3 audio_clock 接线      15 分钟
第 4 步  真机跑一次 smoke          2 小时    ← 第一次能看到真实画面
第 5 步  persona.yaml + 加载       1 天
第 6 步  三层记忆                  2 天
```

前四步加起来**约一天**，做完才能第一次说"这台机器上真的动起来了"。
建议先做这四步再谈人格——不然人格再好，也只是一段跑不起来的代码。

**A-0 的具体做法**：`LatestQueue` 内部把 `queue.Queue` 换成 `mp.Queue`，
保留"满了丢最旧"语义：

```python
def put(self, item):
    with self._lock:
        if self._q.full():
            try: self._q.get_nowait(); self._dropped += 1
            except Empty: pass
        self._q.put_nowait(item)
```

注意三点：① `_lock` 必须是 `mp.Lock()`；② `qsize()` 在 macOS 上不可用，
计数改用 `mp.Value("i")` 自维护；③ `mp.Queue` 有后台 feeder 线程，
`join()` 前必须确保消费端已退出，否则会卡住退出流程。

---

## 8. 一句话总结

**算法层是对的，连接器是坏的。**

口型错位、双向漂移补偿、按播放时刻采样——这三件事是整套系统真正的技术难点，
已经做完并有对照实验证明（旧实现 −900ms → 新实现 0.0ms）。
但把这堆正确的零件连起来的那根"传动轴"（`LatestQueue`）用的是线程原语，
跨进程下一个字节都传不过去。

好消息是：**修它只需要改一个文件（`libs/queues.py`），上层一行都不用动。**

坏消息是：在此之前，"跑通"和"没跑通"的说法都不成立——之前所有验证都是单进程做的，
绕过了这个缺陷。这也是为什么我一直强调"真机联调没做过"——**它比想象的更必要**。
