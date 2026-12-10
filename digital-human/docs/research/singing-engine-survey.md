# 唱歌引擎方案调研：别自己造轮子

> 调研日期：2026-10-22 ｜ 触发：v0.6「会唱歌」排期前，先确认市面上的成熟方案，
> 避免在 `svc_rvc_sing.py` 里手写 F0 提取 + infer 接线（那是重复造轮子）。
>
> **结论先行**：抽象层（`BaseSingingEngine` 统一接口 + 降级）保留，**引擎内核整个换掉**。
> 首选 **SoulX-Singer**（2026-02 开源，Apache-2.0，零样本，SVC+SVS 一体，<8GB 显存）；
> 备选/离线高质量路线用 **RVC WebUI**（一键整合包，10 分钟录音出模型）。
> `so-vits-svc` 训练太重、`Fish-Speech` 唱歌非主线，均降级为备选。

---

## 1. 两条技术路线（先分清，别混用）

| | SVC 歌声转换 | SVS 歌声合成 |
|---|---|---|
| 输入 | 一段别人/自己唱的**音频** | 歌词 + 旋律（MIDI / F0 曲线） |
| 输出 | 你的音色唱同一首 | 你的音色唱这首歌 |
| 训练 | SVC 传统上要训练（RVC 10~30min） | 零样本只要一段参考音 |
| 适合 | "把这首歌唱成我的声音" | "给词谱直接生成" |
| 本项目对应 | DUET / 翻唱 | 挂机出歌 |

> Ming-3.0 / CosyVoice 这类 **TTS 做不到带旋律的唱**（ming-3.0-evaluation §风险三
> 已论证）。TTS 在唱歌链路里只能生成念白/和声，核心投入必须在 SVC/SVS。

---

## 2. 候选方案对比（2026 年现状）

| 方案 | 路线 | 零样本 | 中文 | 显存 | 许可 | 实时 | 评价 |
|---|---|---|---|---|---|---|---|
| **SoulX-Singer** | SVC+SVS 一体 | ✅ 原生 | ✅ 普/粤/英 | **<8GB**(bf16) | **Apache-2.0** | ❌ 离线(1~10×) | 2026 拐点之作 |
| **RVC WebUI** | SVC | ⚠️ 需训练(10min) | ✅ | 4~6GB | MIT | ✅ 40~50ms(3060) | 实时变声首选 |
| so-vits-svc | SVC | ⚠️ 需训练(1~3天) | ✅ | ≥12GB | MIT | ⚠️ 需加速 | 音质天花板但太重 |
| Fish-Speech | TTS 兼唱歌 | ✅ | ✅ | 6GB+ | Apache(权重NC) | ❌ | 唱歌非主线，权重非商用 |
| DiffSinger / NNSVS | SVS | ❌ 需训练 | ✅ | 高 | 各异 | ❌ | 需训练+调参，门槛高 |
| Ming-3.0-tts | TTS | ✅ | ✅ | 3GB | MIT | ❌ | 唱歌做不到，仅念白 |

> **2026-12-10 实测校正**：上表「实时」列的 SoulX `1~10×` 与实测差一个数量级——
> RTX 4070 Laptop 上合成 30 秒用了 123.6 秒，**只有 0.24× 实时**；RVC 同样素材
> 1.2× 实时，快 5 倍。另外 SoulX 会**抹平参考音色的声线特色**（像 prompt 仅 0.174，
> RVC 是 0.410），RVC 则**高音缺失**（8–12 kHz 能量只剩 target 的 1/7）。
> 完整数据见[唱歌引擎实测](../evidence/backend-runtime/singing-engine-bench.md)。

### 2.1 首选：SoulX-Singer（Soul AI Lab，2026-02）

**为什么是它**——一个模型同时覆盖了本项目 SVC 和 SVS 两条路线，且零样本：

- **零样本唱歌克隆**：30 秒参考音即可，**不用训练**（对比 RVC 要 10~30min、
  so-vits-svc 要 1~3 天）。正好绕开"先录 30min 干声 + 云端训练"这个最大卡点。
- **SVC + SVS 双模**：既能"音频进→转换出"（SVC 翻唱），也能"歌词+MIDI 进→
  生成出"（SVS 出歌）。当前 `svc_rvc_sing` / `svs_fishspeech` 两个占位能合并成一个引擎。
- **MIDI / F0 双控制**：score-conditioned（MIDI 逐音符）是 2026 文献里跟谱最严的
  （note-timing IOU 0.63、raw pitch acc 0.77，五系统第一），正好喂给口型同步要的
  精确时间轴。
- **中文 + <8GB + Apache-2.0**：42000 小时中/英/粤训练；bf16 下 RTX 3060 即可跑；
  许可可商用，无 Fish-Speech 的非商用权重坑。
- 自带 WebUI + MIDI 编辑器 + 预处理管线（人声分离/转录/对齐），HuggingFace 有 demo。

**代价 / 风险**：
- **非实时**：当前是全序列离线推理（约 1~10× 实时速度），不能直接做直播实时变声。
  → 适合"离线出歌再播"，不适合"边唱边转"。要实时用 RVC（见 2.2）。
  → **2026-12-10 实测：实际只有 0.24× 实时**，比这里的估计慢一个数量级。
