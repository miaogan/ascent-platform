# 共享语音底座（Ascent Voice Foundation）

本文定义 `code_learning` 与数字人共用的声线资产、授权、模型版本、训练、
推理和审计边界。目标不是合并两个产品，而是让两个产品调用同一套 NexusFlow
能力，同时继续拥有各自的稿本、时间轴、人格、唇形和实时编排。

## 1. 所有权边界

| 能力 | 唯一所有者 | 产品侧职责 |
| --- | --- | --- |
| 参考音二进制和稳定 `asset_id` | NexusFlow `asset` | 上传后只保存 ID |
| 声线 Profile、来源、授权状态/凭证/有效期 | NexusFlow 共享语音层 | 展示、选择、发起授权审批 |
| 产品授权（product/account/persona/project scope） | NexusFlow 共享语音层 | 声明实际调用作用域 |
| 模型/LoRA 制品、模型版本、发布/退休 | NexusFlow 共享语音层 | 发起导入或训练，不保存本机 checkpoint 路径 |
| 训练任务生命周期和指标 | NexusFlow 共享语音层 | 调度具体训练执行器并回写状态 |
| 推理、输出音频资产、租户配额和审计 | NexusFlow `speech-service` | 只接收稳定 ID |
| 口播稿、情绪/停顿、句级时间轴、批量 manifest | `code_learning` | 保留 |
| 人格绑定、实时对话、唇形/表情/动作 | 数字人 | 保留 |

### 1.1 现状审计

| 位置 | 现状 | 处理 |
| --- | --- | --- |
| `code-learning/scripts/tts/train_voxcpm_lora.py`、`infer_voxcpm.py`、`eval_voxcpm_lora.py` | VoxCPM2 数据、训练、推理和评估直接操作本机目录 | 通用训练/模型/推理职责迁入共享层；脚本保留为受控执行器 |
| `code-learning/scripts/tts/synthesize.py` | 口播编排和 VoxCPM 后端耦合在同一文件 | 本地 VoxCPM 后端已在 v0.2.0 周期后删除；只保留 `nexusflow` 与测试用 `mock` |
| `code-learning/scripts/tts/make_audio.py`、计划/聚合/manifest 脚本 | 产品发布流水线 | 保留 |
| 数字人 `services/audio/tts.py` | CosyVoice、Kokoro、Edge、GPT-SoVITS 和参考音热切换重复实现 | 新增 `NexusFlowTTS` 适配器；旧引擎进入受控兼容期 |
| 数字人 `libs/voice_model_pg.py`、`libs/voice_train_runner.py` | 本地 voice model 状态机、RVC 训练和审计与产品库绑定 | 已删除；产品不再启动或暴露本地训练控制面 |
| 数字人 `services/api/routers/voice_model.py`、`voice_ref.py` | 12 个模型端点和本地参考音 CRUD | 已收敛为稳定 ID 映射、列表、绑定和共享试听适配器 |
| `digital-human/initdb/002_voice_model.sql` | 本地 `voice_model`、训练任务和审计表 | 已从新安装 schema 删除；已有数据库表不主动删除，保留历史可读性 |
| NexusFlow `internal/asset`、`internal/gateway`、`internal/speech` | 已有租户资产、权限、TTS、配额和能力审计 | 在其上扩展，不新建第二套运行栈 |

## 2. 稳定数据模型

- `VoiceProfile`：租户内稳定声线身份。保存 `reference_asset_id`、参考音
  SHA-256、来源、授权状态、授权凭证 `asset_id` 和授权过期时间。
- `ProductGrant`：允许哪个产品的哪个 account/persona/project 作用域执行
  `preview`、`inference` 或 `train`。空作用域字段表示该产品租户内通配，
  非空 Profile 作用域仍会再次校验。
- `VoiceModelVersion`：不可变版本，固定 `engine`、`mode`、训练任务和模型
  制品 `artifact_asset_id`。发布一个版本会自动把同 Profile 的旧发布版本置为
  `retired`；已有输出资产继续保留原版本 ID。
- `TrainingJob`：`queued -> running -> succeeded|failed|cancelled`，保存执行器、
  进度和评估指标。
- `VoiceAuditEvent`：追加写。记录产品、作用域、Profile、模型版本、调用结果、
  trace 和输出资产；不复制参考音、授权凭证内容或训练数据。

二进制资产只有稳定 ID 过边界。参考音使用 `/v1/assets`，模型/LoRA 包使用
`/v1/voices/artifacts`。产品不得读取或持久化对象键、本机路径或 checkpoint 目录。

## 3. API

管理接口需要 `voice:manage`，推理接口需要 `speech:use`。管理接口仅管理员或
内置 editor 角色可用；API Key 只能用于已授权的推理和音频资产读取。

### 3.1 上传参考音与模型制品

```bash
curl -X POST "$GATEWAY/v1/assets" \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@speaker.wav"

curl -X POST "$GATEWAY/v1/voices/artifacts" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/octet-stream" \
  -F "file=@speaker-lora.safetensors"
```

