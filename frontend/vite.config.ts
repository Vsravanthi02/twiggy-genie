import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

// The browser only ever talks to its own origin: Vite proxies /api to the FastAPI backend, so no CORS is needed in development
// (and the JWT never has to cross origins). Override the target with VITE_DEV_PROXY_TARGET. This variable is read by Vite's config
// code, never bundled into the browser build.
const target = process.env.VITE_DEV_PROXY_TARGET ?? 'http://127.0.0.1:8000'
const proxy = { '/api': { target, changeOrigin: false } }

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { port: 5173, strictPort: true, proxy },
  preview: { port: 4173, strictPort: true, proxy },
  build: { sourcemap: false, chunkSizeWarningLimit: 600 },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    css: false,
    restoreMocks: true,
  },
})
