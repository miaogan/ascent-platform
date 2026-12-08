# 本地 faster-whisper ASR 与 TTS→ASR 闭环

本页描述 ERIS-18 的真实模型运行方式。模型权重、测试 WAV、虚拟环境和运行日志
均不进入 Git。`speech-service` 只持有内部服务令牌；ASR/TTS 地址分别配置：

```dotenv
SPEECH_ASR_BASE_URL=http://127.0.0.1:9900/v1
SPEECH_TTS_BASE_URL=http://127.0.0.1:9881/v1
SPEECH_ASR_MODEL=large-v3-turbo
SPEECH_TTS_MODEL=kokoro
```

## 模型和运行前置

- ASR 来源：`deepdml/faster-whisper-large-v3-turbo-ct2`
- 模型目录必须包含 `config.json`、`model.bin`、`tokenizer.json`、
  `vocabulary.json`
- 本任务使用的 `model.bin`：`1617884929` bytes
- 本任务使用的 SHA-256：
  `e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da`
- 完整配置/分词文件摘要见
  [`nexus-flow/services/faster-whisper/MODEL-MANIFEST.sha256`](../services/faster-whisper/MODEL-MANIFEST.sha256)
- TTS 来源：`hexgrad/Kokoro-82M-v1.1-zh`，中文音色使用 `zf_*` / `zm_*`
- ASR 服务使用 `ctranslate2.get_cuda_device_count()` 探测 CUDA
- `WHISPER_DEVICE=auto` 有 CUDA 时使用 GPU，否则明确使用 CPU 和 `int8`
- `WHISPER_DEVICE=cuda` 在 CUDA 不可用时启动失败，不会伪装成 GPU

CPU 可以运行，但 `large-v3-turbo` 的 CPU 延迟和内存占用明显高于 GPU，不能把
本机 CPU 实测写成生产 GPU 容量。

## 从仓库根目录启动 ASR

先创建一个独立 Python 3.11 环境，避免污染系统 Python：

```powershell
$service = "nexus-flow/services/faster-whisper"
uv venv --python 3.11 "$service/.venv"
uv pip install --python "$service/.venv/Scripts/python.exe" -r "$service/requirements.txt"
$env:WHISPER_MODEL_DIR = (Resolve-Path "alt-cunningham/ldt-mvp/models/asr/large-v3-turbo")
$env:WHISPER_DEVICE = "auto"
$env:WHISPER_COMPUTE_TYPE = "auto"
Push-Location $service
& ".venv/Scripts/python.exe" -m app.preflight --model-dir $env:WHISPER_MODEL_DIR --load
& ".venv/Scripts/python.exe" -m app.server
```

健康检查：

```powershell
Invoke-RestMethod http://127.0.0.1:9900/readyz
```

响应应包含 `ready: true`、真实 `device`、`compute_type`、模型摘要、容量和当前队列。

## 启动 Kokoro TTS

Kokoro 可继续使用已有本地环境和脚本：

```powershell
Push-Location "alt-cunningham/ldt-mvp"
& ".venv-ml/Scripts/python.exe" "scripts/serve_kokoro.py" --port 9881 --warm
```

服务只绑定 `127.0.0.1`。容器内部使用时必须显式传 `--host 0.0.0.0
--allow-network`，且 Compose 不发布该端口；非回环绑定默认仍然拒绝。

## Compose 模式

先把模型目录和 Hugging Face 缓存根目录设置为本机路径：

```powershell
$env:SPEECH_ASR_MODEL_HOST_DIR = (Resolve-Path "alt-cunningham/ldt-mvp/models/asr/large-v3-turbo")
$env:SPEECH_KOKORO_HF_CACHE_HOST_DIR = (Resolve-Path "$env:USERPROFILE/.cache/huggingface")
```

再从 `nexus-flow/deploy` 启动：

```powershell
docker compose `
  -f docker-compose.yml `
  -f docker-compose.speech-local.yml `
  --profile speech-local `
  up -d --build
```

overlay 把 `speech-service` 分别指向 `faster-whisper:9900` 和
`kokoro-tts:9881`。模型目录只读挂载，服务端口不发布到宿主机。镜像默认 CPU
torch；GPU 容器需要按目标 CUDA 版本构建，不能用 Compose 配置推断 GPU 成功。

### Compose GPU 模式

GPU overlay 会把 faster-whisper 和 Kokoro 都构建到 PyTorch CUDA/cuDNN 运行时。
两个容器都声明 `gpus: all`，但只有模型真正装载、Kokoro
预热完成且健康检查报告 `device=cuda` 才算启动成功：

```powershell
$env:WHISPER_DEVICE = "cuda"
$env:WHISPER_COMPUTE_TYPE = "int8_float16"
docker compose `
  -f docker-compose.yml `
  -f docker-compose.speech-local.yml `
  -f docker-compose.speech-gpu.yml `
  --profile speech-local `
  up -d --build faster-whisper kokoro-tts
```

默认底座是 CUDA 12.4。若换成只带 CUDA 13 的自定义底座，需同时设置
`WHISPER_INSTALL_CUDA12_RUNTIME=1`，让 CTranslate2 获得 `libcublas.so.12` 与
cuDNN 9；否则模型可以在启动时看见 GPU，但首次推理会明确失败。

预检：

```powershell
docker compose `
  -f docker-compose.yml `
  -f docker-compose.speech-local.yml `
  -f docker-compose.speech-gpu.yml `
  --profile speech-local ps faster-whisper kokoro-tts
