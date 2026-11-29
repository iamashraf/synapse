// Demo transfer-and-coach: narrated, three seats in turn, one phone call. Live only (it opens the caller page): DEMO_CONFIRM=1 is always required.
// Seat 1, demo-agent-1's desk: Away, Ready, the queued voice call offered, Accept, Join audio, Transfer to Specialists, "Transferred to Specialists.".
// Seat 2, demo-agent-2's desk (Specialists): the offer "Transferred from General", Accept, Join audio, "You are on the call.".
// Seat 3, demo-sup-1, loaded once at the call's page: Whisper to agent, Talk (the whisper is heard on the video), Stop monitoring, Take over,
// the call on the supervisor's own desk, Join audio, Hand back to AI, wrap-up, "You are offline".
// Offscreen, asserted, never narrated: the caller; agent 2's whisper banner (its page stays open on the call: closing it drops its audio).
// Agent 2's page loads first, so its mixer marker is the earliest; the seats still play in the order their n.marker() ran (agent, specialist,
// supervisor), and the mux cuts agent 2's seat to its own lines: --cut specialist=seat-specialist.. (see demos/transfer-and-coach/README.md).
// Seat 1 has no audio mixer (its marker is the black flash, taken once the call is queued); its microphone is silent. Seats 2 and 3 carry the mixer:
// agent 2's is its silent microphone and hears the whisper; the supervisor's records what the supervisor hears and is the microphone for Talk. Built from the old j3 and j4 specs (git show 85d2e387:e2e/demo/...).
// Nobody is verified: the "Talk to a person" line has no bank tools. Call ids are cut to dots plus 4 characters on the supervisor's page, as j4.
import { existsSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS, pickOption } from './lib.mjs';
import { MIXER_INIT, say, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, loadDurations, lineSeconds, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { statusButton, setStatus, offerField, logWrite } from './desk-common.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'transfer-and-coach';
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-person`;
const WAV_NAMES = ['person', 'sup-whisper'];
const RING_S = Number(process.env.DEMO_RING_S ?? 20); // general and specialists both ring 20 s (callstate demo seed)
const SUMMARY = 'The caller asked for a person.';
const PARTNER = 'demo-agent-2'; // Ready only for the transfer
const WHISPER_BANNER = 'A supervisor is whispering to you. The caller cannot hear it.';
// a silent microphone for a desk with no mixer: Chromium's fake device would beep into the call
const SILENT_MIC = `(() => { if (window.top !== window) return; const ctx = new AudioContext(); const d = ctx.createMediaStreamDestination(); const k = ctx.createConstantSource(); k.offset.value = 0; k.connect(d); k.start();
  navigator.mediaDevices.getUserMedia = async () => { await ctx.resume().catch(() => {}); return d.stream.clone(); }; })();`;
// the page-load cover (as j3/j4): the mixer's black sync marker is drawn when its recorder starts, the cover sits under it so the video never shows the bare page
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
// j4's id mask, unchanged: call ids cut to dots plus their last 4 characters as they enter the DOM, the short forms "Call ab12" and "Call ref AB12", customer ids to C, dots, last 2 digits
const ID_RE = '\\b[0-9a-f]{8,}\\b';
const SHORT_RE = '\\bCall ref [0-9A-Za-z]{4}\\b|\\bCall (?=[0-9A-Za-z]*\\d)[0-9A-Za-z]{4}\\b';
const CID_RE = '\\bC(?!1234\\b)\\d{4}\\b';
const MASK_IDS = `const mask = (t) => t.replace(new RegExp(${JSON.stringify(ID_RE)}, 'g'), (m) => '••••••••' + m.slice(-4)).replace(new RegExp(${JSON.stringify(SHORT_RE)}, 'g'), (m) => (m.startsWith('Call ref') ? 'Call ref' : 'Call') + ' ••••').replace(new RegExp(${JSON.stringify(CID_RE)}, 'g'), (m) => 'C••' + m.slice(-2));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
  for (const el of document.body.querySelectorAll('*')) {
    const kids = [...el.childNodes];
    if (kids.length < 2 || kids.some((c) => c.nodeType !== 3)) continue;
    const all = kids.map((c) => c.nodeValue).join(''), m = mask(all);
    if (m !== all) { kids[0].nodeValue = m; for (const c of kids.slice(1)) c.nodeValue = ''; }
  }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;
// 12 px status lines (desk notes, the monitor panel's caption and status) zoomed 1.25; a constructed sheet, in case the CSP blocks a <style> tag
const ZOOM = '.desk-offer .pill, .desk-active [role=status], .panel:has(.monitor-actions) .xs { zoom: 1.25 }';
const zoom = (p) => p.evaluate((css) => { const sh = new CSSStyleSheet(); sh.replaceSync(css); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; document.body.style.paddingBottom = '64px'; }, ZOOM);

test(`${ID} transfer and coach: a desk moves a call to Specialists, the supervisor whispers, takes it over and hands it back`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a phone call, spends model calls, takes two staff desks and takes over the call. Set DEMO_CONFIRM=1.');
  const wav = (name) => `${WAVS}/${name}.wav`;
  const missing = WAV_NAMES.filter((x) => !existsSync(wav(x)));
  if (missing.length) throw new Error(`missing WAVs: ${missing.join(', ')}. Run DEMO_SET=person scripts/demo_caller_wavs.sh "${WAVS}"`);
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const beat = (id) => lineSeconds(lines.find((l) => l.id === id), dur) + 1.5; // line + 1.1 s tail + 0.4 s fade
  // windows that lose the take: the offer's ring (offer to Accept), and the accept's 15 s media grace (Accept to Join audio)
  // (the clicks land actAt ms into their beats: Ready 1.2 s, Accept 1.2 s, Join 0.6 s, take-over confirm 4.2 s, the supervisor's Join 3 s)
  // agent 2's offer rings from the transfer click (2 s into transfer-pick) through 'transferred', its narrated card and 'spec-offer' to Accept (1.2 s in)
  const ring = beat('ready') - 1.2 + beat('offer') + 1.2, grace = beat('accept') - 1.2 + 0.6, taker = beat('takeover-confirm') - 4.2 + 3 + 3; // + 3 s: the jump to the desk
  const ring2 = beat('transfer-pick') - 2 + beat('transferred') + beat('seat-specialist') + 1 + beat('spec-offer') + 1.2, grace2 = beat('spec-accept') - 1.2 + 0.6; // + 1 s: the card draw
  if (ring > RING_S - 2) throw new Error(`Ready to Accept needs ${ring.toFixed(1)} s and the ring is ${RING_S} s: shorten the lines`);
  if (ring2 > RING_S - 2) throw new Error(`the transfer to agent 2's Accept needs ${ring2.toFixed(1)} s and the ring is ${RING_S} s: shorten the lines`);
  if (Math.max(grace, grace2) > 15 - 2) throw new Error(`Accept to Join audio needs ${Math.max(grace, grace2).toFixed(1)} s, over the 15 s media grace`);
  if (taker > 20 - 2) throw new Error(`the take-over to Join audio needs ${taker.toFixed(1)} s, over the 20 s grace of a voice take-over (ADR 0098 point 8)`);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band
  const chapter2 = { num: 2, title: 'Take the transfer', subtitle: 'A Specialists agent\'s screen' };

  const api = await kase.open('sup-api'); // offscreen, never navigated: the supervisor's API reads before seat 2 opens
  const one = await kase.open('agent', { initScript: SILENT_MIC }); // seat 1: its marker is taken once the call is queued (the video before it is cut)
  const two = await kase.open('specialist', { initScript: MIXER_INIT }); // seat 2: demo-agent-2; the mixer is its silent mic and hears the whisper
  const caller = (await kase.open('caller', { initScript: MIXER_INIT })).page; // offscreen: the phone call
  const d1 = one.page, d2 = two.page;
  for (const pg of [d1, d2, caller]) pg.setDefaultTimeout(30000); // no action may hang the take (a hang past the test's timeout skips `finally`)
  const n1 = narrator(kase, lines, { page: d1, seat: 'agent', ...opts }); // throws here, before any contact starts, if the clips are missing
  const n2 = narrator(kase, lines, { page: d2, seat: 'specialist', ...opts });
  const read = (path) => getJson(api.context, CONSOLE, path);
  let sup = null, s = null, ns = null, callId = null, saved = 0, done = false;
  const btn = (p, name) => p.getByRole('button', { name, exact: true });
  // a desk: save a wrap-up if one is open (after a take-over the old owner's save may answer 409, ADR 0098 point 7), then Offline, proven
  const deskSettle = async (p) => {
    if (!p || p.isClosed()) return;
    if (!p.url().includes('/desk')) await p.goto(`${CONSOLE}/desk`); else await p.reload();
    await expect(p.getByRole('heading', { name: 'Agent desk' })).toBeVisible({ timeout: 30000 });
    await btn(p, 'Hand back to AI').click({ timeout: 2000 }).catch(() => {});
    if (await btn(p, 'Save wrap-up').waitFor({ state: 'visible', timeout: 3000 }).then(() => true, () => false)) {
      const combo = p.getByRole('combobox', { name: 'How did it end' });
      if (await combo.count()) await pickOption(p, combo, 'resolved'); // a transfer's wrap-up has no choice
      await btn(p, 'Save wrap-up').click();
      await expect(btn(p, 'Save wrap-up')).toHaveCount(0, { timeout: 15000 }).catch(() => logWrite(kase.dir, 'a wrap-up save was refused; status set by the header toggle'));
    }
    if (await statusButton(p, 'Offline').getAttribute('aria-pressed') !== 'true') await statusButton(p, 'Offline').click();
    await expect(statusButton(p, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
  };
  const offlineAtStart = async (p) => {
    await p.goto(`${CONSOLE}/desk`);
    await expect(p.getByRole('heading', { name: 'Agent desk' })).toBeVisible({ timeout: 30000 });
    await expect(p.getByTestId('desk-offer'), 'no offer on the desk').toHaveCount(0, { timeout: 15000 });
    if (await statusButton(p, 'Offline').getAttribute('aria-pressed') !== 'true') await setStatus(p, kase.dir, 'Offline');
  };
  const idsHidden = async (where) => {
    const text = await s.evaluate(() => document.body.innerText);
    expect(text.match(new RegExp(ID_RE)) ?? text.match(new RegExp(SHORT_RE)) ?? text.match(new RegExp(CID_RE)), `no call or customer id on screen (${where})`).toBeNull();
  };

  try {
    // preflight: an empty stack, so every row, offer and alert is this take's
    await signIn(api.context, 'supervisor');
    expect(await liveIds(api.context, CONSOLE), 'no live call on the stack').toEqual([]);
    const q0 = await read('/api/queue/overview');
    expect(q0.waiting, 'nobody waiting in the queue').toEqual([]);
    expect(q0.agents.filter((a) => a.presence === 'ready'), 'no agent Ready').toEqual([]);
    await signIn(one.context, 'agent');
    await offlineAtStart(d1);
    await setStatus(d1, kase.dir, 'Away', 'Break'); // signed in, not Ready: the call queues (with every agent Offline it would be refused)
    await signIn(two.context, PARTNER);
    await offlineAtStart(d2); // its only page load: one mixer marker on its video
    await zoom(d2);
    await demoTag(d2);

    // off camera: the caller phones the "Talk to a person" line and asks for a person; the call queues
    const before = await liveIds(api.context, CONSOLE);
    await caller.goto(CALLER);
    const tab = caller.getByRole('tab', { name: 'Call us' }); // tabs exist only on narrow viewports
    if (await tab.count()) await tab.click();
    await caller.getByRole('radio', { name: /Talk to a person/ }).check();
    await caller.getByRole('button', { name: 'Call us', exact: true }).click();
    await expect(caller.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
    await waitAgentTurn(caller, 0); // the fixed greeting
    const { start } = await say(caller, wav('person'), 'person');
    await waitAgentTurn(caller, start); // the assistant says it is getting a person
    callId = await newLiveCall(api.context, CONSOLE, before);
    await expect.poll(async () => (await read('/api/queue/overview')).waiting.length, { message: 'the call is queued', timeout: 60000, intervals: [1000] }).toBe(1);
    logWrite(kase.dir, 'one phone call to the person line, queued');

    await zoom(d1);
    await demoTag(d1);
    await n1.marker(); // seat 1 starts here
    await n2.marker(); // agent 2's mixer marker (its page load, earlier): taken second, so its seat plays second
    await test.step('open', async () => {
      await card(d1, { title: 'Transfer and coach', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n: n1, say: ['title'] });
      expect(await d1.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
    });

    await test.step('1 the desk transfers the call', async () => {
      await chapterCard(d1, n1, { num: 1, title: 'Move the call', subtitle: 'An agent\'s screen' }, { ms: 2400 });
      const why = d1.getByTestId('desk-away-reason');
      await expect(why).toHaveText('Away: Break');
      await n1.point('seat-desk', why, { hold: 1200, pad: 4 });
      const offer = d1.getByRole('group', { name: 'Voice call offer' });
      await n1.show('ready', statusButton(d1, 'Ready'), () => statusButton(d1, 'Ready').click(), { actAt: 1200, hold: 800 });
      await expect(offer, 'the queued call is offered').toBeVisible({ timeout: 30000 });
      expect(await offerField(offer, 'Summary'), 'the summary the narration names').toBe(SUMMARY);
      await n1.point('offer', offer.locator('dt', { hasText: /^Summary$/ }).locator('xpath=following-sibling::dd[1]'), { hold: 1000, pad: 2 });
      const yes = offer.getByRole('button', { name: 'Accept' });
      await n1.show('accept', yes, async () => { await clearPointer(d1); await yes.click(); }, { actAt: 1200, hold: 500 });
      const active = d1.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      const join = active.getByRole('button', { name: 'Join audio' }); // at once: an accepted call with no audio goes back to the queue
      await n1.show('join', join, async () => { await clearPointer(d1); await join.click(); }, { actAt: 600, hold: 500 });
      const onCall = active.getByText('You are on the call.', { exact: true });
      await expect(onCall).toBeVisible({ timeout: 15000 });
      logWrite(kase.dir, 'demo-agent-1 accepted the call and joined the audio');
      const ready2 = setStatus(d2, kase.dir, 'Ready'); // offscreen: someone Ready, or Specialists reads "Nobody ready" and cannot be picked
      ready2.catch(() => {}); // awaited below
      await kase.shot(d1, '01-on-call');
      await n1.point('on-call', onCall, { hold: 1200, pad: 4 });
      await ready2;
      // agent 2's chapter card, drawn now and kept: the cross-fade into seat 2 shows it, not the offer ringing under it. After Ready: the card takes the clicks
      await card(d2, chapter2, { ms: 0, keep: true });
      const transfer = d1.getByTestId('desk-transfer');
      await n1.show('transfer', transfer, async () => { await clearPointer(d1); await transfer.click(); }, { actAt: 2600, hold: 600 });
      const dialog = d1.getByRole('dialog', { name: 'Transfer to another queue' });
      await expect(dialog.getByText('The customer waits in the new queue. You move to wrap-up.')).toBeVisible();
      await n1.point('transfer-dialog', dialog, { hold: 1200 });
      const option = dialog.getByRole('radio', { name: /^Specialists\b/ });
      await expect(option, 'Specialists can be picked').not.toHaveAttribute('aria-disabled', 'true', { timeout: 15000 });
      await n1.show('transfer-pick', option, async () => { await option.check(); await pause(d1, 900); await clearPointer(d1); await btn(dialog, 'Transfer').click(); }, { actAt: 2000, hold: 600 });
      const moved = d1.getByTestId('desk-wrapup-transferred');
      await expect(moved).toHaveText('Transferred to Specialists.', { timeout: 30000 });
      logWrite(kase.dir, 'the call transferred to Specialists');
      await kase.shot(d1, '02-transferred');
      await n1.point('transferred', moved, { hold: 1500, pad: 4 });
    });

    // seat 2: demo-agent-2's desk, already Ready (offer ringing since the transfer click: ring2 above)
    await test.step('2 the Specialists desk takes the call', async () => {
      await chapterCard(d2, n2, chapter2, { say: 'seat-specialist' });
      const o2 = d2.getByRole('group', { name: 'Voice call offer' });
      await expect(o2, 'the transferred call is offered to the Specialists agent').toBeVisible({ timeout: 15000 });
      const from = o2.getByText('Transferred from General', { exact: false }).first();
      await expect(from).toBeVisible();
      expect(await offerField(o2, 'Trigger')).toBe('Transferred');
      await n2.point('spec-offer', from, { hold: 1000, pad: 4 });
      const yes2 = o2.getByRole('button', { name: 'Accept' });
      await n2.show('spec-accept', yes2, async () => { await clearPointer(d2); await yes2.click(); }, { actAt: 1200, hold: 500 });
      const join2 = d2.getByTestId('desk-active').getByRole('button', { name: 'Join audio' }); // at once: the 15 s media grace
      await n2.show('spec-join', join2, async () => { await clearPointer(d2); await join2.click(); }, { actAt: 600, hold: 500 });
      const onCall2 = d2.getByTestId('desk-active').getByText('You are on the call.', { exact: true }); // scoped: the caption has the same text
      await expect(onCall2).toBeVisible({ timeout: 15000 });
      logWrite(kase.dir, `${PARTNER} took the transferred call and joined the audio`);
      await kase.shot(d2, '03-specialist-on-call');
      await n2.point('spec-on-call', onCall2, { hold: 1200, pad: 4 });
      await clearPointer(d2, { remove: true }); // the page stays open on the call; the mux ends this seat after its last line
      // seat 1's context closes only now (a video finalises for seconds, so not inside agent 2's ring); the mux already ended that seat after its last line.
      // Its wrap-up is saved by a fresh page in `finally` (a late save is kept: ADR 0090)
      await one.context.close();
    });

    // seat 3: the supervisor, loaded once at the call's page
    sup = await kase.open('supervisor', { initScript: MIXER_INIT + COVER + MASK_IDS });
    s = sup.page;
    s.setDefaultTimeout(30000);
    ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
    await signIn(sup.context, 'supervisor');
    await s.goto(`${CONSOLE}/wall/${callId}`);
    await expect(s.getByTestId('call-detail')).toBeVisible({ timeout: 30000 });
    await zoom(s);
    await demoTag(s);
    await ns.marker(); // the mixer's own marker (its recorder start)

    await test.step('3 the supervisor coaches, then takes over', async () => {
      await chapterCard(s, ns, { num: 3, title: 'Coach, then take over', subtitle: 'The supervisor\'s screen' }, { say: 'seat-sup' });
      await idsHidden('call page');
      const panel = s.getByRole('region', { name: 'Monitor this call' });
      const status = panel.locator('span[role="status"]'); // the panel's own status line
      const stop = btn(panel, 'Stop monitoring');
      const whisper = panel.getByRole('button', { name: /^Whisper to agent/ });
      await ns.show('whisper', whisper, async () => { await clearPointer(s); await whisper.click(); }, { actAt: 3000, hold: 800 });
      await expect(status).toHaveText('Whisper is open. Your microphone is off until you press Talk.', { timeout: 30000 });
      logWrite(kase.dir, 'supervisor whisper started (audited by the server)');
      await ns.point('whisper-open', status, { hold: 1200, pad: 4 });
      await expect(d2.getByText(WHISPER_BANNER), 'the Specialists desk shows the whisper banner').toBeVisible({ timeout: 45000 }); // after the beat: asserted, not narrated
      const talk = btn(panel, 'Talk');
      await ns.show('talk', talk, async () => { await clearPointer(s); await talk.click(); }, { actAt: 1000, hold: 600 });
      await expect(talk).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
      await expect(status).toHaveText('You are talking to the agent only.');
      await kase.shot(s, '03-talking');
      await ns.point('talking', status, { hold: 800, pad: 4 });
      const w = await say(s, wav('sup-whisper'), 'sup-whisper'); // heard on the video: the mixer records the supervisor's own voice
      await pause(s, 1500);
      expect(await d2.evaluate((t) => window.__mix.lastLoud > t, w.start), 'the agent heard the whisper').toBe(true);
      expect(await caller.evaluate(([a, b]) => !(window.__mix.lastLoud > a && window.__mix.lastLoud < b + 1500), [w.start, w.end]), 'the caller did not hear the whisper').toBe(true);
      await ns.show('stop', stop, async () => { await clearPointer(s); await stop.click(); }, { actAt: 500, hold: 600 });
      await expect(panel.getByRole('button', { name: /^Listen in/ })).toBeVisible({ timeout: 15000 });

      const takePanel = s.getByRole('region', { name: 'Take over this call' }).or(s.locator('.panel').filter({ has: s.getByRole('heading', { name: 'Take over this call' }) })).first();
      const take = takePanel.getByRole('button', { name: 'Take over' });
      await ns.show('takeover-press', take, async () => { await clearPointer(s); await take.click(); }, { actAt: 3000, hold: 600 });
      const dialog = s.getByRole('dialog', { name: 'Take over this call' }).or(s.getByRole('alertdialog', { name: 'Take over this call' }));
      await expect(dialog.getByText('The agent on this call goes to wrap-up and you take the call on your desk.', { exact: false })).toBeVisible();
      await ns.show('takeover-confirm', dialog, async () => { await clearPointer(s); await btn(dialog, 'Take over').click(); }, { actAt: 4200, hold: 600 }); // read first, then confirm
      await expect(s).toHaveURL(new RegExp(`/desk/call/${callId}$`), { timeout: 30000 }); // a router navigation: the page is not reloaded
      expect(await s.evaluate(() => window.__mix?.t0 ?? 0), 'the mixer still runs (no reload)').toBeGreaterThan(0);
      logWrite(kase.dir, 'the supervisor took over the call');
      const active = s.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      await idsHidden('supervisor desk');
      const join = active.getByRole('button', { name: 'Join audio' }); // next: a voice taker has 20 s to join, or the call goes back to the AI
      await ns.show('sup-join', join, async () => { await clearPointer(s); await join.click(); }, { actAt: 3000, hold: 500 });
      const onCall = active.getByText('You are on the call.', { exact: true });
      await expect(onCall).toBeVisible({ timeout: 15000 });
      await kase.shot(s, '04-taken-over');
      await ns.point('sup-on-call', onCall, { hold: 1200, pad: 4 });
      const back = btn(s, 'Hand back to AI');
      await ns.show('hand-back', back, async () => { await clearPointer(s); await back.click(); }, { actAt: 2200, hold: 600 });
      const wrap = s.getByRole('combobox', { name: 'How did it end' });
      await expect(btn(s, 'Save wrap-up')).toBeVisible({ timeout: 30000 });
      await ns.show('wrapup', wrap, async () => { await pickOption(s, wrap, 'resolved'); await pause(s, 900); await clearPointer(s); await btn(s, 'Save wrap-up').click(); }, { actAt: 1500, hold: 800 });
      const offline = s.locator('main').getByText('You are offline');
      await expect(offline, 'a taker ends Offline (ADR 0098 point 9)').toBeVisible({ timeout: 30000 });
      logWrite(kase.dir, 'the supervisor handed the call back to the AI and saved the wrap-up');
      await ns.point('offline', offline, { hold: 1500 });
      done = true;
    });

    await test.step('close', async () => {
      await card(s, { title: 'Try it', subtitle: 'Desk for two agents, Live wall for a supervisor.', tag: 'Demo data' }, { n: ns, say: ['next'], keep: true });
      await pause(s, 800);
      saved = await saveCallAudio(s, kase.dir, 'call-audio-sup'); // last: the mux lays the narrator over this track, so it must span the whole seat
      expect(saved, 'the supervisor call audio was recorded').toBeGreaterThan(10000);
      await sup.context.close(); // the seat's video ends on the end card, not on the cleanup below
    });
  } finally {
    writeCueLog(kase.dir, log);
    if (s && !s.isClosed() && !saved) await saveCallAudio(s, kase.dir, 'call-audio-sup').catch(() => {}); // a failed take still keeps its audio
    await saveCallAudio(caller, kase.dir, 'call-audio-caller').catch(() => {}); // for review only
    await caller.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 2000 }).catch(() => {});
    // every desk on its own, each proven Offline: one failure must not leave another Ready
    await deskSettle(d2).catch((e) => console.log(`${PARTNER} cleanup: ${e.message}`));
    const after = await kase.open('agent-after'); // seat 1's page is closed: a fresh one restores its wrap-up
    after.page.setDefaultTimeout(30000);
    await signIn(after.context, 'agent').then(() => deskSettle(after.page)).catch((e) => console.log(`agent cleanup: ${e.message}`));
    if (s && !s.isClosed() && !done && s.url().includes('/desk')) await deskSettle(s).catch((e) => console.log(`supervisor cleanup: ${e.message}`)); // only if the take stopped on the desk
  }
});
