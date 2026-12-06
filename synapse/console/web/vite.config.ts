import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';
import type { Plugin } from 'vite';
import { cspMeta } from './csp.ts';
import { plexLicence } from './fonts/licence.ts';
import { thirdPartyLicences } from './thirdPartyLicences.ts';

/** Adds the strict CSP meta tag to the built page only (the dev server needs inline scripts). */
function cspPlugin(): Plugin {
  return {
    name: 'synapse-csp-meta',
    apply: 'build',
    transformIndexHtml: () => [
      {
        tag: 'meta',
        attrs: { 'http-equiv': 'Content-Security-Policy', content: cspMeta },
        injectTo: 'head-prepend',
      },
    ],
  };
}

export default defineConfig(({ mode }) => ({
  plugins: [react(), cspPlugin(), plexLicence(), thirdPartyLicences()],
  resolve: { alias: { '@': new URL('./src', import.meta.url).pathname } },
  server: { host: '127.0.0.1', strictPort: false, ...(mode === 'test' ? { fs: { allow: ['.', '../../..'] } } : {}) },
  build: {
    modulePreload: { polyfill: false }, // no inline script
    assetsInlineLimit: 0, // no data: URIs
    sourcemap: false,
    cssCodeSplit: true, // CSS in files, never inline
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    env: { VITE_FIXTURES: '1' },
    css: true,
    restoreMocks: true,
    fsModuleCache: false,
  },
}));
