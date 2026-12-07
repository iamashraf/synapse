// Demo people-in-the-loop: where people sit around a graph call. One chat on the graph flow demo_graph_flow (Lost or stolen card): the
// replacement order waits for a person (rejected once, then approved, and the caller still confirms), while the freeze runs at once.
// An "unrecognised $10,000 debit" chat on Dispute a charge goes to a person: declined by one agent, missed by the next. A Main line chat
// finds nobody free and carries on with the AI. One voice call on "Talk to a person": a desk takes it, the supervisor listens, whispers,
// takes over and hands back. Then the record: call page, Explain, Audit log, routing setting.
// Live only. Refuses without DEMO_CONFIRM=1. DEMO_STOP_BEFORE_YES=1 stops before each yes (nothing is ordered or frozen).
// Seats, each one contiguous segment in this order: customer, approver, dispute, agent, second, queue, waiting, handler, supervisor.
// Lines marked B2b need the graph engine wired into call-state. A BLOCKER is a gap no screen can show: written to <case dir>/blockers.json,
// never narrated. See demos/people-in-the-loop/README.md, "Dependencies and blockers".
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { request } from '@playwright/test';
import { test, expect, signIn, CALLER, CONSOLE, ARTIFACTS, pickOption } from './lib.mjs';
import { MIXER_INIT, say as mixSay, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, loadDurations, lineSeconds, writeCueLog, stopBeforeYes } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { MASK_IDS, RELABEL } from './cx-voice.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';
import { FLOW, LINE, LINE_LABEL, CALLERS, BLUR_CODE, BIGGER, personaFrom, chatSeat, loadBinding } from './graph-lib.mjs';
import { bookSpend } from './spend.mjs';
import { SILENT_MIC, statusButton, setStatus, openDesk, offerValue, closeDesk, quietEndChat, auditRow } from './people-in-the-loop-lib.mjs';

