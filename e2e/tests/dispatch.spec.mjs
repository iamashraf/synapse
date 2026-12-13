// Stack health, the dispatch burst after a worker restart, and the call-creation limit. No call here speaks.
// A dispatch regression shows about 2 drops in 10; a lower rate would not be caught.
import { test, expect } from '@playwright/test';
import { rmSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { OUT, openCall } from '../lib/caller.mjs';
import { audit, offLoopbackListeners } from '../lib/stack.mjs';
import { callAgain, callLimits, endCall, endUnended, hangUp, parsePorts, restartContainers, stackStatus, workerContainers } from '../lib/flow.mjs';
import { execFileSync } from 'node:child_process';
import { request as httpRequest } from 'node:http';
import { request as httpsRequest } from 'node:https';
import { CALL_ORIGIN, MTLS } from '../lib/origin.mjs';

const BURST = 10, MIN_GAP_MS = 2000, JOIN_MS = 15000;
const CALLS = `${CALL_ORIGIN}/calls`;
const ALLOWED = ['8800/tcp', '9980/tcp', '9981/tcp', '9982/udp', '3000/tcp']; // 3000 is the Langfuse page
const median = (xs) => { const s = [...xs].sort((a, b) => a - b), m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
// An unjoined call holds a line until its room token expires (CALL_TOKEN_TTL, 600 s in compose) unless it is ended.
const LEFTOVER = 'if the server created that call it holds a line for up to the room token lifetime (CALL_TOKEN_TTL, 600 s) and its id is unknown';
const burstPosts = []; // when each burst call was posted, for the limit test that follows

// GET / on the call-state port with the given Host header; node:http lets the header be set (fetch does not).
// servername '' stops https taking the SNI name from that Host: the certificate is checked for 127.0.0.1, and the server answers the bad Host
const getWithHost = (host) => new Promise((resolve, reject) => {
  const req = (MTLS ? httpsRequest : httpRequest)({ host: '127.0.0.1', port: 8800, path: '/', headers: { Host: host }, servername: '', timeout: 5000 }, (res) => {
    let body = ''; res.on('data', (d) => { body += d; }); res.on('end', () => resolve({ status: res.statusCode, body }));
  });
  req.on('timeout', () => req.destroy(new Error('no answer in 5 s')));
  req.on('error', reject).end();
});

test('every service is healthy and every published port is on loopback', async () => {
  const status = stackStatus();
  expect(status.ok, status.text).toBe(true);
  const ps = execFileSync('podman', ['ps', '--filter', 'label=com.docker.compose.project=synapse', '--format', '{{.Ports}}'], { encoding: 'utf8', timeout: 30000 });
  const ports = parsePorts(ps);
  expect(ports.length).toBeGreaterThan(0);
  for (const p of ports) {
    expect(p.host, `${p.port}/${p.proto}`).toBe('127.0.0.1');
    expect(ALLOWED).toContain(`${p.port}/${p.proto}`);
  }
  expect(offLoopbackListeners()).toEqual([]);
  await test.step('DNS-rebinding guard: a Host that is not on the allow-list is refused', async () => {
    const bad = await getWithHost('evil.example:8800');
    expect(bad.status).toBe(403);
    expect(JSON.parse(bad.body)).toEqual({ detail: 'forbidden' });
    expect((await getWithHost('127.0.0.1:8800')).status).toBe(200); // the allowed Host reaches the same health route
  });
});

test('no dispatch is dropped right after the workers restart', async ({}, testInfo) => {
  const { perWindow, windowSeconds, concurrent, perClient, origin } = callLimits();
  // each call is hung up before the next, so these caps are never reached; they must still allow two at once
  expect(concurrent).toBeGreaterThanOrEqual(2);
  expect(perClient).toBeGreaterThanOrEqual(2);
  const inside = perWindow >= BURST;
  const gapMs = inside ? MIN_GAP_MS : Math.ceil((windowSeconds * 1000) / perWindow) + 500;
  console.log(`burst ${inside ? 'burst inside the limit' : 'spaced to fit'}: ${BURST} calls, gap ${gapMs} ms (limit ${perWindow} per ${windowSeconds} s)`);
  test.setTimeout(BURST * gapMs + 180000);

  const workers = workerContainers();
  expect(workers.length).toBeGreaterThan(0);
  await restartContainers(workers);

  const results = [];
  let session, current;
  try {
    let prev = 0;
    for (let i = 0; i < BURST; i++) {
      let postAt;
      if (i === 0) {
        try { session = await openCall(); } catch (e) { throw await windowNote(e, origin); }
        current = session.call;
        expect(current.call_id, 'first POST /calls was refused').toBeTruthy();
        postAt = Date.now(); // the post is inside openCall, so call 0's join time is measured from when it is connected
      } else {
        await sleep(Math.max(0, prev + gapMs - Date.now()));
        const again = await callAgain(session.page);
        current = again.call;
        expect(current.call_id, `POST /calls ${i} was refused`).toBeTruthy();
        postAt = again.postAt;
      }
      prev = postAt;
      burstPosts.push(postAt);
      const joined = await session.page.waitForFunction(() => document.getElementById('s-agent').classList.contains('on'), null, { timeout: JOIN_MS })
        .then(() => true, () => false);
      results.push({ i, joinMs: joined ? Date.now() - postAt : null });
      await hangUp(session.page);
    }
  } finally {
    if (current) await endUnended([current]); // a throw mid-call must not leave the line held
    await session?.context.close();
    rmSync(`${OUT}/profile`, { recursive: true, force: true });
    const dropped = results.filter((r) => r.joinMs === null).map((r) => r.i);
    await testInfo.attach('dispatch', { body: JSON.stringify({ joinMs: results.map((r) => r.joinMs), dropped }), contentType: 'application/json' });
  }
  const joins = results.map((r) => r.joinMs).filter((x) => x !== null);
  const dropped = results.filter((r) => r.joinMs === null).map((r) => r.i);
  console.log(`burst: joined ${joins.length}/${BURST}, median ${joins.length ? median(joins) : 'n/a'} ms, worst ${joins.length ? Math.max(...joins) : 'n/a'} ms, dropped [${dropped}]`);
  expect(dropped).toEqual([]);
});

// The first call of the burst was refused or failed: if the rate window is the reason, say so instead of a bare page error.
async function windowNote(err, origin) {
  const r = await fetch(CALLS, { method: 'POST', headers: { origin }, signal: AbortSignal.timeout(10000) }).catch(() => null);
  if (r?.status === 200) { await endCall(await r.json()).catch(() => {}); return err; } // not the window; the probe call is ended
  if (r?.status !== 429) return err;
  const ra = r.headers.get('retry-after');
  return new Error(`the call-creation window was not empty when the burst started: POST /calls is refused (429, ${await r.text()}); `
    + `something used the window before this test, so wait about ${ra} s (Retry-After) and run again. Original error: ${err.message}`);
}

test('a call past the limit is refused, and calls work again after the window', async ({}, testInfo) => {
  const { perWindow, windowSeconds, refusalStatus, origin } = callLimits();
  const settleMs = (windowSeconds + 2) * 1000;
  test.setTimeout(2 * settleMs + 240000);
  const started = Date.now();
  // burst calls posted inside the window (less a 10 s margin for them leaving it as we post) already count
  const used = burstPosts.filter((t) => t > started - windowSeconds * 1000 + 10000).length;
  const maxPosts = perWindow + 1 - used;

  const created = []; // calls this test made; every one is ended in finally so the lines are free for the next run
  const ended = new Set();
  const end = async (c) => {
    const r = await endCall(c);
    if (r.ok) ended.add(c.call_id);
    return r.status;
  };
  // A timeout or an unreadable body leaves a call we cannot end, so the test fails and names it.
  const post = async (headers) => {
    const at = Date.now();
    let r;
    try { r = await fetch(CALLS, { method: 'POST', headers, signal: AbortSignal.timeout(10000) }); } catch (e) { throw new Error(`POST /calls failed (${e.message}); ${LEFTOVER}`); }
    return { r, at };
  };
  const accept = async (r) => {
    let c;
    try { c = await r.json(); } catch (e) { throw new Error(`POST /calls answered 200 with an unreadable body (${e.message}); ${LEFTOVER}`); }
    created.push(c);
    expect(await end(c), 'end').toBe(200);
  };
  const untilMs = (t) => sleep(Math.max(0, t - Date.now()));
  const evidence = {};
  const postTimes = [];
  try {
    let refused = null;
    for (let n = 0; n < maxPosts && !refused; n++) {
      const { r, at } = await post({ origin });
      if (r.status === 200) { postTimes.push(at); await accept(r); } else refused = r;
    }
    const refusedAt = Date.now();
    console.log(`limit: ${created.length} calls created and ended (${used} burst calls already in the window, limit ${perWindow})`);
    expect(refused, `no refusal after ${maxPosts} posts`).not.toBeNull();
    expect(refused.status).toBe(refusalStatus);
    const body = await refused.text();
    expect(JSON.parse(body)).toEqual({ detail: 'too many calls' });
    expect(body).not.toContain('token');
    const retryAfter = refused.headers.get('retry-after');
    expect(retryAfter).toMatch(/^[1-9]\d*$/);
    expect(Number(retryAfter)).toBeLessThanOrEqual(windowSeconds);
    // A refusal is audited once per client and reason per window; later ones are only counted and carried by the NEXT row,
    // and a row is never rewritten. So either a row written since this test started, or a rate_limit row whose window
    // (its time, truncated to the second, plus the window) still covers this refusal, which then folded into it.
    const since = Math.floor(started / 1000) * 1000;
    let row;
    await test.step('refusal audited with reason rate_limit', async () => {
      const rows = audit().filter((r) => r.action === 'create_call' && r.outcome === 'refused' && r.reason === 'rate_limit');
      row = rows.find((r) => Date.parse(r.ts) >= since) ?? rows.find((r) => Date.parse(r.ts) > refusedAt - windowSeconds * 1000);
      expect(row, 'no create_call rate_limit refusal row in the audit that covers this refusal').toBeTruthy();
    });

    await test.step('no Origin: refused before the rate limit', async () => {
      // with the window full: 403, not 429, and nothing is created
      const noOrigin = (await post({})).r;
      expect(noOrigin.status).toBe(403);
      expect(await noOrigin.json()).toEqual({ detail: 'forbidden' });
    });

    // measured from the last accepted post, so every one of this test's posts has left the window before the next post
    const last = postTimes.at(-1) ?? refusedAt;
    console.log(`limit: refused ${refused.status} ${body} Retry-After ${retryAfter}, audit reason ${row.reason}; waiting until ${windowSeconds + 2} s after the last accepted post`);
    await untilMs(last + settleMs);
    const { r: again, at: againAt } = await post({ origin });
    expect(again.status).toBe(200);
    await accept(again);
    expect(created.at(-1).call_id).toBeTruthy();
    evidence.refusal = { status: refused.status, body, retryAfter: Number(retryAfter), auditReason: row.reason };
    evidence.waitedSeconds = Math.round((againAt - last) / 1000);
    // leave the shared client bucket empty for the next spec
    await untilMs(againAt + settleMs);
  } finally {
    for (const c of created) if (!ended.has(c.call_id)) await end(c).catch(() => {});
    evidence.created = created.length;
    evidence.ended = ended.size;
    await testInfo.attach('limit', { body: JSON.stringify(evidence), contentType: 'application/json' });
  }
  expect(ended.size).toBe(created.length);
});
