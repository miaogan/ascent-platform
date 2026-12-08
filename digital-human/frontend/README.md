# Digital Human 前端

`frontend/` 是数字人的 React 与 Electron 客户端。它通过 HTTP 和 WebSocket
连接 `../backend/` 的 FastAPI API，负责桌面页面、人格管理、实时驱动和
Live2D/VRM 渲染。

## 开发

```powershell
cd digital-human/frontend
npm ci
npm run dev
```

默认前端开发地址是 `http://localhost:5173`。使用仓库的
`../scripts/start-dev.*` 时，脚本会同时启动默认地址为
`http://127.0.0.1:8766` 的后端，并传入实际端口。

## 验证

```powershell
npm test
npm run lint
npm run typecheck
npm run build
```

本地人物模型和专有 Live2D 运行时位于被忽略的 `public/models/` 和
`public/vendor/`。公开构建不附带这些文件；缺失时应显示明确的不可用状态。
