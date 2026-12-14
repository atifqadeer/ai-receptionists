import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Linux server install: `vite preview` serves the built dashboard to the
// network and passes the API through to the backend, which itself stays
// reachable only from this machine (127.0.0.1). AI_BACKEND_PORT is set by
// install.sh; 8010 otherwise.
const backend = `http://127.0.0.1:${process.env.AI_BACKEND_PORT || 8010}`;

// The backend refuses browser requests from pages it doesn't know (Origin
// check in python-backend/app/core/security.py). A request from the
// dashboard itself (same address as the page) is passed on without its
// Origin, so it works whatever address people open it at; a request from
// any other website keeps its Origin and is still refused.
function dropSameOrigin(proxyReq, req) {
  const origin = req.headers.origin;
  const host = req.headers.host;
  if (origin && host && (origin === `http://${host}` || origin === `https://${host}`)) {
    proxyReq.removeHeader("origin");
  }
}
const toBackend = (ws = false) => ({
  target: backend,
  ws,
  configure: (proxy) => {
    proxy.on("proxyReq", dropSameOrigin);
    if (ws) proxy.on("proxyReqWs", dropSameOrigin);
  },
});

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: "0.0.0.0",
    port: 3010,
    strictPort: true,
    hmr: {
      port: 3010,
    },
  },
  preview: {
    // Open it by the server's IP or name (e.g. http://crm:3010).
    allowedHosts: true,
    proxy: {
      "/api": toBackend(),
      "/ws": toBackend(true),
      "/webhooks": toBackend(true),
      "/widget": toBackend(),
      "/health": toBackend(),
    },
  },
});
