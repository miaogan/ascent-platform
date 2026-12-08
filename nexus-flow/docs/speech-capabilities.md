# 离线语音能力（第一阶段）

NexusFlow 现在提供稳定的离线 ASR/TTS 能力。应用侧通过 `asset_id` 和受认证接口调用，
工作流通过原生 `asr` / `tts` 节点调用；两者都不直接连接模型、GPU 或本地 ASR/TTS 适配器。

声线克隆、参考音授权、模型版本、训练任务和跨产品 grant 的共享契约见
[共享语音底座](./shared-voice-foundation.md)。通用 `voice` 字段继续兼容旧调用；
共享路径只接受稳定的 `voice_profile_id` + `voice_model_version_id` + `product_id`。

## 能力边界

- 支持离线/批量音频转写与文本合成。
- 音频只通过 `asset_id` 传递，不进入 DAG JSON、工作流上下文、日志或错误正文。
- 模型推理在独立 `speech-service` 内完成，工作流控制面只等待有界结果。
- 实时流式 ASR/TTS、部分转写、打断、取消、播放队列和口型时间轴不在本阶段。
- 数字人形象、动作、情绪、渲染和播放仍在 `alt-cunningham`。
- 未配置或不可达时返回 `CAPABILITY_UNAVAILABLE`，不切换到 EdgeTTS、StubASR、静音、
  本地规则或其它隐式回退。

## 数据流

```mermaid
sequenceDiagram
  participant App as Application
  participant GW as NexusFlow Gateway
  participant Asset as Asset metadata + object storage
  participant Speech as speech-service
  participant Model as OpenAI-compatible ASR/TTS provider

  App->>GW: POST /v1/assets (multipart audio)
  GW->>Asset: store bytes + tenant metadata
  GW-->>App: asset_id
  App->>GW: POST /v1/audio/transcriptions {asset_id}
  GW->>Speech: authenticated internal ASR request
  Speech->>Asset: read tenant-scoped asset
  Speech->>Model: /audio/transcriptions
  Model-->>Speech: transcript + audio duration
  Speech-->>GW: text + billing/audit facts
  GW-->>App: transcript

  App->>GW: POST /v1/audio/speech {text}
  GW->>Speech: authenticated internal TTS request
  Speech->>Model: /audio/speech
  Model-->>Speech: audio bytes
  Speech->>Asset: store output audio
  Speech-->>GW: output asset_id
  GW-->>App: asset_id
```

## 应用接口

所有接口位于 Gateway 的 `/v1` 下，要求 JWT/API Key 认证及 `speech:use` 权限。

### 上传音频

```bash
curl -s http://127.0.0.1:8080/v1/assets \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@sample.wav"
```

响应包含 `asset_id`、`content_type`、`size_bytes`、`sha256` 和创建时间。第一版支持
WAV、MP3、M4A/MP4 audio、OGG、FLAC 和 WebM，单文件上限 50 MiB，并校验真实文件头。

### 音频转写

```bash
curl -s http://127.0.0.1:8080/v1/audio/transcriptions \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"asset_id":"ASSET_ID","language":"zh","priority":"normal"}'
```

### 文本合成

```bash
curl -s http://127.0.0.1:8080/v1/audio/speech \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"text":"这是一段测试语音。","voice":"alloy","format":"mp3","speed":1.0}'
```

TTS 返回新的 `asset_id`。应用通过 `GET /v1/assets/:id` 读取音频；对象键不出现在响应中。
删除接口为 `DELETE /v1/assets/:id`。

## 原生工作流节点

### `asr`

配置字段：

- `asset_id`：固定资源 ID。
- `asset_id_from`：执行上下文中保存资源 ID 的字段，例如 `upload.asset_id`。
- `language`、`prompt`、`priority`：可选。

输出包含 `text`、`language`、`asset_id`、模型、耗时及计费单位。

### `tts`

配置字段：

- `text`：支持 `${node.field}` 模板。
- `text_from`：从上下文读取文本。
- `voice`、`format`、`speed`、`priority`：可选。

输出只包含合成音频的 `asset_id` 和元数据，不包含 base64 音频。

示例见
[`examples/demo/workflows/speech-roundtrip.json`](../examples/demo/workflows/speech-roundtrip.json)。

## 队列、超时和容量

`speech-service` 每个副本有独立的有界准入队列：

