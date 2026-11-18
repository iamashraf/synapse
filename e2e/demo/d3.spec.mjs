// D3 supervisor review (READ-ONLY part): reviews list/detail, masking leak check, RBAC, /quality screens. The score PUT is NOT run (owner write). Writes steps.json.
import { test, expect, CONSOLE, signIn } from './lib.mjs';
import { writeFileSync } from 'node:fs';

test('D3 supervisor review', async ({ kase }) => {
  const steps = [];
  const step = async (name, fn) => { try { const d = await fn(); steps.push({ name, pass: true, detail: d ?? '' }); } catch (e) { steps.push({ name, pass: false, detail: String(e.message).split('\n')[0] }); } };
  const sup = await kase.open('supervisor');
  await signIn(sup.context, 'supervisor');
  let cid = null;
  await step('API: supervisor GET /api/reviews?state=all -> 200', async () => {
    const r = await sup.context.request.get(`${CONSOLE}/api/reviews?state=all`);
    expect(r.status()).toBe(200);
    const j = await r.json(); const list = j.reviews ?? [];
    cid = list[0]?.call_id ?? list[0]?.id ?? null;
    return `${list.length} reviews listed, first=${cid ?? 'none'}`;
  });
  await step('API: GET /api/reviews/{cid} detail masked (no PIN/card/last4)', async () => {
    if (!cid) return 'no ended call listed; detail and masking not exercised';
    const r = await sup.context.request.get(`${CONSOLE}/api/reviews/${cid}`);
    expect(r.status()).toBe(200);
    const t = await r.text();
    expect(t, 'unmasked 13-19 digit run').not.toMatch(/\b\d(?:[ -]?\d){12,18}\b/);
    expect(t, 'pin/last4 key with digits').not.toMatch(/"(pin|last4|card_number)"\s*:\s*"?\d/i);
    return `200, ${t.length} bytes, no card-like digit run`;
  });
  for (const path of ['/quality', ...(() => (cid ? [`/quality/${cid}`] : []))()]) {
    await step(`UI ${path} renders for supervisor`, async () => {
      await sup.page.goto(`${CONSOLE}${path}`); await sup.page.waitForLoadState('networkidle');
      await expect(sup.page.getByRole('heading').first()).toBeVisible({ timeout: 15000 });
      await sup.page.waitForTimeout(2000);
      await kase.shot(sup.page, `supervisor${path.replaceAll('/', '-')}`);
      if (path !== '/quality') expect(await sup.page.locator('body').innerText()).not.toMatch(/\b\d(?:[ -]?\d){12,18}\b/);
    });
  }
  const ag = await kase.open('agent'); await signIn(ag.context, 'agent');
  await step('RBAC: agent GET /api/reviews -> 403', async () => {
    const r = await ag.context.request.get(`${CONSOLE}/api/reviews`);
    expect(r.status()).toBe(403); return '403';
  });
  steps.push({ name: 'PUT /api/reviews/{cid}/score', pass: null, detail: 'needs serial group (admin/owner write, no delete route); not run' });
  writeFileSync(`${kase.dir}/steps.json`, JSON.stringify(steps, null, 2));
  console.log(JSON.stringify(steps, null, 2));
});