响应中的 `asset_id` 是后续唯一引用。
参考音上限 50 MiB；单个模型/LoRA 制品上限 2 GiB。服务端流式写对象存储，不把
制品整体放进 JSON 或数据库。

### 3.2 创建 Profile

```bash
curl -X POST "$GATEWAY/v1/voices/profiles" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "共享旁白",
    "account_id": "account-1",
    "persona_id": "persona-1",
    "project_id": "project-1",
    "reference_asset_id": "asset-reference",
    "reference_source": "studio-session-2026-12",
    "authorization": {
      "status": "verified",
      "source": "signed-release-v3",
      "evidence_asset_id": "asset-consent",
      "expires_at": "2027-12-31T00:00:00Z"
    }
  }'
```

`authorization.status` 只接受 `documented`、`verified` 或 `revoked`。来源必填；
 revoked、缺失、来源为空或过期时，发布和推理都会 fail closed。
WAV 参考音会解析 `fmt`/`data` 块并校验 0.5–30 秒；其他已支持格式至少要求
非空的最小可用体积。音频上传阶段已经做真实文件头检测，扩展名和 Content-Type
不能替代字节校验。

授权变化使用同一端点更新：

```bash
curl -X PUT "$GATEWAY/v1/voices/profiles/$PROFILE_ID/authorization" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"status":"revoked","source":"owner-revocation-2026-12-06"}'
```

撤销后下一次推理立即返回 `VOICE_AUTHORIZATION_REVOKED`，不需要等待缓存过期。

### 3.3 授权产品

```bash
curl -X POST "$GATEWAY/v1/voices/profiles/$PROFILE_ID/grants" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "product_id": "code_learning",
    "account_id": "account-1",
    "persona_id": "persona-1",
    "project_id": "project-1",
    "permissions": ["preview", "inference"]
  }'
```

同一 Profile 再创建一条 `product_id=alt_cunningham` 的 grant，即可让两个产品按
各自作用域使用同一参考音和同一模型版本。

### 3.4 创建、发布模型版本

零样本模型直接以 Profile 的参考音推理：

```bash
curl -X POST "$GATEWAY/v1/voices/profiles/$PROFILE_ID/versions" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "engine": "voxcpm2",
    "mode": "zero_shot",
    "status": "ready",
    "quality": {"similarity": 0.91, "evaluator": "offline-batch-v1"}
  }'

curl -X POST \
  "$GATEWAY/v1/voices/profiles/$PROFILE_ID/versions/$VERSION_ID/publish" \
  -H "Authorization: Bearer $TOKEN"
```

训练或导入模型必须提供同租户 `artifact_asset_id`。训练模式还需提供已成功的
`training_job_id`，且任务 Profile 与 engine 必须匹配。

### 3.5 训练任务

```bash
curl -X POST "$GATEWAY/v1/voices/profiles/$PROFILE_ID/training-jobs" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"engine":"rvc","executor":"local_gpu","config":{"epochs":20}}'

curl -X PATCH "$GATEWAY/v1/voices/training-jobs/$JOB_ID" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"status":"running","progress":15}'

curl "$GATEWAY/v1/voices/training-jobs/$JOB_ID" \
  -H "Authorization: Bearer $TOKEN"
```

### 3.6 TTS

```bash
curl -X POST "$GATEWAY/v1/audio/speech" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "text": "共享声线已在两个产品中生效。",
    "voice_profile_id": "voice-profile-id",
    "voice_model_version_id": "voice-model-version-id",
    "product_id": "code_learning",
    "account_id": "account-1",
    "persona_id": "persona-1",
    "project_id": "project-1",
    "operation": "inference",
    "format": "wav"
  }'
```

响应固定返回新的 `asset_id`、`voice_profile_id`、`voice_model_version_id`、
`voice_model_version`、模型/供应商和计费事实。旧调用仍可只传 `voice`，但在
共享路径中 `voice_profile_id`、`voice_model_version_id` 和 `product_id` 是必填三元组。
旧字段 `voice_model_id` 作为同一版本 ID 的兼容别名保留。
`operation` 可取 `preview` 或 `inference`，分别校验同名 grant 权限；缺省为
`inference`。

### 3.7 审计

```bash
curl "$GATEWAY/v1/voices/audit?profile_id=$PROFILE_ID&limit=100" \
  -H "Authorization: Bearer $TOKEN"
```

## 4. 失败语义

