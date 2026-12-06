// Demo trace-one-call-and-cost: ONE call followed across its agents, three seats in order, one continuous story (no chapter cards):
// `customer` (the Balance line: the front door agent verifies the caller, hands her to the lost card agent, which gives her balance),
// `console` (supervisor: the ended call's Path, Trace id and Open trace, cost by role, the LLM cost page) and `langfuse` (the call's trace:
// the agent session with the call-state spans, the `transfer` tool calls and their targets, the call-state handoff step; then the session:
// traces, tokens and cost, the tools called in order, the memory traces). Storyboard and gaps: demos/trace-one-call-and-cost/README.md.
// Rewrites the earlier single-agent loan chat. Read-only on the bank: a balance, never a freeze. Persona Cy Demo (C2003, as everyday-requests).
// Spends one verified chat (model requests) and leaves one memory record. Refuses without DEMO_CONFIRM=1 and under DEMO_FIXTURES.
// Langfuse is shared with the sibling project tenant: this spec only reads /project/synapse/... pages, never opens the organisation or project picker.
// The Langfuse password is read from its file into a password field before that seat's marker; it is never printed, logged or shown.
import { readFileSync, existsSync } from 'node:fs';
import { test, expect, signIn, CONSOLE, CALLER, FIXTURES } from './lib.mjs';
import { signInLangfuse } from './langfuse.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card } from './cards.mjs';
import { pause, demoTag, clearPointer, callerView, pointAt } from './ui.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';
import { MASK_IDS, together, fact } from './cx-voice.mjs';

const ID = 'trace-one-call-and-cost';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Cy Demo'; // C2003: no accounts, so the balance is read-only and nothing is spent but model calls
const LANGFUSE = process.env.DEMO_LANGFUSE ?? 'https://127.0.0.1:3000'; // keep 127.0.0.1: the session cookie is bound to it
const LF_USER = process.env.DEMO_LANGFUSE_USER ?? 'admin@synapse.local'; // tutorial 09
const LF_PASSWORD_FILE = process.env.DEMO_LANGFUSE_PASSWORD_FILE ?? `${REPO}/.secrets/langfuse/admin_password`; // ADR 0110; not in a worktree
const BALANCE_Q = 'What is my balance? I can confirm who I am.'; // the plain ask got "I can't look up balances" from the line's front door
const BALANCE = /\byour balance (is|of)\b|(£|\$|€)\s?\d/i; // the sentence, not the amount: Cy Demo has no accounts, so it may read "zero"
const HANDOFF_SAID = /through to the team/i; // the front door's own words when it hands over (everyday-requests probe, rec-b4)
const REFUSED = /Refused: the caller must verify/; // the guard's output on a transfer before verification (seen live on a lost-card call)
const TARGET = 'lost_card'; // the account line's second agent (flows/account_line)

// seed-callers.env rows are `key<TAB>name<TAB>value`; returns the persona's id and date of birth (never printed)
function personaFrom(text, name) {
  const v = {};
  for (const line of text.split('\n')) {
    const [key, who, value] = line.split('\t');
    if (who === name && value) v[key] ??= value.trim();
  }
  if (!v['customer-id'] || !v.dob) throw new Error(`persona "${name}" has no customer-id and dob in the callers file`);
  return { id: v['customer-id'], dob: v.dob };
}

