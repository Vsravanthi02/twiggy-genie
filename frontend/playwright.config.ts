import path from 'node:path'
import { defineConfig, devices } from '@playwright/test'

// The end-to-end tests run a REAL local backend (the real FastAPI app on a throwaway seeded SQLite database) plus the real Vite dev server
// proxying to it. Only the language model is scripted (backend/tests/e2e_server.py): there is no Gemini call and no Neon access.
const BACKEND_PORT = 8765
const FRONTEND_PORT = 5175
const venvPython = process.platform === 'win32' ? ['.venv', 'Scripts', 'python.exe'] : ['.venv', 'bin', 'python']
const python = `"${process.env.E2E_PYTHON ?? path.resolve(import.meta.dirname, '..', ...venvPython)}"`

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list']],
  outputDir: 'test-results',
  use: { baseURL: `http://127.0.0.1:${FRONTEND_PORT}`, trace: 'retain-on-failure', screenshot: 'only-on-failure' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: [
    {
      command: `${python} -m tests.e2e_server --port ${BACKEND_PORT}`,
      cwd: '../backend',
      url: `http://127.0.0.1:${BACKEND_PORT}/health`,
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: `npm run build && npx vite preview --port ${FRONTEND_PORT} --strictPort --host 127.0.0.1`,
      env: { VITE_DEV_PROXY_TARGET: `http://127.0.0.1:${BACKEND_PORT}` },
      url: `http://127.0.0.1:${FRONTEND_PORT}`,
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
})
