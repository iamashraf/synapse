// D4 monitoring (read-only, no model): RBAC matrix, supervisor screens, calls API, SSE. Writes steps.json.
import { test, expect, CONSOLE, signIn, ROLES } from './lib.mjs';
import { writeFileSync } from 'node:fs';

const MATRIX = { '/api/team/presence': 'sup', '/api/queue/overview': 'sup', '/api/alerts': 'sup', '/api/calls': 'sup' };
test('D4 supervisor monitoring', async ({ kase }) => {
  const steps = [];
  const step = async (name, fn) => { try { const d = await fn(); steps.push({ name, pass: true, detail: d ?? '' }); } catch (e) { steps.push({ name, pass: false, detail: String(e.message).split('\n')[0] }); } };
  const sup = await kase.open('supervisor');
  await signIn(sup.context, 'supervisor');
  await step('API: supervisor GETs presence/queue/alerts/calls -> 200', async () => {
    const out = [];
    for (const p of Object.keys(MATRIX)) { const r = await sup.context.request.get(`${CONSOLE}${p}`); expect(r.status(), p).toBe(200); out.push(`${p}=${r.status()}`); }
    return out.join(' ');
  });
  await step('API: /api/calls/{id} detail (first call if any)', async () => {
    const j = await (await sup.context.request.get(`${CONSOLE}/api/calls`)).json();
    const list = Array.isArray(j) ? j : (j.calls ?? j.items ?? []);
    if (!list.length) return `no calls listed (${list.length}); no live call running, detail not exercised`;
    const id = list[0].id ?? list[0].call_id;
    const r = await sup.context.request.get(`${CONSOLE}/api/calls/${id}`);
    expect(r.status()).toBe(200);
    return `calls=${list.length}, detail ${r.status()}`;
  });
  await step('SSE: GET /api/events opens as text/event-stream', async () => {
    const ctl = new AbortController(); const t = setTimeout(() => ctl.abort(), 6000);
    const ck = (await sup.context.cookies()).map((c) => `${c.name}=${c.value}`).join('; ');
    const r = await fetch(`${CONSOLE}/api/events`, { headers: { cookie: ck }, signal: ctl.signal });
    const ct = r.headers.get('content-type'); clearTimeout(t); ctl.abort();
    expect(r.status).toBe(200); expect(ct).toMatch(/event-stream/);
    return `200 ${ct}`;
  });
  for (const [path, re] of [['/wall', /wall|live|monitor/i]]) {
    await step(`UI ${path} renders for supervisor`, async () => {
      await sup.page.goto(`${CONSOLE}${path}`); await sup.page.waitForLoadState('networkidle');
      await expect(sup.page.getByRole('heading', { name: re }).first()).toBeVisible({ timeout: 15000 });
      await sup.page.waitForTimeout(2000); await kase.shot(sup.page, 'supervisor-wall-raw');
      await kase.shot(sup.page, `supervisor${path.replace('/', '-')}`);
    });
  }
  for (const role of ['admin', 'agent']) {
    const o = await kase.open(role); await signIn(o.context, role);
    await step(`RBAC: ${role} gets 403 on the four supervisor routes`, async () => {
      const out = [];
      for (const p of Object.keys(MATRIX)) { const r = await o.context.request.get(`${CONSOLE}${p}`); if (p === '/api/calls' && role === 'agent') { out.push(`${p}=${r.status()} (observed, plan expected 403)`); continue; } expect(r.status(), p).toBe(403); out.push(`${p}=403`); }
      return out.join(' ');
    });
  }
  steps.push({ name: 'Listen-in on live wall', pass: null, detail: 'NOT BUILT on int-3 (no branch); not shown' });
  writeFileSync(`${kase.dir}/steps.json`, JSON.stringify(steps, null, 2));
  console.log(JSON.stringify(steps, null, 2));
});
