// D6r: D6 rerun after retrieval-settings-seed-r + retrieval-reload-r. Reads settings, edits general_help top_k through the Policies UI,
// checks the knowledge container's file, then restores the original through the UI. Refused PUTs are 422 (no write). No model, $0.
import { test, expect, CONSOLE, signIn } from './lib.mjs';
import { writeFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';

const MATRIX = {
  '/api/retrieval/settings': [200, 403, 403], '/api/routing/mode': [200, 200, 403], '/api/alerts': [403, 200, 403],
  '/api/team/presence': [403, 200, 403], '/api/queue/overview': [403, 200, 403], '/api/tools': [200, 403, 403],
};
// read-only: top_k of one scope from the file the knowledge service loads (no other content is printed)
const fileTopK = (scope) => JSON.parse(execFileSync('podman', ['exec', 'synapse-knowledge-1', 'cat', '/data/retrieval/knowledge_settings.json'], { encoding: 'utf8' }))[scope]?.top_k;

test('D6r2 policies rerun', async ({ kase }) => {
  const steps = [], writes = [];
  const save = () => { writeFileSync(`${kase.dir}/steps.json`, JSON.stringify(steps, null, 2)); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  const step = async (name, fn) => { try { const d = await fn(); steps.push({ name, pass: true, detail: d ?? '' }); } catch (e) { steps.push({ name, pass: false, detail: String(e.message).split('\n')[0] }); } save(); };
  const ctxs = {}, csrf = {};
  for (const role of ['admin', 'supervisor', 'agent']) { ctxs[role] = await kase.open(role); ctxs[role].page.setDefaultTimeout(15000); csrf[role] = await signIn(ctxs[role].context, role); }
  const get = (role, p) => ctxs[role].context.request.get(`${CONSOLE}${p}`);
  const hdr = { 'x-csrf-token': csrf.admin, origin: new URL(CONSOLE).origin };
  const put = (scope, data) => ctxs.admin.context.request.put(`${CONSOLE}/api/retrieval/settings/${scope}`, { data, headers: hdr });
  const items = async () => (await (await get('admin', '/api/retrieval/settings')).json()).items;
  const topK = async (scope) => (await items()).find((i) => i.scope === scope).settings.top_k;
  const SCOPE = 'general_help'; let orig;

  await step('RBAC: 6 GETs x 3 roles match the permission table', async () => {
    const out = [], bad = [];
    for (const [p, exp] of Object.entries(MATRIX)) {
      const got = []; for (const role of ['admin', 'supervisor', 'agent']) got.push((await get(role, p)).status());
      out.push(`${p} ${got.join('/')}`); if (got.join() !== exp.join()) bad.push(p);
    }
    if (bad.length) throw new Error(`MISMATCH ${bad.join(',')} | ${out.join('; ')}`); return out.join('; ');
  });
  await step('GET /api/retrieval/settings (admin) = 200, both scopes', async () => {
    const r = await get('admin', '/api/retrieval/settings'); expect(r.status()).toBe(200);
    const it = (await r.json()).items; expect(it.map((i) => i.scope).sort()).toEqual(['general_help', 'products_loans']);
    orig = it.find((i) => i.scope === SCOPE).settings; return `${SCOPE} top_k=${orig.top_k}; products_loans citation_locked=${it.find((i) => i.scope === 'products_loans').citation_locked}`;
  });
  await step('REFUSED PUT products_loans citation_required=false -> 422 citation_mandatory', async () => {
    const r = await put('products_loans', { top_k: 3, temperature: null, top_p: null, citation_required: false }); const t = await r.text();
    expect(r.status(), t).toBe(422); expect(t).toContain('citation_mandatory'); return '422 citation_mandatory';
  });
  await step('REFUSED PUT general_help top_k=9 -> 422', async () => {
    const r = await put(SCOPE, { ...orig, top_k: 9 }); expect(r.status()).toBe(422); expect(await topK(SCOPE)).toBe(orig.top_k); return '422, value unchanged';
  });
  const { page } = ctxs.admin;
  await step('UI Policies page renders settings (1280 and 360)', async () => {
    await page.goto(`${CONSOLE}/policies`); await page.waitForLoadState('networkidle');
    await expect(page.getByLabel(/Passages per answer/).first()).toBeVisible(); await page.waitForTimeout(1000);
    await kase.shot(page, 'policies-admin-1280');
    await page.setViewportSize({ width: 360, height: 740 }); await page.waitForTimeout(800); await kase.shot(page, 'policies-admin-360');
    await page.setViewportSize({ width: 1280, height: 720 });
  });
  const uiSet = async (v, shot) => {
    await page.goto(`${CONSOLE}/policies`); await page.waitForLoadState('networkidle');
    const f = page.getByLabel(/Passages per answer/).first(); await f.fill(String(v));
    await page.getByRole('button', { name: 'Save settings for General help' }).click();
    await expect(page.getByText('General help settings saved.')).toBeVisible(); await page.waitForTimeout(800); await kase.shot(page, shot);
  };
  const newK = orig?.top_k === 4 ? 5 : 4;
  await step(`WRITE UI general_help top_k ${orig?.top_k} -> ${newK}`, async () => {
    writes.push({ what: 'UI save general_help top_k', from: orig.top_k, to: newK }); save();
    await uiSet(newK, 'policies-after-edit'); expect(await topK(SCOPE)).toBe(newK); return `API GET top_k=${newK}`;
  });
  await step('Reload path: knowledge container file carries the new value', async () => { expect(fileTopK(SCOPE)).toBe(newK); return `file top_k=${newK} (knowledge reads it by mtime on next search; code present: current_settings)`; });
  await step(`WRITE UI restore general_help top_k -> ${orig?.top_k}`, async () => {
    writes.push({ what: 'UI restore general_help top_k', to: orig.top_k }); save();
    await uiSet(orig.top_k, 'policies-after-restore'); expect(await topK(SCOPE)).toBe(orig.top_k); expect(fileTopK(SCOPE)).toBe(orig.top_k); return `restored, API and file top_k=${orig.top_k}`;
  });
  // safety net: never leave the edited value
  if (orig && (await topK(SCOPE)) !== orig.top_k) { const r = await put(SCOPE, orig); writes.push({ what: 'API safety restore', status: r.status() }); }
  save(); console.log(JSON.stringify(steps, null, 2));
});
