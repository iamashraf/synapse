import { defineConfig } from '@playwright/test';
import { resolve } from 'node:path';

// Demo capture: watched by a human, so slow, 1280x720, video always on, trace never (traces embed session cookies). Run: npx playwright test -c demo/playwright.config.mjs
// The `kase` fixture (lib.mjs) writes each case to $DEMO_OUT/<case-id>/. Do not use the built-in `page`/`context` fixtures.
const CALLER_WAV = process.env.CALLER_WAV;
export default defineConfig({
  testDir: '.',
  testMatch: '*.spec.mjs',
  testIgnore: '_*',
  workers: 1,
  timeout: 10 * 60 * 1000,
  retries: 0,
  reporter: [['list']],
  outputDir: resolve(import.meta.dirname, '../../results/e2e/demo-pw'),
  metadata: { video: 'on', trace: 'off', size: { width: 1280, height: 720 } },
  use: {
    viewport: { width: 1280, height: 720 },
    video: 'off', trace: 'off', // never enable trace: it records Cookie/CSRF headers
    launchOptions: {
      slowMo: Number(process.env.DEMO_SLOWMO ?? 250),
      args: [
        '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--autoplay-policy=no-user-gesture-required',
        '--disable-features=WebRtcHideLocalIpsWithMdns,LocalNetworkAccessChecks',
        '--allow-loopback-in-peer-connection',
        // DEMO_SPKI: base64 sha256 of the local CA's public key, for a recording browser on a machine whose keychain does not trust the current CA yet
        ...(process.env.DEMO_SPKI ? [`--ignore-certificate-errors-spki-list=${process.env.DEMO_SPKI}`] : []),
        ...(CALLER_WAV ? [`--use-file-for-fake-audio-capture=${CALLER_WAV}${process.env.DEMO_WAV_LOOP ? '' : '%noloop'}`] : []),
      ],
    },
  },
});
