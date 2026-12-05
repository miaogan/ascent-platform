# 15 · 原生 tts -> asr DAG 与 asset_id 资源传递

- 场景 ID：`ERIS21-15`
- 类别：语音
- 目标功能：运行原生语音 DAG，让 TTS 生成 asset_id，再由 ASR 通过该 ID 转写；同时核对工作流上下文不含音频正文。

## 前置条件

- 本地 Kokoro 与 faster-whisper 服务可用
- speech-service 已配置独立 ASR/TTS provider

## 测试数据

- 中文测试文本：来源已核对，灯还亮着。
- 音色 zf_001，模型 large-v3-turbo

## 执行步骤

1. 运行仅含 tts 节点的 DAG。
2. 用返回的 asset_id 调用 ASR。
3. 运行 tts -> asr 原生 DAG。
4. 核对输出只含 asset_id 和转写文本。

## 预期结果

- TTS 节点生成新 asset_id。
- ASR 返回合理中文文本。
- DAG 上下文不含 base64 音频。

## 实际结果

**结论：PASS**

- ASR 文本：來源已核對 燈還亮著

| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | TTS node completed | {"run_id":"run-1796446861182073472","status":"COMPLETED","dag":"eris21-c4d3cf244e-tts-only","order":["tts"],"results":[{"node_id":"tts","output":{"asset_id":"356053a5-6774-43a6-af06-0751de547312","billable_units":11,"billing_unit":"character","content_type":"audio/wav","device":"cpu","latency_ms":722,"model":"kokoro","provider":"openai-compatible","size_bytes":153644,"trace_id":"c739608c8d2655eb2d |
| PASS | TTS node returned asset_id |  |
| PASS | ASR returned 200 | {"text":"來源已核對 燈還亮著","language":"zh","asset_id":"356053a5-6774-43a6-af06-0751de547312","model":"large-v3-turbo","provider":"openai-compatible","device":"cuda","duration_ms":1519,"provider_ms":1044,"audio_seconds":3.2,"billable_units":3200,"billing_unit":"audio_millisecond","trace_id":"99a4ce94283b90b872cf0ff005f82b46"} |
| PASS | ASR returned non-empty text | 來源已核對 燈還亮著 |
| PASS | native tts->asr DAG completed | {"run_id":"run-1796446863452153587","status":"COMPLETED","dag":"eris21-c4d3cf244e-tts-asr","order":["tts","asr"],"results":[{"node_id":"tts","output":{"asset_id":"7c440157-0e21-430e-8e9c-93de7a926e28","billable_units":11,"billing_unit":"character","content_type":"audio/wav","device":"cpu","latency_ms":688,"model":"kokoro","provider":"openai-compatible","size_bytes":153644,"trace_id":"9f23e67e8457ffb3c8bf94530b1109bb","voice":"zf_001"},"duration":688975651},{"node_id":"asr","output":{"asset_id":" |
| PASS | native DAG passed asset_id |  |
| PASS | workflow context has no base64 audio |  |

## 截图

[![tts-asr-dag](15-speech-tts-asr-dag/01-tts-asr-dag.png)](15-speech-tts-asr-dag/01-tts-asr-dag.png)

截图：`15-speech-tts-asr-dag/01-tts-asr-dag.png` — tts-asr-dag

[![01 failure](15-speech-tts-asr-dag/01-failure.png)](15-speech-tts-asr-dag/01-failure.png)

截图：`15-speech-tts-asr-dag/01-failure.png` — 01 failure
## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 删除工作流生成的音频 asset。
- 语音 asset 356053a5… 清理 HTTP 204。
- 语音 asset 7c440157… 清理 HTTP 204。
