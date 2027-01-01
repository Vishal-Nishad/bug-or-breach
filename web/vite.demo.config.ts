import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The page of the live demo. demo/server.py shows it
export default defineConfig({
  root: "demo",
  plugins: [react()],
  build: { outDir: "../dist-demo", emptyOutDir: true, modulePreload: false },
  server: { proxy: { "/api": "http://127.0.0.1:8100" } }, // only for `npx vite --config vite.demo.config.ts`
});
