import { defineConfig } from '@playwright/test';
import { resolve } from 'node:path';

// Demo capture: watched by a human, so slow, 1280x720, video always on, trace never (traces embed session cookies). Run: npx playwright test -c demo/playwright.config.mjs
// The `kase` fixture (lib.mjs) writes each case to $DEMO_OUT/<case-id>/. Do not use the built-in `page`/`context` fixtures.
const CALLER_WAV = process.env.CALLER_WAV; // optional: 16 kHz mono wav the fake microphone plays once (see README)
export default defineConfig({
  testDir: '.',
  testMatch: '*.spec.mjs',
  testIgnore: '_*', // _template.spec.mjs is a starting point, never run
  workers: 1,
  timeout: 10 * 60 * 1000,
  retries: 0,
  reporter: [['list']],
  outputDir: resolve(import.meta.dirname, '../../results/e2e/demo-pw'),
  metadata: { video: 'on', trace: 'off', size: { width: 1280, height: 720 } },
  use: {
    viewport: { width: 1280, height: 720 },
    // video is always on, but started by the `kase` fixture so they land in $DEMO_OUT/<case-id>/ (Playwright's own go to outputDir only)
    video: 'off', trace: 'off', // never enable trace: it records Cookie/CSRF headers
    launchOptions: {
      slowMo: Number(process.env.DEMO_SLOWMO ?? 250),
      args: [
        '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--autoplay-policy=no-user-gesture-required',
        '--disable-features=WebRtcHideLocalIpsWithMdns,LocalNetworkAccessChecks', // the last: Chromium blocks the page (help.localhost) from reaching wss://call.localhost:9980 (ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS)
        '--allow-loopback-in-peer-connection',
        ...(CALLER_WAV ? [`--use-file-for-fake-audio-capture=${CALLER_WAV}${process.env.DEMO_WAV_LOOP ? '' : '%noloop'}`] : []),
      ],
    },
  },
});
