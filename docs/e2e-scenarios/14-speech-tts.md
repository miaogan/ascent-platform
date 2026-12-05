# 14 · Kokoro 文本合成与非静音 WAV

- 场景 ID：`ERIS21-14`
- 类别：语音
- 目标功能：从真实 Kokoro provider 合成中文 WAV，校验 RIFF、时长、采样率和非静音能量。

## 前置条件

- 本地 Kokoro 服务已启动
- NexusFlow speech-service 已指向该 provider

## 测试数据

- 固定测试文本：ERIS21 语音来源可以追溯
- 音色 zf_001

## 执行步骤

1. 请求 /v1/audio/speech。
2. 按 asset_id 下载 WAV。
3. 解析 WAV 并计算 RMS/峰值。

## 预期结果

- TTS 返回 200 和 asset_id。
- 下载内容为 24kHz 单声道 WAV。
- 音频非静音，模型和 provider 信息可追溯。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | TTS synthesis 200 | {"asset_id":"526984f3-413a-4dbe-a1f3-e531bc241b25","content_type":"audio/wav","size_bytes":184844,"model":"kokoro","voice":"zf_001","provider":"openai-compatible","device":"cpu","latency_ms":858,"billable_units":16,"billing_unit":"character","trace_id":"c6d361404e5e50ac26c6a812dcb9f03a"} |
| PASS | TTS asset_id returned |  |
| PASS | audio asset downloadable | HTTP 200, bytes=184844 |
| PASS | WAV is mono 24k | {'channels': 1, 'sample_rate': 24000, 'seconds': 3.85, 'rms': 0.055136, 'peak': 13701} |
| PASS | WAV is non-silent | {'channels': 1, 'sample_rate': 24000, 'seconds': 3.85, 'rms': 0.055136, 'peak': 13701} |

## 截图

[![tts-audio](14-speech-tts/01-tts-audio.png)](14-speech-tts/01-tts-audio.png)

截图：`14-speech-tts/01-tts-audio.png` — tts-audio

[![01 evidence](14-speech-tts/01-evidence.png)](14-speech-tts/01-evidence.png)

截图：`14-speech-tts/01-evidence.png` — 01 evidence

[![01 failure](14-speech-tts/01-failure.png)](14-speech-tts/01-failure.png)

截图：`14-speech-tts/01-failure.png` — 01 failure
## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 通过 /v1/assets/{asset_id} 删除本轮生成的音频。
- 音频 asset 清理 HTTP 204。
