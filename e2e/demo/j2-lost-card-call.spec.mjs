// Demo j2: lost card by phone, narrated, two seats. The customer calls, is recognised by voice (says the customer ID; the same audio is matched to the
// enrolled voiceprint), has the card frozen after a read-back and rates the call. A second call says the same ID in a voice that is not enrolled:
// three misses, then the PIN keypad. A third starts in chat on the line Chat to call and moves to a call ("Call instead"). The supervisor checks the records.
// Proof moments: the voice match (page and call page: voice_verified), the read-back before the freeze, the feedback thanks,
// the keypad and strong_verified, "Your chat is kept", the Account actions rows, the Refused attempts rows. Storyboard and status: demos/j2-lost-card-call/README.md.
// The narrator is never played in the page. During a call it speaks only while the call is quiet: every beat waits for a quiet window (room()).
// Spends model calls and changes live demo state (the card ends up frozen). Refuses without DEMO_CONFIRM=1. The caller page is live only: no fixture run.
// Before each take: erase, then reseed (demos/reseed-demo-callers.md; it re-enrols C2001), make the narrator clips (scripts/demo_narration.sh j2-lost-card-call)
// and two caller WAV sets: the enrolled voice (DEMO_WAVS, default $DEMO_OUT/wav-voice) and a stranger (DEMO_WAVS_STRANGER, default $DEMO_OUT/wav-voice-stranger,
// VOICE=am_adam), both from scripts/demo_caller_wavs.sh. Needs callstate started with the demo voiceprint seed (C2001 enrolled).
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/j2-lost-card-call.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/j2-lost-card-call demos/j2-lost-card-call/j2-lost-card-call-demo.mp4 --seat caller=$DEMO_OUT/j2-lost-card-call/caller.webm,$DEMO_OUT/j2-lost-card-call/call-audio.webm --seat supervisor=$DEMO_OUT/j2-lost-card-call/supervisor.webm
//   --mute-tag id (every spoken customer ID, both voices) plus one --mute A-B per spot where the assistant says the card's last digits (found by ASR of call-audio.webm)
// Persona values (customer id, PIN, last 4) are read at run time from the seeded callers file; nothing is hard-coded or logged.
import { readFileSync, existsSync, writeFileSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS } from './lib.mjs';
import { MIXER_INIT, say as callerSay, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { keypadPersona } from './persona.mjs';
import { narrator, loadLines, loadDurations } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'j2-lost-card-call';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Ana Demo'; // the only enrolled caller (C2001); not Cy Demo, which j1 uses
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-voice`; // the enrolled synthetic voice
const STRANGER = process.env.DEMO_WAVS_STRANGER ?? `${ARTIFACTS}/wav-voice-stranger`; // a second synthetic voice, never enrolled
const LINES = ['lost', 'id', 'freeze', 'yes-freeze', 'bye'], LINES_STRANGER = ['lost', 'id', 'done', 'bye'];
const IDLE_MS = Number(process.env.DEMO_IDLE_MS ?? 25000); // a line is started only if it ends before this much quiet. The one reminder prompt is waited out below, so this is a safety margin only
const squash = (s) => s.toLowerCase().replace(/[^a-z0-9]/g, '');

// the call panel lists the browser's virtual test devices ("Fake Default Audio Input"): shown as "Test microphone" / "Test speaker" (text nodes edited in place)
const RELABEL = `const fix = () => { if (!document.body) return; const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); for (let n = w.nextNode(); n; n = w.nextNode()) { const v = n.nodeValue.replace('Fake Default Audio Input', 'Test microphone').replace('Fake Default Audio Output', 'Test speaker'); if (v !== n.nodeValue) n.nodeValue = v; } }; new MutationObserver(fix).observe(document, { childList: true, subtree: true, characterData: true });`;
// the page-load cover: the sync marker (black, 0.6 s) is drawn at DOMContentLoaded, the cover sits under it so the video never shows the bare page
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;

// call ids and trace ids on the supervisor page (12+ hex digits, or the short form "Call ab12") are cut to dots plus their last 4 characters as soon as they enter the DOM, so no frame shows a full id and a lit row stays legible
const BLUR_IDS = `const mask = (t) => t.replace(/[0-9a-f]{12,}/g, (m) => '••••••••' + m.slice(-4));
// edits the text nodes in place (never replaces them): React keeps a reference to each node and would stop updating a replaced one
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
  for (const el of document.querySelectorAll('h1, h2, h3, span, div, td, a')) {
    if ([...el.childNodes].some((c) => c.nodeType !== 3) || !/^\\s*Call [0-9a-f]{4}\\s*$/.test(el.textContent)) continue;
    const last = el.lastChild; last.nodeValue = last.nodeValue.replace(/[0-9a-f]{4}(\\s*)$/, '••••$1');
  }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;

