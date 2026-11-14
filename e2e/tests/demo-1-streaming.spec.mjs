// Demo 1 streaming guard: the transcript reaches the wall line by line, not in one go at the end (the owner's first run saw it
// appear all at once). Needs the stack with the `console` service. It places one live call with three spoken lines and pauses
// and checks two things: the console's event stream delivers the caller's `call.transcript` events spread across the call, and
// the call-detail page, open the whole time, shows each line soon after its event arrives and before the next line is spoken.
// Run alone: `npx playwright test --project=demo1 tests/demo-1-streaming.spec.mjs`. Not part of `live`.
import { test, expect, chromium } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { parseSse, streamingProblems } from '../lib/console.mjs';
import { openCall, say, synth, waitQuiet } from '../lib/caller.mjs';
import { hangUp } from '../lib/flow.mjs';

const CONSOLE = 'http://127.0.0.1:8900';
const LINES = ['Hello, can you hear me?', 'I would like to report a lost debit card.', 'Please tell me what you need from me.'];
const PAUSE_MS = 2000; // quiet time after the agent's reply, so the lines are spread over the call

test('demo 1 streaming: the transcript reaches the open detail page line by line, not at the end', async () => {
  test.setTimeout(8 * 60 * 1000);
  const name = `demo1s-${randomBytes(4).toString('hex')}`, password = randomBytes(18).toString('base64url'); // never printed
  const container = 'synapse-console-1';
  const added = execFileSync('python3', [`${import.meta.dirname}/../lib/add-user.py`, container, name, 'admin'],
    { env: { ...process.env, DEMO_PASSWORD: password }, encoding: 'utf8', timeout: 90000 }).trim();
  expect(added, 'the admin is made by the local command').toBe('exit=0');

  const wavs = LINES.map((t) => synth(t));
  const browser = await chromium.launch({ channel: 'chromium', args: ['--mute-audio'] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } }); // below ~1100 px the detail hides the transcript behind tabs
  const page = await context.newPage();
  const abort = new AbortController();
  const rx = []; // { id, who, at: Date.now() } for every call.transcript event, stamped when this client received it
  let caller = null;
  try {
    const field = (testId, label) => page.getByTestId(testId).or(page.getByLabel(label));
    await page.goto(CONSOLE);
    await field('login-username', 'Username').fill(name);
    await field('login-password', 'Password').fill(password);
    await page.getByTestId('login-submit').or(page.getByRole('button', { name: 'Sign in' })).click();
    await expect(field('login-password', 'Password')).toHaveCount(0, { timeout: 30000 });
    await page.goto(`${CONSOLE}/wall`);
    await expect(page.getByRole('heading', { name: 'Live wall' })).toBeVisible({ timeout: 30000 });

    const cookie = (await context.cookies(CONSOLE)).map((c) => `${c.name}=${c.value}`).join('; ');
    const res = await fetch(`${CONSOLE}/api/events`, { headers: { cookie }, signal: abort.signal });
    expect(res.status).toBe(200);
    (async () => {
      let rest = '';
      const dec = new TextDecoder();
      try {
        for await (const chunk of res.body) {
          const p = parseSse(rest + dec.decode(chunk, { stream: true }));
          rest = p.rest;
          for (const e of p.events) if (e.event === 'call.transcript') rx.push({ id: e.data?.id, who: e.data?.who, at: Date.now() });
        }
      } catch { /* aborted at the end */ }
    })();

    caller = await openCall();
    const id = caller.call.call_id;
    const row = page.locator(`[data-testid="wall-row"][data-call-id="${id}"]`).or(page.getByRole('row').filter({ hasText: id }));
    await expect(row, 'the wall row for the call').toBeVisible({ timeout: 30000 });
    await row.dblclick(); // the detail page stays open for the whole call
    await expect(page).toHaveURL(new RegExp(`/wall/${id}$`), { timeout: 30000 });

    const turns = page.locator('[data-testid="call-detail-turn"][data-who="caller"]');
    const callerEvents = () => rx.filter((e) => e.id === id && e.who === 'caller');
    const lineTimes = []; // { rx, shown } per line
    await waitQuiet(caller.page, 0); // the greeting is over before the first line
    for (const [k, wav] of wavs.entries()) {
      const { start } = await say(caller.page, wav);
      await expect.poll(() => callerEvents().length, { timeout: 60000, intervals: [250], message: `the stream delivered caller line ${k + 1}` }).toBeGreaterThan(k);
      const t = callerEvents()[k].at;
      await expect.poll(() => turns.count(), { timeout: 30000, intervals: [100], message: `the open detail page showed caller line ${k + 1}` }).toBeGreaterThan(k);
      lineTimes.push({ rx: t, shown: Date.now() });
      await waitQuiet(caller.page, start); // the agent's reply, then quiet
      await page.waitForTimeout(PAUSE_MS);
    }

    const problems = streamingProblems(lineTimes.map((l) => l.rx), lineTimes.map((l) => l.shown));
    console.log(`streaming: events at +${lineTimes.map((l) => l.rx - lineTimes[0].rx).join(', +')} ms; page lag ${lineTimes.map((l) => l.shown - l.rx).join(', ')} ms`);
    expect(problems, 'the transcript streams line by line').toEqual([]);
    await hangUp(caller.page);
  } finally {
    abort.abort();
    await caller?.context.close().catch(() => {});
    await browser.close();
    try { execFileSync('podman', ['exec', container, 'python', '-m', 'synapse.console', 'users', 'disable', name], { timeout: 30000, stdio: 'ignore' }); }
    catch { /* a failed cleanup must not hide the test's own result */ }
  }
});