docker compose `
  -f docker-compose.yml `
  -f docker-compose.speech-local.yml `
  -f docker-compose.speech-gpu.yml `
  --profile speech-local exec -T faster-whisper `
  python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9900/readyz').read().decode())"
docker compose `
  -f docker-compose.yml `
  -f docker-compose.speech-local.yml `
  -f docker-compose.speech-gpu.yml `
  --profile speech-local exec -T kokoro-tts `
  python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9881/health').read().decode())"
```

ASR `/readyz` 必须返回 `"device":"cuda"`，Kokoro `/health` 必须返回
`"device":"cuda"` 且 `loaded` 包含中文 `z` 管道。宿主机没有 NVIDIA runtime、
容器看不到 GPU，或 CUDA/cuDNN 动态库缺失时，容器会启动失败，不会回退到 CPU。

## 直接 HTTP 闭环

两个服务健康后，从仓库根目录执行：

```powershell
python nexus-flow/scripts/speech_e2e.py `
  --tts-url http://127.0.0.1:9881/v1 `
  --asr-url http://127.0.0.1:9900/v1 `
  --expect 天气 `
  --expect 语音
```

GPU Compose 或其他 CUDA provider 上运行时，可把设备值设为必需条件：

```powershell
python nexus-flow/scripts/speech_e2e.py `
  --tts-url http://127.0.0.1:9881/v1 `
  --asr-url http://127.0.0.1:9900/v1 `
  --expect 天气 `
  --expect 语音 `
  --expect-tts-device cuda `
  --expect-asr-device cuda
```

脚本会合成中文 WAV，检查文件非静音，再调用 `/v1/audio/transcriptions`，输出：

- 输入文本
- WAV 时长、字节数和 SHA-256
- ASR 文本、语言、模型、设备、推理耗时
- 关键词断言结果

Whisper 对简体中文可能返回繁体字。闭环验收按规范化后的语义核对，不要求逐字
或标点完全一致。

默认不保留 WAV；需要人工试听时显式加 `--write-wav <path>`，复核后删除。

## NexusFlow 节点闭环

启动两个真实 provider 后，在 `nexus-flow/backend` 运行：

```powershell
$env:SPEECH_REAL_E2E = "1"
$env:SPEECH_REAL_ASR_BASE_URL = "http://127.0.0.1:9900/v1"
$env:SPEECH_REAL_TTS_BASE_URL = "http://127.0.0.1:9881/v1"
go test -v ./internal/workflow -run TestRealLocalSpeechTTSASRRoundTrip
```

测试经过 `TTSNode -> speech-service -> Kokoro`，生成新的 `asset_id`，再经过
`ASRNode -> speech-service -> faster-whisper`。DAG 输入、上下文和输出只包含
`asset_id` 与文本/元数据，不包含音频 base64。未设置 `SPEECH_REAL_E2E=1` 时测试
显示 skip；skip 不能作为真实模型通过证据。

## 队列、超时和内存边界

- `WHISPER_MAX_CONCURRENCY=1`：同时占用的模型槽位
- `WHISPER_MAX_PENDING=4`：最多等待请求数，满队列返回 `SPEECH_CAPACITY_EXCEEDED`
- `WHISPER_QUEUE_TIMEOUT_SECONDS=10`：等待容量上限
- `WHISPER_REQUEST_TIMEOUT_SECONDS=120`：整次请求预算
- `WHISPER_MAX_UPLOAD_BYTES=52428800`：单请求 50 MiB 上限
- 模型只在启动时加载一次；请求失败不会重载约 1.55 GiB 权重

底层 CTranslate2 不支持强制中断已经开始的推理。超时后服务返回明确失败，但槽位会
等到该推理实际返回后才释放；这保证超时请求仍受并发上限约束。需要硬取消时应由
独立 worker 进程和 supervisor 实现。

## 清理

```powershell
Remove-Item Env:SPEECH_REAL_E2E -ErrorAction SilentlyContinue
Remove-Item Env:SPEECH_REAL_ASR_BASE_URL -ErrorAction SilentlyContinue
Remove-Item Env:SPEECH_REAL_TTS_BASE_URL -ErrorAction SilentlyContinue
```

Compose 模式停止服务：

```powershell
Set-Location nexus-flow/deploy
docker compose -f docker-compose.yml -f docker-compose.speech-local.yml --profile speech-local down
```

不要删除或提交模型目录。测试脚本默认只使用临时内存中的 WAV 字节。

## 已知边界

- 本轮只有离线/批量转写，没有流式、打断、音素时间轴和实时双向语音
- 基础 Compose overlay 的 Kokoro 默认 CPU torch；`docker-compose.speech-gpu.yml`
  显式启用 CUDA，宿主机必须提供 NVIDIA Container Toolkit/runtime
- CI 不挂载 1.55 GiB 模型，只运行协议、配置和负向测试；真实模型证据必须由
  `SPEECH_REAL_E2E=1` 命令单独生成
- 模型推理超时不能硬取消，见上文
