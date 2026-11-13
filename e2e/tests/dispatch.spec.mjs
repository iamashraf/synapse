// Stack health, the dispatch burst after a worker restart, and the call-creation limit. No call here speaks.
// A regression of the spike's dispatch bug (4 drops in 20 before the fix) shows about 2 drops in 10; a lower rate would not be caught.
import { test, expect } from '@playwright/test';
import { rmSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { OUT, openCall } from '../lib/caller.mjs';
import { audit, offLoopbackListeners } from '../lib/stack.mjs';
import { callAgain, callLimits, hangUp, parsePorts, restartContainers, stackStatus, workerContainers } from '../lib/flow.mjs';
import { execFileSync } from 'node:child_process';

const BURST = 10, MIN_GAP_MS = 2000, JOIN_MS = 15000;
const CALLS = 'http://127.0.0.1:8800/calls';
const ALLOWED = ['8800/tcp', '9980/tcp', '9981/tcp', '9982/udp', '3000/tcp']; // 3000 is Langfuse: allowed, not required
const median = (xs) => { const s = [...xs].sort((a, b) => a - b), m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
const burstPosts = []; // when each burst call was posted, for the limit test that follows

test('every service is healthy and every published port is on loopback', () => {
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
});

test('no dispatch is dropped right after the workers restart', async ({}, testInfo) => {
  const { perWindow, windowSeconds, concurrent, perClient } = callLimits();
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
  let session;
  try {
    let prev = 0;
    for (let i = 0; i < BURST; i++) {
      let postAt;
      if (i === 0) {
        session = await openCall();
        expect(session.call.call_id, 'first POST /calls was refused').toBeTruthy();
        postAt = Date.now(); // the post is inside openCall, so call 0's join time is measured from when it is connected
      } else {
        await sleep(Math.max(0, prev + gapMs - Date.now()));
        const again = await callAgain(session.page);
        expect(again.call.call_id, `POST /calls ${i} was refused`).toBeTruthy();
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

test('a call past the limit is refused, and calls work again after the window', async ({}, testInfo) => {
  const { perWindow, windowSeconds, refusalStatus, origin } = callLimits();
  test.setTimeout(windowSeconds * 1000 + 240000);
  const started = Date.now();
  const since = Math.floor(started / 1000) * 1000; // audit times are whole seconds
  // burst calls posted inside the window (less a 10 s margin for them leaving it as we post) already count
  const used = burstPosts.filter((t) => t > started - windowSeconds * 1000 + 10000).length;
  const maxPosts = perWindow + 1 - used;

  const post = (headers) => fetch(CALLS, { method: 'POST', headers, signal: AbortSignal.timeout(10000) });
  const created = []; // calls this test made; every one is ended in finally so the lines are free for the next run
  const ended = new Set();
  const end = async (c) => {
    const r = await fetch(`http://127.0.0.1:8800/calls/${c.call_id}/end`, { method: 'POST', headers: { 'X-Keypad-Token': c.keypad_token, origin }, signal: AbortSignal.timeout(10000) });
    if (r.ok) ended.add(c.call_id);
    return r.status;
  };
  const evidence = {};
  try {
    let refused = null;
    for (let n = 0; n < maxPosts && !refused; n++) {
      const r = await post({ origin });
      if (r.status === 200) { const c = await r.json(); created.push(c); expect(await end(c), 'end').toBe(200); } else refused = r;
    }
    console.log(`limit: ${created.length} calls created and ended (${used} burst calls already in the window, limit ${perWindow})`);
    expect(refused, `no refusal after ${maxPosts} posts`).not.toBeNull();
    expect(refused.status).toBe(refusalStatus);
    const body = await refused.text();
    expect(JSON.parse(body)).toEqual({ detail: 'too many calls' });
    expect(body).not.toContain('token');
    const retryAfter = refused.headers.get('retry-after');
    expect(retryAfter).toMatch(/^[1-9]\d*$/);
    expect(Number(retryAfter)).toBeLessThanOrEqual(windowSeconds);
    const row = audit().find((r) => r.action === 'create_call' && r.outcome === 'refused' && r.reason === 'rate_limit' && Date.parse(r.ts) >= since);
    expect(row, 'no create_call rate_limit refusal row in the audit since the test started').toBeTruthy();

    // no Origin: refused before the rate limit, with the window full (403, not 429), and nothing is created
    const noOrigin = await post({});
    expect(noOrigin.status).toBe(403);
    expect(await noOrigin.json()).toEqual({ detail: 'forbidden' });

    evidence.refusal = { status: refused.status, body, retryAfter: Number(retryAfter), auditReason: row.reason };
    const waitS = Number(retryAfter) + 2;
    console.log(`limit: refused ${refused.status} ${body} Retry-After ${retryAfter}, audit reason ${row.reason}; waiting ${waitS} s`);
    await sleep(waitS * 1000);
    const again = await post({ origin });
    expect(again.status).toBe(200);
    const c = await again.json();
    expect(c.call_id).toBeTruthy();
    created.push(c);
    expect(await end(c), 'end').toBe(200);
    evidence.waitedSeconds = waitS;
  } finally {
    for (const c of created) if (!ended.has(c.call_id)) await end(c).catch(() => {});
    evidence.created = created.length;
    evidence.ended = ended.size;
    await testInfo.attach('limit', { body: JSON.stringify(evidence), contentType: 'application/json' });
  }
  expect(ended.size).toBe(created.length);
});
