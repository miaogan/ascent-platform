# 16 · Provider 不可用与非法输入的结构化错误

- 场景 ID：`ERIS21-16`
- 类别：语音
- 目标功能：验证缺少 provider 或输入非法时返回 CAPABILITY_UNAVAILABLE/INVALID_SPEECH_REQUEST，不生成静音或浏览器回退。

## 前置条件

- speech-service 当前未配置真实 ASR/TTS provider 或使用默认单机环境

## 测试数据

- 空文本请求
- 不存在的 asset_id 或未配置的 ASR 能力

## 执行步骤

1. 提交空 TTS 文本。
2. 请求未配置的 ASR/不存在的 asset。
3. 检查错误 envelope 和 retryable 语义。

## 预期结果

- 空文本返回 400 INVALID_SPEECH_REQUEST。
- 能力缺失返回 503 CAPABILITY_UNAVAILABLE。
- 响应不含静音成功或本地回退。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | empty TTS rejected | HTTP 400 {"error":{"code":"INVALID_SPEECH_REQUEST","message":"text is required","retryable":false}} |
| PASS | fault-injection TTS asset created | {"asset_id":"ae861064-c43b-4d1e-b2fa-f87903fb4902","content_type":"audio/wav","size_bytes":156044,"model":"kokoro","voice":"zf_001","provider":"openai-compatible","device":"cpu","latency_ms":692,"billable_units":14,"billing_unit":"character","trace_id":"91bf547997f8a8aff28a8de2cfa6e163"} |
| PASS | ASR provider fault injected |  |
| PASS | unavailable ASR provider fails closed | HTTP 503 {"error":{"code":"CAPABILITY_UNAVAILABLE","message":"speech provider request failed","retryable":true,"trace_id":"7d9a0b35280a0392190049139fac9cf1"}} |
| PASS | ASR provider restored |  |

## 截图

[![speech-unavailable](16-speech-unavailable/01-speech-unavailable.png)](16-speech-unavailable/01-speech-unavailable.png)

截图：`16-speech-unavailable/01-speech-unavailable.png` — speech-unavailable

[![01 failure](16-speech-unavailable/01-failure.png)](16-speech-unavailable/01-failure.png)

截图：`16-speech-unavailable/01-failure.png` — 01 failure
## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 只发送失败请求，没有创建成功资产。
- 故障注入音频 asset 清理 HTTP 204。
