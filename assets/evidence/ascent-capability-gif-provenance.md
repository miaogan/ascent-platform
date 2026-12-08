# Ascent 能力展示 GIF 来源记录

五张 GIF 由 ERIS-41 于 2026-12-08 制作，源页面截图来自当前 Ascent 仓库的公开
E2E 页面或本地验证工作台。动效使用可重放的 HTML 场景、Playwright 确定性帧渲染
和 FFmpeg 导出；本 issue 只把交付 GIF 原样加入文档，没有重新设计、截帧或改写
动效内容。

## 原始附件与文档路径

| 原始附件 ID | 原始文件名 | 仓库路径 | SHA-256 |
| --- | --- | --- | --- |
| `01a25486-9df6-7295-a73e-18143ad086ac` | `Ascent-一屏看懂.gif` | `docs/assets/ascent-capability-showcase/ascent-platform-overview.gif` | `08ed6378901c5e9144352fd9889d14372636376489d75809e6a663fd87e0801d` |
| `01a25486-a16b-7525-8e7a-20ab2cd64584` | `Digital-Human-数字人交互.gif` | `docs/assets/ascent-capability-showcase/digital-human-interaction.gif` | `a4c6e08851db0ef697b3ebc7b0bf6849319640ca67461b3c5eb904463a8aef24` |
| `01a25486-a509-7140-a9ea-596a7507959d` | `Code-Learning-AI口播学习.gif` | `docs/assets/ascent-capability-showcase/code-learning-ai-learning.gif` | `14c69a4884a07c158d65aa9d6a9a1fb45264c271101c6540458c0695a0299e18` |
| `01a25486-a7a4-722c-a2e9-dfbd3ae518d2` | `NexusFlow-企业AI底座.gif` | `docs/assets/ascent-capability-showcase/nexusflow-enterprise-ai-foundation.gif` | `d9d9569cc87cabc172758ffcb573fe2b720186dc3dc6c7061f58632b1ee21e67` |
| `01a25486-aad7-7ba7-b682-bdf539efbd6c` | `Ascent-共享语音底座.gif` | `docs/assets/ascent-capability-showcase/ascent-shared-voice-foundation.gif` | `743c1f8122b1ed93825ac2f5c7aee6204bb61c44264c7b0d0e1afc8ce023c431` |

## 真实与示意边界

- 概览片的产品卡来自真实页面截帧，底座关系是动效示意。
- Digital Human 使用真实 Live2D 页面截帧，但语音、ASR、检索、回复和 TTS
  状态没有作为实时模型成功录屏展示。
- Code Learning 使用真实教程/教练页；口播稿、情绪停顿、时间线、声音合成和
  manifest 是能力示意，不宣称 TTS 或播放成功。
- NexusFlow 使用真实控制台、工作流和授权页；检索与回答面板是能力示意。
- 共享语音使用既有工作台与授权页截帧，以及既有非静音 WAV 验证数据，不宣称
  新训练或新推理已经成功。

完整的页面说明和素材边界见 `docs/ascent-capability-showcase.md`。

## Live2D 素材边界

概览和 Digital Human 两张 GIF 包含 Live2D 官方 Hiyori Momose 示例角色的页面
截帧。角色设计未作修改；仓库不包含 Live2D 模型、Cubism Core 二进制或 SDK
授权，也不据此声称商业部署或产品 SDK 许可已经获批。

官方来源：

- <https://www.live2d.com/eula/live2d-sample-model-terms_en.html>
- <https://www.live2d.com/en/learn/sample/momose-hiyori/>

Live2D 官方样本条款要求标明：

```text
This content uses sample data owned and copyrighted by Live2D Inc. The sample
data are utilized in accordance with terms and conditions set by Live2D Inc.
This content itself is created at the author's sole discretion.
```

官方页面说明，一般用户或年销售额低于 1000 万日元的小规模事业者可在商用和非商用
创作活动中使用该样本；不得变更 Hiyori 的角色设计。超过该范围、独立分发模型数据
或商业部署 Cubism SDK 时仍需另行核对并履行 Live2D 条款。

本记录是工程来源信息，不是法律意见，也不替代发布方对自身主体规模、Live2D SDK
许可和最终使用场景的审查。
