import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  // Only for `npm run dev`. In Docker, Nginx does this. See nginx.conf
  server: { proxy: { "/v1": { target: "http://127.0.0.1:8097", changeOrigin: true } } },
  test: { environment: "jsdom", testTimeout: 20_000 }, // a busy computer needs more than the usual 5 seconds
});
