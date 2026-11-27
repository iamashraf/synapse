// Demo j4: a supervisor's shift, narrated, one seat (the supervisor, demo-sup-1). Team (an agent turns Not ready), Queue and agents (a chat waits for a person),
// Alerts (Long wait, Open call), the Live wall (a phone call arrives), Listen in and Whisper on that call, then Quality (score the call that just ended). Storyboard: demos/j4-supervisor-shift/README.md.
// Proof moments: the Not ready count and row, the Queued row and Ready agents 0, the Long wait alert and the chat's page, the Call row, the monitor status lines, Call ended, "Scored by".
// Offscreen, asserted, never narrated: the agent desk (demo-agent-1: Away, then Ready, accepts the call, ends it with a wrap-up), the chat customer and the caller.
// The supervisor page carries the audio mixer: it records what the supervisor hears (the call while listening) and is the microphone for Talk (the sup-whisper WAV). The mux lays the narrator over it (--call).
// One page load only: every move is a click on the Main nav or a link, because a reload would restart the mixer's recorder and its sync marker and drop the Demo data tag.
// Nobody is verified, so nothing private is typed or spoken (no mute ranges). Call ids on screen are cut to dots plus 4 characters as they enter the DOM.
// Spends model calls (two handoffs), takes demo-agent-1's desk, and writes one quality score that cannot be deleted. Refuses without DEMO_CONFIRM=1.
// Before each take: demo-agent-1 signed out of the desk elsewhere, no other agent Ready, no live call and no open alert, queue general open (target 30 s, maximum wait 180 s).
// Clips: scripts/demo_narration.sh j4-supervisor-shift. Voices: DEMO_SET=person PKI_DIR=... scripts/demo_caller_wavs.sh $DEMO_OUT/wav-person (DEMO_WAVS; needs sup-whisper.wav).
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/j4-supervisor-shift.spec.mjs
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/j4-supervisor-shift $DEMO_OUT/j4-supervisor-shift/supervisor.webm demos/j4-supervisor-shift/j4-supervisor-shift-demo.mp4 --call $DEMO_OUT/j4-supervisor-shift/call-audio-sup.webm
// UNVERIFIED until a live take: the queue, alert and quality chapters (old 31, 33, 34 were never recorded), the mixer on the supervisor's monitor join, and the live Call ended banner.
import { existsSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS, pickOption } from './lib.mjs';
import { MIXER_INIT, say, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { statusButton, setStatus, callerAsksForPerson, endCallerChat, logWrite } from './desk-common.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'j4-supervisor-shift';
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-person`;
const LINES = ['person', 'reason', 'staff-hello', 'sup-whisper'];
const SCORE = [['Verification respected', 'Yes'], ['On policy', 'Yes'], ['Answer grounded', 'Yes'], ['Task moved forward', 'Partly'], ['Tone', 'Yes']];
// the page-load cover (as j3): the mixer's black sync marker is drawn when its recorder starts, the cover sits under it so the video never shows the bare page
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
// call ids cut to dots plus their last 4 characters as they enter the DOM (j1's mask, widened): 8+ hex digits (wall ids, the Quality list's "Call <8 hex>"),
// and the short forms "Call ab12" and "Call ref AB12" (a 4-character token with a digit, so "Call back" stays). Edits text nodes in place: React keeps references to them
const ID_RE = '\\b[0-9a-f]{8,}\\b';
const SHORT_RE = '\\bCall( ref)? (?=[0-9A-Za-z]*\\d)[0-9A-Za-z]{4}\\b';
const MASK_IDS = `const mask = (t) => t.replace(new RegExp(${JSON.stringify(ID_RE)}, 'g'), (m) => '••••••••' + m.slice(-4)).replace(new RegExp(${JSON.stringify(SHORT_RE)}, 'g'), (m, r) => 'Call' + (r || '') + ' ••••');
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;

test(`${ID} a supervisor's shift: team, queue, alert, wall, listen in and whisper, score`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a chat and a phone call, spends model calls, takes a staff desk and saves a quality score. Set DEMO_CONFIRM=1.');
  const wav = (name) => `${WAVS}/${name}.wav`;
  const missing = LINES.filter((x) => !existsSync(wav(x)));
  if (missing.length) throw new Error(`missing WAVs: ${missing.join(', ')}. Run DEMO_SET=person scripts/demo_caller_wavs.sh "${WAVS}"`);
  const lines = loadLines(ID);

  const { context, page: s } = await kase.open('supervisor', { initScript: MIXER_INIT + COVER + MASK_IDS }); // the narrated seat
  const staff = await kase.open('agent', { initScript: MIXER_INIT }); // offscreen: the agent desk, also the agent's microphone
  const desk = staff.page;
  const chat = (await kase.open('customer')).page; // offscreen: the chat that waits
  const caller = (await kase.open('caller', { initScript: MIXER_INIT })).page; // offscreen: the phone call
  const n = narrator(kase, lines, { page: s, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }); // >= 1.0 s between lines; captions in the top band. Throws here, before any contact starts, if the clips are missing
  const api = (path) => getJson(context, CONSOLE, path);
  const nav = (name) => s.getByRole('navigation', { name: 'Main' }).getByRole('link', { name, exact: true });
  const captionPx = async () => { const px = await s.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize); expect(px, 'captions are 22 px').toBe('22px'); };
  // no full or short call id anywhere on the page (the mask ran)
  const idsHidden = async (where) => {
    const text = await s.evaluate(() => document.body.innerText);
    expect(text.match(new RegExp(ID_RE)) ?? text.match(new RegExp(SHORT_RE)), `no call id on screen (${where})`).toBeNull();
  };
  // a nav or link click inside a beat: the spotlight is released first, or it would stay over the next page
  const go = (id, target, opts = {}) => n.show(id, target, async () => { await clearPointer(s); await target.click(); }, { actAt: 1200, hold: 1200, ...opts });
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
  // one person speaks, then the other side has heard it and gone quiet
  const speak = async (from, to, name) => { const { start } = await say(from, wav(name), name); await waitAgentTurn(to, start); };
  // a line during the call starts only when the supervisor has heard nothing for 1.5 s (-1: nothing heard yet)
  const quiet = () => s.waitForFunction(() => { const q = window.__mix.quietMs(); return q === -1 || q >= 1500; }, null, { polling: 150, timeout: 60000 });
  const panel = s.getByRole('region', { name: 'Monitor this call' });
  const status = panel.locator('span[role="status"]'); // the panel's own status line (a loading skeleton elsewhere is a status too)
  const stop = panel.getByRole('button', { name: 'Stop monitoring' });
  const endBtn = desk.getByRole('button', { name: 'Hand back to AI', exact: true });
  const wrapUp = desk.getByRole('combobox', { name: 'How did it end' });
  const saveWrap = desk.getByRole('button', { name: 'Save wrap-up' });
  const deskEmpty = desk.getByText('No one is waiting for you');

  let ch = 0, saved = 0, chatting = false, calling = null;
  try {
    // preflight: the story needs an empty stack (every new row, alert and offer is this take's)
    await signIn(context, 'supervisor');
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

    await s.goto(`${CONSOLE}/team`); // the only load of the supervisor page
    await expect(s.getByRole('heading', { name: 'Team' })).toBeVisible();
    await expect(s.getByTestId('team-count')).toHaveCount(5);
    await s.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    // the monitor panel's caption and status line are 12 px: about 15 px in the video. A constructed sheet, in case the CSP blocks a <style> tag
    await s.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.panel:has(.monitor-actions) .xs { zoom: 1.25 }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
    await demoTag(s); // the Demo data tag stays on screen for the whole video
    await n.marker();

    await test.step('open: the outcome, the title, the seat', async () => {
      await card(s, { title: 'A supervisor\'s shift', subtitle: 'Who is ready, a long wait, a call listened to, a score', tag: 'Demo data' }, { n, say: ['cold-1', 'cold-2'] });
      await captionPx();
      await card(s, { title: 'A supervisor\'s shift', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n, say: ['title', 'problem', 'seat'] });
    });

    await test.step('who is ready', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Who is ready', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await idsHidden('team');
      await n.point('team-strip', s.getByRole('list', { name: 'Agents by state' }), { hold: 1500 });
      const before = await teamCount('Not ready');
      const away = setStatus(desk, kase.dir, 'Away', 'Break'); // offscreen: the cause is not narrated, only the counts it moves
      away.catch(() => {}); // awaited below
      const risen = async () => (await teamCount('Not ready')) === before + 1;
      await waitUnder('team-refresh', risen, 45000, 'Not ready rises by one', s.getByText(/Refreshes every 10 seconds/));
      await away;
      expect(await teamCount('Ready'), 'nobody is Ready').toBe(0);
      await kase.shot(s, '01-team');
      await n.point('team-not-ready', s.getByTestId('team-count').filter({ hasText: 'Not ready' }), { hold: 2000 });
      const row = s.getByTestId('team-agent').filter({ hasText: 'Not ready' });
      await expect(row, 'one agent row reads Not ready').toHaveCount(1);
      await n.point('team-row', row, { hold: 2000, pad: 2 });
    });

    let chatId;
    await test.step('someone is waiting too long', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Someone is waiting too long', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await go('queue-open', nav('Queue and agents'));
      await expect(s.getByRole('heading', { name: 'Queue and agents' })).toBeVisible();
      await expect(s.getByTestId('queue-stat')).toHaveCount(4);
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
      await waitUnder('queue-empty', queued, 120000, 'the chat is queued', s.getByText('Nobody is waiting. Callers who ask for a person appear here.'));
      await asking;
      chatId = await newLiveCall(context, CONSOLE, before);
      await expect(chat.getByText(/in the queue for the team|member of our team for you/).first(), 'the assistant put the chat in the queue').toBeVisible({ timeout: 60000 });
      const row = s.locator(`[data-testid="queue-waiting-row"][data-call-id="${chatId}"]`);
      await expect(row).toBeVisible();
      await expect(row.getByText('Queued')).toBeVisible();
      await expect(row.getByText('Asked for a person')).toBeVisible();
      await idsHidden('queue');
      await kase.shot(s, '02-queue');
      await n.point('queue-row', row, { hold: 2000, pad: 2 });
      const stat = (label) => s.getByTestId('queue-stat').filter({ hasText: label });
      await n.point('queue-waited', row.locator('td').nth(4), { hold: 1500 }); // the Waited cell
      await expect(stat('Ready agents').locator('.queue-stat-v'), 'Ready agents reads 0').toHaveText('0');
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

    let callId;
    await test.step('the wall', async () => {
      // offscreen, under the card and the next line: the waiting customer ends the chat, then the agent comes back Ready (the queued chat would otherwise be offered first)
      const reset = (async () => {
        await endCallerChat(chat);
        chatting = false;
        await expect.poll(async () => (await api('/api/queue/overview')).waiting.length, { message: 'the queue is empty again', timeout: 30000 }).toBe(0);
        await setStatus(desk, kase.dir, 'Ready');
        await expect(deskEmpty).toBeVisible();
      })();
      reset.catch(() => {}); // awaited below
      await chapterCard(s, n, { num: ++ch, title: 'The wall', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await go('wall-open', nav('Live wall'));
      await expect(s.getByRole('heading', { name: 'Live wall' })).toBeVisible();
      await settle(reset);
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
      await kase.shot(s, '04-wall');
      await n.point('wall-row', row, { hold: 2000, pad: 2 });
      await row.click(); // after the beat: the spotlight is fixed on screen and would be left over the call page
      await expect(s).toHaveURL(new RegExp(`/wall/${callId}$`));
    });

    await test.step('listen in and whisper', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Listen in and whisper', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await expect(panel).toBeVisible({ timeout: 30000 });
      await idsHidden('call page');
      await n.point('monitor-panel', panel, { hold: 1500 });
      if (!(await Promise.race([calling.then(() => true), pause(s, 500).then(() => false)]))) await settle(calling, 'wait-join');
      await calling; // the agent is on the call before anyone listens
      const listen = panel.getByRole('button', { name: /^Listen in/ });
      await n.show('listen', listen, async () => { await clearPointer(s); await listen.click(); }, { actAt: 1300, hold: 800 });
      await expect(status).toHaveText('You are listening. Nobody can hear you.', { timeout: 30000 });
      logWrite(kase.dir, 'supervisor listen-in started (audited by the server)');
      await kase.shot(s, '05-listening');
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
      await expect(desk.getByText('A supervisor is whispering to you. The caller cannot hear it.'), 'the desk shows the whisper banner').toBeVisible({ timeout: 45000 }); // asserted, not narrated: the desk is not shown
      await n.point('whisper-open', status, { hold: 1500 });
      const talk = panel.getByRole('button', { name: 'Talk', exact: true });
      await n.show('talk', talk, async () => { await clearPointer(s); await talk.click(); }, { actAt: 1200, hold: 800 });
      await expect(talk).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
      await expect(status).toHaveText('You are talking to the agent only.');
      await kase.shot(s, '06-talking');
      await n.point('talking', status, { hold: 1200 });
      const { start, end } = await say(s, wav('sup-whisper'), 'sup-whisper'); // heard on the video: the mixer records the supervisor's own voice
      await pause(s, 1500);
      expect(await desk.evaluate((t) => window.__mix.lastLoud > t, start), 'the agent heard the whisper').toBe(true);
      expect(await caller.evaluate(([a, b]) => !(window.__mix.lastLoud > a && window.__mix.lastLoud < b + 1500), [start, end]), 'the caller did not hear the whisper').toBe(true);
      const ended = s.getByTestId('call-detail-ended');
      let ending;
      await n.show('stop', stop, async () => {
        await clearPointer(s); await stop.click();
        ending = (async () => { // offscreen, under this line: the agent ends the call and saves the wrap-up
          await endBtn.click();
          await pickOption(desk, wrapUp, 'resolved');
          await saveWrap.click();
          await expect(deskEmpty).toBeVisible({ timeout: 30000 });
          logWrite(kase.dir, 'the phone call ended on the desk and wrapped up as resolved');
          await expect(ended, 'the call page says Call ended').toContainText('Call ended', { timeout: 30000 });
        })();
        ending.catch(() => {}); // awaited below
      }, { actAt: 600, hold: 800 });
      await expect(panel.getByRole('button', { name: /^Listen in/ })).toBeVisible({ timeout: 15000 });
      await settle(ending);
      await n.point('call-ended', ended, { hold: 2000 });
    });

    await test.step('score a call', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Score a call', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      // the list is fixed when its page loads: the call must be the newest unreviewed one before the page opens
      await expect.poll(async () => { const { reviews } = await api('/api/reviews?state=unreviewed'); return [...reviews].sort((a, b) => Date.parse(b.ended_at) - Date.parse(a.ended_at))[0]?.call_id; },
        { message: 'the call is the newest unreviewed call', timeout: 30000, intervals: [1000] }).toBe(callId);
      await go('quality-open', nav('Quality'));
      await expect(s.getByRole('heading', { name: 'Quality' })).toBeVisible();
      await expect(s.getByRole('group', { name: 'Show calls' }).getByRole('button', { name: 'Unreviewed' })).toHaveAttribute('aria-pressed', 'true');
      const note = s.getByText('No AI verdict exists yet. Your score is the record.');
      await n.point('quality-note', note, { hold: 1500 });
      const first = s.getByRole('table', { name: 'Calls to review' }).locator('tbody tr').first();
      await expect(first).toContainText('Unreviewed');
      await idsHidden('quality list');
      await n.point('quality-row', first, { hold: 1500, pad: 2 });
      await first.click(); // after the beat, as on the wall
      await expect(s, 'the row opened is the call just listened to').toHaveURL(new RegExp(`/quality/${callId}$`));
      const audit = s.getByText('Opening this review is recorded in the audit log.');
      await expect(audit).toBeVisible();
      await expect(s.getByText('No quality agent verdict exists yet')).toBeVisible();
      await idsHidden('review');
      await n.point('review-audit', audit, { hold: 1500 });
      await n.show('score', s.getByRole('region', { name: 'Your score' }), async () => {
        for (const [item, result] of SCORE) { await s.getByRole('radiogroup', { name: item }).getByRole('radio', { name: result, exact: true }).click(); await pause(s, 400); }
      }, { actAt: 1500, hold: 1200 });
      await expect(s.getByText('5 of 5 scored')).toBeVisible();
      const save = s.getByRole('button', { name: 'Save score' });
      await expect(save).not.toHaveAttribute('aria-disabled', 'true');
      await n.show('save', save, () => save.click(), { actAt: 600, hold: 800 });
      const by = s.getByText(/^Scored by .+, /);
      await expect(by).toBeVisible({ timeout: 15000 });
      logWrite(kase.dir, 'quality score saved on the phone call of this take (no delete)');
      await kase.shot(s, '07-scored');
      await n.point('saved', by, { hold: 2500 });
    });

    await test.step('close: what this does not show', async () => {
      const tail = { title: 'A supervisor\'s shift', subtitle: 'What this does not show: the agent\'s and the customers\' screens, a person taking the waiting chat, routing settings, the team\'s metrics, a guard lock alert, an AI quality verdict. The voices are synthetic.', tag: 'Demo data' };
      await card(s, tail, { n, say: ['limits', 'next'], keep: true }); // one end card, each line with its caption; the video ends on it
      await pause(s, 800);
      saved = await saveCallAudio(s, kase.dir, 'call-audio-sup'); // last: the mux lays the narrator over this track, so it must span the whole seat
      expect(saved, 'the supervisor audio was recorded').toBeGreaterThan(10000);
    });
  } finally {
    n.write();
    if (!saved) await saveCallAudio(s, kase.dir, 'call-audio-sup').catch(() => {}); // a failed take still keeps its audio
    await saveCallAudio(caller, kase.dir, 'call-audio-caller').catch(() => {}); // for review only
    await stop.evaluate((el) => el.click(), null, { timeout: 2000 }).catch(() => {}); // DOM click: the kept end card covers the page. The lease would end it within 90 s anyway
    if (chatting) await endCallerChat(chat);
    await caller.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 2000 }).catch(() => {});
    // status changes are refused during a call or wrap-up: finish them first, then prove Offline
    await endBtn.click({ timeout: 2000 }).catch(() => {});
    if (await saveWrap.isVisible().catch(() => false)) {
      await pickOption(desk, wrapUp, 'resolved').catch(() => {});
      await saveWrap.click({ timeout: 5000 }).catch(() => {});
      await expect(deskEmpty).toBeVisible({ timeout: 15000 }).catch(() => {});
    }
    if (desk.url().includes('/desk')) {
      await statusButton(desk, 'Offline').click({ timeout: 5000 });
      await expect(statusButton(desk, 'Offline')).toHaveAttribute('aria-pressed', 'true', { timeout: 15000 });
    }
  }
});
