import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 开发期把 /api 代理至本地 FastAPI 后端（SSE 流式响应会原样透传）
export default defineConfig({
  plugins: [react()],
  server: {
    host: "0.0.0.0",
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
  },
});