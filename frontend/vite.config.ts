import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    target: "es2022",
    rollupOptions: {
      output: {
        manualChunks(id) {
          const normalized = id.replace(/\\/g, "/");
          if (!normalized.includes("/node_modules/") || normalized.includes("?url")) {
            return undefined;
          }
          if (normalized.includes("/node_modules/pdfjs-dist/")) {
            return "pdf-viewer";
          }
          if (
            normalized.includes("/node_modules/docx-preview/") ||
            normalized.includes("/node_modules/jszip/") ||
            normalized.includes("/node_modules/pako/") ||
            normalized.includes("/node_modules/lie/") ||
            normalized.includes("/node_modules/readable-stream/") ||
            normalized.includes("/node_modules/setimmediate/") ||
            normalized.includes("/node_modules/immediate/") ||
            normalized.includes("/node_modules/core-util-is/") ||
            normalized.includes("/node_modules/inherits/") ||
            normalized.includes("/node_modules/process-nextick-args/") ||
            normalized.includes("/node_modules/safe-buffer/") ||
            normalized.includes("/node_modules/string_decoder/") ||
            normalized.includes("/node_modules/util-deprecate/")
          ) {
            return "docx-viewer";
          }
          if (
            normalized.includes("/node_modules/react/") ||
            normalized.includes("/node_modules/react-dom/") ||
            normalized.includes("/node_modules/scheduler/") ||
            normalized.includes("/node_modules/lucide-react/")
          ) {
            return "vendor";
          }
          return undefined;
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
  },
});
