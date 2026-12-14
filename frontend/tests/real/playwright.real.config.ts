import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from '@playwright/test';

// Отдельный стенд UI-04: настоящее FastAPI-приложение на временной БД,
// существующие тестовые швы движка/юнита и настоящий Vite-прокси.
// Не участвует в основном mock-наборе (testMatch *.e2e.ts).
const STATE_FILE =
  process.env.VD_UI04_STATE_FILE ??
  path.join(os.tmpdir(), 'opencode', 'vd06-ui04-real', 'state.json');
process.env.VD_UI04_STATE_FILE = STATE_FILE;

const here = path.dirname(fileURLToPath(import.meta.url));
const frontend = path.resolve(here, '../..');
const worktree = path.resolve(frontend, '..');
const backendPython =
  process.env.VD_REAL_PYTHON ??
  path.resolve(
    worktree,
    'backend',
    '.venv',
    process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python',
  );

export default defineConfig({
  testDir: '.',
  testMatch: '**/*.e2e.ts',
  timeout: 120_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: 'http://127.0.0.1:4198',
    viewport: { width: 1366, height: 768 },
    trace: 'retain-on-failure',
  },
  webServer: [
    {
      command: `"${backendPython}" "tests/real_ui_server.py"`,
      cwd: path.resolve(worktree, 'backend'),
      url: 'http://127.0.0.1:8100/api/public/now-playing',
      reuseExistingServer: false,
      timeout: 120_000,
      gracefulShutdown: { signal: 'SIGTERM', timeout: 5_000 },
      env: { ...process.env, VD_UI04_STATE_FILE: STATE_FILE },
    },
    {
      command:
        'npx vite --config tests/real/vite.real.config.ts --host 127.0.0.1 --port 4198 --strictPort',
      cwd: frontend,
      url: 'http://127.0.0.1:4198',
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
});
