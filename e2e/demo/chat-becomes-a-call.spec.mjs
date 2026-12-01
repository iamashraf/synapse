// Demo chat-becomes-a-call, narrated, three seats in turn. Storyboard and owner steps: demos/chat-becomes-a-call/README.md.
// 1 customer (caller page): chat on "Balance and recent activity", the private Customer ID field opens, Call instead, the ID said by voice
//   (the enrolled synthetic voice), "confirmed it is you", "Partly verified".
// 2 desk (demo-agent-1): Ready, the caller asks for a person (offscreen, under a wait line), the voice call offer with its Summary and
//   "verified: voice" badge, Accept, Join audio, both people talk.
// 3 supervisor (demo-sup-1): the wall row (Type "Chat and call"), the call page (voice_verified, the typed chat in the transcript),
//   Listen in, both people heard, Stop monitoring.
// Each seat is one page load: a mixer page's sync marker is its recorder start (narrate.mjs marker()), and the mux syncs on the first
// black marker of each video, so the desk and supervisor contexts are opened only when their seat starts.
// No card is frozen: the balance line has no freeze tool, and nothing asks for one. Spends model calls; takes the agent desk (ends Offline).
// Refuses without DEMO_CONFIRM=1. Live only: the caller page has no fixture for a voice call.
// WAVs: DEMO_WAVS (default $DEMO_OUT/wav-voice, scripts/demo_caller_wavs.sh: needs `id`) and DEMO_WAVS_PERSON (default $DEMO_OUT/wav-person,
// DEMO_SET=person: needs person, reason, thanks, staff-hello, staff-help). Both caller sets use the enrolled voice (am_michael).
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/chat-becomes-a-call.spec.mjs
// Persona values (customer id, PIN, last 4) are read at run time from the seeded callers file; never hard-coded or logged.
import { readFileSync, existsSync } from 'node:fs';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS, pickOption } from './lib.mjs';
import { MIXER_INIT, say as mixSay, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { keypadPersona } from './persona.mjs';
import { narrator, loadLines, loadDurations, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { statusButton, setStatus, offerField, endCallerChat, logWrite } from './desk-common.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'chat-becomes-a-call';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Ana Demo'; // C2001, the only enrolled caller
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-voice`;
const PERSON_WAVS = process.env.DEMO_WAVS_PERSON ?? `${ARTIFACTS}/wav-person`;
const NEED = [[WAVS, 'id'], ...['person', 'reason', 'thanks', 'staff-hello', 'staff-help'].map((n) => [PERSON_WAVS, n])];
const RING_S = Number(process.env.DEMO_RING_S ?? 20); // an offer not answered in time sets the agent Away (missed offer): the take is lost
const IDLE_MS = Number(process.env.DEMO_IDLE_MS ?? 25000); // a narrated line starts only if it ends before the assistant's idle prompt
const ASK = 'What is my balance, please?';
const SUMMARY = 'The caller asked for a person.'; // person_note in synapse/callstate/staff_escalation.py, when the worker sends no attachment
const squash = (s) => s.toLowerCase().replace(/[^a-z0-9]/g, '');

// the page-load cover (as j2/j4): the mixer's black marker is drawn when its recorder starts; the cover under it hides the bare page until the first card
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
// the call panel lists the browser's virtual test devices: shown as "Test microphone" / "Test speaker" (j2)
const RELABEL = `const fix = () => { if (!document.body) return; const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); for (let n = w.nextNode(); n; n = w.nextNode()) { const v = n.nodeValue.replace('Fake Default Audio Input', 'Test microphone').replace('Fake Default Audio Output', 'Test speaker'); if (v !== n.nodeValue) n.nodeValue = v; } }; new MutationObserver(fix).observe(document, { childList: true, subtree: true, characterData: true });`;
// console pages: call ids cut to dots plus 4 characters, customer ids to C, dots and 2 digits, as they enter the DOM (j4's mask, recorded)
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

// several locators as one spotlight target (their bounding box together), as j2
const together = (...locs) => ({
  scrollIntoViewIfNeeded: () => locs[0].scrollIntoViewIfNeeded(),
  async boundingBox() {
    const bs = (await Promise.all(locs.map((l) => l.boundingBox()))).filter(Boolean);
    const x = Math.min(...bs.map((b) => b.x)), y = Math.min(...bs.map((b) => b.y));
    return { x, y, width: Math.max(...bs.map((b) => b.x + b.width)) - x, height: Math.max(...bs.map((b) => b.y + b.height)) - y };
  },
});

test(`${ID} a chat becomes a call: chat, Call instead, voice check, desk offer with summary, supervisor listens in`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places a live chat and call, spends model calls and takes the agent desk. Set DEMO_CONFIRM=1.');
  const persona = keypadPersona(readFileSync(CALLERS, 'utf8'), PERSONA);
  const missing = NEED.map(([d, n]) => `${d}/${n}.wav`).filter((f) => !existsSync(f));
  if (missing.length) throw new Error(`missing caller WAVs: ${missing.join(', ')}. Run scripts/demo_caller_wavs.sh (and DEMO_SET=person) first`);
  const wav = (name) => `${WAVS}/${name}.wav`, pwav = (name) => `${PERSON_WAVS}/${name}.wav`;
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const tail = 1.5; // tailMs 1100 plus the 0.4 s spotlight fade
  // worst case: the offer lands as a wait line starts, then its three beats run inside the ring
  const need = ['offer', 'offer-badge', 'accept'].reduce((t, id) => t + dur[id] + tail, 2 + Math.max(dur['wait-offer'], dur['wait-more']) + tail);
  if (need > RING_S - 2) throw new Error(`the offer beats need ${need.toFixed(1)} s and the ring is ${RING_S} s: shorten the lines or raise the general queue's ring time`);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band

  const api = await request.newContext(); // the console API as supervisor: call ids and transcripts, never shown or logged
  const apiCtx = { request: api };
  await signIn(apiCtx, 'supervisor');
  // preflight: every new row, offer and voice on the wall must be this take's
  expect(await liveIds(apiCtx, CONSOLE), 'no live call on the stack').toEqual([]);
  const q0 = await getJson(apiCtx, CONSOLE, '/api/queue/overview');
  expect(q0.waiting, 'nobody waiting in the queue').toEqual([]);
  expect(q0.agents.filter((a) => a.presence === 'ready'), 'no agent Ready (the offer must reach the demo desk)').toEqual([]);

  const cust = await kase.open('customer', { initScript: MIXER_INIT + COVER + RELABEL });
  const page = cust.page;
  page.setDefaultTimeout(30000); // no action may hang the take past `finally`
  const nc = narrator(kase, lines, { page, seat: 'customer', ...opts });
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); }; // the Demo data tag for the whole video
  const centre = (loc) => loc.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  const status = page.getByRole('status', { name: 'Verification status' });
  const chat = page.getByRole('region', { name: 'Chat with us' });
  const callPanel = page.getByRole('region', { name: 'Call us' });
  const lineRadio = page.getByRole('radio', { name: /^Balance and recent activity/ });
  const lineLabel = lineRadio.locator('xpath=ancestor::label[1]');
  const composer = page.locator('#msg').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
  const secretForm = page.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');

  // during the call the narrator speaks only in a quiet window that ends before the assistant's idle prompt (j2's room())
  const room = (id, extra = 1800) => page.waitForFunction(([needMs, idle]) => { const q = window.__mix.quietMs(); return q === -1 || (q >= 1500 && (q + needMs <= idle || q > idle + 5000 || needMs > idle - 1500)); }, [dur[id] * 1000 + extra, IDLE_MS], { polling: 150, timeout: 180000 });
  const call = {
    point: async (id, ...a) => { await room(id); return nc.point(id, ...a); },
    say: async (id, o) => { await room(id, 600); return nc.say(id, o); },
  };
  let callId = '';
  const transcript = async () => (await getJson(apiCtx, CONSOLE, `/api/calls/${callId}`)).transcript;
  const agentText = (t, from) => t.slice(from).filter((x) => x.who === 'agent').map((x) => x.text).join(' ');
  const said = async (re, from, what) => { // the assistant's words after turn `from` match `re`
    await expect.poll(async () => re.test(agentText(await transcript(), from)), { message: what, timeout: 60000, intervals: [1500] }).toBe(true);
  };
  const listen = async (end, label) => { // the assistant's reply starts after `end` and finishes (1.5 s quiet)
    await page.waitForFunction((since) => window.__mix.lastLoud > since, end, { timeout: 120000, polling: 150 });
    await waitAgentTurn(page, end);
    console.log(`${label}: the assistant answered`);
  };
  // one person speaks a WAV on their page; resolves when the other page has heard a reply and gone quiet
  const speak = async (from, to, file, tag) => { const { start } = await mixSay(from, file, tag); await waitAgentTurn(to, start); };
  const quietOn = (p) => p.waitForFunction(() => { const q = window.__mix.quietMs(); return q === -1 || q >= 1500; }, null, { polling: 150, timeout: 60000 });

  let desk = null, s = null, ch = 0;
  const saved = {};
  const save = async (p, name) => { if (p && !saved[name]) saved[name] = await saveCallAudio(p, kase.dir, name); return saved[name]; };
  try {
    await page.goto(CALLER); // no zoom: the page is read at its own size
    await page.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; }); // constructed sheet: the page's CSP blocks <style>
    await mark(page);
    const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports; at 1280 both panels show
    if (await tab.isVisible()) await tab.click();
    await expect(chat).toBeVisible({ timeout: 30000 });
    await page.bringToFront();
    await nc.marker();

    await test.step('open', async () => {
      await card(page, { title: 'A chat becomes a call', subtitle: 'The customer types, then talks. A person answers, a supervisor listens.', tag: 'Demo data' }, { n: nc, say: 'cold-1' });
      expect(await page.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
      await card(page, { title: 'Chat becomes a call', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: ['title', 'voice'] });
      await expect(status.getByText('Not yet verified')).toBeVisible();
    });

    await test.step('1 start in chat', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'Start in chat', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await expect(lineRadio, 'the balance line is offered').toBeVisible();
      await nc.show('line', lineLabel, () => lineRadio.check(), { actAt: 1500, hold: 1000, pad: 4 }); // the line radio also sets the chat's line
      await expect(lineRadio).toBeChecked();
      const before = await liveIds(apiCtx, CONSOLE);
      await nc.show('ask-balance', composer, async () => { await page.locator('#msg').click(); await page.locator('#msg').pressSequentially(ASK, { delay: 60 }); }, { hold: 600 });
      await page.keyboard.press('Enter');
      await expect(chat.locator('.msg.me .b').first()).toHaveText(ASK);
      callId = await newLiveCall(apiCtx, CONSOLE, before); // the chat's record: the call that follows keeps it
      const w = await nc.say('wait-chat', { wait: false });
      await expect(page.getByLabel('Customer ID', { exact: true }), 'the assistant opens the private Customer ID field (the voice check after Call instead needs a check that has begun)').toBeVisible({ timeout: 120000 });
      await expect(page.locator('.typing')).toHaveCount(0, { timeout: 120000 });
      await w.done();
      await nc.point('chat-id', secretForm, { hold: 1500 });
    });

    let m1 = 0;
    await test.step('2 move to a call', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'Move to a call', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      m1 = (await transcript()).length;
      const instead = chat.locator('header').getByRole('button', { name: 'Call instead' });
      await nc.show('call-instead', instead, async () => { await instead.click(); await clearPointer(page); }, { actAt: 2400, hold: 300 });
      await expect(callPanel.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
      await expect(page.locator('#secret'), 'no private chat field during the call').toBeHidden({ timeout: 15000 });
      expect.soft((await getJson(apiCtx, CONSOLE, `/api/calls/${callId}`)).channel, 'the chat became chat and voice on the same record').toBe('chat+voice');
      const kept = callPanel.getByText('Your chat is kept. You will not need to repeat yourself.');
      await expect(kept, 'the call panel says the chat is kept').toBeVisible();
      await centre(kept);
      await call.point('kept', kept, { hold: 2500 });
      await said(/customer\s*I\s*D/i, m1, 'the assistant asks for the Customer ID by voice after the switch');
      await call.say('ask-id');
      await call.say('say-id');
      const m2 = (await transcript()).length;
      const { end } = await mixSay(page, wav('id'), 'id'); // tagged "id": muted in the published audio (--mute-tag id)
      await nc.clearCaption(); // the "muted" caption is up only while the ID is spoken
      await listen(end, 'id');
      await said(/confirmed it is you/i, m2, 'the voice matched the enrolled voiceprint');
      await expect(page.getByRole('group', { name: 'Enter your PIN on this keypad' }), 'no keypad on a voice match').toBeHidden();
      expect(squash(await page.locator('body').innerText()), 'the caller page does not show the spoken ID').not.toContain(squash(persona.id));
      await expect(status.locator('.pill', { hasText: 'Partly verified' }), 'the caller page shows the voice match').toBeVisible({ timeout: 30000 });
      await expect(page.getByText(/^Your voice matches\./), 'the line next to the pill (a sibling of the status, not inside it)').toBeVisible();
      await kase.shot(page, '01-partly-verified');
      await centre(status);
      await call.point('partly', status.locator('xpath=..'), { hold: 2000 }); // the pill and "Your voice matches." next to it
      await card(page, { title: 'Next: the agent\'s desk', tag: 'Demo data' }, { ms: 1500, keep: true }); // a still end: mpdecimate drops the frames after it, so the seat ends here
      expect(await save(page, 'call-audio-customer'), 'the customer audio was recorded').toBeGreaterThan(10000); // the mic keeps working for the later lines
    });

    await test.step('3 a person takes the call', async () => {
      const staff = await kase.open('desk', { initScript: MIXER_INIT + COVER + MASK_IDS });
      desk = staff.page;
      desk.setDefaultTimeout(30000);
      await signIn(staff.context, 'agent');
      await desk.goto(`${CONSOLE}/desk`); // the only load of this seat: its recorder start is the seat's marker
      await expect(desk.getByRole('heading', { name: 'Agent desk' })).toBeVisible();
      await expect(desk.getByTestId('desk-offer'), 'no offer on the desk').toHaveCount(0, { timeout: 15000 });
      await desk.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.desk-offer .pill, .desk-active [role=status] { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
      await mark(desk);
      await desk.bringToFront();
      const nd = narrator(kase, lines, { page: desk, seat: 'desk', ...opts });
      await nd.marker();
      await chapterCard(desk, nd, { num: ++ch, title: 'A person takes the call', subtitle: 'The agent\'s desk. A different seat.' }, { ms: 2000 });
      const ready = statusButton(desk, 'Ready');
      await nd.show('desk-ready', ready, () => ready.click(), { actAt: 1000, hold: 800 });
      await expect(ready, 'the agent is Ready').toHaveAttribute('aria-pressed', 'true');
      logWrite(kase.dir, 'demo-agent-1 set Ready');
      const empty = desk.getByText('No one is waiting for you');
      await expect(empty).toBeVisible();
      // offscreen, not narrated: the caller asks for a person in a quiet moment of the call; the assistant hands over (handoff_human)
      const asking = (async () => { await quietOn(page); await speak(page, page, pwav('person'), 'person'); })();
      asking.catch(() => {}); // awaited below
      await nd.point('wait-offer', empty, { hold: 1000 });
      const offer = desk.getByRole('group', { name: 'Voice call offer' });
      if (!(await offer.waitFor({ timeout: 6000 }).then(() => true, () => false))) await nd.say('wait-more');
      await expect(offer, 'the call is offered on the desk').toBeVisible({ timeout: 120000 });
      expect(await offerField(offer, 'Summary'), 'the summary the narration names').toBe(SUMMARY);
      const badge = offer.getByText('verified: voice', { exact: true });
      await expect(badge, 'the badge says verified: voice').toBeVisible();
      await kase.shot(desk, '02-offer');
      await nd.point('offer', offer.locator('dt', { hasText: /^Summary$/ }).locator('xpath=following-sibling::dd[1]'), { hold: 1200 });
      await nd.point('offer-badge', badge, { hold: 1200 });
      const accept = offer.getByRole('button', { name: 'Accept' });
      await nd.show('accept', accept, async () => { await clearPointer(desk); await accept.click(); }, { actAt: 900, hold: 300 });
      const active = desk.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      const join = active.getByRole('button', { name: 'Join audio' }); // at once: an accepted call with no audio goes back to the queue after 15 s
      await nd.show('join', join, async () => { await clearPointer(desk); await join.click(); }, { actAt: 700, hold: 300 });
      const joined = desk.getByText('You are on the call.');
      await expect(joined, 'the agent is on the call').toBeVisible({ timeout: 15000 });
      logWrite(kase.dir, 'the voice call accepted and joined on the desk');
      await asking;
      await kase.shot(desk, '03-on-call');
      await quietOn(desk); await nd.say('desk-talk');
      await speak(desk, page, pwav('staff-hello'), 'staff-hello');
      await speak(page, desk, pwav('reason'), 'reason');
      expect(await desk.evaluate(() => window.__mix.heardMs), 'the agent heard the caller').toBeGreaterThan(1000);
      await card(desk, { title: 'Next: the supervisor', tag: 'Demo data' }, { ms: 1500, keep: true }); // a still end, as the customer seat
      expect(await save(desk, 'call-audio-desk'), 'the desk audio was recorded').toBeGreaterThan(10000);
    });

    await test.step('4 a supervisor listens in', async () => {
      const sup = await kase.open('supervisor', { initScript: MIXER_INIT + COVER + MASK_IDS });
      s = sup.page;
      s.setDefaultTimeout(30000);
      await signIn(sup.context, 'supervisor');
      await s.goto(`${CONSOLE}/wall`); // the only load of this seat; the call page is reached by a click
      await expect(s.getByRole('heading', { name: 'Floor', level: 1 })).toBeVisible();
      await s.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.panel:has(.monitor-actions) .xs { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
      await mark(s);
      await s.bringToFront();
      const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
      await ns.marker();
      await chapterCard(s, ns, { num: ++ch, title: 'A supervisor listens in', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      const row = s.locator(`[data-testid="wall-row"][data-call-id="${callId}"]`);
      await expect(row, 'the call is on the wall').toBeVisible({ timeout: 30000 });
      await expect(row, 'the wall row says Chat and call').toContainText('Chat and call');
      await kase.shot(s, '04-wall');
      await ns.show('wall-row', row, async () => { await clearPointer(s); await row.click(); }, { actAt: 3800, hold: 1200, pad: 2 }); // the click after "opens it"
      await expect(s).toHaveURL(new RegExp(`/wall/${callId}$`));
      const fact = (label) => { const dt = s.locator('dt').filter({ hasText: new RegExp(`^${label}$`) }); return { dt, dd: dt.locator('xpath=following-sibling::dd[1]') }; };
      const ver = fact('Verification');
      await expect(ver.dd, 'the call page shows the voice tier').toContainText('Verified by voice', { timeout: 30000 });
      await ns.point('sup-verified', together(ver.dt, ver.dd), { hold: 2000, pad: 2 });
      const turns = s.getByTestId('call-detail-turn');
      const typed = turns.filter({ hasText: ASK }).first();
      await expect(typed, 'the transcript keeps the typed chat').toBeVisible({ timeout: 30000 });
      const all = await turns.allInnerTexts();
      const typedAt = all.findIndex((t) => t.includes(ASK)), matchAt = all.findIndex((t) => /confirmed it is you/i.test(t));
      expect(matchAt, 'the call (the voice match) follows the typed chat in the same record').toBeGreaterThan(typedAt);
      const flat = squash(all.join(' '));
      for (const [what, v] of [['customer id', persona.id], ['PIN', persona.pin], ['last 4 digits', persona.last4]]) expect(flat, `the ${what} is not in the transcript`).not.toContain(squash(v));
      await typed.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('sup-transcript', typed, { hold: 2000 });
      const panel = s.getByRole('region', { name: 'Monitor this call' });
      await expect(panel.getByText('Listen is silent: the caller and the agent cannot hear or see you.', { exact: false })).toBeVisible();
      await panel.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); });
      const monStatus = panel.locator('span[role="status"]');
      const listenBtn = panel.getByRole('button', { name: /^Listen in/ });
      await ns.show('listen', listenBtn, async () => { await clearPointer(s); await listenBtn.click(); }, { actAt: 1100, hold: 800 });
      await expect(monStatus).toHaveText('You are listening. Nobody can hear you.', { timeout: 30000 });
      logWrite(kase.dir, 'supervisor listen-in started (audited by the server)');
      await kase.shot(s, '05-listening');
      await ns.point('listening', monStatus, { hold: 1500 });
      const heard0 = await s.evaluate(() => window.__mix.heardMs);
      await quietOn(s); await ns.say('sup-hears');
      await speak(desk, page, pwav('staff-help'), 'staff-help');
      await speak(page, desk, pwav('thanks'), 'thanks');
      expect(await s.evaluate(() => window.__mix.heardMs) - heard0, 'the supervisor heard the call').toBeGreaterThan(1000);
      await quietOn(s);
      const stop = panel.getByRole('button', { name: 'Stop monitoring' });
      await ns.show('stop', stop, async () => { await clearPointer(s); await stop.click(); }, { actAt: 1500, hold: 800 });
      await expect(listenBtn, 'monitoring stopped').toBeVisible({ timeout: 15000 });
      const end = { title: 'Chat becomes a call', subtitle: 'Typed, then spoken, then answered by a person. The voices are synthetic. Try it: GUIDE.md', tag: 'Demo data' };
      await card(s, end, { n: ns, say: 'limits', keep: true }); // the video ends on it
      await pause(s, 800);
      expect(await save(s, 'call-audio-supervisor'), 'the supervisor audio was recorded').toBeGreaterThan(10000); // last: it spans the whole seat
    });
  } finally {
    writeCueLog(kase.dir, log); // one cue log for the three seats
    try {
      for (const [p, name] of [[page, 'call-audio-customer'], [desk, 'call-audio-desk'], [s, 'call-audio-supervisor']]) await save(p, name).catch(() => {}); // a failed take keeps its audio
      // a kept end card would take the clicks below: let them through without a new frame (removing it would stretch the seat)
      for (const p of [page, desk, s]) await p?.evaluate(() => { const c = document.getElementById('demo-card'); if (c) c.style.pointerEvents = 'none'; }).catch(() => {});
      if (s) await s.getByRole('button', { name: 'Stop monitoring' }).click({ timeout: 2000 }).catch(() => {}); // the lease would end it within 90 s anyway
      // the customer side first, each on its own: a live chat or call left behind fails the next take's preflight
      await callPanel.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 3000 }).catch(() => {});
      await endCallerChat(page);
      if (desk) { // hand the call back, save the wrap-up, prove Offline: nothing is left Ready
        await statusButton(desk, 'Hand back to AI').click({ timeout: 3000 }).catch(() => {});
        const saveWrap = desk.getByRole('button', { name: 'Save wrap-up' });
        if (await saveWrap.waitFor({ state: 'visible', timeout: 5000 }).then(() => true, () => false)) {
          await pickOption(desk, desk.getByRole('combobox', { name: 'How did it end' }), 'resolved');
          await saveWrap.click();
          await expect(saveWrap).toHaveCount(0, { timeout: 15000 });
          logWrite(kase.dir, 'the call handed back to the AI and its wrap-up saved as resolved');
        }
        if (await statusButton(desk, 'Offline').getAttribute('aria-pressed') !== 'true') await setStatus(desk, kase.dir, 'Offline');
      }
    } finally {
      await api.dispose();
    }
  }
});
