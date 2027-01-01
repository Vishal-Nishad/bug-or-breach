import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The public website. It is a build of its own, so nothing of the approval page is in it, and nothing of it in the approval page
export default defineConfig({
  root: "site",
  base: "./", // GitHub Pages shows it in a folder, /bug-or-breach/
  plugins: [react()],
  build: { outDir: "../dist-site", emptyOutDir: true, modulePreload: false },
});
