# 许可与内容来源

## 第一方代码

根目录 [LICENSE](../LICENSE) 对 Ascent 第一方代码适用 MIT 条款。原学习者应用
也保留自己的 MIT 许可证：`code-learning/LICENSE`。

## 随仓库分发的第三方学习材料

### fe-interview

- 来源：<https://github.com/haizlin/fe-interview>
- 许可证：MIT
- 版权：2019 haizhilin
- 用途：基于上游 HTML/CSS/JavaScript 主题，由 AI 改写的 20 道客观题。
- 完整上游许可证和改编声明：
  `code-learning/docs/question-bank-staging/notice-fe-interview.md`。

### Alibaba Cloud ACP learning quizzes

- 来源：<https://atomgit.com/alibabaclouddocs/aliyun_acp_learning>
- 许可证：Apache License 2.0
- 用途：从官方开放教程整理 32 道客观题，并移除展示标记。
- 来源记录：`code-learning/docs/question-bank-staging/provenance.md`。
- 许可证原文：[Apache-2.0](../third-party-licenses/Apache-2.0.txt)。

其他题库条目在来源文件中记录为自建或 AI 生成并经过人工审核。数量和转换过程的
权威记录仍是 Markdown 与 JSON 文件。

## 运行时依赖与模型

本仓库不会重新许可 Go module、Python 包、npm 包、容器镜像、字体或模型权重。
其固定版本和上游许可证继续适用。

本源仓库不分发这些依赖。发布二进制镜像或托管服务前，必须根据准确镜像内容生成
SBOM 和传递第三方声明集。模型与数据集许可证必须与软件许可证分开核验。

### Kokoro 快速案例 TTS

公开数字人快速案例通过 `kokoro==0.9.4` 推理包使用 Apache-2.0 许可的
`hexgrad/Kokoro-82M-v1.1-zh` 和 `zf_001` 音色。中文 G2P 依赖为
`misaki==0.9.4`，同样使用 Apache-2.0。代码、模型检查点和音色包分别记录在
[`kokoro-model-lock.json`](../assets/kokoro-model-lock.json) 和
[`kokoro-voice-zf-001.json`](../assets/kokoro-voice-zf-001.json)。源码锁文件
公开；模型和音色二进制由运维方下载，不进入本仓库。服务在使用前校验模型和
`zf_001` 包的 SHA-256。

公开案例不声称使用真实人物身份或克隆真实声音。其记录属于工程来源信息，不是法律
意见，也不构成对第三方主张的保证。

## 受管创意与媒体资产

受 Git 跟踪的创意/媒体文件和随仓库分发的浏览器运行时列在
[asset-passports.json](../assets/asset-passports.json)。自动门禁检查来源、许可证、
权限矩阵、同意、署名、证据哈希和资产自身 SHA-256。只有“绿色”资产可以进入公开树；
条款未知或不完整时失败关闭。

参见[资产控制指南](../assets/README.md)、[公开快速案例](public-digital-human-quick-case.md)、
生成的[资产登记册](../assets/asset-register.md)、生成的[署名清单](../assets/attribution.md)
以及[下架与替换流程](../assets/takedown-and-replacement.md)。

## 排除的私有材料

公开快照不包含用户简历、上传的客户文档、内部提示词、内部任务记录、生产部署密钥
或私有架构材料。

`digital-human/` 导入不包含第三方角色模型与贴图、VRM 示例、人物肖像、声音参考、
人格记录、录音、截图、生成媒体和模型权重。源码引用或示例配置名称不授予这些资产
的权利。本地限定边界见[导入来源](../digital-human/docs/current/import-provenance.md)和项目
[README](../digital-human/README.md)。

### 为什么非商业许可素材不能进公开树

部分第三方角色素材以 CC BY-NC-SA 4.0 授权。这类素材可以自由查看、分享和改编，
但**禁止商用**，且改编作品必须以同一许可再分发。把它放进本仓库会产生两处冲突：

- **根许可越权。** 根目录 [LICENSE](../LICENSE) 是 MIT，向整棵树授予商用与再许可
  权。把仅限非商业的素材放进来，等于用 MIT 承诺了本项目并未取得的权利；任何克隆者
  都会合理地认为 MIT 覆盖这些文件。
- **许可不兼容。** MIT 不是 BY-NC-SA 的兼容许可，无法用来再许可该素材。相同方式
  共享条款还要求改编作品继续保持 BY-NC-SA，会在产品中永久留下一块非商业区域。

因此门禁采取失败关闭：只有 `commercial` 为 `allowed` 且许可在
[白名单](../assets/license-whitelist.json) 内的资产才能标为绿色并被 Git 跟踪。
非商业素材记录在[本地清单](../assets/local-only-inventory.json)，保留在本地使用，
不进入公开树。

需要说明的是，这属于**证据与授权范围**问题，不是对该素材合法性的判断：它可以
在非商业条件下合法使用，只是本仓库的许可结构无法容纳它。若要公开使用，需要
单独取得权利人的书面授权，或改用许可兼容的素材。

Live2D 官方示例模型属于许可兼容的情形，适用
`LicenseRef-Live2D-Free-Material`（见[署名清单](../assets/attribution.md)）。仓库
不分发模型数据与 Cubism Core，改由
[`fetch-live2d-sample.mjs`](../digital-human/frontend/scripts/fetch-live2d-sample.mjs)
按[来源清单](../digital-human/frontend/live2d-sample-sources.json)从官方地址拉取
并逐个校验哈希；拉取产物已被 Git 忽略。

### 鲸鱼娘：用户自行拉取，仓库只保持兼容

鲸鱼娘（DS 鲸鱼娘 / `c_0120`）是**非商业**素材，属于上一节说明的「不能进公开树」
情形：CC BY-NC-SA 4.0，权利人为上善无形、ZipZipPipe、氵六青三位。仓库不分发它的
任何文件，但保留完整的运行时兼容——舞台按「模型 URL + 情绪映射」配置驱动，不写死
任何具体模型。

克隆者可以自行拉取：

```bash
cd digital-human/frontend
npm run fetch:whale-girl
```

[`fetch-whale-girl.mjs`](../digital-human/frontend/scripts/fetch-whale-girl.mjs) 会
先完整展示许可条款并要求明确确认（交互终端输入 `yes`，非交互场景须显式传
`--accept-license`），确认后才按
[来源清单](../digital-human/frontend/whale-girl-sources.json) 从上游固定 revision
逐个校验 sha256 落盘，并把 `VITE_LDT_PROFILE` / `VITE_ROOM_MODEL_URL` /
`VITE_ROOM_EMOTION_MAP` 写进 `.env.local`。模型目录与 `.env.local` 均被 Git 忽略。
`npm run fetch:whale-girl:check` 只校验不下载。

使用这套素材意味着使用者自己接受以下约束，本项目不对其使用场景作任何授权：

- **署名**：保留原作者署名，并说明是否做过修改。
- **非商业性使用**：付费内容、带货变现、周边售卖等需**分别**取得三位权利人授权。
- **相同方式共享**：改编作品必须同样以 CC BY-NC-SA 4.0 发布。

Live2D 作者的转载与开源授权**不能覆盖**角色形象原作设定的 NC / SA 条件——角色形象
本身由上善无形与 ZipZipPipe 以 CC BY-NC-SA 4.0 发布。不得声称是自己画的，也不得
抹掉署名。

本节是工程来源信息，不是法律意见，也不替代发布方对自身主体规模、第三方许可和
最终使用场景的审查。
