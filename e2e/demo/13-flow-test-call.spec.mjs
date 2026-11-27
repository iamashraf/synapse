// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 13: test a new workflow in a test chat. Bind a public phone number to the published demo_studio_flow in the Phone numbers dialog, open a chat on it in the Caller simulator, end it, find it on the Live wall and read its path on the call detail, then put the number back.
// Role: admin+supervisor (demo-admin-sup): the admin role covers Lines and the Caller simulator; the supervisor role adds the Live wall and call detail. Needs a published demo_studio_flow (run demo 10 first); the line is DEMO_LINE (default `general`, whose usual flow is general_line).
// Spends one model reply (the first AI step answers one question): book it in the demo spend ledger. The chat itself is a real call record on the live stack.
// Writes: two binds. The `finally` restores the original binding by API with `expected` and asserts it against GET /api/lines. flows/ is backed up first, writes go to writes.json. New calls on that line use the demo flow while the demo runs: do not run it while a test call is in progress.
// The simulator's "Watch on the Live wall" link opens a new tab, which is not recorded, so the spec uses the sidebar instead. Refuses without DEMO_CONFIRM=1. Output: $DEMO_OUT/13-flow-test-call/. See demos/13-flow-test-call/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, writes, getFlow, getLine, restoreLine, changeLine, nav, FLOW } from './flows-lib.mjs';

const ID = '13-flow-test-call';
const QUESTION = 'What are your branch opening hours?';

test(`${ID} a new workflow in a test chat`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this rebinds a live phone number and spends a model reply. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const W = writes(kase.dir);
  const LINE = process.env.DEMO_LINE ?? 'general';
  let a, orig;
  try {
    a = api(context, await signIn(context, 'demo-admin-sup'));
    W.guard(); // fails now, before the marker, unless DEMO_FLOWS_DIR points at the live flows/
    const flow = FIXTURES ? undefined : await getFlow(a);
    if (!FIXTURES) expect(flow?.active, `${FLOW} needs a published version: run demo 10 first`).toBeTruthy();
    const active = flow?.active ?? 'v001';
    const line = FIXTURES ? undefined : await getLine(a, LINE);
    if (!FIXTURES) { expect(line, `line ${LINE}`).toBeTruthy(); expect(line.test_only ?? line.testOnly).toBeFalsy(); orig = { flow: line.flow, version: line.version }; }
    await page.goto(`${CONSOLE}/lines`);
    await useRole(page, 'demo-admin-sup');
    const label = line?.label ?? 'Branch hours and fees';
    await expect(page.getByRole('table', { name: 'Phone numbers list' })).toBeVisible();
    await n.marker();
    await n.say('intro');
    const binding = await n.say('bind', { wait: false });
    const first = await changeLine(page, label, FLOW, active, /^Switch to/);
    await binding.done();
    await expect(first.dialog.getByText(/This switches it to a different flow\./)).toBeVisible();
    W.guard();
    await first.confirm.click();
    W.add({ what: 'UI bind', line: LINE, from: orig, to: { flow: FLOW, version: active } });
    await expect(page.getByText(`${label} updated.`)).toBeVisible({ timeout: 20000 });
    if (!FIXTURES) expect((await getLine(a, LINE)).flow).toBe(FLOW);

    await nav(page, 'Caller simulator');
    await expect(page.getByRole('heading', { name: 'Set up your test' })).toBeVisible();
    const simulating = await n.say('sim', { wait: false });
    await page.getByRole('radio', { name: /Chat with us/ }).check();
    await page.getByRole('radio', { name: new RegExp(`${label}.*${FLOW}`) }).check();
    await simulating.done();
    const created = page.waitForResponse((r) => r.request().method() === 'POST' && /\/calls$/.test(new URL(r.url()).pathname));
    await page.getByRole('button', { name: 'Start chat' }).click();
    await page.getByRole('dialog', { name: 'Place a real test call?' }).getByRole('button', { name: 'Place the test call' }).click(); // every test call asks first (owner ruling: a test call is a real call)
    const callId = (await (await created).json()).call_id;
    await expect(page.getByRole('heading', { name: /^You are chatting on/ })).toBeVisible({ timeout: 60000 });
    const replies = page.locator('.thread-log li.bub.you ~ li.bub.ai'); // an AI bubble after the caller's own message
    const asking = await n.say('chat', { wait: false });
    await page.getByLabel('Your message to the bank').fill(QUESTION);
    await page.getByRole('button', { name: 'Send', exact: true }).click();
    await expect(replies.first()).toBeVisible({ timeout: 120000 });
    await expect(page.locator('.thread-typing .dots')).toHaveCount(0, { timeout: 60000 });
    await asking.done();
    await page.getByRole('button', { name: 'End chat' }).click();

    const ending = await n.say('end', { wait: false });
    await nav(page, 'Live wall');
    const row = page.locator(`[data-call-id="${callId}"]`);
    await expect(row).toBeVisible({ timeout: 30000 });
    await expect(row).toContainText(FLOW);
    await ending.done();
    const detail = await n.say('detail', { wait: false });
    await row.click();
    await expect(page.getByRole('list', { name: 'Path taken' })).toBeVisible({ timeout: 30000 });
    await expect(page.getByText(`${FLOW}@${active}`)).toBeVisible();
    await detail.done();

    const restoring = await n.say('restore', { wait: false });
    await nav(page, 'Lines');
    const back = await changeLine(page, label, orig?.flow ?? 'general_line', orig?.version ?? 'v002', /^(Switch|Roll back) to/);
    await restoring.done();
    await back.confirm.click();
    W.add({ what: 'UI bind (back)', line: LINE, to: orig });
    await expect(page.getByText(`${label} updated.`).last()).toBeVisible({ timeout: 20000 });
    if (orig) await expect(page.getByRole('row').filter({ hasText: label }).first()).toContainText(orig.flow);
    await n.say('done');
  } finally {
    try {
      n.write();
      await page.getByRole('button', { name: 'End chat' }).click({ timeout: 2000 }).catch(() => {}); // a chat left open by a failed take
    } finally { if (a && orig) await restoreLine(a, W, LINE, orig); } // safety net: never leave the line on the demo flow
  }
});
