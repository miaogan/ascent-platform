# Ascent 能力展示动效

本页收录 Ascent 的五张能力展示 GIF，用来快速说明一个共享 AI 底座如何支撑
NexusFlow、Code Learning 和 Digital Human 三种产品面。

这些动效是能力说明和明确标注的界面示意，不是同一时点采集的端到端运行录屏。
真实页面截帧只代表对应界面与静态状态；未实际采集的模型生成、检索、ASR/TTS、
训练或播放成功环节，不能从这些动效推断为已经真实执行。运行时行为、失败关闭
契约和证据入口以[能力边界](capability-boundary.md)及[测试](testing.md)为准。

概览和 Digital Human 两张动效包含 Live2D 官方 Hiyori Momose 示例角色的页面
截帧。角色设计未作修改；仓库不分发模型或 Cubism Core 二进制，Live2D SDK 的
产品部署许可仍需单独确认。署名与使用边界见
[资产署名](../assets/attribution.md)和
[GIF 来源记录](../assets/evidence/ascent-capability-gif-provenance.md)。

## 一屏看懂 Ascent

![Ascent 由 NexusFlow、Code Learning、Digital Human 和一套共享 AI 底座组成](assets/ascent-capability-showcase/ascent-platform-overview.gif)

用一屏串起三个产品面与统一身份、RAG/记忆、共享语音、模型和审计。产品卡使用
真实页面截帧，底座的组合关系使用动效示意。

## Digital Human 数字人交互

![Digital Human 从人格选择到 Live2D 响应的能力链路](assets/ascent-capability-showcase/digital-human-interaction.gif)

展示选择人格、语音对话、ASR、人格/知识/记忆检索、回复与 TTS、Live2D 口型/
表情/动作的完整能力链路。Live2D 使用本地页面截帧；动效已标注“能力链路展示 ·
非实时模型录屏”，不表示未捕获的模型、检索或语音运行已经成功。

## Code Learning AI 口播学习

![Code Learning 从学习资料到可回放口播学习资源的链路](assets/ascent-capability-showcase/code-learning-ai-learning.gif)

展示学习主题/资料、口播稿与情绪停顿、句级时间轴、声音合成、音频 manifest 和
学习播放器。教程与教练页来自真实页面，生成链面板属于能力示意；公开音频索引
当前为空，因此本动效不宣称 TTS 合成或播放成功。

## NexusFlow 企业 AI 底座

![NexusFlow 的身份权限、工作流、RAG、记忆和审计链路](assets/ascent-capability-showcase/nexusflow-enterprise-ai-foundation.gif)

展示身份权限、工作流、RAG/向量检索、可迁移记忆、带来源回答与 trace/审计。
工作流、控制台和授权页使用真实素材；检索与回答面板属于能力示意，不构成模型
或检索已真实完成的证据。

## Ascent 共享语音底座

![Ascent 共享语音从参考音到产品复用和审计的能力链路](assets/ascent-capability-showcase/ascent-shared-voice-foundation.gif)

展示参考音、声线 Profile、模型版本/授权、两个产品复用与审计。画面使用已有
语音工作台和授权页面截帧，并保留已有的非静音 WAV 验证数据；未把训练失败或
未采集的推理状态包装成成功。

## 素材边界

- 动效统一为 `960×540`，仓库内使用小写 kebab-case 文件名；GIF 内容未重新
  设计、截帧或改写。
- 页面上的本地/E2E 指标不代表生产 SLA；测试账号标识不是客户身份。
- 本次没有新增实时模型、检索、ASR 或 TTS 的成功录屏，因此“能力示意”不能
  替代对应的运行日志、API 响应、音频或 E2E 证据。
- 数据、账号和本机路径已从展示素材中移除；人物、声音和第三方角色资产仍遵循
  [受管资产护照](../assets/README.md)的边界。
