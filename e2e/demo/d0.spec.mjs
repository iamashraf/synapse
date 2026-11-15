// D0 health + sign-in roster: health GETs, then each roster role signs in in a real browser. READ-ONLY, FREE: no model call, no admin write.
import { writeFileSync } from 'node:fs';
import { test, expect, CONSOLE, CALLER, signIn, ROLES } from './lib.mjs';

const HEALTH = [[`${CONSOLE}/api/health`, 'console'], ['http://127.0.0.1:8800/healthz', 'callstate'], ['http://127.0.0.1:3000/api/public/health', 'langfuse'], [`http://127.0.0.1:8901/customer/lines`, 'caller-lines']];

test('D0 health and sign-in roster', async ({ kase }) => {
  const results = [];
  const step = async (name, fn) => { try { const detail = await fn(); results.push({ name, pass: true, detail }); } catch (e) { results.push({ name, pass: false, detail: String(e.message).split('\n')[0] }); } };
  const { context: c0, page: p0 } = await kase.open('health');
  for (const [url, name] of HEALTH) await step(`health ${name}`, async () => { const r = await c0.request.get(url); expect(r.status()).toBe(200); return `${r.status()} ${url}`; });
  await step('caller page renders', async () => { await p0.goto(CALLER); await p0.waitForLoadState('networkidle'); await p0.waitForTimeout(1500); await kase.shot(p0, 'caller-page'); return 'help.localhost:8901'; });
  for (const role of Object.keys(ROLES)) {
    const { context, page } = await kase.open(role);
    await step(`login ${role} (${ROLES[role]})`, async () => {
      const csrf = await signIn(context, role);
      expect(csrf).toBeTruthy();
      const me = await (await context.request.get(`${CONSOLE}/api/me`)).json();
      await page.goto(CONSOLE); await page.waitForLoadState('networkidle');
      await expect(page.getByText(/sign in/i)).toHaveCount(0);
      await page.waitForTimeout(1500);
      await kase.shot(page, `${role}-landing`);
      return `204, /api/me ok, role=${me.role ?? me.roles ?? '?'}`;
    });
  }
  writeFileSync(`${kase.dir}/results.json`, JSON.stringify(results, null, 2));
  expect(results.filter((r) => !r.pass)).toEqual([]);
});
