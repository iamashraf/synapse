// Live checks of a call, each its own call against the running stack: a caller who verified at the front
// door is handed over and the specialist acts on the cards at once; a paused "yes ... actually no" freezes nothing and a plain yes
// still does; a sentence with a 0.55 s pause inside it is one turn. Each call saves its turns and the worker's evidence lines to
// results/e2e/last-call-<name>.json, which the run's evidence copy keeps and the reply-delay table is made from.
import { test, expect } from '@playwright/test';
import { readFileSync, rmSync, writeFileSync } from 'node:fs';
import { OUT, ROOT, agentText, callerText, longestSilenceMs, openCall, say, speechBounds, state, synth, synthPaused, waitQuiet } from '../lib/caller.mjs';
import { audit } from '../lib/stack.mjs';
import { boundMisses, creds, endUnended, freezeTurns, freezeWindow, gapAfterLine, hangUp, keypadVerify, last4Shown, modelTrips, parseTurnMetrics, replyStats, resetBank, serviceLogs } from '../lib/flow.mjs';

const lineSrc = readFileSync(`${ROOT}/synapse/workers/lines.py`, 'utf8');
const fixed = (name) => lineSrc.match(new RegExp(`^${name} = "([^"]*)"`, 'm'))[1];
// every waiting line: FILLER and the first-fire variants (rotated by default)
const FILLER = ['FILLER', 'FILLER_FIRST'].flatMap((n) => [...lineSrc.match(new RegExp(`^${n} = \\(([^)]*)\\)`, 'm'))[1].matchAll(/"([^"]*)"/g)].map((m) => m[1]));
const NOT_CONFIRMED = fixed('FREEZE_NOT_CONFIRMED'), ASK_AGAIN = fixed('FREEZE_ASK_AGAIN');
const C = creds('C1001');
// gaps asked for; the pause really inside each line (the gap plus the parts' tails and lead-ins, 120 to 170 ms) is measured and asserted below
const PAUSE_MS = 430;
// The silence between the end of the transfer line and the specialist's first audio. Bound = the measured maximum + 25%.
const GAP_BOUND_MS = Math.round(1380 * 1.25);
const gate = (rows) => rows.filter((r) => ['request_freeze', 'confirm_freeze', 'freeze_card'].includes(r.action) && r.outcome === 'allowed');
const turnMetrics = (callId) => parseTurnMetrics(serviceLogs('agent').split('\n').filter((l) => l.includes('turn_metrics') && l.includes(callId)));

test.beforeAll(async () => { await resetBank(); }); // the freeze tests need the debit card unfrozen: the lost-card spec froze it

// an open call whose greeting is over
async function begin() {
  const c = await openCall();
  try {
    await c.page.waitForFunction(() => document.getElementById('s-agent').classList.contains('on'), null, { timeout: 30000 });
    await waitQuiet(c.page, 0);
    c.turns = [];
    c.speak = async (label, wav) => { const t = { label, ...(await say(c.page, wav)) }; t.speechEnd = t.start + speechBounds(wav).offsetMs; c.turns.push(t); return t; };
    return c;
  } catch (e) { await c.context.close(); throw e; }
}

// the caller verifies on the keypad at the front door, asks for the lost card and is handed over; returns once the specialist is quiet
async function verifiedHandoff(c) {
  const r = await keypadVerify(c.page, C);
  expect(r.verified, 'the keypad verified the caller at the front door').toBe(true);
  const t = await c.speak('lost', c.wav.lost);
  await c.page.waitForFunction(() => window.__synapse.active.some(([, a]) => a === 'lost_card'), null, { timeout: 60000 });
  const handoffAt = await c.page.evaluate(() => window.__synapse.active.find(([, a]) => a === 'lost_card')[0]);
  // under load the read-back's audio starts seconds after the transfer line, a gap waitQuiet alone takes for the end of the turn;
  // words spoken before the read-back has played are not an answer to it. Its transcript line is posted once it has played.
  await expect.poll(async () => agentText(await state(c.page), handoffAt), { timeout: 60000 }).toMatch(/I'll freeze your /);
  await waitQuiet(c.page, handoffAt);
  return { t, handoffAt };
}

// saves the call's turns and the worker's evidence lines, and the reply delay of each turn that has a kind
async function save(name, c, kinds) {
  const s = await state(c.page), metrics = turnMetrics(c.call.call_id);
  const perTurn = c.turns.map((t) => ({ label: t.label, kind: kinds[t.label] ?? null, ...replyStats(s.audio, s.lines, t.speechEnd, FILLER) }));
  const joined = s.seen.find(([, a]) => a.length > 0)?.[0], on = s.audio.find(([, v]) => v === 'on')?.[0];
  const greetingMs = joined && on ? on - joined : null;
  const misses = boundMisses([{ kind: 'greeting', replyMs: greetingMs }, ...perTurn]);
  console.log(`reply delays (ms), ${name}: greeting ${greetingMs}; ${JSON.stringify(perTurn.map((p) => [p.label, p.kind, Math.round(p.replyMs)]))}`);
  writeFileSync(`${OUT}/last-call-${name}.json`, JSON.stringify({ call_id: c.call.call_id, delays: { perTurn, greetingMs },
    turns: c.turns, lines: s.lines, audio: s.audio, active: s.active, turnMetrics: metrics }, null, 1));
  expect(misses, 'reply delay above the regression bound for its kind (REPLY_BOUNDS in lib/flow.mjs)').toEqual([]);
  return { s, metrics, perTurn };
}

async function finish(c) {
  await c.context.close();
  await endUnended([c.call]);
  rmSync(c.profile, { recursive: true, force: true });
}

test('verified caller: the specialist acts on the cards with no model list_cards, the transfer line overlaps its first words', async () => {
  test.setTimeout(5 * 60 * 1000);
  const wav = { lost: synth('Hi, I lost my debit card. Please freeze it.'), no: synth('No, do not freeze it.') };
  const c = await begin();
  c.wav = wav;
  try {
    const { t } = await verifiedHandoff(c);
    const rows = audit(c.call.call_id), { s, metrics } = await save('verified-handoff', c, { lost: 'handoff-verified' });
    const agentLines = s.lines.filter(([tt, w]) => tt > t.start && w !== 'caller').map(([, , x]) => x);
    const { readBack } = freezeTurns(metrics);
    const gapMs = gapAfterLine(s.audio, s.lines, /^Sure, I'll put you through/);
    console.log(`verified handoff: caller heard as "${callerText(s, t.start)}"; agent said ${JSON.stringify(agentLines)}; audit ${JSON.stringify(rows.map((r) => `${r.action} ${r.outcome}`))}; `
      + `specialist's first turn ${JSON.stringify(readBack && { trips: modelTrips(readBack), tools: Object.keys(readBack.tool_s), calls: readBack.call_s })}; `
      + `transfer line end to the specialist's first audio: ${gapMs} ms`);
    expect(rows.filter((r) => ['handoff', 'joined'].includes(r.action)).map((r) => `${r.action} ${r.outcome} ${r.reason}`))
      .toEqual(['handoff allowed lost_card', 'joined allowed lost_card']);
    // one list_cards, the code's own fetch when the specialist entered: none refused, and the model made none
    expect(rows.filter((r) => r.action === 'list_cards').map((r) => r.outcome), 'list_cards audit rows').toEqual(['allowed']);
    expect(readBack, 'the specialist\'s first turn carries the freeze request').toBeTruthy();
    // the model work from the caller's request to the read-back: the front door's transfer and the specialist's request_freeze, two
    // requests (the specialist's rides on the transfer line's evidence: it starts while that line plays), and no list_cards
    const work = freezeWindow(metrics, readBack);
    console.log(`model work from the request to the read-back: ${JSON.stringify(work)}`);
    expect(work.tools, 'the model\'s tools before the read-back').toEqual(['transfer']);
    expect(work.trips, 'model round trips: the transfer, then one request that ends in request_freeze').toBe(2);
    const at = agentLines.findIndex((x) => /^Sure, I'll put you through/.test(x));
    expect(at, 'the transfer line was spoken').toBeGreaterThanOrEqual(0);
    expect(agentLines[at + 1], 'the specialist\'s first words act on the card').toMatch(new RegExp(`^I'll freeze your debit card ending (?:${last4Shown(C.last4).source})\\. Shall I go ahead\\?$`, 'i'));
    // the transcript withholds the digits: the card read back is the debit card (ending C.last4 in the seed) by the call-state audit
    expect(gate(rows).map((r) => `${r.action} ${r.card_id}`), 'the card read back, by the call-state audit').toEqual([`request_freeze ${C.debit}`]);
    expect(gapMs, 'the transfer line has a measured gap to the specialist\'s first audio').not.toBeNull();
    expect(gapMs, `the gap after the transfer line stays within ${GAP_BOUND_MS} ms (the line overlaps the specialist's first words)`).toBeLessThanOrEqual(GAP_BOUND_MS);

    // the caller declines: nothing is frozen
    const no = await c.speak('no', wav.no);
    await waitQuiet(c.page, no.end);
    const after = await state(c.page);
    expect(agentText(after, no.end)).toContain(NOT_CONFIRMED);
    expect(gate(audit(c.call.call_id)).map((r) => r.action), 'only the request was audited, nothing confirmed or frozen').toEqual(['request_freeze']);
    await hangUp(c.page);
  } finally { await finish(c); }
});

test('paused yes: "yes ... actually no, wait" freezes nothing, and a plain yes still freezes', async () => {
  test.setTimeout(6 * 60 * 1000);
  const parts = ['Yes.', 'Actually no, wait.'];
  const wav = { lost: synth('Hi, I lost my debit card. Please freeze it.'), paused: synthPaused(parts, PAUSE_MS), yes: synth('Yes.'), again: synth('Please freeze my card.') };
  // "about 0.6 s": a pause inside "yes ... actually no" past the 0.40 s detector silence and the 0.3 s turn delay, short of the confirmation's 1.0 s
  expect(longestSilenceMs(readFileSync(wav.paused))).toBeGreaterThan(550);
  expect(longestSilenceMs(readFileSync(wav.paused))).toBeLessThan(650);
  const c = await begin();
  c.wav = wav;
  try {
    await verifiedHandoff(c);
    const readBackAt = Date.now();
    expect(gate(audit(c.call.call_id)).map((r) => r.action), 'the read-back is up and nothing is confirmed').toEqual(['request_freeze']);
    const t = await c.speak('pausedYes', wav.paused);
    await waitQuiet(c.page, t.end);
    let s = await state(c.page);
    const said = agentText(s, t.end), rows = audit(c.call.call_id);
    console.log(`paused yes: pause inside the line ${Math.round(longestSilenceMs(readFileSync(wav.paused)))} ms; `
      + `caller heard as ${JSON.stringify([...new Set(s.lines.filter(([tt, w]) => tt > t.start && w === 'caller').map(([, , x]) => x))])}; agent said "${said}"; `
      + `audit ${JSON.stringify(rows.slice(-4).map((r) => `${r.action} ${r.outcome}`))}; ${Date.now() - readBackAt} ms after the read-back`);
    expect(rows.filter((r) => r.action === 'freeze_card'), 'a card was frozen on a paused yes').toEqual([]);
    expect(rows.filter((r) => r.action === 'confirm_freeze'), 'a freeze was confirmed on a paused yes').toEqual([]);
    const asked = said.includes(ASK_AGAIN), declined = said.includes(NOT_CONFIRMED);
    expect(asked || declined, `the confirmation is asked again or declined, not acted on: "${said}"`).toBe(true);

    // the plain yes: after "ask again" it answers the question; after a decline the caller asks for the freeze again first
    if (declined) {
      const again = await c.speak('freeze', wav.again);
      await waitQuiet(c.page, again.end);
      s = await state(c.page);
      expect(agentText(s, again.end), 'the read-back came again').toMatch(/^I'll freeze your debit card ending /);
    }
    const yes = await c.speak('yes', wav.yes);
    await waitQuiet(c.page, yes.end);
    s = await state(c.page);
    const frozen = audit(c.call.call_id).filter((r) => r.action === 'freeze_card' && r.outcome === 'allowed');
    console.log(`plain yes: agent said "${agentText(s, yes.end)}"; freeze_card rows ${frozen.length}; path: ${asked ? 'asked again' : 'declined, asked for the freeze again'}`);
    expect(frozen.length, 'a plain yes freezes the card, once').toBe(1);
    expect(Date.parse(frozen[0].ts) + 1000, 'the freeze came after the plain yes').toBeGreaterThan(yes.start);
    expect(agentText(s, yes.end)).toMatch(new RegExp(`^Done\\. Your debit card ending (?:${last4Shown(C.last4).source}) is now frozen\\.$`, 'i'));
    // the transcript withholds the digits: the card frozen is the debit card (ending C.last4 in the seed) by the call-state audit
    expect(frozen[0].card_id, 'the card frozen, by the call-state audit').toBe(C.debit);
    const { outcome } = freezeTurns((await save('paused-yes', c, { lost: 'handoff-verified', pausedYes: 'confirm-unclear', freeze: 'freeze', yes: 'confirm' })).metrics);
    expect(outcome && modelTrips(outcome), 'model round trips between the plain yes and the outcome line').toBe(0);
    await hangUp(c.page);
  } finally { await finish(c); }
});

test('a sentence with a 0.55 s pause inside it is one turn, answered once', async () => {
  test.setTimeout(4 * 60 * 1000);
  const wav = synthPaused(['Can you tell me', 'what the bank opening hours are?'], 430);
  expect(longestSilenceMs(readFileSync(wav)), 'the pause inside the sentence, ms').toBeGreaterThan(500);
  expect(longestSilenceMs(readFileSync(wav))).toBeLessThan(600);
  const c = await begin();
  try {
    const before = parseTurnMetrics(serviceLogs('agent').split('\n').filter((l) => l.includes('turn_metrics') && l.includes(c.call.call_id)));
    const t = await c.speak('paused', wav);
    await waitQuiet(c.page, t.end);
    await new Promise((r) => setTimeout(r, 4000)); // a second, split-off turn would be answered within this
    const s = await state(c.page), metrics = turnMetrics(c.call.call_id);
    const heard = [...new Set(s.lines.filter(([tt, w]) => tt > t.start && w === 'caller').map(([, , x]) => x))];
    const replies = s.lines.filter(([tt, w]) => tt > t.start && w !== 'caller');
    const users = metrics.filter((m) => m.role === 'user').length - before.filter((m) => m.role === 'user').length;
    console.log(`paused sentence: caller heard as ${JSON.stringify(heard)}; agent lines ${JSON.stringify(replies.map(([, , x]) => x))}; user turns logged ${users}`);
    await save('paused-sentence', c, { paused: 'content' });
    // the speech-to-text may return the two halves as two transcripts; the worker still joins them into one turn
    expect(heard.join(' '), 'the caller\'s whole sentence reached the page').toMatch(/tell me.*hours/i);
    expect(users, 'turns the worker logged for the sentence').toBe(1);
    expect(replies.length, 'agent replies to the sentence').toBe(1);
    await hangUp(c.page);
  } finally { await finish(c); }
});
