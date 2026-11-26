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
  // Only under Vitest may modules read from the repo root: allRealFlows.test.ts reads flows/*.yaml to see whether the generated fixture is stale.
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
    // Without this, Vitest hands `?raw` CSS imports back empty, and the token scans would pass vacuously.
    css: true,
    restoreMocks: true,
    // The token, stat and heading guards read src/ through import.meta.glob; a cached transform keeps a stale file list, so a new file would skip the scan.
    fsModuleCache: false,
  },
}));
