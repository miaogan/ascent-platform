# 17 · 公开 /demo 的文本→TTS→口型/表情→页面输出

- 场景 ID：`ERIS21-17`
- 类别：数字人与公开案例
- 目标功能：在 headless Chromium 中操作公开快速案例，触发真实 Kokoro WAV，观察音频驱动口型并禁止 speechSynthesis 回退。

## 前置条件

- Vite preview 在 4173 端口
- Kokoro 在 9881 端口且模型哈希通过

## 测试数据

- 输入文本：你好
- 公开绿色素材与 zf_001 音色

## 执行步骤

1. 打开 /demo 并等待 TTS capability。
2. 提交测试文本。
3. 观察对话新增、口型打开和完成态。
4. 拦截 speechSynthesis.speak 并确认未调用。

## 预期结果

- 页面显示 Kokoro 模型、音色、CPU/CUDA 与许可证。
- 文本、TTS、口型/表情和最终页面输出到达完成态。
- 没有调用浏览器语音合成。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | dialog advanced | 1 -> 3 |
| PASS | audio drove mouth motion | 文本、语音与表情链路完成

hexgrad/Kokoro-82M-v1.1-zh v1.1-zh · zf_001 · CPU · Apache-2.0 |
| PASS | public quick case completed | 文本、语音与表情链路完成

hexgrad/Kokoro-82M-v1.1-zh v1.1-zh · zf_001 · CPU · Apache-2.0 |
| PASS | browser speech synthesis not used |  |

## 截图

[![public-quick-case-complete](17-digital-human-public-case/01-public-quick-case-complete.png)](17-digital-human-public-case/01-public-quick-case-complete.png)

截图：`17-digital-human-public-case/01-public-quick-case-complete.png` — public-quick-case-complete

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 浏览器临时上下文关闭；没有持久化测试数据。
