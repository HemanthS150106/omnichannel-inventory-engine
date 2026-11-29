import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev` talks to the running stack's load balancer, which serves the API under /api.
export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { "/api": "http://localhost:8080" } },
});
