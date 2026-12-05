import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const apiProxyTarget = process.env.VITE_API_PROXY_TARGET || "http://127.0.0.1:8765";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/health": apiProxyTarget,
      "/history": apiProxyTarget,
      "/cleanup": apiProxyTarget,
      "/scan": apiProxyTarget,
      "/scan/stream": apiProxyTarget,
      "/analyze": apiProxyTarget,
      "/analysis": apiProxyTarget,
      "/analysis-cache": apiProxyTarget,
      "/analysis-decisions": apiProxyTarget,
      "/plan": apiProxyTarget,
      "/session": apiProxyTarget,
      "/run": apiProxyTarget,
      "/worker": apiProxyTarget,
      "/dialog": apiProxyTarget,
      "/open": apiProxyTarget,
      "/media-file": apiProxyTarget,
    },
  },
  preview: {
    host: "127.0.0.1",
    port: 4173,
  },
});
