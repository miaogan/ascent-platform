# Kokoro TTS 来源

为 ERIS-13 于 2026-12-04 记录。这是工程来源记录，不是法律建议，也不保证第三方
不会提出主张。

## 软件

- 推理库：`kokoro==0.9.4`
- 仓库：<https://github.com/hexgrad/kokoro>
- 许可证：Apache-2.0
- PyPI wheel SHA-256：
  `a129dc6364a286bd6a92c396e9862459d3d3e45f2c15596ed5a94dcee5789efd`
- 中文 G2P：`misaki==0.9.4`
- 仓库：<https://github.com/hexgrad/misaki>
- 许可证：Apache-2.0
- PyPI wheel SHA-256：
  `90e2eeb169786c014c429e5058d2ea6bcd02d651f2a24450ba6c9ffc0f8da15a`

上游仓库明确把 Kokoro 描述为使用 Apache 许可证权重的开放权重模型：
<https://github.com/hexgrad/kokoro#readme>.

本仓库在 `third-party-licenses/Apache-2.0.txt` 保存
<https://www.apache.org/licenses/LICENSE-2.0.txt> 的完整标准 Apache License 2.0
原文。
`.gitattributes` 强制该许可证使用 LF。护照记录检出 LF 摘要
`c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4`；较早的 CRLF
版本摘要为
`1eb85fc97224598dad1852b5d6483bbcf0aa8608790dcc657a5a2a761ae9c8c6`。两者包含
相同许可证文本，仅行尾不同。

## 模型

- 仓库：<https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh>
- 发布版本：v1.1-zh
- 发布时间：2025-02-26
- 模型许可证：Apache-2.0
- 模型 SHA-256：
  `b1d8410fa44dfb5c15471fd6c4225ea6b4e9ac7fa03c98e8bea47a9928476e2b`
- 架构：StyleTTS 2 + ISTFTNet，8200 万参数

模型卡声明中文数据由 LongMaoData 自由、宽松授权，发布模型使用 Apache-2.0。公开
仓库记录锁和哈希，但不随仓库分发模型权重或声音张量。

## 声音

- 声音 ID：`zf_001`
- 包：`voices/zf_001.pt`
- 声音包 SHA-256：
  `9bdc9a87e13e9bb1ea3e7803259c2ecbfebaeeb2ff80b5d0c76df1a464c1c962`
- 包许可证：作为模型仓库的一部分使用 Apache-2.0
- 身份声明：无。公开案例不声称这是具名真人或身份匹配克隆。

资产门禁把代码、模型检查点和声音包视为独立记录。代码许可证不能作为权重证据，
模型许可证本身也不能用来在运行时掩盖未知声音错误。

## 运行时检查

`scripts/serve_kokoro.py` 在提供服务前校验检查点和所选 `zf_001` 声音包的 SHA-256，
报告 CPU/CUDA 能力，支持仅离线模式，并针对模型缺失、哈希不匹配、未知声音、无效
输入和超时返回显式错误码。`scripts/check_tts_env.py` 执行更深入的依赖和合成探测。
