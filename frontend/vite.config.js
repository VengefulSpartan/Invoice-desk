import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  build: { assetsInlineLimit: 0 }, // keeps fonts as files, which the security policy requires
  server: { proxy: { "/api": "http://localhost:8000" } },
});
