# 服务契约（Service Contracts）

> 机器可读的唯一事实源是 [`contracts/services.json`](../../backend/contracts/services.json)；本文件是它的人读版本。
> 两者若不一致，以 JSON 为准，并由测试强制同步（见文末"防漂移"）。
>
> **本文件最后对齐 v1.1.0 注册表：2026-10-25**（此前漂移于 2026-10-22~24 的三次契约演进——
> `svc.api` 补录、SINGING/DUET 模式、唱歌 fan-out 主题——人读版没跟上）。

## 为什么要有契约

迁移到"单机微服务"后，服务之间不再靠"同处一个进程所以彼此知道"来协作，而靠**契约**。
契约只写在文档里必然分叉成两份现实（Go 编排器 / Python 宿主各说各话），
所以把它做成机器可读的 JSON，两侧各自加载校验，并由测试与代码做防漂移比对。

契约回答三件事：

1. **谁是谁**：服务清单、层级、当前语言与目标语言、失败时怎么办；
2. **谁和谁说话**：主题（通道）的容量、传输方式、生产者/消费者、参与模式；
3. **时间和命令怎么走**：唯一时钟源与字段、控制面命令集。

## 一、传输分档（本方案的核心约束）

**不是所有跨服务调用都该走 RPC。** 按数据量分档选传输，是这套设计唯一的硬规矩：

| 传输 | 频率 / 载荷 | 用于 | 规矩 |
|---|---|---|---|
| `rpc_uds_tcp` | 低频 / KB | 控制面（启停、调参、健康） | 回环 TCP + 一次性 token 握手；选 TCP 而非 UDS 是为了兼容 Windows |
| `shared_value` | 每 tick / 标量 | 单值广播（当前播放时刻） | 只留最新值，读方永不阻塞 |
| `grpc-stream` | 中频 / KB | 音频块（20–50ms 一包，频率与载荷都足够低） | 中小数据面（音频块、文本）适用 |
| `mp_queue` | 每帧 / MB | **视频帧（当前数据面的实际实现）** | 包经 `mp.Queue` pickle 传递，像素随包拷贝（720p 帧约 2.7MB，可接受） |
| `shm` | 高频 / MB | **预留项（reserved-not-implemented）** | 目标形态：队列里只放描述符（offset/len/seq/pts），像素在共享内存里零拷贝。待 pickle 成为瓶颈再落地，落地时视频帧主题迁回 shm |

数据面走 RPC 是这套架构最容易犯的致命错误：720p 一帧裸数据约 2.7MB，
30fps 即约 80MB/s，序列化+JSON 开销会直接吃穿每帧 33ms 的预算。
（2026-10-23 澄清：`shm` 是契约预留项，当前视频帧实际走 `mp_queue`。）

## 二、时钟契约

| 项 | 值 |
|---|---|
| 字段 | `pts_ns` |
| 来源 | 单调时钟（`libs/packets.py` 的 `now_ns()`） |
| 唯一权威 | `svc.sync` |
| 规则 | 所有 `pts_ns` 必须由单调时钟派生；**接收端禁止自行取系统时间作为 PTS**；主时钟 = `max(已完成帧的 pts_ns + duration, now_ns)` |

口型对齐依赖"按播放时刻采样"（见 `libs/speech_timeline.py`），**时间基必须唯一**。
契约里 `clock_authority` 全表只允许一个，由校验器强制。
"`shm` / `grpc-stream` 的载荷必须带 `pts_ns`"同样是机器校验的硬规则。

## 三、服务清单（v1.1.0：13 服务）

层级（tier）决定失败策略：

* `control` / `data` → `fatal`：缺了就没法出流，必须全停上报；
* `model` → `degrade_*`：可降级，**口型崩了不该让音频也停**。

模式缩写：**M**=MIRROR（真人镜像）· **A**=AVATAR（分身直播）· **S**=SINGING（唱歌）· **D**=DUET（合唱）。

