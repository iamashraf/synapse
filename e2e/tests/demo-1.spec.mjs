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
  const context = await browser.newContext();
  const page = await context.newPage();
  const bodies = [];
  page.on('response', async (r) => { if (r.url().startsWith(`${CONSOLE}/api/`)) bodies.push(await r.text().catch(() => '')); });
  let caller = null;
  const abort = new AbortController();
  const events = [];
  try {
    await test.step('1 sign in on the console (plain HTTP on loopback, said on the page)', async () => {
      await page.goto(CONSOLE);
      await expect(page.getByText(/plain http|loopback|development/i).first(), 'the dev banner names the posture').toBeVisible();
      await page.getByLabel(/user/i).fill(name);
      await page.getByLabel(/password/i).fill(password);
      await page.getByRole('button', { name: /sign in|log in/i }).click();
      await expect(page.getByLabel(/password/i)).toHaveCount(0);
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
    const api = async (path) => (await context.request.get(`${CONSOLE}${path}`)).json();
    const waitFor = (fn, ms = 60000) => expect.poll(fn, { timeout: ms, intervals: [500] });

    await test.step('2 a caller starts a call on line main and the wall row appears', async () => {
      caller = await openCall();
      const id = caller.call.call_id;
      await waitFor(async () => (await api('/api/calls?state=live')).items?.some((c) => c.id === id)).toBe(true);
      const item = (await api('/api/calls?state=live')).items.find((c) => c.id === id);
      expect(item.line).toBe('main');
      expect(item.state).toBe('live');
      expect('trace_id' in item, 'the call item carries a trace id (null when untraced)').toBe(true);
      expect(events.some((e) => e.event === 'call.started' && e.data?.id === id), 'call.started on the stream').toBe(true);
      await expect(page.locator(`a[href*="${id}"]`).first(), 'the wall row links to the call').toBeVisible({ timeout: 30000 });
    });

    const id = caller.call.call_id;
    let first;
    await test.step('3 the step changes as the caller speaks', async () => {
      first = (await api(`/api/calls/${id}`)).step;
      await say(caller.page, synth(SAY));
      await waitFor(async () => (await api(`/api/calls/${id}`)).path.length).toBeGreaterThan(1);
      const detail = await api(`/api/calls/${id}`);
      expect(detail.path.every((p) => p.step && p.at), 'each path entry has a step and a time').toBe(true);
      expect(events.some((e) => e.event === 'call.step' && e.data?.id === id), 'call.step on the stream').toBe(true);
      await page.locator(`a[href*="${id}"]`).first().click();
      await expect(page.getByText(detail.step).first(), 'the detail page shows the current step').toBeVisible({ timeout: 30000 });
      expect(first, 'the step the call started on is known').toBeTruthy();
    });

    await test.step('4 a masked transcript line appears', async () => {
      await waitFor(async () => (await api(`/api/calls/${id}`)).transcript.some((t) => t.who === 'caller')).toBe(true);
      const detail = await api(`/api/calls/${id}`);
      expect(detail.transcript.some((t) => t.who === 'agent'), 'an agent line too').toBe(true);
      expect(events.some((e) => e.event === 'call.transcript' && e.data?.id === id)).toBe(true);
      expect(leaks(JSON.stringify(detail.transcript), { pin: PIN, card: CARD }), 'masked server-side').toEqual([]);
    });

    await test.step('5 the call ends with a reason, on the wall and on the stream', async () => {
      await hangUp(caller.page);
      await waitFor(async () => (await api(`/api/calls/${id}`)).state).toBe('ended');
      const detail = await api(`/api/calls/${id}`);
      expect(REASONS).toContain(detail.ended_reason);
      expect(events.find((e) => e.event === 'call.ended' && e.data?.id === id)?.data.reason, 'call.ended carries the same reason').toBe(detail.ended_reason);
      await expect(page.getByText(/ended/i).first(), 'the wall shows it ended').toBeVisible({ timeout: 30000 });
    });

    await test.step('6 nothing unmasked reached the browser', async () => {
      const tokens = Object.entries(caller.call).filter(([k, v]) => /token/i.test(k) && typeof v === 'string' && v.length >= 16).map(([, v]) => v);
      const all = [...bodies, sseText].join('\n');
      expect(all.length, 'something was captured').toBeGreaterThan(200);
      expect(leaks(all, { pin: PIN, card: CARD, tokens })).toEqual([]);
      expect(events.filter((e) => /^call\./.test(e.event)).every((e) => e.data?.id === undefined || /^[0-9a-f]{32}$/.test(e.data.id)), 'every call id is 32 hex').toBe(true);
    });
  } finally {
    abort.abort();
    await caller?.context.close().catch(() => {});
    await browser.close();
    execFileSync('podman', ['exec', container, 'python', '-m', 'synapse.console', 'users', 'disable', name], { timeout: 30000, stdio: 'ignore' });
  }
});
