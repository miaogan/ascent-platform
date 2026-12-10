# Digital Human 文档导航

本目录只回答一个问题：现在要读哪一类资料。入口、边界和运行时目录以父级
[Digital Human README](../README.md) 为唯一总览；本页负责把文档按生命周期分层，
避免把当前契约、历史方案和实测证据混在一起。

## 文档分层

| 目录 | 收录内容 | 判断标准 |
| --- | --- | --- |
| [`current/`](current/) | 当前开发、运行、接口、RBAC、排障和用户操作说明 | 今天按此文档操作应与代码一致；文件变化时应随实现同步维护 |
| [`research/`](research/) | 历史架构、选型、容量估算、设计评审和路线图 | 保留当时的问题、日期、结论与取舍；不作为当前启动入口 |
| [`evidence/`](evidence/) | 测试、长跑、浏览器场景和验收证据 | 记录实际执行时间、环境、输入和产物；不得把计划或示意写成通过 |

资料的目录决定其“使用方式”，不决定其真伪。`research/` 中的结论可能有价值，
也可能已经被当前实现取代；需要执行命令时先回到 `current/`。

## 当前资料

- [当前架构摘要](current/architecture.md)
- [本地启动与用户指南](current/user-guide.md)
- [服务契约](current/service-contracts.md)
- [RBAC 权限矩阵](current/rbac-matrix.md)
- [媒体输出链路](current/avatar-media-output.md)
- [Live2D 技术验证与使用边界](current/live2d-avatar.md)
- [Live2D 场景证据索引](current/live2d-scenarios.md)
- [人格管理](current/persona-management.md)
- [版本化人格演化](current/persona-evolution.md)
- [脚本索引](current/scripts.md)
- [唱歌运行时准备与启用](current/singing-runtime-setup.md)
- [RVC 翻唱流水线（后端服务内）](../backend/services/singing/rvc-pipeline.md)
- [手机采集 SOP](current/capture-sop.md)
- [OBS 与虚拟设备清单](current/obs-checklist.md)
- [运行时数据目录](current/runtime-data.md)
- [导入来源](current/import-provenance.md)

## 历史调研

- [本地实时数字人架构设计](research/architecture.md)
- [架构现状核对](research/architecture-review.md)
- [Go 编排迁移决策（已终止）](research/go-orchestration-decision.md)
- [架构评估 v2](research/architecture-v2.md)
- [数字人路线图](research/digital-twin-roadmap.md)
- [工作量估算](research/effort-estimate.md)
- [人格内核设计](research/persona-core-design.md)
- [人格三备份容灾设计](research/persona-tri-backup-design.md)
- [唱歌引擎调研](research/singing-engine-survey.md)
- [TTS 与唱歌引擎选型追加](research/tts-engine-options-2026-10-28.md)
- [自造轮子排查](research/wheel-audit.md)
- [曲风改造实验](research/restyle-acestep.md)

## 运行证据

- [`evidence/backend-runtime/`](evidence/backend-runtime/)：后端长跑、媒体和口型检查证据。
  其中[共享内存环基准](evidence/backend-runtime/shm-ring-bench.md)记录**历史** P1.0 原型
  与 `mp.Queue` 的隔离对比数据（Go 编排迁移已终止，见
  [决策记录](research/go-orchestration-decision.md)）；
  [唱歌引擎实测](evidence/backend-runtime/singing-engine-bench.md)记录 SoulX-Singer
  与 RVC 的速度、旋律保持、声线保真和高频对比，以及三处与文档不符的环境事实。
- [`evidence/live2d-avatar/`](evidence/live2d-avatar/)：Live2D 就绪、模型缺失、
  WebGL 不可用和占位状态截图及结果 JSON。

证据文件保留原始采集时间与状态。若复跑结果不同，应新增一份带日期的证据，
不要覆盖旧记录，也不要只保留“最好看”的一次运行。

## 维护规则

1. 当前命令、接口或权限有变化时，同步更新 `current/`；纯讨论和方案留在 `research/`。
2. 新增证据时写清时间、设备、依赖、执行命令、结果和已知缺口。
3. 跨目录链接使用相对路径；移动文档时一起修复 Markdown 链接。
4. 旧目录名只允许出现在明确标注的迁移历史中，不能作为当前入口继续使用。
