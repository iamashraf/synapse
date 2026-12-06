// Demo one-call-forensics, narrated, two on-camera seats in order: `console` (supervisor: one chat's call page) then `langfuse` (the same call's trace).
// Storyboard and owner steps: demos/one-call-forensics/README.md.
// Off camera first: a verified chat on the Balance line (obs-lib.mjs balanceChat, persona Cy Demo, as trace-one-call-and-cost): one wrong date of birth
// is refused, the right one and the demo phone's code verify, the front door hands over to the account specialist. Read only: a balance, nothing frozen.
// On camera: Path, Prompts used, Refused attempts, Cost by role, Turns, the Explain drawer on the hand-off reply, then the trace (duration, cost, tokens,
// the transfer). Every narrated claim is asserted from recorded data before its line, never from model wording.
// Live side effects: one chat and its model calls (cents), one memory record, one failed date for C2003 (cleared by the verified chat), audit rows for the views.
// Refuses without DEMO_CONFIRM=1 and under DEMO_FIXTURES. Langfuse is shared with the sibling project tenant: read only, /project/synapse/... pages only.
// The Langfuse password is read from its file into a password field before that seat's marker; it is never printed, logged or shown.
// Clips first: scripts/demo_narration.sh one-call-forensics
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/one-call-forensics.spec.mjs
import { existsSync } from 'node:fs';
import { test, expect, signIn, CALLER, CONSOLE, FIXTURES } from './lib.mjs';
import { signInLangfuse } from './langfuse.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card } from './cards.mjs';
import { pause, demoTag, clearPointer, pointAt } from './ui.mjs';
import { getJson, liveIds, newLiveCall } from './sv-lib.mjs';
import { MASK_IDS, together } from './cx-voice.mjs';
import { balanceChat, readPersona, BLUR_CODE } from './obs-lib.mjs';

const ID = 'one-call-forensics';
const REPO = new URL('../..', import.meta.url).pathname;
const CALLERS = process.env.DEMO_CALLERS ?? `${REPO}/.secrets/demo/seed-callers.env`;
const PERSONA = process.env.DEMO_PERSONA ?? 'Cy Demo'; // C2003: no accounts, so the balance is read-only
const LANGFUSE = process.env.DEMO_LANGFUSE ?? 'https://127.0.0.1:3000'; // keep 127.0.0.1: the session cookie is bound to it
const LF_USER = process.env.DEMO_LANGFUSE_USER ?? 'admin@synapse.local';
const LF_PASSWORD_FILE = process.env.DEMO_LANGFUSE_PASSWORD_FILE ?? `${REPO}/.secrets/langfuse/admin_password`;

