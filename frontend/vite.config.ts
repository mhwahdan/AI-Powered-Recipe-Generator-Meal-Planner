import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const appPort = process.env.APP_PORT || "8080";
const target = `http://localhost:${appPort}`;

const proxyOptions = {
  target,
  // Keep the browser's Host header (including port) so the BFF's Origin check passes (BFF-11).
  changeOrigin: false,
  timeout: 120_000,
  proxyTimeout: 120_000,
};

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "^/bff(/|\\?|$)": proxyOptions,
      "^/api(/|\\?|$)": proxyOptions,
    },
  },
});