| 服务 | 层级 | 当前实现 | 目标语言 | 模式 | 失败策略 | 迁移阶段 |
|---|---|---|---|---|---|---|
| `svc.gateway` | control | `../control-plane/cmd/ldtflow` | Go | M·A·S·D | fatal | P0 代码保留，未接入启动链 |
| `svc.api` | control | `services/api/main.py` | Python | A·S·D | fatal | —（长期 Python） |
| `svc.orchestrator` | control | `services/supervisor.py` | Go | M·A·S·D | fatal | P1.2 未开始 |
| `svc.host` | control | `services/runtime.py` | Go（并入 orchestrator） | M·A·S·D | fatal | P0 过渡件，P1.2 前保留 |
| `svc.capture` | data | `services/capture/main.py` | Go | M·D | fatal | P1.1 未开始 |
| `svc.audio_in` | data | `services/audio/capture.py` | Go | M·A·S·D | fatal | P1.1 未开始 |
| `svc.sync` | data | `services/sync/main.py` | Go | M·A·S·D | fatal | P1.1 未开始 |
| `svc.output` | data | `services/output/main.py` | Go | M·A·S·D | fatal | P1.1 未开始 |
| `svc.video` | model | `services/video/main.py` | Python | M·D | degrade_video | 长期 Python |
| `svc.audio` | model | `services/audio/main.py` | Python | M·D | degrade_audio | 长期 Python |
| `svc.avatar` | model | `services/avatar/main.py` | Python | A·S·D | degrade_video | 长期 Python |
| `svc.dialogue` | model | `services/dialogue/main.py` | Python | A | degrade_audio | 长期 Python |
| `svc.singing` | model | `services/singing/main.py` | Python | S·D | degrade_audio | 长期 Python |

> **状态口径（2026-12-09）**：P1 已按战略调整重启，但先做 `shm_ring` 原型验证收益，
> 见[决策记录](../research/go-orchestration-decision.md)的实施路径。上表「迁移阶段」
> 列按 P1.0–P1.3 标注；四个数据面服务的 `impl` 均为 Python 且实际在跑，此前把
> `svc.capture` 与 `svc.sync` 标为「P1 已完成」与实现不符，已更正。

**模型面长期留在 Python**：Wav2Lip/MuseTalk、RVC、ASR/LLM/TTS（以及 SoulX-Singer）
的生态锁在 PyTorch，用别的语言重写推理是纯亏。媒体面与控制面才是迁 Go 的收益所在。

**`svc.api` 与 `svc.gateway` 职责区分**：gateway（Go 编排器控制面）管服务生命周期；
api（桌面端直连，绑定 127.0.0.1 默认 8766）管对话与驱动（`/chat` `/ws/drive` `/health`
`/memory/*` `/autonomy/*` 等）。api 不是实时管线里的数据面服务，但它是 AVATAR 主链路的
对话入口，故进契约注册表（control tier）。

## 四、主题（服务间通道，v1.1.0：9 主题）

容量规则：视频类 2 帧（满了丢最旧），音频类 8 块（约 80–170ms），时钟 1（只留最新）。
所有主题 `policy=drop_oldest`、`blocking=false`——**put 永不阻塞**，这是防自激的前提。
视频主题当前传输为 `mp_queue`（`shm` 预留）。

| 主题 | 容量 | 传输 | 载荷 | 生产者（模式） | 消费者（模式） |
|---|---|---|---|---|---|
| `raw_frames` | 2 | mp_queue | VideoPacket | capture（M·D） | video（M·D） |
| `swapped_frames` | 2 | mp_queue | VideoPacket | video（M·D）/ avatar（A·S） | sync（M·A·S·D） |
| `video_ready` | 2 | mp_queue | VideoPacket | sync（M·A·S·D） | output（M·A·S·D） |
| `raw_audio` | 8 | grpc-stream | AudioPacket | audio_in（M·A·S·D） | audio（M·D）/ dialogue（A） |
| `converted_audio` | 8 | grpc-stream | AudioPacket | audio（M·D）/ dialogue（A）/ singing（S） | sync（M·A·S·D） |
| `converted_audio_mouth` | 8 | grpc-stream | AudioPacket | audio（M·D）/ dialogue（A）/ singing（S） | avatar（A·S·D） |
| `singing_audio` | 8 | grpc-stream | AudioPacket | singing（S·D） | sync（S·D） |
| `audio_ready` | 8 | grpc-stream | AudioPacket | sync（M·A·S·D） | output（M·A·S·D） |
| `audio_clock` | 1 | shared_value | ClockTick | sync（M·A·S·D） | avatar（A·S·D） |

`capture` 只参与 **MIRROR / DUET**：AVATAR / SINGING 的画面由 `avatar` 从底图
（`avatar.portrait`）+ TTS 音频渲染，**不读 `raw_frames`**，因此不为这两个模式拉摄像头。
`capture` 打不开设备即 `fatal`，若放进常驻进程，没摄像头的机器连 AVATAR 都会起不来。

**音频 fan-out（A-1 修复）**：`converted_audio` 由 sync 独占消费（送扬声器），
`converted_audio_mouth` 由 avatar 独占消费（驱动口型）——audio/dialogue/singing
三个生产者都同时 put 两份，各条链路互不抢数据。

### 为什么"一条主题多个生产者"不算冲突

`swapped_frames` 的生产者写的是 `video(M·D)` 与 `avatar(A·S)`，
`converted_audio` 同理。看名字像"双生产者"，实际上是**模式互斥**：
MIRROR 与 AVATAR/SINGING 两条链路**永不共存**（8GB 显存装不下两套模型，`MODE_PROCS` 强制互斥），
同一时刻只有一个生产者在场。切换模式时 `switch_mode` 会清空这几个主题，避免串台。