test(`${ID} one call end to end: path, prompts, refusal, cost, turns, the Explain drawer, the Langfuse trace`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: Langfuse and the call are live only; this demo has no fixture path.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this starts a live chat (model requests) and signs in to the shared Langfuse. Set DEMO_CONFIRM=1.');
  if (!existsSync(LF_PASSWORD_FILE)) throw new Error(`missing the Langfuse admin password file (set DEMO_LANGFUSE_PASSWORD_FILE): ${LF_PASSWORD_FILE}`);
  const persona = readPersona(CALLERS, PERSONA);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };

  try {
    const con = await kase.open('console', { initScript: MASK_IDS });
    const s = con.page;
    s.setDefaultTimeout(30000);
    await signIn(con.context, 'supervisor');
    const api = (path) => getJson(con.context, CONSOLE, path);
    if (!process.env.DEMO_CALL_ID) expect(await liveIds(con.context, CONSOLE), 'no live call on the stack: the new one is found by diffing').toEqual([]);

    // DEMO_CALL_ID pins an ended call made by an earlier run of this chat (skips the chat), as who-froze-the-card does
    let callId = process.env.DEMO_CALL_ID ?? '';
    if (!callId) {
      // off camera: the chat; its page is a second context that is never muxed
      {
        const page = (await kase.open('customer', { initScript: BLUR_CODE })).page;
        page.setDefaultTimeout(30000);
        let before = [];
        await balanceChat(page, CALLER, persona, {
          onOpen: async (when) => {
            if (when === 'before-ask') before = await liveIds(con.context, CONSOLE);
            else callId = await newLiveCall(con.context, CONSOLE, before);
          },
        });
      }
    }
    await expect.poll(async () => (await api(`/api/calls/${callId}`)).state, { message: 'the chat ended', timeout: 30000 }).toBe('ended');
    await expect.poll(async () => (await api(`/api/calls/${callId}/cost`)).roles.length, { message: 'the call has a cost record', timeout: 60000, intervals: [2000] }).toBeGreaterThan(0);

    // off camera: the recorded facts every narrated line relies on
    const detail = await api(`/api/calls/${callId}`);
    const steps = detail.path.map((p) => p.step);
    expect(steps.indexOf('front'), `the path starts at the front step (${steps.join(', ')})`).toBeGreaterThan(-1);
    expect(steps.indexOf('account'), `the path reaches the account step (${steps.join(', ')})`).toBeGreaterThan(steps.indexOf('front'));
    const refusals = (await api(`/api/calls/${callId}/refusals`)).items;
    expect(refusals.filter((r) => r.action === 'chat_verify_start' && r.outcome === 'refused'), 'the one wrong date of birth is a refused check').toHaveLength(1);
    const explain = await api(`/api/calls/${callId}/explain`);
    const handoffTurn = explain.turns.find((t) => t.decisions.some((d) => d.action === 'handoff' && d.outcome === 'allowed' && d.reason === 'lost_card'));
    expect(handoffTurn, 'a reply whose checks include the allowed hand-off to lost_card').toBeTruthy();
    expect(handoffTurn.prompt?.agent && handoffTurn.prompt.version, 'the hand-off reply has its prompt and version').toBeTruthy();
    expect(handoffTurn.timing?.llm_ttft_s?.length, 'the hand-off reply has a model first token time').toBeGreaterThan(0);
    const turns = (await api(`/api/calls/${callId}/turns`)).items;
    expect(turns.some((t) => t.llm_ttft_s.length > 0), 'a turn with a model first token time').toBe(true);
    const traceLink = detail.trace_url;
    expect(traceLink, 'the call page has an Open trace link').toMatch(/\/project\/synapse\/traces\/[0-9a-f]{32}$/);

    await s.goto(`${CONSOLE}/wall/${callId}`); // the wall lists only calls that ended while it was open, so the call page is opened by address
    await expect(s.getByTestId('call-detail-ended'), 'the call page says the chat ended').toBeVisible({ timeout: 30000 });
    const path = s.getByRole('list', { name: 'Path taken' });
    await expect(path.getByTestId('call-detail-path-item').filter({ hasText: 'front' }).first()).toBeVisible();
    await expect(path.getByTestId('call-detail-path-item').filter({ hasText: 'account' }).first()).toBeVisible();
    const prompts = s.getByTestId('call-prompts'); // "Prompts used": quiet when the registry has nothing, so its line is said only when shown
    const hasPrompts = await prompts.waitFor({ state: 'visible', timeout: 5000 }).then(() => true, () => false);
    await s.waitForLoadState('networkidle').catch(() => {});
    await expect(async () => { // off camera: a panel can fail to load on a busy host; no error banner may be in the take
      const again = s.getByRole('button', { name: 'Try again' }).first();
      if (await again.isVisible()) { await again.click(); await pause(s, 3000); }
      await expect(again).toBeHidden({ timeout: 1000 });
    }).toPass({ timeout: 90000, intervals: [2000] });
    await mark(s);
    await s.bringToFront();

    const ns = narrator(kase, lines, { page: s, seat: 'console', ...opts });
    await ns.marker();
    await ns.point('open', s.getByTestId('call-detail-ended'), { hold: 1500, pad: 4 });
    await ns.point('path', path, { hold: 2000, pad: 2 });
    if (hasPrompts) {
      const dt = s.locator('dt').filter({ hasText: /^Prompts used$/ });
      await dt.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('prompts', together(dt, prompts), { hold: 1800, pad: 2 });
    }
    const refused = s.getByTestId('call-refusals');
    await expect(refused.locator('[data-testid="call-refusals-row"][data-action="chat_verify_start"]'), 'the wrong date of birth is one refused identity check').toHaveCount(1, { timeout: 30000 });
    await refused.evaluate((el) => { el.style.scrollMarginTop = '120px'; el.scrollIntoView({ block: 'start' }); });
    await ns.point('refused', refused, { hold: 1500 });
    const cost = s.getByRole('region', { name: 'LLM cost' });
    const table = cost.getByRole('table', { name: 'Cost by role' });
    await expect(table, 'the call\'s cost by role').toBeVisible();
    await expect(cost.getByTestId('cost-total')).toContainText('Total:');
    await cost.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); });
    await kase.shot(s, '01-cost');
    await ns.point('cost', cost, { hold: 2000 });
    const turnsPanel = s.getByTestId('call-turns');
    await expect(turnsPanel.getByTestId('call-turns-row'), 'one row per timed turn').not.toHaveCount(0, { timeout: 30000 });
    await expect(turnsPanel.getByTestId('call-turns-summary')).toBeVisible();
    await turnsPanel.evaluate((el) => { el.style.scrollMarginTop = '120px'; el.scrollIntoView({ block: 'start' }); });
    await ns.point('turns', turnsPanel, { hold: 2000 });
    const explainPanel = s.getByTestId('call-explain');
    await expect(explainPanel.getByTestId('call-explain-row')).not.toHaveCount(0, { timeout: 30000 });
    await expect(explainPanel.getByTestId('call-explain-row').filter({ hasText: /Front door v\d+/ }).first(), 'a reply row names its prompt and version').toBeVisible();
    await explainPanel.evaluate((el) => { el.style.scrollMarginTop = '120px'; el.scrollIntoView({ block: 'start' }); });
    await ns.point('explain', explainPanel, { hold: 1500 });
    const row = explainPanel.locator(`[data-testid="call-explain-row"][data-seq="${handoffTurn.seq ?? 'after'}"]`);
    const why = row.getByRole('button', { name: /^(Why the AI replied as it did at |What happened after the last reply)/ });
    const dialog = s.getByRole('dialog');
    await ns.show('why', why, async () => { await clearPointer(s); await why.click(); await expect(dialog).toBeVisible(); }, { actAt: 1500, hold: 1200, pad: 4 });
    const handoff = dialog.locator('[data-testid="explain-decision"][data-action="handoff"]').first();
    await expect(handoff).toContainText('Hand-off to a specialist');
    await expect(handoff).toContainText('Allowed');
    await expect(handoff).toContainText('Reason: Lost card');
    await kase.shot(s, '02-explain-drawer');
    await ns.point('handoff', handoff, { hold: 2000, pad: 4 });
    const timings = dialog.getByRole('region', { name: 'Timings' });
    await expect(timings).toContainText('Model first token');
    const callCost = dialog.getByTestId('explain-cost');
    await expect(callCost).toContainText('LLM cost $');
    await ns.point('timing', together(timings, callCost), { hold: 2500, pad: 4 });
    await clearPointer(s);
    await s.keyboard.press('Escape');
    await expect(dialog).toBeHidden();

    // Langfuse: the call's trace
    const lf = await kase.open('langfuse', { initScript: MASK_IDS });
    const l = lf.page;
    l.setDefaultTimeout(30000);
    // off camera, before this seat's marker: sign in with the password read from its file into a password field; nothing is printed
    await signInLangfuse(l, expect, { base: LANGFUSE, user: LF_USER, passwordFile: LF_PASSWORD_FILE });
    const traceUrl = `${LANGFUSE}${new URL(traceLink).pathname}`; // stays on /project/synapse/...: never the org or project picker (the sibling project tenant shares this Langfuse)
    const name = (n) => l.getByText(n, { exact: true });
    await expect(async () => { await l.goto(traceUrl); await expect(name('agent_session').first(), 'span agent_session on the trace').toBeVisible({ timeout: 10000 }); }).toPass({ timeout: 420000, intervals: [10000] });
    const search = l.getByPlaceholder('Search').first();
    await search.fill('transfer'); // the tree is a long virtual list: the search finds the hand-off
    await expect(name('transfer').first(), 'a transfer tool call on the trace').toBeVisible({ timeout: 30000 });
    await l.goto(traceUrl); // back to the unfiltered trace for the take
    await expect(name('agent_session').first()).toBeVisible({ timeout: 30000 });
    const metrics = l.getByRole('group', { name: 'Entity metrics' }).first(); // the trace header: duration, cost, tokens, session link, scores
    await expect(metrics.getByText(/^\$\d/).filter({ visible: true }).first(), 'the trace shows a cost').toBeVisible();
    await expect(metrics.getByText(/tokens$/).filter({ visible: true }).first(), 'the trace shows tokens').toBeVisible();
    const seconds = parseFloat(((await metrics.innerText()).match(/^(\d+(?:\.\d+)?)s\b/m) ?? [])[1]);
    expect(seconds, 'the trace shows a duration in seconds').toBeGreaterThan(0);
    expect(seconds, `the trace duration (${seconds} s) is minutes at most: the call ran well under that`).toBeLessThan(300);
    await mark(l);
    await l.bringToFront();
    const nl = narrator(kase, lines, { page: l, seat: 'langfuse', ...opts });
    await nl.marker();
    await nl.point('l-open', l.getByRole('main').or(l.locator('body')).first(), { hold: 1500 });
    await kase.shot(l, '03-trace');
    await nl.point('l-stats', metrics, { hold: 2500, pad: 6 });
    // agent_session is far down the virtual list: the search brings it on screen, then the box sits on that one row
    await nl.show('l-tree', search, async () => {
      await clearPointer(l); await search.pressSequentially('agent_session', { delay: 60 });
      await expect(name('agent_session').first()).toBeVisible({ timeout: 15000 });
      await pointAt(l, name('agent_session').first(), { pad: 4 });
    }, { actAt: 1500, hold: 2000, pad: 4 });
    await nl.show('l-transfer', search, async () => { await clearPointer(l); await search.fill(''); await search.pressSequentially('transfer', { delay: 80 }); await expect(name('transfer').first()).toBeVisible({ timeout: 15000 }); }, { actAt: 1500, hold: 2200, pad: 4 });
    await kase.shot(l, '04-transfer');
    await card(l, { title: 'One call, end to end', subtitle: 'Path, prompts, refusal, cost, timings and the trace of one chat.', tag: 'Demo data' }, { n: nl, say: 'close', keep: true });
    await pause(l, 800);
  } finally {
    writeCueLog(kase.dir, log);
  }
});