// the one-time code is blurred the moment it enters the DOM, so no frame shows it
const BLUR_CODE = `new MutationObserver(() => { for (const el of document.querySelectorAll('.phone .code')) if (el.style.filter !== 'blur(8px)') el.style.filter = 'blur(8px)'; }).observe(document, { childList: true, subtree: true });`;
// the status pill and the chat are small at zoom 1; a constructed sheet, since the customer page's CSP blocks a <style> tag
const BIG_PILL = () => { const sh = new CSSStyleSheet(); sh.replaceSync('.pill{zoom:1.2}'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; };

const callsIn = (report) => report.roles.reduce((sum, r) => sum + r.calls, 0);

test(`${ID} one call across its agents: the call, the console, the Langfuse trace and session`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: Langfuse and the customer page are live only; this demo has no fixture path.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a live chat (model requests) and signs in to the shared Langfuse. Set DEMO_CONFIRM=1.');
  if (!existsSync(LF_PASSWORD_FILE)) throw new Error(`missing the Langfuse admin password file (set DEMO_LANGFUSE_PASSWORD_FILE): ${LF_PASSWORD_FILE}`);
  const persona = personaFrom(readFileSync(CALLERS, 'utf8'), PERSONA);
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
    await expect(s.getByRole('heading', { name: 'Floor', level: 1 })).toBeVisible();
    await mark(s);
    expect(await liveIds(con.context, CONSOLE), 'no live call on the stack: the new one is found by diffing').toEqual([]);
    const callsBefore = callsIn(await api('/api/cost?days=1'));

    await test.step('the call (customer page)', async () => {
      const page = (await kase.open('customer', { initScript: BLUR_CODE })).page;
      page.setDefaultTimeout(30000);
      const chat = page.getByRole('region', { name: 'Chat with us' });
      const bots = page.locator('.msg.bot .b');
      const typing = page.locator('.typing');
      const composer = page.locator('#msg').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
      const secretForm = page.locator('#secret').locator('xpath=ancestor::*[contains(@class,"comp")][1]');
      const status = page.getByRole('status', { name: 'Verification status' });
      const nc = narrator(kase, lines, { page, seat: 'customer', ...opts });
      const settle = async () => { // typing dots gone and no new agent message for 1 s
        let seen = -1;
        for (;;) {
          await expect(typing).toHaveCount(0, { timeout: 120000 });
          const c = await bots.count();
          if (c === seen) return;
          seen = c;
          await pause(page, 1000);
        }
      };
      // typing is the beat's action; Enter comes after the line, so the typed text (dots for a secret) stays lit while it is spoken
      const typed = async (id, target, sel, text, o = { hold: 600 }) => {
        await nc.show(id, target, async () => { await page.locator(sel).click(); await page.locator(sel).pressSequentially(text, { delay: 60 }); }, o);
        await page.keyboard.press('Enter');
      };
      const field = (label) => expect(page.getByLabel(label, { exact: true }), `the ${label} field appears`).toBeVisible({ timeout: 120000 });

      await page.goto(CALLER);
      await page.evaluate(BIG_PILL);
      await mark(page);
      const tab = page.getByRole('tab', { name: 'Chat with us' }); // tabs exist only on narrow viewports; at 1280 both panels show
      if (await tab.isVisible()) await tab.click();
      await expect(chat).toBeVisible({ timeout: 30000 });
      await page.bringToFront();
      await nc.marker();
      nc.chapter('The call');

      const radio = page.getByRole('radio', { name: /^Balance and recent activity/ });
      await expect(radio, 'the Balance line is offered').toBeVisible({ timeout: 30000 });
      await nc.show('open', radio.locator('xpath=ancestor::label[1]'), async () => {}, { hold: 800, pad: 4 });
      await nc.show('pick', radio.locator('xpath=ancestor::label[1]'), () => radio.check(), { actAt: 1800, hold: 1000, pad: 4 });
      await expect(radio).toBeChecked();
      await callerView(page); // chat fills the frame; only now, because it hides the line chooser

      const before = await liveIds(con.context, CONSOLE);
      await page.evaluate(() => window.scrollTo(0, 0));
      await typed('ask', composer, '#msg', BALANCE_Q, { hold: 600 });
      callId = await newLiveCall(con.context, CONSOLE, before);
      const wid = await nc.say('wait-id', { wait: false }); // the front door takes about 9 s to ask for the ID
      await field('Customer ID');
      await wid.done();
      await expect(page.locator('#secret'), 'the private field shows dots').toHaveAttribute('type', 'password');
      await typed('id', secretForm, '#secret', persona.id);
      await expect(page.locator('.msg.me .b', { hasText: '[customer ID withheld]' }), 'the chat shows the ID as withheld').toBeVisible({ timeout: 30000 });
      await settle();
      await field('Date of birth');
      await typed('dob', secretForm, '#secret', persona.dob);
      await expect(page.locator('.msg.me .b', { hasText: '[date of birth withheld]' }), 'the chat shows the date of birth as withheld').toBeVisible({ timeout: 30000 });
      await settle();
      const phone = page.getByRole('group', { name: /^Demo phone/ });
      await expect(phone, 'the demo phone panel is missing: the customer bundle must be the STACK_DEMO=1 build').toBeVisible({ timeout: 120000 });
      const code = page.locator('.phone .code');
      await expect(code, 'the demo phone shows a code').toBeVisible({ timeout: 120000 });
      expect(await code.evaluate((el) => el.style.filter), 'the code is blurred').toBe('blur(8px)');
      const digits = (await code.innerText()).trim();
      await field('One-time code');
      expect((await bots.allInnerTexts()).some((t) => BALANCE.test(t)), 'no balance was given before the code was typed').toBe(false);
      await typed('code', secretForm, '#secret', digits, { hold: 1200 });
      await expect(status.getByText('We have confirmed it is you'), 'the chat is verified').toBeVisible({ timeout: 120000 });
      await expect(page.locator('.msg', { hasText: digits }), 'the code is not echoed in the chat').toHaveCount(0);
      for (const v of [persona.id, persona.dob]) await expect(chat.getByText(v), 'no typed secret is shown in the chat').toHaveCount(0);
      await status.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await nc.point('verified', status, { hold: 2000 });
      // the specialist may already be answering while the status beat plays: wait for the whole exchange
      await expect.poll(async () => BALANCE.test((await bots.last().innerText().catch(() => '')).trim()) && (await typing.count()) === 0,
        { message: 'the balance reply ("Your balance is ...")', timeout: 120000, intervals: [300] }).toBe(true);
      await settle();
      const said = page.locator('.msg.bot .b', { hasText: HANDOFF_SAID }).first();
      await expect(said, 'the front door said it put her through to the team').toBeVisible();
      await nc.point('handoff', said, { hold: 1500 });
      await kase.shot(page, '01-balance');
      await nc.point('balance', bots.last(), { hold: 2000 });
      const endBtn = chat.locator('header').getByRole('button', { name: 'End chat', exact: true });
      await nc.show('end', endBtn, async () => {
        await endBtn.click();
        await clearPointer(page); // the confirm strip opens over the chat
        await page.getByRole('alert').filter({ hasText: 'End this chat?' }).getByRole('button', { name: 'End chat' }).click();
        await expect(chat.getByText('Chat ended'), 'the chat ended').toBeVisible({ timeout: 30000 });
      }, { actAt: 900, hold: 1500 });
      await expect.poll(async () => (await api(`/api/calls/${callId}`)).state, { message: 'the chat ended', timeout: 30000 }).toBe('ended');
    });

    await test.step('the console', async () => {
      // off camera: the cost is written when the call ends
      await expect.poll(async () => (await api(`/api/calls/${callId}/cost`)).roles.length, { message: 'the call has a cost record', timeout: 60000, intervals: [2000] }).toBeGreaterThan(0);
      const detail = await api(`/api/calls/${callId}`);
      const steps = detail.path.map((p) => p.step);
      expect(steps.indexOf('front'), `the path starts at the front door step (${steps.join(', ')})`).toBeGreaterThan(-1);
      expect(steps.indexOf('account'), `the path reaches the account step (${steps.join(', ')})`).toBeGreaterThan(steps.indexOf('front'));
      await s.bringToFront();
      const ns = narrator(kase, lines, { page: s, seat: 'console', ...opts });
      await ns.marker();
      ns.chapter('The console');
      const ended = s.getByRole('button', { name: 'Ended', exact: true });
      const row = s.locator(`[data-testid="wall-row"][data-call-id="${callId}"]`);
      await ns.show('s-row', ended, async () => {
        await ended.click();
        await expect(row, 'the chat is on the Ended list').toBeVisible({ timeout: 30000 });
        await expect(row.getByTestId('wall-row-state')).toHaveAttribute('data-state', 'ended');
        await clearPointer(s);
        await row.click();
      }, { actAt: 2500, hold: 1500, pad: 4 });
      await expect(s).toHaveURL(new RegExp(`/wall/${callId}$`));
      await expect(s.getByTestId('call-detail-ended'), 'the call page says the chat ended').toBeVisible({ timeout: 30000 });
      const path = s.getByRole('list', { name: 'Path taken' });
      await expect(path, 'the Path list').toBeVisible();
      await expect(path.getByTestId('call-detail-path-item').filter({ hasText: 'front' }).first()).toBeVisible();
      await expect(path.getByTestId('call-detail-path-item').filter({ hasText: 'account' }).first()).toBeVisible();
      await ns.point('s-path', path, { hold: 2500 });
      const tid = fact(s, 'Trace id'), open = s.getByRole('link', { name: 'Open trace' });
      await expect(tid.dd, 'the call page shows its trace id').toBeVisible();
      await expect(open, 'Open trace is shown (CONSOLE_TRACE_URL is set)').toBeVisible();
      await tid.dt.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('s-trace', together(tid.dt, tid.dd, open), { hold: 2000, pad: 2 });
      const cost = s.getByRole('region', { name: 'LLM cost' });
      await cost.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); });
      const table = cost.getByRole('table', { name: 'Cost by role' });
      await expect(table, 'the call\'s cost by role').toBeVisible();
      await expect(table, 'the cost is by role, not by agent: no agent name in it').not.toContainText(/front_door|lost_card/);
      await expect(cost.getByTestId('cost-total')).toContainText('Total:');
      await kase.shot(s, '02-call-page');
      await ns.point('s-cost', cost, { hold: 2500 });
      const costLink = s.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'LLM cost', exact: true });
      const day = s.getByRole('group', { name: 'Period' }).getByRole('button', { name: 'Last day' });
      await ns.show('s-costpage', costLink, async () => {
        await clearPointer(s);
        await costLink.click();
        await expect(s.getByRole('heading', { name: 'LLM cost' })).toBeVisible();
        await day.click();
        await expect(day).toHaveAttribute('aria-pressed', 'true');
        await expect(s.getByRole('region', { name: 'By role' }).getByRole('columnheader', { name: 'Calls' })).toBeVisible();
      }, { actAt: 1500, hold: 2500 });
      expect(callsIn(await api('/api/cost?days=1')), 'the last day counts this call').toBeGreaterThan(callsBefore);
      await kase.shot(s, '03-cost-page');
    });

    await test.step('the trace and session (Langfuse)', async () => {
      const link = (await api(`/api/calls/${callId}`)).trace_url;
      expect(link, 'the call page has an Open trace link').toMatch(/\/project\/synapse\/traces\/[0-9a-f]{32}$/);
      if (new URL(link).origin !== new URL(LANGFUSE).origin) console.log(`candidate defect: Open trace points at ${new URL(link).origin}, Langfuse is served at ${new URL(LANGFUSE).origin}`);
      const traceUrl = `${LANGFUSE}${new URL(link).pathname}`; // stays on /project/synapse/...
      const sessionUrl = `${LANGFUSE}/project/synapse/sessions/${callId}`; // the session id is the call id
      const lf = await kase.open('langfuse', { initScript: MASK_IDS });
      const l = lf.page;
      l.setDefaultTimeout(30000);
      // off camera, before this seat's marker: sign in with the password read from its file into a password field; nothing is printed
      await signInLangfuse(l, expect, { base: LANGFUSE, user: LF_USER, passwordFile: LF_PASSWORD_FILE });
      const row = (name) => l.getByText(name, { exact: true }); // Langfuse 4.79: a tree row is plain text, not a named button
      const search = () => l.getByPlaceholder('Search').first();
      const bodyHas = async (v) => (await l.locator('body').innerText()).includes(v);
      // off camera: spans are exported when the session closes; reload until the trace shows them. Then read the transfers, so only what is on the page is narrated
      await expect(async () => { await l.goto(traceUrl); await expect(row('agent_session').first(), 'span agent_session on the trace').toBeVisible({ timeout: 10000 }); }).toPass({ timeout: 240000, intervals: [10000] });
      await expect(row('callstate POST /calls').first(), 'the call-state spans are in the same trace').toBeVisible();
      await search().fill('transfer');
      await expect(row('transfer').first(), 'a transfer tool call on the trace').toBeVisible({ timeout: 15000 });
      const n = await row('transfer').count();
      let refused = -1, accepted = -1;
      for (let i = 0; i < n; i++) {
        await row('transfer').nth(i).click();
        await expect(l.getByText(TARGET, { exact: true }).first(), `transfer ${i + 1} shows its target`).toBeVisible({ timeout: 15000 });
        await l.waitForLoadState('networkidle').catch(() => {});
        await pause(l, 2500); // let the right pane redraw: the previous transfer's text must not be read as this one's (1.5 s was too short)
        if ((await l.getByText(REFUSED).count()) > 0) { if (refused < 0) refused = i; } else accepted = i;
      }
      expect(accepted, 'a transfer to lost_card that was not refused').toBeGreaterThan(-1);
      await search().fill('handoff');
      await expect(row('callstate POST /calls/{call_id}/handoff').first(), 'the call-state handoff step on the trace').toBeVisible({ timeout: 15000 });
      await l.goto(sessionUrl); // the session: memory traces are written at the end of the call, so reload until they show
      await expect(async () => { await l.reload(); await expect(l.getByText(/^memory (GET|POST|PUT) /).first(), 'a memory trace in the session').toBeVisible({ timeout: 10000 }); }).toPass({ timeout: 120000, intervals: [10000] });
      await expect(l.getByText('callstate POST /calls', { exact: true }).first(), 'the session lists the call-state trace').toBeVisible();
      await expect(l.getByText(/^\d+ traces?$/).filter({ visible: true }).first()).toBeVisible();
      await expect(l.getByText(/^\$\d/).filter({ visible: true }).first(), 'the session shows a cost').toBeVisible();
      for (const v of [persona.id, persona.dob]) expect(await bodyHas(v), 'no typed secret on the session page').toBe(false);
      await l.goto(traceUrl); // back to the start for the take
      await expect(row('agent_session').first()).toBeVisible({ timeout: 30000 });
      await mark(l);
      await l.bringToFront();
      const nl = narrator(kase, lines, { page: l, seat: 'langfuse', ...opts });
      await nl.marker();
      nl.chapter('Langfuse');
      await nl.point('l-open', l.getByRole('main').or(l.locator('body')).first(), { hold: 1500 });
      const box = search();
      // agent_session is far down the virtual list: the search brings it on screen, then the box sits on that one row
      await nl.show('l-agent', box, async () => {
        await clearPointer(l); await box.pressSequentially('agent_session', { delay: 60 });
        await expect(row('agent_session').first()).toBeVisible({ timeout: 15000 });
        await pointAt(l, row('agent_session').first(), { pad: 4 });
      }, { actAt: 3000, hold: 2500, pad: 4 });
      await nl.show('l-search', box, async () => { await box.fill(''); await box.pressSequentially('transfer', { delay: 80 }); }, { actAt: 2000, hold: 1200 });
      await expect(row('transfer').first()).toBeVisible();
      if (refused > -1) {
        await row('transfer').nth(refused).click();
        await nl.point('l-refused', l.getByText(REFUSED).first(), { hold: 2500, pad: 4 });
      }
      const ok = row('transfer').nth(accepted);
      await nl.show('l-target', ok, async () => { await clearPointer(l); await ok.click(); }, { actAt: 2500, hold: 2500 });
      await expect(l.getByText(TARGET, { exact: true }).first(), 'the opened transfer names its target').toBeVisible();
      await kase.shot(l, '04-transfer');
      const hs = row('callstate POST /calls/{call_id}/handoff').first();
      await nl.show('l-handoff', box, async () => { await box.fill(''); await box.pressSequentially('handoff', { delay: 80 }); await expect(hs).toBeVisible(); }, { actAt: 1200, hold: 2000 });
      const sessLink = l.getByRole('link', { name: /^session$/ });
      await nl.show('l-session', sessLink, async () => { await clearPointer(l); await sessLink.click(); await expect(l).toHaveURL(/\/sessions\//); }, { actAt: 3500, hold: 1200, pad: 6 });
      const traces = l.getByText(/^\d+ traces?$/).filter({ visible: true }).first(), tokens = l.getByText(/tokens$/).filter({ visible: true }).first(), usd = l.getByText(/^\$\d/).filter({ visible: true }).first();
      await expect(tokens).toBeVisible({ timeout: 30000 });
      await kase.shot(l, '05-session');
      await nl.point('l-stats', together(traces, tokens, usd), { hold: 2500, pad: 6 });
      await nl.point('l-tools', l.getByText('callstate POST /calls', { exact: true }).first(), { hold: 2500, pad: 6 });
      await nl.point('l-memory', l.getByText(/^memory (GET|POST|PUT) /).first(), { hold: 2500, pad: 6 });
      const tail = { title: 'What this does not show', subtitle: 'Cost for each agent: the console splits cost by role. The observer\'s scores. A voice call\'s turn spans. Jaeger. The other tenant on this Langfuse.', tag: 'Demo data' };
      await card(l, tail, { n: nl, say: ['close', 'next'], keep: true }); // the video ends on it
      await pause(l, 800);
    });
  } finally {
    writeCueLog(kase.dir, log);
  }
});
