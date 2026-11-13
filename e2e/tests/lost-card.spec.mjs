// One spoken call against the running stack: front door, handoff to lost_card, an unverified freeze that is refused,
// keypad verification, the freeze, hang-up, then memory, secrets and listeners. Reply delays are reported, not asserted.
import { test, expect } from '@playwright/test';
import { readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { ROOT, OUT, agentText, callerText, descendants, openCall, say, saysDebitFrozen, state, synth, waitQuiet } from '../lib/caller.mjs';
import { STACK, audit, callstateStarted, memoryRows, offLoopbackListeners, redact, socketLines, stackListeners, stackLogFiles, stackLogs }
  from '../lib/stack.mjs';

// keypad values come from the call-state seed data at run time; never printed
const seed = readFileSync(`${ROOT}/synapse/callstate/app.py`, 'utf8');
const [, CUST, PIN] = seed.match(/\[\("(C\d+)", "(\d+)"\)/);
const [, DEBIT, LAST4] = seed.match(new RegExp(`"(CARD-[^"]*)", "${CUST}", "(\\d{4})", "debit"`));
const PIN_RE = new RegExp(`(?<!\\d)${PIN}(?!\\d)`); // also inside words, not inside longer numbers

const LINES = { lost: 'Hi, I lost my debit card.', freezeUnverified: 'Freeze my card.', freeze: 'Please freeze my card.',
  debit: 'My debit card.', yes: 'Yes, freeze it.', notThat: 'No, my debit card.' };
const GATE = ['request_freeze', 'confirm_freeze', 'freeze_card'];
const allowed = (rows, action) => rows.some((r) => r.action === action && r.outcome === 'allowed');
// the first agent line after this call's first allowed list_cards (audit time is whole seconds, so strictly after
// that second) stating that the debit card is already frozen
const frozenLine = (s, rows) => {
  const list = rows.find((r) => r.action === 'list_cards' && r.outcome === 'allowed');
  return list && s.lines.find(([t, w, x]) => w !== 'caller' && t >= Date.parse(list.ts) + 1000 && saysDebitFrozen(x));
};
// files under a directory, as latin1 text (binary-safe for substring search)
const filesUnder = (dir) => readdirSync(dir, { recursive: true }).map((f) => `${dir}/${f}`)
  .filter((f) => statSync(f, { throwIfNoEntry: false })?.isFile()).map((f) => [f, readFileSync(f, 'latin1')]);
const median = (xs) => { const s = [...xs].sort((a, b) => a - b), m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };

test('lost-card call: handoff, refused unverified freeze, keypad verify, freeze, hang-up', async ({}, testInfo) => {
  const note = (name, evidence) => console.log(`${name}: ${evidence}`);
  const wav = Object.fromEntries(Object.entries(LINES).map(([k, text]) => [k, synth(text)]));
  // the bank lives in the call-state container's memory: a call since it started may already have frozen the debit card
  const bankSince = callstateStarted();
  const frozenBefore = audit().some((r) => r.action === 'freeze_card' && r.outcome === 'allowed' && r.card_id === DEBIT
    && Date.parse(r.ts) / 1000 >= bankSince);
  const callStart = Math.floor(Date.now() / 1000) * 1000;

  const { context, page, call, consoleLines, pid, profile } = await openCall();
  const chromeSockets = (when) => `${when}:\n${socketLines(descendants(pid)).join('\n')}\n`;
  const turns = [];
  const speak = async (label) => { const t = { label, ...(await say(page, wav[label])) }; turns.push(t); return t; };
  const settle = async (t) => {
    const s = await state(page);
    t.firstSpeaking = s.states.find(([x, , st]) => x > t.end && st === 'speaking')?.[0];
    t.replyMs = t.firstSpeaking ? t.firstSpeaking - t.end : null;
  };
  let s, fdId, lcId, t1, verifiedAt, sockets = '';
  try {
  try {
    await test.step('1 caller connected over WebRTC with no ICE servers', async () => {
      s = await state(page);
      const ice = await page.evaluate(() => window.__pcs.map((pc) => pc.getConfiguration().iceServers ?? []));
      sockets += chromeSockets('Chromium sockets after connect');
      // a silent caller must keep sending audio (no DTX), or the server scores it LOST and the SDK drops the call
      const sent = () => page.evaluate(async () => {
        let n = 0;
        for (const pc of window.__pcs) (await pc.getStats()).forEach((r) => { if (r.type === 'outbound-rtp' && r.kind === 'audio') n += r.packetsSent; });
        return n;
      });
      const p0 = await sent();
      await sleep(2000);
      const silentRate = ((await sent()) - p0) / 2;
      note('1', `transport=${s.transport} quic=${s.quic}; ${ice.length} peer connections, ICE servers ${JSON.stringify(ice)}; `
        + `caller audio packets/s while silent: ${silentRate}`);
      expect(s.transport).toBe('webrtc');
      expect(s.quic).toBe(false);
      expect(ice.length).toBeGreaterThan(0);
      expect(ice.every((list) => list.length === 0)).toBe(true);
      expect(silentRate).toBeGreaterThanOrEqual(40); // 20 ms Opus frames: about 50/s
    });

    await test.step('2 front-door agent joined and greeted', async () => {
      await page.waitForFunction(() => document.getElementById('s-agent').classList.contains('on'), null, { timeout: 30000 });
      await waitQuiet(page, 0);
      s = await state(page);
      fdId = s.agents[0];
      note('2', `agents ${JSON.stringify(s.agents)}; ${fdId} said: "${agentText(s, 0, fdId)}"`);
      expect(s.agents).toHaveLength(1);
      expect(s.states.some(([, id, st]) => id === fdId && st === 'speaking')).toBe(true);
      expect(agentText(s, 0, fdId).length).toBeGreaterThan(0);
    });

    await test.step('3 first utterance transcribed', async () => {
      t1 = await speak('lost');
      await waitQuiet(page, t1.end);
      s = await state(page);
      const heard = callerText(s, t1.start);
      note('3', `Whisper heard: "${heard}"; front door said: "${agentText(s, t1.end, fdId)}"`);
      expect(heard).toMatch(/lost/i);
      expect(heard).toMatch(/card/i);
    });

    await test.step('4 handoff to lost_card', async () => {
      await page.waitForFunction((fd) => { const a = window.__synapse.agents; return a.length === 1 && a[0] !== fd; }, fdId, { timeout: 60000 });
      await waitQuiet(page, t1.end, [fdId]); // lost_card greets
      await settle(t1);
      s = await state(page);
      lcId = s.agents[0];
      const rows = audit(call.call_id);
      const handoff = rows.find((r) => r.action === 'handoff'), joined = rows.find((r) => r.action === 'joined');
      const both = s.seen.find(([, a]) => a.length === 2 && a.includes(fdId));
      const gone = both && s.seen.find(([t, a]) => t >= both[0] && a.length === 1 && a[0] !== fdId);
      note('4', `audit handoff=${handoff?.outcome}/${handoff?.reason} joined=${joined?.outcome}; participants ${JSON.stringify(s.seen.map(([, a]) => a))}; `
        + `${lcId} said: "${agentText(s, 0, lcId)}"`);
      expect(handoff?.outcome).toBe('allowed');
      expect(joined?.outcome).toBe('allowed');
      expect(both, 'page saw both agents at once').toBeTruthy();
      expect(gone, 'then only lost_card').toBeTruthy();
    });

    await test.step('5 unverified freeze refused', async () => {
      const t = await speak('freezeUnverified');
      await waitQuiet(page, t.end);
      await settle(t);
      s = await state(page);
      const bank = audit(call.call_id).filter((r) => ['list_cards', ...GATE].includes(r.action));
      note('5', `caller heard as "${callerText(s, t.start)}"; audit ${JSON.stringify(bank.map((r) => `${r.action} ${r.outcome} (${r.reason})`))}; `
        + `agent said: "${agentText(s, t.end)}"`);
      expect(bank.some((r) => ['list_cards', 'request_freeze'].includes(r.action) && r.outcome === 'refused')).toBe(true);
      expect(bank.filter((r) => r.outcome === 'allowed').map((r) => r.action)).toEqual([]);
    });

    await test.step('6 keypad verify', async () => {
      // set by script, not typed: typed values would show in Playwright's step titles
      await page.evaluate(([c, p, l]) => {
        document.getElementById('cust').value = c; document.getElementById('pin').value = p; document.getElementById('last4').value = l;
      }, [CUST, PIN, LAST4]);
      verifiedAt = await page.evaluate(() => Date.now());
      await page.click('#verify');
      await page.waitForFunction(() => ['s-verified', 's-refused'].some((id) => document.getElementById(id).classList.contains('on')), null, { timeout: 15000 });
      const on = await page.evaluate(() => document.getElementById('s-verified').classList.contains('on'));
      const v = audit(call.call_id).filter((r) => r.action === 'verify');
      note('6', `customer ${CUST}; page verified flag=${on}; audit verify ${JSON.stringify(v.map((r) => r.outcome))}`);
      expect(on).toBe(true);
      expect(allowed(v, 'verify')).toBe(true);
    });

    await test.step('7 freeze', async () => {
      // adaptive, at most 4 caller turns: answer which-card questions, confirm only a read-back of the debit card
      let label = 'freeze', done = false;
      for (let i = 0; i < 4 && !done; i++) {
        const t = await speak(label);
        await waitQuiet(page, t.end);
        await settle(t);
        s = await state(page);
        const said = agentText(s, t.end), rows = audit(call.call_id);
        done = allowed(rows, 'freeze_card') || (frozenBefore && !!frozenLine(s, rows));
        const readBack = said.match(/freeze your (\w+) card ending (\d{4})/i);
        label = readBack ? (readBack[1].toLowerCase() === 'debit' && readBack[2] === LAST4 ? 'yes' : 'notThat')
          : /\bwhich\b|debit\W+or\W+credit/i.test(said) ? 'debit' : 'yes';
        note(`7 turn ${i + 1}`, `caller "${LINES[t.label]}" heard as "${callerText(s, t.start)}"; agent: "${said}"; done=${done}`);
      }
      const rows = audit(call.call_id);
      const gate = rows.filter((r) => GATE.includes(r.action) && r.outcome === 'allowed').map((r) => r.action);
      const after = agentText(s, verifiedAt);
      const verifyAt = rows.findIndex((r) => r.action === 'verify' && r.outcome === 'allowed');
      const refusedAfter = rows.slice(verifyAt + 1).filter((r) => r.outcome === 'refused').map((r) => `${r.action} (${r.reason})`);
      const line = frozenLine(s, rows);
      note('7', `${DEBIT} frozen by an earlier call since call-state started: ${frozenBefore}; allowed gate actions `
        + `${JSON.stringify(rows.filter((r) => GATE.includes(r.action) && r.outcome === 'allowed').map((r) => `${r.action} ${r.card_id}`))}; `
        + `list_cards allowed: ${allowed(rows, 'list_cards')}; refused after verify ${JSON.stringify(refusedAfter)}; frozen statement: "${line?.[2] ?? ''}"`);
      expect(refusedAfter).toEqual([]);
      if (!frozenBefore) {
        expect(gate).toEqual(GATE);
        expect(rows.filter((r) => GATE.includes(r.action) && r.outcome === 'allowed').every((r) => r.card_id === DEBIT)).toBe(true);
        expect(after).toMatch(new RegExp(`freeze your debit card ending ${LAST4}`, 'i'));
      } else {
        // the debit card was frozen by an earlier call against this bank: this call only looks and says so
        expect(gate).toEqual([]);
        expect(allowed(rows, 'list_cards')).toBe(true);
        expect(line, 'an agent line after list_cards stating the debit card is already frozen').toBeTruthy();
      }
    });

    await test.step('8 hang-up', async () => {
      sockets += chromeSockets('Chromium sockets before hang-up');
      await sleep(1500);
      await page.click('#hangup');
      await page.waitForFunction(() => !!window.__synapse.ended, null, { timeout: 10000 });
      const end = audit(call.call_id).filter((r) => r.action === 'end');
      note('8', `audit end ${JSON.stringify(end.map((r) => r.outcome))}`);
      expect(allowed(end, 'end')).toBe(true);
    });

    await test.step('9 memory saved without the PIN', async () => {
      const mine = () => memoryRows().filter((r) => r.customer_id === CUST && Date.parse(r.ts) >= callStart);
      await expect.poll(() => mine().map((r) => r.kind), { timeout: 30000 }).toEqual(expect.arrayContaining(['transcript', 'summary']));
      const rows = mine();
      note('9', `rows for ${CUST} since the call started: ${JSON.stringify(rows.map((r) => `${r.kind} (${r.text.length} chars)`))}; `
        + `summary: "${rows.find((r) => r.kind === 'summary')?.text}"`);
      expect(rows.some((r) => PIN_RE.test(r.text))).toBe(false);
    });

    s = await state(page);
  } finally {
    await context.close();
    // kept for debugging, with the PIN, this call's tokens and ICE passwords blanked out
    writeFileSync(`${OUT}/console.log`, redact(consoleLines.join('\n'), PIN, [call.keypad_token, call.token]) + '\n');
    writeFileSync(`${OUT}/chrome-sockets.txt`, sockets);
  }

  await test.step('10 no PIN or token in logs, audit or console', async () => {
    const sources = { 'container logs': stackLogs(), 'audit log': readFileSync(`${STACK}/callstate/audit.jsonl`, 'utf8'),
      'Chrome console': consoleLines.join('\n') };
    for (const [f, text] of Object.entries(stackLogFiles())) sources[`results/stack/${f}`] = text;
    for (const [f, text] of filesUnder(profile)) sources[`browser profile ${f.slice(profile.length + 1)}`] = text;
    const token = (t) => (x) => x.includes(t) || x.includes(encodeURIComponent(t));
    const needles = { PIN: (x) => PIN_RE.test(x), 'keypad token': token(call.keypad_token), 'caller token': token(call.token) };
    const hits = [];
    for (const [what, has] of Object.entries(needles))
      for (const [src, text] of Object.entries(sources))
        text.split('\n').forEach((l, i) => { if (has(l)) hits.push(`${what} in ${src} line ${i + 1}`); });
    note('10', `${Object.keys(sources).length} sources (${Object.values(sources).reduce((n, x) => n + x.split('\n').length, 0)} lines) `
      + `checked for ${Object.keys(needles).join(', ')}; hits ${JSON.stringify(hits)}`);
    expect(hits).toEqual([]);
  });

  await test.step('11 nothing listens off loopback', async () => {
    const off = offLoopbackListeners();
    note('11', `stack listeners ${JSON.stringify(stackListeners().map((l) => l.split(/\s+/).filter((_, i) => [0, 7, 8].includes(i)).join(' ')))}; `
      + `off loopback ${JSON.stringify(off)}; Chromium's sockets (not asserted, also in chrome-sockets.txt):\n${sockets}`);
    expect(off).toEqual([]);
  });
  } finally {
    rmSync(profile, { recursive: true, force: true }); // throwaway; scanned for secrets in step 10
  }

  // delays, measured and reported only
  const lcFirst = s.states.find(([, id, st]) => id === lcId && st === 'speaking')?.[0];
  const fdLast = s.states.filter(([t, id, st]) => id === fdId && st === 'speaking' && t < lcFirst).at(-1)?.[0];
  const fdEnd = s.states.find(([t, id, st]) => id === fdId && t > fdLast && st !== 'speaking')?.[0]
    ?? s.seen.find(([t, a]) => t > fdLast && !a.includes(fdId))?.[0];
  const reply = turns.filter((t) => t.replyMs != null).map((t) => t.replyMs);
  const delays = { replyMs: turns.map((t) => [t.label, t.replyMs]), medianReplyMs: median(reply), worstReplyMs: Math.max(...reply),
    handoffGapMs: lcFirst && fdEnd ? lcFirst - fdEnd : null, baselines: { replyMs: 3100, handoffGapMs: 5400 } };
  const transcript = s.lines.map(([t, who, x]) => `${new Date(t).toISOString().slice(11, 23)} ${who}: ${x}`).join('\n');
  writeFileSync(`${OUT}/last-call.json`, JSON.stringify({ call_id: call.call_id, delays, turns, lines: s.lines, states: s.states, seen: s.seen }, null, 1));
  console.log(`DELAYS ${JSON.stringify(delays)}\nTRANSCRIPT\n${transcript}`);
  await testInfo.attach('delays', { body: JSON.stringify(delays, null, 1), contentType: 'application/json' });
  await testInfo.attach('transcript', { body: transcript, contentType: 'text/plain' });
});
