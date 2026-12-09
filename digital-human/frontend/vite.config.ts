import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 端口与后端地址由 start-dev.bat 探测后注入；单独跑 npm run dev 时用默认值。
const apiTarget = process.env.LDT_API_TARGET || 'http://127.0.0.1:8766'
const ttsTarget = process.env.LDT_TTS_TARGET || 'http://127.0.0.1:9881'
const webPort = Number(process.env.LDT_WEB_PORT || 5173)
const ttsProxy = {
  '/tts': {
    target: ttsTarget,
    changeOrigin: true,
    rewrite: (p: string) => p.replace(/^\/tts/, ''),
  },
}
const apiProxy = {
  '/api': {
    target: apiTarget,
    changeOrigin: true,
    rewrite: (p: string) => p.replace(/^\/api/, ''),
  },
}
const wsProxy = {
  '/ws': {
    target: apiTarget.replace(/^http/, 'ws'),
    ws: true,
  },
}
export default defineConfig({
  plugins: [react()],
  build: {
    // Public builds must not retain restricted media copied by an earlier build.
    // A clean output directory is part of the asset boundary.
    emptyOutDir: true,
    // 三方库拆成独立 chunk：react/react-dom/react-router 很少变，浏览器能跨版本
    // 长期缓存；页面代码单独走路由级分割（见 router.tsx 的 React.lazy）。
    rollupOptions: {
      output: {
        manualChunks(id: string) {
          if (id.includes('node_modules/react/') ||
              id.includes('node_modules/react-dom/') ||
              id.includes('node_modules/react-router')) {
            return 'vendor'
          }
        },
      },
    },
  },
  server: {
    port: webPort,
    // 端口由启动脚本选定，不允许 vite 静默顺延（否则打印的地址与实际不一致）
    strictPort: true,
    proxy: {
      ...ttsProxy,
      ...apiProxy,
      ...wsProxy,
    },
  },
  preview: {
    port: 4173,
    strictPort: true,
    proxy: {
      ...ttsProxy,
      ...apiProxy,
      ...wsProxy,
    },
  },
})
