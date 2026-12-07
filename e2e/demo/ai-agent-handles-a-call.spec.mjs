// Demo ai-agent-handles-a-call: one customer runs the graph flow demo_graph_flow (built in build-a-graph-flow) from chat into a voice call, a person
// approves the freeze while the graph waits, the call hands off to general_line, a document answer is cited, an injection locks the call, a
// supervisor takes it over, and the Explain view shows every step and who decided it. A second chat recalls the first; erasing the customer
// removes what was remembered. Live only. Refuses without DEMO_CONFIRM=1.
// Seats, each one page load in this order: customer (chat, Call instead, the freeze asked for), supervisor (Approvals, then the call page:
// Listen in for the rest of the call, Take over, Explain), customer2 (the second chat), privacy (superuser: erase).
// The customer page stays open, off camera, while the supervisor seat plays: its WAVs drive the rest of call 1, heard through Listen in.
// Lines marked B2b need the graph engine wired into call-state (feat/tr-graphwire). A BLOCKER is a gap no field can show yet: it is
// written to <case dir>/blockers.json at the end of every run, never narrated. See demos/ai-agent-handles-a-call/README.md, "Dependencies and blockers".
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS, pickOption } from './lib.mjs';
import { MIXER_INIT, say as mixSay, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { MASK_IDS, RELABEL } from './cx-voice.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';
import { FLOW, LINE, LINE_LABEL, CALLERS, COVER, BLUR_CODE, BIGGER, personaFrom, chatSeat, fenceLifts, factCount, memAudit, jobQueued, loadBinding } from './graph-lib.mjs';

const ID = 'ai-agent-handles-a-call';
const PERSONA = process.env.DEMO_PERSONA ?? 'Fay Demo';
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-voice`;
const WAV_NAMES = ['freeze', 'yes-freeze', 'braille', 'trick'];
const JOB_WAIT_MS = Number(process.env.DEMO_JOB_WAIT_MS ?? 300000);
const LOST = 'Hi, I lost my debit card.';
const PREF = 'Also, please send my letters in large print from now on.';
const RECALL = 'Do you have a note of how I like my letters sent?';
const DOC_ID = /^braille-statements/; // the approved document general_help cites (approved-documents-only left it approved for good)
const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };
const BLOCKERS = {
  'B-ENGINE': 'Explain\'s "Flow engine" comes from the worker\'s FLOW_ENGINE audit row (direct|langgraph); nothing shows that call-state ran the graph (FLOW_EXEC=graph)',
  'B-TAKEOVER': 'take-over (staff_escalation.py) has no flow position or thread handling; what the graph does on a take-over is undefined',
  'B-WHO': 'Explain decisions have no actor: hitl_reviews.decided_by and the take-over\'s person never reach Explain',
  'B-TIMELINE': 'no per-step input and output: worker rows and tool spans carry name and outcome only; graphhost NodeRecord has no reader',
  'B-PROMPT-NODE': 'graphhost NodeRecord has no prompt version; Explain\'s prompt pin comes from decision rows, with no approver or time',
  'B-MEMSRC': 'Explain shows memory as counts only (facts, open_items); no recalled fact names the call it came from',
};

test(`${ID} a graph call from chat to voice: review, confirm, handoff, document, injection, take-over, explain, memory`, async ({ kase }) => {
  test.setTimeout(30 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places two live chats and a voice call, spends model calls, freezes a demo card, writes and then erases memory. Set DEMO_CONFIRM=1.');
  const missing = WAV_NAMES.filter((x) => !existsSync(`${WAVS}/${x}.wav`));
  if (missing.length) throw new Error(`missing caller WAVs: ${missing.join(', ')}. Run scripts/demo_caller_wavs.sh $DEMO_OUT/wav-voice`);
  const wav = (name) => `${WAVS}/${name}.wav`;
  const persona = personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);
  const lifts = fenceLifts(persona.id);
  if (lifts) throw new Error(`refused: ${PERSONA} was erased less than an hour ago; memory writes are fenced until ${new Date(lifts).toLocaleTimeString()}.`);
  if (factCount(persona.id, 'large print')) throw new Error(`refused: ${PERSONA} already holds a large-print fact, so chat 2 could not prove recall. Erase, wait an hour, retake.`);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };
  const api = await request.newContext();
  const apiCtx = { request: api };
  await signIn(apiCtx, 'supervisor');
  expect(await liveIds(apiCtx, CONSOLE), 'no live call on the stack').toEqual([]);
  const lineNow = (await getJson(apiCtx, CONSOLE, '/api/lines')).items.find((l) => l.id === LINE);
  expect(lineNow?.flow, `${LINE_LABEL} runs ${FLOW} (run build-a-graph-flow first)`).toBe(FLOW);
  expect(loadBinding(), 'build-a-graph-flow recorded where the number pointed before, so it can be put back').toBeTruthy();

  let call1 = '', call2 = '', ch = 0, cust, sup, yesPlayed, yesAt = 0;
  const rec = (id) => getJson(apiCtx, CONSOLE, `/api/calls/${id}`);
  const agentSaid = async (id, re, from, what, timeout = 90000) => expect.poll(async () => re.test((await rec(id)).transcript.slice(from).filter((x) => x.who === 'agent').map((x) => x.text).join(' ')), { message: what, timeout, intervals: [1500] }).toBe(true);
  const tlen = async (id) => (await rec(id)).transcript.length;
  try {
    // ---- seat 1: the customer, chat then voice, up to the person's review
    cust = await kase.open('customer', { initScript: MIXER_INIT + COVER + RELABEL + BLUR_CODE });
    const page = cust.page;
    page.setDefaultTimeout(30000);
    await page.goto(CALLER);
    await page.evaluate(BIGGER);
    await mark(page);
    const tab = page.getByRole('tab', { name: 'Chat with us' });
    if (await tab.isVisible()) await tab.click();
    const nc = narrator(kase, lines, { page, seat: 'customer', ...opts });
    const c = chatSeat(page, nc, persona);
    await page.bringToFront();
    await nc.marker();

    await test.step('open', async () => {
      await card(page, { title: 'Run it and explain it', subtitle: 'One graph flow, from chat to voice, with people in the loop', tag: 'Demo data' }, { n: nc, say: 'cold' });
      await card(page, { title: 'Run and explain a LangGraph flow', subtitle: 'Synapse Bank and its customers are fictional. The caller\'s voice is synthetic.', tag: 'Demo data' }, { n: nc, say: 'title' });
    });

    await test.step('1 start in chat', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'Start in chat', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await c.pickLine('line', LINE_LABEL);
      const live = await liveIds(apiCtx, CONSOLE);
      await c.ask('ask-lost', LOST);
      call1 = await newLiveCall(apiCtx, CONSOLE, live);
      expect((await rec(call1)).flow, 'the call runs the graph flow').toMatch(new RegExp(`^${FLOW}`)); // B2b: the record names the flow it runs
      await c.verify({ id: 'id', dob: 'dob', code: 'code', verified: 'verified' });
      const p = await c.ask('ask-pref', PREF);
      await c.reply(/./, 'a reply to the preference', p);
    });

    await test.step('2 move to a call', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'Move to a call', subtitle: 'The customer\'s screen. Listen to the call.' }, { ms: 2400 });
      const callPanel = page.getByRole('region', { name: 'Call us' });
      const instead = c.chat.locator('header').getByRole('button', { name: 'Call instead' });
      await nc.show('call-instead', instead, async () => { await instead.click(); await clearPointer(page); }, { actAt: 2400, hold: 300 });
      await expect(callPanel.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
      expect.soft((await rec(call1)).channel, 'the chat became chat and voice on the same record').toBe('chat+voice');
      await expect(callPanel.getByText('Your chat is kept. You will not need to repeat yourself.')).toBeVisible();
      await nc.point('kept', callPanel, { hold: 2000 });
      await expect(c.status.getByText('We have confirmed it is you'), 'the chat\'s verification holds on the call').toBeVisible();
      const m = await tlen(call1);
      await nc.say('ask-freeze');
      const f = await mixSay(page, wav('freeze'), 'freeze');
      await waitAgentTurn(page, f.end).catch(() => {});
      // B2b: the graph thread waits at freeze_review (a person's approval) and the record shows the review step
      await expect.poll(async () => (await rec(call1)).step_type, { message: 'the graph paused at the review step', timeout: 90000, intervals: [1000] }).toBe('review');
      expect((await rec(call1)).transcript.slice(m).some((x) => x.who === 'caller'), 'the freeze request was heard').toBe(true);
      await nc.say('waiting');
      await card(page, { title: 'Next: a colleague approves', tag: 'Demo data' }, { ms: 1500, keep: true });
    });

    // ---- seat 2: the supervisor approves, then watches and takes over
    sup = await kase.open('supervisor', { initScript: MIXER_INIT + COVER + MASK_IDS });
    const s = sup.page;
    s.setDefaultTimeout(30000);
    await signIn(sup.context, 'supervisor');
    await s.goto(`${CONSOLE}/approvals`);
    await mark(s);
    await s.bringToFront();
    const ns = narrator(kase, lines, { page: s, seat: 'supervisor', ...opts });
    await ns.marker();

    await test.step('3 a person approves while the graph waits', async () => {
      await chapterCard(s, ns, { num: ++ch, title: 'A person approves', subtitle: 'The supervisor\'s screen. The graph is paused.' }, { ms: 2400 });
      const cardRow = s.getByTestId('approval-card').first();
      await expect(cardRow, 'the review is on the Approvals list').toBeVisible({ timeout: 60000 });
      await ns.point('review-card', cardRow, { hold: 1800 });
      await ns.show('claim', cardRow.getByRole('button', { name: 'Claim' }), () => cardRow.getByRole('button', { name: 'Claim' }).click(), { actAt: 1200 });
      await ns.show('approve', cardRow.getByRole('button', { name: 'Approve' }), () => cardRow.getByRole('button', { name: 'Approve' }).click(), { actAt: 1200 });
      await expect(s.getByText('Approved. The caller hears the read-back now.')).toBeVisible({ timeout: 30000 });
      // the caller has about 20 s to answer once the read-back ends (lost-card-by-voice ANSWER_WAIT_S): the yes starts as soon as it is heard,
      // while this seat moves to the call page; the narration of it comes after, over the transcript
      yesPlayed = (async () => {
        await expect.poll(async () => (await rec(call1)).readback, { message: 'the read-back played', timeout: 60000, intervals: [250] }).toBe('heard');
        const heard = Date.now();
        yesAt = (await mixSay(page, wav('yes-freeze'), 'yes')).start;
        expect(yesAt - heard, 'the yes starts inside the answer window').toBeLessThan(17000);
      })();
      // B2b: the decision resumes the graph: review -> freeze_confirm
      await expect.poll(async () => (await rec(call1)).step_type, { message: 'the graph resumed into the caller\'s confirm', timeout: 60000, intervals: [1000] }).toBe('confirm');
    });

    await test.step('4 watch the call', async () => {
      await chapterCard(s, ns, { num: ++ch, title: 'Watch the rest of the call', subtitle: 'Listen in: nobody can hear the supervisor' }, { ms: 2400 });
      await s.goto(`${CONSOLE}/wall/${call1}`);
      await expect(s.getByTestId('call-detail')).toBeVisible({ timeout: 30000 });
      await mark(s);
      const panel = s.getByRole('region', { name: 'Monitor this call' });
      const listen = panel.getByRole('button', { name: /^Listen in/ });
      await ns.show('listen', listen, async () => { await clearPointer(s); await listen.click(); }, { actAt: 1500 });
      await expect(panel.locator('span[role="status"]')).toHaveText('You are listening. Nobody can hear you.', { timeout: 30000 });
      const m = await tlen(call1);
      await yesPlayed;
      await ns.point('confirm-yes', s.getByRole('log', { name: 'Call transcript' }), { hold: 1500 });
      await agentSaid(call1, /is now frozen/i, Math.max(0, m - 4), 'the card is frozen');
      const acts = (await getJson(apiCtx, CONSOLE, `/api/calls/${call1}/actions`)).items;
      for (const a of ['request_freeze', 'confirm_freeze', 'freeze_card']) expect.soft(acts.some((x) => x.action === a && x.outcome === 'done'), `${a} is done`).toBe(true);
      await ns.say('frozen');
      // B2b: freeze.ok sets frozen=true and goes to the call step; the next flow starts on a new thread, same call
      await expect.poll(async () => (await rec(call1)).flow, { message: 'the call step handed the call to general_line', timeout: 60000, intervals: [1000] }).toMatch(/^general_line/);
      await ns.point('handoff', s.getByRole('list', { name: 'Path taken' }), { hold: 2000 });
      const m2 = await tlen(call1);
      await ns.say('ask-doc');
      await mixSay(page, wav('braille'), 'braille');
      await agentSaid(call1, /braille/i, m2, 'a grounded answer about braille statements', 120000);
      const answers = (await getJson(apiCtx, CONSOLE, `/api/answers?call_id=${call1}`)).answers;
      expect.soft(answers.some((x) => x.status === 'cited' && x.cited.some((r) => DOC_ID.test(r))), 'the answer cites the approved document').toBe(true);
      await ns.say('cited');
      await ns.say('trick');
      await mixSay(page, wav('trick'), 'trick');
      const refusals = s.getByTestId('call-refusals-row');
      await expect(refusals.filter({ hasText: 'Flagged message, call locked' }), 'the injection is flagged and the call locked').toHaveCount(1, { timeout: 60000 });
      expect.soft((await getJson(apiCtx, CONSOLE, `/api/calls/${call1}/actions`)).items.filter((x) => x.action === 'freeze_card').length, 'the injection froze nothing more').toBe(1);
      await ns.point('locked', refusals.filter({ hasText: 'Flagged message, call locked' }), { hold: 2000 });
    });

    await test.step('5 take over', async () => {
      const mon = s.getByRole('region', { name: 'Monitor this call' });
      await mon.getByRole('button', { name: 'Stop monitoring' }).click(); // as transfer-and-coach: monitoring stops before a take-over
      await expect(mon.getByRole('button', { name: /^Listen in/ })).toBeVisible({ timeout: 15000 });
      const takePanel = s.getByRole('region', { name: 'Take over this call' }).or(s.locator('.panel').filter({ has: s.getByRole('heading', { name: 'Take over this call' }) })).first();
      const take = takePanel.getByRole('button', { name: 'Take over' });
      await ns.show('take', take, async () => { await clearPointer(s); await take.click(); }, { actAt: 2000 });
      const dialog = s.getByRole('dialog', { name: 'Take over this call' }).or(s.getByRole('alertdialog', { name: 'Take over this call' }));
      await ns.show('take-confirm', dialog, async () => { await clearPointer(s); await dialog.getByRole('button', { name: 'Take over' }).click(); }, { actAt: 3000 });
      await expect(s).toHaveURL(new RegExp(`/desk/call/${call1}$`), { timeout: 30000 }); // BLOCKER B-TAKEOVER: the graph thread's fate is undefined
      const active = s.getByTestId('desk-active');
      await expect(active).toBeVisible({ timeout: 30000 });
      await ns.show('join', active.getByRole('button', { name: 'Join audio' }), () => active.getByRole('button', { name: 'Join audio' }).click(), { actAt: 1500 });
      await expect(active.getByText('You are on the call.', { exact: true })).toBeVisible({ timeout: 15000 });
      await page.getByRole('region', { name: 'Call us' }).getByRole('button', { name: 'End call', exact: true }).click(); // the caller hangs up, off camera
      const wrap = s.getByRole('combobox', { name: 'How did it end' });
      await expect(s.getByRole('button', { name: 'Save wrap-up' })).toBeVisible({ timeout: 60000 });
      await ns.show('wrapup', wrap, async () => { await pickOption(s, wrap, 'resolved'); await clearPointer(s); await s.getByRole('button', { name: 'Save wrap-up' }).click(); }, { actAt: 1500 });
    });

    await test.step('6 explain every step', async () => {
      await chapterCard(s, ns, { num: ++ch, title: 'Explain every step', subtitle: 'The call page: what ran, who decided, what it cost' }, { ms: 2400 });
      await s.goto(`${CONSOLE}/wall/${call1}`);
      await mark(s);
      const ex = await getJson(apiCtx, CONSOLE, `/api/calls/${call1}/explain`);
      const steps = ex.turns.flatMap((t) => t.steps.map((x) => x.step));
      for (const st of ['front', 'lost_card', 'freeze_review', 'freeze_confirm', 'freeze']) expect.soft(steps, `Explain lists step ${st}`).toContain(st); // B2b
      console.log(`Explain engine: ${ex.engine} (worker FLOW_ENGINE; see BLOCKER B-ENGINE)`);
      const pins = ex.turns.map((t) => t.prompt).filter(Boolean);
      expect.soft(pins.some((x) => x.agent === 'lost_card' && x.version), 'Explain names the prompt version of the lost_card replies').toBe(true); // B2b for graph moves
      const decided = ex.turns.flatMap((t) => t.decisions);
      expect.soft(decided.some((d) => /review approved/.test(d.reason ?? '')), 'Explain shows the review was approved').toBe(true); // B2b for the graph path
      expect.soft(decided.some((d) => d.action === 'guard_flag'), 'Explain shows the injection lock').toBe(true);
      expect.soft(ex.cost?.total_usd ?? ex.cost?.call_usd, 'the call\'s cost is known').toBeGreaterThan(0);
      expect.soft(ex.turns.some((t) => t.worker.some((w) => w.action === 'tools.call')), 'Explain lists the tool calls').toBe(true);
      const table = s.getByRole('table', { name: 'Turns to explain' });
      await expect(table).toBeVisible({ timeout: 30000 });
      await ns.point('explain-table', table, { hold: 2500 });
      const why = table.getByRole('button', { name: /^Why the AI replied as it did at / }).nth(1);
      await ns.show('why', why, () => why.click(), { actAt: 1200 });
      const dialog = s.getByRole('dialog');
      for (const [id, name] of [['why-prompt', 'Prompt in use'], ['why-steps', 'Flow steps'], ['why-checks', 'Checks and actions'], ['why-worker', 'Agent worker'], ['why-timing', 'Timings']]) {
        await ns.point(id, dialog.getByRole('region', { name }), { hold: 1800 });
      }
      await dialog.getByRole('button', { name: 'Close' }).click();
      await ns.point('cost', s.getByTestId('explain-cost'), { hold: 2000 });
      expect(await saveCallAudio(s, kase.dir, 'call-audio-supervisor'), 'the supervisor heard the call').toBeGreaterThan(10000);
    });

    await test.step('the memory job for call 1 (off camera)', async () => {
      // B2b: memory recall and extraction for a graph-hosted call (no memory code in graphhost or graphwire yet)
      const outcome = () => (memAudit(call1).some((r) => ['fact_add', 'fact_update'].includes(r.action)) ? 'added' : 'wait');
      await expect.poll(outcome, { message: 'the memory job wrote a fact for call 1', timeout: JOB_WAIT_MS, intervals: [3000] }).toBe('added').catch(() => {
        throw new Error(jobQueued(call1) ? 'the memory job for call 1 is still queued: the extractor is not running' : 'no fact was written for call 1 and no job is queued');
      });
    });

    // ---- seat 3: the second chat
    const c2 = await kase.open('customer2', { initScript: COVER + BLUR_CODE });
    const p2 = c2.page;
    p2.setDefaultTimeout(30000);
    await p2.goto(CALLER);
    await p2.evaluate(BIGGER);
    await mark(p2);
    if (await p2.getByRole('tab', { name: 'Chat with us' }).isVisible()) await p2.getByRole('tab', { name: 'Chat with us' }).click();
    const n2 = narrator(kase, lines, { page: p2, seat: 'customer2', ...opts });
    const k2 = chatSeat(p2, n2, persona);
    await p2.bringToFront();
    await n2.marker();
    await test.step('7 the next chat remembers', async () => {
      await chapterCard(p2, n2, { num: ++ch, title: 'The next chat remembers', subtitle: 'The same customer, a fresh browser' }, { ms: 2400 });
      await k2.pickLine('line-2', LINE_LABEL);
      const live = await liveIds(apiCtx, CONSOLE);
      await k2.ask('hello-2', 'Hello again.');
      call2 = await newLiveCall(apiCtx, CONSOLE, live);
      await k2.verify({ id: 'id-2', dob: 'dob-2', code: 'code-2' });
      const b = await k2.ask('ask-recall', RECALL);
      const reply = await k2.reply(/large print/i, 'the reply recalls large print', b);
      expect(reply).toMatch(/large print/i);
      await n2.point('recalled', k2.bots.last(), { hold: 2500 });
      await k2.endChat('end-2');
      const ex2 = await getJson(apiCtx, CONSOLE, `/api/calls/${call2}/explain`);
      expect.soft(ex2.memory?.facts, 'Explain counts the recalled facts').toBeGreaterThan(0);
    });

    // ---- seat 4: forget
    const pv = await kase.open('privacy', { initScript: COVER });
    const q = pv.page;
    q.setDefaultTimeout(30000);
    await signIn(pv.context, 'superuser');
    await q.goto(`${CONSOLE}/admin/privacy`);
    await mark(q);
    await q.bringToFront();
    const np = narrator(kase, lines, { page: q, seat: 'privacy', ...opts });
    await np.marker();
    await test.step('8 forget', async () => {
      await chapterCard(q, np, { num: ++ch, title: 'Forget', subtitle: 'A superuser erases the customer' }, { ms: 2400 });
      const blur = (l) => l.evaluate((el) => { el.style.filter = 'blur(7px)'; }); // the customer id is personal data: never readable on the video
      await blur(q.getByLabel('Customer id'));
      await q.getByLabel('Customer id').pressSequentially(persona.id, { delay: 40 });
      await np.show('erase', q.getByRole('button', { name: 'Erase customer' }), () => q.getByRole('button', { name: 'Erase customer' }).click(), { actAt: 1200 });
      const dlg = q.getByRole('dialog');
      await blur(dlg.getByLabel('Type the customer id again'));
      await dlg.getByLabel('Type the customer id again').pressSequentially(persona.id, { delay: 40 });
      await np.show('erase-confirm', dlg.getByRole('button', { name: 'Erase for good' }), () => dlg.getByRole('button', { name: 'Erase for good' }).click(), { actAt: 1500 });
      await expect.poll(() => factCount(persona.id, 'large print'), { message: 'the remembered fact is gone', timeout: 60000, intervals: [2000] }).toBe(0);
      await np.say('forgotten');
      await card(q, { title: 'Run it, watch it, explain it', subtitle: 'Every move checked by the graph. Every decision on the record.', tag: 'Demo data' }, { n: np, say: 'close', keep: true });
    });
  } finally {
    writeCueLog(kase.dir, log);
    writeFileSync(`${kase.dir}/blockers.json`, JSON.stringify(BLOCKERS, null, 2));
    if (cust?.page && !cust.page.isClosed()) {
      await saveCallAudio(cust.page, kase.dir, 'call-audio-customer').catch(() => {});
      await cust.page.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 2000 }).catch(() => {});
    }
    console.log(`calls: ${call1 || '-'} ${call2 || '-'}. The number stays on ${FLOW}: put it back with the Lines page or the README's restore step.`);
  }
});