- `SPEECH_MAX_CONCURRENCY`：同时调用模型 worker 的最大请求数，默认 `1`。
- `SPEECH_MAX_PENDING`：等待模型容量的请求上限，默认 `8`。
- `SPEECH_REQUEST_TIMEOUT`：包含排队和推理的请求上限，默认 `3m`。
- `SPEECH_PROVIDER_TIMEOUT`：单次模型调用上限，默认 `2m`。
- `SPEECH_QUOTA_DRIVER=redis` 与 `SPEECH_MONTHLY_REQUEST_LIMIT`：按 tenant 原子预留
  月度请求配额，默认每租户 `10000` 次；Redis 故障时 fail-closed。
- `priority=high` 在等待队列中优先于 `normal`。

队列满时返回 HTTP `429` 和 `SPEECH_CAPACITY_EXCEEDED`。容量单位是一个 speech-service
副本；需要更高吞吐时按 GPU/模型 worker 扩容，不按 Gateway 无状态副本数推算语音容量。

## 认证、审计与计费

- Gateway 注入已认证的 tenant/user/trace，客户端不能覆盖。
- Gateway 与 workflow-engine 使用 `SPEECH_SERVICE_TOKEN` 调用内部接口。
- `speech-service` 在 `observability.capability_calls` 写入 `asr` / `tts` 调用、
  延迟、状态、错误码、tenant、user、trace 和可计费单位。
- ASR 计费单位为 `audio_millisecond`，TTS 计费单位为 `character`。
- 资源元数据使用 `ASSET_DRIVER=postgres` 和 `ASSET_DATABASE_URL` 跨副本共享；对象字节
  使用 `OBJECT_STORE_DIR` / `OBJECT_STORE_BASE` 对应的共享对象存储。

## 错误语义

服务端错误统一为：

```json
{
  "error": {
    "code": "CAPABILITY_UNAVAILABLE",
    "message": "speech capability is unavailable",
    "retryable": true,
    "trace_id": "..."
  }
}
```

主要错误码：

| code | HTTP | 含义 |
| --- | --- | --- |
| `CAPABILITY_UNAVAILABLE` | 503 | 模型、对象存储或服务不可用 |
| `SPEECH_CAPACITY_EXCEEDED` | 429 | 有界等待队列已满 |
| `SPEECH_QUOTA_EXCEEDED` | 429 | 当前租户月度语音请求配额已耗尽 |
| `ASSET_NOT_FOUND` | 404 | 当前租户下不存在该资源 |
| `INVALID_SPEECH_REQUEST` | 400 | 参数、格式或文本长度非法 |

## 部署配置

本地配置脚本会生成 `SPEECH_SERVICE_TOKEN`。ASR 与 TTS 提供方分别配置，
可以指向不同主机、端口和模型服务：

```dotenv
SPEECH_ASR_BASE_URL=http://faster-whisper:9900/v1
SPEECH_ASR_API_KEY=
SPEECH_TTS_BASE_URL=http://kokoro-tts:9881/v1
SPEECH_TTS_API_KEY=
SPEECH_ASR_MODEL=large-v3-turbo
SPEECH_TTS_MODEL=kokoro
```

提供方遵循 OpenAI 兼容的 `/audio/transcriptions` 与 `/audio/speech` 协议。密钥只存在于
`speech-service`，Gateway 和工作流引擎不持有模型密钥。旧的单一
`SPEECH_PROVIDER_BASE_URL` / `SPEECH_PROVIDER_API_KEY` 仅作为两个能力都未单独配置时的
兼容回退。只有 TTS 配置时，ASR 不会借用 TTS 地址，而是明确返回
`CAPABILITY_UNAVAILABLE`；反向同理。

`GET /healthz` 的 `asr_ready` 与 `tts_ready` 分别表示两个方向是否已配置。真实本地
faster-whisper 服务、模型挂载、GPU/CPU 边界和闭环复跑方式见
[`local-faster-whisper-asr.md`](local-faster-whisper-asr.md)。

## 验证

```bash
cd nexus-flow/backend
go test ./internal/asset ./internal/speech ./internal/workflow ./internal/gateway ./internal/capability
```

测试覆盖资源隔离、音频文件头校验、ASR/TTS 提供方协议、无降级失败、队列优先级、
工作流 `asset_id` 传递、Gateway 身份透传和 capability 计费记录。真实模型延迟、吞吐和
成本必须在目标 GPU/供应商环境另行验证。`SPEECH_REAL_E2E=1` 时还会运行真实
`tts -> asr` 工作流测试；未配置该变量时的 skip 不等于真实验证通过。
