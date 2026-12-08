# Live2D 数字人技术验证

2D 数字人页面已有显式功能开关控制的 Live2D 渲染器。现有 Canvas 面部继续作为可见
回滚和诊断模式。SDK 缺失、WebGL 失败、模型失败或参数不支持时，绝不产生无法解释的
空白舞台。

## 本地资产与许可

仓库不提交 Live2D 模型或 Cubism Core 二进制：

- 模型：来自官方 Cubism Web Samples 仓库的 Live2D Hiyori Momose，受 Live2D
  Free Material License 和 Sample Data Terms 约束。不得改变 Hiyori 设计。署名
  显示在渲染器失败/加载状态，分发媒体时也必须附带。
- 运行时：`live2dcubismcore.min.js` 是 Live2D 专有软件，不受本仓库 MIT 许可证
  覆盖。必须按 Live2D 条款取得，并在部署时提供。
- `pixi-live2d-display` 使用 MIT 许可证。其 Cubism 4 bundle 和 PixiJS 运行时已
  随本项目分发。

商业用户必须检查 Cubism SDK Release License 门槛。本技术验证不授予模型、SDK、
角色设计、声音参考或生成形象的商业权利。数字人产品在 Live2D 专有软件许可协议下
还属于“Expandable Application”，因此公开分发需要 Live2D 规定的另行申请/审批。
本分支只做技术验证，不决定产品发布或许可。

在 `alt-cunningham/ldt-mvp-desktop` 中查看两个许可证链接后，下载被忽略的本地资产：

```powershell
powershell -ExecutionPolicy Bypass -File assets/fetch-live2d-assets.ps1 -AcceptLicense
```

脚本只写入被忽略路径：

```text
public/models/live2d/hiyori/
public/vendor/live2dcubismcore.min.js
```

部署必须通过获授权资产包或 CDN 提供这些文件。它们不是公开仓库的交付物。

## 启用与验证

真实浏览器和真实 VoxCPM2 运行通过验收前，Live2D 默认关闭。可通过
`VITE_LIVE2D_AVATAR=true`、2D 页面中的 `?avatar=live2d` 或页面内“Live2D 技术
验证”复选框启用。使用 `?avatar=placeholder` 或关闭复选框测试显式回滚。

渲染器报告：

- WebGL 不可用；
- Cubism SDK 不可用；
- 模型资源缺失；
- 模型解析/加载失败；
- 正常加载状态和兼容参数数量。

2D 页面解析所选人格的就绪/已发布语音模型，并用稳定 Profile ID、模型版本 ID 和
参考资产 ID 调用 `POST /avatar/media`。现有 DriveHub 随后发送请求范围音频和携带
同一 `media_id` 的 50 Hz 帧。过期、重复和乱序帧在改变当前模型前被丢弃。

## 稳定动画契约

传输帧由 `src/avatar/live2d/parameterMapper.ts` 转换为渲染器中立目标，映射如下：

| 产品目标 | Cubism 参数 |
| --- | --- |
| 张嘴 | `ParamMouthOpenY` |
| 嘴型 / viseme | `ParamMouthForm` |
| 眼睛开合 | `ParamEyeLOpen`、`ParamEyeROpen` |
| 视线 | `ParamEyeBallX`、`ParamEyeBallY` |
| 头部动作 | `ParamAngleX`、`ParamAngleY`、`ParamAngleZ` |
| 眉毛 | 存在时使用 `ParamBrowLY`、`ParamBrowRY` |
| 脸颊 | 存在时使用 `ParamCheek` |
| 身体/呼吸 | 存在时使用 `ParamBodyAngleX/Y/Z`、`ParamBreath` |

缺失模型参数会被忽略。嘴和眼值具有显式范围、一阶平滑和每秒变化边界。音频能量
贡献嘴部振幅。眨眼、呼吸、视线和低幅头部动作作为空闲层运行；只有嘴部动作拥有嘴部
通道，因此空闲动作不会覆盖说话。

当前限制：

- 嘴部时序由既有文本 viseme 时间线加真实音频能量驱动；未安装音素强制对齐器，因此
  不属于声学强制对齐。
- Hiyori 是技术验证样本，不是最终商业美术。
- 需要 WebGL。若截图要证明 Live2D 渲染，无头截图不得使用 Chromium 的
  `--disable-gpu`。

## 验证层级

就绪、显式回滚、WebGL 失败和模型缺失场景及截图记录在
[`live2d-scenarios.md`](live2d-scenarios.md)。

运行聚焦前端检查，但不得据此声称真实模型成功：

```powershell
npm test -- --run src/avatar/live2d
npm run typecheck
npm run build
```

可选浏览器证据运行器使用 Python Playwright 和已安装的 Microsoft Edge：

```powershell
python -m pip install -r requirements-browser-e2e.txt
python scripts/live2d_browser_e2e.py --url http://127.0.0.1:4173 `
  --scenario ready --output-dir ../outputs/live2d-ready
```

脚本还支持 `webgl-unavailable`、`model-missing` 和 `placeholder` 场景。

真实验收证明还需要：

1. 运行中的 NexusFlow VoxCPM2 Profile、已发布模型版本和获授权参考音频；
2. 数字人 API 可访问被忽略 Live2D 资产，并能解析 NexusFlow API Key 或服务账号
   密钥引用；
3. 支持 WebGL 的浏览器；
4. 实际 `POST /avatar/media`、`/ws/drive` 捕获，以及展示该请求音频和帧的截图/视频。

依赖运行时，产品级浏览器检查为：

```powershell
python scripts/live2d_voxcpm2_e2e.py `
  --frontend http://127.0.0.1:4173 `
  --digital-human http://127.0.0.1:8766 `
  --persona <persona-with-published-voice> `
  --output-dir ../outputs/live2d-voxcpm2
```

它通过可见 2D 页面媒体表单提交，等待请求范围帧，下载持久化 WAV/帧，并保存三张带
时间戳的浏览器截图和机器可读结果。任一检查失败即非零退出。后端在内存中签发和
刷新 NexusFlow 令牌；bearer 令牌或密码不得进入浏览器、YAML、命令行参数或日志。

单元和契约测试不能替代该 GPU/模型/浏览器 E2E。
