// Demo foundations (1 of 3: Foundations, The Flow, The Call): an admin builds a tool on an MCP server, a guardrail, a policy, a knowledge document and
// a specialist agent as versioned objects, releases each through test, gate, test and live, and reads the record (versions, gate trials, audit log).
// Live only; refuses without DEMO_CONFIRM=1. DEMO_SUFFIX (letters, e.g. _a) gives fresh ids: a studio id is never free again.
// DEMO_PRESEED=1: no video story; build the two extra tools and two extra agents (same steps, no narration) so chapter 7 can show them in the lists.
// DEMO_ONLY=tool,guard,policy,know,agent,rest,audit: record only those parts (rehearsal; agent needs the tool and guardrail live under the same suffix).
// Waits (agent gate, release clicks) are cut out: each part after one is its own seat with its own sync marker in admin.webm; scripts/demo_split_seats.mjs
// splits it at those markers before the mux (see demos/foundations/GUIDE.md). Each narrated click starts at its line's actAt (narration.json).
import { existsSync, readFileSync } from 'node:fs';
import { test, expect as baseExpect, signIn, pickOptionByLabel, CONSOLE } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { demoTag, clearPointer } from './ui.mjs';
import { card } from './cards.mjs';
import { together } from './cx-voice.mjs';
import { begin } from './sv-lib.mjs';
import { parseRoster } from './roles.mjs';

const ID = 'foundations';
const USER = 'demo-admin-sup';
const SFX = process.env.DEMO_SUFFIX ?? ''; // letters and underscores only: tool ids take no digits
const DASH = SFX.replace(/_/g, '-');
const TITLE_SFX = SFX ? ` ${SFX.slice(1).toUpperCase()}` : '';
// the extra tools and agents (chapter 7) are built once, off camera, under DEMO_EXTRA_SFX (default none): they do not change per take
const XSFX = process.env.DEMO_EXTRA_SFX ?? '';
const XTITLE = XSFX ? ` ${XSFX.slice(1).toUpperCase()}` : '';
const PRESEED = process.env.DEMO_PRESEED === '1';
const ONLY = (process.env.DEMO_ONLY ?? '').split(',').filter(Boolean);
const want = (p) => ONLY.length === 0 || ONLY.includes(p);
const GUARD = `fnd_guard${SFX}`, POLICY = `fnd_limit${SFX}`, DOC = `fnd-rates-note${DASH}.md`;
const POLICY_AGENT = 'opening_times_helper'; // a live specialist with no balance tool: the policy it scopes to changes nothing it does
const TYPE_MS = 45;
const expect = baseExpect.configure({ timeout: 30000 });

const MAIN_TOOL = { id: `fnd_rate${SFX}`, title: `Exchange rate lookup${TITLE_SFX}`, mcp: 'rate', tier: 'Not verified', param: { name: 'currency', pattern: '[A-Z]{3}' }, results: ['currency', 'rate'] };
const MAIN_AGENT = {
  id: `fnd_rate_helper${SFX}`, title: `Exchange rate helper${TITLE_SFX}`, tool: MAIN_TOOL, tier: 'Not verified',
  resp: 'Answers questions about exchange rates.', role: 'You help callers with exchange rates. Use your tool for every rate and never guess.', style: 'Short, plain sentences.',
  scenario: { id: 'says_rate', says: 'What is the euro rate?', expect: 'Gives the euro rate: about 1.08 US dollars.', wrongExpect: 'Gives the euro rate: about 2.50 US dollars.', result: { currency: 'EUR', rate: '1.08' } },
};
const EXTRA_TOOLS = [
  { id: `fnd_hours${XSFX}`, title: `Branch hours lookup${XTITLE}`, mcp: 'branch_hours', tier: 'Not verified', param: { name: 'branch', choices: 'central\nairport\nharbour' }, results: ['branch', 'hours'] },
  { id: `fnd_loan${XSFX}`, title: `Loan status lookup${XTITLE}`, mcp: 'loan_status', tier: 'Verified', param: { name: 'account_ref', choices: null }, results: ['account_ref', 'status'] },
];
const EXTRA_AGENTS = [
  { id: `fnd_hours_helper${XSFX}`, title: `Branch hours helper${XTITLE}`, tool: EXTRA_TOOLS[0], tier: 'Not verified', resp: 'Answers questions about branch opening hours.',
    role: 'You help callers with branch opening hours. Use your tool for every fact and never guess.', style: 'Short, plain sentences.',
    scenario: { id: 'says_hours', says: 'When does the airport branch open?', expect: 'Gives the airport branch hours: daily 06:00 to 22:00.', result: { branch: 'airport', hours: 'Daily 06:00-22:00' } } },
  { id: `fnd_loan_helper${XSFX}`, title: `Loan status helper${XTITLE}`, tool: EXTRA_TOOLS[1], tier: 'Verified', resp: 'Answers questions about a loan balance and due date.',
    role: 'You help callers with their loan status. Use your tool for every fact and never guess.', style: 'Short, plain sentences.',
    scenario: { id: 'says_loan', says: 'Is the loan on account_a still active?', expect: 'Says the loan is active.', result: { account_ref: 'account_a', status: 'active' } } },
];
const NOTE = `# Exchange rate notes\n\nRates are shown in US dollars per unit of currency. They are indicative and change daily.\n\nA rate quoted on a call is the rate the rate tool returned at that moment.\n`;

