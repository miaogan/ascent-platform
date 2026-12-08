# 导入来源

本目录是仅本地 `alt_cunningham` 仓库的过滤快照。公开树有意省略工作站绝对路径；
任务记录为审查者保留准确源位置。

## 基线

| 项目 | 值 |
| --- | --- |
| 源仓库 | 名为 `alt_cunningham` 的本地 Git 仓库 |
| 源分支 | `master` |
| 源 HEAD | `39f1a41ee76b4df98c0de3aeb02537440779b5c9` |
| 源 HEAD 的受跟踪文件 | 506 |
| 源 HEAD 的受跟踪总字节数 | 24,595,529 |
| 过滤后导入路径 | 392 |
| 过滤后导入字节数 | 8,262,601 |
| 导入日期 | 2026-12-03 |
| 目标根目录 | `alt-cunningham/` |

源工作区在导入前后均保持干净。源仓库没有远端，且未被修改。

## 导入方法

导入使用当前文件快照，不发布源历史：

1. 枚举受跟踪源文件，并记录 HEAD 和字节数。
2. 使用 `git archive` 导出受跟踪树。
3. 解压到新产品根 `alt-cunningham/`。
4. 移除未许可或私有内容以及机器相关历史材料。
5. 使用 `git mv` 规范化可安全调整的文档和夹具路径。
6. 把过滤快照提交到独立 Ascent 任务分支。

源 `.git`、提交历史、reflog、stash、远端凭据或工作区缓存都不会进入公开仓库。

## 排除项

选择前已审计源树和以下材料类型。以下内容有意排除：

- 第三方 Live2D 角色模型、贴图、动作和声明；
- VRM 约束示例模型；
- 人物或合成肖像图片和嘴部区域缓存；
- 已提交的人格记录；
- 口型测试视频和生成视觉证据；
- 源码、样本、输出、录音、截图和模型权重目录；
- 真实环境文件、密钥、数据库、缓存、虚拟环境、日志、构建产物和归档；
- 人物/声音授权证据和声音参考材料；
- 历史 Agent 交接记录和机器相关开发报告；
- 专门提取或获取第三方角色声音的脚本；
- 依赖被排除第三方角色模型的功能 UI 探针；
- 包含嵌入模型 API Key 的旧人格演示脚本。

源仓库仍在原位置保留这些文件。公开开发必须把获授权替代材料放在被忽略本地路径，
参见项目 [README](../README.md)。

## 命名变更

导入路径遵循根[命名规范](../../docs/naming.md)。安全快照批次使用 `git mv` 并更新
引用：

- `docs/SCRIPTS.md` 改为 `docs/scripts.md`；
- `docs/USER-GUIDE.md` 改为 `docs/user-guide.md`；
- `ldt-mvp/docs/evidence/lipsync_check.csv` 改为
  `ldt-mvp/docs/evidence/lipsync-check.csv`；
- `ldt-mvp/services/singing/RVC_PIPELINE.md` 改为
  `ldt-mvp/services/singing/rvc-pipeline.md`。

`alt-cunningham`、`ldt-mvp` 和 `ldt-mvp-desktop` 是兼容契约。Python 包、React
组件文件名、TypeScript 模块、锁文件、生成文件、环境变量、API 路由、数据库标识
和外部服务名继续沿用各自语言或运行时约定。

## 公开树规则

本目录只允许源码、配置示例、公开文档、schema 和最少量的合成测试夹具。本地演示
所需文件必须保持被忽略，且未经明确授权不得附加到 issue、作为演示资产发布或作为
商业材料交付。
