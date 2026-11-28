// Demo trace-one-call-and-cost: one functionality (follow one call to its masked trace and its cost), three seats in order:
// `customer` (one test chat on the customer page; the question carries an amount), `console` (supervisor: the chat on the wall, its masked
// transcript, Trace id and Open trace, the LLM cost panel, the LLM cost page) and `langfuse` (the chat's trace: agent_session, an llm_node
// whose text shows the amount as "[number withheld]"). Storyboard and owner steps: demos/trace-one-call-and-cost/README.md.
// Built from the unrecorded j8 (git show 85d2e387:e2e/demo/j8-trace-one-call.spec.mjs): its Langfuse sign-in, the off-camera span wait, the
// /project/synapse/ rule. A chat, not a voice call: the typed amount makes the masked value certain (ADR 0092 lets "15000" through; ADR 0042 masks it).
// The observer's sentiment and guard-risk scores (ADR 0022) are not shown: no spec asserts them on screen (README).
// Spends one chat (model requests). Writes nothing else. Refuses without DEMO_CONFIRM=1 and under DEMO_FIXTURES (Langfuse and the customer page are live only).
// The Langfuse password is read from its file into the field (type=password) before that seat's marker; it is never printed, logged or shown.
import { readFileSync, existsSync } from 'node:fs';
import { test, expect, signIn, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { getJson, liveIds, newLiveCall, openChat, endChat } from './sv-lib.mjs';

const ID = 'trace-one-call-and-cost';
const REPO = new URL('../..', import.meta.url).pathname;
const LANGFUSE = process.env.DEMO_LANGFUSE ?? 'https://127.0.0.1:3000'; // keep 127.0.0.1: the session cookie is bound to it
const LF_USER = process.env.DEMO_LANGFUSE_USER ?? 'admin@synapse.local'; // tutorial 09
const LF_PASSWORD_FILE = process.env.DEMO_LANGFUSE_PASSWORD_FILE ?? `${REPO}/.secrets/langfuse/admin_password`; // ADR 0110; not in a worktree
const AMOUNT = '15000';
const QUESTION = `I would like to borrow ${AMOUNT} pounds. What rate would I pay?`;
const MASKED = /\[number withheld\]/; // synapse/guard redact_keypad: a run of 4 or more digits
const SPANS = ['agent_session', 'llm_node']; // livekit-agents span names (j8)
// call and trace ids cut to dots plus their last 4 characters as they enter the DOM; "Call ab12" / "Call ref AB12" to "Call ••••" (j4's mask)
const ID_RE = '\\b[0-9a-f]{8,}\\b';
const SHORT_RE = '\\bCall ref [0-9A-Za-z]{4}\\b|\\bCall (?=[0-9A-Za-z]*\\d)[0-9A-Za-z]{4}\\b';
const MASK_IDS = `const mask = (t) => t.replace(new RegExp(${JSON.stringify(ID_RE)}, 'g'), (m) => '••••••••' + m.slice(-4)).replace(new RegExp(${JSON.stringify(SHORT_RE)}, 'g'), (m) => (m.startsWith('Call ref') ? 'Call ref' : 'Call') + ' ••••');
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

const callsIn = (report) => report.roles.reduce((sum, r) => sum + r.calls, 0);

test(`${ID} one test call: its masked transcript, its cost, its Langfuse trace`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: Langfuse and the customer page are live only; this demo has no fixture path.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a live chat (model requests) and signs in to the shared Langfuse. Set DEMO_CONFIRM=1.');
  if (!existsSync(LF_PASSWORD_FILE)) throw new Error(`missing the Langfuse admin password file (set DEMO_LANGFUSE_PASSWORD_FILE): ${LF_PASSWORD_FILE}`);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };
  let callId = '';

  try {
    // the console first, off camera: the wall lists an ended call only if it was open while the call was live
    const con = await kase.open('console', { initScript: MASK_IDS });
    const s = con.page;
    s.setDefaultTimeout(30000);
    await signIn(con.context, 'supervisor');
    const api = (path) => getJson(con.context, CONSOLE, path);
    await s.goto(`${CONSOLE}/wall`);
    await expect(s.getByRole('heading', { name: 'Live wall' })).toBeVisible();
    await mark(s);
    expect(await liveIds(con.context, CONSOLE), 'no live call on the stack: the new one is found by diffing').toEqual([]);
    const callsBefore = callsIn(await api('/api/cost?days=1'));

    await test.step('1 one test call (the customer page)', async () => {
      const page = (await kase.open('customer', { initScript: MASK_IDS })).page;
      page.setDefaultTimeout(30000);
      await openChat(page);
      await mark(page);
      await page.bringToFront();
      const nc = narrator(kase, lines, { page, seat: 'customer', ...opts });
      await nc.marker();
      await card(page, { title: 'Trace one call and its cost', subtitle: 'A test chat, its masked trace, what it cost', tag: 'Demo data' }, { n: nc, say: 'cold-1' });
      expect(await page.evaluate(() => getComputedStyle(document.getElementById('demo-caption')).fontSize), 'captions are 22 px').toBe('22px');
      await card(page, { title: 'Trace one call and its cost', subtitle: 'Synapse Bank and its customers are fictional.', tag: 'Demo data' }, { n: nc, say: 'title' });
      await chapterCard(page, nc, { num: 1, title: 'One test call', subtitle: 'The customer page' }, { say: 'c-seat' });
      const before = await liveIds(con.context, CONSOLE);
      const box = page.locator('#msg');
      await nc.show('c-ask', box, async () => { await box.click(); await typeSlow(page, QUESTION); await page.keyboard.press('Enter'); }, { actAt: 1200, hold: 600 });
      await expect(page.locator('.msg.me .b').last(), 'the question is sent').toContainText('What rate would I pay?');
      callId = await newLiveCall(con.context, CONSOLE, before);
      const bot = page.locator('.msg.bot .b').last();
      await expect(bot, 'the assistant answered').toBeVisible({ timeout: 120000 });
      await expect(page.locator('.typing')).toHaveCount(0, { timeout: 120000 });
      await nc.point('c-answer', bot, { hold: 2000 });
      const end = page.getByRole('button', { name: 'End chat', exact: true }).first();
      await nc.show('c-end', end, async () => { await clearPointer(page); await endChat(page); }, { actAt: 2200, hold: 1200 });
      await expect.poll(async () => (await api(`/api/calls/${callId}`)).state, { message: 'the chat ended', timeout: 30000 }).toBe('ended');
      await kase.shot(page, '01-chat');
      await card(page, { title: 'Next: the console', tag: 'Demo data' }, { ms: 1200, keep: true }); // a still end for this seat
    });

    await test.step('2 the call page and the cost (console)', async () => {
      // off camera: the cost is written when the call ends
      await expect.poll(async () => (await api(`/api/calls/${callId}/cost`)).roles.length, { message: 'the call has a cost record', timeout: 60000, intervals: [2000] }).toBeGreaterThan(0);
      await s.bringToFront();
      const ns = narrator(kase, lines, { page: s, seat: 'console', ...opts });
      await ns.marker();
      await chapterCard(s, ns, { num: 2, title: 'The call and its cost', subtitle: 'The console, signed in as a supervisor' }, { say: 's-seat' });
      const ended = s.getByRole('button', { name: 'Ended', exact: true });
      await ns.show('s-ended', ended, () => ended.click(), { actAt: 2500, hold: 1500, pad: 1 });
      const row = s.locator(`[data-testid="wall-row"][data-call-id="${callId}"]`);
      await expect(row, 'the chat is on the Ended list').toBeVisible({ timeout: 30000 });
      await expect(row.getByTestId('wall-row-state')).toHaveAttribute('data-state', 'ended');
      await ns.show('s-row', row, async () => { await clearPointer(s); await row.click(); }, { actAt: 2500, hold: 1500, pad: 2 });
      await expect(s).toHaveURL(new RegExp(`/wall/${callId}$`));
      await expect(s.getByTestId('call-detail-ended'), 'the call page says the chat ended').toBeVisible({ timeout: 30000 });
      const transcript = s.getByRole('region', { name: 'Transcript' });
      const masked = transcript.getByText(MASKED).first();
      await expect(masked, 'the transcript shows the amount masked').toBeVisible();
      await expect(transcript, 'the typed amount is not in the transcript').not.toContainText(AMOUNT);
      await ns.point('s-masked', masked, { hold: 2000, pad: 4 });
      const fact = (label) => { const dt = s.locator('dt').filter({ hasText: new RegExp(`^${label}$`) }); return { dt, dd: dt.locator('xpath=following-sibling::dd[1]') }; };
      const tid = fact('Trace id'), open = s.getByRole('link', { name: 'Open trace' });
      await expect(tid.dd, 'the call page shows its trace id').toBeVisible();
      await expect(open, 'Open trace is shown (CONSOLE_TRACE_URL is set)').toBeVisible();
      await tid.dt.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('s-trace', together(tid.dt, tid.dd, open), { hold: 2000, pad: 2 });
      const cost = s.getByRole('region', { name: 'LLM cost' });
      await cost.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); });
      await expect(cost.getByRole('table', { name: 'Cost by role' }), 'the call\'s cost by role').toBeVisible();
      const total = cost.getByTestId('cost-total');
      await expect(total).toContainText('Total:');
      await kase.shot(s, '02-call-page');
      await ns.point('s-cost', cost, { hold: 2000 });
      await ns.point('s-total', total, { hold: 1500, pad: 4 });
      const costLink = s.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'LLM cost', exact: true });
      await ns.show('s-costpage', costLink, async () => { await clearPointer(s); await costLink.click(); }, { actAt: 1500, hold: 800 });
      await expect(s.getByRole('heading', { name: 'LLM cost' })).toBeVisible();
      const day = s.getByRole('group', { name: 'Period' }).getByRole('button', { name: 'Last day' });
      await ns.show('s-day', day, () => day.click(), { actAt: 1200, hold: 1000, pad: 4 });
      await expect(day).toHaveAttribute('aria-pressed', 'true');
      const byRole = s.getByRole('region', { name: 'By role' });
      await expect(byRole.getByRole('columnheader', { name: 'Calls' })).toBeVisible();
      await expect(byRole.getByTestId('cost-total')).toContainText('Total:');
      expect(callsIn(await api('/api/cost?days=1')), 'the last day counts this call').toBeGreaterThan(callsBefore);
      await kase.shot(s, '03-cost-page');
      await ns.point('s-byrole', byRole, { hold: 2500 });
      await card(s, { title: 'Next: the trace in Langfuse', tag: 'Demo data' }, { ms: 1200, keep: true });
    });

    await test.step('3 the trace (Langfuse)', async () => {
      const link = (await api(`/api/calls/${callId}`)).trace_url;
      expect(link, 'the call page has an Open trace link').toMatch(/\/project\/synapse\/traces\/[0-9a-f]{32}$/);
      if (new URL(link).origin !== new URL(LANGFUSE).origin) console.log(`candidate defect: Open trace points at ${new URL(link).origin}, Langfuse is served at ${new URL(LANGFUSE).origin}`);
      const traceUrl = `${LANGFUSE}${new URL(link).pathname}`; // stays on /project/synapse/...: never the org or project picker (the sibling project tenant shares this Langfuse)
      const lf = await kase.open('langfuse', { initScript: MASK_IDS });
      const l = lf.page;
      l.setDefaultTimeout(30000);
      // off camera, before this seat's marker: sign in with the password read from its file into a password field; nothing is printed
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
      // off camera: the spans are exported when the session closes, so reload until the trace shows them; then find the llm_node whose text holds the masked amount
      const spans = (name) => l.getByText(name, { exact: true });
      await expect(async () => { await l.goto(traceUrl); for (const name of SPANS) await expect(spans(name).first(), `span ${name} on the trace`).toBeVisible({ timeout: 10000 }); }).toPass({ timeout: 240000, intervals: [10000] });
      let pick = -1;
      for (let i = 0; i < Math.min(await spans('llm_node').count(), 8) && pick < 0; i++) {
        await spans('llm_node').nth(i).click();
        if (await l.getByText(MASKED).first().waitFor({ state: 'visible', timeout: 5000 }).then(() => true, () => false)) pick = i;
      }
      expect(pick, 'an llm_node shows the amount as [number withheld]').toBeGreaterThan(-1);
      await l.goto(traceUrl); // back to the unselected trace for the take
      await expect(spans('agent_session').first()).toBeVisible({ timeout: 30000 });
      await mark(l);
      await l.bringToFront();
      const nl = narrator(kase, lines, { page: l, seat: 'langfuse', ...opts });
      await nl.marker();
      await chapterCard(l, nl, { num: 3, title: 'Its trace', subtitle: 'Langfuse, the call\'s trace' }, { ms: 2400 });
      await nl.point('l-open', l.getByRole('main').or(l.locator('body')).first(), { hold: 1500 });
      await nl.point('l-agent', spans('agent_session').first(), { hold: 2000 });
      const llm = spans('llm_node').nth(pick);
      await nl.show('l-llm', llm, async () => { await clearPointer(l); await llm.click(); }, { actAt: 2500, hold: 1500 });
      const masked = l.getByText(MASKED).first();
      await expect(masked, 'the selected llm_node shows the masked amount').toBeVisible({ timeout: 15000 });
      expect(await l.getByText(AMOUNT).count(), 'the typed amount is not on the trace page').toBe(0);
      await kase.shot(l, '04-trace');
      await nl.point('l-masked', masked, { hold: 2500, pad: 4 });
      const tail = { title: 'What this does not show', subtitle: 'A voice call and its turn spans. The observer\'s sentiment and guard-risk scores. Jaeger. The other tenant on this Langfuse.', tag: 'Demo data' };
      await card(l, tail, { n: nl, say: ['limits', 'next'], keep: true }); // the video ends on it
      await pause(l, 800);
    });
  } finally {
    writeCueLog(kase.dir, log);
  }
});

// several locators as one spotlight target (their bounding box together), from j8
function together(...locs) {
  return {
    scrollIntoViewIfNeeded: () => locs[0].scrollIntoViewIfNeeded(),
    async boundingBox() {
      const bs = (await Promise.all(locs.map((l) => l.boundingBox()))).filter(Boolean);
      const x = Math.min(...bs.map((b) => b.x)), y = Math.min(...bs.map((b) => b.y));
      return { x, y, width: Math.max(...bs.map((b) => b.x + b.width)) - x, height: Math.max(...bs.map((b) => b.y + b.height)) - y };
    },
  };
}
