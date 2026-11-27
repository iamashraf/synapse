import react from '@vitejs/plugin-react';
import { defineConfig, loadEnv } from 'vite';
import type { Plugin } from 'vite';
import { cspMetaFor } from './csp.customer.ts';
import { plexLicence } from './fonts/licence.ts';
import { thirdPartyLicences } from './thirdPartyLicences.ts';

/** Adds the CSP meta tag (strict unless CUSTOMER_CSP_MODE=relaxed) to the built page only (the dev server needs inline scripts). */
function cspPlugin(): Plugin {
  return {
    name: 'synapse-customer-csp-meta',
    apply: 'build',
    transformIndexHtml: () => [
      { tag: 'meta', attrs: { 'http-equiv': 'Content-Security-Policy', content: cspMetaFor(loadEnv('production', '.', 'CUSTOMER_')['CUSTOMER_CSP_MODE']) }, injectTo: 'head-prepend' },
    ],
  };
}

export default defineConfig({
  root: 'customer',
  publicDir: false,
  plugins: [react(), cspPlugin(), plexLicence(), thirdPartyLicences()],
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
