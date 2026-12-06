// Demo the-observer-reads-the-call: one seat on camera (demo-sup-1), the callers off camera (filled chats, synthetic). Read demos/the-observer-reads-the-call/README.md first.
// The story: a calm chat raises no alert; an upset chat raises "Needs attention" on Alerts while it is live; the call stays live (the observer is signal-only);
// afterwards the alert is gone and the Quality review lists no signals. Nothing is claimed that is not on the supervisor's screen.
// Needs the `observer` compose profile RUNNING with model access (README, "Before recording"). Off camera, before the marker, a probe chat checks it end to end:
// no observer_frustrated alert for the probe, no take. Writes: three chats (call records, model calls, observer calls). No score is saved, no flow or setting changed.
// Refuses without DEMO_CONFIRM=1 and under DEMO_FIXTURES (live only).
import { test, expect, signIn, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { endCallerChat, logWrite } from './desk-common.mjs';
import { getJson, liveIds, newLiveCall, openChat } from './sv-lib.mjs';

const ID = 'the-observer-reads-the-call';
const LINE = 'Branch hours and fees';
const CALM = 'When is a branch open on Saturday?';
const UPSET = ['I have been charged a fee again, and nobody has explained why.', 'This is the third time I have called about it. I am really fed up.', 'This is unacceptable. I am angry and I want this fixed now.'];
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
const reviewIndex = (reviews, cid) => [...reviews].sort((a, b) => Number(b.verdict === 'flagged') - Number(a.verdict === 'flagged') || Date.parse(b.ended_at) - Date.parse(a.ended_at)).findIndex((r) => r.call_id === cid);

test(`${ID} the observer reads the call: a calm caller raises no alert, an upset caller raises one while live, nothing is kept afterwards`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: live only. The alert comes from the observer service reading a real chat; there is no fixture path.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts three live chats and spends model calls (the observer\'s too). Set DEMO_CONFIRM=1.');

  const sup = await kase.open('supervisor', { initScript: MASK_IDS });
  const { context } = sup, s = sup.page;
  const cust = await kase.open('customer');
  const c = cust.page;
  for (const p of [s, c]) p.setDefaultTimeout(30000);
  const n = narrator(kase, loadLines(ID), { page: s, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  const api = (path) => getJson(context, CONSOLE, path);
  const nav = (name) => s.getByRole('navigation', { name: 'Main' }).getByRole('link', { name, exact: true });
  const idsHidden = async (where) => {
    const text = await s.evaluate(() => document.body.innerText);
    expect(text.match(new RegExp(ID_RE)) ?? text.match(new RegExp(SHORT_RE)) ?? text.match(new RegExp(CID_RE)), `no call or customer id on screen (${where})`).toBeNull();
  };
  const go = (id, target, o = {}) => n.show(id, target, async () => { await clearPointer(s); await target.click(); }, { actAt: 1200, hold: 1200, ...o });
  const waitUnder = async (line, check, timeout, what) => {
    await n.say(line);
    if (await expect.poll(check, { timeout: 6000, intervals: [1000] }).toBe(true).then(() => true, () => false)) return;
    await n.clearCaption();
    await expect.poll(check, { message: what, timeout, intervals: [1000] }).toBe(true);
  };

  const bots = c.locator('.msg.bot .b'), typing = c.locator('.typing');
  const startChat = async () => {
    await openChat(c);
    const radio = c.getByRole('radio', { name: new RegExp(`^${LINE}`) });
    await expect(radio, `the line "${LINE}" is offered`).toBeVisible({ timeout: 30000 });
    await radio.check();
    await expect(radio).toBeChecked();
  };
  const send = async (text) => {
    const before = await bots.count();
    await c.locator('#msg').fill(text);
    await c.keyboard.press('Enter');
    await expect(c.locator('.msg.me .b').last()).toHaveText(text);
    return before;
  };
  const reply = async (before) => {
    await expect.poll(() => bots.count(), { message: 'the assistant replies', timeout: 120000 }).toBeGreaterThan(before);
    await expect(typing).toHaveCount(0, { timeout: 120000 });
    await pause(c, 800);
  };
  const ask = async (text) => reply(await send(text));
  const callAlerts = async (id) => (await api('/api/alerts')).alerts.filter((a) => a.call_id === id);
  const observerAlert = async (id) => (await callAlerts(id)).some((a) => a.kind === 'observer_frustrated');
  const endChat = () => endCallerChat(c);

  let chatting = false;
  try {
    await signIn(context, 'supervisor');
    expect(await liveIds(context, CONSOLE), 'no live call on the stack').toEqual([]);
    expect((await api('/api/alerts')).alerts, 'no open alert').toEqual([]);

    await test.step('probe: the observer reaches an upset chat (off camera)', async () => {
      const before = await liveIds(context, CONSOLE);
      await startChat();
      chatting = true;
      await ask(UPSET[0]);
      const probe = await newLiveCall(context, CONSOLE, before);
      for (const line of UPSET.slice(1)) {
        if (await observerAlert(probe)) break;
        await ask(line);
      }
      await expect.poll(() => observerAlert(probe), { message: 'no observer_frustrated alert for the probe chat: the observer service is not running, has no model login, or read the lines as calm (README, "Before recording"). Nothing was filmed.', timeout: 60000, intervals: [2000] }).toBe(true);
      await endChat(); chatting = false;
      await expect.poll(() => liveIds(context, CONSOLE), { message: 'the probe chat ended', timeout: 60000 }).toEqual([]);
      expect((await api('/api/alerts')).alerts, 'the probe left no alert (an alert shows only while its call is live)').toEqual([]);
      logWrite(kase.dir, 'one probe chat with the upset lines, ended');
    });

    await s.goto(`${CONSOLE}/alerts`);
    await expect(s.getByRole('heading', { name: 'Alerts' })).toBeVisible();
    await s.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await demoTag(s);
    await n.marker();
    const emptyAlerts = s.locator('main').getByText('No alerts right now', { exact: true });
    const turns = s.getByTestId('call-detail-turn');
    const agentTurns = turns.and(s.locator('[data-who="agent"]'));
    const transcript = s.getByRole('region', { name: 'Transcript' });
    const state = s.locator('dt').filter({ hasText: /^State$/ }).locator('xpath=following-sibling::dd[1]');

    await test.step('open', async () => {
      await n.say('cold-1');
      expect(await s.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
      await n.say('seat');
      await expect(emptyAlerts, 'Alerts is empty').toBeVisible();
      await idsHidden('alerts');
      await n.point('alerts-empty', emptyAlerts, { hold: 1000 });
    });

    let calmId = '', upsetId = '';
    await test.step('the calm caller', async () => {
      const before = await liveIds(context, CONSOLE);
      chatting = true;
      const asking = (async () => { await startChat(); await ask(CALM); })();
      asking.catch(() => {});
      await n.say('calm-start');
      await asking;
      calmId = await newLiveCall(context, CONSOLE, before);
      await go('wall-open', nav('Live wall'));
      await expect(s.getByRole('heading', { name: 'Floor', level: 1 })).toBeVisible();
      const row = s.locator(`[data-testid="wall-row"][data-call-id="${calmId}"]`);
      await expect(row).toBeVisible({ timeout: 30000 });
      await expect(row.getByTestId('wall-row-state'), 'the row is live').toHaveAttribute('data-state', 'live');
      await idsHidden('wall');
      await go('calm-open', row);
      await expect(s).toHaveURL(new RegExp(`/wall/${calmId}$`));
      await expect(transcript, 'the transcript holds the question').toContainText('open on Saturday');
      await expect(agentTurns.first(), 'an assistant turn').toBeVisible();
      await idsHidden('calm page');
      await kase.shot(s, '01-calm-call');
      await n.point('calm-page', transcript, { hold: 1500, pad: 4 });
      await go('alerts-again', nav('Alerts'));
      await expect(s.getByRole('heading', { name: 'Alerts' })).toBeVisible();
      await expect(emptyAlerts, 'a calm caller raised no alert').toBeVisible();
      expect(await callAlerts(calmId), 'no alert for the calm call (a weak-quality alert would land here too: README)').toEqual([]);
      await idsHidden('alerts calm');
      await kase.shot(s, '02-no-alert');
      await n.point('alerts-calm', emptyAlerts, { hold: 1500 });
    });

    await test.step('the upset caller', async () => {
      await endChat(); chatting = false;
      await expect.poll(async () => (await liveIds(context, CONSOLE)).includes(calmId), { message: 'the calm chat ended', timeout: 60000 }).toBe(false);
      const before = await liveIds(context, CONSOLE);
      const first = (async () => { await startChat(); chatting = true; await ask(UPSET[0]); })();
      first.catch(() => {});
      await n.say('upset-start');
      await first;
      upsetId = await newLiveCall(context, CONSOLE, before);
      await go('wall-again', nav('Live wall'));
      const row = s.locator(`[data-testid="wall-row"][data-call-id="${upsetId}"]`);
      await expect(row).toBeVisible({ timeout: 30000 });
      await idsHidden('wall 2');
      await go('upset-open', row);
      await expect(s).toHaveURL(new RegExp(`/wall/${upsetId}$`));
      const said = async (id, text, re) => {
        const sent = await send(text);
        const turn = turns.filter({ hasText: re }).first();
        await expect(turn, 'the caller\'s line is on the page').toBeVisible({ timeout: 30000 });
        await expect(turn).toHaveAttribute('data-who', 'caller');
        await turn.evaluate((el) => el.scrollIntoView({ block: 'center' }));
        const replying = reply(sent);
        replying.catch(() => {});
        await n.point(id, turn, { hold: 1200, pad: 4 });
        await replying;
      };
      await said('upset-fed-up', UPSET[1], /fed up/i);
      await said('upset-angry', UPSET[2], /unacceptable/i);
      await waitUnder('alert-wait', () => observerAlert(upsetId), 90000, 'an observer_frustrated alert for the upset call');
      expect((await callAlerts(upsetId)).map((a) => a.kind), 'one alert, from the observer, no lock').toEqual(['observer_frustrated']);
    });

    await test.step('the alert, while live', async () => {
      await go('alerts-go', nav('Alerts'));
      await expect(s.getByRole('heading', { name: 'Alerts' })).toBeVisible();
      const rows = s.getByTestId('alert-row');
      await expect(rows, 'one alert row').toHaveCount(1);
      await expect(rows).toContainText('Needs attention');
      await expect(rows).toContainText('See the call for details');
      expect(await rows.innerText(), 'the row names no mood').not.toMatch(/frustrated|angry|distressed|calm/i);
      await idsHidden('alert');
      await kase.shot(s, '03-alert');
      await n.point('alert-row', rows.getByText('Needs attention'), { hold: 1200, pad: 4 });
      await n.point('alert-detail', rows.getByText('See the call for details'), { hold: 1500, pad: 4 });
      await go('alert-open', rows.getByRole('button', { name: /^Open call/ }), { actAt: 1400 });
      await expect(s).toHaveURL(new RegExp(`/wall/${upsetId}$`));
      await expect(s.getByTestId('call-detail')).toBeVisible();
      await expect(state, 'the call is live').toContainText('Live');
      expect(await s.getByTestId('call-detail').innerText(), 'no lock on the call page').not.toMatch(/locked|guard/i);
      const callerTurns = await turns.and(s.locator('[data-who="caller"]')).count();
      expect(callerTurns, 'three caller lines').toBe(3);
      expect(await agentTurns.count(), 'the assistant answered every caller line').toBeGreaterThanOrEqual(callerTurns);
      await idsHidden('upset page');
      await kase.shot(s, '04-still-live');
      await n.point('still-live', state, { hold: 1500, pad: 2 });
      const lastReply = agentTurns.last();
      await lastReply.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await n.point('not-locked', lastReply, { hold: 1500, pad: 4 });
    });

    await test.step('afterwards', async () => {
      await endChat(); chatting = false;
      const ended = s.getByTestId('call-detail-ended');
      await expect(ended, 'the page says the chat ended').toContainText('Chat ended', { timeout: 60000 });
      await expect(ended).toContainText('This call is over.');
      await n.point('chat-ended', ended, { hold: 1500 });
      await go('alerts-gone', nav('Alerts'), { actAt: 600 });
      await expect(s.getByRole('heading', { name: 'Alerts' })).toBeVisible();
      await expect(emptyAlerts, 'the alert is gone once the call is over').toBeVisible();
      expect(await callAlerts(upsetId)).toEqual([]);
      await kase.shot(s, '05-alert-gone');
      let listed = [];
      await expect.poll(async () => { listed = (await api('/api/reviews?state=unreviewed')).reviews; return reviewIndex(listed, upsetId) > -1; }, { message: 'the upset call is in the unreviewed list', timeout: 60000, intervals: [1000] }).toBe(true);
      await go('quality-open', nav('Quality'));
      await expect(s.getByRole('heading', { name: 'Quality' })).toBeVisible();
      await expect(s.getByRole('group', { name: 'Show calls' }).getByRole('button', { name: 'Unreviewed' })).toHaveAttribute('aria-pressed', 'true');
      const qrow = s.getByRole('table', { name: 'Calls to review' }).locator('tbody tr').nth(reviewIndex(listed, upsetId));
      await expect(qrow).toContainText('Unreviewed');
      await idsHidden('quality list');
      await n.show('quality-row', qrow, async () => { await clearPointer(s); await qrow.click(); }, { actAt: 1000, hold: 800, pad: 2 });
      await expect(s, 'the review opened is the upset call').toHaveURL(new RegExp(`/quality/${upsetId}$`));
      const none = s.locator('main').getByText('No signals on this call.');
      await expect(none).toBeVisible();
      await none.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await idsHidden('review');
      await kase.shot(s, '06-no-signals');
      await n.point('quality-none', none, { hold: 2000, pad: 6 });
      await n.say('limits-1');
      await n.say('limits-2');
      await pause(s, 800);
    });
  } finally {
    n.write();
    if (chatting) await endChat();
  }
});
