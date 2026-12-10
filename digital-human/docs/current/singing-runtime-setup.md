# 唱歌运行时准备与启用

> 适用：想在 ascent-platform 里真正用上唱歌（SINGING / DUET 模式）。
> 两个引擎的效果对比见
> [唱歌引擎实测](../evidence/backend-runtime/singing-engine-bench.md)。

## 先说结论

**默认装好的 ascent-platform 唱不出声**——两个引擎都会降级成静音占位：

```
engine: passthrough / ready: true / implemented: false / produces_audio: false
hint: 唱歌引擎未就绪 → 输出静音占位
```

好消息是**不会假成功**：有 WARNING 日志，控制面能看到 `produces_audio: false`
和原因。这正是 `engine.py` 里 `IMPLEMENTED` 标志与 `_warn_if_silent` 的用途——
它们就是为了避免"引擎就绪、任务成功、输出一片寂静"这种最难排查的情况。

要唱出声，需要补三样东西。

## 一键准备

```bash
cd digital-human/backend

# 只看现状，不下载任何东西
python scripts/setup_singing_runtime.py --check

# 缺什么补什么（clone 仓库 + 下载权重，约 3GB）
python scripts/setup_singing_runtime.py

# 连人声分离模型一起下（rvc_cover 完整流水线需要，+1.7GB）
python scripts/setup_singing_runtime.py --with-separation

# 已有 RVC 音色模型时登记路径，自检会一并检查
python scripts/setup_singing_runtime.py --rvc-model path/to/me.pth \
    --rvc-index path/to/me.index
```

脚本做四件事：探测 ML 解释器 → clone 两个仓库 → 下载权重 → 逐项自检并给配置指引。
**它不训练 RVC 音色模型**——那个要你自己的声音。

## 需要补的三样

### 1. 第三方仓库（约 1GB 代码）

| 仓库 | 位置 |
|---|---|
| SoulX-Singer | `digital-human/third_party/SoulX-Singer` |
| RVC WebUI | `digital-human/third_party/Retrieval-based-Voice-Conversion-WebUI` |

脚本会自动 clone（`--depth 1`）。手动 clone 也可以，路径必须对——引擎的默认
路径是从 `services/singing/*.py` 往上推三级得到的 `digital-human/third_party/`。

仓库代码和权重都被 `.gitignore` 覆盖，不会误提交。

### 2. 权重（约 3GB，加分离模型 4.7GB）

| 文件 | 大小 | 用途 |
|---|---|---|
| `SoulX-Singer/pretrained_models/SoulX-Singer/model-svc.pt` | 2.79 GB | SoulX SVC 本体 |
| `SoulX-Singer/pretrained_models/SoulX-Singer-Preprocess/rmvpe/rmvpe.pt` | 0.18 GB | F0 提取（**RVC 侧复用同一个文件**，脚本会自动复制） |
| `.../mel-band-roformer-karaoke/*.ckpt` | 1.72 GB | 人声分离（仅 `rvc_cover` 完整流水线需要） |
| `RVC/assets/weights/<你的音色>.pth` + `assets/indices/<你的音色>.index` | ~55 MB | **RVC 音色模型，需自备** |

脚本从 `hf-mirror.com` 下载（国内直连 huggingface.co 常被拦），失败自动换官方源，
支持断点续传。

**RVC 音色模型脚本下不了**，两条路：

- 自己训练：10–30 分钟干净干声 + 训练，素材要求见
  [手机采集 SOP 第 6 节](capture-sop.md)。
- 用现成模型：注意许可。

**索引文件别漏**。缺 `.index` 会退化成纯模型推理，音色明显变差
（引擎默认 `index_rate=0.75`，没索引时这个参数不起作用）。

### 3. ML 解释器

这是最容易踩坑的一处。代码默认找 `.venv-ml`（`libs/pyenv.py`），但：

- **两个引擎的官方 torch 要求不同**：SoulX 锁 2.2.0、RVC 要 2.7.1+cu128。
- `requirements-singing.runtime.txt` 记录过"两者在 torch 2.6.0+cu124 下都能跑"，
  但那是 `.venv-ml` 存在时的结论。
- **`pyenv.py` 已移除 conda 自动回退**，用 conda 必须显式设 `LDT_ML_PYTHON`。

`setup_singing_runtime.py` 会把候选解释器全列出来（含 conda 环境），并给出
两个引擎各自该用哪个。实测可用的组合：

```bash
# SoulX
set LDT_ML_PYTHON=<conda>/envs/soulxsinger/python.exe    # torch 2.2.0+cu121
# RVC
set LDT_ML_PYTHON=<conda>/envs/rvc/python.exe            # torch 2.7.1+cu128
```

