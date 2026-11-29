// Demo an-upset-caller-is-coached: CONDITIONAL, narrated, two seats in turn. Read demos/an-upset-caller-is-coached/README.md first:
// on main the observer service (python -m synapse.control, compose profile `observer`) drops interventions (SignalOnly), keeps its scores in
// memory (NoTextSink) and sets no tracer provider, so nothing reaches Langfuse. Until that is wired this spec refuses before any seat is filmed.
// Off camera: one phone call on "Branch hours and fees" from the caller page with three upset WAV lines (synthetic voice), then End call.
// Then, still off camera, the gate: the call's Langfuse session must show an observer.sentiment score with an upset value and a
// supervisor.intervention score "coach". Without both it throws and nothing is filmed.
// Seat 1, demo-sup-1: the ended call's page, the caller's fee and fed-up lines and the assistant's reply on the transcript. Ids masked.
// Seat 2, Langfuse: the same call's session, the sentiment score and its value, the coach intervention score.
// Spends model calls (the call's turns, plus the observer's, capped by OBSERVER_SPEND_CAP_USD). Signs in to the shared Langfuse (read only).
// Refuses without DEMO_CONFIRM=1, without DEMO_OBSERVER_CHECKED=1 (the owner's live check, README), and under DEMO_FIXTURES. Live only.
import { readFileSync, existsSync } from 'node:fs';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS, FIXTURES } from './lib.mjs';
import { MIXER_INIT, say, waitAgentTurn } from './audio-mixer.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag } from './ui.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';

const ID = 'an-upset-caller-is-coached';
const REPO = new URL('../..', import.meta.url).pathname;
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-upset`; // DEMO_SET=upset scripts/demo_caller_wavs.sh (wanted, README)
const WAV_NAMES = ['upset-fee', 'upset-fed-up', 'upset-why'];
const LANGFUSE = process.env.DEMO_LANGFUSE ?? 'https://127.0.0.1:3000'; // keep 127.0.0.1: the session cookie is bound to it
const LF_USER = process.env.DEMO_LANGFUSE_USER ?? 'admin@synapse.local'; // tutorial 09
const LF_PASSWORD_FILE = process.env.DEMO_LANGFUSE_PASSWORD_FILE ?? `${REPO}/.secrets/langfuse/admin_password`; // ADR 0110; not in a worktree
const UPSET = /\b(frustrated|angry|distressed)\b/; // callstate/signals.py VALUES["sentiment"] less "calm"
const SENTIMENT = 'observer.sentiment', INTERVENTION = 'supervisor.intervention'; // synapse/control/scores.py
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
// call and trace ids cut to dots plus their last 4 characters as they enter the DOM; "Call ab12" / "Call ref AB12" to "Call ••••" (j4's mask)
const ID_RE = '\\b[0-9a-f]{8,}\\b';
const SHORT_RE = '\\bCall ref [0-9A-Za-z]{4}\\b|\\bCall (?=[0-9A-Za-z]*\\d)[0-9A-Za-z]{4}\\b';
const MASK_IDS = `const mask = (t) => t.replace(new RegExp(${JSON.stringify(ID_RE)}, 'g'), (m) => '••••••••' + m.slice(-4)).replace(new RegExp(${JSON.stringify(SHORT_RE)}, 'g'), (m) => (m.startsWith('Call ref') ? 'Call ref' : 'Call') + ' ••••');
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

