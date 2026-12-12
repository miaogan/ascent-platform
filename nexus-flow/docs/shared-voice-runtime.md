# 共享语音运行时与迁移

本文是 [shared-voice-foundation.md](./shared-voice-foundation.md) 的运行配套文档，
记录初版控制面交付后新增的真实运行时边界。

## 责任归属

| 职责 | 所有者 |
| --- | --- |
| Voice Profile、同意、授权、版本、配额和审计 | NexusFlow `speech-service` |
| VoxCPM2、CosyVoice 和 RVC 模型执行 | NexusFlow `services/voice-worker` |
| 口播稿、停顿、时间线和离线清单 | `code_learning` |
| 人格绑定、对话、口型和媒体编排 | 数字人 / `digital-human` |

分发器从已发布 `VoiceModelVersion` 解析引擎。`speech-service` 打开租户拥有的参考
资产和产物资产，并把字节流式发送给该引擎 Worker。Worker 绝不按 UUID 选择模型，
也绝不接收产品本地文件系统路径。

## 运行时流程

1. 产品发送 `voice_profile_id`、`voice_model_version_id` 和 `product_id`，以及
   账号/人格/项目作用域。
2. `speech-service` 检查 Profile 状态、准确作用域、同意、已发布版本和产品授权。
3. 它解析版本引擎，并把稳定 ID、参考资产字节和可选产物字节以 multipart 发送到
   隔离 Worker。
4. Worker 返回 WAV。`speech-service` 将其保存为新的租户范围输出资产，并追加
   Profile、模型版本、参考资产、产物、训练任务、产品和作用域的审计事实。
5. 产品下载稳定输出资产 ID。

旧 OpenAI 兼容 TTS 端点只在未提供稳定语音 ID 时可用。稳定语音请求绝不会降级到
该提供方。

## 引擎环境

VoxCPM2 与 CosyVoice 的 Python/torch 环境不兼容，因此分别运行 Worker。RVC 是在
CosyVoice 基础语音上执行的转换阶段，需要运行时根目录以及租户的 checkpoint/index
产物。

- VoxCPM2 接受基础模型或包含 `lora_config.json` 的 LoRA ZIP。
- CosyVoice 使用参考资产和可选转写进行零样本合成。
- RVC 接受包含 `.pth` checkpoint 和可选 `.index` 的 ZIP。
- 模型文件、运行时依赖或端点缺失时以 `VOICE_ENGINE_UNAVAILABLE` 失败；Worker 输出
  格式错误时以 `VOICE_ENGINE_REJECTED` 失败。两者都不会转换为默认音色。

`VOICE_TRUST_LOCAL_MODEL_PICKLES=1` 是对包含 pickled `spk2info.pt` 的旧运维自有
CosyVoice checkpoint 的窄范围显式选择。不得用于上传或其他不可信产物。

## 训练分发

`SPEECH_VOICE_TRAINING_URL` 指向 Worker 的 `/v1/training-jobs` API。对 VoxCPM2，
`speech-service` 在调用者租户内解析 Profile 参考和上传样本资产 ID，要求每个样本
都有转写，并把 multipart 音频流式发送给 Worker。只有参考片段的请求以
`VOICE_TRAINING_DATASET_REQUIRED` 失败；参考片段是零样本输入，不是 LoRA 训练。
主机路径绝不跨越此边界。

Worker 构建 16 kHz 数据集，运行现有的受控 VoxCPM2 LoRA 入口，记录 step/loss 输出，
执行总超时和静音输出超时，并在取消时终止完整子进程树。进程成功退出只是第一项检查：
Worker 必须找到真实 `lora_weights.safetensors`，加载该检查点生成非静音 WAV，然后
创建带产物清单和来源的允许列表 ZIP。`speech-service` 在存储资产前校验 ZIP
SHA-256 和必需检查点成员。失败或取消任务不能产生可发布模型版本。

训练运行时路径是显式 Worker 配置：

- `VOICE_VOXCPM_PYTHON`
- `VOICE_VOXCPM_REPO`
- `VOICE_VOXCPM_MODEL_DIR`
- `VOICE_VOXCPM_DATASET_SCRIPT`
- `VOICE_VOXCPM_TRAIN_SCRIPT`
- `VOICE_VOXCPM_EVAL_SCRIPT`
- `VOICE_TRAINING_DIR`

这些不是请求字段，也绝不从租户载荷推断。缺少训练运行时会以可操作错误失败关闭。
Worker 状态按任务持久化；Worker 重启后发现排队/运行中的任务会变为 `failed` 并
记录 `VOICE_TRAINING_WORKER_RESTARTED`。

VoxCPM2 请求结构：

```json
{
  "engine": "voxcpm2",
  "executor": "voxcpm2_lora",
  "idempotency_key": "client-generated-stable-key",
  "config": {
    "reference_asset_id": "tenant-audio-asset-id",
    "language": "zh",
    "framework": "voxcpm2",
    "framework_version": "operator-selected-version",
    "samples": [
      {
        "asset_id": "tenant-training-audio-id",
        "transcript": "exact authorized transcript",
        "language": "zh"
      }
    ],
    "hyperparameters": {
      "steps": 500,
      "batch_size": 1,
      "grad_accum": 16,
      "learning_rate": 0.0001,
      "lora_r": 32,
      "lora_alpha": 32
    }
  }
}
```

