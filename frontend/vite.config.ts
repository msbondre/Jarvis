import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In dev, /api is proxied to the Python backend so the UI code is identical
// in the browser, the Vite dev server and the desktop shell.
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    // ws: true so the wake-word WebSocket (/api/wake/ws) is proxied too
    proxy: { "/api": { target: "http://127.0.0.1:8000", ws: true } },
  },
});
