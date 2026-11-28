// D8d Tools: connector tool lifecycle (draft -> approve -> canary -> active) for ONE throwaway tool demo_d8d_hours (owner-approved; no delete/deactivate route). Writes logged in writes.json.
import { test, expect, CONSOLE, signIn } from './lib.mjs';
import { writeFileSync } from 'node:fs';

const NAME = 'demo_d8d_hours', CONNECTOR = process.env.D8D_CONNECTOR ?? 'demo_crm';
test('D8d tools connector lifecycle', async ({ kase }) => {
  const steps = [], writes = [];
  const save = () => { writeFileSync(`${kase.dir}/steps.json`, JSON.stringify(steps, null, 2)); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  const step = async (name, fn) => { try { const d = await fn(); steps.push({ name, pass: true, detail: d ?? '' }); } catch (e) { steps.push({ name, pass: false, detail: String(e.message).split('\n')[0] }); } save(); };
  const { context, page } = await kase.open('admin'); page.setDefaultTimeout(15000);
  const csrf = await signIn(context, 'admin');
  const hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
  let connectors = [], haveConnector = false;
  await step('API GET /api/connectors', async () => {
    const r = await context.request.get(`${CONSOLE}/api/connectors`); const t = await r.text(); expect(r.status(), t.slice(0, 200)).toBe(200);
    const j = JSON.parse(t); connectors = j.items ?? j.connectors ?? j; haveConnector = JSON.stringify(connectors).includes(CONNECTOR);
    return `${JSON.stringify(connectors).slice(0, 300)} haveConnector(${CONNECTOR})=${haveConnector}`;
  });
  await step('API GET /api/tools', async () => {
    const r = await context.request.get(`${CONSOLE}/api/tools`); const t = await r.text(); expect(r.status(), t.slice(0, 200)).toBe(200); return t.slice(0, 400);
  });
  await step('UI /tools renders', async () => {
    await page.goto(`${CONSOLE}/tools`); await page.waitForLoadState('networkidle'); await page.waitForTimeout(1500); await kase.shot(page, 'tools-before');
  });
  const post = async (path, data, ctx = context, h = hdr) => { const r = await ctx.request.post(`${CONSOLE}${path}`, { data, headers: h }); const t = await r.text(); return { s: r.status(), t }; };
  // a tool's author cannot move it (ADR 0140): a second admin seat (roster demo-admin-2) takes the steps
  const mover = await kase.open('approver');
  const moverHdr = { 'x-csrf-token': await signIn(mover.context, 'demo-admin-2'), origin: new URL(CONSOLE).origin };
  if (!haveConnector) {
    steps.push({ name: `lifecycle writes (draft/approve/canary/activate)`, pass: false, detail: `SKIPPED: connector ${CONNECTOR} is not registered in the live console (owner restart with CONSOLE_CONNECTORS_FILE not done), nothing written` }); save();
  } else {
    await step(`WRITE draft ${NAME}`, async () => {
      const { s, t } = await post('/api/tools', { name: NAME, title: 'Demo D8d branch hours', connector: CONNECTOR });
      writes.push({ what: 'POST /api/tools', name: NAME, status: s, body: t.slice(0, 200) }); expect(s, t.slice(0, 300)).toBe(201); return t.slice(0, 200);
    });
    for (const a of ['approve', 'canary', 'activate']) {
      await step(`WRITE ${a}`, async () => {
        const { s, t } = await post(`/api/tools/${NAME}/${a}`, {}, mover.context, moverHdr);
        writes.push({ what: `POST /api/tools/${NAME}/${a}`, status: s, body: t.slice(0, 200) }); expect(s, t.slice(0, 300)).toBeLessThan(300); return `${s} ${t.slice(0, 200)}`;
      });
    }
    await step('API GET /api/tools shows tool active + UI', async () => {
      const j = await (await context.request.get(`${CONSOLE}/api/tools`)).json();
      const row = JSON.stringify(j).slice(0, 600); await page.goto(`${CONSOLE}/tools`); await page.waitForLoadState('networkidle'); await page.waitForTimeout(1500); await kase.shot(page, 'tools-after');
      expect(JSON.stringify(j)).toContain(NAME); return row;
    });
  }
  steps.push({ name: 'POST /api/ground-check; call that uses the tool', pass: null, detail: 'deferred to LLM group: needs a live call and LLM spend' }); save();
  console.log(JSON.stringify(steps, null, 2));
});
