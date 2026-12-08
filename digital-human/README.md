# Digital Human

`digital-human/` 是导入 Ascent 单仓的数字人项目，包含 `ldt-mvp` Python 后端、
`ldt-mvp-desktop` React/Electron 客户端、schema、配置示例、测试，以及保留在运行
本地的数字人领域服务。

本快照包含 NexusFlow 融合适配器。`nexusflow.enabled: true` 时，文本生成、流式
输出、嵌入、知识检索和长期记忆使用 NexusFlow；平台不可用时返回结构化
`CAPABILITY_UNAVAILABLE`。旧直接模型、本地向量和启发式适配器只用于显式开发模式。
运行契约见
[Digital Human 与 NexusFlow 集成](../docs/digital-human-nexusflow-integration.md)。

公开演示入口为 `/demo`：原创人格使用程序化 SVG 形象渲染，配合确定性本地对话、
自托管 Kokoro TTS 和音频驱动口型/表情动画。它不加载导入的角色模型，也不依赖旧
演示后端。参见[公开快速案例运行手册](../docs/public-digital-human-quick-case.md)。

## 产品边界

数字人应用负责：

- 实时采集、形象渲染、WebSocket 驱动帧和媒体节奏；
- ASR、TTS、口型、唱歌转换等延迟敏感的媒体流水线；
- 人格配置、关系状态、授权记录和本地用户可见产品状态。

融合模式下，NexusFlow 负责可移植 AI 与检索基础设施：

- 文本生成与流式输出；
- 嵌入、知识检索、重排和引用；
- 长期记忆抽取与召回；
- 需要持久平台工作流时的 Agent 与工作流执行；
- Trace、权限、配额和用量审计。

在 NexusFlow 提供带文档化 GPU、流式和延迟契约的显式媒体接口前，ASR、TTS、口型、
面部生成和唱歌转换保留在本地。

## 仓库布局

```text
digital-human/
  ldt-mvp/                 Python 后端、领域库、schema 和测试
  ldt-mvp-desktop/         React 与 Electron 客户端
  docs/                    公开集成和运维文档
  initdb/                  数据库 schema 快照
  start-dev.* / stop-dev.* 本地启动脚本
```

兼容目录和包标识 `ldt-mvp`、`ldt-mvp-desktop` 继续保留；当前产品/模块显示名统一为
“数字人 / Digital Human”。

## 仅本地资产

公开树有意排除第三方角色模型、人物肖像、声音参考、人格记录、录音、截图、生成媒体
和模型权重。本仓库没有重新分发这些资产的许可。

机器可读白名单、权利矩阵、哈希和证据位置见
[受管资产护照](../assets/asset-passports.json)。许可证未知或不完整会使 CI 失败。
仅本地来源清单和下架流程索引在[资产控制指南](../assets/README.md)。

本地验证时，只能把获授权资产放入被忽略的运行目录，例如：

```text
ldt-mvp/data/consent/
ldt-mvp/data/figure/
ldt-mvp/data/persona/
ldt-mvp/data/voices/
ldt-mvp/models/
ldt-mvp-desktop/public/models/personas/
ldt-mvp-desktop/public/models/live2d/
ldt-mvp-desktop/public/vendor/live2dcubismcore.min.js
ldt-mvp/out/
outputs/
```

只能使用你拥有或获授权使用的材料。本地资产缺失可能使形象、语音、人格或媒体功能
不可用；应用必须报告该状态，不能替换为其他人的容貌或声音。

## 本地开发

前置条件为 Python 3.11 或 3.13、Node.js 18 或更新版本；可选 Docker Desktop 用于
PostgreSQL 和媒体依赖。

在本目录运行：

```powershell
Copy-Item ldt-mvp/configs/default.example.yaml ldt-mvp/configs/default.yaml
cd ldt-mvp
python -m pip install -r requirements.txt
# 融合模式下设置 nexusflow.enabled 和 NEXUSFLOW_* 环境变量。
python scripts/check_nexusflow.py --config configs/default.yaml
python -m services.api.main --port 8766
```

在另一个终端：

```powershell
cd digital-human/ldt-mvp-desktop
npm ci
npm run dev
```

仓库内示例只是模板。启动模型或媒体服务前检查所有路径和密钥占位符。NexusFlow
不可用时融合模式绝不降级；本地 ASR/TTS/形象/唱歌服务仍是唯一受支持媒体路径。

仅为公开演示：

```powershell
cd digital-human/ldt-mvp
scripts\setup_tts_cpu.bat
scripts\serve_kokoro.bat --device cpu --warm
```

在另一个终端从仓库根目录运行：

```powershell
cd digital-human/ldt-mvp-desktop
npm ci
npm test
npm run dev
```

打开输出的 URL 并进入 `/demo`。受限 Live2D/VRM/声音对比路径只有在获授权媒体放入
被忽略本地目录后，才能使用显式 `VITE_LDT_PROFILE=local` 构建。

Live2D 技术验证及其独立模型/SDK 许可边界见
[docs/live2d-avatar.md](docs/live2d-avatar.md)。就绪、回滚、WebGL 和模型缺失状态
的浏览器截图见 [docs/live2d-scenarios.md](docs/live2d-scenarios.md)。

## 测试

```powershell
cd digital-human/ldt-mvp
python -m pytest tests -q

cd ../ldt-mvp-desktop
npm test
npm run lint
npm run typecheck
npm run build
```

根仓库检查：

```powershell
python scripts/check-public.py
python scripts/check-docs.py
python scripts/check-naming.py
python scripts/check-assets.py
```

## 文档

- [导入来源与排除项](docs/import-provenance.md)
- [版本化人格演化](docs/persona-evolution.md)
- [人格管理控制台](docs/persona-management.md)
- [NexusFlow 集成设计](../docs/digital-human-nexusflow-integration.md)
- [用户指南](docs/user-guide.md)
- [脚本索引](docs/scripts.md)
- [Live2D 浏览器场景](docs/live2d-scenarios.md)
- [后端指南](ldt-mvp/README.md)

除另有明确书面授权外，所有人物、声音、人格和第三方角色资产均仅限本地、不得公开、
不得交付且不得商用。
