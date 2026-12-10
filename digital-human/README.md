# Digital Human

`digital-human/` 是导入 Ascent 单仓的 Web-only 数字人项目。当前结构把 React/Vite
浏览器前端、FastAPI 主后端、当前文档、历史调研和运行证据分开，避免再通过旧产品
代号判断模块用途。项目不再提供 Electron 桌面壳或 Go 控制面。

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
  frontend/              React + Vite 浏览器前端
  backend/               FastAPI、领域逻辑和本地媒体服务
  docs/
    README.md            文档分类与导航
    current/             当前开发、运行、接口、RBAC 和用户说明
    research/            历史架构、选型和设计调研
    evidence/            测试、运行和验收证据
  scripts/               前后端本地启停脚本
  initdb/                PostgreSQL schema 快照
  docker-compose.yml     本地 PostgreSQL
```

浏览器客户端通过 HTTP/WebSocket 访问 `backend/`。`start-dev` 只启动 PostgreSQL、
FastAPI 和一个 Vite 浏览器开发服务器；生产构建输出 `frontend/dist/` 静态资源，
由同源 Web 服务器或反向代理托管。产品显示名统一为“数字人 / Digital Human”；
已删除的桌面和 Go 实验路径只在[命名迁移清单](../docs/naming-migration.md)中保留历史。

## 仅本地资产

公开树有意排除第三方角色模型、人物肖像、声音参考、人格记录、录音、截图、生成媒体
和模型权重。本仓库没有重新分发这些资产的许可。

机器可读白名单、权利矩阵、哈希和证据位置见
[受管资产护照](../assets/asset-passports.json)。许可证未知或不完整会使 CI 失败。
仅本地来源清单和下架流程索引在[资产控制指南](../assets/README.md)。

本地验证时，只能把获授权资产放入被忽略的运行目录，例如：

```text
backend/data/consent/
backend/data/figure/
backend/data/persona/
backend/data/voices/
backend/models/
frontend/public/models/personas/
frontend/public/models/live2d/
frontend/public/vendor/live2dcubismcore.min.js
backend/out/
backend/outputs/
outputs/
```

只能使用你拥有或获授权使用的材料。本地资产缺失可能使形象、语音、人格或媒体功能
不可用；应用必须报告该状态，不能替换为其他人的容貌或声音。
各运行目录的跟踪规则和清理边界见[运行时数据目录](docs/current/runtime-data.md)。

## 本地开发

前置条件为 Python 3.11 或 3.13、Node.js 18 或更新版本，以及 Docker Engine 或
Docker Desktop（用于 PostgreSQL 和媒体依赖）。浏览器需支持项目使用的 WebGL。

一键启动前后端：

```powershell
.\digital-human\scripts\start-dev.bat
```

```bash
bash digital-human/scripts/start-dev.sh
```

手工启动后端：

```powershell
Copy-Item backend/configs/default.example.yaml backend/configs/default.yaml
cd backend
python -m pip install -r requirements.txt
# 融合模式下设置 nexusflow.enabled 和 NEXUSFLOW_* 环境变量。
python scripts/check_nexusflow.py --config configs/default.yaml
python -m services.api.main --port 8766
```

在另一个终端：

```powershell
cd digital-human/frontend
npm ci
npm run dev
```

仓库内示例只是模板。启动模型或媒体服务前检查所有路径和密钥占位符。NexusFlow
不可用时融合模式绝不降级；本地 ASR/TTS/形象/唱歌服务仍是唯一受支持媒体路径。

仅为公开演示：

```powershell
cd digital-human/backend
scripts\setup_tts_cpu.bat
scripts\serve_kokoro.bat --device cpu --warm
```

在另一个终端从仓库根目录运行：

```powershell
cd digital-human/frontend
npm ci
npm test
npm run dev
```

打开输出的 URL 并进入 `/demo`。受限 Live2D/VRM/声音对比路径只有在获授权媒体放入
被忽略本地目录后，才能使用显式 `VITE_LDT_PROFILE=local` 构建。

要在直播间看到鲸鱼娘舞台，仓库不分发该模型（CC BY-NC-SA 4.0，非商业），由你自行
拉取并接受条款：

```powershell
cd digital-human/frontend
npm run fetch:whale-girl   # 展示条款 → 确认 → 校验哈希落盘 → 写 .env.local
npm run dev                # 打开 /room
```

许可边界与条款细节见[许可说明](../docs/licensing.md#鲸鱼娘用户自行拉取仓库只保持兼容)。

Live2D 技术验证及其独立模型/SDK 许可边界见
[当前 Live2D 指南](docs/current/live2d-avatar.md)。就绪、回滚、WebGL 和模型缺失
状态的浏览器截图见[场景证据索引](docs/current/live2d-scenarios.md)。

## 测试

```powershell
cd digital-human/backend
python -m pytest tests -q

cd ../frontend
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

- [文档导航与分类规则](docs/README.md)
- [当前架构摘要](docs/current/architecture.md)
- [导入来源与排除项](docs/current/import-provenance.md)
- [版本化人格演化](docs/current/persona-evolution.md)
- [人格管理控制台](docs/current/persona-management.md)
- [NexusFlow 集成设计](../docs/digital-human-nexusflow-integration.md)
- [用户指南](docs/current/user-guide.md)
- [脚本索引](docs/current/scripts.md)
- [Live2D 浏览器场景](docs/current/live2d-scenarios.md)
- [后端指南](backend/README.md)

历史资料位于 `docs/research/`，运行证据位于 `docs/evidence/`。两者都不会被当作
当前启动入口；需要判断今天能运行什么时，从 `docs/current/` 开始。

除另有明确书面授权外，所有人物、声音、人格和第三方角色资产均仅限本地、不得公开、
不得交付且不得商用。