test(`${ID} an upset caller is coached: the observer's mood score and coach intervention for one call, in Langfuse`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: the caller page and Langfuse are live only; this demo has no fixture path.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a phone call, spends model calls (the observer\'s too) and signs in to the shared Langfuse. Set DEMO_CONFIRM=1.');
  if (process.env.DEMO_OBSERVER_CHECKED !== '1') throw new Error('refused: the observer is not wired to Langfuse on main (README, "Blocked by code"). After the owner\'s live check passes, set DEMO_OBSERVER_CHECKED=1.');
  if (!existsSync(LF_PASSWORD_FILE)) throw new Error(`missing the Langfuse admin password file (set DEMO_LANGFUSE_PASSWORD_FILE): ${LF_PASSWORD_FILE}`);
  const wav = (name) => `${WAVS}/${name}.wav`;
  const missing = WAV_NAMES.filter((x) => !existsSync(wav(x)));
  if (missing.length) throw new Error(`missing WAVs: ${missing.join(', ')} in ${WAVS} (README, owner steps)`);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };
  const api = await request.newContext(); // the supervisor's API, off camera
  const ctx = { request: api };
  let caller = null, callId = '';

  try {
    await signIn(ctx, 'supervisor');
    expect(await liveIds(ctx, CONSOLE), 'no live call on the stack: the new one is found by diffing').toEqual([]);

    await test.step('the call (off camera)', async () => {
      caller = (await kase.open('caller', { initScript: MIXER_INIT })).page; // its video is not used
      caller.setDefaultTimeout(30000);
      const before = await liveIds(ctx, CONSOLE);
      await caller.goto(CALLER);
      const tab = caller.getByRole('tab', { name: 'Call us' }); // tabs exist only on narrow viewports
      if (await tab.count()) await tab.click();
      await caller.getByRole('radio', { name: /^Branch hours and fees/ }).check();
      await caller.getByRole('button', { name: 'Call us', exact: true }).click();
      await expect(caller.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
      await waitAgentTurn(caller, 0); // the fixed greeting
      callId = await newLiveCall(ctx, CONSOLE, before);
      for (const name of WAV_NAMES) { const { start } = await say(caller, wav(name), name); await waitAgentTurn(caller, start); }
      await caller.getByRole('button', { name: 'End call' }).click();
      await expect.poll(async () => (await getJson(ctx, CONSOLE, `/api/calls/${callId}`)).state, { message: 'the call ended', timeout: 60000 }).toBe('ended');
    });

    // off camera: sign in to Langfuse with the password read from its file into a password field (never printed), then the gate
    const lf = await kase.open('langfuse', { initScript: MASK_IDS });
    const l = lf.page;
    l.setDefaultTimeout(30000);
    const session = `${LANGFUSE}/project/synapse/sessions/${callId}`; // the observer's spans carry langfuse.session.id = the call id (tracing.call_attributes); never the org or project picker
    await test.step('the gate (off camera)', async () => {
      await l.goto(`${LANGFUSE}/auth/sign-in`);
      await l.getByLabel('Email').fill(LF_USER);
      const pw = l.getByLabel('Password');
      await expect(pw, 'the password field masks its value').toHaveAttribute('type', 'password');
      try {
        await pw.fill(readFileSync(LF_PASSWORD_FILE, 'utf8').trim());
        await l.getByRole('button', { name: /^Sign in$/ }).click();
        await expect.poll(() => new URL(l.url()).pathname.startsWith('/auth'), { message: 'signed in to Langfuse', timeout: 30000 }).toBe(false);
      } catch (e) {
        await pw.fill('').catch(() => {}); // a failure snapshot must not hold the value
        throw e;
      }
      await expect(async () => { // scores are sent in the background: reload until both show
        await l.goto(session);
        await expect(l.getByText(SENTIMENT).first(), `${SENTIMENT} on the call's session`).toBeVisible({ timeout: 10000 });
        await expect(l.getByText(INTERVENTION).first(), `${INTERVENTION} on the call's session`).toBeVisible({ timeout: 10000 });
      }).toPass({ timeout: 300000, intervals: [10000] }).catch(() => {
        throw new Error(`no ${SENTIMENT} and ${INTERVENTION} scores on the call's Langfuse session: the observer is not wired to Langfuse, or it did not run (README, "Blocked by code"). Nothing was filmed.`);
      });
    });

    await test.step('1 the call page (supervisor)', async () => {
      const sup = await kase.open('supervisor', { initScript: COVER + MASK_IDS });
      const s = sup.page;
      s.setDefaultTimeout(30000);
      await signIn(sup.context, 'supervisor');
      await s.goto(`${CONSOLE}/wall/${callId}`);
      const turns = s.getByTestId('call-detail-turn');
      await expect(turns.first(), 'the transcript is shown').toBeVisible({ timeout: 30000 });
      await mark(s);
      await s.bringToFront();
      const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
      await ns.marker();
      await card(s, { title: 'An upset caller is coached', subtitle: 'The caller\'s voice is synthetic. Synapse Bank is fictional.', tag: 'Demo data' }, { n: ns, say: ['cold-1', 'title'] });
      expect(await s.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
      await chapterCard(s, ns, { num: 1, title: 'The call', subtitle: 'The supervisor\'s screen, after the call' }, { say: 'sup-seat' });
      const fee = turns.filter({ hasText: /\bfee\b/i }).first();
      await expect(fee, 'the caller\'s fee line').toBeVisible();
      await expect(fee).toHaveAttribute('data-who', 'caller'); // ui/Transcript: caller, agent, person, system
      await fee.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('caller-fee', fee, { hold: 1500, pad: 4 });
      const fed = turns.filter({ hasText: /fed up/i }).first();
      await expect(fed, 'the caller\'s fed-up line').toBeVisible();
      await fed.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('caller-fed-up', fed, { hold: 1500, pad: 4 });
      const all = await turns.evaluateAll((els) => els.map((e) => ({ who: e.getAttribute('data-who') ?? '', text: e.innerText })));
      const at = all.findIndex((t) => /fed up/i.test(t.text)), rAt = all.findIndex((t, i) => i > at && t.who === 'agent' && t.text.trim());
      expect(rAt, 'a reply after the fed-up line').toBeGreaterThan(at);
      const reply = turns.nth(rAt);
      await reply.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await kase.shot(s, '01-call-page');
      await ns.point('ai-reply', reply, { hold: 2000, pad: 4 });
      await card(s, { title: 'Next: Langfuse', tag: 'Demo data' }, { ms: 1200, keep: true }); // a still end for this seat
    });

    await test.step('2 the scores (Langfuse)', async () => {
      await l.goto(session);
      const sentiment = l.getByText(SENTIMENT).first(), coach = l.getByText(INTERVENTION).first();
      await expect(sentiment).toBeVisible({ timeout: 30000 });
      await mark(l);
      await l.bringToFront();
      const nl = narrator(kase, lines, { page: l, seat: 'langfuse', ...opts });
      await nl.marker();
      await chapterCard(l, nl, { num: 2, title: 'The scores', subtitle: 'Langfuse, this call\'s session' }, { say: 'lf-seat' });
      await nl.point('lf-sentiment', sentiment, { hold: 1500, pad: 4 });
      const value = l.getByText(UPSET).first(); // the score's value, as Langfuse renders it (UNVERIFIED layout)
      await expect(value, 'an upset sentiment value').toBeVisible();
      await nl.point('lf-value', value, { hold: 1500, pad: 4 });
      await expect(l.getByText(/\bcoach\b/).first(), 'the intervention value is coach').toBeVisible();
      await kase.shot(l, '02-scores');
      await nl.point('lf-coach', coach, { hold: 2000, pad: 4 });
      const tail = { title: 'What this does not show', subtitle: 'The coach note\'s words. Whether the assistant followed it. The live Alerts echo. The voices are synthetic.', tag: 'Demo data' };
      await card(l, tail, { n: nl, say: ['limits'], keep: true }); // the video ends on it
      await pause(l, 800);
    });
  } finally {
    writeCueLog(kase.dir, log);
    if (caller && !caller.isClosed()) await caller.getByRole('button', { name: 'End call' }).click({ timeout: 2000 }).catch(() => {});
    await api.dispose();
  }
});
