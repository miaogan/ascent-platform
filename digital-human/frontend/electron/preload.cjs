// preload：只暴露最小 bridge——后端 API baseURL 与平台。
//
// 以前 getApiBase 走 ipcRenderer.invoke('get-api-base')，但主进程里并没有注册
// 这个 handler，所以每次调用都 reject，再靠 .catch() 兜回写死的默认值——
// 绕了一圈还是常量，还多了一次必定失败的 IPC。直接返回常量。
const { contextBridge } = require('electron')

// 页面本身走同源相对路径 `/api`（dev 由 vite proxy 转，生产由主进程内置静态
// 服务反代），这里基本只是给个显式可用的直连地址兜底。
//
// 端口以 LDT_API_PORT 为准，缺省 **8766**——这是全项目约定值（start-dev.sh /
// vite.config.ts / 契约测试都指它）。8000 只是 main.py 的 argparse 默认值，
// 实际没有任何进程监听，别再把 8766 当"废弃的旧端口"（这里曾经写反，
// 结果壳子连的后端没人监听）。
const PORT = process.env.LDT_API_PORT || '8766'
const DEFAULT_API = process.env.LDT_API_BASE || 'http://127.0.0.1:' + PORT

contextBridge.exposeInMainWorld('ldt', {
  getApiBase: () => DEFAULT_API,
  platform: process.platform,
})
