import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 端口与后端地址由 start-dev.bat 探测后注入；单独跑 npm run dev 时用默认值。
const apiTarget = process.env.LDT_API_TARGET || 'http://127.0.0.1:8766'
const webPort = Number(process.env.LDT_WEB_PORT || 5173)

export default defineConfig({
  plugins: [react()],
  build: {
    // 不自动清空 dist。
    // 原因：public/ 下有 62 个 Live2D 资源文件，vite 的 emptyOutDir 会一次性 rm
    // 整个 dist/models，在很多受管环境（删除保护阈值 50 个文件）里直接报
    // SAFE_DELETE_BULK_CONFIRM_REQUIRED，构建整个失败——表现是"build 跑完了但
    // dist 里没有 index.html"。同 hash 名的产物会被覆盖，残留的旧 hash 文件
    // 只是多占点空间，不影响加载。
    emptyOutDir: false,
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
      '/api': {
        target: apiTarget,
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api/, ''),
      },
      '/ws': {
        target: apiTarget.replace(/^http/, 'ws'),
        ws: true,
      },
    },
  },
})
