// D8b-ui: the Studio phone-numbers page driven in the UI by the admin+supervisor demo account (plain admin lacks calls.read, so the page shows "Not available").
// Binds line `balance` to demo_d8a_flow v001 through the Change dialog, then restores main_line v004 the same way. Writes logged in writes.json.
import { test, expect, ROLES, CONSOLE, signIn, pickOption } from './lib.mjs';
import { writeFileSync } from 'node:fs';

ROLES.admin = 'demo-admin-sup';
const LINE = 'balance', NEW = { flow: 'demo_d8a_flow', version: 'v001' }, ORIG = { flow: 'main_line', version: 'v004' };
test('D8b-ui studio bind lines via UI', async ({ kase }) => {
  const steps = [], writes = [];
  const save = () => { writeFileSync(`${kase.dir}/steps.json`, JSON.stringify(steps, null, 2)); writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2)); };
  const step = async (name, fn) => { try { const d = await fn(); steps.push({ name, pass: true, detail: d ?? '' }); } catch (e) { steps.push({ name, pass: false, detail: String(e.message).split('\n')[0] }); } save(); };
  const { context, page } = await kase.open('admin'); page.setDefaultTimeout(15000);
  await signIn(context, 'admin');
  const cur = async () => { const l = (await (await context.request.get(`${CONSOLE}/api/lines`)).json()).items.find((x) => x.id === LINE); return l; };
  const change = async (to, from, confirm) => {
    await page.goto(`${CONSOLE}/lines`); await page.waitForLoadState('networkidle');
    await page.getByRole('button', { name: /Change the version/ }).first().waitFor();
    const row = page.getByRole('row').filter({ hasText: `${from.flow} v${Number(from.version.slice(1))}` }).filter({ hasText: /balance/i }).first();
    await row.getByRole('button', { name: /Change the version/ }).click();
    const dlg = page.getByRole('dialog');
    await pickOption(page, dlg.getByLabel('Flow'), to.flow);
    await pickOption(page, dlg.getByLabel('Version'), to.version);
    await kase.shot(page, `dialog-${confirm}`);
    await dlg.getByRole('button', { name: /^(Switch|Roll back) to/ }).click();
    await expect(dlg).toBeHidden({ timeout: 10000 });
    writes.push({ what: `UI Change version dialog on line ${LINE}`, line: LINE, from, to });
  };

  await step('UI /lines renders phone numbers (admin+supervisor)', async () => {
    await page.goto(`${CONSOLE}/lines`); await page.waitForLoadState('networkidle');
    await page.waitForTimeout(1500); await kase.shot(page, 'lines-list');
    await expect(page.getByRole('heading', { name: /phone numbers/i }).first()).toBeVisible();
    await expect(page.getByText(/not available/i)).toHaveCount(0);
    await expect(page.getByRole('button', { name: /Change the version/ }).first()).toBeVisible();
    await page.waitForTimeout(1500); await kase.shot(page, 'lines-list');
    const l = await cur(); expect(`${l.flow}@${l.version}`).toBe(`${ORIG.flow}@${ORIG.version}`); return `balance on ${l.flow}@${l.version}`;
  });
  await step('UI /phone-numbers alias renders (probe)', async () => {
    await page.goto(`${CONSOLE}/phone-numbers`); await page.waitForLoadState('networkidle'); await page.waitForTimeout(1500); await kase.shot(page, 'phone-numbers-alias');
    await expect(page.getByText(/not available/i)).toHaveCount(0);
    await expect(page.getByRole('button', { name: /Change the version/ }).first()).toBeVisible();
  });
  await step(`WRITE UI bind ${LINE} -> ${NEW.flow} ${NEW.version}`, async () => {
    await change(NEW, ORIG, 'bind'); await page.waitForTimeout(1500); await kase.shot(page, 'lines-after-bind');
    await expect(page.getByText(`${NEW.flow} v1`).first()).toBeVisible();
    const l = await cur(); expect(`${l.flow}@${l.version}`).toBe(`${NEW.flow}@${NEW.version}`); return `API confirms ${l.flow}@${l.version} by=${l.by}`;
  });
  await step(`WRITE UI restore ${LINE} -> ${ORIG.flow} ${ORIG.version}`, async () => {
    await change(ORIG, NEW, 'restore'); await page.waitForTimeout(1500); await kase.shot(page, 'lines-after-restore');
    const l = await cur(); expect(`${l.flow}@${l.version}`).toBe(`${ORIG.flow}@${ORIG.version}`); return `API confirms ${l.flow}@${l.version}`;
  });
  // Safety net: never leave the line on the demo flow.
  const now = await cur();
  if (`${now.flow}@${now.version}` !== `${ORIG.flow}@${ORIG.version}`) {
    const r = await context.request.post(`${CONSOLE}/api/lines/${LINE}/bind`, { data: { ...ORIG, expected: { flow: now.flow, version: now.version } },
      headers: { 'x-csrf-token': (await (await context.request.get(`${CONSOLE}/api/me`)).json()).csrf, origin: new URL(CONSOLE).origin } });
    writes.push({ what: 'POST bind (API safety restore)', line: LINE, to: ORIG, status: r.status() }); steps.push({ name: 'API safety restore', pass: r.status() === 200, detail: String(r.status()) });
  }
  save(); console.log(JSON.stringify(steps, null, 2));
});

// Read-only pass: supervisor nav pages (no writes).
test('D8b-ui supervisor nav screenshots', async ({ kase }) => {
  const { context, page } = await kase.open('supervisor'); page.setDefaultTimeout(15000);
  await signIn(context, 'supervisor');
  const res = [];
  for (const p of ['team', 'queue', 'alerts', 'quality']) { // no simulator: a supervisor may not place test calls (sim.run is admin and superuser only)
    await page.goto(`${CONSOLE}/${p}`); await page.waitForLoadState('networkidle'); await page.waitForTimeout(1500);
    await kase.shot(page, `sup-${p}`);
    res.push({ page: p, notAvailable: await page.getByText(/not available/i).count() > 0 });
  }
  writeFileSync(`${kase.dir}/sup-nav.json`, JSON.stringify(res, null, 2)); console.log(JSON.stringify(res));
});
