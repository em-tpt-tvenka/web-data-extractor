import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      // Port 8000 is taken by Docker Desktop on this machine, so the
      // backend runs on 8731 here; override with VITE_BACKEND_PORT if it's
      // running elsewhere, e.g. `VITE_BACKEND_PORT=8000 npm run dev`.
      "/api": {
        target: `http://localhost:${process.env.VITE_BACKEND_PORT || 8731}`,
        changeOrigin: true,
      },
      "/health": {
        target: `http://localhost:${process.env.VITE_BACKEND_PORT || 8731}`,
        changeOrigin: true,
      },
    },
  },
});
