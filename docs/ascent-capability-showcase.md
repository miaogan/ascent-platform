# Ascent 能力展示动效

本页收录 Ascent 的五张能力展示 GIF，用来快速说明一个共享 AI 底座如何支撑
NexusFlow、Code Learning 和 Digital Human 三种产品面。

这些动效是能力说明和明确标注的界面示意，不是同一时点采集的端到端运行录屏。
真实页面截帧只代表对应界面与静态状态；未实际采集的模型生成、检索、ASR/TTS、
训练或播放成功环节，不能从这些动效推断为已经真实执行。运行时行为、失败关闭
契约和证据入口以[能力边界](capability-boundary.md)及[测试](testing.md)为准。

概览动效与 Digital Human 动效都包含 Live2D 官方 Hiyori Momose 示例角色的渲染截帧。
角色设计未作修改；
仓库不分发模型或 Cubism Core 二进制，Live2D SDK 的产品部署许可仍需单独确认。
署名与使用边界见[资产署名](../assets/attribution.md)和
[GIF 来源记录](../assets/evidence/ascent-capability-gif-provenance.md)。

## 一屏看懂 Ascent

![Ascent 由 NexusFlow、Code Learning、Digital Human 和一套共享 AI 底座组成](assets/ascent-capability-showcase/ascent-platform-overview.gif)

用一屏串起三个产品面与统一身份、RAG/记忆、共享语音、模型和审计。产品卡使用
真实页面截帧，底座的组合关系使用动效示意。

## Digital Human 数字人交互

![Digital Human 从一句弹幕到形象反馈的能力链路](assets/ascent-capability-showcase/digital-human-interaction.gif)

展示选择人格、语音与文本输入、ASR、人格/知识/记忆检索、回复生成与 TTS、形象
口型/表情/动作的完整能力链路。左侧形象是 Live2D 官方 Hiyori 示例模型在应用中的
真实渲染截帧，不是受限主播人格素材；人格下拉框与音频波形为动效示意。动效已标注
“能力链路展示 · 非实时模型录屏”，本轮没有采集实时 ASR、TTS 或模型驱动画面。

## Code Learning 能力证据闭环

![Code Learning 从简历到能力证据、面试与练习的闭环](assets/ascent-capability-showcase/code-learning-ai-learning.gif)

用三个面板串起产品全貌：简历解析到画像与证据、对岗到面试与报告、练习到沙箱与
教练。九张页面均来自本地单节点栈的真实截帧，数据为合成演示数据，不代表生产内容，
也不宣称模型或评测结果。

## NexusFlow 企业 AI 底座

![NexusFlow 的身份权限、工作流、RAG、记忆和审计链路](assets/ascent-capability-showcase/nexusflow-enterprise-ai-foundation.gif)

展示身份权限、工作流编排、混合检索、带来源回答与 trace/审计。左侧六张控制台截帧
来自本地单节点栈的真实页面；右侧“实测摘要”面板引用同一次本地验收的观测值，组件
状态以控制台标注为准。动效不是实时录屏。

## Ascent 共享语音底座

![Ascent 共享语音从参考音到产品复用和审计的能力链路](assets/ascent-capability-showcase/ascent-shared-voice-foundation.gif)

展示参考音、声线 Profile、模型版本/授权、两个产品复用与审计。画面使用已有
语音工作台和授权页面截帧，并保留已有的非静音 WAV 验证数据；未把训练失败或
未采集的推理状态包装成成功。

## 素材边界

- 动效统一为 `960×540`，仓库内使用小写 kebab-case 文件名；NexusFlow、Code
  Learning 与 Digital Human 三张在 2026-12-08 按同一套 HTML 场景加确定性帧渲染
  流程重建，参数与哈希见[GIF 来源记录](../assets/evidence/ascent-capability-gif-provenance.md)。
- 页面上的本地/E2E 指标不代表生产 SLA；测试账号标识不是客户身份。
- 本次没有新增实时模型、检索、ASR 或 TTS 的成功录屏，因此“能力示意”不能
  替代对应的运行日志、API 响应、音频或 E2E 证据。
- 数据、账号和本机路径已从展示素材中移除；人物、声音和第三方角色资产仍遵循
  [受管资产护照](../assets/README.md)的边界。
