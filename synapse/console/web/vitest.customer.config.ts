import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  plugins: [react()],
  // The CSP test reads the gateway source (synapse/customer/app.py) as text.
  server: { fs: { allow: ['../..'] } },
  test: {
    environment: 'jsdom',
    setupFiles: ['./customer/src/test/setup.ts'],
    include: ['customer/src/**/*.test.{ts,tsx}'],
    env: { VITE_FIXTURES: '1' },
    css: true,
    restoreMocks: true,
  },
});
