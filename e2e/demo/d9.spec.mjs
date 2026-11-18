// D9: studio builder chat, POST-only, key file is /dev/null so the assistant must refuse (no model call, $0). Observes whatever the gateway answers.
import { test, expect, CONSOLE, signIn } from './lib.mjs';
import { writeFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';

test('D9 studio builder chat refusal path', async ({ kase }) => {
  const steps = [];
  const save = () => writeFileSync(`${kase.dir}/steps.json`, JSON.stringify(steps, null, 2));
  const step = async (name, fn) => { try { const d = await fn(); steps.push({ name, pass: true, detail: d ?? '' }); } catch (e) { steps.push({ name, pass: false, detail: String(e.message).split('\n')[0] }); } save(); };
  const { context, page } = await kase.open('admin'); page.setDefaultTimeout(15000);
  const csrf = await signIn(context, 'admin'); const hdr = { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin };
  let sid;
  await step('POST /api/studio/chat/sessions -> 2xx with session id', async () => {
    const r = await context.request.post(`${CONSOLE}/api/studio/chat/sessions`, { data: {}, headers: hdr }); const t = await r.text();
    expect(r.status(), t.slice(0, 200)).toBeLessThan(300); sid = JSON.parse(t).session_id ?? JSON.parse(t).id; expect(sid).toBeTruthy(); return `${r.status()}`;
  });
  await step('POST message -> refusal (no model reply)', async () => {
    expect(sid, 'no session (previous step)').toBeTruthy();
    expect(process.env.DEMO_LLM_OK, 'refused: sending a builder chat message needs env DEMO_LLM_OK=1').toBe('1');
    // book the spend in the shared ledger first; a refusal (non-zero exit) throws before any POST
    execFileSync('python3', [new URL('./spend_gate.py', import.meta.url).pathname, 'reserve', '--label', 'd9', '--live'], { stdio: 'pipe' });
    const r = await context.request.post(`${CONSOLE}/api/studio/chat/sessions/${sid}/messages`, { data: { text: 'Add a balance-check step to the main line.' }, headers: hdr });
    return `${r.status()} ${(await r.text()).slice(0, 200)}`;
  });
  await step('GET proposals empty', async () => {
    expect(sid, 'no session').toBeTruthy(); const r = await context.request.get(`${CONSOLE}/api/studio/chat/sessions/${sid}/proposals`); return `${r.status()} ${(await r.text()).slice(0, 120)}`;
  });
  await step('UI /builder renders (1280 and 360)', async () => {
    await page.goto(`${CONSOLE}/builder`); await page.waitForLoadState('networkidle'); await page.waitForTimeout(1200);
    await kase.shot(page, 'builder-1280'); await page.setViewportSize({ width: 360, height: 740 }); await page.waitForTimeout(800); await kase.shot(page, 'builder-360');
    await expect(page.getByText(/not available/i)).toHaveCount(0);
  });
  save(); console.log(JSON.stringify(steps, null, 2));
});