`VOICE_TRAINING_DATASET_REQUIRED` 表示只提供了参考片段。
`VOICE_INVALID_TRAINING_SAMPLE` 覆盖缺失、跨租户或不支持的样本资产。
相同租户/Profile/幂等键已存在时返回 `VOICE_TRAINING_DUPLICATE_SUBMISSION`。
`POST /v1/voices/training-jobs/:id/cancel` 请求取消进程树。为兼容 ERIS-27，
也接受 `dataset_asset_ids` 加一个共享 `transcript`，并规范化为逐样本记录。

部署使用
[`deploy/docker-compose.voice-engines.yml`](../deploy/docker-compose.voice-engines.yml)
作为覆盖层。每个引擎镜像必须提供自己的模型依赖；模型和第三方仓库目录以只读方式
挂载。

## 产品迁移

两个产品 TTS 入口现在都使用共享契约：

- `code-learning/scripts/tts/synthesize.py --backend nexusflow`。
- 数字人 `dialogue.tts_engine: nexusflow`。
- 数字人人格参考音固定上传为稳定资产，并通过共享音色页展示创建的 Profile/版本。
  转写与稳定 ID 映射只用于产品回读和绑定，不是第二套语音控制面。
- 数字人 `POST /avatar/media` 把共享 VoxCPM2 输出与 DriveHub 持久性、请求范围
  `/ws/drive` 帧和可播放媒体预览组合。参见
  [avatar-media-output.md](../../digital-human/docs/current/avatar-media-output.md).

默认值也是切换的一部分：`code_learning` CLI 默认 `nexusflow`，数字人
`tts_engine` 默认 `nexusflow`，新产品参考音默认 `tts_nexusflow_engine: voxcpm2`。
`--backend mock` 仅用于测试，不能作为模型证据。

产品保留自己的编排。ERIS-26 已于 2026-12-12 完成本地控制面清理。

| 路径 | 状态 | 结果 |
| --- | --- | --- |
| `code_learning` 本地 VoxCPM2 后端 | 已移除 | 共享入口随 `v0.2.0-rc.2` 发布一个周期后删除本地类和 CLI 参数 |
| 数字人本地参考文件和本地 voice model 状态 | 已移除 | `voice_model_pg.py`、`voice_train_runner.py`、本地模型 schema 和本地参考目录逻辑已删除 |
| 数字人 `voice_train_runner.py` 进程编排 | 已移除 | 训练统一由 NexusFlow 工作台/worker 分发；RVC 只保留离线运维脚本 |
| 旧仅 `voice` 的 TTS 请求 | 兼容期 | 计划 Ascent 1.1 / 2027-03-31 前确认所有已知调用均传稳定 ID |

回滚恢复上一完整产品发布，不删除共享 Profile、版本、授权、审计事件或输出资产。
重新启用时使用相同稳定 ID；产品内不再存在 `voice_ref_backend=local` 开关。

## 管理工作台

NexusFlow 管理控制台在 `/voice-workbench` 通过 `voice:manage` 暴露共享生命周期。
它上传稳定参考资产，根据服务端能力 schema 渲染框架/参数表单，从任务中心恢复训练
任务，按稳定 ID 列出产物，在确认后发布版本，追加回滚版本，管理产品授权，并写入
归档/恢复审计记录。API 与验收边界见 [voice-workbench.md](./voice-workbench.md)。

## 验证

仓库级真实 E2E 命令：

```bash
python nexus-flow/scripts/shared_voice_e2e.py \
  --gateway http://127.0.0.1:18080 \
  --reference /path/to/consented-reference.wav \
  --output-dir /tmp/ascent-voice-e2e
```

它会上传参考，创建一个 Profile 和两个产品授权，发布一个版本，针对同一版本运行
`code_learning` 口播计划批处理和数字人 TTS 适配器，然后检查两个允许推理的审计事件。

ERIS-25 基线运行在 CUDA 上使用真实 VoxCPM2 权重，产生两个非静音 WAV。其训练分发
有意停在 `VOICE_TRAINING_EXECUTOR_UNAVAILABLE`。PostgreSQL 集成测试针对
PostgreSQL 16；模拟提供方和模拟执行器测试单独保留，不计为真实模型训练证据。

最终运行的本地证据：

- Voice Profile：`b0444170-b5e8-4449-a36a-6c9f096d23d6`
- 模型版本：`cda67aee-cda8-4ed6-904d-845e125513f9`
- 参考资产：`f193c616-5cd7-45ba-987d-b0c3b9843259`
- 训练分发任务：`be9d4a4d-019d-4c8e-a621-d5d1caa3f314`，以
  `VOICE_TRAINING_EXECUTOR_UNAVAILABLE` 记录为 ERIS-25 基线阻塞项
- `code_learning` 输出：24 kHz、4.16 秒、非静音
- 数字人输出：48 kHz、4.16 秒、非静音
- 审计：两个产品 ID 各有一个 `voice.tts.inference` 允许事件

CosyVoice 和 RVC 仍受环境门禁。Worker 代码和健康/失败路径已存在，但当前本地
CosyVoice2 checkpoint 在权重加载时失败，且没有可用 RVC checkpoint 产物。在 Worker
冒烟测试通过前，不得把这些路径报告为真实模型已验证。