test(`${ID} build tools, rules, knowledge and an agent as versioned objects, release them, read the record`, async ({ kase }) => {
  test.setTimeout(40 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this publishes studio objects to live and spends model calls. Set DEMO_CONFIRM=1.');
  const password = parseRoster(readFileSync(process.env.DEMO_ROSTER ?? new URL('../../secrets/demo-roster.md', import.meta.url).pathname, 'utf8'))[USER];
  const lines = PRESEED ? [] : loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, tailMs: 1000, gap: 800 };

  const { context, page } = await kase.open('admin');
  page.setDefaultTimeout(30000);
  await signIn(context, USER);
  const wrote = begin(kase.dir);

  const btn = (name, root = page) => root.getByRole('button', { name, exact: true });
  const box = (name, root = page) => root.getByRole('textbox', { name, exact: true });
  const combo = (name, root = page) => root.getByRole('combobox', { name, exact: true });
  const mark = () => demoTag(page);
  const go = async (path) => { await page.goto(`${CONSOLE}${path}`); await expect(page.getByRole('main').getByRole('heading').first()).toBeVisible(); await mark(); };
  let n;
  const seat = async (name) => { if (PRESEED) return; n = narrator(kase, lines, { page, seat: name, ...opts }); await n.marker(); };
  const ensureSeat = (name) => (PRESEED || n ? 0 : seat(name));
  const chapter = (title) => { if (!PRESEED && n) n.chapter(title); };
  const item = (r, label) => { const dt = r.locator('dt').filter({ hasText: new RegExp(`^${label}$`) }); return together(dt, dt.locator('xpath=following-sibling::dd[1]')); };
  const say = async (id, hold = 800) => { if (PRESEED) return; await n.say(id); await page.waitForTimeout(hold); };
  const point = (id, target, o = {}) => (PRESEED ? 0 : n.point(id, target, { hold: 1500, ...o }));
  const act = (id, target, action = () => target.click(), o = {}) => (PRESEED ? action() : n.show(id, target, async () => { await clearPointer(page); await action(); }, { hold: 1000, pad: 6, ...o })); // pad 6: a form field's label and hint sit just outside the field, so the default 16 cut across them

  // ---- the version row of the open object
  const row = (v = 1) => page.getByTestId(`wf-version-v00${v}`);
  const menuClick = async (label, v = 1) => {
    await btn(label, row(v)).or(btn(`More actions for v${v}`, row(v))).first().waitFor();
    await page.waitForTimeout(500); // the row's buttons render together; give them a moment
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
  // waits for the gate result; the page is reloaded now and then because the result lands in the background. { fail: true } waits for a failure.
  const gateDone = async (v = 1, { fail = false } = {}) => {
    const pass = row(v).getByText('Gate passed'), bad = row(v).getByText('Gate failed');
    await expect.poll(async () => {
      for (const p of [pass, bad]) if (await p.isVisible()) { if (p === pass !== !fail) throw new Error(fail ? 'the gate passed' : 'the gate failed'); return true; }
      await page.waitForTimeout(4000);
      await page.reload(); await row(v).waitFor(); await mark();
      return false;
    }, { message: fail ? 'the gate failed' : 'the gate passed', timeout: 300000, intervals: [2000] }).toBe(true);
  };
  const toTest = async (v = 1) => { await menuClick('Promote to test', v); await expect(row(v).getByText(`Test v${v}`)).toBeVisible(); };
  const toLive = async (v = 1, pause = 0) => {
    await menuClick('Promote to live', v);
    const d = page.getByRole('dialog', { name: 'Confirm it is you' });
    await expect(d.or(row(v).getByText(`Live v${v}`)).first()).toBeVisible();
    if (await d.isVisible()) { await page.waitForTimeout(pause); await stepUp(); }
    await expect(row(v).getByText(`Live v${v}`)).toBeVisible();
  };
  const testDraft = async () => { await btn('Test draft').click(); await expect(page.getByText('Last test: no problems.')).toBeVisible(); };
  const publish = async () => {
    await btn('Publish').click();
    const d = page.getByRole('dialog');
    if (await d.isVisible().catch(() => false)) await d.getByRole('button', { name: 'Publish', exact: true }).click();
    await expect(row(1)).toBeVisible({ timeout: 60000 });
  };
  const saveDraft = async () => { await btn('Save draft').click(); await expect(btn('Save draft')).toBeDisabled(); };
  // off camera, before a seat cut: test, publish, gate, test, live for v1 of the open object. An agent needs its impact seen first.
  const impactIfAsked = async (v) => { const i = btn('Show the flows that use this specialist'); if (await i.isVisible().catch(() => false)) await i.click(); };
  const releaseOffCamera = async (v = 1) => {
    await testDraft(); await publish();
    await menuClick('Run gate', v); await gateDone(v);
    await toTest(v); await impactIfAsked(v); await toLive(v);
  };
  const openDefinition = async () => {
    const edit = btn('Edit definition');
    await box('Title').or(edit).first().waitFor();
    if (await edit.isVisible()) await edit.click();
    await box('Title').waitFor();
  };
  const newObject = async (kind, id) => {
    await btn('New studio object').click();
    await page.getByRole('menuitem', { name: kind, exact: true }).click();
    await box('Id').pressSequentially(id, { delay: TYPE_MS });
    await page.waitForTimeout(400);
    await btn('Create draft').click();
    await openDefinition();
  };

  // ---- tool
  const identity = combo('Identity level required');
  const mcp = page.getByRole('group', { name: 'MCP tool', exact: true });
  const buildTool = async (t, ids = {}) => {
    await go('/workflows?kind=tool');
    await act(ids.new, btn('New studio object'), () => newObject('Tool', t.id));
    wrote(`tool ${t.id}`);
    await mark();
    await act(ids.title, box('Title'), () => box('Title').fill(t.title));
    await act(ids.tier, identity, () => pickOptionByLabel(page, identity, t.tier));
    await act(ids.kind, combo('Kind of tool'), () => pickOptionByLabel(page, combo('Kind of tool'), 'MCP tool'));
    await act(ids.server, combo('MCP server', mcp), async () => {
      await pickOptionByLabel(page, combo('MCP server', mcp), 'sample');
      await pickOptionByLabel(page, combo('Tool on that server', mcp), t.mcp);
    }, { hold: 1500 });
    const writes = mcp.getByRole('checkbox', { name: 'It can change data' });
    await act(ids.write, writes, () => writes.uncheck());
    await act(ids.params, btn('Add input', mcp), async () => {
      await btn('Add input', mcp).click();
      const p1 = page.getByRole('group', { name: 'Input 1' });
      await box('Name', p1).fill(t.param.name);
      if (t.param.pattern) await box('Allowed pattern', p1).fill(t.param.pattern);
      if (t.param.choices) {
        await pickOptionByLabel(page, combo('Type', p1), 'One of a list');
        await box('Allowed values', p1).fill(t.param.choices);
      }
      await p1.scrollIntoViewIfNeeded();
    }, { hold: 2000 });
    await act(ids.results, btn('Add result field', mcp), async () => {
      for (const [i, name] of t.results.entries()) {
        await btn('Add result field', mcp).click();
        await box('Name', page.getByRole('group', { name: `Result field ${i + 1}` })).fill(name);
      }
      await page.getByRole('group', { name: `Result field ${t.results.length}` }).scrollIntoViewIfNeeded();
    }, { hold: 2000 });
    await act(ids.save, btn('Save draft'), saveDraft);
    await act(ids.test, btn('Test draft'), testDraft, { hold: 1500 });
    await act(ids.publish, btn('Publish'), publish);
    await row().scrollIntoViewIfNeeded();
    await act(ids.gate, step('Run gate'), async () => { await menuClick('Run gate'); await gateDone(); }, { hold: 500 });
    await point(ids.gateOk, row().getByText('Gate passed'), { hold: 2000 });
    await act(ids.toTest, step('Promote to test'), () => toTest());
    await act(ids.toLive, step('Promote to live'), () => toLive(1, 600), { hold: 500 });
    await point(ids.live, row().getByText('Live v1'), { hold: 2000 });
  };
  const toolIds = { new: 'tool-new', title: 'tool-title', tier: 'tool-tier', kind: 'tool-kind', server: 'tool-server', write: 'tool-write', params: 'tool-params', results: 'tool-results', save: 'tool-save', test: 'tool-test', publish: 'tool-publish', gate: 'tool-gate', gateOk: 'tool-gate-ok', toTest: 'tool-to-test', toLive: 'tool-to-live', live: 'tool-live' };

  // ---- agent
  const buildAgent = async (a, { story = false } = {}) => {
    await go('/agents');
    await act(story && 'agent-new', btn('New agent'), async () => {
      await btn('New agent').click();
      await box('Id').pressSequentially(a.id, { delay: TYPE_MS });
      await page.waitForTimeout(400);
      await btn('Create draft').click();
      await openDefinition();
    });
    wrote(`agent ${a.id}`);
    await mark();
    await act(story && 'agent-resp', box('Responsibility'), async () => { await box('Title').fill(a.title); await box('Responsibility').fill(a.resp); });
    await act(story && 'agent-role', box('What it does'), () => box('What it does').fill(a.role), { hold: 1500 });
    await act(story && 'agent-style', box('How it speaks'), () => box('How it speaks').fill(a.style), { hold: 1500 });
    const tick = page.getByRole('checkbox', { name: `${a.tool.title} ${a.tier === 'Verified' ? 'Verified' : 'Not verified'}`, exact: true });
    await act(story && 'agent-tool', tick, () => tick.check());
    if (story) {
      const guard = combo('Guardrail');
      await act('agent-guard', guard, () => pickOptionByLabel(page, guard, GUARD));
    }
    await act(story && 'agent-tier', identity, () => pickOptionByLabel(page, identity, a.tier));
    if (story) await point('agent-def', box('Responsibility'), { hold: 2000 });
    const scenario = async (expect = a.scenario.expect) => {
      await btn('Add test scenario').click();
      const s = page.getByRole('group', { name: 'Test scenario 1' });
      await box('Scenario id', s).fill(a.scenario.id);
      await box('What the caller says', s).fill(a.scenario.says);
      await box('What should happen', s).fill(expect);
      return s;
    };
    const results = async (s) => {
      await box('Tool results', s).fill(JSON.stringify({ [a.tool.id]: JSON.stringify(a.scenario.result) }));
      await box('Tool results', s).scrollIntoViewIfNeeded();
    };
    if (!story) {
      await scenario().then(results);
      await saveDraft();
      await releaseOffCamera();
      return;
    }
    // v1 carries a scenario whose expected behaviour is wrong on purpose: the gate must fail
    const s = page.getByRole('group', { name: 'Test scenario 1' });
    await act('agent-scenario', btn('Add test scenario'), async () => {
      await btn('Add test scenario').click();
      await box('Scenario id', s).fill(a.scenario.id);
      await box('What the caller says', s).fill(a.scenario.says);
    }, { hold: 1500 });
    await act('agent-wrong', box('What should happen', s), async () => { await box('What should happen', s).fill(a.scenario.wrongExpect); await box('What should happen', s).scrollIntoViewIfNeeded(); }, { hold: 2000 });
    await act('agent-result', box('Tool results', page.getByRole('group', { name: 'Test scenario 1' })), () => results(s), { hold: 2500 });
    await saveDraft();
    await testDraft();
    await seat('agent-v1');
    await act('agent-pub1', btn('Publish'), publish);
    await row().scrollIntoViewIfNeeded();
    await act('agent-gate1', step('Run gate'), async () => { await menuClick('Run gate'); await gateDone(1, { fail: true }); }, { hold: 500 });
    await point('gate-fail', row().getByText('Gate failed'), { hold: 2000 });
    const evals1 = page.getByRole('list', { name: 'Model evals' });
    await evals1.scrollIntoViewIfNeeded();
    const showTrials = btn(`Show the trials of ${a.scenario.id}`);
    await act('fail-open', showTrials, () => showTrials.click(), { hold: 1000 });
    const trial1 = page.getByRole('region', { name: 'Trial 1' });
    await trial1.scrollIntoViewIfNeeded();
    await point('eval-what', evals1, { hold: 1500 });
    await point('fail-read', together(item(trial1, 'Agent replied'), item(trial1, 'Judge')), { hold: 7000 });
    await point('gate-fail-why', row().getByText('Gate failed'), { hold: 2500 });
    // the fix: the expected behaviour
    await page.getByRole('region', { name: 'Definition' }).scrollIntoViewIfNeeded();
    await openDefinition();
    await act('agent-fix', box('What should happen'), () => box('What should happen').fill(a.scenario.expect), { hold: 2000 });
    // off camera: save, test, publish v2
    await saveDraft();
    await testDraft();
    await btn('Publish').click();
    const d = page.getByRole('dialog');
    if (await d.isVisible().catch(() => false)) await d.getByRole('button', { name: 'Publish', exact: true }).click();
    await expect(row(2)).toBeVisible({ timeout: 60000 });
    await row(2).scrollIntoViewIfNeeded();
    await seat('agent-v2');
    await act('agent-gate', step('Run gate', 2), () => menuClick('Run gate', 2), { hold: 500 });
    // the model eval takes about a minute: cut
    await gateDone(2);
    await page.reload(); await row(2).waitFor(); await mark();
    const evals = page.getByRole('list', { name: 'Model evals' });
    await evals.scrollIntoViewIfNeeded();
    await seat('agent-evals');
    await point('gate-ok2', row(2).getByText('Gate passed'), { hold: 2000 });
    await act('eval-open', showTrials, () => showTrials.click(), { hold: 1500 });
    const trial = page.getByRole('region', { name: 'Trial 1' });
    await trial.scrollIntoViewIfNeeded();
    await point('eval-caller', item(trial, 'Caller said'), { hold: 1500 });
    await point('eval-tool', item(trial, 'Tool results given'), { hold: 1500 });
    await point('eval-reply', item(trial, 'Agent replied'), { hold: 1500 });
    await point('eval-judge', item(trial, 'Judge'), { hold: 3000 });
    await point('eval-models', trial.getByText(/Agent model/), { hold: 4000 });
    await row(2).scrollIntoViewIfNeeded();
    await act('agent-to-test', step('Promote to test', 2), async () => { await impactIfAsked(2); await toTest(2); });
    await act('agent-to-live', step('Promote to live', 2), () => toLive(2, 600), { hold: 500 });
    await point('agent-live', row(2).getByText('Live v2'), { hold: 2000 });
  };

  try {
    if (PRESEED) {
      // a rerun after a failure picks up what exists: an object with no live version is released from where it stopped
      const known = new Set((await (await context.request.get(`${CONSOLE}/api/studio/blocks?limit=100`)).json()).items.map((o) => `${o.kind}/${o.name}`));
      const resume = async (kind, id) => {
        await go(`/workflows/${kind}/${id}`);
        await row().waitFor();
        if (await row().getByText('Live v1').isVisible()) return;
        if (!(await row().getByText('Gate passed').isVisible())) { await menuClick('Run gate'); await gateDone(); }
        await toTest(); await impactIfAsked(1); await toLive();
      };
      for (const t of EXTRA_TOOLS) { if (known.has(`tool/${t.id}`)) await resume('tool', t.id); else await buildTool(t); }
      for (const a of EXTRA_AGENTS) { if (known.has(`agent/${a.id}`)) await resume('agent', a.id); else await buildAgent(a); }
      console.log(`preseed ${EXTRA_TOOLS.map((t) => t.id)} ${EXTRA_AGENTS.map((a) => a.id)}`);
      return;
    }
    if (want('tool')) expect(await getOwn(context, `/api/studio/blocks/tool/${MAIN_TOOL.id}/draft`), 'main tool id is free').toBe(404);

    // ---- 1 opening and map
    if (want('tool')) {
      await go('/workflows');
      await page.waitForTimeout(1500); // the screencast must be running before the black sync marker, or the marker is not in the video
      await seat('open');
      chapter('Opening and map');
      // the picture first: a concept card holds over the first lines, then a calm tour (a line per screen, no spotlight)
      await card(page, {
        title: 'A multi-agent system', subtitle: 'Built on LangGraph. Every part is a versioned object, built and released in this console.',
        diagram: [{ label: 'Caller' }, { label: 'Line' }, { label: 'Flow' }, { label: 'Agents', beside: ['Guardrails', 'Policy', 'Knowledge'] }, { label: 'Tools' }],
      }, { n, say: ['open-intro', 'open-flow', 'open-agents', 'open-parts', 'map-plan'] });
      await page.waitForTimeout(800);
      await say('map-workflows');
      await go('/knowledge/documents');
      await say('map-docs');
      await go('/agents');
      await say('map-agents');
      await go('/lines');
      await say('map-lines');

      // ---- 2 MCP server and tool
      chapter('An MCP server and a tool');
      await go('/tools');
      const servers = page.getByRole('table', { name: 'MCP servers list' });
      await servers.waitFor();
      await point('mcp-panel', servers);
      const sample = servers.getByRole('row').filter({ hasText: 'sample' });
      await point('mcp-sample', sample, { pad: 4 });
      await point('mcp-owner', page.getByText(/operator registers each server/), { pad: 12 });
      await buildTool(MAIN_TOOL, toolIds);
    }

    // ---- 4 guardrail and policy
    if (want('guard')) {
      chapter('Guardrail and policy');
      await go('/workflows');
      await ensureSeat('guard');
      await act('guard-new', btn('New studio object'), async () => { await newObject('Guardrail', GUARD); await box('Title').fill(`Strict replies${TITLE_SFX}`); });
      wrote(`guardrail ${GUARD}`);
      await mark();
      const screen = combo('Screening level');
      await act('guard-screen', screen, () => pickOptionByLabel(page, screen, 'Strict'));
      const check = combo('Check before');
      await act('guard-gate', check, () => pickOptionByLabel(page, check, 'Every reply'));
      const topic = page.getByRole('checkbox', { name: 'legal_advice', exact: true });
      await act('guard-topics', topic, () => topic.check());
      const refusal = combo('Refusal wording');
      await act('guard-refusal', refusal, () => pickOptionByLabel(page, refusal, 'out_of_scope'));
      const len = page.getByRole('spinbutton', { name: 'Longest reply, in sentences' });
      await act('guard-length', len, () => len.fill('2'));
      const person = page.getByRole('checkbox', { name: 'caller_asks_for_person', exact: true });
      await act('guard-person', person, () => person.check());
      await point('guard-release', btn('Save draft'), { hold: 800 });
      await saveDraft(); await releaseOffCamera();
      await row().scrollIntoViewIfNeeded();
      await seat('guard-live');
      await point('guard-live', row(), { hold: 2000 });

      await go('/workflows');
      await act('policy-new', btn('New studio object'), async () => { await newObject('Policy', POLICY); await box('Title').fill(`Use limit${TITLE_SFX}`); });
      wrote(`policy ${POLICY}`);
      await mark();
      const scope = page.getByRole('checkbox', { name: POLICY_AGENT, exact: true });
      await act('policy-scope', scope, () => scope.check());
      await act('policy-cond', btn('Add condition'), async () => {
        await btn('Add condition').click();
        const c1 = page.getByRole('group', { name: 'Condition 1' });
        await pickOptionByLabel(page, combo('Kind of condition', c1), 'Most uses per call');
        await pickOptionByLabel(page, combo('Action', c1), 'bank.get_balance');
        await page.getByRole('spinbutton', { name: 'Number', exact: true }).fill('3');
        await c1.scrollIntoViewIfNeeded();
      }, { hold: 2500 });
      await point('policy-release', btn('Save draft'), { hold: 800 });
      await saveDraft(); await releaseOffCamera();
      await row().scrollIntoViewIfNeeded();
      await seat('policy-live');
      await point('policy-live', row(), { hold: 2000 });
    }

    // ---- 5 knowledge
    if (want('know')) {
      chapter('Knowledge');
      await go('/knowledge/documents');
      await ensureSeat('know');
      const upload = page.getByRole('region', { name: 'Upload a document' });
      await upload.scrollIntoViewIfNeeded();
      await act('know-new', upload, async () => {
        await page.getByLabel('File', { exact: true }).setInputFiles({ name: DOC, mimeType: 'text/markdown', buffer: Buffer.from(NOTE) });
        await btn('Everyone', upload).click();
        await page.getByRole('checkbox', { name: 'Payments', exact: true }).check();
      }, { hold: 1500 });
      await act('know-draft', btn('Upload as draft', upload), async () => { await btn('Upload as draft', upload).click(); await expect(page.getByText('Uploaded as a draft.')).toBeVisible(); wrote(`document ${DOC}`); }, { hold: 1500 });
      const docRow = page.getByRole('row').filter({ hasText: DOC.replace(/\.md$/, '') });
      await act('know-open', docRow, async () => { await docRow.click(); await expect(btn('Approve')).toBeVisible(); });
      await act('know-approve', btn('Approve'), async () => {
        await btn('Approve').click();
        const d = page.getByRole('dialog');
        await d.getByRole('textbox', { name: /to confirm/ }).fill(DOC.replace(/\.md$/, ''));
        await d.getByRole('button', { name: 'Approve', exact: true }).click();
        await expect(page.getByText('Approved. The knowledge agent can now find it.')).toBeVisible();
      }, { hold: 1500 });
      const hash = page.locator('dt').filter({ hasText: /^Hash \(start\)$/ });
      await point('know-facts', together(hash, hash.locator('xpath=following-sibling::dd[1]')), { hold: 4000 });
    }

    // ---- 6 specialist agent
    if (want('agent')) {
      chapter('A specialist agent');
      await go('/agents');
      await ensureSeat('agent');
      await buildAgent(MAIN_AGENT, { story: true });
    }

    // ---- 7 the rest, from the record
    if (want('rest')) {
      chapter('The rest, from the record');
      await go('/workflows?kind=tool');
      await ensureSeat('rest');
      const rowOf = (id) => page.getByRole('row').filter({ has: page.getByRole('link', { name: `Open ${id}`, exact: true }) });
      const names = EXTRA_TOOLS.map((t) => t.id);
      for (const id of [...names, MAIN_TOOL.id]) await expect(rowOf(id)).toBeVisible();
      await point('rest-tools', together(rowOf(names[0]), rowOf(MAIN_TOOL.id)), { hold: 2000 });
      await go(`/workflows/tool/${names[0]}`);
      await point('rest-record', page.getByRole('region', { name: 'History' }), { hold: 2500 });
      await go('/workflows?kind=agent');
      await point('rest-agents', together(rowOf(EXTRA_AGENTS[0].id), rowOf(MAIN_AGENT.id)), { hold: 2000 });
    }

    // ---- 8 who changed what
    if (want('audit')) {
      chapter('Who changed what');
      await go('/audit');
      await seat('audit');
      const filter = async (action) => {
        await box('Action').fill(action);
        await btn('Apply filters').click();
        await expect(page.getByRole('table', { name: 'Audit log' }).getByRole('row').nth(1)).toContainText(action);
      };
      const rows = page.getByRole('table', { name: 'Audit log' }).getByRole('row');
      await act('audit-open', box('Action'), () => filter('studio.gate'), { hold: 500 });
      await point('audit-gate', together(rows.nth(1), rows.nth(3)), { hold: 2000 });
      await act('audit-live', box('Action'), () => filter('studio.promote_live'), { hold: 500 });
      await point('audit-live-rows', together(rows.nth(1), rows.nth(3)), { hold: 2000 });
      await say('close', 2500);
    }
    console.log(`objects ${MAIN_TOOL.id} ${GUARD} ${POLICY} ${DOC} ${MAIN_AGENT.id}`);
  } catch (e) {
    await page.screenshot({ path: `${kase.dir}/failed-admin.png` }).catch(() => {});
    throw e;
  } finally {
    writeCueLog(kase.dir, log);
  }
});

async function getOwn(context, path) { return (await context.request.get(`${CONSOLE}${path}`)).status(); }
