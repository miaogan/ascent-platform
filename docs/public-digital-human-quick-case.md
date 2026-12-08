# 公开数字人快速案例

公开 `/demo` 路由使用绿色资产和自托管 Kokoro 音色，构成小规模端到端案例：

`start -> original avatar -> original persona -> text reply -> self-hosted Kokoro
TTS -> audio-amplitude mouth/expression drive -> rendered page`

它有意独立于导入的 Live2D 角色、人物肖像、声音参考、Wav2Lip 权重/示例和旧演示
后端。

浏览器语音合成不是降级方案。自托管服务、模型、音色、设备探测或请求超时失败时，
`/demo` 报告 `CAPABILITY_UNAVAILABLE`，只保留文本和形象路径。

## 音色选择

- 模型：`hexgrad/Kokoro-82M-v1.1-zh`，发布版本 `v1.1-zh`
- 模型与音色许可证：Apache-2.0
- 音色：`zf_001`
- 运行时：`kokoro==0.9.4` 加 `misaki[zh]==0.9.4`
- 模型 SHA-256：
  `b1d8410fa44dfb5c15471fd6c4225ea6b4e9ac7fa03c98e8bea47a9928476e2b`
- 音色包 SHA-256：
  `9bdc9a87e13e9bb1ea3e7803259c2ecbfebaeeb2ff80b5d0c76df1a464c1c962`

模型卡声明中文训练数据由 LongMaoData 宽松授权，发布模型使用 Apache-2.0。代码、
检查点和音色包分别记录在 `assets/kokoro-model-lock.json`、
`assets/kokoro-voice-zf-001.json` 和
`assets/evidence/kokoro-model-provenance.md`。这是工程来源检查，不是法律意见，
也不保证第三方不会提出主张。

## 全新检出运行

前置条件：TTS 环境使用 Python 3.11，Node.js 18 或更新版本，以及支持 Web Audio 的
浏览器。

在 `alt-cunningham/ldt-mvp` 中配置纯 CPU TTS：

```powershell
scripts\setup_tts_cpu.bat
scripts\serve_kokoro.bat --device cpu --warm
```

如果已有 CUDA 运行时，先安装匹配的 PyTorch CUDA wheel，再安装其余包，然后运行
`scripts\serve_kokoro.bat --device cuda`。首次启动会下载约 350 MB 模型和音色数据。
之后可用 `--offline --check-only` 验证固定检查点存在且 SHA-256 匹配。

在另一个终端运行：

```powershell
cd alt-cunningham/ldt-mvp-desktop
npm ci
npm test
npm run dev
```

打开 Vite 输出的 URL 并进入 `/demo`。选择建议提示词或输入原创文本。页面显示生成的
文本，向自托管 Kokoro 服务请求 WAV，并根据真实音频振幅驱动嘴部和表情状态。

执行生产式静态检查：

```powershell
npm run build
npm run preview
```

Vite 和 preview 都把 `/tts` 代理到 `http://127.0.0.1:9881`。可通过
`LDT_TTS_TARGET` 覆盖目标。独立托管的静态构建必须把 TTS 服务放在同一来源，或设置
`VITE_TTS_BASE_URL` 并在服务上显式允许该浏览器来源。

服务提供 `GET /capabilities`、`GET /health`、`GET /voices` 和 OpenAI 兼容的
`POST /audio/speech`。它会校验检查点 SHA-256，报告 CPU/CUDA 能力，拒绝未知音色，
把输入限制在 500 字符以内，并执行合成超时限制。

## 显式本地对比

公开构建不得加载被排除的角色或媒体文件。本地运维方只有完成以下步骤后，才能使用
`VITE_LDT_PROFILE=local` 构建：

1. 确认本地文件权利；
2. 把文件放在被忽略的本地路径；
3. 接受构建、截图、录音和输出仅限本地；
4. 确认 UI 和日志把材料标记为“仅本地验证”。

依赖旧后端的演示路由只在该显式本地配置下通过 `/demo/live` 提供。公开构建在该路由
显示拒绝页面。

## 音色边界

公开案例要求自托管 Kokoro 服务，并使用模型提供的 `zf_001` 音色。它不声称真实人物
身份或声音克隆。模型和音色二进制由运维方下载并排除在仓库外；公开内容只包含来源、
发布版本、许可证、SHA-256 和运行时锁。

| 条件 | 结果 |
| --- | --- |
| TTS 服务不可达 | `CAPABILITY_UNAVAILABLE`；不使用浏览器语音降级 |
| `--offline` 模式未下载模型 | `MODEL_NOT_INSTALLED` |
| 检查点或 `zf_001` 音色哈希不匹配 | `MODEL_MISMATCH` / `VOICE_MISMATCH`；服务拒绝启动 |
| 请求的 CUDA 不可用 | `CAPABILITY_UNAVAILABLE`，并给出 CPU/GPU 诊断 |
| 未知音色 | `UNKNOWN_VOICE`；不静默替换 |
| 空、超长或无效输入 | `INVALID_INPUT` |
| 合成超时 | `TTS_TIMEOUT`；不返回成功或降级状态 |
| 成功响应正文不是音频 | `SYNTHESIS_FAILED` |

## 验证

```powershell
python scripts/check-assets.py
python -m pytest tests/test_asset_gate.py -q
python -m pytest alt-cunningham/ldt-mvp/tests/test_tts_kokoro.py -q
cd alt-cunningham/ldt-mvp-desktop
npm test
npm run build
```

资产门禁拒绝：

- 受跟踪公开树中的红色/黄色资产；
- 缺少护照字段或证据；
- 资产与证据哈希不匹配；
- 无有效例外的未知许可证；
- 受限本地路径或准确标记为仅本地文件的哈希；
- 公开快速案例引用受限令牌；
- 缺失或过期署名。

这是工程控制，不是法律意见，也不保证第三方不会提出主张。

完整高可用、NexusFlow 语音资产、人格演化和无头浏览器回归路径见
[数字人集成回归](integration-regression.md)。

## 本地验证证据

2026-12-04 在开发机器验证：

- 离线能力检查：CPU、PyTorch `2.15.0+cpu`、75 个音色；模型和 `zf_001` 音色的
  SHA-256 与锁文件匹配。
- 直接 HTTP 中文合成：24 kHz 单声道 WAV，2.625 秒，126,044 字节，非静音
  （`rms=0.0472`、`peak=8063`）。
- Vite preview `/demo`：HTTP 200。
- Vite `/tts/capabilities` 代理：健康，`zf_001`，CPU，离线。
- Vite `/tts/audio/speech` 代理：HTTP 200，`audio/wav`，有效 `RIFF` 响应。
- 安装 `en_core_web_sm` 后，使用 `--synth` 的中文和混合中英文探针均通过 TTS 环境
  自检。
