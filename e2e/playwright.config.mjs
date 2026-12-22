import { defineConfig } from '@playwright/test';

// Tests call the running stack (STACK_MTLS=1 scripts/stack.sh up --test), one at a time. Output goes under results/e2e/.
// No traces, screenshots or videos: they would keep call tokens and keypad input.
export default defineConfig({
  testDir: 'tests',
  workers: 1,
  timeout: 5 * 60 * 1000,
  retries: 0,
  outputDir: '../results/e2e/test-output',
  reporter: [['list'], ['./lib/summary-reporter.mjs'], ['html', { outputFolder: '../results/e2e/report', open: 'never' }]],
  use: { trace: 'off', screenshot: 'off', video: 'off' },
  projects: [
    { name: 'helpers', testMatch: '**/lib.spec.mjs' },
    { name: 'bank-reset', testMatch: '**/bank.setup.mjs', teardown: 'bank-reset-after' },
    { name: 'bank-reset-after', testMatch: '**/bank.teardown.mjs' },
    { name: 'live', testMatch: '**/*.spec.mjs', testIgnore: ['**/lib.spec.mjs', '**/demo-1*.spec.mjs', '**/demo3.spec.mjs'], dependencies: ['bank-reset'] },
    // demo 1 needs the console service: run it alone with `--project=demo1`
    { name: 'demo1', testMatch: '**/demo-1*.spec.mjs', dependencies: ['bank-reset'] },
    // demo 3: read-only API and screen specs against the running demo stack; no bank reset, no model
    { name: 'demo3', testMatch: '**/demo3.spec.mjs' },
  ],
});
