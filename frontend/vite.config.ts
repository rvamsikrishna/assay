/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

// `npm run dev` serves the frontend with hot reload and forwards /api to `assay serve --dev`.
const BACKEND = process.env.ASSAY_BACKEND ?? "http://127.0.0.1:8765";
const TOKEN_PLACEHOLDER = "__ASSAY_TOKEN__";

/**
 * Puts the running server's session token into the dev page, as the server does for the built one.
 * Read from the server's own page on every load, so a restarted server only needs a refresh.
 */
function sessionToken(): Plugin {
  return {
    name: "assay-session-token",
    apply: "serve",
    async transformIndexHtml(html) {
      let page: string;
      try {
        page = await (await fetch(`${BACKEND}/`)).text();
      } catch {
        throw new Error(`Assay is not running at ${BACKEND}. Start it with: uv run assay serve --dev`);
      }
      const token = /<meta name="assay-token" content="([^"]+)"/.exec(page)?.[1];
      if (!token || token === TOKEN_PLACEHOLDER) {
        throw new Error(`No session token in the page from ${BACKEND}. Is it Assay?`);
      }
      return html.replace(TOKEN_PLACEHOLDER, token);
    },
  };
}

export default defineConfig({
  plugins: [react(), sessionToken()],
  server: {
    host: "127.0.0.1",
    // `assay serve --dev` accepts requests from this port only.
    port: 5173,
    strictPort: true,
    // The server checks Host against its own port; the browser's Origin (this port) is what --dev allows.
    proxy: { "/api": { target: BACKEND, changeOrigin: true } },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
    // Nothing inlined as data: URLs; the CSP's font-src 'self' would block small fonts.
    assetsInlineLimit: 0,
    // Served from localhost only; most of the size is syntax-highlighting grammars.
    chunkSizeWarningLimit: 1024,
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    restoreMocks: true,
  },
});
