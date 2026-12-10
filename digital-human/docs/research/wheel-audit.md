# 自造轮子排查：哪些该换、哪些是合理胶水

> 排查日期：2026-10-22 ｜ 范围：libs/ + services/ 全部自写模块（约 1.4 万行）。
> 判据：**有没有成熟开源方案能做同一件事，且换了之后更省/更好**。
> 与唱歌引擎调研（singing-engine-survey.md）同一思路：保留项目特定的抽象与
> 编排，换掉"重新实现已有算法"的内核。

---

## 0. 结论速览

| 模块 | 现状 | 判定 | 动作 |
|---|---|---|---|
| `services/singing/*` 内核 | 手写 F0 + infer 接线 | ❌ **造轮子** | 换 SoulX-Singer（见 singing-engine-survey.md） |
| `libs/expression.py` PCM 变调/变速 | 自实现廉价相位无关 pitch/rate | ⚠️ **可换** | 换 pyrubberband（保共振峰，音质升级） |
| `libs/viseme.py` 口型 | 文本 G2P + 字数分摊时间轴 | ⚠️ **录播可换** | 录播接 Rhubarb Lip Sync；直播保留现状 |
| 其余 libs/services | 项目特定编排/胶水 | ✅ 合理自写 | 不动 |

---

## 1. 已确认要换：唱歌引擎内核

见 [singing-engine-survey.md](singing-engine-survey.md)。`svc_rvc_sing.py` 的
手写推理接线是典型造轮子，改用 SoulX-Singer 现成管线，省 3 天 + 消掉最大风险。

---

## 2. 建议换：`libs/expression.py` 的 PCM 韵律处理

**现状**：`apply_prosody` 在 float32 PCM 上自实现"增益 + 变速 + 变调"，docstring
自己写明是"**廉价相位无关实现，不保共振峰**"。这是 CosyVoice 不吃 pitch/energy 时
的兜底——情绪（开心/生气）要靠它在 PCM 上落。

**问题**：变调不保共振峰 = 声音会"花栗鼠化"（升调变尖细、降调变闷），情绪的
"音高变化"会被听成"音色变了"。这正是保共振峰算法要解决的问题。

**市面方案**：
- **pyrubberband**（Rubber Band 库的 Python 封装）：业界 DAW 级变速变调，
  保共振峰 + 瞬态保护，质量远好于相位无关重采样。需装 rubberband-cli。
- librosa `pitch_shift`/`time_stretch`（相位声码器）：比当前自实现好，但
  辅音可能有相位感，且极端比例仍失真。

**建议**：兜底路径换 **pyrubberband**。注意它是**离线**处理（subprocess 调
rubberband 二进制），只适用于"整段合成后一次性下发"的场景（CosyVoice 正是
`stream=False` 整段出，匹配）；不适用于逐块实时流。

**优先级**：中。情绪音色失真目前被"语速变化"掩盖，升级是质量改进而非修 bug。

---

## 3. 分场景：口型 `libs/viseme.py`

**现状**：文本驱动 viseme——pypinyin 做 G2P，音素按"字数占比"分摊到总时长，
30ms 交叉淡变。docstring 明确论证了**为什么不用 forced alignment**（音频→音素
对齐会把口型绑死在音频上，合成兜底失效、换 TTS 引擎要重调）。

**这个论证是对的**——直播/实时场景下，没有音频时也要能张口（合成兜底），
文本驱动是合理选择。**不算造轮子**。

**但录播场景有更优解**：**Rhubarb Lip Sync**（MIT，DanielSWolf）是 2D 口型
生成的事实标准——吃音频、输出带时间戳的标准口型标记（A~F/X 六~九口型，
Hanna-Barbera 体系），CPU 就能跑，可直接喂给 Live2D/VRM。精度高于"字数分摊"。

**建议**：
- **直播/实时**：保留当前文本 viseme（零依赖、合成兜底可用）。
- **录播/高质量出片**：加一个 Rhubarb 适配器，把它的 JSON 输出映射到本项目
  五元组口型。这是"分场景选工具"，不是替换。

**优先级**：低。当前口型已能用（viseme 音素驱动已接），Rhubarb 是录播增强。

---

## 4. 判定为合理自写（不动）

以下模块逐个看过职责与 docstring 论证，都是**项目特定编排/胶水**，没有现成
方案能直接替，或替换收益为负：

| 模块 | 职责 | 为什么合理 |
|---|---|---|
| `libs/sync_core.py` | 音频主时钟 + 双向漂移补偿 | 同步策略是本项目实测调出来的（14.1/14.2 修订），无现成库 |
| `libs/speech_timeline.py` | 按"播放时刻"采样音频 | 口型同步的根，项目特定 |
| `libs/lipsync.py` | 音频/文本→驱动量（attack/release 不对称） | 虚拟主播驱动量生成，贴合前端协议 |
| `libs/queues.py` | 有界队列 + 丢旧帧 | 跨进程策略是 A-0 修出来的，标准 Queue 不满足 |
| `libs/contracts.py` | 服务契约注册表（Go/Python 事实源） | 项目自定义契约，无替代品 |
| `libs/cortex.py` / `backends.py` | LLM 编排 + 多级降级链 | 调的是各家 API，降级策略是实测定的 |
| `libs/memory.py` / `persona.py` / `reflect.py` | 三层记忆 / 人格 / 反思 | 人格内核是本项目的核心差异化，本就该自写 |
| `libs/face_roi.py` | 嘴部 ROI 定位（InsightFace 106 点） | 已是用 InsightFace 现成检测，只是包一层缓存/坐标约定 |
| `libs/vtuber2d.py` | 驱动帧→Live2D 风格参数 | 前端协议映射，项目特定 |
| `libs/perception.py` / `ghost_agent.py` / `event_bus.py` / `mixer.py` / `tools.py` | 感知 / agent 编排 / 事件总线 / 混音 / 工具 | 都是项目特定编排胶水 |

> **2026-12-10 复核**：上表只有一行失效——`libs/contracts.py` 已随 Web-only 收敛
> 删除（连同 `backend/contracts/services.json` 与 Go/Python 跨语言条款），其余模块
> 都在。契约删除的历史与替代见 [Go 编排迁移决策](go-orchestration-decision.md)。

**共同特征**：它们要么调外部模型/API（InsightFace、LLM、Whisper），要么实现
本项目自定义的协议/策略，要么是有测试兜底的核心差异化。**真正"重新实现已有
算法"的只有 §1、§2、§3 三处。**

---

## 5. 行动清单

| 优先级 | 动作 | 对应版本 |
|---|---|---|
| 高 | 唱歌内核换 SoulX-Singer | v0.6（历史计划项） |
| 中 | `apply_prosody` 兜底换 pyrubberband（保共振峰） | v0.3 体验顺 |
| 低 | 录播口型加 Rhubarb Lip Sync 适配器 | v0.5 工程齐 / 长期 |

> 原则不变：**抽象与编排留着，算法内核用现成**。三处都符合——抽象层不动，
> 只把"重新实现的算法"换成维护更好的开源库。
