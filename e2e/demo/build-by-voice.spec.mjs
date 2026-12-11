// Demo build-by-voice: an admin speaks a flow request into the Builder chat (the mixer's `say` plays a Kokoro WAV as the microphone), the speech becomes a
// chat message, the assistant's proposal is saved as a draft by voice mode, and the draft is released the usual way (review, submit, gate, test, live, history).
// Live only; refuses without DEMO_CONFIRM=1. DEMO_SUFFIX (letters, e.g. _va) names the spoken flow; DEMO_ADMIN picks the admin (default demo-admin-2:
// the studio holds three open Builder chats per admin, so each take opens one and closes it at the end).
// DEMO_WAV: the spoken request (scripts/demo_caller_wavs.sh with DEMO_SET=voice-request, see demos/build-by-voice/GUIDE.md).
// DEMO_ONLY=talk: stop after the proposal (rehearsal: no release). DEMO_FLOW + DEMO_ONLY=release: release an existing draft.
// Seats: 'voice' (cards to the reply wait, with the mixer's call-audio.webm), 'proposal', 'gate'. Waits (the assistant, the gate) are cut at seat markers:
// scripts/demo_split_seats.mjs splits voice.webm at them (see GUIDE.md).
import { readFileSync, statSync } from 'node:fs';
import { test, expect as baseExpect, signIn, chatCloser, CONSOLE } from './lib.mjs';
import { narrator, loadLines, loadDurations, writeCueLog } from './narrate.mjs';
import { demoTag, clearPointer } from './ui.mjs';
import { card } from './cards.mjs';
import { COVER } from './cx-voice.mjs';
import { MIXER_INIT, say as mixSay, saveCallAudio } from './audio-mixer.mjs';
import { begin, getJson } from './sv-lib.mjs';
import { parseRoster } from './roles.mjs';

const ID = 'build-by-voice';
const USER = process.env.DEMO_ADMIN ?? 'demo-admin-2';
const SFX = process.env.DEMO_SUFFIX ?? '';
const ONLY = process.env.DEMO_ONLY ?? '';
const WAV = process.env.DEMO_WAV ?? `${process.env.DEMO_OUT ?? ''}/${ID}/wav/request.wav`;
const expect = baseExpect.configure({ timeout: 30000 });
const HOURS = 'branch_hours_helper', TOOL = 'fnd_hours';

