// Demo supervisor-shift: one functionality (a supervisor watching the service), one seat on camera (demo-sup-1), the console loaded once:
// Team (service level and speed of answer tiles; an agent turns Not ready), the Live wall (a chat appears), Queue and agents (the chat waits),
// Alerts (Long wait, Open call, the chat's own page until it ends), Quality (the chat is scored). Storyboard, owner steps: demos/supervisor-shift/README.md.
// Offscreen, asserted, never narrated: the agent desk (demo-agent-1: Away, then Ready, accepts the chat, saves the wrap-up, ends Offline) and the customer page.
// Selectors, the id mask and the waits come from the recorded j4 (git show 85d2e387:e2e/demo/j4-supervisor-shift.spec.mjs).
// Writes for good: one quality score, only with DEMO_SCORE=1 (no delete). Without it the spec fills in the five items and stops before Save score.
// Refuses without DEMO_CONFIRM=1, under DEMO_FIXTURES (no fixture path), and unless the stack is empty (no live call, nobody waiting, no alert, no agent Ready).
import { test, expect, signIn, CALLER, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, loadDurations } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { statusButton, setStatus, callerAsksForPerson, endCallerChat, logWrite } from './desk-common.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'supervisor-shift';
const SCORE = [['Verification respected', 'Yes'], ['On policy', 'Yes'], ['Answer grounded', 'Yes'], ['Task moved forward', 'Partly'], ['Tone', 'Yes']];
const SCORE_FOR_GOOD = process.env.DEMO_SCORE === '1'; // the only write that cannot be undone
// call ids cut to dots plus their last 4 characters as they enter the DOM, short forms "Call ab12" / "Call ref AB12" to "Call ••••", customer ids to C••NN (j4's mask).
// Edits text nodes in place: React keeps references to them
const ID_RE = '\\b[0-9a-f]{8,}\\b';
const SHORT_RE = '\\bCall ref [0-9A-Za-z]{4}\\b|\\bCall (?=[0-9A-Za-z]*\\d)[0-9A-Za-z]{4}\\b';
const CID_RE = '\\bC(?!1234\\b)\\d{4}\\b';
const MASK_IDS = `const mask = (t) => t.replace(new RegExp(${JSON.stringify(ID_RE)}, 'g'), (m) => '••••••••' + m.slice(-4)).replace(new RegExp(${JSON.stringify(SHORT_RE)}, 'g'), (m) => (m.startsWith('Call ref') ? 'Call ref' : 'Call') + ' ••••').replace(new RegExp(${JSON.stringify(CID_RE)}, 'g'), (m) => 'C••' + m.slice(-2));
const run = () => {
  if (!document.body) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const m = mask(n.nodeValue); if (m !== n.nodeValue) n.nodeValue = m; }
  for (const el of document.body.querySelectorAll('*')) { // "Call {id}" renders as two text nodes: mask the element's text as a whole
    const kids = [...el.childNodes];
    if (kids.length < 2 || kids.some((c) => c.nodeType !== 3)) continue;
    const all = kids.map((c) => c.nodeValue).join(''), m = mask(all);
    if (m !== all) { kids[0].nodeValue = m; for (const c of kids.slice(1)) c.nodeValue = ''; }
  }
};
new MutationObserver(run).observe(document, { childList: true, subtree: true, characterData: true });`;

// the Quality list's order (QualityListScreen order()): flagged first, then the newest ended
const reviewIndex = (reviews, cid) => [...reviews].sort((a, b) => Number(b.verdict === 'flagged') - Number(a.verdict === 'flagged') || Date.parse(b.ended_at) - Date.parse(a.ended_at)).findIndex((r) => r.call_id === cid);

