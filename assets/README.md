# 受管资产护照

`alt-cunningham/` 同时包含软件和媒体资源。文件被 Git 跟踪并不代表其商业使用、
再分发、修改或 AI 合成权利可以接受。因此每个受管资产都在
[asset-passports.json](asset-passports.json) 中有护照，并由
`python scripts/check-assets.py` 校验。

## 分级

| 分级 | 含义 | 允许位置 |
| --- | --- | --- |
| green | 记录条款允许公开再分发和目标用途。 | 公开源码、公开构建、截图、录音和演示。 |
| yellow | 只允许内部演示或明确记录的范围。 | 仅被忽略的本地路径，绝不进入公开构建或产物。 |
| red | 权利缺失、不清晰、非商业、绑定身份或其他不足。 | 仅显式本地对比配置，绝不提交或发布。 |

未知许可证失败关闭。可接受的公开许可证集在
[license-whitelist.json](license-whitelist.json)。非白名单许可证只能由
[exceptions.json](exceptions.json) 中带证据、有期限的条目表示；缺少该条目即拒绝。

## 必填字段

每个受管资产记录：

- 稳定 ID 和仓库路径；
- 分级、类型和描述性标题；
- 来源类型、可用时的来源 URL，以及不可变版本/哈希锚点；
- 创作者和许可证；
- 商业使用、公开再分发、修改和 AI 合成权限；
- 地域和期限；
- 肖像和声音同意状态；
- 署名要求和准确署名文本；
- 资产 SHA-256；
- 一个或多个授权证据路径及其 SHA-256。

schema 位于 [asset-passport.schema.json](schema/asset-passport.schema.json)。检查器
有意只实现 CI 所需子集，不下载 schema 包，因此可在全新检出中运行。

## 证据与署名

公开许可证原文位于 `third-party-licenses/`。私有合同、身份授权、收据和往来通信
绝不进入公开仓库；应在护照中记录私有存储位置和哈希。

运行：

```powershell
python scripts/check-assets.py --write-attribution
python scripts/check-assets.py
```

第一条命令从护照重新生成 [attribution.md](attribution.md) 和便于人工阅读的
[资产登记册](asset-register.md)。CI 会拒绝过期生成文件。

## 仅本地资产清单

[local-only-inventory.json](local-only-inventory.json) 记录从 `alt_cunningham` 提交
`39f1a41ee76b4df98c0de3aeb02537440779b5c9` 排除的源快照。CI 会拒绝任何与这些
SHA-256 之一匹配或进入禁止本地媒体路径的受跟踪文件。

原本地树只保留为效果参考。替换红色资产需要新的绿色护照、来源证据与哈希以及更新的
公开入口；只删除文件不会改变其许可证标签。

## 公开快速案例

公开入口是 `alt-cunningham/ldt-mvp-desktop/` 中的 `/demo`。它只加载
[原创人格](../alt-cunningham/ldt-mvp-desktop/src/quick-case/persona.json)、
[程序化形象](../alt-cunningham/ldt-mvp-desktop/src/quick-case/avatar.json)、
[场景](../alt-cunningham/ldt-mvp-desktop/src/quick-case/scene.json)和
[声景](../alt-cunningham/ldt-mvp-desktop/src/quick-case/soundscape.json)。

公开声音是 `hexgrad/Kokoro-82M-v1.1-zh` 中 Apache-2.0 的 `zf_001` 包，由自托管
Kokoro API 提供。代码、模型检查点和声音包分别记录在
[`kokoro-model-lock.json`](kokoro-model-lock.json),
[`kokoro-voice-zf-001.json`](kokoro-voice-zf-001.json), and
[来源证据](evidence/kokoro-model-provenance.md)。模型和声音二进制由运维方下载，
排除在公开树外。

服务或模型缺失时，页面进入显式 `CAPABILITY_UNAVAILABLE` 状态，绝不静默替换为
浏览器语音合成。服务在使用前校验模型 SHA-256 并报告 CPU/CUDA 能力。

## 撤销或侵权响应

参见[takedown-and-replacement.md](takedown-and-replacement.md)。流程会在替代资产
获批前，使受影响公开面失败关闭。