// several locators as one spotlight target (their bounding box together)
const together = (...locs) => ({
  scrollIntoViewIfNeeded: () => locs[0].scrollIntoViewIfNeeded(),
  async boundingBox() {
    const bs = (await Promise.all(locs.map((l) => l.boundingBox()))).filter(Boolean);
    const x = Math.min(...bs.map((b) => b.x)), y = Math.min(...bs.map((b) => b.y));
    return { x, y, width: Math.max(...bs.map((b) => b.x + b.width)) - x, height: Math.max(...bs.map((b) => b.y + b.height)) - y };
  },
});

// the part of an element's text that matches `re`, as a spotlight target (the box of just those words)
const textIn = (loc, re) => ({
  scrollIntoViewIfNeeded: () => loc.scrollIntoViewIfNeeded(),
  boundingBox: () => loc.evaluate((el, src) => {
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      const m = new RegExp(src).exec(n.nodeValue);
      if (!m) continue;
      const r = document.createRange(); r.setStart(n, m.index); r.setEnd(n, m.index + m[0].length);
      const b = r.getBoundingClientRect(); return { x: b.x, y: b.y, width: b.width, height: b.height };
    }
    return null;
  }, re.source),
});

test(`${ID} lost card by phone: voice verify, freeze, rate, keypad fallback, chat to call, supervisor check`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model calls and changes live demo state (freezes a card). Set DEMO_CONFIRM=1.');
  const persona = keypadPersona(readFileSync(CALLERS, 'utf8'), PERSONA);
  const wav = (name, dir = WAVS) => `${dir}/${name}.wav`;
  const missing = [...LINES.map((n) => wav(n)), ...LINES_STRANGER.map((n) => wav(n, STRANGER))].filter((f) => !existsSync(f));
  if (missing.length) throw new Error(`missing caller WAVs: ${missing.join(', ')}. Run scripts/demo_caller_wavs.sh (VOICE=am_adam for the stranger set)`);
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const log = { marker: 0, cues: [] };

  const { page } = await kase.open('caller', { initScript: MIXER_INIT + COVER + RELABEL });
  const sup = await kase.open('supervisor', { initScript: BLUR_IDS });
  const s = sup.page;
  const top = { top: 12 }, tailMs = 1100; // tailMs: >= 1.0 s between lines, also in the cold open // captions go to the top band
  const nc = narrator(kase, lines, { page, dir: kase.dir, seat: 'caller', log, captionPos: top, tailMs, gap: 0 });
  const ns = narrator(kase, lines, { page: s, dir: kase.dir, seat: 'supervisor', log, captionPos: top, tailMs, gap: 0 });

  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag stays on screen for the whole video
  const captionPx = async (p) => { const px = await p.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize); console.log(`caption font size ${px}`); expect(px, 'captions are 22 px').toBe('22px'); };
  const status = page.getByRole('status', { name: 'Verification status' });
  const centre = (loc) => loc.evaluate((el) => el.scrollIntoView({ block: 'center' })); // the page is not zoomed: the lit thing is brought to the middle first
  const callPanel = page.getByRole('region', { name: 'Call us' });
  const chat = page.getByRole('region', { name: 'Chat with us' });
  const lineRadio = page.getByRole('radio', { name: /Lost or stolen card/ });
  const lineLabel = page.locator('label', { has: lineRadio });

  // --- during a call: narrator only in a window of quiet ----------------------------------------------------------------------------------------------
  // a beat or line starts when the assistant has been quiet for 1.5 s and the beat would end before the assistant's idle prompt is due (quiet + beat <= IDLE_MS); if it cannot fit, it waits for the next quiet window
  const room = (id, extra = 1800) => page.waitForFunction(([need, idle]) => { const q = window.__mix.quietMs(); return q === -1 || (q >= 1500 && (q + need <= idle || q > idle + 5000 || need > idle - 1500)); }, [dur[id] * 1000 + extra, IDLE_MS], { polling: 150, timeout: 180000 });
  const call = {
    show: async (id, ...a) => { await room(id); return nc.show(id, ...a); },
    point: async (id, ...a) => { await room(id); return nc.point(id, ...a); },
    say: async (id, o) => { await room(id, 600); return nc.say(id, o); },
  };
  let callId = '', callId2 = '', callId3 = '';
  const transcriptOf = async (cid) => (await getJson(sup.context, CONSOLE, `/api/calls/${cid}`)).transcript;
  const transcript = () => transcriptOf(callId);
  const agentText = (t, from) => t.slice(from).filter((x) => x.who === 'agent').map((x) => x.text).join(' ');
  const said = async (re, from, what, cid = callId) => { // the assistant's words after turn `from` match `re` (state, not wording)
    let text = '';
    await expect.poll(async () => { text = agentText(await transcriptOf(cid), from); return re.test(text); }, { message: what, timeout: 60000, intervals: [1500] }).toBe(true);
    return text;
  };
  // the caller speaks a WAV; returns the page-clock end (epoch ms)
  const speak = async (name, dir = WAVS) => (await callerSay(page, wav(name, dir), name)).end;
  // waits for the assistant's reply to start and to finish (quiet for `quiet` ms), and logs how long it took
  const listen = async (end, label, quiet = 1500, { clear = false } = {}) => { // clear: the caption goes when the assistant starts (a "working" caption must not stay up while it speaks)
    await page.waitForFunction((since) => window.__mix.lastLoud > since, end, { timeout: 120000, polling: 150 });
    const began = Date.now() - end;
    if (clear) await nc.clearCaption();
    await waitAgentTurn(page, end, { quietMs: quiet });
    console.log(`${label}: the assistant began ${began} ms after the caller finished and had finished ${Date.now() - end - quiet} ms after`);
  };
  const quiet = () => page.waitForFunction(() => window.__mix.quietMs() >= 1500, null, { polling: 150, timeout: 60000 });

  let saved = 0, chap = 0;
  const nextChap = () => ++chap; // chapter numbers follow the cards actually shown
  try {
    await signIn(sup.context, 'supervisor');
    await s.goto(`${CONSOLE}/wall`); // open before the calls start: the wall lists an ended call only if it was open while the call was live
    await mark(s);
    await page.goto(CALLER); // no zoom: the page is read at its own size
    await page.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; }); // the status pill is 12 px at zoom 1: about 14 px in the video. A constructed sheet: the page's CSP blocks a <style> tag
    await mark(page);
    await page.bringToFront();
    await nc.marker();

    await test.step('open: the outcome, the title, the risk', async () => {
      await card(page, { title: 'A lost card is frozen by phone', subtitle: 'The customer only spoke. Their voice was the check.', tag: 'Demo data' }, { n: nc, say: 'cold-1' });
      await captionPx(page);
      await card(page, { title: 'Staff can check every step', subtitle: 'Here is how', tag: 'Demo data' }, { n: nc, say: 'cold-2' });
      await card(page, { title: 'Lost card by phone', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: 'title' });
      await nc.say('risk');
      await nc.say('scope');
      await nc.say('voice');
      await expect(status.getByText('Not yet verified')).toBeVisible();
      await centre(status);
      await nc.point('status', status, { hold: 2000 });
    });

    await test.step('1 start the call', async () => {
      await chapterCard(page, nc, { num: nextChap(), title: 'Start the call', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await nc.show('topic', lineLabel, () => lineRadio.check(), { actAt: 1500, hold: 1200, pad: 4 });
      const callBtn = callPanel.getByRole('button', { name: 'Call us', exact: true });
      const before = await liveIds(sup.context, CONSOLE);
      await nc.show('call', callBtn, async () => { await clearPointer(page); await callBtn.click(); }, { actAt: 900, hold: 200 }); // the click comes at the end of the line: the greeting must not start under the voice
      const onCall = callPanel.getByText('On a call').first();
      await expect(onCall).toBeVisible({ timeout: 60000 });
      callId = await newLiveCall(sup.context, CONSOLE, before);
      await waitAgentTurn(page, 0); // the fixed greeting, then quiet
      expect(await page.evaluate(() => window.__mix.heardMs), 'the page heard the assistant speak').toBeGreaterThan(500);
      await kase.shot(page, '01-on-a-call');
      await call.point('live', onCall, { hold: 600 });
    });

    await test.step('2 prove who you are', async () => {
      await chapterCard(page, nc, { num: nextChap(), title: 'Prove who you are', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await call.say('say-lost');
      const m1 = (await transcript()).length;
      const end1 = await speak('lost');
      await pause(page, 1100); // >= 1 s after the caller, before the narrator
      const w1 = await nc.say('wait-1', { wait: false });
      await listen(end1, 'lost', 1500, { clear: true });
      await w1.done();
      await said(/customer\s*I\s*D/i, m1, 'the assistant asks for the customer ID by voice');
      await call.say('ask-id');
      // the caller says the real ID in the enrolled (synthetic) voice: the same audio names the customer and is matched to the voiceprint. Tagged "id": muted in the published audio
      await call.say('say-id');
      const m2 = (await transcript()).length;
      const endId = await speak('id');
      await nc.clearCaption(); // the "muted" caption is up only while the ID is spoken
      await listen(endId, 'id');
      await said(/confirmed it is you/i, m2, 'the voice match recognised the customer (no keypad)');
      expect(squash(await page.locator('body').innerText()), 'the caller page does not show the spoken ID').not.toContain(squash(persona.id));
      await expect(page.getByRole('group', { name: 'Enter your PIN on this keypad' }), 'no keypad on a voice match').toBeHidden();
    });

    // after the match the assistant goes on by itself about 6 s later (the hand-off line, often the freeze read-back too): one short line fits before it, the chapter card runs under it
    await test.step('3 freeze the card', async () => {
      const m2b = (await transcript()).length - 1;
      const lastMatch = await page.evaluate(() => window.__mix.lastLoud);
      await call.say('voice-ok'); // about 1.5 s, starts after 1.5 s of quiet: ends well before the follow-up
      await chapterCard(page, nc, { num: nextChap(), title: 'Freeze the card', subtitle: 'The customer\'s screen' }, { ms: 2400 }); // silent: the follow-up may play under it
      await page.waitForFunction((t) => window.__mix.lastLoud > t + 300, lastMatch, { timeout: 20000, polling: 150 }).catch(() => console.log('no follow-up after the voice match'));
      const asked = await expect.poll(async () => /\?\s*$/.test(agentText(await transcript(), m2b).trim()), { message: 'the assistant asks about the card', timeout: 12000, intervals: [1000] }).toBe(true).then(() => true, () => false); // the probe saw no question within 12 s: the specialist waits for the caller
      await quiet();
      const readBack = /freeze[\s\S]*\?/i.test(agentText(await transcript(), m2b));
      const handedOff = ((await getJson(sup.context, CONSOLE, `/api/calls/${callId}`)).path ?? []).some((x) => x.event === 'handoff_lost_card');
      console.log(`after the voice match: asked ${asked}, read-back already ${readBack}, handed off ${handedOff}`);
      // a voice match is voice_verified: the page (it polls its own tier) shows "Partly verified" and says a date of birth is also needed; the line says the demo setting skips it
      await expect(status.locator('.pill', { hasText: 'Partly verified' }), 'the caller page shows the voice match').toBeVisible({ timeout: 30000 });
      await kase.shot(page, '02-verified');
      await centre(status);
      const why = page.getByText(/we also need your date of birth/).first();
      await expect(why, 'the page says a date of birth is also needed').toBeVisible();
      const dob = textIn(why, /we also need your date of birth/);
      let m4;
      if (readBack) { // the confirmation lapses after its timeout (synapse/workers/confirm.py): two lines, then the answer
        expect(handedOff, 'the call was handed to the lost-card specialist (the next line says so)').toBe(true);
        await call.point('verified', dob, { hold: 600 });
        m4 = (await transcript()).length;
        await call.say('readback-early'); // ends with "The customer says yes"
      } else {
        if (handedOff) await call.say('handoff');
        await call.point('verified', dob, { hold: 1500 });
        if (asked) await call.say('ask-card');
        await call.say('ask-freeze');
        const m3 = (await transcript()).length;
        const end3 = await speak('freeze');
        await pause(page, 1100);
        const w3 = await nc.say('wait-2', { wait: false });
        await listen(end3, 'freeze', 1500, { clear: true });
        await w3.done();
        await said(/freeze[\s\S]*\?/i, m3, 'the read-back of the freeze'); // the assistant asks before it acts
        m4 = (await transcript()).length;
        await call.say('readback');
        await call.say('yes-1');
      }
      const end4 = await speak('yes-freeze');
      await pause(page, 1100);
      const w4 = await nc.say('wait-3', { wait: false });
      await listen(end4, 'yes', 1500, { clear: true });
      await w4.done();
      await said(/\bfrozen\b|sorry|can't tell|haven't/i, m4, 'the freeze outcome');
      // the outcome is read from the call's path (the confirm step's own event), not from the assistant's wording: "nothing had been frozen" also says frozen
      const freezePath = async () => ((await getJson(sup.context, CONSOLE, `/api/calls/${callId}`)).path ?? []).map((x) => `${x.step}:${x.event}`);
      await expect.poll(freezePath, { message: 'the confirm step took the yes and the freeze ran', timeout: 30000, intervals: [1500] }).toContain('freeze:yes');
      await page.waitForFunction(() => window.__mix.quietMs() >= 1500, null, { polling: 250, timeout: 60000 });
      await call.say('done-1');
      await pause(page, 500);
    });

    await test.step('4 end the call and rate it', async () => {
      await chapterCard(page, nc, { num: nextChap(), title: 'End the call and rate it', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      const end = callPanel.getByRole('button', { name: 'End call', exact: true });
      await centre(end);
      await call.show('end-call', end, async () => { await clearPointer(page); await end.click(); }, { actAt: 1500, hold: 300 }); // released first: the button goes away on the click
      await expect(callPanel.getByText('Call ended').first()).toBeVisible({ timeout: 30000 });
      await kase.shot(page, '03-ended');
      // the order of the call, by speaker and position (the caller's words are speech-to-text and not matched): read-back, caller turn, then the assistant says frozen
      const t = await transcript();
      const readIdx = t.findIndex((x) => x.who === 'agent' && /freeze[\s\S]*\?/i.test(x.text));
      const yesIdx = t.findIndex((x, i) => i > readIdx && x.who === 'caller');
      const frozenIdx = t.findIndex((x, i) => i > yesIdx && x.who === 'agent' && /\b(is|been|now) frozen/i.test(x.text));
      expect(readIdx, 'the assistant read the freeze back').toBeGreaterThanOrEqual(0);
      expect(yesIdx, 'the caller answered the read-back').toBeGreaterThan(readIdx);
      expect(frozenIdx, 'the assistant said frozen after the answer').toBeGreaterThan(yesIdx);
      writeFileSync(`${kase.dir}/order.json`, JSON.stringify({ readIdx, yesIdx, frozenIdx, turns: t.length })); // counts only
      const rating = callPanel.getByRole('group', { name: 'How was this call?' });
      const five = rating.locator('label', { has: page.getByRole('radio', { name: /^5/ }) });
      await centre(rating);
      await nc.show('rate', rating, () => five.click(), { actAt: 3200, hold: 1200 });
      const send = callPanel.getByRole('button', { name: 'Send feedback' });
      await nc.show('send-fb', send, async () => { await clearPointer(page); await send.click(); }, { actAt: 1300, hold: 300 });
      const thanks = callPanel.getByText('Thank you. Your feedback is sent.');
      await expect(thanks, 'the page thanks the customer for the feedback').toBeVisible({ timeout: 30000 });
      await nc.point('thanks', thanks, { hold: 2000 });
    });

    await test.step('5 when the voice does not match', async () => {
      await chapterCard(page, nc, { num: nextChap(), title: 'When the voice does not match', subtitle: 'A second call, in a voice that is not enrolled' }, { ms: 2400 });
      const again = callPanel.getByRole('button', { name: 'Start a new call' });
      await nc.show('new-call', again, async () => { await clearPointer(page); await again.click(); }, { actAt: 1200, hold: 800 });
      await expect(status.getByText('Not yet verified'), 'a new session starts unverified').toBeVisible({ timeout: 30000 });
      const callBtn = callPanel.getByRole('button', { name: 'Call us', exact: true });
      const before = await liveIds(sup.context, CONSOLE);
      let clicked = 0;
      await nc.show('call-2', together(lineLabel, callBtn), async () => { await lineRadio.check(); await clearPointer(page); clicked = Date.now(); await callBtn.click(); }, { actAt: 3500, hold: 200 }); // the click comes at the end of the line: the greeting must not start under the voice
      await expect(callPanel.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
      callId2 = await newLiveCall(sup.context, CONSOLE, before);
      await waitAgentTurn(page, clicked); // this call's greeting, then quiet (lastLoud still holds call 1's last word)
      await call.say('say-lost-2');
      const m1 = (await transcriptOf(callId2)).length;
      const end1 = await speak('lost', STRANGER);
      await pause(page, 1100);
      const w1 = await nc.say('wait-1', { wait: false });
      await listen(end1, 'lost (stranger)', 1500, { clear: true });
      await w1.done();
      await said(/customer\s*I\s*D/i, m1, 'the assistant asks for the customer ID by voice', callId2);
      const pad = page.getByRole('group', { name: 'Enter your PIN on this keypad' });
      // three tries (call-state MAX_VOICE_ATTEMPTS): the same ID in a voice that is not enrolled; tagged "id", muted in the published audio
      const tries = ['say-id-2', 'no-match', 'no-match-2'];
      for (const [i, line] of tries.entries()) {
        await call.say(line);
        const mt = (await transcriptOf(callId2)).length;
        const endId = await speak('id', STRANGER);
        await nc.clearCaption();
        await listen(endId, `id (stranger, ${line})`);
        if (i < tries.length - 1) await said(/didn't match/i, mt, `try ${i + 1}: the voice did not match (not a misheard ID, which the next line would misstate)`, callId2);
        if (await pad.isVisible()) break;
      }
      await said(/couldn't verify you by voice/i, m1, 'the voice check gave up after three tries', callId2);
      await quiet();
      if (!(await pad.isVisible())) { // the assistant's line says to tap Enter PIN; the pad normally opens by itself
        const enter = callPanel.getByRole('button', { name: 'Enter PIN' });
        await call.show('enter-pin', enter, () => enter.click(), { actAt: 2200, hold: 800 });
      }
      await expect(pad, 'the PIN keypad is open').toBeVisible({ timeout: 30000 });
      await centre(pad);
      await kase.shot(page, '04-keypad');
      await call.point('keypad', pad, { hold: 1500 });
      const idField = pad.getByLabel('Customer ID'), last4 = pad.getByLabel('Last 4 digits of your card');
      await call.show('keypad-fields', pad.locator('.fields'), async () => {
        await idField.click(); await typeSlow(page, persona.id);
        await last4.click(); await typeSlow(page, persona.last4);
      }, { actAt: 600, hold: 600 });
      await call.show('pin', pad.locator('.kpd'), async () => {
        await pad.getByRole('button', { name: '1', exact: true }).focus(); // digits typed on the keyboard, so the video shows no key presses
        await typeSlow(page, persona.pin);
      }, { actAt: 600, hold: 1200 });
      await expect(pad.getByLabel(`${persona.pin.length} digits entered`)).toBeAttached();
      const sendPin = pad.getByRole('button', { name: 'Send PIN' });
      await call.show('send-pin', sendPin, async () => { await clearPointer(page); await sendPin.click(); }, { actAt: 1200, hold: 300 });
      await expect(pad, 'the keypad closes after sending').toBeHidden({ timeout: 30000 });
      await call.say('say-done');
      const endDone = await speak('done', STRANGER);
      await listen(endDone, 'done (stranger)');
      // a voice call has no chat stream: the page polls its own tier
      await expect(status.locator('.pill', { hasText: 'We have confirmed it is you' }), 'the caller page shows the keypad verification').toBeVisible({ timeout: 30000 });
      await kase.shot(page, '05-pin-verified');
      await centre(status);
      await call.point('pin-ok', status, { hold: 2500 });
      await call.say('say-bye'); // the call closes on a goodbye, not on whatever the assistant goes on to say
      const endBye2 = await speak('bye', STRANGER);
      await listen(endBye2, 'bye (stranger)');
      const end = callPanel.getByRole('button', { name: 'End call', exact: true });
      await centre(end);
      await call.show('end-call-2', end, async () => { await clearPointer(page); await end.click(); }, { actAt: 1300, hold: 300 });
      await expect(callPanel.getByText('Call ended').first()).toBeVisible({ timeout: 30000 });
      await pause(page, 1500);
    });

    // A7 on its own line: chat_to_call_line has no verify tool, so no identity check runs. Read from code, not reproduced: every chat call gets the chat
    // gate and switch_to_voice (workers/agent.py) leaves it set, so a chat that moves to a call cannot pass the voice check today: see the README
    await test.step('6 start in chat, then call', async () => {
      await chapterCard(page, nc, { num: nextChap(), title: 'Start in chat, then call', subtitle: 'A third call, on the line Chat to call' }, { ms: 2400 });
      const skip = callPanel.getByRole('button', { name: 'Skip', exact: true });
      await centre(skip);
      await nc.show('skip', skip, async () => { await clearPointer(page); await skip.click(); }, { actAt: 1500, hold: 800 });
      const radio3 = page.getByRole('radio', { name: /^Chat to call/ });
      await centre(radio3);
      await nc.show('line-3', page.locator('label', { has: radio3 }), () => radio3.check(), { actAt: 2600, hold: 1200, pad: 4 }); // the chat starts on the chosen line
      const msg = chat.locator('#msg');
      const bots = chat.locator('.msg.bot .b');
      const before = await liveIds(sup.context, CONSOLE);
      await nc.show('chat-q', msg, async () => { await msg.click(); await msg.pressSequentially('What are your branch opening hours?', { delay: 50 }); }, { actAt: 1500, hold: 600 });
      await page.keyboard.press('Enter');
      callId3 = await newLiveCall(sup.context, CONSOLE, before); // the chat's call record: the call that follows keeps it
      const w0 = await nc.say('wait-chat', { wait: false });
      await expect(bots.first(), 'the assistant answers in the chat').toBeVisible({ timeout: 120000 });
      for (let seen = -1; ;) { // typing dots gone and no new message for 1 s
        await expect(page.locator('.typing')).toHaveCount(0, { timeout: 120000 });
        const c = await bots.count();
        if (c === seen) break;
        seen = c;
        await pause(page, 1000);
      }
      await w0.done();
      await nc.point('chat-answer', bots.last(), { hold: 2500 });
      const instead = chat.locator('header').getByRole('button', { name: 'Call instead' });
      await nc.show('call-instead', instead, async () => { await instead.click(); await clearPointer(page); }, { actAt: 2400, hold: 300 });
      await expect(callPanel.getByText('On a call')).toBeVisible({ timeout: 60000 });
      expect.soft((await getJson(sup.context, CONSOLE, `/api/calls/${callId3}`)).channel, 'the chat became chat and voice on the same record').toBe('chat+voice');
      const kept = callPanel.getByText('Your chat is kept. You will not need to repeat yourself.');
      await expect(kept, 'the call panel says the chat is kept').toBeVisible();
      const t0 = Date.now();
      await page.waitForFunction((t) => window.__mix.lastLoud > t, t0, { timeout: 8000, polling: 150 }).catch(() => console.log('no voice line on the switch'));
      await quiet();
      await kase.shot(page, '06-chat-to-call');
      await centre(kept);
      await call.point('kept', kept, { hold: 2500 }); // the typed chat stays on screen beside it
      await call.say('say-bye');
      const endBye = await speak('bye');
      await listen(endBye, 'bye');
      const end = callPanel.getByRole('button', { name: 'End call', exact: true });
      await centre(end);
      await call.show('end-call-3', end, async () => { await clearPointer(page); await end.click(); }, { actAt: 1300, hold: 300 });
      await expect(callPanel.getByText('Call ended').first()).toBeVisible({ timeout: 30000 });
      await pause(page, 1500);
      saved = await saveCallAudio(page, kase.dir); // the caller seat ends here; the last call's feedback is left alone
      expect(saved, 'the call audio was recorded').toBeGreaterThan(10000);
    });

    await test.step('7 supervisor view: check the records', async () => {
      await s.bringToFront();
      await ns.marker();
      await chapterCard(s, ns, { num: nextChap(), title: 'Supervisor view', subtitle: 'Check the record. A different seat.' }, { ms: 2400 });
      const ended = s.getByRole('button', { name: 'Ended', exact: true });
      await ns.show('sup-ended', ended, () => ended.click(), { actAt: 2500, hold: 1500, pad: 1 }); // pad 1: the Live button beside it stays clear
      const rowOf = (cid) => s.locator(`[data-testid=wall-row][data-call-id="${cid}"]`);
      const row1 = rowOf(callId), row2 = rowOf(callId2), row3 = rowOf(callId3);
      for (const [r, what] of [[row1, 'the first call'], [row2, 'the second call'], [row3, 'the chat that became a call']]) await expect(r, `${what} is on the wall`).toBeVisible({ timeout: 60000 });
      await expect.soft(row1, 'call 1 shows its tier').toContainText('voice_verified');
      await expect.soft(row2, 'call 2 shows its tier').toContainText('strong_verified');
      await kase.shot(s, '07-wall-ended');
      await ns.point('sup-rows', together(row3, row2, row1), { hold: 2500, pad: 2 });
      await ns.point('sup-row', row1, { hold: 1500 });
      await row1.click(); // after the beat: the spotlight is fixed on screen and would be left over the call page
      await captionPx(s);
      await expect(s.getByText('Call ended').first(), 'the call page says the call ended').toBeVisible({ timeout: 30000 });
      await expect(s.getByTestId('call-detail-turn').first(), 'the transcript is shown').toBeVisible();
      const callLog = s.getByRole('log', { name: 'Call transcript' });
      const log1 = await callLog.innerText();
      expect(log1, 'the card is frozen').toMatch(/frozen/i);
      for (const [what, v] of [['customer id', persona.id], ['PIN', persona.pin], ['last 4 digits', persona.last4]]) expect(squash(log1), `the ${what} is not in the transcript`).not.toContain(squash(v));
      await kase.shot(s, '08-call-detail');
      const fact = (p, label) => { const dt = p.locator('dt').filter({ hasText: new RegExp(`^${label}$`) }); return { dt, dd: dt.locator('xpath=following-sibling::dd[1]') }; };
      const ver = fact(s, 'Verification');
      await expect(ver.dd, 'the call page shows the verification tier').toContainText('voice_verified');
      await ns.point('sup-verified', together(ver.dt, ver.dd), { hold: 2000, pad: 2 });
      const cost = s.getByTestId('cost-total');
      if (await cost.isVisible()) { await cost.evaluate((el) => el.scrollIntoView({ block: 'center' })); await ns.point('sup-cost', s.getByRole('region', { name: 'LLM cost' }), { hold: 2500 }); }
      else console.log('no cost recorded yet: the sup-cost line is skipped');
      const actions = s.getByTestId('call-actions');
      await expect(actions, 'the actions panel is shown').toBeVisible({ timeout: 30000 });
      const arow = (a) => actions.locator(`[data-testid=call-actions-row][data-action=${a}]`);
      for (const a of ['request_freeze', 'confirm_freeze', 'freeze_card']) await expect(arow(a).and(s.locator('[data-outcome=done]')), `${a} is done`).toBeVisible();
      await actions.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); });
      await kase.shot(s, '09-call-actions');
      await ns.point('sup-freeze', together(arow('request_freeze'), arow('confirm_freeze'), arow('freeze_card')), { hold: 3000, pad: 1 });
      const path = s.getByRole('region', { name: 'Path', exact: true });
      await path.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); }); // 64 px: the heading stays below the console header
      await ns.point('sup-path', path, { hold: 1500 });
      const pathStep = (re) => s.getByTestId('call-detail-path-item').filter({ hasText: re }).first();
      await ns.point('sup-step-hand', pathStep(/handoff_lost_card/), { hold: 1000 });
      await ns.point('sup-step-freeze', pathStep(/freeze_confirm/), { hold: 1000 });
      const firstTurn = s.getByTestId('call-detail-turn').first();
      await expect(firstTurn, 'the transcript starts with the typed hello').toContainText(/hello/i);
      await callLog.evaluate((el) => { el.scrollTop = 0; el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); }); // from its first turn, never mid-turn
      await ns.point('sup-transcript', firstTurn, { hold: 2500 });
      const frozenTurn = s.getByTestId('call-detail-turn').filter({ hasText: /frozen/ }).filter({ hasText: /withheld/ }).first();
      await expect(frozenTurn, 'the assistant\'s frozen reply, with the card number withheld').toBeVisible();
      await frozenTurn.evaluate((el) => el.scrollIntoView({ block: 'center' })); // the whole turn in view: never lit mid-turn
      await ns.point('sup-withheld', frozenTurn, { hold: 3000 });

      // a cut, not the wall: the wall lists ended calls only while it stays open, and the call page was opened from it
      await card(s, { title: 'The second call', subtitle: 'The one verified on the keypad', tag: 'Demo data' }, { n: ns, say: 'sup-back' });
      await s.goto(`${CONSOLE}/wall/${callId2}`);
      await mark(s);
      await expect(s.getByTestId('call-detail-turn').first(), 'the second call\'s transcript is shown').toBeVisible({ timeout: 30000 });
      const log2 = await callLog.innerText();
      for (const [what, v] of [['customer id', persona.id], ['PIN', persona.pin], ['last 4 digits', persona.last4]]) expect(squash(log2), `the ${what} is not in the second transcript`).not.toContain(squash(v));
      const ver2 = fact(s, 'Verification');
      await expect(ver2.dd, 'the second call is strong verified').toContainText('strong_verified');
      await ns.point('sup-verified-2', together(ver2.dt, ver2.dd), { hold: 2000, pad: 2 });
      const refused = s.getByTestId('call-refusals');
      const voiceRows = refused.locator('[data-testid=call-refusals-row][data-action=voice_verify]');
      await expect(voiceRows.first(), 'the failed voice matches are listed as refused').toBeVisible({ timeout: 30000 });
      console.log(`refused voice matches listed: ${await voiceRows.count()}`);
      await refused.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); });
      await kase.shot(s, '10-refused');
      await ns.point('sup-refused', refused, { hold: 3000 });
      const tail = { title: 'Lost card by phone', subtitle: 'What this does not show: a stranger without the PIN, a recorded or cloned voice (there is no check for one), a replacement card, a lost-card chat moved to a call, memory from an earlier call, the audit log entry, a real bank. The voices are synthetic.', tag: 'Demo data' };
      await card(s, tail, { n: ns, say: ['limits', 'next'], keep: true }); // one end card, each line with its caption; the video ends on it
      await pause(s, 800);
    });
  } finally {
    if (!saved) await saveCallAudio(page, kase.dir).catch(() => {}); // a failed take still keeps its audio
    nc.write();
  }
});
