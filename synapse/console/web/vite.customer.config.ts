import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';
import type { Plugin } from 'vite';
import { cspMeta } from './csp.customer.ts';

/** Adds the strict CSP meta tag to the built page only (the dev server needs inline scripts). */
function cspPlugin(): Plugin {
  return {
    name: 'synapse-customer-csp-meta',
    apply: 'build',
    transformIndexHtml: () => [
      { tag: 'meta', attrs: { 'http-equiv': 'Content-Security-Policy', content: cspMeta }, injectTo: 'head-prepend' },
    ],
  };
}

export default defineConfig({
  root: 'customer',
  publicDir: false,
  plugins: [react(), cspPlugin()],
  server: { host: '127.0.0.1', port: 5174, strictPort: false },
  build: {
    outDir: '../dist-customer',
    emptyOutDir: true,
    modulePreload: { polyfill: false }, // no inline script
    assetsInlineLimit: 0, // no data: URIs
    sourcemap: false,
    cssCodeSplit: true, // CSS in files, never inline
  },
});
