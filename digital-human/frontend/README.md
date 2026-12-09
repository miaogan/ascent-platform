# Digital Human Web 前端

`frontend/` 是数字人的 React + Vite 浏览器客户端。它通过 HTTP 和 WebSocket
连接 `../backend/` 的 FastAPI API，负责页面、人格管理、实时驱动和 Live2D/VRM
渲染；不包含 Electron、安装器或桌面发布链路。

## 开发

```powershell
cd digital-human/frontend
npm ci
npm run dev
```

默认开发地址是 `http://localhost:5173`。Vite 把 `/api` 和 `/ws` 代理到默认地址
`http://127.0.0.1:8766` 的后端；使用 `../scripts/start-dev.*` 时会传入实际端口。

## 生产 Web

```powershell
npm run build
npm run preview
```

构建产物是 `dist/` 中的浏览器静态资源。部署时由同源 Web 服务器或反向代理托管
`dist/`，并把 `/api`、`/ws` 和 `/tts` 转发给相应后端。浏览器中的文件上传、下载、
录音、WebSocket、SSE、Live2D/WebGL、本地会话存储和无障碍行为均属于保留范围。

## 验证

```powershell
npm test
npm run lint
npm run typecheck
npm run build
```

本地人物模型和专有 Live2D 运行时位于被忽略的 `public/models/` 和 `public/vendor/`。
公开构建不附带这些文件；缺失时应显示明确的不可用状态。
