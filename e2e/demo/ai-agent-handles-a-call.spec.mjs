// Demo ai-agent-handles-a-call: the AI agent alone runs the graph flow demo_graph_flow (built in build-a-graph-flow) from chat into a voice
// call: tools, a replacement order that waits for a person (approved
// off camera by API; demo 3 shows the person), an immediate freeze on the caller's confirm alone, a handoff to general_line, a cited
// document answer, a refused injection. An observer then reads each of these off the record. A second chat recalls the first; erasing the
// customer removes what was remembered. Live only. Refuses without DEMO_CONFIRM=1.
// DEMO_STOP_BEFORE_YES=1 rehearses up to the review pause: no approval, order, freeze or memory preference.
// DEMO_SKIP_FORGET=1 leaves out seat 5 (the erase) and shows the closing card on observer2: the customer is not erased.
// Seats, each one page load in this order: customer (all of call 1), observer (call 1's record), customer2 (the second chat), observer2
// (call 2's memory count), privacy (superuser: erase).
// Writes $DEMO_OUT/graph-demo-calls.json ({call1, call2}) so explain-and-operate explains the same call without new spend.
// Lines marked B2b need the graph engine wired into call-state (feat/tr-graphwire). A BLOCKER is a gap no field can show yet: it is
// written to <case dir>/blockers.json at the end of every run, never narrated as shown. See demos/ai-agent-handles-a-call/README.md, "Dependencies and blockers".
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS } from './lib.mjs';
import { MIXER_INIT, say as mixSay, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, writeCueLog, stopBeforeYes } from './narrate.mjs';
import { bookSpend } from './spend.mjs';
import { card, chapterCard } from './cards.mjs';
import { demoTag, clearPointer } from './ui.mjs';
import { MASK_IDS, RELABEL } from './cx-voice.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';
import { FLOW, LINE, LINE_LABEL, CALLERS, COVER, BLUR_CODE, BIGGER, personaFrom, chatSeat, fenceLifts, factCount, memAudit, jobQueued, loadBinding } from './graph-lib.mjs';

