# 运行时数据目录

运行时数据与源码分属不同生命周期。源码可重建、可审查；模型权重、人物素材、
数据库、日志和生成媒体通常体积大、含隐私或受第三方许可约束，因此只允许保存在
被忽略的本地目录。

## 目录约定

| 目录 | 内容 | Git 状态 |
| --- | --- | --- |
| `backend/data/` | 记忆、人格状态、授权素材、备份、提案和测试基线 | 目录骨架可按规则跟踪，真实运行数据忽略 |
| `backend/models/` | ASR、TTS、口型、人脸和唱歌模型权重 | 仅保留 `.gitkeep`，权重忽略 |
| `backend/out/` | 后端临时音视频、检查结果和可重跑产物 | 除 `.gitkeep` 外忽略 |
| `backend/outputs/` | 后端子模块产生的批次输出与缓存 | 本地运行目录，忽略 |
| `frontend/public/models/` | 前端 Live2D/VRM 人格模型 | 含第三方或人物素材时忽略 |
| `frontend/public/vendor/live2dcubismcore.min.js` | Cubism Core 专有运行时 | 本地获取，忽略 |
| `digital-human/outputs/` | 跨前后端验证截图、结果 JSON 和缓存 | 忽略；正式摘录复制到 `docs/evidence/` 后才跟踪 |

`docs/evidence/` 与 `digital-human/outputs/` 不能混用：前者是可审查、已筛选并带
来源说明的仓库证据；后者是本机可清理工作区，可能包含无关截图、缓存或未授权素材。

## 配置与容器

- 后端模板是 `backend/configs/default.example.yaml`；真实
  `backend/configs/default.yaml` 被忽略。
- `digital-human/docker-compose.yml` 只挂载 `initdb/` 和 PostgreSQL volume，
  不把模型或媒体目录打进镜像。
- `nexus-flow/deploy/docker-compose.speech-local.yml` 以 `digital-human/backend/`
  为 Kokoro 构建上下文，并以只读 volume 挂载模型字节。
- `backend/.dockerignore` 和 `backend/.gitignore` 同时排除模型、数据、输出、
  缓存与虚拟环境；迁移目录时必须同步检查这两层规则。

## 本地素材规则

只能使用自己拥有或已获授权的人物、声音和模型。缺失资产必须显示为不可用或
占位状态，不能替换成其他人的身份，也不能把“回退成功”写成真实能力通过。
需要归档为公开证据时，只保留不含个人数据、已获授权且能说明来源的最小产物。
