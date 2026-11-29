/// <reference types="vitest/config" />
import { createReadStream, readFileSync, statSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import react from '@vitejs/plugin-react';
import { defineConfig, type Plugin } from 'vite';
import { hashFiles, sourceFiles } from './scripts/fingerprint.ts';

const demosDir = resolve(import.meta.dirname, '..');
const repoRoot = resolve(demosDir, '..');

/** Dev only: serves /<slug>/<slug>-demo.mp4 from demos/<slug>/, with Range support so seeking works. */
function demoMedia(): Plugin {
  return {
    name: 'demo-player-media',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const m = /^\/([a-z0-9][a-z0-9-]*)\/([a-z0-9][a-z0-9-]*-demo\.mp4)$/.exec((req.url ?? '').split('?')[0] ?? '');
        if (!m?.[1] || !m[2]) { next(); return; }
        const file = resolve(demosDir, m[1], m[2]);
        let size: number;
        try { size = statSync(file).size; } catch { res.statusCode = 404; res.end(); return; }
        res.setHeader('Content-Type', 'video/mp4');
        res.setHeader('Accept-Ranges', 'bytes');
        const r = /^bytes=(\d*)-(\d*)$/.exec(req.headers.range ?? '');
        if (!r) { res.setHeader('Content-Length', size); createReadStream(file).pipe(res); return; }
        const start = r[1] ? Number(r[1]) : Math.max(0, size - Number(r[2]));
        const end = r[1] && r[2] ? Math.min(Number(r[2]), size - 1) : size - 1;
        if (start > end || start >= size) { res.statusCode = 416; res.setHeader('Content-Range', `bytes */${size}`); res.end(); return; }
        res.statusCode = 206;
        res.setHeader('Content-Range', `bytes ${start}-${end}/${size}`);
        res.setHeader('Content-Length', end - start + 1);
        createReadStream(file, { start, end }).pipe(res);
      });
    },
  };
}

/** Stamps assets/app.js with the hash of the player's source; the staleness guard compares it (after minify, which drops banners). */
function sourceStamp(): Plugin {
  return {
    name: 'demo-player-source-stamp',
    apply: 'build',
    writeBundle() {
      const file = resolve(import.meta.dirname, 'assets/app.js');
      const stamp = `/* demo-player source sha256:${hashFiles(repoRoot, sourceFiles(import.meta.dirname))} */\n`;
      writeFileSync(file, stamp + readFileSync(file, 'utf8'));
    },
  };
}

// The build is a classic IIFE script (not a module) so demos/index.html runs from file://, where module scripts are blocked.
export default defineConfig(({ command }) => ({
  plugins: [react(), demoMedia(), sourceStamp()],
  publicDir: false,
  define: command === 'build' ? { 'process.env.NODE_ENV': JSON.stringify('production') } : {},
  server: { host: '127.0.0.1', port: 5180, strictPort: false, fs: { allow: [repoRoot] } },
  build: {
    outDir: 'assets',
    emptyOutDir: false, // assets/manifest.js is written by scripts/build-manifest.ts
    assetsInlineLimit: 0,
    sourcemap: false,
    lib: { entry: 'src/main.tsx', formats: ['iife'], name: 'DemoPlayer', fileName: () => 'app.js', cssFileName: 'app' },
  },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.{ts,tsx}', 'scripts/**/*.test.ts', 'review/**/*.test.ts'],
    restoreMocks: true,
  },
}));
