import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { viteSingleFile } from "vite-plugin-singlefile";

// `--mode single` produces one self-contained index.html (the demonstration preview); `--mode review` the Phase-I subset.
export default defineConfig(({ mode }) => ({
  plugins: [react(), tailwindcss(), ...(mode === "single" ? [viteSingleFile()] : [])],
  // The gateway's refresh cookie is SameSite=Strict on 127.0.0.1, so the page is served on that host name too
  // (AURALIS_BACKEND_CORS_ALLOWED_ORIGINS must list http://127.0.0.1:5173).
  server: { host: "127.0.0.1", port: 5173, strictPort: true },
  preview: { host: "127.0.0.1", port: 4173, strictPort: true },
  build: {
    outDir: mode === "single" ? "dist-single" : mode === "review" ? "dist-review" : mode === "demo" ? "dist-demo" : "dist",
    target: "es2022",
    chunkSizeWarningLimit: 1600,
  },
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.ts", "tests/**/*.test.tsx"],
  },
}));