const ID = 'people-in-the-loop';
const PERSONA = process.env.DEMO_PERSONA ?? 'Ana Demo';
const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-person`;
const WAV_NAMES = ['person', 'sup-whisper'];
const RING_S = Number(process.env.DEMO_RING_S ?? 20);
const DEBIT = 'My account was debited $10,000 and I don\'t know why.';
const MISSED = 'You missed an offer. Set Ready to take calls again.';
const NOTICE = 'Our team hasn\'t picked up yet, and I can\'t help while you wait.';
const HOLD = /colleague needs to check/i;
const NOT_APPROVED = /haven't done it/i; // every review_rejected line (workers/lines.py), with or without a reason
// FOLLOWUP: needs the follow_up lane (lane-followup-brief.md). Not called: the follow_up step is not built.
// The flow opens a case (reason, facts, call id), tells the caller someone will look, and gives a reference.
async function followUpCaseOpened() { throw new Error('FOLLOWUP lane not built'); }
// FOLLOWUP: needs the follow_up lane (lane-followup-brief.md). Not called. Staff open the case queue, work the case, record the outcome.
async function followUpStaffWorksCase() { throw new Error('FOLLOWUP lane not built'); }
// FOLLOWUP: needs the follow_up lane (lane-followup-brief.md). Not called. A later verified call from the same caller hears the status.
async function followUpCallerHearsStatus() { throw new Error('FOLLOWUP lane not built'); }
const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };
const BLOCKERS = {
  'B-REVIEW-ROW': 'Explain\'s "Checks and actions" has no review row: review_decide is not in EXPLAIN_ACTIONS; the API graph rows carry the decision, no screen renders them',
  'B-WHO': 'no console screen names the approver on the call, and who took over is in no Explain field. The Audit log names them, but its approval.* and agent.* rows carry no call id (agent_api.py)',
  'B-OFFER-AUDIT': 'a missed offer (ring ran out) and the offer itself are written only to call-state\'s audit (escalation.move), which no console screen reads',
  'B-FEEDBACK': 'the review decision is approve, reject or edit only: no reason or feedback text (console/agent_api.py Decide)',
  'B-DISPUTE': 'no model tool opens a dispute, and call-state now refuses open_dispute, so a dispute cannot be gated by a review',
  'B-FORGET': 'forget_me has no catalogue actions, so it cannot be gated by a review (the caller\'s recorded yes is a confirm, not a review)',
  'B-ENGINE': 'no console screen shows that call-state ran the graph: "Flow engine" still reads the worker\'s FLOW_ENGINE (direct|langgraph); only Explain\'s API graph rows prove it',
};

test(`${ID} a person approves, declines, coaches and takes over, and the record shows it`, async ({ kase }) => {
  test.setTimeout(30 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this places three chats and a voice call, orders a replacement card, spends model calls, takes three staff desks and freezes a demo card. Set DEMO_CONFIRM=1.');
  const wav = (name) => `${WAVS}/${name}.wav`;
  const missing = WAV_NAMES.filter((x) => !existsSync(wav(x)));
  if (missing.length) throw new Error(`missing WAVs: ${missing.join(', ')}. Run DEMO_SET=person scripts/demo_caller_wavs.sh "${WAVS}"`);
  const persona = personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);
  const lines = loadLines(ID);
  const dur = loadDurations(`${kase.dir}/narration`);
  const beat = (id) => lineSeconds(lines.find((l) => l.id === id), dur) + 1.5;
  const fits = (what, need, limit) => { if (need > limit) throw new Error(`${what} needs ${need.toFixed(1)} s and has ${limit} s: shorten the lines`); };
  fits('the offer and Decline', beat('ready') + beat('offer') + 3, RING_S - 2);
  fits('the review before Reject', beat('hold') + beat('review-card') + beat('claim') + beat('reject') + 15, 120 - 20);
  fits('Ready to Accept on the voice call', beat('handler-ready') + beat('handler-accept'), RING_S - 2);
  fits('Accept to Join audio', beat('handler-join') + 1, 15 - 2);
  fits('the take-over to Join audio', beat('take-confirm') + beat('sup-join'), 20 - 2);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };

  const api = await request.newContext();
  const apiCtx = { request: api };
  const read = (path) => getJson(apiCtx, CONSOLE, path);
  const rec = (id) => read(`/api/calls/${id}`);
  const live = () => liveIds(apiCtx, CONSOLE);
  const said = (id, who, re, from, what, timeout = 90000) => expect.poll(async () => (await rec(id)).transcript.slice(from).some((x) => x.who === who && re.test(x.text)), { message: what, timeout, intervals: [1500] }).toBe(true);
  const stepType = (id, type, what) => expect.poll(async () => (await rec(id)).step_type, { message: what, timeout: 90000, intervals: [1000] }).toBe(type);
  const noLive = () => expect.poll(live, { message: 'no live call', timeout: 60000, intervals: [1500] }).toEqual([]);
  let freezeCall = '', offerCall = '', waitCall = '', voiceCall = '', ch = 0;
  let before;
  let cust, agent1, agent2, handler, sup, caller, waiter;
  const seat = (page, name) => narrator(kase, lines, { page, seat: name, ...opts });
  const staff = async (label, role, o) => {
    const x = await kase.open(label, o);
    x.page.setDefaultTimeout(30000);
    await signIn(x.context, role);
    return x;
  };
  const customerPage = async (label, initScript) => {
    const x = await kase.open(label, { initScript });
    x.page.setDefaultTimeout(30000);
    await x.page.goto(CALLER);
    await x.page.evaluate(BIGGER);
    const tab = x.page.getByRole('tab', { name: 'Chat with us' });
    if (await tab.isVisible()) await tab.click();
    return x;
  };
  const askForPerson = async (page) => {
    await page.getByRole('group', { name: 'Common topics' }).getByRole('button', { name: 'Talk to a person' }).click();
    await expect(page.locator('.msg.me .b').first()).toHaveText('I want to talk to a person.');
  };
  const queued = (id) => expect.poll(async () => (await read('/api/queue/overview')).waiting.map((w) => w.call_id), { message: 'the chat is queued', timeout: 90000, intervals: [1000] }).toEqual([id]);

  try {
    await signIn(apiCtx, 'supervisor');
    await noLive();
    const q0 = await read('/api/queue/overview');
    expect(q0.waiting, 'nobody waiting').toEqual([]);
    expect(q0.agents.filter((a) => a.presence !== 'offline'), 'no agent signed in').toEqual([]);
    expect((await read('/api/approvals')).approvals, 'no open approval').toEqual([]);
    expect((await read('/api/routing/mode')).mode, 'routing is Round robin').toBe(0);
    expect((await read('/api/lines')).items.find((l) => l.id === LINE)?.flow, `${LINE_LABEL} runs ${FLOW} (run build-a-graph-flow first)`).toBe(FLOW);

    bookSpend(ID, 0.08);

    // ---- seat customer: up to the review pause
    cust = await customerPage('customer', BLUR_CODE);
    const page = cust.page;
    await mark(page);
    const nc = seat(page, 'customer');
    const c = chatSeat(page, nc, persona);
    await page.bringToFront();
    await nc.marker();
    await test.step('open', async () => {
      await card(page, { title: 'People in the loop', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n: nc, say: 'title' });
    });
    await test.step('1 the graph stops for a person', async () => {
      await chapterCard(page, nc, { num: ++ch, title: 'The graph stops for a person', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      await c.pickLine('line', LINE_LABEL);
      const before = await live();
      await c.ask('ask-lost', 'Hi, I lost my debit card.');
      freezeCall = await newLiveCall(apiCtx, CONSOLE, before);
      expect((await rec(freezeCall)).flow, 'the call runs the graph flow').toMatch(new RegExp(`^${FLOW}`)); // B2b
      await c.verify({ id: 'id', dob: 'dob', code: 'code', verified: 'verified' });
      await c.ask('ask-order', 'Please order a replacement for my debit card.');
      await stepType(freezeCall, 'review', 'the graph paused at order_review'); // B2b
      await expect.soft.poll(async () => (await rec(freezeCall)).transcript.some((x) => x.who === 'agent' && HOLD.test(x.text)), { message: 'the caller hears the hold line', timeout: 60000 }).toBe(true); // B2b; unconfirmed in chat
      await nc.point('hold', c.bots.last(), { hold: 2000, pad: 4 });
    });

    // ---- seat approver
    const ap = await staff('approver', 'supervisor', { initScript: MASK_IDS });
    const s = ap.page;
    await s.goto(`${CONSOLE}/approvals`);
    await mark(s);
    await s.bringToFront();
    const na = seat(s, 'approver');
    await na.marker();
    const open = () => s.getByTestId('approval-card').filter({ has: s.getByRole('button', { name: 'Claim' }) }).first();
    const decide = async (claimId, id, button, notice) => {
      const row = open();
      await expect(row, 'the review is on Approvals').toBeVisible({ timeout: 60000 });
      const id0 = await row.getAttribute('data-approval-id');
      const mine = s.locator(`[data-approval-id="${id0}"]`);
      await na.show(claimId, mine.getByRole('button', { name: 'Claim' }), () => mine.getByRole('button', { name: 'Claim' }).click(), { actAt: 1200 });
      await na.show(id, mine.getByRole('button', { name: button }), async () => {
        await mine.getByRole('button', { name: button }).click();
        if (button !== 'Reject') return; // a reject asks for a reason first
        await mine.getByRole('radiogroup', { name: 'Why are you rejecting it?' }).getByRole('radio', { name: 'Needs more checks' }).check();
        await mine.getByRole('button', { name: 'Reject with this reason' }).click();
      }, { actAt: 1500 });
      await expect(s.getByText(notice)).toBeVisible({ timeout: 30000 });
    };
    const callPage = async (id, n) => {
      await n.goto(`${CONSOLE}/wall/${id}`);
      await expect(n.getByTestId('call-detail')).toBeVisible({ timeout: 30000 });
      await mark(n);
    };

    await test.step('2 reject', async () => {
      await chapterCard(s, na, { num: ++ch, title: 'Reject', subtitle: 'The supervisor\'s screen. The graph is paused.' }, { ms: 2400 });
      await expect(open()).toBeVisible({ timeout: 60000 });
      const item = (await read('/api/approvals')).approvals.find((a) => a.call_id === freezeCall);
      expect(item?.tool, 'the reviewed action').toBe('order_replacement_card');
      expect(item.card, 'the reviewer sees the card').toBeTruthy();
      await expect(open()).toContainText('Order a replacement card');
      await na.point('review-card', open(), { hold: 1500 });
      await decide('claim', 'reject', 'Reject', 'Rejected. The caller is told nothing was done.');
      await said(freezeCall, 'agent', NOT_APPROVED, 0, 'the caller is told nothing was done'); // B2b: rejected -> lost_card
      await callPage(freezeCall, s);
      await na.point('told', s.getByRole('log', { name: 'Call transcript' }), { hold: 2000 });
    });

    const type = async (text) => { await page.locator('#msg').fill(text); await page.keyboard.press('Enter'); }; // the customer, off camera
    const done = (action) => expect.poll(async () => (await read(`/api/calls/${freezeCall}/actions`)).items.some((x) => x.action === action && x.outcome === 'done'), { message: `${action} is done`, timeout: 90000, intervals: [1500] }).toBe(true);
    const tlen = async () => (await rec(freezeCall)).transcript.length;
    const transcript = () => s.getByRole('log', { name: 'Call transcript' });
    await test.step('3 approve, then the caller decides', async () => {
      await chapterCard(s, na, { num: ++ch, title: 'Approve', subtitle: 'The caller asks again. Approval is not the last word.' }, { ms: 2400 });
      await type('Please order the replacement. I really have lost it.');
      await stepType(freezeCall, 'review', 'a second review pauses the graph'); // B2b
      await s.goto(`${CONSOLE}/approvals`);
      await mark(s);
      const from = await tlen();
      await decide('claim-2', 'approve', 'Approve', 'Approved. The caller hears the read-back now.');
      await stepType(freezeCall, 'confirm', 'the graph resumed into the caller\'s confirm'); // B2b
      await said(freezeCall, 'agent', /replace|order/i, from, 'the read-back reached the caller');
      await callPage(freezeCall, s);
      await na.point('readback', transcript(), { hold: 1500 });
      if (stopBeforeYes()) await type('No, not yet.');
      else {
        await type('Yes.');
        await done('order_card');
        await na.point('ordered', transcript(), { hold: 1500 });
      }
    });

    await test.step('4 the freeze runs at once', async () => {
      await chapterCard(s, na, { num: ++ch, title: 'No person for a freeze', subtitle: 'The flow puts a person only where it is designed.' }, { ms: 2400 });
      await stepType(freezeCall, 'agent', 'back on lost_card before the freeze'); // else the order confirm would satisfy the next check
      const from = await tlen();
      await type('Now please freeze my debit card.');
      await stepType(freezeCall, 'confirm', 'the freeze goes straight to the caller\'s confirm'); // B2b
      await said(freezeCall, 'agent', /freeze/i, from, 'the freeze read-back');
      expect((await read('/api/approvals')).approvals.filter((a) => a.call_id === freezeCall), 'no review opened for the freeze').toEqual([]);
      await na.point('freeze-now', transcript(), { hold: 1500 });
      if (!stopBeforeYes()) {
        await type('Yes, freeze it.');
        await done('freeze_card');
        await na.point('frozen', transcript(), { hold: 1500 });
      }
      const path = (await rec(freezeCall)).path.map((x) => `${x.step}:${x.event}`).join(' ');
      console.log(`freeze call path: ${path}`);
      for (const re of [/rejected/, /approved/]) expect.soft(path, 'the path records the decision').toMatch(re); // B2b
      await na.point('path', s.getByRole('list', { name: 'Path taken' }), { hold: 2500 });
      const ex = await read(`/api/calls/${freezeCall}/explain`);
      expect.soft(ex.turns.flatMap((t) => t.decisions).some((d) => d.action === 'request_order_card'), 'Explain lists the order request').toBe(true);
      const graph = ex.graph ?? []; // B2b: call-state's node records (no console screen renders them)
      expect.soft(graph.length, 'call-state ran the graph').toBeGreaterThan(0);
      for (const event of ['rejected', 'approved']) expect.soft(graph.some((x) => x.node === 'order_review__wait' && x.status === 'done' && x.event === event && x.by?.kind === 'staff' && x.by.who), `${event} names the staff member`).toBe(true);
      const agentNodes = graph.filter((x) => x.agent);
      expect.soft(agentNodes.length > 0 && agentNodes.every((x) => x.prompt?.prompt_version && typeof x.duration_ms === 'number'), 'agent nodes carry prompt version and duration').toBe(true);
      if (!stopBeforeYes()) expect.soft(graph.some((x) => x.tool === 'freeze_card'), 'the freeze node names its tool').toBe(true);
      const table = s.getByRole('table', { name: 'Turns to explain' });
      await na.point('explain-table', table, { hold: 2000 });
      const why = table.getByRole('button', { name: /^Why the AI replied as it did at / }).last();
      await na.show('why', why, () => why.click(), { actAt: 1200 });
      const dialog = s.getByRole('dialog');
      await na.point('why-steps', dialog.getByRole('region', { name: 'Flow steps' }), { hold: 1800 });
      await na.point('why-checks', dialog.getByRole('region', { name: 'Checks and actions' }), { hold: 1800 }); // BLOCKER B-REVIEW-ROW
      await dialog.getByRole('button', { name: 'Close' }).click();
    });
    await quietEndChat(page);
    await noLive();

    // ---- the unrecognised debit: Dispute a charge has no tool for it, so the flow hands the caller to a person
    agent1 = await staff('agent', 'agent', { initScript: MASK_IDS });
    agent2 = await staff('second', 'demo-agent-2', { initScript: MASK_IDS });
    const d1 = agent1.page, d2 = agent2.page;
    await openDesk(d1, CONSOLE);
    await setStatus(d1, 'Away');
    await openDesk(d2, CONSOLE);
    const asker = await customerPage('dispute', BLUR_CODE);
    await mark(asker.page);
    await asker.page.bringToFront();
    const nd = seat(asker.page, 'dispute');
    await nd.marker();
    let queuedAt = 0;
    await test.step('5 a debit nobody recognises', async () => {
      await chapterCard(asker.page, nd, { num: ++ch, title: 'A debit nobody recognises', subtitle: 'Another customer\'s screen' }, { ms: 2400 });
      const k = chatSeat(asker.page, nd, persona);
      await k.pickLine('dispute-line', 'Dispute a charge');
      const before = await live();
      await k.ask('dispute-ask', DEBIT);
      offerCall = await newLiveCall(apiCtx, CONSOLE, before);
      const inQueue = (timeout) => expect.poll(async () => (await read('/api/queue/overview')).waiting.map((w) => w.call_id), { message: 'the chat is queued', timeout, intervals: [1000] }).toEqual([offerCall]);
      await inQueue(45000).catch(async () => { // B2b: handoff_human on a graph call
        await asker.page.locator('#msg').fill('Please connect me with a person.');
        await asker.page.keyboard.press('Enter');
        await inQueue(60000);
      });
      queuedAt = Date.now();
      await nd.point('dispute-queued', asker.page.getByRole('status').filter({ hasText: 'Waiting for a person' }), { hold: 1500 });
    });

    await mark(d1);
    await d1.bringToFront();
    const n1 = seat(d1, 'agent');
    await n1.marker();
    await test.step('6 an offer, declined', async () => {
      await chapterCard(d1, n1, { num: ++ch, title: 'Offered to a person', subtitle: 'An agent\'s desk. A customer asked for a person.' }, { ms: 2400 });
      await n1.show('ready', statusButton(d1, 'Ready'), () => statusButton(d1, 'Ready').click(), { actAt: 600, hold: 300 });
      const offer = d1.getByRole('group', { name: 'Chat offer' });
      await expect(offer).toBeVisible({ timeout: 15000 });
      await expect(offerValue(offer, 'Summary')).not.toBeEmpty();
      await n1.point('offer', offer, { hold: 800 });
      const no = offer.getByRole('button', { name: 'Decline', exact: true });
      await n1.show('decline', no, async () => { await clearPointer(d1); await no.click(); }, { actAt: 1200, hold: 800 });
      await expect(d1.getByTestId('desk-offer')).toHaveCount(0, { timeout: 15000 });
      await n1.point('still-ready', d1.locator('main').getByText('No one is waiting for you'), { hold: 1200 });
    });

    await mark(d2);
    await d2.bringToFront();
    const n2 = seat(d2, 'second');
    await n2.marker();
    await test.step('7 the next agent misses it', async () => {
      if ((Date.now() - queuedAt) / 1000 > 180 - RING_S - 20) throw new Error('the chat has waited too long: it would go back to the AI before the ring ends');
      await chapterCard(d2, n2, { num: ++ch, title: 'The next agent', subtitle: 'A second agent\'s desk' }, { ms: 2400 });
      await n2.show('ready-2', statusButton(d2, 'Ready'), () => statusButton(d2, 'Ready').click(), { actAt: 1000, hold: 300 });
      const offer = d2.getByRole('group', { name: 'Chat offer' });
      await expect(offer).toBeVisible({ timeout: 15000 });
      await n2.point('offer-2', offer, { hold: 800 });
      const alert = d2.getByRole('alert').filter({ hasText: 'You are Not ready' });
      await expect(alert).toContainText(MISSED, { timeout: (RING_S + 45) * 1000 });
      await n2.point('missed', alert, { hold: 1500, pad: 4 });
    });
    await quietEndChat(asker.page);
    await asker.context.close();
    await noLive();
    await setStatus(d1, 'Away');

    // ---- nobody free: a second chat; the supervisor's queue, then the customer
    const qs = await staff('queue', 'supervisor', { initScript: MASK_IDS });
    waiter = await customerPage('waiting', '');
    const w = waiter.page;
    const q = qs.page;
    await q.goto(`${CONSOLE}/queue`);
    await expect(q.getByRole('heading', { name: 'Queue and agents' })).toBeVisible();
    await mark(q);
    await q.bringToFront();
    const nq = seat(q, 'queue');
    await nq.marker();
    await test.step('8 nobody free', async () => {
      await chapterCard(q, nq, { num: ++ch, title: 'Nobody free', subtitle: 'The supervisor\'s queue' }, { ms: 2400 });
      const ready = q.getByTestId('queue-stat').filter({ hasText: 'Ready agents' });
      await expect(ready.locator('.stat-v')).toHaveText('0', { timeout: 30000 });
      await nq.point('ready-zero', ready, { hold: 1200 });
      before = await live();
      await askForPerson(w);
      waitCall = await newLiveCall(apiCtx, CONSOLE, before);
      const row = q.locator(`[data-testid="queue-waiting-row"][data-call-id="${waitCall}"]`);
      await expect(row.getByText('Queued')).toBeVisible({ timeout: 90000 });
      await nq.point('queue-row', row, { hold: 2000, pad: 2 });
    });

    await mark(w);
    await w.bringToFront();
    const nw = seat(w, 'waiting');
    await nw.marker();
    await test.step('9 the caller carries on with the AI', async () => {
      await chapterCard(w, nw, { num: ++ch, title: 'Carry on with the AI', subtitle: 'The customer\'s screen' }, { ms: 2400 });
      const banner = w.getByRole('status').filter({ hasText: 'Waiting for a person' });
      await nw.point('banner', banner, { hold: 1200 });
      const box = w.locator('#msg');
      await box.click();
      await typeSlow(w, 'Is anyone there yet?');
      await w.keyboard.press('Enter');
      const notice = w.locator('.msg.bot').filter({ hasText: NOTICE });
      await expect(notice).toHaveCount(1, { timeout: 60000 });
      await nw.point('notice', notice, { hold: 1500, pad: 4 });
      const bots = await w.locator('.msg.bot').count();
      await nw.show('carry-on', box, async () => { await box.click(); await typeSlow(w, 'Carry on, please.'); }, { actAt: 800, hold: 300 });
      await w.keyboard.press('Enter');
      await expect(banner).toHaveCount(0, { timeout: 30000 });
      await expect.poll(async () => (await w.locator('.msg.bot').count()) > bots && (await w.locator('.typing').count()) === 0, { message: 'the assistant replies again', timeout: 120000, intervals: [500] }).toBe(true);
      await nw.point('back', w.locator('.msg.bot').last(), { hold: 2000, pad: 4 });
    });
    await quietEndChat(w);
    await noLive();

    // ---- the voice call a person takes
    await closeDesk(d1);
    await d1.goto('about:blank');
    await closeDesk(d2);
    handler = await staff('handler', 'agent', { initScript: SILENT_MIC + MASK_IDS });
    const h = handler.page;
    await openDesk(h, CONSOLE);
    await setStatus(h, 'Away');
    const phone = await kase.open('caller', { initScript: MIXER_INIT + RELABEL });
    caller = phone.page;
    caller.setDefaultTimeout(30000);
    before = await live();
    await caller.goto(CALLER);
    const callTab = caller.getByRole('tab', { name: 'Call us' });
    if (await callTab.count()) await callTab.click();
    await caller.getByRole('radio', { name: /Talk to a person/ }).check();
    await caller.getByRole('button', { name: 'Call us', exact: true }).click();
    await expect(caller.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
    await waitAgentTurn(caller, 0);
    const spoke = await mixSay(caller, wav('person'), 'person');
    await waitAgentTurn(caller, spoke.start);
    voiceCall = await newLiveCall(apiCtx, CONSOLE, before);
    await queued(voiceCall);

    await mark(h);
    await h.bringToFront();
    const nh = seat(h, 'handler');
    await nh.marker();
    await test.step('10 a person takes a voice call', async () => {
      await chapterCard(h, nh, { num: ++ch, title: 'A person takes a voice call', subtitle: 'An agent\'s desk' }, { ms: 2400 });
      await nh.show('handler-ready', statusButton(h, 'Ready'), () => statusButton(h, 'Ready').click(), { actAt: 600, hold: 300 });
      const offer = h.getByRole('group', { name: 'Voice call offer' });
      await expect(offer).toBeVisible({ timeout: 15000 });
      const yes = offer.getByRole('button', { name: 'Accept' });
      await nh.show('handler-accept', yes, async () => { await clearPointer(h); await yes.click(); }, { actAt: 1200, hold: 300 });
      const join = h.getByTestId('desk-active').getByRole('button', { name: 'Join audio' });
      await nh.show('handler-join', join, async () => { await clearPointer(h); await join.click(); }, { actAt: 600, hold: 300 });
      await expect(h.getByTestId('desk-active').getByText('You are on the call.', { exact: true })).toBeVisible({ timeout: 15000 });
    });

    // ---- seat supervisor: wall, listen, whisper, take over, hand back, then the record
    sup = await staff('supervisor', 'supervisor', { initScript: MIXER_INIT + MASK_IDS });
    const v = sup.page;
    await v.goto(`${CONSOLE}/wall`);
    await mark(v);
    await v.bringToFront();
    const nv = seat(v, 'supervisor');
    await nv.marker();
    await test.step('11 watch, whisper, take over, hand back', async () => {
      await chapterCard(v, nv, { num: ++ch, title: 'The supervisor', subtitle: 'Live wall' }, { ms: 2400 });
      const row = v.locator(`[data-call-id="${voiceCall}"]`);
      await expect(row).toBeVisible({ timeout: 30000 });
      await nv.show('wall', row, async () => { await clearPointer(v); await row.click(); }, { actAt: 2000 });
      await expect(v.getByTestId('call-detail')).toBeVisible({ timeout: 30000 });
      await mark(v);
      const panel = v.getByRole('region', { name: 'Monitor this call' });
      const status = panel.locator('span[role="status"]');
      const listen = panel.getByRole('button', { name: /^Listen in/ });
      await nv.show('listen', listen, async () => { await clearPointer(v); await listen.click(); }, { actAt: 1200 });
      await expect(status).toHaveText('You are listening. Nobody can hear you.', { timeout: 30000 });
      const stop = panel.getByRole('button', { name: 'Stop monitoring' });
      await stop.click();
      await expect(panel.getByRole('button', { name: /^Listen in/ })).toBeVisible({ timeout: 15000 });
      const whisper = panel.getByRole('button', { name: /^Whisper to agent/ });
      await nv.show('whisper', whisper, async () => { await clearPointer(v); await whisper.click(); }, { actAt: 1500 });
      await expect(status).toHaveText('Whisper is open. Your microphone is off until you press Talk.', { timeout: 30000 });
      const talk = panel.getByRole('button', { name: 'Talk', exact: true });
      await nv.show('talk', talk, async () => { await clearPointer(v); await talk.click(); }, { actAt: 1000 });
      await expect(status).toHaveText('You are talking to the agent only.');
      const wh = await mixSay(v, wav('sup-whisper'), 'sup-whisper');
      await expect(h.getByText('A supervisor is whispering to you. The caller cannot hear it.')).toBeVisible({ timeout: 45000 });
      await pause(v, 1500);
      expect(await caller.evaluate(([a, b]) => !(window.__mix.lastLoud > a && window.__mix.lastLoud < b + 1500), [wh.start, wh.end]), 'the caller did not hear the whisper').toBe(true);
      await stop.click();
      await expect(panel.getByRole('button', { name: /^Listen in/ })).toBeVisible({ timeout: 15000 });
      const takePanel = v.getByRole('region', { name: 'Take over this call' }).or(v.locator('.panel').filter({ has: v.getByRole('heading', { name: 'Take over this call' }) })).first();
      const take = takePanel.getByRole('button', { name: 'Take over' });
      await nv.show('take', take, async () => { await clearPointer(v); await take.click(); }, { actAt: 1500 });
      const dialog = v.getByRole('dialog', { name: 'Take over this call' }).or(v.getByRole('alertdialog', { name: 'Take over this call' }));
      await nv.show('take-confirm', dialog, async () => { await clearPointer(v); await dialog.getByRole('button', { name: 'Take over' }).click(); }, { actAt: 2000, hold: 300 });
      await expect(v).toHaveURL(new RegExp(`/desk/call/${voiceCall}$`), { timeout: 30000 }); // B2b: no graph node runs while a person holds the call
      const join = v.getByTestId('desk-active').getByRole('button', { name: 'Join audio' });
      await nv.show('sup-join', join, async () => { await clearPointer(v); await join.click(); }, { actAt: 1500, hold: 300 });
      await expect(v.getByTestId('desk-active').getByText('You are on the call.', { exact: true })).toBeVisible({ timeout: 15000 });
      const back = v.getByRole('button', { name: 'Hand back to AI', exact: true });
      await nv.show('hand-back', back, async () => { await clearPointer(v); await back.click(); }, { actAt: 1500 }); // B2b: the same graph thread goes on
      const save = v.getByRole('button', { name: 'Save wrap-up' });
      await expect(save).toBeVisible({ timeout: 30000 });
      await pickOption(v, v.getByRole('combobox', { name: 'How did it end' }), 'resolved');
      await save.click();
      await expect(v.locator('main').getByText('You are offline')).toBeVisible({ timeout: 30000 });
      await caller.getByRole('button', { name: 'End call', exact: true }).click();
      await noLive();
    });

    await test.step('12 the record', async () => {
      await chapterCard(v, nv, { num: ++ch, title: 'The record', subtitle: 'Call page, Audit log, routing' }, { ms: 2400 });
      await callPage(voiceCall, v);
      await nv.point('voice-path', v.getByRole('list', { name: 'Path taken' }), { hold: 1500 });
      const ex = await read(`/api/calls/${voiceCall}/explain`);
      expect.soft(ex.turns.flatMap((t) => t.decisions).some((d) => d.action === 'take_over'), 'Explain lists the take-over').toBe(true);
      expect.soft((ex.graph ?? []).filter((x) => x.node === '__init__' && x.thread === voiceCall).length, 'the take-over and hand back never restarted the graph thread').toBe(1); // B2b
      await nv.point('voice-explain', v.getByRole('table', { name: 'Turns to explain' }), { hold: 2000 });
      await callPage(offerCall, v);
      const trace = v.getByRole('link', { name: 'Open trace' });
      expect.soft(await trace.count(), 'the call page links its trace').toBeGreaterThan(0);
      if (await trace.count()) await nv.point('trace', trace.first(), { hold: 1500 });
      await v.goto(`${CONSOLE}/audit`);
      await expect(v.getByRole('heading', { name: 'Audit log' })).toBeVisible();
      await mark(v);
      for (const [id, action] of [['audit-reject', 'approval.reject'], ['audit-approve', 'approval.approve'], ['audit-decline', 'agent.decline'], ['audit-take', 'calls.take_over'], ['audit-whisper', 'monitor.start.whisper']]) {
        await nv.point(id, await auditRow(v, action), { hold: 1500, pad: 2 });
      }
      await v.goto(`${CONSOLE}/settings`);
      await mark(v);
      const routing = v.locator('.panel').filter({ has: v.getByRole('heading', { name: 'Call routing' }) }).first();
      await expect(routing).toBeVisible({ timeout: 30000 });
      await nv.point('routing', routing, { hold: 2500 });
      await card(v, { title: 'People in the loop', subtitle: 'A person can say no, take the call, or give it back.', tag: 'Demo data' }, { n: nv, say: 'close', keep: true });
      expect(await saveCallAudio(v, kase.dir, 'call-audio-supervisor'), 'the supervisor audio was recorded').toBeGreaterThan(10000);
    });
  } finally {
    writeCueLog(kase.dir, log);
    writeFileSync(`${kase.dir}/blockers.json`, JSON.stringify(BLOCKERS, null, 2));
    for (const x of [cust, waiter]) if (x && !x.page.isClosed()) await quietEndChat(x.page);
    if (caller && !caller.isClosed()) await caller.getByRole('button', { name: 'End call', exact: true }).click({ timeout: 2000 }).catch(() => {});
    for (const x of [handler, sup, agent1, agent2]) await closeDesk(x?.page).catch((e) => console.log(`desk cleanup: ${e.message}`));
    await api.dispose();
    console.log(`calls: freeze ${freezeCall || '-'}, offer ${offerCall || '-'}, waiting ${waitCall || '-'}, voice ${voiceCall || '-'}`);
    const orig = loadBinding(); // the last demo that uses the number
    console.log(`After explain-and-operate, put ${LINE_LABEL} back on the Lines page: ${orig ? `${orig.flow} ${orig.version}` : 'see graph-demo-line.json'}. Then erase C2001 and C2006 and reseed (demos/demo.md, Run order).`);
  }
});
