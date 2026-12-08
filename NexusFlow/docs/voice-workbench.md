# 共享语音工作台

NexusFlow 管理控制台在 `/voice-workbench` 暴露共享语音生命周期。管理操作需要
`voice:manage`；产品调用方继续使用 `speech:use` 以及稳定 Profile、模型版本、产物
和授权 ID。只有 `speech:use` 的用户获得脱敏的授权预览面，不显示参考哈希、同意
元数据、产物目录或管理操作。

## 工作流

1. 上传获授权的 WAV、MP3、M4A、OGG、FLAC 或 WebM 参考。网关注册租户拥有的
   `asset_id`、SHA-256、内容类型和大小。浏览器在上传前校验格式、50 MiB 上限和
   0.5–30 秒时长。
2. 创建 Voice Profile，包含来源、转写、语言、账号/人格/项目作用域和授权声明。
3. 选择零样本克隆或训练。服务端 `/v1/voices/capabilities` 响应控制可见框架、
   可用性、原因和参数 schema。VoxCPM2 是主框架；CosyVoice2 和 RVC 是显式高级/
   兼容选择。
4. 零样本会创建就绪模型版本。训练会创建独立任务。训练成功后展示稳定产物；只有
   `VOICE_TRAINING_EXECUTOR_UNAVAILABLE` 等阻塞项均不存在时，才能转为就绪版本。
5. 发布需要单独人工确认。回滚会基于所选历史版本追加并发布新版本；旧版本和输出
   保持不可变。
6. 产品授权控制 `preview`、`inference` 和 `train`。预览使用同一稳定语音契约，
   绝不回退到默认音色。
7. 归档写入允许列表审计记录，包含 Profile、参考、授权、产物 ID、模型版本 ID、
   授权 ID 和训练任务 ID。恢复只改变 Profile 状态；推理仍重新检查授权、作用域、
   发布状态和产品授权。

## 管理 API

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/v1/voices/capabilities` | 框架可用性和参数 JSON schema |
| `GET` | `/v1/voices/available` | 对某产品和作用域获授权的脱敏已发布音色（`speech:use`） |
| `GET` | `/v1/voices/artifacts` | 带 SHA-256 和完整性状态的版本/训练产物目录 |
| `GET` | `/v1/voices/training-jobs` | 可恢复任务中心；可选 `profile_id` |
| `GET` | `/v1/voices/training-jobs/:id/log` | 持久化状态时间线和错误摘要 |
| `POST` | `/v1/voices/training-jobs/:id/cancel` | 从已配置执行器请求取消 |
| `POST` | `/v1/voices/profiles/:id/versions/:versionId/rollback` | 追加并发布回滚版本 |
| `POST` | `/v1/voices/profiles/:id/archive` | 写归档记录并停止新推理 |
| `POST` | `/v1/voices/profiles/:id/restore` | 恢复归档 Profile 以重新校验 |

所有路径返回既有 `VOICE_*` 错误封装。没有 `voice:manage` 时拒绝管理；API Key 不能
调用这些端点。

## 迁移

数字人 `ldt-mvp-desktop` 语音模型视图继续作为既有本地状态和回滚的显式兼容入口。
其所有者是语音平台团队；稳定 Profile/授权/产物对账完成且共享预览/推理覆盖现有 UI
后，移除截止时间为 Ascent 1.0 / 2027-01-31。它不得创建新的服务端本地路径。

## 验证

- Go 测试覆盖归档/恢复、只追加回滚、任务列表/日志、产物来源和能力 schema。
- React 测试覆盖权限门禁、动态参数确认、真实任务错误可见性和不含主机路径的产物
  来源。
- 真实 VoxCPM2/PostgreSQL/浏览器证据记录在交付 issue 中；单元测试不等于模型质量
  证据。
