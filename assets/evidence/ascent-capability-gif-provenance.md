# Ascent 能力展示 GIF 来源记录

五张 GIF 位于 `docs/assets/ascent-capability-showcase/`，统一为 `960×540`。其中
概览片和共享语音片由 ERIS-41 于 2026-12-08 制作后原样加入文档；NexusFlow、
Code Learning 与 Digital Human 三张在 2026-12-08 按同一套方法重建。动效使用可重放
的 HTML 场景、Playwright 确定性帧渲染和 FFmpeg 导出，没有使用生成式视频模型。

## 交付文件与哈希

| 仓库路径 | 制作方式 | SHA-256 |
| --- | --- | --- |
| `docs/assets/ascent-capability-showcase/ascent-platform-overview.gif` | ERIS-41 原始附件 `01a25486-9df6-7295-a73e-18143ad086ac` | `08ed6378901c5e9144352fd9889d14372636376489d75809e6a663fd87e0801d` |
| `docs/assets/ascent-capability-showcase/ascent-shared-voice-foundation.gif` | ERIS-41 原始附件 `01a25486-aad7-7ba7-b682-bdf539efbd6c` | `743c1f8122b1ed93825ac2f5c7aee6204bb61c44264c7b0d0e1afc8ce023c431` |
| `docs/assets/ascent-capability-showcase/nexusflow-enterprise-ai-foundation.gif` | 2026-12-08 本地单节点栈重建 | `83f59db35dd91fbdcbed787e7088482d34d6add9cdff69cc8b9bb74ca05921be` |
| `docs/assets/ascent-capability-showcase/code-learning-ai-learning.gif` | 2026-12-08 本地单节点栈重建 | `9bf6370221f067c45275967dbc6b75ead6e80bb312f0e22d3f2ec895be658ce9` |
| `docs/assets/ascent-capability-showcase/digital-human-interaction.gif` | 2026-12-08 仓库既有 Hiyori 渲染截帧重建 | `635fc4134a776616c5771ba26afeac766dcdcdb25011f735fe90b0da3a77acb5` |

## 重建方法

三张重建 GIF 的流程与参数：

- 场景是一份自包含 HTML，素材为本地真实页面截帧；页面状态由确定性 `renderAt(t)`
  函数按时间驱动，没有随机或实时依赖。
- Playwright 以 `960×540`、设备像素比 1 逐帧截图，帧率 `12.5 fps`。
- FFmpeg 用 `palettegen` 与 `paletteuse` 编码为循环 GIF。NexusFlow 与 Digital Human
  使用 96 色调色板、bayer 抖动、`12.5 fps`；Code Learning 因体积上限改用 64 色、
  bayer 抖动、`10 fps`。
- 三张体积分别为 2 239 778、2 725 750、1 288 855 字节，均低于
  `scripts/check-public.py` 对该目录设定的 3 MiB 上限。

## 素材来源

NexusFlow 使用本地单节点融合栈的六张真实控制台截帧：概览、用户与租户、工作流
编排、检索测试、带来源回答和审计追踪。

Code Learning 使用同一本地栈的九张真实学习者页面截帧：简历与画像、能力证据、
版本历史、岗位匹配、面试、报告、练习、沙箱和教练。

Digital Human 使用仓库内既有的 Hiyori 实时渲染截帧，未重新采集：

| 截帧 | 来源路径 | SHA-256 |
| --- | --- | --- |
| Hiyori 渲染 A | `digital-human/docs/evidence/live2d-avatar/live2d-ready-a.png` | `0388d8db0beb27bf27f315b93e602ce26859400b5f69d09779401e442cff6f18` |
| Hiyori 渲染 B | `digital-human/docs/evidence/live2d-avatar/live2d-ready-b.png` | `e6a9c12339fd82e1fc9dedd7ab871b29871a7537a126118a9f4949048f22673c` |

两张截帧是同一 Hiyori 模型的两帧实时渲染（渲染帧率 200.5 / 240.0 fps），
在 GIF 中周期性交叉淡入以呈现形象在动的观感。裁剪只取角色舞台区域
（`crop=560:460:380:96`），去掉页面右侧的情绪按钮与参数面板；角色设计未作修改。

## 真实与示意边界

- 概览片的产品卡来自真实页面截帧，底座关系是动效示意。
- NexusFlow 的六张控制台截帧是本地单节点栈的真实页面；右侧“实测摘要”面板引用的
  组件状态、门禁实测数和检索回退说明来自同一次本地验收，属于真实观测值。动效本身
  不是实时录屏，组件状态以控制台标注为准。
- Code Learning 的九张页面截帧是本地单节点栈的真实页面，数据为合成演示数据；页面
  截帧不代表生产内容，也不宣称模型或评测结果。
- Digital Human 的左侧形象是 Live2D 官方 Hiyori 示例模型在应用中的真实渲染截帧，
  不是占位形象；人格下拉框、标题与音频波形为动效示意。右侧六步链路只展示
  人格选择、语音与文本输入、ASR、人格/知识/记忆检索、回复生成与 TTS、形象口型/
  表情/动作这条能力链路的结构，本轮没有采集实时 ASR、TTS 或模型驱动画面，画面已
  标注“能力链路展示 · 非实时模型录屏”。
- 共享语音使用既有工作台与授权页截帧，以及既有非静音 WAV 验证数据，不宣称新训练
  或新推理已经成功。

完整的页面说明和素材边界见 `docs/ascent-capability-showcase.md`。

## Live2D 素材边界

Digital Human GIF 与未改动的概览片都包含 Live2D 官方 Hiyori Momose 示例角色的渲染
截帧；NexusFlow 与 Code Learning 只有控制台和学习者页面，不含 Live2D 画面。
角色设计未作修改；仓库不包含 Live2D 模型、Cubism Core 二进制或 SDK 授权，
也不据此声称商业部署或产品 SDK 许可已经获批。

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

## 数字人主播人格素材

数字人直播式聊天室的默认主播人格素材是受限资产，许可为 CC-BY-NC-SA-4.0，禁止商用
且不在公开树内分发。该素材在本机也没有可用模型文件，因此数字人 GIF 使用的是
Live2D 官方 Hiyori 示例模型，不含该受限素材；GIF 文案也不提及该人格名称。

本记录是工程来源信息，不是法律意见，也不替代发布方对自身主体规模、Live2D SDK
许可和最终使用场景的审查。
