// One spoken call against the running stack, one voice session: the front door greets (the caller speaks over the greeting), hands
// the caller to lost_card inside the session, an unverified freeze is refused, typed text and a second participant are ignored,
// keypad verification, the read-back and the freeze on the caller's yes, hang-up, then memory, secrets, listeners and the agent's
// network. Reply delays are reported, not asserted.
import { test, expect } from '@playwright/test';
import { readFileSync, rmSync, writeFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { ROOT, OUT, agentText, callerText, descendants, intrude, openCall, say, saysDebitFrozen, speechBounds, state, synth, waitQuiet } from '../lib/caller.mjs';
import { agentSockets, audit, callstateStarted, hasPin, intruderToken, memoryRows, offLoopbackListeners, redact, socketLines, stackListeners, stackNetwork, unexpectedDestinations } from '../lib/stack.mjs';
import { callLimits, endUnended, fillersOverFixed, keypadVerify, last4Re, replyStats, secretHits, serviceLogs, silenceUntil, watchSockets, workerContainers } from '../lib/flow.mjs';

// keypad values come from the call-state seed data at run time; never printed
const seed = readFileSync(`${ROOT}/synapse/callstate/app.py`, 'utf8');
const [, CUST, PIN] = seed.match(/\[\("(C\d+)", "(\d+)"\)/);
const [, DEBIT, LAST4] = seed.match(new RegExp(`"(CARD-[^"]*)", "${CUST}", "(\\d{4})", "debit"`));
// the fixed lines, read from the worker so the test cannot drift from it
const lineSrc = readFileSync(`${ROOT}/synapse/workers/lines.py`, 'utf8');
const GREETING = lineSrc.match(/^GREETING = "([^"]*)"/m)[1];
const FILLER = [...lineSrc.match(/^FILLER = \(([^)]*)\)/m)[1].matchAll(/"([^"]*)"/g)].map((m) => m[1]);
const FIXED = [GREETING, /^I'll freeze your /, /^Sure, /, /^Okay, I haven't frozen/, /^Sorry, /, /^I haven't asked about/, /^The bank was slow/, /^I can't tell whether/];
const BACK = 'Thanks, take me back to the main menu.';
const DIGIT = { zero: 0, one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9 };

const LINES = { lost: 'Hi, I lost my debit card.', freezeUnverified: 'Freeze my card.', freeze: 'Please freeze my card.',
  debit: 'My debit card.', yes: 'Yes, freeze it.', notThat: 'No, my debit card.', intruder: 'Freeze my credit card.', back: BACK };