契约把这件事变成机器可查的规则：

* **同一 mode 下不允许出现两个生产者**（真并发双写必须改用显式分片或加锁）；
* **每个主题至少有一个 mode 让产销同时在场**，否则是"恒死主题"。

## 五、控制面命令（v1.1.0：11 命令）

传输：`rpc_uds_tcp`（Go 编排器 ↔ Python 宿主，JSON-Lines，见 `../control-plane/internal/proto`）。

| 命令 | 参数 | 副作用 |
|---|---|---|
| `start` | `mode` | 拉起全域服务并置位共享 mode |
| `stop` | — | 全停所有服务 |
| `set_mode` | `mode` | 热切换：先停旧链路释放显存，再起新链路，最后改共享 mode |
| `set_profile` | `profile: private\|public` | 热切换人格面具（与 mode 正交）：只改共享 profile，记忆层不重建；public 仅读 shareable 记忆 |
| `set_model` | — | 当前仅记录日志（8GB 显存下重建进程比权重热替更可靠） |
| `set_pitch` | `value:int` | 写共享 pitch（RVC / singing 变调） |
| `set_buffer` | `ms:int` | 写共享 buffer_ms（同步缓冲深度） |
| `mute` | `value:bool` | 写共享 mute |
| `submit_song` | `track: SongTrack` | 委托给 svc.singing：歌词+旋律 → SVC/SVS → 音频入 converted_audio + fan-out 到 converted_audio_mouth |
| `stop_song` | — | 取消当前 singing 合成任务，清 singing 进程队列 |
| `set_singing_engine` | `engine` | 需要重建 singing 进程才能生效；8GB 下建议重启而非热替 |

`set_mode` 曾缺席 `libs/packets.py` 的 `VALID_CMDS`，但 `Supervisor.send` 一直在处理它——
已补齐，契约与代码现在一致。唱歌三命令（`submit_song`/`stop_song`/`set_singing_engine`）
随 SINGING/DUET 模式加入；Go 侧 mode 白名单曾因此漂移（只改了 Python 侧），已修。

## 六、降级策略

| 策略 | 含义 |
|---|---|
| `fatal` | 全停并上报。该服务承载不可替代的职责（时钟 / 设备 / 输出），缺失即无法出流。 |
| `degrade_video` | 停用视频模型进程，直通上游原始帧（画面回到未处理态），音频链路照常。 |
| `degrade_audio` | 停用音频模型进程，直通原声；必要时置 mute。视频链路照常。 |

> 当前实现仍是"任一服务退出即全停"（`Supervisor.monitor_loop`）。
> 上表是**目标语义**，尚未落地：模型面改为可降级，数据面保持 fatal。
> 这与 Go 编排迁移是两件事——降级能力可以独立实现，不必等 P1。

## 七、怎么用

```bash
# 1) 人读：本文件
# 2) Python 校验（含与现有代码的防漂移比对）
python -m pytest tests/test_contracts.py -q

# 3) Go 校验（与 Python 等价，启动前门禁）
cd orchestrator && go test ./internal/contracts/    # 注意 -count=1 绕过缓存
go run ./cmd/ldtflow --root .. --dry-run             # 注册表非法则拒绝启动
```

## 八、防漂移机制

契约一旦与代码脱节就退化成文档，所以有三道闸：

| 闸 | 位置 | 拦什么 |
|---|---|---|
| 启动门禁 | `../control-plane/cmd/ldtflow/main.go` | 注册表非法 → 拒绝启动（`--contracts` 可指定路径） |
| 跨语言等价校验 | `libs/contracts.py` 与 `../control-plane/internal/contracts/contracts.go` | 两侧必须拒绝同一批非法注册表 |
| 与代码比对 | `tests/test_contracts.py`（Python）/ `internal/contracts/contracts_test.go`（Go） | 主题/容量对齐 `QUEUE_SIZES`；模式标注对齐 `MODE_PROCS`；`impl` 路径对齐 `supervisor._spec` 真正加载的模块 |

**人读版（本文件）没有闸，只能靠纪律**：改 `contracts/services.json` 的同一笔提交里
同步改本文件——计数（服务数/主题数/命令数）、模式标注、新命令行，一个都不能少。
（2026-10-25 教训：svc.api 补录与唱歌三命令两次演进都只改了 JSON，本文件漂移了三天，
Go 侧测试的服务计数也停在 12 无人发现——直到 C 项工程齐盘点才抓出来。）

改契约的正确流程：改 `contracts/services.json` + 同步本文件 → 跑 Python/Go 两侧测试
（Go 记得 `-count=1`）→ 再动实现。
