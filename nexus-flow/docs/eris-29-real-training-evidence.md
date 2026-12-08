## ERIS-29 真实训练证据

本证据于 2026-12-06 从 ERIS-25 基线
`33e0430e8b5b6054d1fc5e6168123b122248655e` 收集。

### ERIS-30 纠正

首个 ERIS-29 产物是进程执行的历史证据，不是训练后 LoRA 适配器的证据。不得作为
最终成功训练产物使用：

- 已拒绝训练任务：`cf5987d4-87b4-48a2-b867-56ff5c74db6e`
- 已拒绝产物资产：`3f75092b-9427-4828-87e6-5f861e6f88d7`
- 已拒绝产物 SHA-256：
  `652d6ba1ef1b758abb11757ee59c1c4209a4ae6afd5a0c7a419181159b2f1cd9`
- 已拒绝模型版本：`67a93d6b-1b68-4798-82e6-49732945248e`

该次运行虽然记录了真实前向、反向、梯度范数和零退出码，但 192 个 `lora_B` 张量
全部保持为零。VoxCPM2 计算 `base + scale * B(A(x))`，因此该适配器在功能上等同于
初始化状态和基础模型。

### 根因

生成的一步配置使用 `warmup_steps: 5`。官方训练器的 `LambdaLR` 在 step 0 把学习率
初始化为零，然后才在优化器步骤后推进调度器。只请求一次更新时，第一次也是唯一的
`AdamW.step()` 因而以 `lr=0.0` 执行。

优化器状态仍被创建并推进到 step 1，梯度非零（`grad_norm=0.099874`），但没有任何
参数改变。这解释了为何文件存在、大小、可加载性甚至优化器日志都看似成功，而保存
的适配器仍停留在初始化。

ERIS-30 应用三项修复：

- Warmup 上限改为 `steps - 1`，因此一步冒烟不使用 warmup，每个请求的短训练至少
  执行一次非零学习率更新。
- 共享 Worker 校验 safetensors 结构，并在推理或收集产物前要求有限值检查和
  非零 `lora_B` 范数。全零 B 检查点返回 `VOICE_TRAINING_LORA_NOT_UPDATED`。
- Worker 在后台预热中计算不可变基础模型文件指纹，避免大文件使最终归档期间状态轮询
  不可用。

### 环境

- GPU：NVIDIA GeForce RTX 4070 Laptop GPU，8 GiB
- Python：3.10.22
- PyTorch：2.5.1+cu121，可用 CUDA 12.1
- 基础模型：本地 VoxCPM2 `model.safetensors` 和 `audiovae.pth`
- 数据库：一次性本地容器中的 PostgreSQL 16
- 训练数据：由 `nexus-flow/scripts/generate_voxcpm_training_smoke.py` 生成八个确定性
  合成谐波/共振峰片段
- 训练数据来源：`contains_human_voice=false`；未使用真人录音或克隆声音

现有本地 `gdg` 录音在仓库中没有同意证据，因此有意未使用。

### 纠正后的真实训练与产品链路

显式启用的集成测试通过 Go speech service、真实 PostgreSQL 16 存储、共享语音
Worker、检查点有效性门禁、产物校验、模型版本发布和产品 TTS 推理运行训练：

```bash
VOICE_REAL_TRAINING_TEST=1 \
VOICE_TEST_DATABASE_URL=postgres://... \
VOICE_TEST_WORKER_URL=http://127.0.0.1:19910 \
VOICE_TEST_WORKER_TOKEN=... \
VOICE_TEST_TRAINING_CORPUS=D:/work_space/_tmp_eris30_runtime/corpus \
VOICE_TEST_OBJECT_STORE=D:/work_space/_tmp_eris30_runtime/objects \
go test ./internal/speech -run '^TestRealVoxCPMTrainingProductChain$' -v
```

结果：

