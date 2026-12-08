# 本地 faster-whisper ASR

服务启动时加载一个 CTranslate2 模型，并提供 OpenAI 兼容的
`POST /v1/audio/transcriptions`。仓库不包含模型权重；本地模型目录以只读方式挂载。

## 模型契约

- 来源仓库：`deepdml/faster-whisper-large-v3-turbo-ct2`
- 本地模型名：`large-v3-turbo`
- 必需文件：`config.json`、`model.bin`、`tokenizer.json`、`vocabulary.json`
- ERIS-18 验证所用 `model.bin` 大小：`1617884929` 字节
- ERIS-18 验证所用 `model.bin` SHA-256：
  `e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da`
- 受跟踪的 [`MODEL-MANIFEST.sha256`](MODEL-MANIFEST.sha256) 记录准确的元数据/
  tokenizer 文件，但不发布权重。
- 服务在加载前校验摘要，不匹配时拒绝启动。

模型约 1.55 GiB，有意排除在 Git 和 Docker 构建上下文之外。

## API

`POST /v1/audio/transcriptions` 接受 multipart 字段：

- `file`（必需）
- `model`（可选；默认使用挂载模型）
- `language`（可选，例如 `zh`）
- `prompt`（可选初始提示词）
- `response_format`：`json`、`verbose_json` 或 `text`

JSON 响应包含 `text`、`language`、`duration`、`model`、`device`、
`compute_type`、`processing_ms`、`queue_ms` 和校验后的模型摘要。空、过短、损坏
或无人声音频显式失败，绝不返回伪造的空成功。

`GET /healthz` 和 `GET /readyz` 报告已加载模型、解析设备、计算类型、队列容量、
活动请求和等待请求。

## 本地运行

在仓库根目录运行：

```powershell
$service = "nexus-flow/services/faster-whisper"
uv venv --python 3.11 "$service/.venv"
uv pip install --python "$service/.venv/Scripts/python.exe" -r "$service/requirements.txt"
$env:WHISPER_MODEL_DIR = (Resolve-Path "alt-cunningham/ldt-mvp/models/asr/large-v3-turbo")
$env:WHISPER_DEVICE = "auto"
$env:WHISPER_COMPUTE_TYPE = "auto"
& "$service/.venv/Scripts/python.exe" -m app.preflight --model-dir $env:WHISPER_MODEL_DIR --load
Push-Location $service
& ".venv/Scripts/python.exe" -m app.server
Pop-Location
```

`WHISPER_DEVICE=auto` 在 CTranslate2 检测到设备时使用 CUDA，否则使用 CPU。显式
`WHISPER_DEVICE=cuda` 在 CUDA 缺失时预检失败，不会把 CPU 运行报告为 GPU。支持
CPU 推理，但 `large-v3-turbo` 在 CPU 上会明显更慢。

## 限制与错误

- `WHISPER_MAX_CONCURRENCY` 默认 `1`。
- `WHISPER_MAX_PENDING` 默认 `4`；队列满时返回
  `SPEECH_CAPACITY_EXCEEDED`.
- `WHISPER_QUEUE_TIMEOUT_SECONDS` 默认 `10`。
- `WHISPER_REQUEST_TIMEOUT_SECONDS` 默认 `120`。
- `WHISPER_MAX_UPLOAD_BYTES` 默认 50 MiB。
- `WHISPER_MIN_AUDIO_SECONDS` 默认 `0.10`。
- VAD 和无人声过滤默认开启。

模型/配置失败返回 `CAPABILITY_UNAVAILABLE`，无效音频返回
`INVALID_SPEECH_REQUEST`。队列、上传边界和单一挂载模型共同限制请求相关内存。

推理库无法强制取消已经执行的 CTranslate2 调用。超时请求报告为
`CAPABILITY_UNAVAILABLE`，模型调用返回前槽位仍被占用，从而防止不可观察的超时请求
突破配置并发。需要强制取消时应使用带 supervisor 的独立 Worker 进程。
