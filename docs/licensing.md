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
