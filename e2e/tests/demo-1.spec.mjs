// Demo 1 acceptance: a real call shown live on the supervisor wall. Needs the stack up with the `console` service in the test
// posture (scripts/stack.sh up --test). Run alone: `npx playwright test --project=demo1`.
// Steps: an admin is made by the local command and logs in; a caller starts a call on line `main`; the wall row appears; the
// step changes as the caller speaks; a masked transcript line appears; the call ends with a reason. A planted PIN, full card
// number and the call's tokens must appear in no API response and no event.
import { test, expect, chromium } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { leaks, parseSse } from '../lib/console.mjs';
import { openCall, say, synth } from '../lib/caller.mjs';
import { hangUp } from '../lib/flow.mjs';

const CONSOLE = 'http://127.0.0.1:8900';
const PIN = '4821', CARD = '4111111111111111'; // fake values: the PIN is C1001's seeded one, the card number belongs to no one
const SAY = 'I lost my debit card. My PIN is four eight two one and my card number is 4111 1111 1111 1111.';
const REASONS = ['hangup', 'closed', 'expired'];

test('demo 1: a call shows live on the wall, step by step, masked, and ends with a reason', async () => {
  test.setTimeout(8 * 60 * 1000);
  const name = `demo1-${randomBytes(4).toString('hex')}`, password = randomBytes(18).toString('base64url'); // never printed
  const container = 'synapse-console-1';
  const added = execFileSync('python3', [`${import.meta.dirname}/../lib/add-user.py`, container, name, 'admin'],
    { env: { ...process.env, DEMO_PASSWORD: password }, encoding: 'utf8', timeout: 90000 }).trim();
  expect(added, 'the admin is made by the local command').toBe('exit=0');

  const browser = await chromium.launch({ channel: 'chromium', args: ['--mute-audio'] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } }); // below ~1100 px the call detail hides Path and Transcript behind tabs
  const page = await context.newPage();
  const bodies = [];
  page.on('response', async (r) => { // the page's own event stream never ends: skip it (the spec reads its own copy)
    if (r.url().startsWith(`${CONSOLE}/api/`) && !/event-stream/.test(r.headers()['content-type'] ?? '')) bodies.push(await r.text().catch(() => ''));
  });
  let caller = null;
  const abort = new AbortController();
  const events = [];
  try {
    await test.step('1 sign in on the console (plain HTTP on loopback; the page has no banner for it, see DEMO-1-ASSUMPTIONS.md)', async () => {
      await page.goto(CONSOLE); // timeouts: Playwright's 30 s action default on each line below
      // data-testid hooks (console-screens 48f1f97) first, the visible labels as the fallback for a console build without them
      const field = (testId, label) => page.getByTestId(testId).or(page.getByLabel(label));
      await field('login-username', 'Username').fill(name);
      await field('login-password', 'Password').fill(password);
      await page.getByTestId('login-submit').or(page.getByRole('button', { name: 'Sign in' })).click();
      await expect(field('login-password', 'Password'), 'the sign-in form is gone').toHaveCount(0, { timeout: 30000 });
      await page.goto(`${CONSOLE}/wall`);
      await expect(page.getByRole('heading', { name: 'Live wall' }), 'the admin may watch the wall').toBeVisible({ timeout: 30000 });
    });

    // one event stream of our own, with the session cookie, to read what the browser is sent (the page's own stream is not readable)
    const cookie = (await context.cookies(CONSOLE)).map((c) => `${c.name}=${c.value}`).join('; ');
    const res = await fetch(`${CONSOLE}/api/events`, { headers: { cookie }, signal: abort.signal });
    expect(res.status).toBe(200);
    let sseText = '';
    (async () => {
      let rest = '';
      const dec = new TextDecoder();
      try {
        for await (const chunk of res.body) {
          const text = dec.decode(chunk, { stream: true });
          sseText += text;
          const p = parseSse(rest + text);
          rest = p.rest;
          events.push(...p.events);
        }
      } catch { /* aborted at the end */ }
    })();
    const api = async (path) => { // a non-200 names only the path and status, never a body
      const r = await context.request.get(`${CONSOLE}${path}`, { timeout: 15000 });
      if (!r.ok()) throw new Error(`GET ${path.split('?')[0].replace(/[0-9a-f]{32}/, ':id')} answered ${r.status()}`);
      return r.json();
    };
    const row = (id) => page.locator(`[data-testid="wall-row"][data-call-id="${id}"]`).or(page.getByRole('row').filter({ hasText: id })); // the wall row; a row has no link, it opens on double-click or Enter
    const waitFor = (fn, ms = 60000) => expect.poll(fn, { timeout: ms, intervals: [500] });

    await test.step('2 a caller starts a call on line main and the wall row appears', async () => {
      caller = await openCall();
      const id = caller.call.call_id;
      await waitFor(async () => (await api('/api/calls?state=live')).items?.some((c) => c.id === id)).toBe(true);
      const item = (await api('/api/calls?state=live')).items.find((c) => c.id === id);
      expect(item.line).toBe('main');
      expect(item.state).toBe('live');
      expect('trace_id' in item, 'the call item carries a trace id (null when untraced)').toBe(true);
      await waitFor(() => events.some((e) => e.event === 'call.started' && e.data?.id === id)).toBe(true); // the hub polls call-state about once a second
      await expect(row(id), 'the wall row for the call').toBeVisible({ timeout: 30000 });
    });

    const id = caller.call.call_id;
    let first;
    await test.step('3 the step changes as the caller speaks', async () => {
      first = (await api(`/api/calls/${id}`)).step;
      await say(caller.page, synth(SAY));
      await waitFor(async () => (await api(`/api/calls/${id}`)).path.length).toBeGreaterThan(1);
      const detail = await api(`/api/calls/${id}`);
      expect(detail.path.every((p) => p.step && p.at), 'each path entry has a step and a time').toBe(true);
      await waitFor(() => events.some((e) => e.event === 'call.step' && e.data?.id === id)).toBe(true);
      await row(id).click(); // a click opens the call on a console with the hooks; the older build needs a double click
      await page.waitForURL(new RegExp(`/wall/${id}$`), { timeout: 5000 }).catch(() => row(id).dblclick());
      await expect(page, 'the row opened the call detail').toHaveURL(new RegExp(`/wall/${id}$`), { timeout: 30000 });
      const lastStep = detail.path[detail.path.length - 1].step;
      await expect(page.getByTestId('call-detail-path-item').or(page.getByRole('list', { name: 'Path taken' })).getByText(lastStep).first(), 'the detail path shows the latest step').toBeVisible({ timeout: 30000 });
      expect(first, 'the step the call started on is known').toBeTruthy();
    });

    await test.step('4 a masked transcript line appears', async () => {
      await waitFor(async () => (await api(`/api/calls/${id}`)).transcript.some((t) => t.who === 'caller')).toBe(true);
      const detail = await api(`/api/calls/${id}`);
      expect(detail.transcript.some((t) => t.who === 'agent'), 'an agent line too').toBe(true);
      await waitFor(() => events.some((e) => e.event === 'call.transcript' && e.data?.id === id)).toBe(true);
      await expect(page.locator('[data-testid="call-detail-turn"][data-who="caller"]').or(page.getByRole('log', { name: 'Call transcript' }).getByText('Caller', { exact: true })).first(), 'the page shows a caller turn').toBeVisible({ timeout: 30000 });
      expect(leaks(JSON.stringify(detail.transcript), { pin: PIN, card: CARD }), 'masked server-side').toEqual([]);
    });

    await test.step('5 the call ends with a reason, on the wall and on the stream', async () => {
      await hangUp(caller.page);
      await waitFor(async () => (await api(`/api/calls/${id}`)).state).toBe('ended');
      const detail = await api(`/api/calls/${id}`);
      expect(REASONS).toContain(detail.ended_reason);
      await waitFor(() => events.find((e) => e.event === 'call.ended' && e.data?.id === id)?.data.reason).toBe(detail.ended_reason);
      // the page does not show the reason (the console parses no ended_reason): it shows the ended banner; the reason is read from the API and stream above
      await expect(page.getByTestId('call-detail-ended').or(page.getByText('Call ended', { exact: true })).first(), 'the detail page says the call ended').toBeVisible({ timeout: 30000 });
      if (await page.getByTestId('call-detail-ended').count()) {
        await expect(page.getByTestId('call-detail-ended'), 'the page shows the same reason as the API').toHaveAttribute('data-reason', detail.ended_reason);
      }
    });

    await test.step('6 nothing unmasked reached the browser', async () => {
      const tokens = Object.entries(caller.call).filter(([k, v]) => /token/i.test(k) && typeof v === 'string' && v.length >= 16).map(([, v]) => v);
      const shown = await page.locator('body').innerText(); // what the browser displays, too
      const all = [...bodies, sseText, shown].join('\n');
      expect(all.length, 'something was captured').toBeGreaterThan(200);
      expect(leaks(all, { pin: PIN, card: CARD, tokens })).toEqual([]);
      expect(events.filter((e) => /^call\./.test(e.event)).every((e) => e.data?.id === undefined || /^[0-9a-f]{32}$/.test(e.data.id)), 'every call id is 32 hex').toBe(true);
    });
  } finally {
    abort.abort();
    await caller?.context.close().catch(() => {});
    await browser.close();
    try { execFileSync('podman', ['exec', container, 'python', '-m', 'synapse.console', 'users', 'disable', name], { timeout: 30000, stdio: 'ignore' }); }
    catch { /* the user stays enabled: a failed cleanup must not hide the test's own result */ }
  }
});
