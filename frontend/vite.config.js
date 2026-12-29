import { readdirSync, readFileSync } from "node:fs";

import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const backendUrl = process.env.FOREMAN_DASHBOARD_BACKEND_URL || "http://127.0.0.1:8080";

/** The fonts' licences go wherever the fonts go: beside them in the bundle's assets. */
function fontLicences() {
  const folder = new URL("./src/fonts/", import.meta.url);
  return {
    name: "font-licences",
    apply: "build",
    generateBundle() {
      for (const file of readdirSync(folder).filter((name) => name.endsWith("-OFL.txt"))) {
        this.emitFile({ type: "asset", fileName: `assets/${file}`, source: readFileSync(new URL(file, folder)) });
      }
    },
  };
}

export default defineConfig({
  plugins: [react(), fontLicences()],
  server: {
    proxy: {
      "/api": {
        target: backendUrl,
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "../foreman/dashboard_frontend_dist",
    emptyOutDir: true,
    // The frame's pattern is served as files of their own, however small they are.
    assetsInlineLimit: (file) => (file.endsWith(".svg") ? false : undefined),
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: "./vitest.setup.js",
  },
});