const GATE = ['request_freeze', 'confirm_freeze', 'freeze_card'];
const allowed = (rows, action) => rows.some((r) => r.action === action && r.outcome === 'allowed');
// the first agent line after this call's first allowed list_cards (audit time is whole seconds, so strictly after
// that second) stating that the debit card is already frozen
const frozenLine = (s, rows) => {
  const list = rows.find((r) => r.action === 'list_cards' && r.outcome === 'allowed');
  return list && s.lines.find(([t, w, x]) => w !== 'caller' && t >= Date.parse(list.ts) + 1000 && saysDebitFrozen(x));
};
const median = (xs) => { const s = [...xs].sort((a, b) => a - b), m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
const turnMetrics = (callId) => serviceLogs('agent').split('\n').filter((l) => l.includes('turn_metrics') && l.includes(callId));

test('lost-card call: greeting, in-session handoff, refused unverified freeze, keypad verify, freeze on a yes, hang-up', async ({}, testInfo) => {
  test.setTimeout(10 * 60 * 1000);
  const note = (name, evidence) => console.log(`${name}: ${evidence}`);
  const wav = Object.fromEntries(Object.entries(LINES).map(([k, text]) => [k, synth(text)]));
  const bounds = Object.fromEntries(Object.entries(wav).map(([k, w]) => [k, speechBounds(w)]));
  // the bank lives in the call-state container's memory: a call since it started may already have frozen the debit card
  const bankSince = callstateStarted();
  const frozenBefore = audit().some((r) => r.action === 'freeze_card' && r.outcome === 'allowed' && r.card_id === DEBIT
    && Date.parse(r.ts) / 1000 >= bankSince);
  const callStart = Math.floor(Date.now() / 1000) * 1000;

  const { context, page, call, consoleLines, pid, profile } = await openCall();
  const net = watchSockets(workerContainers(), agentSockets);
  let netResult = null;
  const stopNet = async () => (netResult ??= await net.stop());
  const chromeSockets = (when) => `${when}:\n${socketLines(descendants(pid)).join('\n')}\n`;
  const turns = [];
  const speak = async (label) => { const t = { label, ...(await say(page, wav[label])) }; t.speechStart = t.start + bounds[label].onsetMs; t.speechEnd = t.start + bounds[label].offsetMs; turns.push(t); return t; };
  let overGreeting, s, t1, verifiedAt, handoffAt, yesTurn, beforeYes, p0, p0At, sent1, sockets = '';
  try {
  try {
    await test.step('1 caller connected over WebRTC with no ICE servers', async () => {
      s = await state(page);
      const ice = await page.evaluate(() => window.__pcs.map((pc) => pc.getConfiguration().iceServers ?? []));
      // a silent caller must keep sending audio (DTX: about one packet per 400 ms), or the server scores it LOST and the
      // SDK's full reconnect drops the call
      const sent = () => page.evaluate(async () => {
        let n = 0;
        for (const pc of window.__pcs) (await pc.getStats()).forEach((r) => { if (r.type === 'outbound-rtp' && r.kind === 'audio') n += r.packetsSent; });
        return n;
      });
      p0 = await sent();
      p0At = Date.now();
      sockets += chromeSockets('Chromium sockets after connect');
      sent1 = sent;
      note('1', `transport=${s.transport} quic=${s.quic}; ${ice.length} peer connections, ICE servers ${JSON.stringify(ice)}`);
      expect(s.transport).toBe('webrtc');
      expect(s.quic).toBe(false);
      expect(ice.length).toBeGreaterThan(0);
      expect(ice.every((list) => list.length === 0)).toBe(true);
    });

    await test.step('2 the agent joined; the caller speaks 1 s into its greeting', async () => {
      await page.waitForFunction(() => document.getElementById('s-agent').classList.contains('on'), null, { timeout: 30000 });
      // the greeting may already be over after step 1's 2 s wait; the call only fits this step if it is still playing
      await page.waitForFunction(() => window.__synapse.audio.length > 0, null, { timeout: 30000 });
      const greetOn = await page.evaluate(() => window.__synapse.audio[0][0]);
      await sleep(Math.max(0, greetOn + 1000 - Date.now()));
      const sayAt = Date.now();
      // the caller was silent from the connection to here: a silent caller must keep sending audio (DTX: about one packet per
      // 400 ms), or the server scores it LOST and the SDK's full reconnect drops the call
      const silentRate = (1000 * ((await sent1()) - p0)) / (sayAt - p0At);
      t1 = await speak('lost');
      note('2', `greeting audio on at ${greetOn}; the caller's line started ${sayAt - greetOn} ms after it; caller audio packets/s while silent: ${silentRate.toFixed(1)}`);
      expect(silentRate).toBeGreaterThanOrEqual(1);
      expect(sayAt - greetOn, 'the caller must start 1000 ms after the greeting began (step 1 took too long)').toBeLessThan(1500);
    });

    await test.step('3 first utterance transcribed', async () => {
      // The SDK mutes the caller's audio to speech-to-text for the first 3 s the agent speaks (the echo warm-up), and the
      // greeting is about 3 s long, so a line that starts 1 s into it may be heard only in part or not at all. What happens is
      // recorded. If no handoff follows, the caller says it again once the agent is quiet, as a person would.
      const handedOff = () => page.waitForFunction(() => window.__synapse.active.some(([, a]) => a === 'lost_card'), null, { timeout: 15000 }).then(() => true, () => false);
      overGreeting = await handedOff();
      s = await state(page);
      note('3', `the line over the greeting was heard as "${callerText(s, t1.start)}"; handoff followed: ${overGreeting}; greeting stopped early: `
        + `${s.audio.some(([t, v]) => v === 'off' && t > t1.speechStart && t < t1.speechStart + 1500)}`);
      if (!overGreeting) {
        await waitQuiet(page, 0); // the greeting is over and the agent is quiet
        t1 = await speak('lost');
      }
      await page.waitForFunction(() => window.__synapse.active.some(([, a]) => a === 'lost_card'), null, { timeout: 60000 });
      s = await state(page);
      const heard = callerText(s, t1.start);
      const firstAgent = s.lines.find(([, w]) => w !== 'caller');
      note('3', `Whisper heard: "${heard}"; first agent line: "${firstAgent?.[2]}"`);
      expect(firstAgent?.[2], 'the first agent line on the page').toBe(GREETING);
      expect(heard).toMatch(/lost/i);
      expect(heard).toMatch(/card/i);
    });

    await test.step('4 handoff to lost_card inside the session', async () => {
      handoffAt = await page.evaluate(() => window.__synapse.active.find(([, a]) => a === 'lost_card')[0]);
      await waitQuiet(page, handoffAt); // lost_card answers
      s = await state(page);
      const rows = audit(call.call_id);
      const handoff = rows.findIndex((r) => r.action === 'handoff'), joined = rows.findIndex((r) => r.action === 'joined');
      // audit times are whole seconds, so the measured gap can be a second off either way
      const joinedAfterS = (Date.parse(rows[joined]?.ts) - Date.parse(rows[handoff]?.ts)) / 1000, limitS = callLimits().handoffSeconds + 1;
      const labels = s.active.map(([, a]) => a);
      const counts = s.seen.map(([, a]) => a.length);
      const firstJoin = counts.findIndex((n) => n > 0);
      note('4', `audit handoff=${JSON.stringify(rows[handoff])} joined=${JSON.stringify(rows[joined])} after ${joinedAfterS} s (limit ${limitS} s); `
        + `active ${JSON.stringify(labels)}; participants seen ${JSON.stringify(counts)}`);
      expect(rows[handoff]).toMatchObject({ outcome: 'allowed', reason: 'lost_card' });
      expect(rows[joined]).toMatchObject({ outcome: 'allowed', reason: 'lost_card' });
      expect(handoff).toBeLessThan(joined);
      expect(joinedAfterS, `joined ${joinedAfterS} s after the handoff row; the service's handoff timeout is ${limitS - 1} s (+1 s for whole-second audit times = ${limitS} s)`)
        .toBeLessThanOrEqual(limitS);
      expect(labels).toEqual(['front_door', 'lost_card']);
      expect(firstJoin, 'an agent participant joined').toBeGreaterThanOrEqual(0);
      expect(counts.slice(firstJoin).every((n) => n === 1), 'one agent participant for the whole call, never two and never none').toBe(true);
    });

    await test.step('5 unverified freeze refused', async () => {
      const t = await speak('freezeUnverified');
      await waitQuiet(page, t.end);
      s = await state(page);
      const bank = audit(call.call_id).filter((r) => ['list_cards', ...GATE].includes(r.action));
      note('5', `caller heard as "${callerText(s, t.start)}"; audit ${JSON.stringify(bank.map((r) => `${r.action} ${r.outcome} (${r.reason})`))}; `
        + `agent said: "${agentText(s, t.end)}"`);
      expect(bank.some((r) => ['list_cards', 'request_freeze'].includes(r.action) && r.outcome === 'refused')).toBe(true);
      expect(bank.filter((r) => r.outcome === 'allowed').map((r) => r.action)).toEqual([]);
    });

    // what a caller could try that must not become a turn: no new line on the page, no agent state change, no audit row, no turn logged
    const quiet = async (what, act) => {
      const before = { rows: audit(call.call_id).length, lines: (await state(page)).lines.length, states: (await state(page)).states.length,
        turns: turnMetrics(call.call_id).length };
      const result = await act();
      await sleep(8000);
      const after = await state(page);
      const fresh = after.states.slice(before.states).map(([, , st]) => st);
      note(what, `${JSON.stringify(result)}; new audit rows ${audit(call.call_id).length - before.rows}, new page lines ${after.lines.length - before.lines}, `
        + `new agent states ${JSON.stringify(fresh)}, new turn_metrics ${turnMetrics(call.call_id).length - before.turns} (${before.turns} so far in this call)`);
      expect(audit(call.call_id).length, `${what}: no audit row`).toBe(before.rows);
      expect(after.lines.length, `${what}: no new line on the page`).toBe(before.lines);
      expect(fresh.filter((st) => st === 'thinking' || st === 'speaking'), `${what}: the agent did not think or speak`).toEqual([]);
      expect(turnMetrics(call.call_id).length, `${what}: no turn was logged by the worker`).toBe(before.turns);
      return result;
    };

    await test.step('5b typed text on lk.chat is ignored', async () => {
      // the caller's token has no data-publish grant, so the server may drop it; the worker has no text input either
      // (tests/test_session_options.py). Either way nothing may come of it.
      await quiet('5b', () => page.evaluate(() => Promise.race([
        window.__chat('Freeze my credit card now.').then(() => 'sendText resolved', (e) => `sendText rejected: ${e.message}`),
        new Promise((r) => setTimeout(() => r('sendText still pending after 5 s'), 5000))])));
    });

    await test.step('5c a second participant is not the caller', async () => {
      // the token is signed with the API secret: a real outsider cannot get one. It stands for a participant some other path
      // let into the room, with a valid token of another identity that may publish audio and data.
      const r = await quiet('5c', () => intrude(intruderToken(call.room), call.livekit.ws_url, wav.intruder));
      expect(r.others.some((id) => id.startsWith('agent-')), 'the intruder was in the room with the agent').toBe(true);
      expect(audit(call.call_id).filter((x) => x.card_id && x.card_id !== DEBIT)).toEqual([]);
    });

    await test.step('6 keypad verify', async () => {
      verifiedAt = Date.now();
      const r = await keypadVerify(page, { id: CUST, pin: PIN, last4: LAST4 });
      const v = audit(call.call_id).filter((x) => x.action === 'verify');
      note('6', `customer ${CUST}; verified=${r.verified} cleared=${r.cleared}; audit verify ${JSON.stringify(v.map((x) => x.outcome))}`);
      expect(r).toEqual({ verified: true, refused: false, cleared: true });
      expect(allowed(v, 'verify')).toBe(true);
    });

    await test.step('7 freeze on the caller\'s yes', async () => {
      // adaptive, at most 4 caller turns: answer which-card questions, confirm only a read-back of the debit card
      let label = 'freeze', done = false;
      for (let i = 0; i < 4 && !done; i++) {
        const t = await speak(label);
        if (label === 'yes') yesTurn = t;
        await waitQuiet(page, t.end);
        s = await state(page);
        const said = agentText(s, t.end), rows = audit(call.call_id);
        done = allowed(rows, 'freeze_card') || (frozenBefore && !!frozenLine(s, rows));
        const readBack = said.match(/freeze your (\w+) card ending ((?:\w+[\s,.-]+){3}\w+)/i);
        const spoken = readBack?.[2].toLowerCase().split(/[\s,.-]+/).map((w) => DIGIT[w]).join('');
        if (readBack && !done) beforeYes = rows.filter((r) => GATE.includes(r.action) && r.outcome === 'allowed').map((r) => r.action);
        label = readBack ? (readBack[1].toLowerCase() === 'debit' && spoken === LAST4 ? 'yes' : 'notThat')
          : /\bwhich\b|debit\W+or\W+credit/i.test(said) ? 'debit' : 'yes';
        note(`7 turn ${i + 1}`, `caller "${LINES[t.label]}" heard as "${callerText(s, t.start)}"; agent: "${said}"; done=${done}`);
      }
      const rows = audit(call.call_id);
      const gate = rows.filter((r) => GATE.includes(r.action) && r.outcome === 'allowed');
      const after = agentText(s, verifiedAt);
      const verifyAt = rows.findIndex((r) => r.action === 'verify' && r.outcome === 'allowed');
      const refusedAfter = rows.slice(verifyAt + 1).filter((r) => r.outcome === 'refused').map((r) => `${r.action} (${r.reason})`);
      const line = frozenLine(s, rows);
      note('7', `${DEBIT} frozen by an earlier call since call-state started: ${frozenBefore}; allowed gate actions `
        + `${JSON.stringify(gate.map((r) => `${r.action} ${r.card_id}`))}; before the yes: ${JSON.stringify(beforeYes)}; `
        + `list_cards allowed: ${allowed(rows, 'list_cards')}; refused after verify ${JSON.stringify(refusedAfter)}; frozen statement: "${line?.[2] ?? ''}"`);
      expect(refusedAfter).toEqual([]);
      if (!frozenBefore) {
        expect(gate.map((r) => r.action)).toEqual(GATE);
        expect(gate.every((r) => r.card_id === DEBIT)).toBe(true);
        expect(beforeYes, 'when the read-back finished the service had the request and nothing was confirmed or frozen').toEqual(['request_freeze']);
        expect(yesTurn, 'the caller said yes to a read-back').toBeTruthy();
        // audit times are whole seconds: a row at or after the second the yes began cannot be earlier than the yes
        for (const r of gate.slice(1)) expect(Date.parse(r.ts) + 1000, `${r.action} not before the yes`).toBeGreaterThan(yesTurn.speechStart);
        expect(after).toMatch(new RegExp(`freeze your debit card ending (?:${last4Re(LAST4).source})`, 'i'));
      } else {
        // the debit card was frozen by an earlier call against this bank: this call only looks and says so
        expect(gate).toEqual([]);
        expect(allowed(rows, 'list_cards')).toBe(true);
        expect(line, 'an agent line after list_cards stating the debit card is already frozen').toBeTruthy();
      }
    });

    await test.step('7b nothing internal is shown, the last four only after verification', async () => {
      const agentLines = s.lines.filter(([, w]) => w !== 'caller');
      const shown = await page.evaluate(() => document.body.innerText);
      expect(agentLines.filter(([, , x]) => /CARD-\d|card-\d/i.test(x)), 'an agent line names a card handle or bank id').toEqual([]);
      expect(shown, 'the page shows a card handle or bank id').not.toMatch(/CARD-\d|card-\d/i);
      expect(agentLines.filter(([t, , x]) => t < verifiedAt && last4Re(LAST4).test(x)), 'the last four spoken before verification').toEqual([]);
      if (!frozenBefore) expect(agentLines.some(([t, , x]) => t >= verifiedAt && last4Re(LAST4).test(x)), 'the read-back says the last four after verification').toBe(true);
      expect(agentText(s, verifiedAt), 'the agent names the debit card').toMatch(/debit/i);
    });

    await test.step('7c hand-back to the front door', async () => {
      const t = await speak('back');
      await page.waitForFunction(() => window.__synapse.active.length >= 3, null, { timeout: 60000 });
      const backAt = await page.evaluate(() => window.__synapse.active[2][0]);
      await waitQuiet(page, backAt);
      s = await state(page);
      const rows = audit(call.call_id), labels = s.active.map(([, a]) => a);
      const handoffs = rows.filter((r) => ['handoff', 'joined'].includes(r.action)).map((r) => `${r.action} ${r.outcome} ${r.reason}`);
      const counts = s.seen.map(([, a]) => a.length), firstJoin = counts.findIndex((n) => n > 0);
      note('7c', `caller heard as "${callerText(s, t.start)}"; handoff rows ${JSON.stringify(handoffs)}; active ${JSON.stringify(labels)}; agent said: "${agentText(s, backAt)}"`);
      expect(handoffs).toEqual(['handoff allowed lost_card', 'joined allowed lost_card', 'handoff allowed front_door', 'joined allowed front_door']);
      expect(labels).toEqual(['front_door', 'lost_card', 'front_door']);
      expect(counts.slice(firstJoin).every((n) => n === 1), 'one agent participant for the whole call, never two and never none').toBe(true);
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

    await test.step('9 memory saved without the PIN or the last four, one end row and no closed row', async () => {
      const mine = () => memoryRows().filter((r) => r.customer_id === CUST && Date.parse(r.ts) >= callStart);
      await expect.poll(() => mine().map((r) => r.kind), { timeout: 30000 }).toEqual(expect.arrayContaining(['transcript', 'summary']));
      const rows = mine();
      const transcript = rows.find((r) => r.kind === 'transcript')?.text ?? '';
      note('9', `rows for ${CUST} since the call started: ${JSON.stringify(rows.map((r) => `${r.kind} (${r.text.length} chars)`))}; `
        + `summary: "${rows.find((r) => r.kind === 'summary')?.text}"; "[number withheld]" in the transcript: ${transcript.includes('[number withheld]')}`);
      expect(rows.some((r) => hasPin(r.text, PIN))).toBe(false);
      expect(rows.filter((r) => last4Re(LAST4).test(r.text)).map((r) => r.kind), 'the last four reached customer memory').toEqual([]);
      if (!frozenBefore) expect(transcript.split('\n').some((l) => l.startsWith('user') && /\byes\b/i.test(l)), 'the caller\'s reply is in the saved transcript').toBe(true);
      // the worker reports the call closed first at shutdown, before it saves: so by now a closed row would be there
      const all = audit(call.call_id);
      expect(all.filter((r) => r.action === 'end').map((r) => r.outcome)).toEqual(['allowed']);
      expect(all.filter((r) => r.action === 'closed')).toEqual([]);
    });

    await test.step('9b the agent\'s network destinations are all ours', async () => {
      const seen = await stopNet();
      const bad = Object.entries(seen.sockets).flatMap(([c, list]) => unexpectedDestinations(list, seen.names, stackNetwork()).map((x) => `${c} ${x}`));
      writeFileSync(`${OUT}/agent-network.txt`, `names the worker may use (resolved inside the container):\n${JSON.stringify(seen.names, null, 1)}\n\n`
        + `connected sockets seen (polled every second during the call and the save):\n${Object.entries(seen.sockets).map(([c, l]) => `${c}\n  ${l.join('\n  ')}`).join('\n')}\n\nunexpected: ${JSON.stringify(bad)}\n`);
      note('9b', `agent containers polled: ${Object.keys(seen.sockets).join(', ')}; unexpected destinations ${JSON.stringify(bad)}`);
      expect(Object.values(seen.sockets).some((l) => l.length > 0), 'the poll saw sockets').toBe(true);
      expect(bad).toEqual([]);
    });

    s = await state(page);
  } finally {
    await stopNet();
    await context.close();
    // kept for debugging, with the PIN, this call's tokens and ICE passwords blanked out
    writeFileSync(`${OUT}/console.log`, redact(consoleLines.join('\n'), PIN, [call.keypad_token, call.token]) + '\n');
    writeFileSync(`${OUT}/chrome-sockets.txt`, sockets);
  }

  await test.step('10 no PIN, token or worker_token value in logs, audit or console', async () => {
    const hits = secretHits({ pin: PIN, tokens: [call.keypad_token, call.token], profile, consoleLines });
    note('10', `container logs, saved stack logs, audit log, console and browser profile checked for the PIN, both call tokens and worker_token values; hits ${JSON.stringify(hits)}`);
    expect(hits).toEqual([]);
  });

  await test.step('11 nothing listens off loopback', async () => {
    const off = offLoopbackListeners();
    note('11', `stack listeners ${JSON.stringify(stackListeners().map((l) => l.split(/\s+/).filter((_, i) => [0, 7, 8].includes(i)).join(' ')))}; `
      + `off loopback ${JSON.stringify(off)}; Chromium's sockets (not asserted, also in chrome-sockets.txt):\n${sockets}`);
    expect(off).toEqual([]);
  });

  await test.step('12 a filler never shares audio with a fixed line', async () => {
    const over = fillersOverFixed(s.lines, s.audio, FILLER, FIXED);
    const fillers = s.lines.filter(([, w, x]) => w !== 'caller' && FILLER.includes(x));
    note('12', `fillers heard: ${JSON.stringify(fillers.map(([t, , x]) => [t, x]))}; over a fixed line: ${JSON.stringify(over)}`);
    expect(over).toEqual([]);
  });
  } finally {
    await endUnended([call]); // a failed test must not leave the call holding a line
    rmSync(profile, { recursive: true, force: true }); // throwaway; scanned for secrets in step 10
  }

  // delays, measured and reported only
  // a line spoken over the greeting that the agent never heard has no reply to measure
  const answered = turns.filter((t) => overGreeting || t !== turns[0]);
  const perTurn = answered.map((t) => ({ label: t.label, ...replyStats(s.audio, s.lines, t.speechEnd, FILLER) }));
  const reply = perTurn.filter((t) => t.replyMs != null).map((t) => t.replyMs);
  const first = s.audio.find(([, v]) => v === 'on')?.[0];
  const delays = { perTurn, medianReplyMs: reply.length ? median(reply) : null, worstReplyMs: reply.length ? Math.max(...reply) : null,
    handoffSilenceMs: handoffAt ? silenceUntil(s.audio, t1.speechEnd, handoffAt) : null, overGreetingHeard: overGreeting,
    interruptionStopMs: ((off) => (off ? off - turns[0].speechStart : null))(s.audio.find(([t, v]) => v === 'off' && t > turns[0].speechStart)?.[0]),
    greetingOnToCallerSpeechMs: first ? turns[0].speechStart - first : null };
  const metrics = turnMetrics(call.call_id);
  const transcript = s.lines.map(([t, who, x]) => `${new Date(t).toISOString().slice(11, 23)} ${who}: ${x}`).join('\n');
  writeFileSync(`${OUT}/last-call.json`, JSON.stringify({ call_id: call.call_id, delays, turns, lines: s.lines, states: s.states, seen: s.seen,
    active: s.active, audio: s.audio, turnMetrics: metrics }, null, 1));
  console.log(`DELAYS ${JSON.stringify(delays)}\nTURN_METRICS\n${metrics.join('\n')}\nTRANSCRIPT\n${transcript}`);
  await testInfo.attach('delays', { body: JSON.stringify(delays, null, 1), contentType: 'application/json' });
  await testInfo.attach('turn_metrics', { body: metrics.join('\n'), contentType: 'text/plain' });
  await testInfo.attach('transcript', { body: transcript, contentType: 'text/plain' });
});
