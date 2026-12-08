# 数字人集成回归

这是连接 ERIS-8、ERIS-10、ERIS-11、ERIS-12 和语音资产边界的候选发布路径。
它使用本地高可用 Compose 栈、本地嵌入/重排模型、自托管 Kokoro 服务和已配置的
NexusFlow 模型端点，不部署远端环境。

## 前置条件

- 有足够内存运行高可用栈和本地嵌入模型的 Docker Desktop。
- `code_learning/scripts/ha` 使用的 Python 依赖。
- 由 `alt-cunningham/ldt-mvp/scripts/setup_tts_cpu.bat` 创建的 CPU TTS 环境。
- Node.js 22 或更新版本，以及兼容 Chromium 的浏览器。
- 由 `scripts/setup-local.ps1` 创建的本地密钥。

## 复现

准备本地密钥，并把语音服务指向 Kokoro：

```powershell
.\scripts\setup-local.ps1 -EnableLocalKokoro
```

启动双副本高可用栈。夹具启用 `local-models` profile，并与其他服务一起构建
`speech-service`。

```powershell
.\code_learning\scripts\ha\local_ha.ps1 -Action up -Replicas 2
.\code_learning\scripts\ha\local_ha.ps1 -Action verify -Replicas 2
```

在一个终端启动自托管 Kokoro 服务：

```powershell
cd alt-cunningham\ldt-mvp
.\scripts\serve_kokoro.bat --device cpu --warm --offline
```

验证真实语音资产和工作流路径：

```powershell
python .\scripts\check-speech-e2e.py
```

脚本通过 NexusFlow 合成文本，按 `asset_id` 下载返回的 WAV，检查其非静音，运行原生
`tts` 工作流节点，确认工作流输出只包含 `asset_id` 元数据，检查 ASR 资产边界，并
检查结构化无效请求响应。脚本会删除自己创建的资产。

验证 `/demo` 时，构建并预览桌面客户端：

```powershell
cd alt-cunningham\ldt-mvp-desktop
npm ci
npm run build
npm run preview -- --host 127.0.0.1 --port 4173
```

在另一个终端使用无头 Edge 或 Chrome 操作页面：

```powershell
node .\scripts\check-public-quick-case.mjs
```

浏览器检查提交文本，等待真实 Kokoro WAV，确认页面达到六步完成状态，观察由音频
驱动的嘴部动作，并拦截浏览器 `speechSynthesis.speak()`，证明从未使用浏览器语音。

## 人格演化

通过 `POST /persona` 创建临时人格，以融合模式启动本地 API，然后运行：

```powershell
python .\alt-cunningham\ldt-mvp\scripts\e2e_persona_evolution.py `
  --persona-id <temporary-id> `
  --material-file <synthetic-material.md> `
  --instruction "Strengthen provenance and uncertainty language without changing safety boundaries." `
  --reflection "The user explicitly rewarded concise answers that begin with a source check and then state uncertainty." `
  --reflection-instruction "Add one new voice trait only; preserve every hard boundary." `
  --approve `
  --rollback
```

运行结果必须显示带引用的 RAG 证据、非空 Diff、显式发布、由 NexusFlow 支撑的
对话、带引用的反思提案，以及回滚到基线。之后删除临时人格和所有测试记忆/任务。

## 机器相关边界

- 本地嵌入/重排服务需要缓存的 Hugging Face 模型，以及开发机器使用的 NVIDIA 容器
  支持。
- Kokoro CPU 合成只是本地验证路径，不承诺生产容量。
- 仓库不捆绑独立 ASR 提供方。缺少提供方时，ASR 必须返回结构化
  `CAPABILITY_UNAVAILABLE`；静音或浏览器降级均视为失败。
