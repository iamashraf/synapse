// Local review server for staged demo takes: npm run demos:review (in demos/player).
// 127.0.0.1 only, a random port, and a per-run token in every URL. Writes POSTs only from the same origin
// with the token header and a JSON body, so another site in the browser cannot drive it.
import { execFile } from 'node:child_process';
import { createReadStream, readFileSync, statSync } from 'node:fs';
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { join, resolve } from 'node:path';
import { indexHtml } from '../scripts/build-manifest.ts';
import { approve, CHECKLIST, listTakes, reject, SLUG, takeMp4 } from './store.ts';

export type Runner = (args: string[]) => Promise<{ code: number; output: string }>;

/** Runs review/commit.ts with fixed arguments in the repo; never a shell. */
export function commitRunner(root: string): Runner {
  return (args) => new Promise((done) => {
    execFile(process.execPath, [join(import.meta.dirname, 'commit.ts'), ...args], { cwd: root, timeout: 300_000, maxBuffer: 4 * 1024 * 1024 }, (err, stdout, stderr) => {
      done({ code: err ? (typeof err.code === 'number' ? err.code : 1) : 0, output: `${stdout}${stderr}` });
    });
  });
}

const ASSETS = new Set(['app.js', 'app.css', 'manifest.js']);
const TYPES: Record<string, string> = { js: 'text/javascript; charset=utf-8', css: 'text/css; charset=utf-8' };

function same(a: string, b: string): boolean {
  const x = Buffer.from(a);
  const y = Buffer.from(b);
  return x.length === y.length && timingSafeEqual(x, y);
}

function send(res: ServerResponse, status: number, body: string, type = 'application/json; charset=utf-8'): void {
  res.writeHead(status, { 'Content-Type': type, 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer' });
  res.end(body);
}

function sendVideo(req: IncomingMessage, res: ServerResponse, file: string): void {
  let size: number;
  try { size = statSync(file).size; } catch { send(res, 404, '{"error":"not found"}'); return; }
  const r = /^bytes=(\d*)-(\d*)$/.exec(req.headers.range ?? '');
  const start = r ? (r[1] ? Number(r[1]) : Math.max(0, size - Number(r[2]))) : 0;
  const end = r?.[1] && r[2] ? Math.min(Number(r[2]), size - 1) : size - 1;
  if (start > end || start >= size) { res.writeHead(416, { 'Content-Range': `bytes */${String(size)}` }); res.end(); return; }
  res.writeHead(r ? 206 : 200, {
    'Content-Type': 'video/mp4', 'Accept-Ranges': 'bytes', 'Content-Length': end - start + 1, 'Cache-Control': 'no-store',
    ...(r ? { 'Content-Range': `bytes ${String(start)}-${String(end)}/${String(size)}` } : {}),
  });
  createReadStream(file, { start, end }).pipe(res);
}

async function readBody(req: IncomingMessage): Promise<Record<string, unknown>> {
  let size = 0;
  const chunks: Buffer[] = [];
  for await (const c of req) {
    size += (c as Buffer).length;
    if (size > 64 * 1024) throw new Error('body too large');
    chunks.push(c as Buffer);
  }
  const v: unknown = JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
  if (typeof v !== 'object' || v === null || Array.isArray(v)) throw new Error('body must be a JSON object');
  return v as Record<string, unknown>;
}

export function createReviewServer(opts: { root: string; token: string; run?: Runner }): Server {
  const { root, token } = opts;
  const run = opts.run ?? commitRunner(root);
  const assets = join(root, 'demos/player/assets');
  const server = createServer((req, res) => {
    void (async () => {
      const addr = server.address();
      const port = typeof addr === 'object' && addr ? addr.port : 0;
      const origin = `http://127.0.0.1:${String(port)}`;
      if (req.headers.host !== `127.0.0.1:${String(port)}`) { send(res, 421, '{"error":"wrong host"}'); return; } // DNS rebinding
      const url = new URL(req.url ?? '/', origin);
      const [, tok = '', ...rest] = url.pathname.split('/');
      if (!same(tok, token)) { send(res, 404, '{"error":"not found"}'); return; }
      const path = rest.join('/');

      if (req.method === 'GET') {
        if (path === '' && !url.pathname.endsWith('/')) { res.writeHead(308, { Location: `/${token}/` }); res.end(); return; }
        if (path === '') { send(res, 200, indexHtml('assets').replace('<script src="assets/manifest.js">', '<script src="assets/review.js"></script>\n<script src="assets/manifest.js">'), 'text/html; charset=utf-8'); return; }
        if (path === 'assets/review.js') { send(res, 200, 'window.DEMO_REVIEW = true;\n', TYPES['js']); return; }
        const a = /^assets\/([a-z]+\.(js|css))$/.exec(path);
        if (a?.[1] && a[2] && ASSETS.has(a[1])) { send(res, 200, readFileSync(join(assets, a[1]), 'utf8'), TYPES[a[2]]); return; }
        const m = /^media\/([a-z0-9][a-z0-9-]*)\/take-(\d{1,6})\.mp4$/.exec(path);
        if (m?.[1] && m[2]) { sendVideo(req, res, takeMp4(root, m[1], Number(m[2]))); return; }
        if (path === 'api/state') { send(res, 200, JSON.stringify({ takes: listTakes(root), checklist: CHECKLIST })); return; }
        send(res, 404, '{"error":"not found"}');
        return;
      }
      if (req.method !== 'POST') { send(res, 405, '{"error":"method not allowed"}'); return; }
      if (req.headers.origin !== origin || !same(String(req.headers['x-review-token'] ?? ''), token) || !(req.headers['content-type'] ?? '').startsWith('application/json')) {
        send(res, 403, '{"error":"forbidden"}');
        return;
      }
      try {
        const body = await readBody(req);
        const slug = typeof body['slug'] === 'string' && SLUG.test(body['slug']) ? body['slug'] : '';
        const take = typeof body['take'] === 'number' && Number.isInteger(body['take']) ? body['take'] : -1;
        const note = typeof body['note'] === 'string' ? body['note'].slice(0, 2000) : '';
        switch (path) {
          case 'api/approve': {
            const checklist = Array.isArray(body['checklist']) ? body['checklist'].filter((c): c is string => typeof c === 'string') : [];
            send(res, 200, JSON.stringify(approve(root, slug, take, note, checklist)));
            return;
          }
          case 'api/reject': reject(root, slug, take, note); send(res, 200, '{"ok":true}'); return;
          case 'api/plan': send(res, 200, JSON.stringify(await run(body['action'] === 'push' ? ['--push', '--dry-run'] : ['--all-approved', '--dry-run']))); return;
          case 'api/commit': send(res, 200, JSON.stringify(await run(['--all-approved', '--yes']))); return;
          case 'api/push': send(res, 200, JSON.stringify(await run(['--push', '--yes']))); return;
          default: send(res, 404, '{"error":"not found"}');
        }
      } catch (e) {
        send(res, 400, JSON.stringify({ error: (e as Error).message }));
      }
    })();
  });
  return server;
}

if (import.meta.main) {
  const root = resolve(import.meta.dirname, '../../..');
  const token = randomBytes(16).toString('hex');
  const server = createReviewServer({ root, token });
  server.listen(0, '127.0.0.1', () => {
    const addr = server.address();
    const port = typeof addr === 'object' && addr ? addr.port : 0;
    console.log(`Demo review: http://127.0.0.1:${String(port)}/${token}/\nTakes from results/review/. Ctrl-C to stop.`);
  });
}
