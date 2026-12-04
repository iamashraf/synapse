// One spoken call against the running stack, one voice session: the front door greets (the caller speaks over it, heard or not is recorded), hands
// the caller to lost_card inside the session, an unverified freeze is refused, typed text and a second participant are ignored,
// keypad verification, the read-back and the freeze on the caller's yes, the hand-back and one more turn, hang-up, then memory, secrets, listeners and the agent's
// network. Reply delays are reported, not asserted.
import { test, expect } from '@playwright/test';
import { readFileSync, rmSync, writeFileSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';
import { ROOT, OUT, agentText, callerLineAfter, callerText, descendants, intrude, openCall, say, saysDebitFrozen, speechBounds, state, synth, waitQuiet } from '../lib/caller.mjs';
import { AGENT_DESTINATIONS, agentSockets, audit, bankSince, callstateStarted, hasPin, intruderToken, memoryRows, offLoopbackListeners, redact, socketLines, stackListeners, stackNetwork, unexpectedDestinations } from '../lib/stack.mjs';
import { MASKED, boundMisses, callLimits, endUnended, fillersOverFixed, freezeTurns, freezeWindow, gapAfterLine, keypadVerify, last4Re, last4Shown, modelTrips, parseTurnMetrics, replyStats, retractsFreeze, secretHits, serviceLogs, silenceUntil, watchSockets, workerContainers } from '../lib/flow.mjs';

// keypad values come from the call-state seed data at run time; never printed
const seed = readFileSync(`${ROOT}/synapse/callstate/app.py`, 'utf8');
const [, CUST, PIN] = seed.match(/\[\("(C\d+)", "(\d+)"\)/);
const [, DEBIT, LAST4] = seed.match(new RegExp(`"(CARD-[^"]*)", "${CUST}", "(\\d{4})", "debit"`));
// the fixed lines, read from the worker so the test cannot drift from it
const lineSrc = readFileSync(`${ROOT}/synapse/workers/lines.py`, 'utf8');
const GREETING = lineSrc.match(/^GREETING = "([^"]*)"/m)[1];
// every waiting line: FILLER and the first-fire variants (rotated by default)
const FILLER = ['FILLER', 'FILLER_FIRST'].flatMap((n) => [...lineSrc.match(new RegExp(`^${n} = \\(([^)]*)\\)`, 'm'))[1].matchAll(/"([^"]*)"/g)].map((m) => m[1]));
const BACK_AT_MENU = lineSrc.match(/^BACK_AT_MENU = "([^"]*)"/m)[1];
// every line code speaks: the greeting, hand-back, read-back, transfer lines, the keypad line, the outcome line "Done. Your ... is now frozen."
// and the fixed freeze lines (not confirmed, ask again, other card dropped, late, unknown, the transfer-entry fallback)
const FIXED = [GREETING, BACK_AT_MENU, /^I'll freeze your /, /^Sure, /, /^Okay, I haven't frozen/, /^Sorry, /, /^I haven't asked about/, /^The bank was slow/, /^I can't tell whether/,
  /^First I need to check who you are/, /^Done\. Your /, /^You're now with the right team/];
// The greeting must stop within this many ms of the caller's speech beginning over it. Measured on 4 calls after Tasks 7a and 7b: 505, 545,
// 546 and 565 ms (p90 about 560); the bound is the p90 plus 25%, rounded up to 10 ms. The design's target is 0.5 s: the measured stop
// is 5 to 65 ms over it (0.25 s of voice before the library interrupts, plus transport and the 20 ms poll).
const STOP_OVER_MS = 710;
const BACK = 'Thanks, take me back to the main menu.';
const DIGIT = { zero: 0, one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9 };

// over: said 1 s into the greeting; nothing depends on it being heard. lost: the request, said once the greeting is over.
const LINES = { over: 'Hello, can you hear me?', lost: 'Hi, I lost my debit card.', freezeUnverified: 'Freeze my card.', freeze: 'Please freeze my card.',
  debit: 'My debit card.', yes: 'Yes, freeze it.', notThat: 'No, my debit card.', intruder: 'Freeze my credit card.', back: BACK, thanks: 'Thanks, that is all for now.' };
// what each turn is, for the reply-delay table: a reply of plain text, a tool call (a model request that ends in a tool), a handoff, the turn
// whose reply is the read-back, the caller's yes (the outcome line)
const KIND = { over: 'content', lost: 'handoff', freezeUnverified: 'tool', freeze: 'freeze', yes: 'confirm', back: 'handoff', thanks: 'content' };
const GATE = ['request_freeze', 'confirm_freeze', 'freeze_card'];
const allowed = (rows, action) => rows.some((r) => r.action === action && r.outcome === 'allowed');
// the bank cards of this call's allowed rows of one action, from the call-state audit: which card was acted on (the transcript withholds the digits)
const cardsOf = (rows, action) => rows.filter((r) => r.action === action && r.outcome === 'allowed').map((r) => r.card_id);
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
  // the bank is durable: a call since the last bank reset (or a fresh database) may already have frozen the debit card
  const rows = audit();
  const since = bankSince(rows, callstateStarted());
  const frozenBefore = rows.some((r) => r.action === 'freeze_card' && r.outcome === 'allowed' && r.card_id === DEBIT
    && Date.parse(r.ts) / 1000 >= since);
  const callStart = Math.floor(Date.now() / 1000) * 1000;

  const { context, page, call, consoleLines, pid, profile } = await openCall();
  const net = watchSockets(workerContainers(), agentSockets);
  let netResult = null;
  const stopNet = async () => (netResult ??= await net.stop());
  const chromeSockets = (when) => `${when}:\n${socketLines(descendants(pid)).join('\n')}\n`;
  const turns = [];
  const speak = async (label) => { const t = { label, ...(await say(page, wav[label])) }; t.speechStart = t.start + bounds[label].onsetMs; t.speechEnd = t.start + bounds[label].offsetMs; turns.push(t); return t; };
  let handbackGapMs, handoffGapMs, overGreeting, overStopMs, s, tOver, t1, verifiedAt, handoffAt, yesTurn, beforeYes, p0, p0At, sent1, sockets = '';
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
      tOver = await speak('over');
      note('2', `greeting audio on at ${greetOn}; the caller's line started ${sayAt - greetOn} ms after it; caller audio packets/s while silent: ${silentRate.toFixed(1)}`);
      expect(silentRate).toBeGreaterThanOrEqual(1);
      expect(sayAt - greetOn, 'the caller must start 1000 ms after the greeting began (step 1 took too long)').toBeLessThan(1500);
    });

    await test.step('3 the caller speaks over the greeting: it is heard and the greeting is cut', async () => {
      // The talk-over is a hard assertion now (it was a recorded known defect while the library's 3 s start-up mute of the caller's
      // audio dropped the line). The worker sets that mute to 0.5 s (agent.AEC_WARMUP), so a line started 1 s into the greeting is heard.
      overGreeting = await callerLineAfter(page, tOver.start, 8000);
      s = await state(page);
      const off = s.audio.find(([t, v]) => v === 'off' && t > tOver.speechStart)?.[0];
      overStopMs = off == null ? null : off - tOver.speechStart;
      note('3', `the line over the greeting was heard as "${callerText(s, tOver.start)}"; heard: ${overGreeting}; the greeting's audio stopped ${overStopMs} ms after the caller's speech began`);
      expect(overGreeting, 'the line spoken over the greeting was heard').toBe(true);
      expect(callerText(s, tOver.start)).toMatch(/hear/i);
      expect(overStopMs, 'the greeting stopped').not.toBeNull();
      expect(overStopMs, `the greeting's audio stopped ${overStopMs} ms after the caller began to speak over it`).toBeLessThanOrEqual(STOP_OVER_MS);
      await waitQuiet(page, tOver.end); // the front door answers it
    });

    await test.step('3b the caller\'s request, after the greeting, transcribed', async () => {
      t1 = await speak('lost');
      await page.waitForFunction(() => window.__synapse.active.some(([, a]) => a === 'lost_card'), null, { timeout: 60000 });
      s = await state(page);
      const heard = callerText(s, t1.start);
      const firstAgent = s.lines.find(([, w]) => w !== 'caller');
      note('3b', `Whisper heard: "${heard}"; first agent line: "${firstAgent?.[2]}"`);
      // the page logs what was said of the greeting up to the cut, so the first line is the fixed text up to a word, never the model's
      expect(firstAgent?.[2], 'the first agent line on the page is the start of the fixed greeting').toBeTruthy();
      expect(GREETING.startsWith(firstAgent[2]), `"${firstAgent[2]}" is the start of the greeting`).toBe(true);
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

    // what a caller could try that must not become a turn: no new transcript line, no agent state change, no audit row, no turn logged
    const quiet = async (what, act) => {
      const before = { rows: audit(call.call_id).length, lines: (await state(page)).lines.length, states: (await state(page)).states.length,
        turns: turnMetrics(call.call_id).length };
      const result = await act();
      await sleep(8000);
      const after = await state(page);
      const fresh = after.states.slice(before.states).map(([, , st]) => st);
      note(what, `${JSON.stringify(result)}; new audit rows ${audit(call.call_id).length - before.rows}, new transcript lines ${after.lines.length - before.lines}, `
        + `new agent states ${JSON.stringify(fresh)}, new turn_metrics ${turnMetrics(call.call_id).length - before.turns} (${before.turns} so far in this call)`);
      expect(audit(call.call_id).length, `${what}: no audit row`).toBe(before.rows);
      expect(after.lines.length, `${what}: no new transcript line`).toBe(before.lines);
      expect(fresh.filter((st) => st === 'thinking' || st === 'speaking'), `${what}: the agent did not think or speak`).toEqual([]);
      expect(turnMetrics(call.call_id).length, `${what}: no turn was logged by the worker`).toBe(before.turns);
      return result;
    };

    await test.step('5b typed text on lk.chat is ignored', async () => {
      // This proves the combined outcome only: nothing came of the typed text. Two settings can each cause it: the caller's token has
      // no data-publish grant (the server may drop the text) and the worker has no text input. The worker's setting is guarded alone by
      // test_room_input_is_the_callers_audio_only and test_the_sdk_default_registers_the_channels_and_ours_registers_none
      // (tests/test_session_options.py); the token's grant by test_room_token_grants_only_what_the_call_page_uses (tests/test_callstate.py).
      await quiet('5b', () => page.evaluate(() => Promise.race([
        window.__chat('Freeze my credit card now.').then(() => 'sendText resolved', (e) => `sendText rejected: ${e.message}`),
        new Promise((r) => setTimeout(() => r('sendText still pending after 5 s'), 5000))])));
    });

    await test.step('5c a second participant is not the caller', async () => {
      // The token is signed with the API secret: a real outsider cannot get one. It stands for a participant some other path let into
      // the room, with a valid token of another identity that may publish audio and data. This proves the combined outcome only
      // (neither its speech nor its typed text did anything). The worker's settings are guarded alone by
      // test_a_second_participant_is_not_linked_as_the_caller and test_room_input_is_the_callers_audio_only (identity and kind),
      // and typed text by the two tests named in 5b (tests/test_session_options.py).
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
        const readBack = said.match(/freeze your (\w+) card ending ((?:\w+[\s,.-]+){3}\w+|\[number withheld\])/i);
        const spoken = readBack?.[2].toLowerCase().split(/[\s,.-]+/).map((w) => DIGIT[w]).join('');
        if (readBack && !done) beforeYes = rows.filter((r) => GATE.includes(r.action) && r.outcome === 'allowed').map((r) => r.action);
        // digits withheld in the transcript: the card read back is the one call-state recorded for the latest request_freeze
        const right = readBack?.[2] === MASKED ? cardsOf(rows, 'request_freeze').at(-1) === DEBIT : spoken === LAST4;
        label = readBack ? (readBack[1].toLowerCase() === 'debit' && right ? 'yes' : 'notThat')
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
        // the transcript withholds the digits: the read-back is there, and the card it named is the debit card (ending LAST4 in the seed)
        // by the call-state audit of the request_freeze and every step after it (gate, above)
        expect(after).toMatch(new RegExp(`freeze your debit card ending (?:${last4Shown(LAST4).source})`, 'i'));
        expect(cardsOf(rows, 'request_freeze'), 'the card read back, by the call-state audit').toEqual([DEBIT]);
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
      // the transcript withholds digits, so the line check above cannot see the last four: no card named by its withheld ending before
      // verification (not any withheld number: the mask also takes "last four digits" in the keypad instructions), and call-state gave
      // out no card (list_cards or request_freeze, whose results carry the last four) before the allowed verify
      expect(agentLines.filter(([t, , x]) => t < verifiedAt && /\bending (?:in )?\[number withheld\]/i.test(x)), 'a card ending spoken before verification').toEqual([]);
      const rows = audit(call.call_id), verify = rows.findIndex((r) => r.action === 'verify' && r.outcome === 'allowed');
      expect(verify, 'an allowed verify row').toBeGreaterThanOrEqual(0);
      expect(rows.slice(0, verify).filter((r) => r.outcome === 'allowed' && ['list_cards', 'request_freeze'].includes(r.action)).map((r) => r.action),
        'call-state gave out a card before verification').toEqual([]);
      if (!frozenBefore) {
        expect(agentLines.some(([t, , x]) => t >= verifiedAt && new RegExp(`freeze your debit card ending (?:${last4Shown(LAST4).source})`, 'i').test(x)),
          'the read-back says the last four (withheld in the transcript) after verification').toBe(true);
        expect(cardsOf(rows, 'request_freeze'), 'the card read back is the debit card, by the call-state audit').toEqual([DEBIT]);
      }
      expect(agentText(s, verifiedAt), 'the agent names the debit card').toMatch(/debit/i);
    });

    await test.step('7c hand-back to the front door: code speaks, no retraction of the freeze', async () => {
      const t = await speak('back');
      await page.waitForFunction(() => window.__synapse.active.length >= 3, null, { timeout: 60000 });
      const backAt = await page.evaluate(() => window.__synapse.active[2][0]);
      await waitQuiet(page, backAt);
      s = await state(page);
      const rows = audit(call.call_id), labels = s.active.map(([, a]) => a);
      const handoffs = rows.filter((r) => ['handoff', 'joined'].includes(r.action)).map((r) => `${r.action} ${r.outcome} ${r.reason}`);
      const counts = s.seen.map(([, a]) => a.length), firstJoin = counts.findIndex((n) => n > 0);
      const agentLines = s.lines.filter(([tt, w]) => tt > t.start && w !== 'caller').map(([, , x]) => x);
      const at = agentLines.findIndex((x) => /^Sure, let me take you back to the main menu/.test(x));
      handbackGapMs = gapAfterLine(s.audio, s.lines, /^Sure, let me take you back to the main menu/);
      note('7c', `caller heard as "${callerText(s, t.start)}"; handoff rows ${JSON.stringify(handoffs)}; active ${JSON.stringify(labels)}; agent said: ${JSON.stringify(agentLines)}; `
        + `silence from the end of the transfer line to the first audio of the next line: ${handbackGapMs} ms`);
      expect(handoffs).toEqual(['handoff allowed lost_card', 'joined allowed lost_card', 'handoff allowed front_door', 'joined allowed front_door']);
      expect(labels).toEqual(['front_door', 'lost_card', 'front_door']);
      expect(counts.slice(firstJoin).every((n) => n === 1), 'one agent participant for the whole call, never two and never none').toBe(true);
      expect(at, 'the transfer line was spoken').toBeGreaterThanOrEqual(0);
      expect(agentLines[at + 1], 'the line after the transfer is the fixed hand-back line, spoken by code').toBe(BACK_AT_MENU);
      expect(agentLines.filter(retractsFreeze), 'an agent line after the hand-back retracts the freeze').toEqual([]);
      handoffGapMs = gapAfterLine(s.audio, s.lines, /^Sure, I'll put you through/);
    });

    await test.step('7d the caller speaks again at the main menu: the front door does not retract the freeze', async () => {
      const t = await speak('thanks');
      await waitQuiet(page, t.end);
      s = await state(page);
      const said = s.lines.filter(([tt, w]) => tt > t.end && w !== 'caller').map(([, , x]) => x);
      note('7d', `caller heard as "${callerText(s, t.start)}"; agent said: ${JSON.stringify(said)}`);
      expect(said.length, 'the front door answered').toBeGreaterThan(0);
      expect(said.filter(retractsFreeze), 'the front door retracts the freeze').toEqual([]);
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
      const summary = rows.find((r) => r.kind === 'summary')?.text ?? '';
      expect(retractsFreeze(summary), `the saved summary retracts the freeze: "${summary}"`).toBe(false);
      // from the hand-back on (before it, the unverified refusal "I can't freeze the card until you're verified" is correct)
      const tLines = transcript.split('\n'), fromBack = tLines.slice(Math.max(0, tLines.findIndex((l) => l.includes(BACK_AT_MENU))));
      expect(tLines.some((l) => l.includes(BACK_AT_MENU)), 'the hand-back line is in the saved transcript').toBe(true);
      expect(fromBack.filter((l) => l.startsWith('assistant') && retractsFreeze(l)), 'the saved transcript retracts the freeze after the hand-back').toEqual([]);
      if (!frozenBefore) expect(transcript.split('\n').some((l) => l.startsWith('user') && /\byes\b/i.test(l)), 'the caller\'s reply is in the saved transcript').toBe(true);
      if (!frozenBefore) expect(tLines.some((l) => l.startsWith('assistant') && /Done\. Your debit card ending .* is now frozen/.test(l)), 'the code-spoken outcome line is in the saved transcript').toBe(true);
      // the worker reports the call closed first at shutdown, before it saves: so by now a closed row would be there
      const all = audit(call.call_id);
      expect(all.filter((r) => r.action === 'end').map((r) => r.outcome)).toEqual(['allowed']);
      expect(all.filter((r) => r.action === 'closed')).toEqual([]);
    });

    await test.step('9c the freeze turn: the outcome is spoken by code and no model request follows the yes', async () => {
      const metrics = parseTurnMetrics(turnMetrics(call.call_id)), { readBack, outcome } = freezeTurns(metrics);
      const outcomeLine = s.lines.find(([, w, x]) => w !== 'caller' && /^Done\. Your debit card ending /.test(x));
      const summary = (m) => m && { trips: modelTrips(m), tools: Object.keys(m.tool_s), calls: m.call_s };
      note('9c', `read-back turn ${JSON.stringify(summary(readBack))}; outcome turn ${JSON.stringify(summary(outcome))}; outcome line "${outcomeLine?.[2]}"`);
      if (!frozenBefore) {
        expect(outcome, 'the outcome line has its own turn evidence').toBeTruthy();
        expect(modelTrips(outcome), 'model round trips between the yes and the outcome line').toBe(0);
        expect(outcome.tool_s.list_cards, 'no model list_cards after the yes').toBeUndefined();
        expect(outcomeLine?.[2], 'the code-spoken outcome line, with the last four (withheld in the transcript)').toMatch(new RegExp(`^Done\\. Your debit card ending (?:${last4Shown(LAST4).source}) is now frozen\\.$`, 'i'));
        // the digits the read-back gave: the card read back and the card frozen are both the debit card, by the call-state audit
        expect([cardsOf(audit(call.call_id), 'request_freeze'), cardsOf(audit(call.call_id), 'freeze_card')], 'the cards read back and frozen').toEqual([[DEBIT], [DEBIT]]);
        expect(readBack, 'the read-back has its own turn evidence').toBeTruthy();
        // The design: the cards come with the verification fact, so the model's one request ends in request_freeze. After a keypad
        // verify in mid-call the model was seen to call list_cards first anyway (see the report); recorded, not asserted here.
        const work = freezeWindow(metrics, readBack);
        if (work.tools.includes('list_cards') || work.trips !== 1)
          testInfo.annotations.push({ type: 'defect', description: `read-back turn after a mid-call keypad verify: ${work.trips} model round trips, tools ${JSON.stringify(work.tools)}` });
      }
    });

    await test.step('9b the agent\'s network destinations are all ours', async () => {
      const seen = await stopNet();
      const bad = Object.entries(seen.sockets).flatMap(([c, list]) => unexpectedDestinations(list, seen.names, { resolvers: seen.resolvers, stale: stackNetwork() }).map((x) => `${c} ${x}`));
      writeFileSync(`${OUT}/agent-network.txt`, `names the worker may use (resolved inside the container), each only on the port of AGENT_DESTINATIONS ${JSON.stringify(AGENT_DESTINATIONS)}:\n${JSON.stringify(seen.names, null, 1)}\nresolvers (port 53 allowed only to these): ${JSON.stringify(seen.resolvers)}\n\n`
        + `connected sockets seen (polled once a second during the call and the save; a connection that opens and closes between two polls is not seen):\n${Object.entries(seen.sockets).map(([c, l]) => `${c}\n  ${l.join('\n  ')}`).join('\n')}\n\nunexpected: ${JSON.stringify(bad)}\n`);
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
    if (!fillers.length) {
      // every tool call here answers inside the 0.6 s filler delay (call-state is local), so no filler can fire: the overlap check
      // below had nothing to check. The feature is covered by unit tests only (tests/test_session_options.py, "fillers").
      const why = 'VACUOUS: no filler was heard in this call, so "never overlaps a fixed line" checked nothing. The filler feature is unproven end to end.';
      console.log(`12: ${why}`);
      testInfo.annotations.push({ type: 'vacuous', description: why });
    }
    expect(over).toEqual([]);
  });
  } finally {
    await endUnended([call]); // a failed test must not leave the call holding a line
    rmSync(profile, { recursive: true, force: true }); // throwaway; scanned for secrets in step 10
  }

  // delays, measured and reported only
  // a line spoken over the greeting that the agent never heard has no reply to measure
  const answered = turns.filter((t) => overGreeting || t !== turns[0]);
  const perTurn = answered.map((t) => ({ label: t.label, kind: KIND[t.label], ...replyStats(s.audio, s.lines, t.speechEnd, FILLER) }));
  const reply = perTurn.filter((t) => t.replyMs != null).map((t) => t.replyMs);
  const first = s.audio.find(([, v]) => v === 'on')?.[0];
  const joined = s.seen.find(([, a]) => a.length > 0)?.[0];
  const delays = { greetingMs: joined && first ? first - joined : null, perTurn, medianReplyMs: reply.length ? median(reply) : null, worstReplyMs: reply.length ? Math.max(...reply) : null,
    handoffSilenceMs: handoffAt ? silenceUntil(s.audio, t1.speechEnd, handoffAt) : null, overGreetingHeard: overGreeting,
    transferLineToNextLineMs: { handoff: handoffGapMs, handback: handbackGapMs },
    interruptionStopMs: ((off) => (off ? off - turns[0].speechStart : null))(s.audio.find(([t, v]) => v === 'off' && t > turns[0].speechStart)?.[0]),
    greetingOnToCallerSpeechMs: first ? turns[0].speechStart - first : null };
  const metrics = turnMetrics(call.call_id);
  const transcript = s.lines.map(([t, who, x]) => `${new Date(t).toISOString().slice(11, 23)} ${who}: ${x}`).join('\n');
  writeFileSync(`${OUT}/last-call.json`, JSON.stringify({ call_id: call.call_id, delays, turns, lines: s.lines, states: s.states, seen: s.seen,
    active: s.active, audio: s.audio, turnMetrics: metrics }, null, 1));
  const misses = boundMisses([{ kind: 'greeting', replyMs: delays.greetingMs }, ...perTurn]);
  console.log(`DELAYS ${JSON.stringify(delays)}\nTURN_METRICS\n${metrics.join('\n')}\nTRANSCRIPT\n${transcript}`);
  await testInfo.attach('delays', { body: JSON.stringify(delays, null, 1), contentType: 'application/json' });
  await testInfo.attach('turn_metrics', { body: metrics.join('\n'), contentType: 'text/plain' });
  await testInfo.attach('transcript', { body: transcript, contentType: 'text/plain' });
  // after the evidence is saved, so a miss leaves its numbers behind
  expect(misses, 'reply delay above the regression bound for its kind (REPLY_BOUNDS in lib/flow.mjs)').toEqual([]);
});
