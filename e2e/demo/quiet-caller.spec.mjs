// Demo quiet-caller, narrated, one seat. Storyboard and owner steps: demos/quiet-caller/README.md.
// The caller page calls a line and the microphone stays silent (the mixer's microphone carries silence; no WAV is played). The assistant greets,
// hears nothing, and when the start step's timeout fires it says the fixed line LAPSE ("I haven't heard from you, so I'm going to end the call
// now. Goodbye.", synapse/workers/lines.py) and ends the call (flow_direct.py: a timeout into a line-less end step says LAPSE first).
// NEEDS AN OWNER STEP: every shipped line waits 1800 s on its start step. The owner binds one caller-page line to a version whose start step has a
// short timeout (see the README). The preflight reads that binding through the console API as supervisor (lines.read, flows.read) and refuses otherwise.
// Changes nothing but a call record. Refuses without DEMO_CONFIRM=1. Live only (no voice fixture). No WAVs.
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_QUIET_LINE=general npx playwright test -c demo/playwright.config.mjs --headed demo/quiet-caller.spec.mjs
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE } from './lib.mjs';
import { MIXER_INIT, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, loadDurations, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { liveIds, newLiveCall, getJson } from './sv-lib.mjs';
import { COVER, RELABEL, voiceCall } from './cx-voice.mjs';

const ID = 'quiet-caller';
const LINE_ID = process.env.DEMO_QUIET_LINE ?? 'general';
// the caller page's labels (synapse/customer/routes_table.py LINES): the console's line labels can differ
const PAGE_LABEL = { main: 'Main line', lost_card: 'Lost or stolen card', product: 'Product questions', person: 'Talk to a person', chat_to_call: 'Chat, then call',
  balance: 'Balance and recent activity', dispute: 'Dispute a charge', replace_card: 'Replace a card', loans: 'Loans and rates', general: 'Branch hours and fees' };
const MAX_S = Number(process.env.DEMO_QUIET_MAX_S ?? 40); // the plan's 0:45: the wait must stay short
const GREETING = /through to Synapse Bank/i, LAPSE = /haven't heard from you, so I'm going to end the call now\. Goodbye\./i;
const WAIT_LINES = ['silent-1', 'silent-2'];

test(`${ID} a caller who says nothing hears a fixed goodbye, never silence`, async ({ kase }) => {
  test.setTimeout(10 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places a live voice call. Set DEMO_CONFIRM=1.');
  const label = PAGE_LABEL[LINE_ID];
  if (!label) throw new Error(`DEMO_QUIET_LINE=${LINE_ID} is not a caller-page line (${Object.keys(PAGE_LABEL).join(', ')})`);
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };

  const api = await request.newContext();
  const apiCtx = { request: api };
  await signIn(apiCtx, 'supervisor');
  expect(await liveIds(apiCtx, CONSOLE), 'no live call on the stack').toEqual([]);
  // preflight: the line's start step must time out soon, into an end step that has no line of its own (else LAPSE is not said)
  const bound = (await getJson(apiCtx, CONSOLE, '/api/lines')).items.find((l) => l.id === LINE_ID);
  if (!bound) throw new Error(`no line ${LINE_ID} in /api/lines`);
  const g = (await getJson(apiCtx, CONSOLE, `/api/flows/${bound.flow}/versions/${bound.version}`)).graph;
  const start = g.nodes.find((n) => n.id === g.start);
  const edge = g.edges.find((e) => e.from === g.start && e.event === 'timeout');
  const end = edge && g.nodes.find((n) => n.id === edge.to);
  const timeoutS = start?.timeout_s;
  if (!(timeoutS <= MAX_S) || !end || end.type !== 'end' || end.line || edge.line) {
    throw new Error(`refused: line ${LINE_ID} is bound to ${bound.flow} ${bound.version}, whose start step waits ${timeoutS} s (the demo needs <= ${MAX_S} s) `
      + 'and must time out into an end step with no line. Owner step: README "Owner steps".');
  }
  const need = 6 + WAIT_LINES.reduce((t, id) => t + dur[id] + 1.5, 0); // the greeting (about 4 s) plus the wait lines, all before the goodbye
  if (need > timeoutS - 2) throw new Error(`the wait lines need ${need.toFixed(1)} s and the line times out after ${timeoutS} s: shorten them or raise the timeout`);

  const cust = await kase.open('customer', { initScript: MIXER_INIT + COVER + RELABEL });
  const page = cust.page;
  page.setDefaultTimeout(30000);
  const nc = narrator(kase, lines, { page, seat: 'customer', ...opts });
  const call = voiceCall(page, apiCtx, nc, dur);
  const callPanel = page.getByRole('region', { name: 'Call us' });
  const lineRadio = page.getByRole('radio', { name: new RegExp(`^${label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`) });
  let saved = 0;
  try {
    await page.goto(CALLER);
    await page.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await demoTag(page);
    const tab = page.getByRole('tab', { name: 'Call us' });
    if (await tab.isVisible()) await tab.click();
    await expect(callPanel).toBeVisible({ timeout: 30000 });
    await page.bringToFront();
    await nc.marker();

    await test.step('open', async () => {
      await card(page, { title: 'A quiet caller', subtitle: 'A caller who says nothing still hears a goodbye.', tag: 'Demo data' }, { n: nc, say: 'cold-1' });
      await card(page, { title: 'A quiet caller', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: 'title' });
    });

    await test.step('1 a silent call', async () => {
      await chapterCard(page, nc, { num: 1, title: 'A silent call', subtitle: 'The customer\'s screen. Listen to the call.' }, { ms: 2400 });
      await expect(lineRadio, `the line ${label} is offered`).toBeVisible();
      await nc.show('line', lineRadio.locator('xpath=ancestor::label[1]'), () => lineRadio.check(), { actAt: 1200, hold: 800, pad: 4 });
      const before = await liveIds(apiCtx, CONSOLE);
      const callBtn = callPanel.getByRole('button', { name: 'Call us', exact: true });
      await nc.show('call', callBtn, async () => { await callBtn.click(); await clearPointer(page); }, { actAt: 1000, hold: 300 });
      await expect(callPanel.getByText('On a call').first(), 'the call is live').toBeVisible({ timeout: 60000 });
      const t0 = Date.now();
      call.id = await newLiveCall(apiCtx, CONSOLE, before);
      await call.said(GREETING, 0, 'the greeting');
      await call.listen(0, 'greeting');
      for (const id of WAIT_LINES) await nc.say(id); // the narrator is not in the microphone (narration-kit.md): the caller stays silent
      await nc.clearCaption();
      await call.said(LAPSE, 0, 'the fixed goodbye after the silence (LAPSE)', (timeoutS + 30) * 1000);
      console.log(`goodbye ${((Date.now() - t0) / 1000).toFixed(1)} s after the call went live; start step timeout ${timeoutS} s`);
      const tr = await call.transcript();
      expect(tr.filter((x) => x.who === 'caller'), 'the caller said nothing').toEqual([]);
      expect(tr.filter((x) => x.who === 'agent').map((x) => x.text).join(' '), 'only the greeting and the goodbye were said').toMatch(new RegExp(`${GREETING.source}[\\s\\S]*${LAPSE.source}`, 'i'));
      await expect.poll(async () => (await call.record()).state, { message: 'call-state ended the call', timeout: 60000, intervals: [1000] }).toBe('ended');
      expect((await call.record()).path.map((p) => p.event), 'the path took the timeout edge').toContain('timeout');
      const ended = callPanel.getByText('Call ended').first();
      await expect(ended, 'the caller page shows the call ended').toBeVisible({ timeout: 60000 });
      await kase.shot(page, '01-ended');
      await ended.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await nc.point('goodbye', ended, { hold: 2000 });
      await card(page, { title: 'A quiet caller', subtitle: 'Greeted, then a fixed goodbye. The call never ends in silence. Try it: GUIDE.md', tag: 'Demo data' }, { n: nc, say: 'close', keep: true });
      await pause(page, 800);
      saved = await saveCallAudio(page, kase.dir, 'call-audio-customer');
      expect(saved, 'the customer audio was recorded').toBeGreaterThan(10000);
    });
  } finally {
    writeCueLog(kase.dir, log);
    try {
      if (!saved) await saveCallAudio(page, kase.dir, 'call-audio-customer').catch(() => {});
      await page.evaluate(() => { const c = document.getElementById('demo-card'); if (c) c.style.pointerEvents = 'none'; }).catch(() => {});
      await callPanel.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 3000 }).catch(() => {});
    } finally {
      await api.dispose();
    }
  }
});
