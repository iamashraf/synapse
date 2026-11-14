// Demo-1 preflight, browser part. scripts/preflight.py has already played one call by HTTP; this logs in with the admin it made
// and looks at the call on the wall and its detail. Each step writes PASS / NOT YET / FAIL to PREFLIGHT_RESULT (JSON rows).
// NOT YET: the route or screen is not built on this branch. A route that exists but answers wrongly is a FAIL.
import { test, chromium } from '@playwright/test';
import { writeFileSync } from 'node:fs';
import { leaks } from '../lib/console.mjs';

const { PREFLIGHT_USER: user, PREFLIGHT_PASSWORD: password, PREFLIGHT_CALL_ID: id, PREFLIGHT_LIVE_ID: live, PREFLIGHT_CARD: CARD, PREFLIGHT_PIN: PIN,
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
      // The wall lists state=live only (useWallCalls), so the call to look for is the LIVE one: the first call has already ended.
      const settled = page.waitForResponse((r) => r.url().includes('/api/calls?state='), { timeout: 10000 }).catch(() => null);
      await page.goto('/wall');
      await settled;
      const anyRow = page.locator('[data-testid="wall-row"]');
      await anyRow.first().waitFor({ timeout: 10000 }).catch(() => {});
      const row = page.locator(`[data-testid="wall-row"][data-call-id="${live}"]`);
      if ((await row.first().isVisible({ timeout: 5000 }).catch(() => false))) add(wall, 'PASS');
      else {
        const ids = await anyRow.evaluateAll((els) => els.slice(0, 5).map((e) => e.getAttribute('data-call-id')));
        const text = (await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ').slice(0, 200);
        const filt = await page.getByRole('radio', { checked: true }).first().innerText().catch(() => 'n/a');
        add(wall, 'FAIL', `the API lists calls but the wall has no row for the live call; url ${page.url()}, rows ${await anyRow.count()}, ids ${ids.join(',')}, filter ${filt}, text: ${text}`);
      }
      const d = await api(`/api/calls/${id}`);
      if (d.status() === 404) { notYet(detail, 'GET /api/calls/{id}', 'gateway synapse-42'); notYet(ended, 'GET /api/calls/{id}', 'gateway synapse-42'); }
      else if (d.status() !== 200) { add(detail, 'FAIL', `status ${d.status()}`); add(ended, 'FAIL', `status ${d.status()}`); }
      else {
        const call = await d.json();
        const seen = async (cid) => { // the detail page of one call: its text and its API transcript, for the leak check
          await page.goto(`/wall/${cid}`);
          const r = cid === id ? call : await (await api(`/api/calls/${cid}`)).json().catch(() => ({}));
          await page.getByTestId('call-detail').waitFor({ timeout: 10000 }).catch(() => {});
          return { dom: await page.locator('body').innerText(), transcript: r.transcript ?? [] };
        };
        // live call: the step is shown (an ended call shows "—" for its step by design)
        if (!live) add(detail, 'FAIL', 'no live call id');
        else {
          const l = await seen(live);
          const bad = leaks(l.dom + JSON.stringify(l.transcript), { pin: PIN, card: CARD });
          const step = page.getByTestId('call-detail-step');
          const stepText = (await step.isVisible().catch(() => false)) ? (await step.innerText()).trim() : '';
          if (bad.length) add(detail, 'FAIL', `unmasked in the page or the transcript: ${bad.join(', ')}`);
          else if (!stepText || stepText === '—') add(detail, 'FAIL', 'the live call shows no step');
          else add(detail, 'PASS', `step ${stepText}`);
        }
        // ended call: the banner and its reason; its transcript is checked too
        const e = await seen(id);
        const badEnded = leaks(e.dom + JSON.stringify(e.transcript), { pin: PIN, card: CARD });
        const bannerLoc = page.getByTestId('call-detail-ended'), reasonLoc = page.getByTestId('call-detail-ended-reason');
        let banner = false, reason = false;
        if (call.state === 'ended') {
          await bannerLoc.waitFor({ state: 'attached', timeout: 10000 }).catch(() => {});
          await bannerLoc.scrollIntoViewIfNeeded().catch(() => {});
          banner = await bannerLoc.isVisible().catch(() => false);
          reason = await reasonLoc.isVisible().catch(() => false);
        }
        if (badEnded.length) add(ended, 'FAIL', `unmasked on the ended call: ${badEnded.join(', ')}`);
        else if (call.state === 'ended' && call.ended_reason && banner && reason) add(ended, 'PASS', `reason ${call.ended_reason}`);
        else {
          const tail = (await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ').slice(-300);
          add(ended, 'FAIL', `state ${call.state}, reason ${call.ended_reason ?? 'none'}, banner ${banner}, reason shown ${reason}; url ${page.url()}, call id ${id}; count ended ${await bannerLoc.count()}, ended-reason ${await reasonLoc.count()}; text end: ${tail}`);
        }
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
