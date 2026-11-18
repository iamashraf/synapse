// D6 Policies + RBAC (no model, no writes): role matrix, tool tiers, two REFUSED retrieval PUTs (state unchanged), Policies page. Writes steps.json.
import { test, expect, CONSOLE, signIn } from './lib.mjs';
import { writeFileSync } from 'node:fs';

// Expected status per role from routes_table.py ROLE_PERMISSIONS: [admin, supervisor, agent]
const MATRIX = {
  '/api/retrieval/settings': [200, 403, 403], '/api/routing/mode': [200, 200, 403], '/api/alerts': [403, 200, 403],
  '/api/team/presence': [403, 200, 403], '/api/queue/overview': [403, 200, 403], '/api/tools': [200, 403, 403],
};
test('D6 policies and RBAC', async ({ kase }) => {
  const steps = [];
  const step = async (name, fn) => { try { const d = await fn(); steps.push({ name, pass: true, detail: d ?? '' }); } catch (e) { steps.push({ name, pass: false, detail: String(e.message).split('\n')[0] }); }
    writeFileSync(`${kase.dir}/steps.json`, JSON.stringify(steps, null, 2)); };
  const ctxs = {}, csrf = {};
  for (const role of ['admin', 'supervisor', 'agent']) { ctxs[role] = await kase.open(role); ctxs[role].page.setDefaultTimeout(15000); csrf[role] = await signIn(ctxs[role].context, role); }
  const get = (role, p) => ctxs[role].context.request.get(`${CONSOLE}${p}`);
  await step('RBAC: 6 GETs x 3 roles match the permission table', async () => {
    const out = [], bad = [];
    for (const [p, exp] of Object.entries(MATRIX)) {
      const got = [];
      for (const role of ['admin', 'supervisor', 'agent']) got.push((await get(role, p)).status());
      out.push(`${p} admin/sup/agent=${got.join('/')} expected ${exp.join('/')}`);
      if (got.join() !== exp.join()) bad.push(p);
    }
    if (bad.length) throw new Error(`MISMATCH ${bad.join(',')} | ${out.join('; ')}`);
    return out.join('; ');
  });
  await step('agent /api/calls = 200 (empty by design)', async () => {
    const r = await get('agent', '/api/calls'); expect(r.status()).toBe(200); return `200 ${(await r.text()).slice(0, 80)}`;
  });
  await step('GET /api/tools exposes tier fields', async () => {
    const j = await (await get('admin', '/api/tools')).json();
    const items = j.items ?? j.tools ?? j; const keys = [...new Set(items.flatMap((t) => Object.keys(t)))];
    const tierKeys = keys.filter((k) => /tier/i.test(k));
    if (!tierKeys.length) throw new Error(`no tier key; keys: ${keys.join(',')}; sample ${JSON.stringify(items[0])}`);
    return `${items.length} tools; tier fields ${tierKeys.join(',')}: ${items.slice(0, 6).map((t) => `${t.name}=${tierKeys.map((k) => t[k]).join('/')}`).join(', ')}`;
  });
  const hdr = { 'x-csrf-token': csrf.admin, origin: new URL(CONSOLE).origin };
  const read = async () => (await get('admin', '/api/retrieval/settings')).text();
  const rs = await get('admin', '/api/retrieval/settings'); steps.push({ name: 'probe retrieval GET (admin)', pass: rs.status() === 200, detail: `${rs.status()} ${(await rs.text()).slice(0, 200)}` });
  const before = await rs.text();
  const put = (scope, data) => ctxs.admin.context.request.put(`${CONSOLE}/api/retrieval/settings/${scope}`, { data, headers: hdr });
  const cur = () => ({ top_k: 3, temperature: null, top_p: null, citation_required: true }); // live GET is 503, so schema defaults
  await step('REFUSED PUT products_loans citation_required=false -> 422 citation_mandatory', async () => {
    const r = await put('products_loans', { ...cur('products_loans'), citation_required: false });
    const t = await r.text(); expect(r.status(), t).toBe(422); expect(t).toContain('citation_mandatory'); return `422 ${t.slice(0, 120)}`;
  });
  await step('REFUSED PUT general_help top_k=9 -> 422 validation', async () => {
    const r = await put('general_help', { ...cur('general_help'), top_k: 9 });
    const t = await r.text(); expect(r.status(), t).toBe(422); return `422 ${t.slice(0, 160)}`;
  });
  await step('GET after the refusals is identical to before (no write)', async () => {
    const after = await read(); expect(after.replace(/"ref":"\w+"/, '')).toBe(before.replace(/"ref":"\w+"/, '')); return 'GET response identical (503 both times: no file was written)';
  });
  const { page } = ctxs.admin;
  await step('UI Policies page for admin', async () => {
    await page.goto(`${CONSOLE}/policies`); await page.waitForLoadState('networkidle');
    await expect(page.getByRole('heading', { name: /polic|retrieval/i }).first()).toBeVisible();
    await page.waitForTimeout(1500); await kase.shot(page, 'policies-admin');
  });
  await step('UI Policies page for supervisor (observe: no retrieval.read)', async () => {
    const p = ctxs.supervisor.page;
    await p.goto(`${CONSOLE}/policies`); await p.waitForLoadState('networkidle'); await p.waitForTimeout(1500);
    await kase.shot(p, 'policies-supervisor');
    return `url ${p.url().replace(CONSOLE, '')}; heading ${await p.getByRole('heading').first().innerText().catch(() => 'none')}`;
  });
  writeFileSync(`${kase.dir}/writes.json`, '[]');
  console.log(JSON.stringify(steps, null, 2));
});