test(`${ID} a supervisor's shift: team metrics, the wall, the queue, a long-wait alert, a quality score`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: supervisor-shift has no fixture path. The dry run is a live rehearsal without DEMO_SCORE=1 (README).');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a chat, spends model calls, takes a staff desk and (with DEMO_SCORE=1) saves a quality score for good. Set DEMO_CONFIRM=1.');

  const sup = await kase.open('supervisor', { initScript: MASK_IDS }); // the one seat on camera
  const { context } = sup, s = sup.page;
  const staff = await kase.open('agent'); // offscreen
  const desk = staff.page;
  const chat = (await kase.open('customer')).page; // offscreen
  for (const p of [s, desk, chat]) p.setDefaultTimeout(30000);
  const n = narrator(kase, loadLines(ID), { page: s, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }); // >= 1.0 s between lines; captions in the top band
  const api = (path) => getJson(context, CONSOLE, path);
  const nav = (name) => s.getByRole('navigation', { name: 'Main' }).getByRole('link', { name, exact: true });
  const idsHidden = async (where) => {
    const text = await s.evaluate(() => document.body.innerText);
    expect(text.match(new RegExp(ID_RE)) ?? text.match(new RegExp(SHORT_RE)) ?? text.match(new RegExp(CID_RE)), `no call or customer id on screen (${where})`).toBeNull();
  };
  // a nav or link click inside a beat: the spotlight is released first, or it would stay over the next page
  const go = (id, target, o = {}) => n.show(id, target, async () => { await clearPointer(s); await target.click(); }, { actAt: 1200, hold: 1200, ...o });
  // polls `check` under a line (lit on `target` if given); still false 6 s after the line, the caption is cleared (no caption over 10 s) and polling goes on
  const waitUnder = async (line, check, timeout, what, target) => {
    if (target) await n.point(line, target, { hold: 1000 }); else await n.say(line);
    if (await expect.poll(check, { timeout: 6000, intervals: [1000] }).toBe(true).then(() => true, () => false)) return;
    await n.clearCaption();
    await expect.poll(check, { message: what, timeout, intervals: [1000] }).toBe(true);
  };
  const teamCount = async (label) => { // the number in a Team strip tile, e.g. "1 Not ready"
    const tiles = (await s.getByTestId('team-count').allInnerTexts()).map((t) => t.replace(/\s+/g, ' ').trim());
    const hit = tiles.map((t) => new RegExp(`^(\\d+)\\s*${label}$`).exec(t)).find(Boolean);
    if (!hit) throw new Error(`no "${label}" tile in: ${tiles.join(' | ')}`);
    return Number(hit[1]);
  };
  const deskBtn = (name) => desk.getByRole('button', { name, exact: true });
  // the offscreen desk: save a wrap-up if one opens within 3 s (isVisible() does not wait), then the status asked for
  const deskSettle = async (to) => {
    if (await deskBtn('Save wrap-up').waitFor({ state: 'visible', timeout: 3000 }).then(() => true, () => false)) {
      await pickOption(desk, desk.getByRole('combobox', { name: 'How did it end' }), 'resolved');
      await deskBtn('Save wrap-up').click();
      await expect(deskBtn('Save wrap-up')).toHaveCount(0, { timeout: 15000 });
      logWrite(kase.dir, 'the agent saved the wrap-up as resolved');
    }
    if (await statusButton(desk, to).getAttribute('aria-pressed') !== 'true') await setStatus(desk, kase.dir, to);
  };

  let ch = 0, chatting = false, chatId = null;
  try {
    // preflight: every new row, alert and review is this take's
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

    await s.goto(`${CONSOLE}/team`); // the only load of the seat
    await expect(s.getByRole('heading', { name: 'Team' })).toBeVisible();
    await expect(s.getByTestId('team-count')).toHaveCount(5);
    await s.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await demoTag(s);
    await n.marker();

    await test.step('open', async () => {
      await card(s, { title: 'A supervisor\'s shift', subtitle: 'Team, the wall, the queue, an alert, a score', tag: 'Demo data' }, { n, say: 'cold-1' });
      expect(await s.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
      await card(s, { title: 'A supervisor\'s shift', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n, say: 'seat' });
    });

    await test.step('team metrics', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'The team\'s numbers', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await idsHidden('team');
      await n.point('team-strip', s.getByRole('list', { name: 'Agents by state' }), { hold: 1500 });
      const tile = (measure) => s.locator(`[data-testid="team-tile"][data-measure="${measure}"]`);
      await expect(tile('service_level')).toContainText('Service level');
      await n.point('team-sl', tile('service_level'), { hold: 1500 });
      await expect(tile('asa_seconds')).toContainText('Average speed of answer');
      await n.point('team-asa', tile('asa_seconds'), { hold: 1500 });
      const before = await teamCount('Not ready');
      const away = setStatus(desk, kase.dir, 'Away', 'Break'); // offscreen: only the count it moves is narrated
      away.catch(() => {}); // awaited below
      await waitUnder('team-refresh', async () => (await teamCount('Not ready')) === before + 1, 45000, 'Not ready rises by one', s.locator('main').getByText(/Refreshes every 10 seconds/));
      await away;
      expect(await teamCount('Ready'), 'nobody is Ready').toBe(0);
      await kase.shot(s, '01-team');
      await n.point('team-not-ready', s.getByTestId('team-count').filter({ hasText: 'Not ready' }), { hold: 2000 });
    });

    await test.step('the wall', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'A chat arrives', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await go('wall-open', nav('Live wall'));
      await expect(s.getByRole('heading', { name: 'Floor', level: 1 })).toBeVisible();
      const empty = s.locator('main').getByText('No live calls', { exact: true });
      await expect(empty, 'the wall is empty').toBeVisible();
      const before = await liveIds(context, CONSOLE);
      chatting = true;
      // offscreen: the customer presses "Talk to a person" (the agent is Away, so the chat queues). Started once the clip and its 1.1 s tail end, no hold:
      // the row (about 1.5 s later) never shows under the lit "No live calls". Rehearsals: after the beat, 4.4 s of quiet; 1.5 s in, the row came
      // mid-line; at the clip's end, 0.5 s under the fading light
      const clip = loadDurations(`${kase.dir}/narration`)['wall-empty'] * 1000 + 1100;
      const asking = pause(s, clip).then(() => callerAsksForPerson(chat, kase.dir, CALLER, { line: 'person' }));
      asking.catch(() => {}); // awaited below
      await n.point('wall-empty', empty, { hold: 0 });
      await n.clearCaption(); // the caption "No live calls" must not stay over the row that comes next
      await asking;
      chatId = await newLiveCall(context, CONSOLE, before);
      const row = s.locator(`[data-testid="wall-row"][data-call-id="${chatId}"]`);
      await expect(row).toBeVisible({ timeout: 90000 });
      await expect(row.getByText('Chat', { exact: true }), 'the type says Chat').toBeVisible();
      await expect(row.getByTestId('wall-row-state'), 'the row is live').toHaveAttribute('data-state', 'live');
      await idsHidden('wall');
      await kase.shot(s, '02-wall');
      await n.point('wall-row', row, { hold: 2000, pad: 2 });
    });

    await test.step('the queue', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Someone is waiting', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await go('queue-open', nav('Queue and agents'));
      await expect(s.getByRole('heading', { name: 'Queue and agents' })).toBeVisible();
      const stat = (label) => s.getByTestId('queue-stat').filter({ hasText: label });
      const row = s.locator(`[data-testid="queue-waiting-row"][data-call-id="${chatId}"]`);
      const asked = Date.now();
      let nudged = false;
      await expect.poll(async () => { // the assistant may only ask a question first: the customer says it once more (as j4)
        if (await row.count()) return true;
        if (!nudged && Date.now() - asked > 45000) { nudged = true; await chat.locator('#msg').fill('Please connect me with a person.'); await chat.keyboard.press('Enter'); }
        return false;
      }, { message: 'the chat is queued', timeout: 120000, intervals: [1000] }).toBe(true);
      await expect(row.getByText('Queued')).toBeVisible();
      await expect(row.getByText('Asked for a person')).toBeVisible();
      await idsHidden('queue');
      await kase.shot(s, '03-queue');
      await n.point('queue-row', row, { hold: 2000, pad: 2 });
      await n.point('queue-waited', row.locator('td').nth(4), { hold: 1500, pad: 2 }); // the Waited cell; pad 2 keeps the cut-out off the header (j4 known imperfection)
      await expect(stat('Ready agents').locator('.stat-v'), 'Ready agents reads 0').toHaveText('0');
      await n.point('queue-ready', stat('Ready agents'), { hold: 1500 });
      await n.point('queue-longest', stat('Longest wait'), { hold: 1500 });
      // the Alerts list is fixed when its page loads: stay here until the alert exists
      await waitUnder('queue-target', async () => (await api('/api/alerts')).alerts.some((a) => a.call_id === chatId && a.kind === 'long_wait'), 150000, 'a Long wait alert for the chat');
    });

    await test.step('the alert', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'A long wait', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      await go('alerts-open', nav('Alerts'));
      await expect(s.getByRole('heading', { name: 'Alerts' })).toBeVisible();
      const alert = s.getByTestId('alert-row').filter({ hasText: 'Long wait' });
      await expect(alert, 'one Long wait alert').toHaveCount(1);
      await expect(alert).toContainText('The caller has waited a long time for a person.');
      // offscreen, under the next beats (the Alerts list is pinned at load): the agent comes back Ready, accepts the chat, hands it back to the AI
      // and saves the wrap-up, then goes Offline. j4's proven order: the person hands back before the customer ends the chat
      const taking = (async () => {
        await setStatus(desk, kase.dir, 'Ready');
        const offer = desk.getByRole('group', { name: 'Chat offer' });
        await expect(offer, 'the waiting chat is offered to the agent').toBeVisible({ timeout: 60000 });
        await offer.getByRole('button', { name: 'Accept' }).click();
        await expect(desk.getByTestId('desk-active')).toBeVisible({ timeout: 30000 });
        logWrite(kase.dir, 'the agent accepted the waiting chat');
        await deskBtn('Hand back to AI').click();
        await deskSettle('Offline');
        logWrite(kase.dir, 'the agent handed the chat back to the AI and is Offline');
      })();
      taking.catch(() => {}); // awaited below
      await idsHidden('alerts');
      await kase.shot(s, '04-alert');
      await n.point('alert-row', alert, { hold: 2000, pad: 2 });
      await go('alert-open', alert.getByRole('button', { name: /^Open call/ }), { actAt: 1400 });
      await expect(s).toHaveURL(new RegExp(`/wall/${chatId}$`));
      await expect(s.getByTestId('call-detail')).toBeVisible();
      const state = s.locator('dt').filter({ hasText: /^State$/ }).locator('xpath=following-sibling::dd[1]');
      await expect(state, 'the chat is live').toContainText('Live');
      await idsHidden('chat page');
      await n.point('alert-page', state, { hold: 2000, pad: 2 }); // pad 2: clear of the next row's pill (j4 known imperfection)
      const transcript = s.getByRole('region', { name: 'Transcript' });
      await expect(transcript, 'the transcript holds the customer\'s request').toContainText('I want to talk to a person');
      await n.point('alert-transcript', transcript.getByText(/I want to talk to a person/).first(), { hold: 2000 });
      await taking;
      await endCallerChat(chat); chatting = false; // offscreen: the customer ends the chat
      const ended = s.getByTestId('call-detail-ended');
      await expect(ended, 'the chat page says Chat ended').toContainText('Chat ended', { timeout: 60000 });
      await expect(ended).toContainText('The path and transcript below are final.');
      await n.point('chat-ended', ended, { hold: 2000 });
    });

    await test.step('score the chat', async () => {
      await chapterCard(s, n, { num: ++ch, title: 'Score the chat', subtitle: 'The supervisor\'s screen' }, { ms: 2400 });
      // the list is fixed when its page loads: the chat must be listed before it opens
      let listed = [];
      await expect.poll(async () => { listed = (await api('/api/reviews?state=unreviewed')).reviews; return reviewIndex(listed, chatId) > -1; }, { message: 'the chat is in the unreviewed list', timeout: 60000, intervals: [1000] }).toBe(true);
      await go('quality-open', nav('Quality'));
      await expect(s.getByRole('heading', { name: 'Quality' })).toBeVisible();
      await expect(s.getByRole('group', { name: 'Show calls' }).getByRole('button', { name: 'Unreviewed' })).toHaveAttribute('aria-pressed', 'true');
      const note = s.locator('main').getByText('No AI verdict exists yet. Your score is the record.');
      await n.point('quality-note', note, { hold: 1500 });
      const row = s.getByRole('table', { name: 'Calls to review' }).locator('tbody tr').nth(reviewIndex(listed, chatId));
      await expect(row).toContainText('Unreviewed');
      await idsHidden('quality list');
      await n.show('quality-row', row, async () => { await clearPointer(s); await row.click(); }, { actAt: 2600, hold: 800, pad: 2 });
      await expect(s, 'the row opened is the chat that waited').toHaveURL(new RegExp(`/quality/${chatId}$`));
      const audit = s.locator('main').getByText('Opening this review is recorded in the audit log.');
      await expect(audit).toBeVisible();
      await expect(s.locator('main').getByText('You handled this call, so someone else must score it'), 'the supervisor never handled the chat').toHaveCount(0);
      await idsHidden('review');
      await n.point('review-audit', audit, { hold: 1500 });
      const yours = s.getByRole('region', { name: 'Your score' });
      await yours.evaluate((el) => { el.style.zoom = '0.85'; }); // j4 take 1: at 1.0 the lit region is taller than the viewport
      await n.show('score', yours, async () => {
        for (const [item, result] of SCORE) { await s.getByRole('radiogroup', { name: item }).getByRole('radio', { name: result, exact: true }).click(); await pause(s, 400); }
      }, { actAt: 1500, hold: 1200 });
      await expect(s.locator('main').getByText('5 of 5 scored')).toBeVisible();
      await yours.evaluate((el) => { el.style.zoom = ''; }); // j4 take 2: drop the zoom before Save, or the light sits on an empty spot
      const save = s.getByRole('button', { name: 'Save score' });
      await expect(save).not.toHaveAttribute('aria-disabled', 'true');
      if (!SCORE_FOR_GOOD) { console.log('rehearsal: stopped before Save score (DEMO_SCORE=1 saves it)'); await n.point('save', save, { hold: 800 }); return; }
      await n.show('save', save, () => save.click(), { actAt: 600, hold: 800 });
      const by = s.locator('main').getByText(/^Scored by .+, /);
      await expect(by).toBeVisible({ timeout: 15000 });
      logWrite(kase.dir, 'quality score saved on the chat of this take (no delete)');
      await kase.shot(s, '05-scored');
      await n.point('saved', by, { hold: 2500 });
    });

    await test.step('close', async () => {
      const tail = { title: 'What this does not show', subtitle: 'The agent\'s and the customer\'s screens. Listening in, whispering and taking over a call. An AI quality verdict. A guard lock alert.', tag: 'Demo data' };
      await card(s, tail, { n, say: 'next', keep: true }); // the video ends on it
      await pause(s, 800);
    });
  } finally {
    n.write();
    if (chatting) await endCallerChat(chat);
    await deskBtn('Hand back to AI').click({ timeout: 2000 }).catch(() => {});
    await deskSettle('Offline').catch((e) => console.log(`cleanup: the agent desk did not reach Offline (${e.message.split('\n')[0]}): set demo-agent-1 Offline by hand`));
  }
});