- **会抹平参考音色的声线特色**：扩散重新合成会把沙哑、颗粒感这类成分"重画"成
  干净谐波——实测输出谐波占比（0.678）比原始干声（0.596）还高，像 prompt 只有
  0.174，而 RVC 是 0.410。做"像本尊的翻唱"时这是硬伤，见
  [唱歌引擎实测](../evidence/backend-runtime/singing-engine-bench.md)。
- 自动预处理（人声分离/转录/对齐）可能错位，官方建议用 MIDI 编辑器手动校对。
- 只有推理代码，训练代码未公开（但零样本已够用）。

### 2.2 备选 / 实时路线：RVC WebUI

如果哪天要**实时唱歌变声**（DUET 模式边唱边转），SoulX-Singer 的非实时就不够，
回到 RVC——但**用现成的 WebUI 整合包，不要自己接 rvc-python**：

- **一键整合包**（20260718 版）：自带 UVR5 人声分离 + RMVPE/FCPE 音高 + 训练 + 推理
  + 实时变声，全程界面化，不用写一行 F0 代码。
- **10 分钟录音 → 半小时出模型**（3060 12G 约 15~45min 训练），实时变声延迟 40~50ms。
- RTX 3060 12GB 流畅，GTX 1660 6GB 可跑。
- 有 `tools/infer_cli.py` 命令行入口，可挂进本项目管线当后端。

> **这正是"不造轮子"的关键**：`svc_rvc_sing.py` 里那段"手写切片 + 调 infer() +
> rmvpe_sing 提 F0"的 `_STREAM_TODO`，RVC WebUI 整合包全给你做好了，命令行一调就有。

### 2.3 降级为备选

- **so-vits-svc**：音质是开源天花板，但训练要 1~3 天 + ≥12GB 显存 + 调参经验，
  对"快速出歌"本末倒置。只在做专业级翻唱时考虑。
- **Fish-Speech**：TTS 为主、唱歌是附带能力，且模型权重 CC-BY-NC-SA（非商用）。
  本项目已有 CosyVoice 做 TTS，不需要它。

---

## 3. 对 v0.6 的修正建议

**原方案（自己造轮子）**：手写 `svc_rvc_sing.py` 的 infer 接线 + 自己处理干声切片
+ 自己提 F0，C4~C6 估 6.5~7.5 天，且 C4 是最大不确定性。

**新方案（用现成轮子）**：

| 步骤 | 做什么 | 工作量 | 依赖 |
|---|---|---|---|
| S1 | conda 装 SoulX-Singer + 下权重（HF） | 0.5 天 | — |
| S2 | 写 `SoulXSingerEngine` 实现 `BaseSingingEngine` 接口（薄封装，调官方 infer） | 1 天 | S1 |
| S3 | 用你的 30s 参考音（可复用 TTS 那段）零样本出第一首歌，校对对齐 | 0.5 天 | **你录 30s 音** |
| S4 | 接进 SINGING 模式 + 音画同步复用现有 sync_core | 1~1.5 天 | S2 |
| S5 | （可选）实时 DUET：接 RVC WebUI 的 `infer_cli.py` 当后端 | 1.5 天 | 你训 10min 模型 |

**代码侧合计 ≈ 3.5~4.5 天（含可选实时）**，比原 6.5~7.5 天省 3 天左右，
且**消掉了 C4 的最大不确定性**（不再手写推理，调官方管线）。

**给你的素材要求也降了**：从"录 30min 干声 + 云端训练"降到"**录 30 秒参考音**"
（和 TTS 参考音可以是同一段）。要实时 DUET 才需要额外录 10min 训 RVC。

---

## 4. 保留什么、换掉什么

- ✅ **保留**：`BaseSingingEngine` 抽象层 + `build_singing_engine` 降级 +
  `PassthroughSingingEngine` 占位 + `IMPLEMENTED/produces_audio` 假成功防护。
  这层是本项目的工程价值，不换。
- 🔄 **换掉**：`svc_rvc_sing.py`（手写 infer 接线）→ 新增 `soulx_singer.py`
  薄封装官方推理；`svs_fishspeech.py` → 一并由 SoulX-Singer 的 SVS 模式覆盖。
- 🗑️ **删除**：`_STREAM_TODO` 那段手写 F0/infer 计划（被现成管线取代）。

> 抽象层的存在让"换内核"成本很低：新引擎实现同一个 `stream()` 接口即可，
> 服务层、降级、控制面查询全不用动。这正是当初做抽象的意义。

---

## 5. 参考来源

- SoulX-Singer：github.com/Soul-AILab/SoulX-Singer（Apache-2.0，2026-02，42000h 数据）
- 2026 SVS/SVC 横向评测：ai-insight.org/reports/voice-singing-evaluation-2026
  （开源本地部署 1st ACE-Step、2nd DiffSinger、3rd NNSVS；SoulX-Singer 中文 SVS 第一）
- 唱歌模型研究 grounding（2026-09）：SoulX-Singer 是最严跟谱者（IOU 0.63/pitch 0.77）
- RVC WebUI 整合包：20260718 版（UVR5 + RMVPE/FCPE + 训练 + 实时变声一体）
- RVC vs SVC 对比：RVC 90~95% 音质 @ 10% 算力，实时唯一可选；so-vits-svc 音质天花板但训练 1~3 天