test(`${ID} speak a flow request to the Builder chat, review the draft and release it`, async ({ kase }) => {
  test.setTimeout(30 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this saves a studio draft, publishes it to live and spends model calls. Set DEMO_CONFIRM=1.');
  const password = parseRoster(readFileSync(process.env.DEMO_ROSTER ?? new URL('../../secrets/demo-roster.md', import.meta.url).pathname, 'utf8'))[USER];
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, tailMs: 1000, gap: 800 };

  const { context, page } = await kase.open('voice', { initScript: `if (!sessionStorage.getItem('nomix')) { ${MIXER_INIT}\n${COVER}\n }` });
  page.setDefaultTimeout(30000);
  const chats = chatCloser(context);
  await signIn(context, USER);
  const wrote = begin(kase.dir);

  const btn = (name, root = page) => root.getByRole('button', { name, exact: true });
  const mark = () => demoTag(page);
  const go = async (path) => { await page.goto(`${CONSOLE}${path}`); await expect(page.getByRole('main').getByRole('heading').first()).toBeVisible(); await mark(); };
  let n;
  const seat = async (name) => {
    n = narrator(kase, lines, { page, seat: name, ...opts });
    // the first seat reuses the mixer's marker (its recorder started at page load); later seats draw their own
    if (log.marker) await page.evaluate(() => { if (window.__mix) window.__mix.t0 = 0; });
    await n.marker();
    return n;
  };
  const point = (id, target, o = {}) => n.point(id, target, { hold: 1500, ...o });
  const act = (id, target, action = () => target.click(), o = {}) => n.show(id, target, async () => { await clearPointer(page); await action(); }, { hold: 1000, pad: 6, ...o });

  // ---- the version row of the open object (as in the-flow.spec.mjs)
  const row = (v = 1) => page.getByTestId(`wf-version-v00${v}`);
  const menuClick = async (label, v = 1) => {
    await btn(label, row(v)).or(btn(`More actions for v${v}`, row(v))).first().waitFor();
    await page.waitForTimeout(500);
    if (await btn(label, row(v)).isVisible()) await btn(label, row(v)).click();
    else { await btn(`More actions for v${v}`, row(v)).click(); await page.getByRole('menuitem', { name: label }).click(); }
    await page.getByRole('dialog').getByRole('button', { name: label, exact: true }).click();
  };
  const step = (label, v = 1) => btn(label, row(v)).or(btn(`More actions for v${v}`, row(v))).first();
  const stepUp = async () => {
    const d = page.getByRole('dialog', { name: 'Confirm it is you' });
    await d.getByLabel('Password').pressSequentially(password, { delay: 30 });
    await btn('Confirm', d).click();
  };
  const gateDone = async (v = 1) => {
    const pass = row(v).getByText('Gate passed'), bad = row(v).getByText('Gate failed');
    await expect.poll(async () => {
      if (await bad.isVisible()) throw new Error('the gate failed');
      if (await pass.isVisible()) return true;
      await page.waitForTimeout(4000);
      await page.reload(); await row(v).waitFor(); await mark();
      return false;
    }, { message: 'the gate passed', timeout: 300000, intervals: [2000] }).toBe(true);
  };
  const toTest = async (v = 1) => { await menuClick('Promote to test', v); await expect(row(v).getByText(`Test v${v}`)).toBeVisible(); };
  const toLive = async (v = 1, pause = 0) => {
    await menuClick('Promote to live', v);
    const d = page.getByRole('dialog', { name: 'Confirm it is you' });
    await expect(d.or(row(v).getByText(`Live v${v}`)).first()).toBeVisible();
    if (await d.isVisible()) { await page.waitForTimeout(pause); await stepUp(); }
    await expect(row(v).getByText(`Live v${v}`)).toBeVisible();
  };
  const gateCard = () => page.getByText(/^Gate result for v\d+$/).locator('xpath=ancestor::section[1]');

  let FLOW = process.env.DEMO_FLOW ?? '';
  try {
    for (const [kind, id] of [['agent', HOURS], ['tool', TOOL]]) {
      const v = (await getJson(context, CONSOLE, `/api/studio/blocks/${kind}/${id}/versions`)).items ?? [];
      expect(v.some((x) => x.state === 'active'), `${kind} ${id} is live`).toBe(true);
    }
    const flowsNow = async () => new Set((await getJson(context, CONSOLE, '/api/studio/blocks?limit=300')).items.filter((o) => o.kind === 'flow').map((o) => o.name));
    const before = await flowsNow();
    const status = page.getByRole('status', { name: 'Voice input' });
    const msg = page.getByRole('textbox', { name: 'Message to the assistant' });

    if (ONLY !== 'release') {
      // ---- 1 opening: one concept card of the four stops
      await page.goto(`${CONSOLE}/builder`);
      await expect(page.getByRole('main').getByRole('heading').first()).toBeVisible();
      await mark();
      await page.waitForTimeout(1500); // the screencast runs before the black sync marker
      await seat('voice');
      n.chapter('Build by voice');
      await card(page, {
        title: 'Build by voice', subtitle: 'Speaking changes how we ask. It does not change who approves.',
        diagram: [{ label: 'Our voice' }, { label: 'Text' }, { label: 'Draft flow' }, { label: 'Review', beside: ['Gate', 'Test', 'Live'] }],
      }, { n, say: ['open-idea', 'open-steps', 'open-rule'] });

      // ---- 2 the chat
      n.chapter('Open the chat');
      await act('chat-open', btn('Start chat'), async () => { await btn('Start chat').click(); await expect(msg).toBeVisible(); }, { hold: 500 });
      await point('chat-box', msg);

      // ---- 3 voice on
      n.chapter('Voice on');
      const start = btn('Start voice input');
      await act('voice-start', start, () => start.click(), { hold: 800 });
      await expect(status).toContainText('Listening');
      await point('voice-status', status);
      await point('voice-banner', page.getByText(/^Voice is on:/).first(), { hold: 2000 });

      // ---- 4 we speak
      n.chapter('We speak');
      await n.say('voice-ask');
      await page.waitForTimeout(300);
      const speechMs = Math.round(((statSync(WAV).size - 44) / 32000) * 1000);
      const t0 = Date.now();
      const spoke = mixSay(page, WAV, 'request');
      await expect(status).toContainText('Hearing you');
      // said near the end of the speech: the mux holds a line over call speech until it ends, so the picture shows Hearing you while the voice finishes
      await page.waitForTimeout(Math.max(0, speechMs - Math.round(dur['voice-hearing'] * 1000) - 1500 - (Date.now() - t0)));
      await point('voice-hearing', status, { hold: 0, gap: 0 });
      await spoke;
      // the line starts as the speech ends: the status reads Writing down only for a few seconds (the text arrives fast), and the layout moves when it does, so no spotlight
      await n.say('voice-writing');
      const mine = page.getByRole('log', { name: /./ }).locator('li[data-who="admin"]').last();
      await expect(mine).toBeVisible({ timeout: 60000 });
      expect(await msg.inputValue(), 'the box stayed empty').toBe('');
      await point('voice-sent', mine, { hold: 2000 });

      // ---- 5 the reply
      const proposal = page.getByRole('article', { name: /^Proposed change to / }).last();
      const ready = expect(proposal, 'the assistant proposed a draft').toContainText('Saved as draft', { timeout: 240000 }).then(() => true);
      await n.whileWaiting('reply-wait', ready);
      await expect(page.getByRole('status', { name: 'Assistant job' })).not.toContainText('Working', { timeout: 180000 });
      await page.waitForTimeout(1500);
      expect(await saveCallAudio(page, kase.dir, 'call-audio'), 'the voice was recorded').toBeGreaterThan(10000);

      await page.evaluate(() => sessionStorage.setItem('nomix', '1')); // a reload (the gate poll) must not start a recorder or flash a marker
      await seat('proposal');
      n.chapter('The proposal');
      FLOW = ((await proposal.getByRole('heading').first().textContent()) ?? '').replace(/^.*Proposed change to /, '').replace(/^Untrusted text:\s*/, '').trim();
      console.log(`proposal ${FLOW}`);
      const draft = await (await context.request.get(`${CONSOLE}/api/studio/blocks/flow/${FLOW}/draft`)).json();
      const steps = draft.body.steps;
      const ofType = (t) => Object.entries(steps).filter(([, s]) => s.type === t);
      console.log(`draft ${FLOW}: ${JSON.stringify(steps)}`);
      expect(before.has(FLOW), 'the flow id is new').toBe(false);
      wrote(`flow ${FLOW}`);
      expect([ofType('agent').length, ofType('escalate').length, ofType('end').length], 'one agent, one person, one end step').toEqual([1, 1, 1]);
      const [aName, a] = ofType('agent')[0];
      expect(a.agent, 'the agent step uses branch_hours_helper').toBe(HOURS);
      expect(JSON.stringify(a), 'the agent step has the tool').toContain(TOOL);
      expect(a.on?.handoff_human, 'a request for a person leads to the person step').toBe(ofType('escalate')[0][0]);
      expect(Object.values(a.on ?? {}).includes(ofType('end')[0][0]), 'an exit leads to the end step').toBe(true);
      console.log(`agent step ${aName} exits ${JSON.stringify(a.on)}`);

      await point('reply-text', page.getByRole('log', { name: /./ }).locator('li[data-who="assistant"]').last(), { hold: 2000 });
      await point('prop-card', proposal.getByRole('heading').first());
      await point('prop-saved', proposal.getByText('Saved as draft', { exact: true }));
      await point('prop-risk', proposal.getByText('Low risk', { exact: true }));
      await point('prop-steps', proposal.locator('.builder-changes li ul').first(), { hold: 2500, pad: 4 });
      await point('prop-agent', proposal.locator('.builder-changes li ul li').filter({ hasText: 'exits:' }), { hold: 2500, pad: 4 });
      await point('prop-walk', proposal.getByText(/^Walk-through:/), { hold: 2000 });
      await point('prop-fix', btn('Undo this change', proposal));
      await act('voice-stop', btn('Stop voice input'), () => btn('Stop voice input').click(), { hold: 800 });
      if (ONLY === 'talk') return;
      await act('rel-open', btn('Review draft', proposal), () => btn('Review draft', proposal).click(), { hold: 2500 });
      await act('rel-submit', btn('Submit as a candidate'), async () => { await btn('Submit as a candidate').click(); await expect(page.getByText(/Submitted as candidate v001/)).toBeVisible(); }, { hold: 1500 });
      await page.getByRole('link', { name: 'Open in Workflows' }).last().click();
    } else {
      await go(`/workflows/flow/${FLOW}`); // rehearsal only: a flow already submitted skips the submit
      if (!(await row(1).isVisible().catch(() => false))) {
        await go(`/builder/flows/${FLOW}`);
        await page.evaluate(() => document.getElementById('demo-card')?.remove());
        await btn('Submit').click(); await expect(page.getByText(/Submitted as candidate v001/)).toBeVisible();
        await go(`/workflows/flow/${FLOW}`);
      }
      await page.evaluate(() => document.getElementById('demo-card')?.remove());
      await seat('voice');
    }

    // ---- 6 release
    await row(1).waitFor();
    n.chapter('Release');
    await act('rel-gate', step('Run gate'), async () => { await menuClick('Run gate'); await gateDone(); }, { hold: 500 });
    await gateCard().scrollIntoViewIfNeeded();
    await seat('gate');
    await point('rel-checks', gateCard(), { hold: 2500 });
    await point('rel-pass', gateCard().getByText('Gate passed').first(), { hold: 1500 });
    await row(1).scrollIntoViewIfNeeded();
    await act('rel-test', step('Promote to test'), () => toTest(), { hold: 1500 });
    await act('rel-live', step('Promote to live'), () => toLive(1, 800), { hold: 500 });
    await point('rel-done', row(1).getByText('Live v1'), { hold: 2000 });
    n.chapter('The record');
    await point('rel-history', page.getByRole('region', { name: 'History' }), { hold: 2500 });
    await n.say('end-line', { wait: true });
    await n.say('end-close', { wait: true });
    await page.waitForTimeout(1500);
    console.log(`objects ${FLOW}`);
  } catch (e) {
    await page.screenshot({ path: `${kase.dir}/failed-voice.png` }).catch(() => {});
    throw e;
  } finally {
    writeCueLog(kase.dir, log);
    await chats.closeAll();
  }
});