两个引擎要**分别**设不同的解释器运行。如果只有一个统一环境（`.venv-ml`，
torch 2.6.x），两个引擎可以共用它。

没有环境时跑 `scripts/setup_ml_env.bat` 建 `.venv-ml`（约 5GB，151 包）。

## 配置

`configs/default.yaml`（本地文件，被 gitignore）的 `singing` 段：

```yaml
singing:
  engine: soulx_singer        # 或 svc_rvc_sing
  soulx_repo: ""              # 留空 = 自动定位 digital-human/third_party/SoulX-Singer
  soulx_prompt_wav: data/consent/prompt_30s.wav   # 30 秒参考音色
  rvc_model: models/rvc/self_sing.pth
  rvc_index: models/rvc/self_sing.index
  f0_method: rmvpe            # 只认 pm | rmvpe | fcpe
  index_rate: 0.75
  rms_mix_rate: 1.0
  protect: 0.33
  pitch: 0
```

> **注意 `f0_method`**：RVC 推理只支持 `pm` / `rmvpe` / `fcpe`，传其他值会
> `raise ValueError`（`infer/vc/pipeline.py`）。配置示例曾写
> `rmvpe_sing | harvest | crepe`——**三个候选值全部无效**。
> 2026-12-10 已修正示例，并由 `SingingService` 加白名单兜底（无效值回落
> `rmvpe` 并告警），所以旧配置不会崩。

自检：

```bash
python scripts/check_singing_env.py
```

它会一次性查完解释器、torch/CUDA、三方包、权重、三个入口 import。

## 选哪个引擎

| | SoulX-Singer | RVC |
|---|---|---|
| 零样本 | ✅ 30 秒参考音即可 | ❌ 要训练模型 |
| 旋律保持 | ✅ ±1 半音内 87.2% | ⚠️ 47.7%（指标存疑） |
| 声线特色 | ❌ 被抹平（像 prompt 0.174） | ✅ 保留（0.410） |
| 高频 | ✅ 保留较好 | ❌ 8–12 kHz 只剩 1/7 |
| 速度 | ❌ 0.24x 实时 | ✅ 1.2x 实时 |
| 输出电平 | ❌ 削顶（未做峰值限制） | ✅ 不削顶 |

- **要"像本尊"** → RVC，保住声线特色，代价是高音和电音，需要
  `rvc_cover.py` 的后处理链（低通柔化 + 噪声门 + 响度对齐）。
- **要"干净稳定"** → SoulX，旋律准、谐波干净，代价是音色被抹平、慢 5 倍。
- **要实时**（DUET 边唱边转）→ 只能 RVC，SoulX 是整段离线扩散，做不到流式。

完整数据见[唱歌引擎实测](../evidence/backend-runtime/singing-engine-bench.md)。

## 排障

| 现象 | 原因 | 处理 |
|---|---|---|
| 唱了没声，日志有 `降级 passthrough` | 仓库 / 解释器 / 权重缺一样 | 跑 `setup_singing_runtime.py --check` 看缺什么 |
| `SoulX-Singer 仓库不存在` | 路径不对 | 仓库要在 `digital-human/third_party/`，不是仓库根 |
| `ML 解释器未找到` | `.venv-ml` 不存在且没设 `LDT_ML_PYTHON` | 设环境变量或跑 `setup_ml_env.bat` |
| `Unsupported F0 method` | `f0_method` 传了无效值 | 改成 `pm` / `rmvpe` / `fcpe`（新版本会自动兜底） |
| RVC 音色不像 | 缺 `.index` 索引 | 补上，`index_rate` 才会生效 |
| SoulX 输出削顶 | 引擎没做峰值限制 | 走 `rvc_cover.py` 的响度对齐，或在下游加限幅 |
| API 返回 `queued` 但没唱 | 设计如此 | 唱歌是多进程，API 只做点歌排队，合成由 `supervisor` 进程接管 |

## 已知缺口

- `SoulXSingerEngine.stream()` 直出**不做峰值限制**，写 PCM_16 会削顶
  （实测 410 采样 / 0.057%）。`rvc_cover.py` 流水线有响度对齐，但引擎直出没有。
- RVC 引擎直出**高音缺失 + 2–4 kHz 异常**，需要后处理链修正。
- 当前只接了 SoulX 的 **SVC** 分支，SVS（歌词 + 旋律进、歌声出）未接。
- 两个引擎要不同 torch 版本，**无法在同一个进程里同时加载**。
