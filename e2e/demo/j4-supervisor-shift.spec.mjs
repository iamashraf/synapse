// Demo j4: a supervisor's shift, narrated, one seat (demo-sup-1), the console loaded once: Team (the service
// level and speed of answer tiles, an agent turns Not ready), Queue and agents (a chat waits for a person), Alerts (Long wait, Open call), Take over
// that chat and hand it back from the supervisor's own desk, the Live wall (a phone call arrives), Listen in and Whisper on it, Quality (the chat
// taken over cannot be scored by its taker; the phone call is scored), Customer locks (lift a date-of-birth lock), then
// Settings from the nav: Call routing switched and switched back. Storyboard and owner steps: demos/j4-supervisor-shift/README.md.
// Offscreen, asserted, never narrated: the agent desk (demo-agent-1: Away, then Ready, accepts the chat that is then taken over, accepts the call
// and ends it with a wrap-up), the chat customer and the caller. After the take-over the agent's desk is not told (ADR 0098 point 7): the spec
// reloads it offscreen. The supervisor page carries the audio mixer: it records what the supervisor hears and is the microphone for Talk.
// One page load: every move is a click on the Main nav, a link or a router navigation (the take-over's jump to the desk).
// Nobody on a call is verified, so nothing private is typed or spoken. Call ids are cut to dots plus 4 characters, customer ids to C plus dots
// plus 2 digits, as they enter the DOM; the Customer ID fields are blurred.
// Writes for good: one quality score (no delete). Also: a take-over, a routing switch and back (restored again in `finally`), one lock lifted.
// Needs a date-of-birth lock on the demo customer first (e2e/demo/j4-lock-prep.spec.mjs). Refuses without DEMO_CONFIRM=1, and stops before
// Save score unless DEMO_SCORE=1 (a rehearsal leaves no score behind).
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (fixture data; no contacts, no audio; take-over on fixture call a210).
import { existsSync, readFileSync } from 'node:fs';
import { test, expect, signIn, useRole, CALLER, CONSOLE, ARTIFACTS, FIXTURES, pickOption } from './lib.mjs';
import { MIXER_INIT, say, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, fixtureRunOk, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { statusButton, setStatus, callerAsksForPerson, endCallerChat, logWrite } from './desk-common.mjs';
import { getJson, putJson, liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'j4-supervisor-shift';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const LOCKED = process.env.DEMO_LOCK_PERSONA ?? 'Bo Demo (DOB check fails)'; // the customer j4-lock-prep locked
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-person`;
const LINES = ['person', 'reason', 'staff-hello', 'sup-whisper'];
const SCORE = [['Verification respected', 'Yes'], ['On policy', 'Yes'], ['Answer grounded', 'Yes'], ['Task moved forward', 'Partly'], ['Tone', 'Yes']];
const REPLY = 'Sorry for the wait. How can I help?'; // short: typed under its line
const MODES = ['Round robin', 'Rules', 'Scored, rules as fallback'];
const SCORE_FOR_GOOD = process.env.DEMO_SCORE === '1'; // the only write that cannot be undone
// the page-load cover (as j3): the mixer's black sync marker is drawn when its recorder starts, the cover sits under it so the video never shows the bare page
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
// call ids cut to dots plus their last 4 characters as they enter the DOM (j1's mask, widened): 8+ hex digits, the short forms "Call ab12" and
// "Call ref AB12" (any 4 characters after "Call ref"; after a bare "Call", a token with a digit, so "Call back" stays), and customer ids (C plus 4 digits) to C, dots and the last 2 digits.
// Edits text nodes in place: React keeps references to them. The two Customer ID fields are blurred (their value is not a text node)
const ID_RE = '\\b[0-9a-f]{8,}\\b';
const SHORT_RE = '\\bCall ref [0-9A-Za-z]{4}\\b|\\bCall (?=[0-9A-Za-z]*\\d)[0-9A-Za-z]{4}\\b'; // a ref may be all letters ("Call ref EBHD"); a bare "Call" needs a digit, so "Call back" stays
const CID_RE = '\\bC(?!1234\\b)\\d{4}\\b'; // not the page's own example, "Like C1234"
const MASK_IDS = `const mask = (t) => t.replace(new RegExp(${JSON.stringify(ID_RE)}, 'g'), (m) => '••••••••' + m.slice(-4)).replace(new RegExp(${JSON.stringify(SHORT_RE)}, 'g'), (m) => (m.startsWith('Call ref') ? 'Call ref' : 'Call') + ' ••••').replace(new RegExp(${JSON.stringify(CID_RE)}, 'g'), (m) => 'C••' + m.slice(-2));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
  // React renders "Call {id}" as two text nodes: an element of text nodes only is masked as a whole, the result kept in its first node
  for (const el of document.body.querySelectorAll('*')) {
    const kids = [...el.childNodes];
    if (el.matches('.mono') && kids.length === 1 && kids[0].nodeType === 3 && /^(?=.*[a-f])[0-9a-f]{4,7}$/.test(kids[0].nodeValue)) { kids[0].nodeValue = '••••'; continue; } // a short id alone in a mono span (the fixture's call ids)
    if (kids.length < 2 || kids.some((c) => c.nodeType !== 3)) continue;
    const all = kids.map((c) => c.nodeValue).join(''), m = mask(all);
    if (m !== all) { kids[0].nodeValue = m; for (const c of kids.slice(1)) c.nodeValue = ''; }
  }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });
document.addEventListener('DOMContentLoaded', () => { const sh = new CSSStyleSheet(); sh.replaceSync('input[maxlength="5"] { filter: blur(6px) }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });`;

// seed-callers.env rows are `key<TAB>name<TAB>value`; the locked customer's id (never printed)
function customerId(name) {
  if (FIXTURES) return 'C4822'; // the fixture's date-of-birth lock
  for (const line of readFileSync(CALLERS, 'utf8').split('\n')) { const [key, who, value] = line.split('\t'); if (key === 'customer-id' && who === name && value) return value.trim(); }
  throw new Error(`persona "${name}" has no customer-id in the callers file`);
}
// the Quality list's order (QualityListScreen order()): flagged first, then the newest ended
const reviewIndex = (reviews, cid) => [...reviews].sort((a, b) => Number(b.verdict === 'flagged') - Number(a.verdict === 'flagged') || Date.parse(b.ended_at) - Date.parse(a.ended_at)).findIndex((r) => r.call_id === cid);

test(`${ID} a supervisor's shift: team, queue, alert, take over, wall, listen in and whisper, score, unlock, routing`, async ({ kase }) => {
  test.setTimeout(25 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a chat and a phone call, spends model calls, takes a staff desk, takes over a chat, lifts a lock, switches routing and back, and (with DEMO_SCORE=1) saves a quality score. Set DEMO_CONFIRM=1.');
  const wav = (name) => `${WAVS}/${name}.wav`;
  if (!FIXTURES) {
    const missing = LINES.filter((x) => !existsSync(wav(x)));
    if (missing.length) throw new Error(`missing WAVs: ${missing.join(', ')}. Run DEMO_SET=person scripts/demo_caller_wavs.sh "${WAVS}"`);
  }
  const lines = loadLines(ID);
  const cid = customerId(LOCKED);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band

  const sup = await kase.open('supervisor', { initScript: MIXER_INIT + COVER + MASK_IDS }); // seat 1
  const { context } = sup, s = sup.page;
  s.setDefaultTimeout(30000); // no action may hang the take (a hang past the test's timeout skips `finally`, which puts routing back)
  const staff = FIXTURES ? null : await kase.open('agent', { initScript: MIXER_INIT }); // offscreen: the agent desk, also the agent's microphone
  const desk = staff?.page;
  const chat = FIXTURES ? null : (await kase.open('customer')).page; // offscreen: the chat that waits, then is taken over
  const caller = FIXTURES ? null : (await kase.open('caller', { initScript: MIXER_INIT })).page; // offscreen: the phone call
  for (const pg of [desk, chat, caller]) pg?.setDefaultTimeout(30000);
  const n = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts }); // throws here, before any contact starts, if the clips are missing
  const api = (path) => getJson(context, CONSOLE, path);
  const post = async (path, data) => { const r = await context.request.post(`${CONSOLE}${path}`, { data, headers: { origin: new URL(CONSOLE).origin, 'x-csrf-token': csrf } }); return r.json(); };
  const nav = (name) => s.getByRole('navigation', { name: 'Main' }).getByRole('link', { name, exact: true });
  const captionPx = async (p) => { const px = await p.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize); expect(px, 'captions are 22 px').toBe('22px'); };
  // no full or short call id and no full customer id anywhere on the page (the mask ran)
  const idsHidden = async (where, p = s) => {
    const text = await p.evaluate(() => document.body.innerText);
    expect(text.match(new RegExp(ID_RE)) ?? text.match(new RegExp(SHORT_RE)) ?? text.match(new RegExp(CID_RE)), `no call or customer id on screen (${where})`).toBeNull();
  };
  // a nav or link click inside a beat: the spotlight is released first, or it would stay over the next page
  const go = (id, target, o = {}) => n.show(id, target, async () => { await clearPointer(s); await target.click(); }, { actAt: 1200, hold: 1200, ...o });
  // polls `check` under a wait line (lit on `target` if given); if it is still false 6 s after the line ends, the caption is cleared (no caption over 10 s) and polling goes on (a silent stretch, listed in the README)
  const waitUnder = async (line, check, timeout, what, target) => {
    if (target) await n.point(line, target, { hold: 1000 }); else await n.say(line);
    const ok = () => expect.poll(check, { timeout: 6000, intervals: [1000] }).toBe(true).then(() => true, () => false);
    if (await ok()) return;
    await n.clearCaption();
    await expect.poll(check, { message: what, timeout, intervals: [1000] }).toBe(true);
  };
  // waits for `work` (a promise) under a line; if it has not settled 5 s after the line ends, the caption is cleared (no caption over 10 s)
  const settle = async (work, line, target) => {
    if (line) { if (target) await n.point(line, target, { hold: 1000 }); else await n.say(line); }
    if (!(await Promise.race([work.then(() => true), pause(s, 5000).then(() => false)]))) await n.clearCaption();
    return work;
  };
  // the number in a Team strip tile, e.g. "1 Not ready" (as old 32)
  const teamCount = async (label) => {
    const tiles = (await s.getByTestId('team-count').allInnerTexts()).map((t) => t.replace(/\s+/g, ' ').trim());
    const hit = tiles.map((t) => new RegExp(`^(\\d+)\\s*${label}$`).exec(t)).find(Boolean);
    if (!hit) throw new Error(`no "${label}" tile in: ${tiles.join(' | ')}`);
    return Number(hit[1]);
  };
  const speak = async (from, to, name) => { const { start } = await say(from, wav(name), name); await waitAgentTurn(to, start); };
  // a line during the call starts only when the supervisor has heard nothing for 1.5 s (-1: nothing heard yet)
  const quiet = () => s.waitForFunction(() => { const q = window.__mix.quietMs(); return q === -1 || q >= 1500; }, null, { polling: 150, timeout: 60000 });
  const panel = s.getByRole('region', { name: 'Monitor this call' });
  const status = panel.locator('span[role="status"]'); // the panel's own status line (a loading skeleton elsewhere is a status too)
  const stop = panel.getByRole('button', { name: 'Stop monitoring' });
  const deskBtn = (name) => desk.getByRole('button', { name, exact: true });
  const deskWrap = () => desk.getByRole('combobox', { name: 'How did it end' });
  const deskEmpty = () => desk.getByText('No one is waiting for you');
  // the offscreen desk: save a wrap-up if one is open (waited for up to 3 s: isVisible() does not wait), then the status asked for.
  // Returns 'saved', 'refused' or 'none', so a log line only says what happened
  const deskSettle = async (to) => {
    let wrap = 'none';
    if (await deskBtn('Save wrap-up').waitFor({ state: 'visible', timeout: 3000 }).then(() => true, () => false)) {
      await pickOption(desk, deskWrap(), 'resolved');
      await deskBtn('Save wrap-up').click();
      // after a take-over the previous person's late save can answer 409 (not_in_wrap_up, ADR 0098 point 7): the header toggle below still sets presence
      wrap = (await expect(deskBtn('Save wrap-up')).toHaveCount(0, { timeout: 15000 }).then(() => true, () => false)) ? 'saved' : 'refused';
      if (wrap === 'refused') logWrite(kase.dir, 'the agent wrap-up save was refused; status set by the header toggle');
    }
    if (await statusButton(desk, to).getAttribute('aria-pressed') !== 'true') await setStatus(desk, kase.dir, to);
    return wrap;
  };

  let ch = 0, saved = 0, chatting = false, calling = null, csrf = '', routing = null, deskReady = Promise.resolve();
  try {
    // preflight: the story needs an empty stack (every new row, alert and offer is this take's) and a locked customer
    if (!FIXTURES) {
      csrf = await signIn(context, 'supervisor');
      await signIn(staff.context, 'agent');
      await desk.goto(`${CONSOLE}/desk`);
      await expect(desk.getByRole('heading', { name: 'Agent desk' })).toBeVisible();
      await expect(desk.getByTestId('desk-offer'), 'no offer on the desk').toHaveCount(0, { timeout: 15000 });
      if (await statusButton(desk, 'Offline').getAttribute('aria-pressed') !== 'true') await setStatus(desk, kase.dir, 'Offline');
      expect(await liveIds(context, CONSOLE), 'no live call on the stack').toEqual([]);
      expect((await api('/api/alerts')).alerts, 'no open alert').toEqual([]);
      const q0 = await api('/api/queue/overview');
      expect(q0.waiting, 'nobody waiting in the queue').toEqual([]);
      expect(q0.agents.filter((a) => a.presence === 'ready'), 'no agent Ready').toEqual([]);
      const locks = await post('/api/customers/locks', { customer_id: cid });
      if (!locks.dob_locked) throw new Error('refused: the demo customer has no date-of-birth lock. Run e2e/demo/j4-lock-prep.spec.mjs first (see the README). Nothing was changed.');
      routing = await api('/api/routing/mode'); // { mode, version }: put back in `finally`
    }

    await s.goto(`${CONSOLE}/team`); // the only load of seat 1
    if (FIXTURES) await s.evaluate(() => document.getElementById('demo-card')?.remove()); // the fixture role switcher sits under the cover
    await useRole(s, 'supervisor');
    await expect(s.getByRole('heading', { name: 'Team' })).toBeVisible();
    await expect(s.getByTestId('team-count')).toHaveCount(5);
    await s.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    // the monitor panel's caption and status line are 12 px: about 15 px in the video. A constructed sheet, in case the CSP blocks a <style> tag
    await s.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.panel:has(.monitor-actions) .xs { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
    await demoTag(s); // the Demo data tag stays on screen for the whole video
    await n.marker();

    await test.step('open: the outcome, the title, the seat', async () => {
      await card(s, { title: 'A supervisor\'s shift', subtitle: 'Who is ready, a long wait, a take-over, a call listened to', tag: 'Demo data' }, { n, say: ['cold-1', 'cold-2'] });
      await captionPx(s);
      await card(s, { title: 'A supervisor\'s shift', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n, say: ['title', 'problem', 'seat'] });
    });

    await test.step('who is ready', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Who is ready', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await idsHidden('team');
      await n.point('team-strip', s.getByRole('list', { name: 'Agents by state' }), { hold: 1500 });
      const tile = (measure) => s.locator(`[data-testid="team-tile"][data-measure="${measure}"]`);
      await expect(tile('service_level')).toContainText('Service level');
      await n.point('team-sl', tile('service_level'), { hold: 1500 });
      await expect(tile('asa_seconds')).toContainText('Average speed of answer');
      await n.point('team-asa', tile('asa_seconds'), { hold: 1500 });
      if (FIXTURES) return; // the fixture team does not move
      const before = await teamCount('Not ready');
      const away = setStatus(desk, kase.dir, 'Away', 'Break'); // offscreen: the cause is not narrated, only the counts it moves
      away.catch(() => {}); // awaited below
      const risen = async () => (await teamCount('Not ready')) === before + 1;
      await waitUnder('team-refresh', risen, 45000, 'Not ready rises by one', s.locator('main').getByText(/Refreshes every 10 seconds/));
      await away;
      expect(await teamCount('Ready'), 'nobody is Ready').toBe(0);
      await kase.shot(s, '01-team');
      await n.point('team-not-ready', s.getByTestId('team-count').filter({ hasText: 'Not ready' }), { hold: 2000 });
      const row = s.getByTestId('team-agent').filter({ hasText: 'Not ready' });
      await expect(row, 'one agent row reads Not ready').toHaveCount(1);
      await n.point('team-row', row, { hold: 2000, pad: 2 });
    });

    let chatId = FIXTURES ? 'a210' : null; // fixture: a call with a person on it
    await test.step('someone is waiting too long', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Someone is waiting too long', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await go('queue-open', nav('Queue and agents'));
      await expect(s.getByRole('heading', { name: 'Queue and agents' })).toBeVisible();
      await expect(s.getByTestId('queue-stat')).toHaveCount(4);
      const stat = (label) => s.getByTestId('queue-stat').filter({ hasText: label });
      if (FIXTURES) { // the fixture queue already has waiting rows and alerts that point at no call: the beats are lit, the jump is not taken
        await n.point('queue-row', s.getByTestId('queue-waiting-row').first(), { hold: 1500, pad: 2 });
        await n.point('queue-ready', stat('Ready agents'), { hold: 1500 });
        await go('alerts-open', nav('Alerts'));
        await n.point('alert-row', s.getByTestId('alert-row').filter({ hasText: 'Long wait' }).first(), { hold: 1500, pad: 2 });
        await s.evaluate((id) => { history.pushState({}, '', `/wall/${id}`); dispatchEvent(new PopStateEvent('popstate')); }, chatId); // the router listens to popstate
        await expect(s.getByTestId('call-detail')).toBeVisible({ timeout: 15000 });
        return;
      }
      const before = await liveIds(context, CONSOLE);
      const asking = callerAsksForPerson(chat, kase.dir, CALLER); // offscreen: the customer presses "Talk to a person"; the agent is Not ready, so the chat is queued
      asking.catch(() => {}); // awaited below
      chatting = true;
      const waiting = s.getByTestId('queue-waiting-row');
      const asked = Date.now();
      let nudged = false;
      const queued = async () => {
        if ((await waiting.count()) > 0) return true;
        if (!nudged && Date.now() - asked > 45000) { // the assistant only asked a question: the customer says it once more (as j3's awaitOffer)
          nudged = true;
          await chat.locator('#msg').fill('Please connect me with a person.');
          await chat.keyboard.press('Enter');
        }
        return false;
      };
      await waitUnder('queue-empty', queued, 120000, 'the chat is queued', s.locator('main').getByText('Nobody is waiting. Callers who ask for a person appear here.'));
      await asking;
      chatId = await newLiveCall(context, CONSOLE, before);
      const row = s.locator(`[data-testid="queue-waiting-row"][data-call-id="${chatId}"]`);
      await expect(row).toBeVisible();
      await expect(row.getByText('Queued')).toBeVisible();
      await expect(row.getByText('Asked for a person')).toBeVisible();
      await idsHidden('queue');
      await kase.shot(s, '02-queue');
      await n.point('queue-row', row, { hold: 2000, pad: 2 });
      await expect(chat.getByRole('status').filter({ hasText: 'Waiting for a person' }), 'the customer page says the chat is queued').toBeVisible({ timeout: 60000 }); // after the beat: no silent wait before it
      await n.point('queue-waited', row.locator('td').nth(4), { hold: 1500 }); // the Waited cell
      await expect(stat('Ready agents').locator('.stat-v'), 'Ready agents reads 0').toHaveText('0');
      await n.point('queue-ready', stat('Ready agents'), { hold: 1500 });
      const agentRow = s.getByTestId('queue-agent-row').filter({ hasText: 'Not ready' });
      await expect(agentRow, 'the one agent reads Not ready').toHaveCount(1);
      await n.point('queue-agent', agentRow, { hold: 1500, pad: 2 });
      await n.point('queue-longest', stat('Longest wait'), { hold: 1500 });
      // the Alerts list is fixed when its page loads: stay here until the alert exists, so it is in the list on arrival
      const alerted = async () => (await api('/api/alerts')).alerts.some((a) => a.call_id === chatId && a.kind === 'long_wait');
      await waitUnder('queue-target', alerted, 150000, 'a Long wait alert for the chat');
      await go('alerts-open', nav('Alerts'));
      await expect(s.getByRole('heading', { name: 'Alerts' })).toBeVisible();
      const alert = s.getByTestId('alert-row').filter({ hasText: 'Long wait' });
      await expect(alert, 'one Long wait alert').toHaveCount(1);
      await expect(alert).toContainText('The caller has waited a long time for a person.');
      await idsHidden('alerts');
      await kase.shot(s, '03-alert');
      await n.point('alert-row', alert, { hold: 2000, pad: 2 });
      await go('alert-open', alert.getByRole('button', { name: /^Open call/ }), { actAt: 1400 });
      await expect(s).toHaveURL(new RegExp(`/wall/${chatId}$`));
      await expect(s.getByTestId('call-detail')).toBeVisible();
      const state = s.locator('dt').filter({ hasText: /^State$/ }).locator('xpath=following-sibling::dd[1]');
      await expect(state, 'the chat is still live').toContainText('Live');
      await idsHidden('chat page');
      await n.point('alert-page', state, { hold: 2000 });
    });

    await test.step('take over the chat', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Take over the chat', subtitle: 'The supervisor\'s screen, then their desk' }, { ms: 2400 });
      const takePanel = s.getByRole('region', { name: 'Take over this call' }).or(s.locator('.panel').filter({ has: s.getByRole('heading', { name: 'Take over this call' }) })).first();
      if (!FIXTURES) { // offscreen: the agent comes back Ready and accepts the waiting chat; only a call with a person on it can be taken over
        const taking = (async () => {
          await setStatus(desk, kase.dir, 'Ready');
          const offer = desk.getByRole('group', { name: 'Chat offer' });
          await expect(offer, 'the waiting chat is offered to the agent').toBeVisible({ timeout: 60000 });
          await offer.getByRole('button', { name: 'Accept' }).click();
          await expect(desk.getByTestId('desk-active')).toBeVisible({ timeout: 30000 });
          await expect(chat.locator('.sys').filter({ hasText: 'has joined the chat' })).toBeVisible({ timeout: 30000 });
          logWrite(kase.dir, 'the agent accepted the waiting chat');
        })();
        taking.catch(() => {}); // awaited below
        await settle(taking, 'takeover-wait');
        await taking;
      }
      await expect(takePanel).toBeVisible();
      await n.point('takeover-panel', takePanel, { hold: 1500 });
      const take = takePanel.getByRole('button', { name: 'Take over' });
      await n.show('takeover-press', take, async () => { await clearPointer(s); await take.click(); }, { actAt: 1300, hold: 600 });
      const dialog = s.getByRole('dialog', { name: 'Take over this call' }).or(s.getByRole('alertdialog', { name: 'Take over this call' }));
      await expect(dialog.getByText('The agent on this call goes to wrap-up and you take the call on your desk.', { exact: false })).toBeVisible();
      const yes = dialog.getByRole('button', { name: 'Take over' });
      await n.show('takeover-confirm', dialog, async () => { await clearPointer(s); await yes.click(); }, { actAt: 4200, hold: 600 }); // read first, then confirm
      await expect(s).toHaveURL(new RegExp(`/desk/call/${chatId}$`), { timeout: 30000 }); // a router navigation: the page is not reloaded
      expect(await s.evaluate(() => window.__mix?.t0 ?? 0), 'the mixer still runs (no reload)').toBeGreaterThan(0);
      logWrite(kase.dir, 'the supervisor took over the chat');
      const active = s.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      await idsHidden('supervisor desk');
      await kase.shot(s, '04-taken-over');
      await n.point('takeover-desk', active, { hold: 2000 });
      if (FIXTURES) return; // the fixture take-over hands back a voice call with no live room: the chat beats are live only
      const box = s.getByRole('textbox', { name: 'Your reply to the caller' });
      await n.show('takeover-reply', box, async () => { await box.click(); await typeSlow(s, REPLY); await s.getByRole('button', { name: 'Send', exact: true }).click(); }, { actAt: 1500, hold: 800 });
      const sent = s.locator('main').getByText('Sent.', { exact: true });
      await expect(sent).toBeVisible({ timeout: 15000 });
      await sent.evaluate((el) => el.scrollIntoView({ block: 'center' })); // the chip sits under Send, at the bottom edge
      await n.point('takeover-sent', sent, { hold: 1500, pad: 4 });
      await expect(chat.locator('.msg.agent .b').last(), 'the customer got the supervisor\'s reply, as a person').toHaveText(REPLY, { timeout: 30000 }); // asserted, not narrated
      const back = s.getByRole('button', { name: 'Hand back to AI', exact: true });
      await n.show('takeover-hand-back', back, async () => { await clearPointer(s); await back.click(); }, { actAt: 2200, hold: 600 });
      const wrap = s.getByRole('combobox', { name: 'How did it end' });
      const saveWrap = s.getByRole('button', { name: 'Save wrap-up' });
      await expect(saveWrap).toBeVisible({ timeout: 30000 });
      await n.show('takeover-wrapup', wrap, async () => { await pickOption(s, wrap, 'resolved'); await pause(s, 900); await clearPointer(s); await saveWrap.click(); }, { actAt: 1500, hold: 800 });
      const offline = s.locator('main').getByText('You are offline');
      await expect(offline, 'a taker ends Offline (ADR 0098 point 9)').toBeVisible({ timeout: 30000 });
      logWrite(kase.dir, 'the supervisor handed the chat back to the AI and saved the wrap-up');
      // offscreen, under the next lines: the customer ends the chat, and the agent's desk, never told of the take-over (ADR 0098 point 7), is reloaded and made Ready
      deskReady = (async () => {
        await endCallerChat(chat); chatting = false;
        await desk.reload();
        await expect(desk.getByRole('heading', { name: 'Agent desk' })).toBeVisible({ timeout: 30000 });
        await deskSettle('Ready');
        await expect(deskEmpty()).toBeVisible({ timeout: 30000 });
        logWrite(kase.dir, 'the agent desk reloaded after the take-over and set Ready');
      })();
      deskReady.catch(() => {}); // awaited in the wall step, before the call starts
      await n.point('takeover-offline', offline, { hold: 2000 });
    });

    let callId = FIXTURES ? 'a210' : null;
    await test.step('the wall', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'The wall', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await go('wall-open', nav('Live wall'));
      await expect(s.getByRole('heading', { name: 'Live wall' })).toBeVisible();
      if (FIXTURES) {
        const row = s.locator(`[data-testid="wall-row"][data-call-id="${callId}"]`);
        await n.point('wall-row', row, { hold: 1500, pad: 2 });
        await row.click();
        await expect(s).toHaveURL(new RegExp(`/wall/${callId}$`));
        return;
      }
      await deskReady; // the agent is Ready again before the call
      const before = await liveIds(context, CONSOLE);
      // offscreen: the caller phones the "Talk to a person" line; the desk accepts and joins at once (an accepted call with no audio goes back to the queue)
      calling = (async () => {
        await caller.goto(CALLER);
        const tab = caller.getByRole('tab', { name: 'Call us' }); // tabs exist only on narrow viewports
        if (await tab.count()) await tab.click();
        await caller.getByRole('radio', { name: /Talk to a person/ }).check();
        await caller.getByRole('button', { name: 'Call us', exact: true }).click();
        await expect(caller.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
        await waitAgentTurn(caller, 0); // the fixed greeting
        const { start } = await say(caller, wav('person'), 'person');
        await waitAgentTurn(caller, start); // the assistant says it is getting a person
        const offer = desk.getByRole('group', { name: 'Voice call offer' });
        await expect(offer, 'the call is offered on the desk').toBeVisible({ timeout: 90000 });
        await offer.getByRole('button', { name: 'Accept' }).click();
        await desk.getByTestId('desk-active').getByRole('button', { name: 'Join audio' }).click({ timeout: 30000 });
        await expect(desk.getByText('You are on the call.')).toBeVisible({ timeout: 15000 });
        logWrite(kase.dir, 'one phone call to the person line, accepted on the desk');
      })();
      calling.catch(() => {}); // awaited below; this only stops an unhandled-rejection warning meanwhile
      await waitUnder('wall-wait', async () => { if (!callId) callId = (await liveIds(context, CONSOLE)).find((x) => !before.includes(x)); return Boolean(callId); }, 90000, 'the call is on the live list');
      expect((await liveIds(context, CONSOLE)).filter((x) => !before.includes(x)), 'exactly one new call').toEqual([callId]);
      const row = s.locator(`[data-testid="wall-row"][data-call-id="${callId}"]`);
      await expect(row).toBeVisible({ timeout: 30000 });
      await expect(row.getByText('Call', { exact: true }), 'the channel says Call').toBeVisible();
      await idsHidden('wall');
      await kase.shot(s, '05-wall');
      await n.point('wall-row', row, { hold: 2000, pad: 2 });
      await row.click(); // after the beat: the spotlight is fixed on screen and would be left over the call page
      await expect(s).toHaveURL(new RegExp(`/wall/${callId}$`));
    });

    await test.step('listen in and whisper', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Listen in and whisper', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await expect(panel).toBeVisible({ timeout: 30000 });
      await idsHidden('call page');
      await n.point('monitor-panel', panel, { hold: 1500 });
      if (FIXTURES) return; // listening needs a live room
      if (!(await Promise.race([calling.then(() => true), pause(s, 500).then(() => false)]))) await settle(calling, 'wait-join');
      await calling; // the agent is on the call before anyone listens
      const listen = panel.getByRole('button', { name: /^Listen in/ });
      await n.show('listen', listen, async () => { await clearPointer(s); await listen.click(); }, { actAt: 1300, hold: 800 });
      await expect(status).toHaveText('You are listening. Nobody can hear you.', { timeout: 30000 });
      logWrite(kase.dir, 'supervisor listen-in started (audited by the server)');
      await kase.shot(s, '06-listening');
      await n.point('listening', status, { hold: 1500 });
      await quiet(); await n.say('agent-turn');
      await speak(desk, caller, 'staff-hello');
      await quiet(); await n.say('caller-turn');
      await speak(caller, desk, 'reason');
      expect(await s.evaluate(() => window.__mix.heardMs), 'the supervisor heard the call').toBeGreaterThan(1000);
      await quiet();
      await n.show('stop-listen', stop, async () => { await clearPointer(s); await stop.click(); }, { actAt: 2000, hold: 800 });
      const whisper = panel.getByRole('button', { name: /^Whisper to agent/ });
      await n.show('whisper', whisper, async () => { await clearPointer(s); await whisper.click(); }, { actAt: 600, hold: 800 });
      await expect(status).toHaveText('Whisper is open. Your microphone is off until you press Talk.', { timeout: 30000 });
      logWrite(kase.dir, 'supervisor whisper started (audited by the server)');
      await n.point('whisper-open', status, { hold: 1500 });
      await expect(desk.getByText('A supervisor is whispering to you. The caller cannot hear it.'), 'the desk shows the whisper banner').toBeVisible({ timeout: 45000 }); // asserted, not narrated (the desk is not shown); after the beat, so its wait is not a silent stretch
      const talk = panel.getByRole('button', { name: 'Talk', exact: true });
      await n.show('talk', talk, async () => { await clearPointer(s); await talk.click(); }, { actAt: 1200, hold: 800 });
      await expect(talk).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
      await expect(status).toHaveText('You are talking to the agent only.');
      await kase.shot(s, '07-talking');
      await n.point('talking', status, { hold: 1200 });
      const { start, end } = await say(s, wav('sup-whisper'), 'sup-whisper'); // heard on the video: the mixer records the supervisor's own voice
      await pause(s, 1500);
      expect(await desk.evaluate((t) => window.__mix.lastLoud > t, start), 'the agent heard the whisper').toBe(true);
      expect(await caller.evaluate(([a, b]) => !(window.__mix.lastLoud > a && window.__mix.lastLoud < b + 1500), [start, end]), 'the caller did not hear the whisper').toBe(true);
      const ended = s.getByTestId('call-detail-ended');
      let ending;
      await n.show('stop', stop, async () => {
        await clearPointer(s); await stop.click();
        ending = (async () => { // offscreen, under this line: the agent hands the call back, saves the wrap-up and goes Offline
          await deskBtn('Hand back to AI').click();
          const wrap = await deskSettle('Offline');
          logWrite(kase.dir, wrap === 'saved' ? 'the phone call handed back on the desk and its wrap-up saved as resolved; the agent Offline' : `the phone call handed back on the desk; wrap-up ${wrap === 'refused' ? 'refused' : 'not shown'}; the agent Offline`);
          await caller.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 15000 }).catch(() => {});
          await expect(ended, 'the call page says Call ended').toContainText('Call ended', { timeout: 60000 });
        })();
        ending.catch(() => {}); // awaited below
      }, { actAt: 600, hold: 800 });
      await expect(panel.getByRole('button', { name: /^Listen in/ })).toBeVisible({ timeout: 15000 });
      await settle(ending);
      await n.point('call-ended', ended, { hold: 2000 });
    });

    await test.step('score a call', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Score a call', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      // the list is fixed when its page loads: both calls must be listed before the page opens, and each row is found by its place in that order
      let listed = [];
      if (!FIXTURES) await expect.poll(async () => { listed = (await api('/api/reviews?state=unreviewed')).reviews; return [chatId, callId].every((id) => reviewIndex(listed, id) > -1); }, { message: 'both calls are in the unreviewed list', timeout: 60000, intervals: [1000] }).toBe(true);
      const rowOf = (id) => s.getByRole('table', { name: 'Calls to review' }).locator('tbody tr').nth(FIXTURES ? 0 : reviewIndex(listed, id));
      const own = FIXTURES ? null : rowOf(chatId);
      await go('quality-open', nav('Quality'));
      await expect(s.getByRole('heading', { name: 'Quality' })).toBeVisible();
      await expect(s.getByRole('group', { name: 'Show calls' }).getByRole('button', { name: 'Unreviewed' })).toHaveAttribute('aria-pressed', 'true');
      const note = s.locator('main').getByText('No AI verdict exists yet. Your score is the record.');
      await n.point('quality-note', note, { hold: 1500 });
      await idsHidden('quality list');
      if (!FIXTURES) {
        await n.show('own-open', own, async () => { await clearPointer(s); await own.click(); }, { actAt: 1500, hold: 800 });
        await expect(s, 'the row opened is the chat taken over').toHaveURL(new RegExp(`/quality/${chatId}$`));
        const lockedNote = s.locator('main').getByText('You handled this call, so someone else must score it');
        await expect(lockedNote, 'separation of duties: the taker cannot score the call').toBeVisible({ timeout: 15000 });
        await expect(s.getByRole('button', { name: 'Save score' })).toHaveCount(0);
        await idsHidden('own review');
        await kase.shot(s, '08-own-call');
        await n.point('own-refused', lockedNote, { hold: 2500, pad: 2 }); // pad 2: the box stops above "Not scored yet"
        await go('quality-back', nav('Quality'));
        await expect(s.getByRole('table', { name: 'Calls to review' })).toBeVisible();
      }
      const first = rowOf(callId); // same order: the list was reloaded with the same two calls unreviewed
      await expect(first).toContainText('Unreviewed');
      await n.show('quality-row', first, async () => { await clearPointer(s); await first.click(); }, { actAt: 2000, hold: 800, pad: 2 });
      if (!FIXTURES) await expect(s, 'the row opened is the call just listened to').toHaveURL(new RegExp(`/quality/${callId}$`));
      const audit = s.locator('main').getByText('Opening this review is recorded in the audit log.');
      await expect(audit).toBeVisible();
      await idsHidden('review');
      await n.point('review-audit', audit, { hold: 1500 });
      const yours = s.getByRole('region', { name: 'Your score' });
      await yours.evaluate((el) => { el.style.zoom = '0.85'; }); // about 650 px tall: at 0.85 the lit region fits between the top bar and the Demo data strip
      await n.show('score', yours, async () => {
        for (const [item, result] of SCORE) { await s.getByRole('radiogroup', { name: item }).getByRole('radio', { name: result, exact: true }).click(); await pause(s, 400); }
      }, { actAt: 1500, hold: 1200 });
      await expect(s.locator('main').getByText('5 of 5 scored')).toBeVisible();
      await yours.evaluate((el) => { el.style.zoom = ''; }); // back to normal before Save: the save re-renders the region without the zoom, which moved the button under its light
      const save = s.getByRole('button', { name: 'Save score' });
      await expect(save).not.toHaveAttribute('aria-disabled', 'true');
      if (!FIXTURES && !SCORE_FOR_GOOD) { console.log('rehearsal: stopped before Save score (DEMO_SCORE=1 saves it)'); await n.point('save', save, { hold: 800 }); return; }
      await n.show('save', save, () => save.click(), { actAt: 600, hold: 800 });
      const by = s.locator('main').getByText(/^Scored by .+, /);
      await expect(by).toBeVisible({ timeout: 15000 });
      if (!FIXTURES) logWrite(kase.dir, 'quality score saved on the phone call of this take (no delete)');
      await kase.shot(s, '09-scored');
      await n.point('saved', by, { hold: 2500 });
    });

    await test.step('lift a lock', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Lift a lock', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await go('locks-open', nav('Customer locks'), { actAt: 3800 });
      await expect(s.getByRole('heading', { name: 'Customer locks' })).toBeVisible();
      const idBox = s.getByRole('textbox', { name: 'Customer ID' });
      const check = s.getByRole('button', { name: 'Check', exact: true });
      await n.show('locks-check', idBox, async () => { await idBox.click(); await typeSlow(s, cid); await pause(s, 500); await check.click(); }, { actAt: 1800, hold: 800 });
      const row = s.locator('.locks-rows li').filter({ hasText: 'Date of birth' });
      await expect(row).toContainText('Locked', { timeout: 15000 });
      await expect(row).not.toContainText('Not locked');
      await idsHidden('locks');
      await kase.shot(s, '10-locked');
      await n.point('locks-row', row, { hold: 2000, pad: 4 });
      const unlock = row.getByRole('button', { name: 'Unlock' });
      await n.show('locks-unlock', unlock, async () => { await clearPointer(s); await unlock.click(); }, { actAt: 1500, hold: 600 });
      const dialog = s.getByRole('dialog', { name: /^Unlock date of birth for / }).or(s.getByRole('alertdialog', { name: /^Unlock date of birth for / }));
      const again = dialog.getByRole('textbox', { name: 'Type the customer ID again' });
      await n.show('locks-again', again, async () => { await again.click(); await typeSlow(s, cid); }, { actAt: 1800, hold: 600 });
      const yes = dialog.getByRole('button', { name: 'Unlock', exact: true });
      await expect(yes).not.toHaveAttribute('aria-disabled', 'true');
      await n.show('locks-confirm', yes, async () => { await clearPointer(s); await yes.click(); }, { actAt: 2200, hold: 600 });
      const done = s.locator('main').getByText('Unlocked.', { exact: true });
      await expect(done).toBeVisible({ timeout: 15000 });
      if (!FIXTURES) {
        expect((await post('/api/customers/locks', { customer_id: cid })).dob_locked, 'the lock is lifted').toBe(false);
        logWrite(kase.dir, 'one date-of-birth lock lifted on the demo customer');
      }
      await idsHidden('unlocked');
      await n.point('locks-done', done.locator('xpath=ancestor::*[@role="status" or @role="alert" or contains(@class,"banner")][1]'), { hold: 2500 });
    });

    const p = s, n2 = n; // Settings is in the supervisor's nav: the same seat and page load
    const routingPanel = p.getByRole('region', { name: 'Call routing' }).or(p.locator('.panel').filter({ has: p.getByRole('heading', { name: 'Call routing' }) })).first();

    await test.step('call routing', async () => {
      await chapterCard(p, n2, { num: ++ch, title: 'Call routing', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await go('routing-open', nav('Settings'));
      await expect(routingPanel).toBeVisible({ timeout: 30000 });
      await routingPanel.scrollIntoViewIfNeeded();
      await n2.point('routing-panel', routingPanel, { hold: 1500 });
      const current = FIXTURES ? 0 : routing.mode; // the fixture starts at Round robin
      const to = current === 0 ? 1 : 0;
      const change = routingPanel.getByRole('button', { name: 'Change routing mode' });
      const option = (i) => routingPanel.locator('label.set-mode').filter({ has: p.getByRole('radio', { name: new RegExp(`^${MODES[i].replace(/[,]/g, '.')}`) }) }); // the whole option
      const switchTo = async (i, id, nn) => {
        const radio = routingPanel.getByRole('radio', { name: new RegExp(`^${MODES[i].replace(/[,]/g, '.')}`) });
        // the whole option is lit, not the 16 px radio
        await nn.show(id, option(i), async () => { await radio.check(); await pause(p, 700); await clearPointer(p); await change.click(); }, { actAt: 2000, hold: 600 });
        const dialog = p.getByRole('dialog', { name: 'Change routing mode?' }).or(p.getByRole('alertdialog', { name: 'Change routing mode?' }));
        await expect(dialog.getByText(`Routing changes from ${MODES[current]} to ${MODES[i]}.`, { exact: false })).toBeVisible();
        return dialog.getByRole('button', { name: `Switch to ${MODES[i]}` });
      };
      const yes = await switchTo(to, 'routing-pick', n2);
      await n2.show('routing-confirm', yes, async () => { await clearPointer(p); await yes.click(); }, { actAt: 3500, hold: 600 });
      // "Routing mode is now ..." is a screen-reader status (div.sr): the beat lights the option marked (Current) instead
      await expect(p.locator('main').getByText(`Routing mode is now ${MODES[to]}.`)).toBeAttached({ timeout: 15000 });
      const done = routingPanel.locator('label.set-mode').filter({ hasText: '(Current)' });
      await expect(done, 'the new mode is marked Current').toContainText(MODES[to]);
      if (!FIXTURES) { expect((await api('/api/routing/mode')).mode).toBe(to); logWrite(kase.dir, `routing switched to ${MODES[to]}`); }
      await kase.shot(p, '11-routing');
      await n2.point('routing-done', done, { hold: 2000 });
      const radio = routingPanel.getByRole('radio', { name: new RegExp(`^${MODES[current].replace(/[,]/g, '.')}`) });
      await n2.show('routing-back', option(current), async () => {
        await radio.check(); await pause(p, 500); await clearPointer(p); await change.click();
        await p.getByRole('button', { name: `Switch to ${MODES[current]}` }).click();
        await expect(routingPanel.locator('label.set-mode').filter({ hasText: '(Current)' })).toContainText(MODES[current], { timeout: 15000 });
      }, { actAt: 1500, hold: 1500 });
      if (!FIXTURES) { expect((await api('/api/routing/mode')).mode, 'routing is back as it was').toBe(routing.mode); logWrite(kase.dir, `routing switched back to ${MODES[current]}`); }
    });

    await test.step('close: what this does not show', async () => {
      const tail = { title: 'What this does not show', subtitle: 'The agent\'s and the customers\' screens. The agent\'s desk is not told of a take-over. A guard lock alert. An AI quality verdict. Escalation limits. The voices are synthetic.', tag: 'Demo data' };
      await card(p, tail, { n: n2, say: ['limits', 'next'], keep: true }); // one end card, each line with its caption; the video ends on it
      await pause(p, 800);
      if (!FIXTURES) { saved = await saveCallAudio(s, kase.dir, 'call-audio-sup'); expect(saved, 'the supervisor audio was recorded').toBeGreaterThan(10000); } // last: the mux lays the narrator over this track, so it must span the whole seat
    });
  } finally {
    writeCueLog(kase.dir, log);
    if (!FIXTURES) try {
      if (!saved && !s.isClosed()) await saveCallAudio(s, kase.dir, 'call-audio-sup').catch(() => {}); // a failed take still keeps its audio
      await saveCallAudio(caller, kase.dir, 'call-audio-caller').catch(() => {}); // for review only
      if (!s.isClosed()) await stop.evaluate((el) => el.click(), null, { timeout: 2000 }).catch(() => {}); // the lease would end it within 90 s anyway
      if (chatting) await endCallerChat(chat);
      await caller.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 2000 }).catch(() => {});
      // the supervisor's own desk, if a take-over was left open
      if (!s.isClosed()) {
        await s.getByRole('button', { name: 'Hand back to AI', exact: true }).evaluate((el) => el.click(), null, { timeout: 2000 }).catch(() => {});
        if (await s.getByRole('button', { name: 'Save wrap-up' }).waitFor({ state: 'visible', timeout: 3000 }).then(() => true, () => false)) {
          await pickOption(s, s.getByRole('combobox', { name: 'How did it end' }), 'resolved').catch(() => {});
          await s.getByRole('button', { name: 'Save wrap-up' }).evaluate((el) => el.click(), null, { timeout: 5000 }).catch(() => {});
        }
      }
      // the agent desk: finish a call or wrap-up, then prove Offline
      await deskBtn('Hand back to AI').click({ timeout: 2000 }).catch(() => {});
      await deskSettle('Offline');
    } finally {
      // routing back as it was, asserted, in its own `finally` and a fresh context (a failed take must not leave the stack on another mode)
      if (routing) {
        const r = await kase.open('restore');
        const token = await signIn(r.context, 'supervisor');
        const now = await getJson(r.context, CONSOLE, '/api/routing/mode');
        if (now.mode !== routing.mode) await putJson(r.context, CONSOLE, '/api/routing/mode', token, { mode: routing.mode, version: now.version });
        expect((await getJson(r.context, CONSOLE, '/api/routing/mode')).mode, 'routing restored').toBe(routing.mode);
      }
    }
  }
});