| 错误码 | HTTP | 含义 |
| --- | --- | --- |
| `VOICE_NOT_FOUND` | 404 | 当前租户不存在该 Profile |
| `VOICE_MODEL_NOT_FOUND` | 404 | 当前租户/Profile 下不存在该版本或训练任务 |
| `VOICE_MODEL_NOT_PUBLISHED` | 409 | 模型版本尚未发布，或已退休 |
| `VOICE_AUTHORIZATION_MISSING` | 403 | 授权状态/来源缺失 |
| `VOICE_AUTHORIZATION_EXPIRED` | 403 | 授权已过期 |
| `VOICE_AUTHORIZATION_REVOKED` | 403 | 授权已撤销 |
| `VOICE_PRODUCT_FORBIDDEN` | 403 | 产品没有 inference grant |
| `VOICE_SCOPE_FORBIDDEN` | 403 | account/persona/project 不匹配 |
| `VOICE_INVALID_STATE` | 409 | Profile 已归档或版本状态不允许当前动作 |
| `VOICE_INVALID_REFERENCE` | 400 | 参考音不是当前租户的合法音频资产 |
| `VOICE_ARTIFACT_NOT_FOUND` | 404 | 模型制品不是当前租户资产 |
| `VOICE_INVALID_TRAINING_STATE` | 409 | 训练任务或状态迁移非法 |
| `INVALID_SPEECH_REQUEST` | 400 | 请求结构、格式、长度或稳定 ID 组合非法 |

不存在“找不到授权就使用默认音色”的行为。推理失败不会写伪音频，也不会跨租户
回退到其他 Profile。

## 5. 产品接入

### code_learning

口播批量流水线保留 `synthesize.py` 的产品编排，新增后端：

```bash
python scripts/tts/synthesize.py \
  --backend nexusflow \
  --nexusflow-url "$NEXUSFLOW_BASE_URL" \
  --nexusflow-token "$NEXUSFLOW_ACCESS_TOKEN" \
  --nexusflow-voice-profile "$VOICE_PROFILE_ID" \
  --nexusflow-voice-model "$VOICE_MODEL_VERSION_ID" \
  --nexusflow-product code_learning
```

脚本仍负责情绪/停顿、批量混音、句级时间轴、manifest 和 AI 标识。本地
`--backend voxcpm` 控制面已在 `v0.2.0` 发布周期后删除，当前选项只有共享
`nexusflow` 与测试用 `mock`。

### 数字人

`dialogue.tts_engine: nexusflow` 启用共享适配器：

```yaml
dialogue:
  tts_engine: nexusflow
  tts_nexusflow_url: http://nexusflow-gateway:8080
  tts_nexusflow_token: ${NEXUSFLOW_ACCESS_TOKEN}
  tts_nexusflow_voice_profile: voice-profile-id
  tts_nexusflow_voice_model: voice-model-version-id
  tts_nexusflow_product: alt_cunningham
  tts_nexusflow_account: account-1
  tts_nexusflow_project: project-1
  tts_nexusflow_persona_models:
    persona-1: voice-model-version-id
```

`NexusFlowTTS.set_persona()` 只切换稳定版本 ID。实时说话、口型、表情和动作仍由
数字人编排。

## 6. 迁移与回滚

1. 通过兼容接口把现有参考音导入 NexusFlow assets，把模型 checkpoint 打包为
   voice artifact；记录 source hash、授权和旧 ID 映射。
2. 为两个产品分别创建 grant。先做试听和单段推理，再切批量/实时入口。
3. 观察 `VOICE_*` 拒绝率、推理错误、输出资产和版本审计。旧入口保留显式开关，
   不静默复制资产。
4. 已完成（2026-12-12，ERIS-26）：
   - 共享语音已进入 `v0.2.0-rc.2`，完成一个发布周期；`code_learning` 的本地
     VoxCPM2 执行类和 CLI 开关已删除。
   - 数字人参考音、模型生命周期和训练请求固定使用 NexusFlow 稳定 ID；本地
     `voice_model_pg`、`voice_train_runner` 和本地模型 schema 已删除。
   - 产品保留的人格到 Profile/版本映射不是控制面，只用于列表、绑定和历史回读。
5. 回滚：恢复上一个完整产品版本，不切换第二套本地控制面；不要删除已经写入的
   Profile、版本、授权或审计。RVC 训练仍需时只作为离线运维工具运行，产物通过
   共享工作台以受控 artifact 导入。

## 7. 验证与限制

已执行：

```bash
cd nexus-flow/backend
go test ./internal/asset ./internal/speech ./internal/gateway ./internal/identity

cd code-learning/backend
python -m pytest --noconftest tests/test_shared_voice_adapter.py -q

cd digital-human/backend
python -m pytest tests/test_tts_nexusflow.py tests/test_tts_readiness.py -q
```

单元和契约测试覆盖：同一 Profile/版本跨两个产品授权推理、跨租户拒绝、未授权
产品拒绝、授权过期、未发布版本、训练状态机和审计。测试使用 fake provider，
不代表 VoxCPM2/CosyVoice/RVC 真实模型质量或延迟已经验证。

当前限制：

- 真实 GPU 模型 smoke、两个产品的真实端到端合成和音质/相似度阈值仍需在模型
  执行环境执行。
- 共享层已定义模型制品和训练任务契约；具体 VoxCPM2/CosyVoice/RVC worker 的
  部署切换要按第 6 节逐步迁移，不能用 mock 结果代替。
