import { defineConfig } from '@playwright/test';

// Demo-1 preflight: the real console UI against a gateway and call-state started by scripts/preflight.py on loopback.
// No stack, no bank reset, no audio. No traces, screenshots or videos: they would keep session cookies and the planted values.
export default defineConfig({
  testDir: 'tests',
  testMatch: '**/preflight*.spec.mjs',
  workers: 1,
  timeout: 2 * 60 * 1000,
  retries: 0,
  outputDir: '../results/e2e/preflight-output',
  reporter: [['list']],
  use: { baseURL: process.env.PREFLIGHT_BASE ?? 'http://127.0.0.1:8900', trace: 'off', screenshot: 'off', video: 'off' },
});
