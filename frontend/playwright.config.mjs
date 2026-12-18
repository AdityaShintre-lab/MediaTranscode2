import { defineConfig, devices } from '@playwright/test';
import { existsSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { resolve, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontend = fileURLToPath(new URL('.', import.meta.url));
const root = resolve(frontend, '..');
const localPython = resolve(root, '.venv/bin/python');
const python = process.env.PYTHON || (existsSync(localPython) ? localPython : 'python');
const previewMode = process.env.MEDIATRANSCODE_PREVIEW === '1';
const durableMode = process.env.DURABLE_E2E === '1';
const data = mkdtempSync(join(tmpdir(), 'mediatranscode-e2e-'));
const backend = {
  command: `"${python}" backend/app.py`,
  cwd: root,
  url: 'http://127.0.0.1:8000/api/health',
  reuseExistingServer: false,
  env: { DATA_DIR: data, JOB_DATABASE_URL: 'sqlite:///' + join(data, 'jobs.sqlite3'), MAX_CONCURRENT_JOBS: '1', FLASK_DEBUG: '0',
    ...(durableMode ? {SITE_STORAGE_URL:'http://127.0.0.1:8791', SITE_STORAGE_SECRET:'storage-test-secret-'.repeat(4), SITE_STORAGE_LOCAL_TEST:'1'} : {}) },
  timeout: 30_000,
};

export default defineConfig({
  testDir: './e2e',
  testMatch: durableMode ? '**/durable.spec.mjs' : previewMode ? '**/preview.spec.mjs' : '**/workspace.spec.mjs',
  timeout: 60_000,
  expect: { timeout: 20_000 },
  workers: 1,
  use: {
    ...devices['Desktop Chrome'],
    baseURL: 'http://127.0.0.1:4173',
    reducedMotion: 'reduce',
    launchOptions: process.env.CHROMIUM_EXECUTABLE ? { executablePath: process.env.CHROMIUM_EXECUTABLE } : {},
    trace: 'retain-on-failure',
  },
  webServer: [...(durableMode ? [{command:'node storage/test/local-service.mjs 8791',cwd:root,url:'http://127.0.0.1:8791/',reuseExistingServer:false,timeout:30_000}] : []), ...(previewMode ? [] : [backend]), {
    command: 'npm run preview -- --host 127.0.0.1 --port 4173 --strictPort',
    cwd: frontend,
    url: 'http://127.0.0.1:4173/',
    reuseExistingServer: false,
    timeout: 30_000,
  }],
});
