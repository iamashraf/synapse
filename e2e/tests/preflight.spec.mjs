// Demo-1 preflight, browser part. scripts/preflight.py has already played one call by HTTP; this logs in with the admin it made
// and looks at the call on the wall and its detail. Each step writes PASS / NOT YET / FAIL to PREFLIGHT_RESULT (JSON rows).
// NOT YET: the route or screen is not built on this branch. A route that exists but answers wrongly is a FAIL.
import { test, chromium } from '@playwright/test';
import { writeFileSync } from 'node:fs';
import { leaks } from '../lib/console.mjs';

const { PREFLIGHT_USER: user, PREFLIGHT_PASSWORD: password, PREFLIGHT_CALL_ID: id, PREFLIGHT_CARD: CARD, PREFLIGHT_PIN: PIN,
  PREFLIGHT_RESULT: out, PREFLIGHT_BASE: BASE = 'http://127.0.0.1:8900' } = process.env;
const rows = [];
const add = (step, verdict, note = '') => rows.push({ step, verdict, note });
const notYet = (step, what, owner) => add(step, 'NOT YET', `${what}, owner ${owner}`);

test('demo-1 preflight: login, wall, masked detail, ended', async () => {
  const browser = await chromium.launch({ channel: 'chromium', args: ['--mute-audio'] }); // its own temp profile
  const context = await browser.newContext({ baseURL: BASE });
  const page = await context.newPage();
  const bodies = [];
  page.on('response', async (r) => { if (r.url().startsWith(`${BASE}/api/`)) bodies.push(await r.text().catch(() => '')); });
  const api = async (path) => { const r = await context.request.get(`${BASE}${path}`); bodies.push(await r.text().catch(() => '')); return r; };
  try {
    // 1 login
    const login = 'sign in on the console with the generated admin';
    try {
      await page.goto('/');
      await page.getByLabel(/user/i).fill(user);
      await page.getByLabel(/password/i).fill(password);
      await page.getByRole('button', { name: /sign in|log in/i }).click();
      await page.getByLabel(/password/i).waitFor({ state: 'detached', timeout: 15000 });
      add(login, 'PASS');
    } catch { add(login, 'FAIL', 'the sign-in form did not complete'); return; }

    // 1b the session survives a reload over plain http (the cookie is not Secure on loopback)
    const surv = 'session survives over plain http';
    const seen = [];
    page.on('console', (m) => { if (m.type() === 'error' || m.type() === 'warning') seen.push(m.text().replace(/\?\S*/g, '').slice(0, 120)); });
    page.on('pageerror', (e) => seen.push(`page error: ${String(e).slice(0, 120)}`));
    await page.reload();
    const me = await api('/api/me');
    const who = me.status() === 200 ? (await me.json()).user?.name : null;
    await page.waitForFunction(() => { const t = document.body.innerText; return t.length > 20 && !/loading your session/i.test(t); }, null, { timeout: 15000 }).catch(() => {});
    const shell = await page.locator('body').innerText();
    const stillIn = shell.length > 20 && (await page.getByLabel(/password/i).count()) === 0 && !/could not load your session|loading your session|sign in to synapse/i.test(shell);
    if (who === user && stillIn) add(surv, 'PASS');
    else add(surv, 'FAIL', `GET /api/me status ${me.status()}, signed-in app shown ${stillIn}, page text ${shell.length} chars${/could not load your session/i.test(shell) ? ' (says it could not load the session)' : ''}; ${seen.slice(0, 3).join(' | ')}`);

    // 2 wall
    const wall = 'wall shows a row for the call', detail = 'detail shows the step and a masked transcript line', ended = 'call shows as ended with a reason';
    const list = await api('/api/calls?state=all');
    if (list.status() === 404) {
      notYet(wall, 'GET /api/calls', 'gateway synapse-42'); notYet(detail, 'GET /api/calls/{id}', 'gateway synapse-42'); notYet(ended, 'GET /api/calls/{id}', 'gateway synapse-42');
    } else if (list.status() !== 200) {
      for (const s of [wall, detail, ended]) add(s, 'FAIL', `GET /api/calls status ${list.status()}`);
    } else {
      const link = page.locator(`a[href*="${id}"]`).first();
      await page.reload();
      if ((await link.isVisible({ timeout: 10000 }).catch(() => false))) add(wall, 'PASS');
      else add(wall, 'FAIL', 'the API lists calls but the wall has no row for it');
      const d = await api(`/api/calls/${id}`);
      if (d.status() === 404) { notYet(detail, 'GET /api/calls/{id}', 'gateway synapse-42'); notYet(ended, 'GET /api/calls/{id}', 'gateway synapse-42'); }
      else if (d.status() !== 200) { add(detail, 'FAIL', `status ${d.status()}`); add(ended, 'FAIL', `status ${d.status()}`); }
      else {
        const call = await d.json();
        await page.goto(`/calls/${id}`);
        const dom = await page.locator('body').innerText();
        const bad = leaks(dom + JSON.stringify(call.transcript ?? []), { pin: PIN, card: CARD });
        if (bad.length) add(detail, 'FAIL', `unmasked in the page or the transcript: ${bad.join(', ')}`);
        else if (!call.step || !(call.transcript ?? []).length) add(detail, 'FAIL', 'no step or no transcript line');
        else if (!dom.includes(call.step)) add(detail, 'FAIL', 'the page does not show the step');
        else add(detail, 'PASS');
        if (call.state === 'ended' && call.ended_reason) add(ended, 'PASS', `reason ${call.ended_reason}`);
        else add(ended, 'FAIL', `state ${call.state}, reason ${call.ended_reason ?? 'none'}`);
      }
    }

    // 3 nothing unmasked in any API response seen (and in the event stream, when it exists)
    const ac = new AbortController();
    const cookie = (await context.cookies(BASE)).map((c) => `${c.name}=${c.value}`).join('; ');
    let sse = '';
    try {
      const res = await fetch(`${BASE}/api/events`, { headers: { cookie }, signal: ac.signal });
      if (res.status === 200) {
        setTimeout(() => ac.abort(), 3000);
        const dec = new TextDecoder();
        try { for await (const chunk of res.body) sse += dec.decode(chunk, { stream: true }); } catch { /* aborted */ }
      }
    } catch { /* no stream */ }
    const bad = leaks(bodies.join('\n') + sse, { pin: PIN, card: CARD });
    add('no planted card number or PIN in any API response or event', bad.length ? 'FAIL' : 'PASS', bad.join(', '));
  } finally {
    writeFileSync(out, JSON.stringify(rows));
    await browser.close();
  }
});
