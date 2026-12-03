import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The console is embedded by the code_learning admin shell at this sub-path.
// Keeping one constant here means dev proxies and the production Nginx prefix
// cannot drift apart.
const BASE = "/admin/engine/";

export default defineConfig({
  base: BASE,
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      [`${BASE}api`]: {
        target: "http://127.0.0.1:8080",
        changeOrigin: true,
        rewrite: (path) => path.replace(`${BASE}api`, ""),
      },
      [`${BASE}wf`]: {
        target: "http://127.0.0.1:8081",
        changeOrigin: true,
        rewrite: (path) => path.replace(`${BASE}wf`, ""),
      },
    },
  },
});
