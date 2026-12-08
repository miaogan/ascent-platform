# Digital Human 后端

`backend/` 是数字人的 FastAPI 主后端，负责实时采集、对话编排、ASR、TTS、
形象/口型、唱歌、人格领域状态、面向记忆的产品行为和 `frontend/` 使用的本地 API。
它由 `../scripts/start-dev.*` 直接启动，独立于 `../control-plane/` 的 Go
编排实验链。

此后端包含 ERIS-8 NexusFlow 融合适配器。旧模型和记忆适配器仅用于显式开发模式，
绝不是融合运行时降级。`libs/nexusflow.py` 负责认证、Trace、重试、SSE、嵌入、
知识检索和长期记忆调用。运行契约见
[Digital Human 与 NexusFlow 集成](../../docs/digital-human-nexusflow-integration.md)。
带证据、需人工批准的人格演化流程见
[版本化人格演化](../docs/current/persona-evolution.md)。

## 启动

从公开模板创建被忽略的本地配置：

```powershell
Copy-Item configs/default.example.yaml configs/default.yaml
python -m pip install -r requirements.txt
python -m services.supervisor --config configs/default.yaml --dry-run
# 若 nexusflow.enabled 为 true，先验证可达性和认证：
python scripts/check_nexusflow.py --config configs/default.yaml
python -m services.api.main --config configs/default.yaml --port 8766
```

API 默认绑定回环地址。不要把本地控制面直接暴露到网络。

## 测试

```powershell
python -m pytest tests -q
```

修改单一子系统时优先运行聚焦检查：

```powershell
python -m pytest tests/test_backends.py tests/test_memory.py tests/test_persona.py -q
python -m pytest tests/test_persona_evolution.py tests/test_nexusflow.py -q
python -m pytest tests/test_lipsync.py tests/test_api_drive.py -q
```

## 布局

```text
configs/             配置示例；真实本地配置被忽略
contracts/           跨语言服务和消息契约
data/                忽略的本地运行状态、人格记录和授权素材
libs/                对话、记忆、人格、自主性、安全和媒体辅助代码
models/              忽略的本地模型权重
out/                 忽略的临时后端产物
services/api/        本地 FastAPI 应用和领域路由
services/audio/      ASR 和 TTS 适配器
services/avatar/     本地口型和形象引擎
services/singing/    本地唱歌转换适配器
services/dialogue/   实时 ASR -> 模型 -> TTS Worker
scripts/             检查、探测、迁移和本地媒体脚本
tests/               后端与契约测试
```

## 仅本地模型与媒体数据

模型权重、人物肖像、声音参考、人格记录、生成音视频、数据库和缓存均被忽略，不得
提交。本地运行目录只允许获授权材料。资产缺失应产生可见不可用状态，不能替换身份或
静默降级成功。

完整目录边界见父级 [README](../README.md)，运行时数据规则见
[运行时数据目录](../docs/current/runtime-data.md)，运维设置和故障排查见
[用户指南](../docs/current/user-guide.md)。
