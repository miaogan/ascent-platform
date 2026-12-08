# Live2D 形象浏览器场景

本页记录 ERIS-28 的浏览器级验证状态。下图证明 Live2D 渲染器及显式降级路径可见、
可诊断；它们**不**代表最终真实 VoxCPM2 音频到 Live2D 验收运行。

- 证据日期：2026-12-06
- 基线提交：`08798c01f80380ee8cae5f624051b6b249fb0115`
- 浏览器：Microsoft Edge，由 Playwright 驱动
- 视口：`1440x960`
- 就绪场景模型：本地 Live2D Hiyori Momose 示例资产
- 机器可读结果：[就绪](../evidence/live2d-avatar/result.json)、
  [WebGL 不可用](../evidence/live2d-avatar/webgl-unavailable.result.json)、
  [模型缺失](../evidence/live2d-avatar/model-missing.result.json)和
  [占位模式](../evidence/live2d-avatar/placeholder.result.json)

## 场景矩阵

| 场景 | 入口 | 预期浏览器状态 | 观察结果 |
| --- | --- | --- | --- |
| Live2D 就绪 | `?avatar=live2d` 或页面验证复选框 | Hiyori 可见，Canvas 降级隐藏，渲染 tick 推进，空闲动画改变舞台 | `ready`，41 个渲染帧，tick 为正，定时截图间有 57,643 个像素变化 |
| 显式占位 | `?avatar=placeholder` | Live2D 保持关闭，现有 Canvas 面部作为有意诊断回滚显示 | `not-rendered`，Canvas 面部可见，回滚标签可见 |
| WebGL 不可用 | 无 WebGL 启动浏览器，然后 `?avatar=live2d` | 不出现空白舞台；`WEBGL_UNAVAILABLE` 和 Canvas 降级可见 | `fallback / WEBGL_UNAVAILABLE`，降级非空白 |
| 模型资源缺失 | 用 404 拦截 Live2D manifest，然后 `?avatar=live2d` | 不出现空白舞台；`MODEL_MISSING`、资产获取命令和 Canvas 降级可见 | `fallback / MODEL_MISSING`，降级非空白 |

就绪结果在无头 Edge 中报告 240 fps。这证明截图捕获期间渲染器在推进，不是产品性能
数字。

## 复现

在 `digital-human/frontend` 中提供被忽略本地模型和 Cubism Core 运行时，
启用功能并启动前端：

```powershell
powershell -ExecutionPolicy Bypass -File assets/fetch-live2d-assets.ps1 -AcceptLicense
$env:VITE_LIVE2D_AVATAR = "true"
npm run dev -- --host 127.0.0.1 --port 4173
```

在另一个终端从 `digital-human/backend` 运行：

```powershell
python -m pip install -r requirements-browser-e2e.txt

python scripts/live2d_browser_e2e.py `
  --url http://127.0.0.1:4173 `
  --scenario ready `
  --output-dir ../outputs/live2d-ready

python scripts/live2d_browser_e2e.py `
  --url http://127.0.0.1:4173 `
  --scenario webgl-unavailable `
  --output-dir ../outputs/live2d-webgl

python scripts/live2d_browser_e2e.py `
  --url http://127.0.0.1:4173 `
  --scenario model-missing `
  --output-dir ../outputs/live2d-model-missing

python scripts/live2d_browser_e2e.py `
  --url http://127.0.0.1:4173 `
  --scenario placeholder `
  --output-dir ../outputs/live2d-placeholder
```

除非场景断言和非空白截图检查通过，否则每条命令均非零退出。

## 就绪

Live2D 模型可见，状态为 `Live2D 已就绪`。Canvas 占位隐藏，Hiyori 示例在产品页面
内渲染。

![Live2D 就绪，第一张定时截图](../evidence/live2d-avatar/live2d-ready-a.png)

![Live2D 就绪，第二张定时截图](../evidence/live2d-avatar/live2d-ready-b.png)

即使没有媒体请求，两次截图也不同，证明空闲动画层在运行。

## 显式占位回滚

`?avatar=placeholder` 强制进入诊断路径。页面显示 Canvas 面部和可见的
`回滚：占位诊断` 标签。

![显式 Canvas 占位回滚](../evidence/live2d-avatar/live2d-placeholder-a.png)

## WebGL 不可用

浏览器在没有 WebGL 的情况下启动。Live2D 舞台不得保持空白；页面报告
`WEBGL_UNAVAILABLE`，解释降级并保持 Canvas 渲染器可见。

![WebGL 不可用降级](../evidence/live2d-avatar/live2d-webgl-unavailable-a.png)

## 模型资源缺失

Live2D manifest 请求被有意置为失败。页面报告 `MODEL_MISSING`，显示本地资产获取
命令并保持 Canvas 降级可见。

![Live2D 模型缺失降级](../evidence/live2d-avatar/live2d-model-missing-a.png)

## 证据完整性

仓库内截图哈希与场景结果文件一致：

```text
0388d8db0beb27bf27f315b93e602ce26859400b5f69d09779401e442cff6f18  live2d-ready-a.png
e6a9c12339fd82e1fc9dedd7ab871b29871a7537a126118a9f4949048f22673c  live2d-ready-b.png
49bf965c8e851696d3cc32d02f24211e75e6d49119cc67f776912f8638520678  live2d-webgl-unavailable-a.png
fdb90ef0c7b8c144715f9a0a387b6c996d3bccf73d7313eba7d5dea5813c3db3  live2d-model-missing-a.png
607dcd44208bc712d62c65f4fbdb9d665f7bb94ba35621bee40fb4ab2ccc036f  live2d-placeholder-a.png
```

## 剩余验收边界

这些截图在不发出 VoxCPM2 请求的情况下验证模型渲染器、就绪状态、空闲动作和必需
失败/回滚状态。最终验收证据仍需获授权 NexusFlow Profile、已发布模型版本和参考
资产，以便对同一请求捕获真实 WAV、DriveHub `media_id`、`/ws/drive` 帧和 Live2D
浏览器输出。

在该受保护配置可用前，Live2D 保留在功能开关后，不是生产默认。