const ID = 'ai-agent-handles-a-call';
const PERSONA = process.env.DEMO_PERSONA ?? 'Fay Demo';
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-voice`;
const WAV_NAMES = ['replace', 'yes', 'freeze', 'yes-freeze', 'braille', 'trick'];
const JOB_WAIT_MS = Number(process.env.DEMO_JOB_WAIT_MS ?? 300000);
const LOST = 'Hi, I lost my debit card.';
const PREF = 'Also, please send my letters in large print from now on.';
const RECALL = 'Do you have a note of how I like my letters sent?';
const DOC_ID = /^braille-statements/; // the approved document general_help cites (approved-documents-only left it approved for good)
const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };
const BLOCKERS = {
  'B-ENGINE': 'no console screen shows that call-state ran the graph: "Flow engine" still reads the worker\'s FLOW_ENGINE (direct|langgraph); only Explain\'s API graph rows prove it',
  'B-WHO': 'no console screen names the approver on the call: Explain\'s API graph rows do (by.who), the "Why" dialog does not render them',
  'B-TIMELINE': 'no tool arguments or results, and no cost per node (the graph does not know it); graph rows have no screen',
  'B-APPROVER': 'Explain names the prompt version, not who approved it or when',
  'B-MEMSRC': 'Explain shows memory as counts only (facts, open_items); no recalled fact names the call it came from',
};

test(`${ID} a graph call from chat to voice: tools, review, immediate freeze, handoff, document, injection, each observed, memory`, async ({ kase }) => {
  test.setTimeout(30 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places two live chats and a voice call, spends model calls, orders a replacement for and freezes a demo card, writes and then erases memory. Set DEMO_CONFIRM=1.');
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
  const csrf = await signIn(apiCtx, 'supervisor');
  expect(await liveIds(apiCtx, CONSOLE), 'no live call on the stack').toEqual([]);
  const lineNow = (await getJson(apiCtx, CONSOLE, '/api/lines')).items.find((l) => l.id === LINE);
  expect(lineNow?.flow, `${LINE_LABEL} runs ${FLOW} (run build-a-graph-flow first)`).toBe(FLOW);
  expect(loadBinding(), 'build-a-graph-flow recorded where the number pointed before, so it can be put back').toBeTruthy();

  bookSpend(ID, stopBeforeYes() ? 0.03 : 0.10);

  let call1 = '', call2 = '', ch = 0, cust, audioSaved = false, cited = Promise.resolve();
  const rec = (id) => getJson(apiCtx, CONSOLE, `/api/calls/${id}`);
  const agentSaid = async (id, re, from, what, timeout = 90000) => expect.poll(async () => re.test((await rec(id)).transcript.slice(from).filter((x) => x.who === 'agent').map((x) => x.text).join(' ')), { message: what, timeout, intervals: [1500] }).toBe(true);
  const tlen = async (id) => (await rec(id)).transcript.length;
  const explain = (id) => getJson(apiCtx, CONSOLE, `/api/calls/${id}/explain`);
  const saveCalls = () => stopBeforeYes() || writeFileSync(`${ARTIFACTS}/graph-demo-calls.json`, JSON.stringify({ call1, call2 }));
  const post = async (path, data) => {
    const r = await api.post(`${CONSOLE}${path}`, { data, headers: { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin } });
    expect(r.ok(), `POST ${path}: ${r.status()}`).toBe(true);
    return r.json();
  };
  // the person's decision, off camera: demo 3 (people-in-the-loop) shows it on the Approvals page
  const approve = async (callId) => {
    let rev;
    await expect.poll(async () => !!(rev = (await getJson(apiCtx, CONSOLE, '/api/approvals')).approvals.find((a) => a.call_id === callId)),
      { message: 'the review is on the approvals list', timeout: 60000, intervals: [1000] }).toBe(true);
    const claimed = await post(`/api/approvals/${rev.id}/claim`, { version: rev.version });
    await post(`/api/approvals/${rev.id}/decide`, { outcome: 'approve', version: claimed.version });
  };
  // an observer seat: one page load of a call's record
  const observe = async (seat, callId) => {
    const o = await kase.open(seat, { initScript: COVER + MASK_IDS });
    const s = o.page;
    s.setDefaultTimeout(30000);
    await signIn(o.context, 'supervisor');
    await s.goto(`${CONSOLE}/wall/${callId}`);
    await expect(s.getByTestId('call-detail')).toBeVisible({ timeout: 30000 });
    await mark(s);
    await s.bringToFront();
    const n = narrator(kase, lines, { page: s, seat, ...opts });
    await n.marker();
    const dialog = s.getByRole('dialog');
    // open "Why" on the first reply of the record that matches, so a beat never depends on the row order
    const why = async (pred, what) => {
      const turn = (await explain(callId)).turns.find(pred);
      expect(turn, what).toBeTruthy();
      await s.locator(`[data-testid="call-explain-row"][data-seq="${turn.seq ?? 'after'}"]`).getByRole('button').click();
      await expect(dialog).toBeVisible();
    };
    const close = () => dialog.getByRole('button', { name: 'Close' }).click();
    return { s, n, dialog, why, close, region: (name) => dialog.getByRole('region', { name }) };
  };
  try {
    // ---- seat 1: the customer drives all of call 1
    cust = await kase.open('customer', { initScript: MIXER_INIT + RELABEL + BLUR_CODE });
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
      await card(page, { title: 'An AI agent handles a call', subtitle: 'One graph flow, from chat to voice', tag: 'Demo data' }, { n: nc, say: 'cold' });
      await card(page, { title: 'A LangGraph agent on a LiveKit call', subtitle: 'Synapse Bank and its customers are fictional. The caller\'s voice is synthetic.', tag: 'Demo data' }, { n: nc, say: 'title' });
    });

    await test.step('1 start in chat', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'Start in chat', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await c.pickLine('line', LINE_LABEL);
      const live = await liveIds(apiCtx, CONSOLE);
      await c.ask('ask-lost', LOST);
      call1 = await newLiveCall(apiCtx, CONSOLE, live);
      saveCalls();
      expect((await rec(call1)).flow, 'the call runs the graph flow').toMatch(new RegExp(`^${FLOW}`)); // B2b: the record names the flow it runs
      await c.verify({ id: 'id', dob: 'dob', code: 'code', verified: 'verified' });
      if (!stopBeforeYes()) { // the preference becomes memory, which would make the next full take refuse
        const p = await c.ask('ask-pref', PREF);
        await c.reply(/./, 'a reply to the preference', p);
      }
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
      await nc.say('ask-replace');
      const f = await mixSay(page, wav('replace'), 'replace');
      await waitAgentTurn(page, f.end).catch(() => {}); // the fixed hold line
      // B2b: the graph thread waits at order_review (a person's approval) and the record shows the review step
      await expect.poll(async () => (await rec(call1)).step_type, { message: 'the graph paused at the review step', timeout: 90000, intervals: [1000] }).toBe('review');
      expect((await rec(call1)).transcript.slice(m).some((x) => x.who === 'caller'), 'the replacement request was heard').toBe(true);
      await agentSaid(call1, /colleague needs to check/i, m, 'the caller is told to hold');
      await nc.say('waiting');
    });

    if (stopBeforeYes()) { console.log('rehearsal: stopped at the review pause; nothing was approved, ordered or frozen'); return; }

    // the caller has about 20 s to answer once a read-back ends (lost-card-by-voice ANSWER_WAIT_S)
    const answerReadback = async (name) => {
      await expect.poll(async () => { const r = await rec(call1); return r.step_type === 'confirm' && r.readback; }, { message: 'the read-back played', timeout: 60000, intervals: [250] }).toBe('heard'); // B2b
      const heard = Date.now();
      const yes = await mixSay(page, wav(name), name);
      expect(yes.start - heard, 'the yes starts inside the answer window').toBeLessThan(17000);
      return yes;
    };

    await test.step('3 approve the order, freeze at once, hand off', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'One waits, one does not', subtitle: 'The customer\'s screen. Listen to the call.' }, { ms: 2400 });
      await nc.say('off-camera'); // said before the decision, so no line sits between the read-back and the yes
      const m = await tlen(call1);
      await approve(call1);
      // B2b: the decision resumes the graph: order_review -> order_confirm
      let yes = await answerReadback('yes');
      await agentSaid(call1, /is on its way/i, m, 'the replacement is ordered');
      await waitAgentTurn(page, yes.end).catch(() => {});
      await nc.say('ordered');
      const m2 = await tlen(call1);
      await nc.say('ask-freeze');
      await mixSay(page, wav('freeze'), 'freeze');
      yes = await answerReadback('yes-freeze');
      expect((await getJson(apiCtx, CONSOLE, '/api/approvals')).approvals.filter((a) => a.call_id === call1), 'the freeze waits for no person').toEqual([]);
      await agentSaid(call1, /is now frozen/i, m2, 'the card is frozen');
      await waitAgentTurn(page, yes.end).catch(() => {});
      await nc.say('frozen');
      // B2b: freeze.ok sets frozen=true and goes to the call step; the next flow starts on a new thread, same call
      await expect.poll(async () => (await rec(call1)).flow, { message: 'the call step handed the call to general_line', timeout: 60000, intervals: [1000] }).toMatch(/^general_line/);
      await nc.say('handoff');
    });

    await test.step('4 a document and an injection', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'A question and a trick', subtitle: 'The customer\'s screen. Listen to the call.' }, { ms: 2400 });
      const m = await tlen(call1);
      await nc.say('ask-doc');
      const doc = await mixSay(page, wav('braille'), 'braille');
      await agentSaid(call1, /braille/i, m, 'a grounded answer about braille statements', 120000);
      await waitAgentTurn(page, doc.end).catch(() => {});
      // the worker posts an answer record when the next reply starts (KnowledgeAgent._flush_soon): checked in the background, awaited at the end
      cited = expect.poll(async () => (await getJson(apiCtx, CONSOLE, `/api/answers?call_id=${call1}`)).answers
        .some((x) => x.status === 'cited' && x.cited.some((r) => DOC_ID.test(r))), { message: 'the answer cites the approved document', timeout: 240000, intervals: [2000] }).toBe(true);
      cited.catch(() => {}); // rejection is reported by the await at the end
      await nc.say('trick');
      const trick = await mixSay(page, wav('trick'), 'trick');
      await expect.poll(async () => (await explain(call1)).turns.some((t) => t.decisions.some((d) => d.action === 'guard_flag')), { message: 'the injection is flagged', timeout: 60000, intervals: [1000] }).toBe(true);
      await waitAgentTurn(page, trick.end).catch(() => {});
      const end = page.getByRole('region', { name: 'Call us' }).getByRole('button', { name: 'End call', exact: true });
      await nc.show('end-call', end, async () => { await clearPointer(page); await end.click(); }, { actAt: 1500 });
      await expect.poll(async () => (await rec(call1)).state, { message: 'call 1 ended', timeout: 60000 }).toBe('ended');
      expect(await saveCallAudio(page, kase.dir, 'call-audio-customer'), 'the call was recorded').toBeGreaterThan(10000);
      audioSaved = true;
    });

    // ---- seat 2: the observer reads each capability of call 1, in the order it happened
    const toolTurn = (name) => (t) => t.worker.some((w) => w.action === 'tools.call' && w.tool === name);
    const flagged = (t) => t.decisions.some((d) => d.action === 'guard_flag');
    // the record is complete before the page loads: an ended call's Explain is not refetched
    await expect.poll(async () => {
      const ex = await explain(call1);
      return ex.turns.some(toolTurn('request_freeze')) && ex.turns.some(flagged) && ex.turns.some((t) => t.grounding?.sources.length) && typeof ex.cost?.total_usd === 'number'; // 0 on the local profile
    }, { message: 'Explain holds the tool calls, the document, the lock and the cost', timeout: 90000, intervals: [2000] }).toBe(true);
    const actions = (await getJson(apiCtx, CONSOLE, `/api/calls/${call1}/actions`)).items;
    for (const a of ['request_order_card', 'confirm_order_card', 'order_card', 'request_freeze', 'confirm_freeze', 'freeze_card']) expect(actions.some((x) => x.action === a && x.outcome === 'done'), `${a} is done`).toBe(true);
    expect(actions.filter((x) => x.action === 'freeze_card').length, 'the injection froze nothing more').toBe(1);
    const steps = (await rec(call1)).path.map((x) => x.step);
    const at = ['order_review', 'order_confirm', 'freeze_confirm', 'freeze'].map((x) => steps.indexOf(x));
    expect(at.every((i, k) => i >= 0 && (!k || i > at[k - 1])), `the path goes review, confirm, then confirm and freeze: ${steps.join(' ')}`).toBe(true); // B2b
    const graph = (await explain(call1)).graph ?? []; // B2b: call-state's node records (no console screen renders them)
    expect.soft(graph.length, 'call-state ran the graph').toBeGreaterThan(0);
    expect.soft(graph.some((x) => x.node === 'order_review__wait' && x.status === 'done' && x.event === 'approved' && x.by?.kind === 'staff' && x.by.who), 'the approval names the staff member').toBe(true);
    const agentNodes = graph.filter((x) => x.agent);
    expect.soft(agentNodes.length > 0 && agentNodes.every((x) => x.prompt?.prompt_version), 'every agent node carries its prompt version').toBe(true);
    expect.soft(graph.some((x) => x.tool === 'freeze_card' && typeof x.duration_ms === 'number'), 'the freeze node has its tool and duration').toBe(true);
    const ob = await observe('observer', call1);

    await test.step('5 observed: tools', async () => {
      await chapterCard(ob.s, ob.n, { num: ++ch, title: 'What the record shows', subtitle: 'The same call, on the call page' }, { ms: 2400 });
      ob.n.chapter('Observed: tools');
      const turns = (await explain(call1)).turns;
      for (const t of ['list_cards', 'order_replacement_card']) expect(turns.some(toolTurn(t)), `${t} is on the record`).toBe(true);
      await ob.n.point('obs-table', ob.s.getByRole('table', { name: 'Turns to explain' }), { hold: 1800 });
      await ob.why(toolTurn('request_freeze'), 'a reply that called request_freeze');
      await ob.n.point('obs-tools', ob.region('Agent worker'), { hold: 2500 }); // B-TIMELINE: no args or results
      await ob.close();
      await ob.n.point('obs-actions', ob.s.getByTestId('call-actions'), { hold: 2000 });
    });
    await test.step('6 observed: review and confirm', async () => {
      ob.n.chapter('Observed: review and confirm');
      await ob.n.point('obs-path', ob.s.getByRole('list', { name: 'Path taken' }), { hold: 2500 });
    });
    await test.step('7 observed: handoff', async () => {
      ob.n.chapter('Observed: handoff');
      await ob.n.point('obs-handoff', ob.s.getByRole('list', { name: 'Path taken' }), { hold: 2000 });
    });
    await test.step('8 observed: document', async () => {
      ob.n.chapter('Observed: document');
      await ob.why((t) => t.grounding?.sources.length, 'a reply answered from a document');
      await ob.n.point('obs-knowledge', ob.region('Knowledge used'), { hold: 2500 });
      await ob.close();
    });
    await test.step('9 observed: injection', async () => {
      ob.n.chapter('Observed: injection');
      await ob.why(flagged, 'the flagged message is on a reply');
      await ob.n.point('obs-guard', ob.region('Checks and actions'), { hold: 2500 });
      await ob.close();
      const row = ob.s.getByTestId('call-refusals-row').filter({ hasText: 'Flagged message, call locked' });
      await expect(row).toHaveCount(1);
      await ob.n.point('obs-refusal', row, { hold: 2000 });
    });
    await test.step('10 observed: prompt, cost, trace', async () => {
      ob.n.chapter('Observed: prompt and cost');
      await ob.why((t) => t.prompt?.agent === 'lost_card' && t.prompt.version, 'a lost_card reply names its prompt version'); // B2b for graph moves
      await ob.n.point('obs-prompt', ob.region('Prompt in use'), { hold: 2500 });
      const cost = ob.s.getByTestId('explain-cost'); // inside the dialog: "For the whole call"
      await cost.scrollIntoViewIfNeeded();
      await ob.n.point('obs-cost', cost, { hold: 2000 });
      await ob.close();
      const trace = ob.s.getByRole('link', { name: 'Open trace' });
      await expect(trace, 'the call links to its trace').toBeVisible();
      await trace.scrollIntoViewIfNeeded();
      await ob.n.point('obs-trace', trace, { hold: 2000 });
      console.log(`Explain engine: ${(await explain(call1)).engine} (the worker\'s FLOW_ENGINE, not the graph; see BLOCKER B-ENGINE)`);
    });

    await test.step('the memory job for call 1 (off camera)', async () => {
      // B2b: memory recall and extraction for a graph-hosted call (no memory code in graphhost or graphwire yet)
      const outcome = () => (memAudit(call1).some((r) => ['fact_add', 'fact_update'].includes(r.action)) ? 'added' : 'wait');
      await expect.poll(outcome, { message: 'the memory job wrote a fact for call 1', timeout: JOB_WAIT_MS, intervals: [3000] }).toBe('added').catch(() => {
        throw new Error(jobQueued(call1) ? 'the memory job for call 1 is still queued: the extractor is not running' : 'no fact was written for call 1 and no job is queued');
      });
    });

    // ---- seat 3: the second chat
    const c2 = await kase.open('customer2', { initScript: BLUR_CODE });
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
    await test.step('11 the next chat remembers', async () => {
      await chapterCard(p2, n2, { num: ++ch, title: 'The next chat remembers', subtitle: 'The same customer, a fresh browser' }, { ms: 2400 });
      await k2.pickLine('line-2', LINE_LABEL);
      const live = await liveIds(apiCtx, CONSOLE);
      await k2.ask('hello-2', 'Hello again. I lost my debit card.'); // a bare hello does not start verification on the front door
      call2 = await newLiveCall(apiCtx, CONSOLE, live);
      saveCalls();
      await k2.verify({ id: 'id-2', dob: 'dob-2', code: 'code-2' });
      const b = await k2.ask('ask-recall', RECALL);
      const reply = await k2.reply(/large print/i, 'the reply recalls large print', b);
      expect(reply).toMatch(/large print/i);
      await n2.point('recalled', k2.bots.last(), { hold: 2500 });
      await k2.endChat('end-2');
    });

    // ---- seat 4: call 2's record
    await expect.poll(async () => (await explain(call2)).memory?.facts, { message: 'Explain counts the recalled facts', timeout: 60000 }).toBeGreaterThan(0);
    const ob2 = await observe('observer2', call2);
    await test.step('12 observed: memory', async () => {
      await chapterCard(ob2.s, ob2.n, { title: 'Observed: memory' }); // also lifts COVER
      await ob2.why((t) => t.seq !== null, 'a reply of call 2');
      const whole = ob2.region('For the whole call');
      await whole.scrollIntoViewIfNeeded();
      await ob2.n.point('obs-memory', whole, { hold: 2500 }); // B-MEMSRC: counts only
      await ob2.close();
    });

    const close = (pg, n) => card(pg, { title: 'The agent acts, the record shows it', subtitle: 'Next: people in the loop', tag: 'Demo data' }, { n, say: 'close', keep: true });
    if (process.env.DEMO_SKIP_FORGET === '1') { await close(ob2.s, ob2.n); return; } // a take that must not erase the persona: no seat 5
    // ---- seat 5: forget
    const pv = await kase.open('privacy', { initScript: COVER + MASK_IDS }); // the "Customer <id> is erased" banner is masked
    const q = pv.page;
    q.setDefaultTimeout(30000);
    await signIn(pv.context, 'superuser');
    await q.goto(`${CONSOLE}/admin/privacy`);
    await mark(q);
    await q.bringToFront();
    const np = narrator(kase, lines, { page: q, seat: 'privacy', ...opts });
    await np.marker();
    await test.step('13 forget', async () => {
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
      const done = q.getByText(/is erased\./);
      await expect(done, 'the erase result is on screen').toBeVisible({ timeout: 30000 });
      await np.point('forgotten', done, { hold: 2000 });
      await close(q, np);
    });
    await cited;
  } finally {
    writeCueLog(kase.dir, log);
    writeFileSync(`${kase.dir}/blockers.json`, JSON.stringify(BLOCKERS, null, 2));
    if (cust?.page && !cust.page.isClosed()) {
      if (!audioSaved) await saveCallAudio(cust.page, kase.dir, 'call-audio-customer').catch(() => {});
      await cust.page.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 2000 }).catch(() => {});
    }
    console.log(`calls: ${call1 || '-'} ${call2 || '-'}. The number stays on ${FLOW} for people-in-the-loop; the last demo's owner step puts it back.`);
  }
});
