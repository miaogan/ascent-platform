# 数字人媒体输出链路

数字人现在提供严格媒体入口，把共享 VoxCPM2 语音服务接入现有 DriveHub 和 WebSocket
渲染器：

```text
published Profile/version/reference + product grant
  -> POST /avatar/media
  -> NexusFlow /v1/audio/speech (VoxCPM2)
  -> non-silent WAV + stable NexusFlow output asset ID
  -> DriveHub durable media record
  -> /ws/drive drive frames with the same request ID
  -> /avatar/media/{id}/preview playback
```

该路径属于产品级编排，不绕过身份、租户作用域、产品授权、已发布版本检查或审计。
它也不回退到合成口型动作或静音占位音频：稳定 ID 缺失、输出资产缺失、WAV 无效、
模型输出静音、存储失败或帧失败都返回显式错误。

## API

| 路由 | 用途 |
| --- | --- |
| `POST /avatar/media` | 合成、持久化并广播一次媒体请求 |
| `GET /avatar/media` | 列出当前本地账号的最近媒体 |
| `GET /avatar/media/{id}` | 读取稳定记录和摘要 |
| `GET /avatar/media/{id}/audio` | 下载持久化的 PCM16 WAV |
| `GET /avatar/media/{id}/frames` | 读取持久化的 50 Hz 驱动帧 |
| `GET /avatar/media/{id}/preview` | 用持久化 2D 形象帧播放真实音频 |

`POST /avatar/media` 要求 `voice_profile_id`、`voice_model_version_id`、
`reference_asset_id`，以及 NexusFlow 账号/人格/项目作用域。URL 和凭据引用保留在
后端配置中，绝不进入媒体记录或公开响应。

记录保存 NexusFlow 输出 `asset_id`、音频 SHA-256、48 kHz 采样率、时长、峰值/RMS、
帧数/帧率、非零帧数、表情和请求 ID。音频与帧文件存储在产品自有媒体根下；API 暴露
稳定路由，不暴露本地路径。

## DriveHub 与 WebSocket

实时 `/ws/drive` 帧与持久记录使用同一 `media_id`。客户端可比较 `request_id` 丢弃
旧请求帧。帧窗口来自真实 VoxCPM2 WAV 时长，持久化轨道从 0 ms 开始并在该时长内
结束。当前输出为 50 Hz 帧（目标 20 ms），存在正常调度器抖动。

## 配置与验证

后端拥有 NexusFlow 令牌提供方。它接受作用域 API Key 或服务账号凭据，解析配置的
Secret Store 引用，在需要时登录/刷新，并且只在进程内存中保留 access 和 refresh
令牌。支持以下引用：

```text
env:NAME
file:/path/to/secret
dotenv:/path/to/file.env#NAME
```

把 `tts_nexusflow_auth_mode` 设为 `auto`、`api_key` 或 `service_account`。
`auto` 优先可解析 API Key，其次可解析服务账号凭据，最后使用显式忽略的本地开发
密钥文件。本地降级默认路径为 `configs/secrets/nexusflow.local.env`，该文件被 Git
忽略。不得把 access token 放入 YAML、浏览器存储、命令行参数或日志。

`configs/avatar-media.e2e.example.yaml` 记录引用型运行配置。运行真实证明：

```powershell
python scripts/avatar_media_e2e.py `
  --gateway http://127.0.0.1:18080 `
  --digital-human http://127.0.0.1:8766 `
  --output-dir <evidence-dir> `
  --auth-mode service_account `
  --username-ref "dotenv:../../nexus-flow/deploy/.env#SEED_ADMIN_USERNAME" `
  --password-ref "dotenv:../../nexus-flow/deploy/.env#SEED_ADMIN_PASSWORD" `
  --profile <profile-id> `
  --model-version <version-id> `
  --reference <reference-asset-id>
```

也可传入 `--auth-mode api_key --api-key-ref env:NAME`。脚本绝不接受命令行 bearer
token 或密码。它先连接实际 WebSocket，调用数字人 API，下载持久化 WAV/帧，捕获
实时驱动帧，检查 NexusFlow 审计增量并渲染可解析预览截图。非零退出表示至少一项
端到端检查失败。

契约测试使用模拟 TTS 和临时存储，覆盖请求隔离、空/静音音频、输出资产缺失、存储
失败和 API 错误传递。它们不是真实模型证据。

## 边界

预览是由持久化 DriveHub 帧和真实音频驱动的 2D canvas，不是 Wav2Lip 或 MuseTalk
视频渲染。VoxCPM2 推理仍由本地 GPU 支撑并自托管，同时依赖共享 speech-service 和
voice-worker 可用。