- 数据集：保留 8/8，0.6 分钟，16 kHz；一步训练不划验证集
- 请求的真实更新步数：1
- 训练损失：`loss/diff=0.328685`、`loss/stop=0.130228`
- 梯度范数：`0.099874`
- 训练时间：52.72 秒
- 检查点推理时间：29.25 秒
- LoRA 张量：共 384 个，192 个 `lora_A`、192 个 `lora_B`
- 非零 `lora_B` 元素：417,678
- `lora_B` 最大绝对值：`0.00009999985923059285`
- `lora_B` L2 范数：`0.06436661066360656`
- 初始 `lora_B` 最大绝对值：`0.0`
- `changed_from_initialization`: `true`
- `lora_B` fingerprint SHA-256:
  `6d600a734d3454d09265f3024eb92f05b570a38c3dd18234c8388e1e9483fefb`
- 检查点演示：48 kHz、2.56 秒、峰值 `0.399078`、RMS `0.052036`、非静音
- 训练任务：`b440cbc9-b127-4051-91ed-1430cd706d44`，状态 `succeeded`，100%，
  无错误码
- 产物资产：`a01fbd19-58db-4cb4-a724-c4f4fd2e2abd`
- 产物大小：`4057127` 字节
- Artifact SHA-256:
  `c58672a0c5fcd271ea19cc43934f0eedf28176969b3aa5ac10e92d8ef3d99a9b`
- LoRA weights SHA-256:
  `9699e8c51568e26caa491e5c7851fb097377930b0eebab2dec01f4c9d1e7a97b`
- Base model config SHA-256:
  `405f0dcd92f7feba6011ed4eac5c8d4f74cba9712f07fd5cfa3063bbdd95402c`
- Base weights SHA-256: `model.safetensors`
  `f7f964cfa9da23653baec6e6f7750719977ad944ed9f95fe52fe3a620506891d`,
  `audiovae.pth`
  `94b5d51e107e0507d4acc976cfdadb64edd6fd06d1f751dadbf2fd1594274bf1`
- 模型版本：`d7b8ca9c-0be9-4632-8013-1014789e58b0`，版本 1，`published`，绑定
  到纠正后的产物
- 产品推理资产：`d8eba184-8b2a-4d14-910f-74b75db5c034`
- 产品推理 WAV：48 kHz、6.4 秒、峰值 `0.729401`、RMS `0.151485`、非静音
- Product inference WAV SHA-256:
  `df73622dc84eb5ebbad13c19f1865cf00f4758933449addc3efbcbaac9115efa`

检查点推理日志报告 `Loaded 384 LoRA parameters, skipped 0`。Worker 侧门禁用
`VOICE_TRAINING_LORA_NOT_UPDATED` 拒绝旧零 B 检查点；反例测试还验证结构有效但
`lora_B` 全零的 safetensors 绝不会进入推理、归档或成功状态。

### 验证

- Real GPU + PostgreSQL 16 + Go speech service + shared worker +
  artifact/version + product TTS:
  `TestRealVoxCPMTrainingProductChain` PASS
- Voice worker protocol and training gate tests: 14 PASS
- `ruff check nexus-flow/services/voice-worker`: PASS
- `go test ./...` in `nexus-flow/backend`: PASS

### 取消

一个独立的 100 步真实任务在 VoxCPM2 模型启动期间取消：

- 训练任务：`4396d2e7-72ed-40cf-bffa-56c6d83766b3`
- 终态：`cancelled`，进度 15%
- 进程树已终止，临时输入已删除
- 取消任务的产物端点返回 HTTP 404

### 解释与限制

纠正后的运行证明共享 VoxCPM2 路径执行真实非零 LoRA 更新、保存并重新加载变更权重、
归档必需证据、持久化不可变 PostgreSQL 版本，并从已发布产物提供推理。

这不是音质结论。对六秒合成音执行一步更新足以做闭环测试，但不能证明说话人相似度或
韵律。生产质量训练仍需要获同意语料和正常训练预算。
