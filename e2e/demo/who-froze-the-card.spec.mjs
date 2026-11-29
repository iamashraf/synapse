// Demo who-froze-the-card: attribution, backwards from an outcome to the actor and the evidence. Two seats in order: `console` (a supervisor:
// the call page of an ended call whose card was frozen, then the Audit log) and `langfuse` (that call's trace). Storyboard, gaps and what must
// exist first: demos/who-froze-the-card/README.md. No cards and no chapter markers: one continuous narrated take.
// It makes no call and freezes nothing (the bank has no unfreeze): it reuses the newest ended call that froze a card (DEMO_CALL_ID pins one).
// Run demo 01 (freeze-a-card-in-chat) or lost-card-by-voice first. Read only: it adds a login row and one `calls.watch` audit row per call opened.
// Refuses without DEMO_CONFIRM=1 and under DEMO_FIXTURES (the trace and the audit rows are live only).
// The Langfuse password is read from its file into a type=password field before that seat's marker; it is never printed, logged or shown.
import { readFileSync, existsSync } from 'node:fs';
import { test, expect, signIn, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { getJson, pickEnded } from './sv-lib.mjs';

const ID = 'who-froze-the-card';
const REPO = new URL('../..', import.meta.url).pathname;
const LANGFUSE = process.env.DEMO_LANGFUSE ?? 'https://127.0.0.1:3000'; // keep 127.0.0.1: the session cookie is bound to it
const LF_USER = process.env.DEMO_LANGFUSE_USER ?? 'admin@synapse.local'; // tutorial 09
const LF_PASSWORD_FILE = process.env.DEMO_LANGFUSE_PASSWORD_FILE ?? `${REPO}/.secrets/langfuse/admin_password`; // ADR 0110; not in a worktree
const AGENT = 'lost_card'; // the specialist that handles a freeze (flows/main_line)
// call and trace ids cut to dots plus their last 4 characters as they enter the DOM (the trace-one-call-and-cost mask; Langfuse shows the full call id as session_id)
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

const two = (n) => String(n).padStart(2, '0');
const localStamp = (d) => `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`; // Langfuse prints the browser's local time
const YES = /\byes\b/i;

// several locators as one spotlight target (their bounding box together)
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

test(`${ID} a frozen card, traced back to the agent and the record`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: the trace and the audit rows are live only; this demo has no fixture path.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this reads the live console and signs in to the shared Langfuse. Set DEMO_CONFIRM=1.');
  if (!existsSync(LF_PASSWORD_FILE)) throw new Error(`missing the Langfuse admin password file (set DEMO_LANGFUSE_PASSWORD_FILE): ${LF_PASSWORD_FILE}`);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 }; // >= 1.0 s between lines; captions in the top band
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };

  try {
    // off camera: pick the call with a second login (admin+supervisor), so the supervisor's own audit rows hold only the call that is shown
    const pre = await kase.open('pick');
    await signIn(pre.context, 'demo-admin-sup');
    const apiPre = (path) => getJson(pre.context, CONSOLE, path);
    const callId = await pickEnded(pre.context, CONSOLE, {
      what: 'an ended call that froze a card (flow main_line, a caller yes, a trace link, a refused hand-off)', max: 15,
      filter: (c) => c.agent !== null && c.flow === 'main_line',
      accept: async (c) => {
        const d = await apiPre(`/api/calls/${c.id}`);
        if (!d.trace_url || !d.transcript.some((t) => t.who === 'caller' && YES.test(t.text))) return false;
        const acts = (await apiPre(`/api/calls/${c.id}/actions`)).items;
        if (!acts.some((a) => a.action === 'freeze_card' && a.outcome === 'done')) return false;
        return (await apiPre(`/api/calls/${c.id}/refusals`)).items.some((r) => r.action === 'handoff' && r.outcome === 'refused');
      },
    });
    await pre.context.close();
    const call = await (async () => { const c = await kase.open('console', { initScript: MASK_IDS }); await signIn(c.context, 'supervisor'); return c; })();
    const s = call.page;
    s.setDefaultTimeout(30000);
    const api = (path) => getJson(call.context, CONSOLE, path);
    const detail = await api(`/api/calls/${callId}`);
    const refusal = (await api(`/api/calls/${callId}/refusals`)).items.find((r) => r.action === 'handoff' && r.outcome === 'refused');
    const me = (await api('/api/me')).user.name;
    const refusedAt = new Date(refusal.at);
    expect(detail.agent, 'the call page names the agent that handled it').toBe(AGENT);
    const traceLink = detail.trace_url;
    expect(traceLink, 'the call page has an Open trace link').toMatch(/\/project\/synapse\/traces\/[0-9a-f]{32}$/);

    await s.goto(`${CONSOLE}/wall/${callId}`); // the wall lists only calls that ended while it was open, so the call page is opened by address
    await expect(s.getByTestId('call-detail-ended'), 'the call page says the call ended').toBeVisible({ timeout: 30000 });
    const actions = s.getByRole('region', { name: 'Account actions' });
    const frozen = actions.locator('[data-testid="call-actions-row"][data-action="freeze_card"]');
    await expect(frozen, 'the card frozen row').toContainText('Done');
    await expect(actions.locator('[data-testid="call-actions-row"][data-action="request_freeze"]'), 'the read-back row').toContainText('Done');
    await expect(actions.locator('[data-testid="call-actions-row"][data-action="confirm_freeze"]'), 'the confirmation row').toContainText('Done');
    await mark(s);
    await s.bringToFront();

    const ns = narrator(kase, lines, { page: s, seat: 'console', ...opts });
    await ns.marker();
    expect(await s.evaluate(() => getComputedStyle(document.getElementById('demo-caption') ?? document.body).fontSize), 'captions are 22 px').toBe('22px');
    await ns.point('open', frozen, { hold: 1800, pad: 4 });
    await ns.point('acts', actions, { hold: 2200 });
    const yes = s.locator('[data-testid="call-detail-turn"][data-who="caller"]').filter({ hasText: YES }).first();
    await expect(yes, 'a caller turn with the yes').toBeVisible();
    await ns.point('approval', yes, { hold: 2000, pad: 4 });
    const path = s.getByRole('list', { name: 'Path taken' });
    for (const step of ['front', 'lost_card', 'freeze_confirm']) await expect(path, `the path has the ${step} step`).toContainText(step);
    await ns.point('path', path, { hold: 2200 });
    const facts = s.getByRole('region', { name: 'Details' });
    const handled = facts.locator('dt').filter({ hasText: /^Handled by$/ }).locator('xpath=following-sibling::dd[1]');
    await expect(handled, 'Handled by names the specialist').toContainText(AGENT); // UntrustedText adds a hidden prefix
    await expect(facts.getByRole('link', { name: 'Open trace' }), 'Open trace is shown').toBeVisible();
    await expect(facts, 'the flow and its version').toContainText(/main_line@v\d{3}/);
    await ns.point('facts', facts, { hold: 2500 });
    const refused = s.locator('[data-testid="call-refusals-row"][data-action="handoff"]').first();
    await expect(refused, 'the refused hand-off row').toContainText('Refused');
    await ns.point('refused', refused, { hold: 2000, pad: 4 });

    // the Audit log: the refusal, then our own view of this call
    const nav = s.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Audit log', exact: true });
    const filterBy = async (field, value) => { await s.getByLabel(field, { exact: true }).fill(value); };
    const apply = () => s.getByRole('button', { name: 'Apply filters' }).click();
    await ns.show('audit', nav, async () => {
      await clearPointer(s); await nav.click();
      await expect(s.getByRole('heading', { name: 'Audit log' })).toBeVisible();
      await filterBy('Action', 'handoff'); await apply();
    }, { actAt: 2500, hold: 1200, pad: 2 });
    const ref6 = callId.slice(-6);
    const refRow = s.getByRole('row').filter({ hasText: 'handoff' }).filter({ hasText: `call:~${ref6}` }).first();
    await expect(refRow, 'the audit row of the refused hand-off for this call').toBeVisible({ timeout: 30000 });
    await expect(refRow).toContainText('callstate');
    await expect(refRow).toContainText('refused');
    await ns.point('a-refused', refRow, { hold: 2500, pad: 4 });
    const actionField = s.getByLabel('Action', { exact: true });
    await ns.show('a-who', actionField, async () => {
      await clearPointer(s); await filterBy('Action', 'calls.watch'); await filterBy('Actor', me); await apply();
    }, { actAt: 2200, hold: 1500 });
    const viewRow = s.getByRole('row').filter({ hasText: 'calls.watch' }).first();
    await expect(viewRow, 'our own calls.watch row').toBeVisible({ timeout: 30000 });
    await expect(viewRow).toContainText(me);
    await kase.shot(s, '01-audit');
    await ns.point('a-view', viewRow, { hold: 2500, pad: 4 });

    // Langfuse: the call's trace
    const lf = await kase.open('langfuse', { initScript: MASK_IDS });
    const l = lf.page;
    l.setDefaultTimeout(30000);
    // off camera, before this seat's marker: sign in with the password read from its file into a password field; nothing is printed
    await l.goto(`${LANGFUSE}/auth/sign-in`);
    await l.getByLabel('Email').fill(LF_USER);
    const pw = l.locator('input[type=password]'); // getByLabel('Password') also matches the "Show password" button
    await expect(pw, 'the password field masks its value').toHaveAttribute('type', 'password');
    try {
      await pw.fill(readFileSync(LF_PASSWORD_FILE, 'utf8').trim());
      await l.getByRole('button', { name: /^Sign in$/ }).click();
      await expect.poll(() => new URL(l.url()).pathname.startsWith('/auth'), { message: 'signed in to Langfuse', timeout: 30000 }).toBe(false);
    } catch (e) {
      await pw.fill('').catch(() => {}); // a failure snapshot must not hold the value
      throw e;
    }
    const traceUrl = `${LANGFUSE}${new URL(traceLink).pathname}`; // stays on /project/synapse/...: never the org or project picker (the sibling project tenant shares this Langfuse)
    const spans = (name) => l.getByText(name, { exact: true });
    const search = l.getByPlaceholder('Search').first();
    const tab = (name) => l.getByRole('tab', { name, exact: true });
    const row = (key) => l.getByRole('row').filter({ has: l.getByRole('cell', { name: key, exact: true }) }).first();
    const stamp = l.getByText(/\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}/).first();
    const find = async (text) => { await search.fill(text); await expect(search).toHaveValue(text); await pause(l, 1200); };
    const metadata = async () => { await tab('Metadata').click(); await expect(tab('Metadata')).toHaveAttribute('data-state', 'active'); };
    await expect(async () => { await l.goto(traceUrl); await expect(spans('agent_session').first(), 'the trace has loaded').toBeVisible({ timeout: 10000 }); }).toPass({ timeout: 240000, intervals: [10000] });
    // off camera: the spans this seat shows must exist, and the right ones must be found (the take fails here, not on camera)
    await find('request_freeze');
    await expect(spans('request_freeze'), 'one request_freeze tool call').toHaveCount(1);
    await spans('request_freeze').click(); await metadata();
    await expect(row('agent'), 'the tool call names its agent').toContainText(AGENT);
    await expect(row('attributes.gen_ai.tool.description')).toContainText('does the freeze itself');
    await find('freeze_card');
    const freezeSpan = l.getByText(/POST \/calls\/\{call_id\}\/action\/freeze_card/).first();
    await freezeSpan.click(); await metadata();
    await expect(row('attributes.synapse.outcome')).toContainText('allowed');
    await find('llm_request');
    let llmAt = -1;
    for (let i = 0, n = await spans('llm_request').count(); i < n && llmAt < 0; i++) {
      await spans('llm_request').nth(i).click(); await metadata();
      if ((await row('agent').innerText()).includes(AGENT)) llmAt = i;
    }
    expect(llmAt, `an llm_request by ${AGENT}`).toBeGreaterThan(-1);
    await find('transfer');
    let trAt = -1;
    for (let i = 0, n = await spans('transfer').count(); i < n && trAt < 0; i++) {
      await spans('transfer').nth(i).click(); await metadata();
      const at = new Date((await stamp.innerText()).slice(0, 19).replace(' ', 'T'));
      if ((await row('agent').innerText()).includes('front_door') && Math.abs(at - refusedAt) <= 1000) trAt = i;
    }
    expect(trAt, 'a transfer by front_door within a second of the refused hand-off (clock: ' + localStamp(refusedAt) + ')').toBeGreaterThan(-1);
    await search.fill('');
    await l.goto(traceUrl); // back to the unselected trace for the take
    await expect(spans('agent_session').first()).toBeVisible({ timeout: 30000 });
    await mark(l);
    await l.bringToFront();

    const nl = narrator(kase, lines, { page: l, seat: 'langfuse', ...opts });
    await nl.marker();
    await nl.show('l-open', search, async () => {
      await clearPointer(l); await find('request_freeze'); await spans('request_freeze').click();
    }, { actAt: 3800, hold: 800, pad: 4 });
    const input = l.getByText(/card-\d+/).first();
    await expect(input, 'the tool input names the card by an internal slot').toBeVisible();
    await expect(l.getByText(/\b\d{4}[ -]?\d{4}[ -]?\d{4}\b/), 'no card number on the page').toHaveCount(0);
    await nl.point('l-input', input, { hold: 2000, pad: 6 });
    await nl.show('l-meta', tab('Metadata'), async () => { await clearPointer(l); await metadata(); }, { actAt: 1000, hold: 800, pad: 4 });
    await expect(row('agent')).toContainText(AGENT);
    await nl.point('l-agent', row('agent'), { hold: 2500, pad: 4 });
    await nl.point('l-desc', row('attributes.gen_ai.tool.description'), { hold: 3000, pad: 4 });
    await nl.show('l-freeze', search, async () => {
      await clearPointer(l); await find('freeze_card'); await freezeSpan.click(); await metadata();
    }, { actAt: 1800, hold: 800, pad: 4 });
    await expect(row('attributes.synapse.outcome')).toContainText('allowed');
    await nl.point('l-outcome', together(row('resourceAttributes.service.name'), row('attributes.synapse.outcome')), { hold: 3000, pad: 4 });
    await nl.show('l-model', search, async () => {
      await clearPointer(l); await find('llm_request'); await spans('llm_request').nth(llmAt).click(); await metadata();
    }, { actAt: 1800, hold: 800, pad: 4 });
    await expect(row('model')).toContainText(/claude/);
    await nl.point('l-model2', row('model'), { hold: 2500, pad: 4 });
    await nl.show('l-front', search, async () => {
      await clearPointer(l); await find('transfer'); await spans('transfer').nth(trAt).click(); await metadata();
    }, { actAt: 1400, hold: 800, pad: 4 });
    await expect(row('agent')).toContainText('front_door');
    await kase.shot(l, '02-transfer');
    await nl.point('l-front2', together(stamp, row('agent')), { hold: 3000, pad: 4 });
    await nl.show('close', search, async () => { await clearPointer(l); await search.fill(''); }, { actAt: 600, hold: 1500, pad: 4 });
    await pause(l, 800);
  } finally {
    writeCueLog(kase.dir, log);
  }
});
