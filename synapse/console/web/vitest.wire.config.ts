import { defineConfig } from 'vitest/config';

/** `npm run wire-check` only. Kept apart from vite.config.ts so `npm test` never needs WIRE_DIR. */
export default defineConfig({
  resolve: { alias: { '@': new URL('./src', import.meta.url).pathname } },
  test: { environment: 'node', include: ['scripts/wire-check.run.mjs'] },
});
