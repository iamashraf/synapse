// Read-only studio export for slate overlays. GET only, ~1 per second, one login. Credentials are read here and never printed.
// usage: node scripts/slate_export.mjs <outdir> <path> [<path>...]   (path: /api/studio/... ; or LIST for every /blocks page)
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { parseRoster } from '../e2e/demo/roles.mjs';

const CONSOLE = process.env.DEMO_CONSOLE ?? 'http://127.0.0.1:8900';
const USER = process.env.DEMO_ADMIN ?? 'demo-admin-2';
const roster = process.env.DEMO_ROSTER ?? new URL('../.secrets/demo/demo-roster.md', import.meta.url).pathname;
const [out, ...paths] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const pw = parseRoster(readFileSync(roster, 'utf8'))[USER];
if (!pw) throw new Error('no password for ' + USER);
const origin = new URL(CONSOLE).origin;
const r = await fetch(`${CONSOLE}/api/login`, { method: 'POST', headers: { 'content-type': 'application/json', origin }, body: JSON.stringify({ username: USER, password: pw }) });
if (!r.ok) throw new Error('login failed ' + r.status);
const cookie = r.headers.getSetCookie().map((c) => c.split(';')[0]).join('; ');
let n = 1;
const get = async (p) => {
  await new Promise((s) => setTimeout(s, 1100));
  n++;
  return fetch(CONSOLE + p, { headers: { cookie } });
};
for (const p of paths) {
  if (p === 'LIST') { // every page of /blocks, merged
    const items = [];
    for (let after = ''; ; ) {
      const j = await (await get('/api/studio/blocks' + (after ? `?after=${after}` : ''))).json();
      items.push(...j.items);
      if (!(after = j.next)) break;
    }
    writeFileSync(`${out}/LIST.json`, JSON.stringify(items));
    console.log('LIST', items.length);
    continue;
  }
  const g = await get(p);
  const text = await g.text();
  writeFileSync(`${out}/${p.replace(/^\/api\/studio\//, '').replace(/[/?&=]/g, '_')}.json`, text);
  console.log(g.status, p, text.length);
}
console.log('requests', n);
