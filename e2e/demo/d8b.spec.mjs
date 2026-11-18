// D8b Studio lines: list phone numbers, bind ONE line to demo_d8a_flow v001 via the admin API, then restore the original binding (owner-approved writes, logged in writes.json).
import { test, expect, CONSOLE, signIn } from './lib.mjs';
import { writeFileSync } from 'node:fs';

const NEW = { flow: 'demo_d8a_flow', version: 'v001' };
test('D8b studio bind lines', async ({ kase }) => {
  const steps = [], writes = [];
  const save = () => { writeFileSync(`${kase.dir}/steps.json`, JSON.stringify(steps, null, 2)); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  const step = async (name, fn) => { try { const d = await fn(); steps.push({ name, pass: true, detail: d ?? '' }); } catch (e) { steps.push({ name, pass: false, detail: String(e.message).split('\n')[0] }); } save(); };
  const { context, page } = await kase.open('admin'); page.setDefaultTimeout(15000);
  const csrf = await signIn(context, 'admin');
  const hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
  let line, orig;
  const getLine = async () => (await (await context.request.get(`${CONSOLE}/api/lines`)).json()).items.find((l) => l.id === line.id);
  // The UI /lines page shows "Not available: not part of your role's views" for admin (finding), so binds go over the admin API.
  const apiBind = async (to, from) => {
    const r = await context.request.post(`${CONSOLE}/api/lines/${line.id}/bind`, { data: { ...to, expected: from }, headers: hdr });
    const t = await r.text(); expect(r.status(), t.slice(0, 300)).toBe(200);
    writes.push({ what: 'POST /api/lines/{id}/bind', line: line.id, from, to, status: 200 }); return JSON.parse(t);
  };

  await step('API GET /api/lines lists phone numbers', async () => {
    const j = await (await context.request.get(`${CONSOLE}/api/lines`)).json();
    expect(j.items.length).toBeGreaterThan(0);
    line = j.items.find((l) => l.test_only && l.flow !== NEW.flow) ?? j.items.find((l) => l.flow !== NEW.flow); orig = { flow: line.flow, version: line.version };
    writeFileSync(`${kase.dir}/lines-before.json`, JSON.stringify(j.items, null, 2));
    return `${j.items.length} lines: ${j.items.map((l) => `${l.id}=${l.flow}@${l.version}${l.test_only ? '(test)' : ''}`).join(', ')}; chosen ${line.id}`;
  });
  await step('UI /lines renders the phone numbers table', async () => {
    await page.goto(`${CONSOLE}/lines`); await page.waitForLoadState('networkidle');
    await expect(page.getByRole('heading', { name: /phone numbers/i }).first()).toBeVisible({ timeout: 15000 });
    await page.waitForTimeout(1500); await kase.shot(page, 'lines-list');
  });
  await step(`WRITE API bind ${line?.id} -> ${NEW.flow} ${NEW.version}`, async () => {
    const out = await apiBind(NEW, orig);
    const now = await getLine(); expect(`${now.flow}@${now.version}`).toBe(`${NEW.flow}@${NEW.version}`);
    return `200 now ${now.flow}@${now.version} by=${now.by} bound_at=${out.bound_at}`;
  });
  await step('UI /lines after bind (observation)', async () => {
    await page.goto(`${CONSOLE}/lines`); await page.waitForLoadState('networkidle'); await page.waitForTimeout(1500);
    await kase.shot(page, 'lines-after-bind');
    await expect(page.getByText(`${NEW.flow} v1`).first()).toBeVisible({ timeout: 4000 });
  });
  await step(`WRITE API restore ${line?.id} -> ${orig?.flow} ${orig?.version} (undo)`, async () => {
    await apiBind(orig, NEW);
    const now = await getLine(); expect(`${now.flow}@${now.version}`).toBe(`${orig.flow}@${orig.version}`);
    return `restored ${now.flow}@${now.version}`;
  });
  // Safety net: never leave the line on the demo flow.
  const now = await getLine();
  if (`${now.flow}@${now.version}` !== `${orig.flow}@${orig.version}`) {
    const r = await context.request.post(`${CONSOLE}/api/lines/${line.id}/bind`, { data: { ...orig, expected: { flow: now.flow, version: now.version } }, headers: hdr });
    writes.push({ what: 'POST bind (API safety restore)', line: line.id, to: orig, status: r.status() }); steps.push({ name: 'API safety restore', pass: r.status() === 200, detail: String(r.status()) });
  }
  writeFileSync(`${kase.dir}/lines-after.json`, JSON.stringify((await (await context.request.get(`${CONSOLE}/api/lines`)).json()).items, null, 2));
  save(); console.log(JSON.stringify(steps, null, 2));
});
