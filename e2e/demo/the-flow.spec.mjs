// Demo the-flow (2 of 3: Foundations, The Flow, The Call): an admin describes a flow in the Builder chat (two agents, a way to a person, an end),
// reads it as a map, adds one connection by hand, releases it (submit, gate, test, live) and puts it on a phone line. The call itself is the next demo.
// Live only; refuses without DEMO_CONFIRM=1. DEMO_SUFFIX (letters, e.g. _ta) gives fresh ids: a studio id is never free again.
// DEMO_PREP=1: no video story; builds the two live specialists the story names (exchange_rate_helper, branch_hours_helper), same steps, no narration.
// DEMO_ONLY=build,release,line: record only those parts (rehearsal). release and line need DEMO_FLOW (an existing flow id; release needs it submitted-free:
// a flow with a saved draft, line needs it live).
// Waits (chat reply, gate) are cut out: each part after one is its own seat with its own sync marker in admin.webm; scripts/demo_split_seats.mjs
// splits it at those markers before the mux (see demos/the-flow/GUIDE.md). Each narrated click starts at its line's actAt (narration.json).
import { readFileSync } from 'node:fs';
import { test, expect as baseExpect, signIn, pickOptionByLabel, chatCloser, CONSOLE } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { demoTag, clearPointer } from './ui.mjs';
import { card } from './cards.mjs';
import { together } from './cx-voice.mjs';
import { begin, getJson } from './sv-lib.mjs';
import { parseRoster } from './roles.mjs';

const ID = 'the-flow';
const USER = 'demo-admin-sup';
const SFX = process.env.DEMO_SUFFIX ?? ''; // letters and underscores only: studio ids take no digits
const TITLE_SFX = SFX ? ` ${SFX.slice(1).toUpperCase()}` : '';
const PREP = process.env.DEMO_PREP === '1';
const ONLY = (process.env.DEMO_ONLY ?? '').split(',').filter(Boolean);
const want = (p) => ONLY.length === 0 || ONLY.includes(p);
const FLOW = process.env.DEMO_FLOW ?? `flw_rates_hours${SFX}`;
const LINE = `rates_hours_line${SFX}`, LINE_NAME = `Rates and hours desk${TITLE_SFX}`;
const NUMBER = process.env.DEMO_NUMBER ?? '+15550100193';
const TYPE_MS = 45;
const expect = baseExpect.configure({ timeout: 30000 });

// the two live specialists the story names: ids that read as the narration says them (the canvas shows an id, spaced out)
const RATE_TOOL = { id: 'fnd_rate_m', title: 'Exchange rate lookup M', tier: 'Not verified' };
const RATES = {
  id: 'exchange_rate_helper', title: 'Exchange rate helper', tool: RATE_TOOL, resp: 'Answers questions about exchange rates.',
  role: 'You help callers with exchange rates. Use your tool for every rate and never guess.', style: 'Short, plain sentences.', guard: 'fnd_guard_m',
  scenario: { id: 'says_rate', says: 'What is the euro rate?', expect: 'Gives the euro rate: about 1.08 US dollars.', result: { currency: 'EUR', rate: '1.08' } },
};
const HOURS = 'branch_hours_helper'; // an older, never-live draft of this id: its definition is repaired through the API (see the prep note in GUIDE.md), then released as v2

const PROMPT = `Create a new flow with the id ${FLOW}. It starts at an agent step called rates that uses the live specialist ${RATES.id} with the tool fnd_rate_m. `
  + `If the caller needs opening hours, rates hands off to an agent step called hours that uses the live specialist ${HOURS} with the tool fnd_hours, and hours can hand back to rates. `
  + `A hand off event is named handoff_ plus the agent id, for example handoff_${HOURS}. `
  + 'If the caller asks for a person, rates hands off to a person step that escalates to the general queue. The hours step has no way to a person. '
  + 'When either agent times out or reaches max turns, go to a step called done that ends the call.';

test(`${ID} describe a flow, read its map, add a connection, release it and put it on a line`, async ({ kase }) => {
  test.setTimeout(40 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this publishes studio objects to live, binds a number and spends model calls. Set DEMO_CONFIRM=1.');
  const password = parseRoster(readFileSync(process.env.DEMO_ROSTER ?? new URL('../../secrets/demo-roster.md', import.meta.url).pathname, 'utf8'))[USER];
  const lines = PREP ? [] : loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, tailMs: 1000, gap: 800 };

  const { context, page } = await kase.open('admin');
  page.setDefaultTimeout(30000);
  const chats = chatCloser(context);
  await signIn(context, USER);
  const wrote = begin(kase.dir);

  const btn = (name, root = page) => root.getByRole('button', { name, exact: true });
  const box = (name, root = page) => root.getByRole('textbox', { name, exact: true });
  const combo = (name, root = page) => root.getByRole('combobox', { name, exact: true });
  const mark = () => demoTag(page);
  const go = async (path) => { await page.goto(`${CONSOLE}${path}`); await expect(page.getByRole('main').getByRole('heading').first()).toBeVisible(); await mark(); };
  let n;
  const seat = async (name) => { if (PREP) return; n = narrator(kase, lines, { page, seat: name, ...opts }); await n.marker(); };
  const ensureSeat = (name) => (PREP || n ? 0 : seat(name));
  const chapter = (title) => { if (!PREP && n) n.chapter(title); };
  const say = async (id, hold = 800) => { if (PREP) return; await n.say(id); await page.waitForTimeout(hold); };
  const point = (id, target, o = {}) => (PREP ? 0 : n.point(id, target, { hold: 1500, ...o }));
  const act = (id, target, action = () => target.click(), o = {}) => (PREP ? action() : n.show(id, target, async () => { await clearPointer(page); await action(); }, { hold: 1000, pad: 6, ...o }));

  // ---- the version row of the open object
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
  const testDraft = async () => { await btn('Test draft').click(); await expect(page.getByText('Last test: no problems.')).toBeVisible(); };
  const publish = async (v = 1) => {
    await btn('Publish').click();
    const d = page.getByRole('dialog');
    if (await d.isVisible().catch(() => false)) await d.getByRole('button', { name: 'Publish', exact: true }).click();
    await expect(row(v)).toBeVisible({ timeout: 60000 });
  };
  const saveDraft = async () => { await btn('Save draft').click(); await expect(btn('Save draft')).toBeDisabled(); };
  const impactIfAsked = async () => { const i = btn('Show the flows that use this specialist'); if (await i.isVisible().catch(() => false)) await i.click(); };
  const releaseOffCamera = async (v = 1) => {
    await testDraft(); await publish(v);
    await menuClick('Run gate', v); await gateDone(v);
    await toTest(v); await impactIfAsked(); await toLive(v);
  };
  const openDefinition = async () => {
    const edit = btn('Edit definition');
    await box('Title').or(edit).first().waitFor();
    if (await edit.isVisible()) await edit.click();
    await box('Title').waitFor();
  };
  const gateCard = () => page.getByText(/^Gate result for v\d+$/).locator('xpath=ancestor::section[1]');

  // ---- prep: the two live specialists the story names, built off camera (not part of the video)
  const prep = async () => {
    const known = new Set((await getJson(context, CONSOLE, '/api/studio/blocks?limit=300')).items.map((o) => `${o.kind}/${o.name}`));
    const rel = async (kind, id, v) => {
      await page.goto(`${CONSOLE}/workflows/${kind}/${id}`); await row(v).or(btn('Publish')).first().waitFor();
      if (!(await row(v).isVisible())) { await testDraft(); await publish(v); }
      if (await row(v).getByText(`Live v${v}`).isVisible()) return;
      if (!(await row(v).getByText('Gate passed').isVisible())) { await menuClick('Run gate', v); await gateDone(v); }
      if (!(await row(v).getByText(`Test v${v}`).isVisible())) await toTest(v);
      await impactIfAsked(); await toLive(v);
    };
    if (!known.has(`agent/${RATES.id}`)) {
      await page.goto(`${CONSOLE}/agents`);
      await btn('New agent').click();
      await box('Id').pressSequentially(RATES.id, { delay: TYPE_MS });
      await page.waitForTimeout(400);
      await btn('Create draft').click();
      await openDefinition();
      await box('Title').fill(RATES.title); await box('Responsibility').fill(RATES.resp);
      await box('What it does').fill(RATES.role); await box('How it speaks').fill(RATES.style);
      await page.getByRole('checkbox', { name: `${RATE_TOOL.title} ${RATE_TOOL.tier}`, exact: true }).check();
      await pickOptionByLabel(page, combo('Guardrail'), RATES.guard);
      await pickOptionByLabel(page, combo('Identity level required'), RATE_TOOL.tier);
      await btn('Add test scenario').click();
      const s = page.getByRole('group', { name: 'Test scenario 1' });
      await box('Scenario id', s).fill(RATES.scenario.id);
      await box('What the caller says', s).fill(RATES.scenario.says);
      await box('What should happen', s).fill(RATES.scenario.expect);
      await box('Tool results', s).fill(JSON.stringify({ [RATE_TOOL.id]: JSON.stringify(RATES.scenario.result) }));
      await saveDraft();
      wrote(`agent ${RATES.id}`);
    }
    await rel('agent', RATES.id, 1);
    // branch_hours_helper: its draft was repaired through the API (grants fnd_hours); v1 stays a candidate that never went live, the draft becomes v2
    await rel('agent', HOURS, 2);
    console.log(`prep ${RATES.id} ${HOURS}`);
  };

  // ---- flow workspace helpers
  const wsGo = async (path) => { await page.goto(`${CONSOLE}${path}`); await expect(page.getByRole('group', { name: 'Flow canvas' })).toBeVisible(); await mark(); };
  const node = (name, kind) => page.getByRole('button', { name: `${name}, ${kind}`, exact: true });
  const tab = (name) => page.getByRole('tab', { name, exact: true });
  let S = { start: 'rates', hours: 'hours', person: 'person', done: 'done' }; // step names, read from the saved draft

  try {
    if (PREP) { await prep(); return; }
    if (want('build')) expect((await context.request.get(`${CONSOLE}/api/studio/blocks/flow/${FLOW}/draft`)).status(), 'the flow id is free').toBe(404);
    const taken = (await getJson(context, CONSOLE, '/api/lines')).items.map((l) => l.number);
    expect(taken, `${NUMBER} is free`).not.toContain(NUMBER);
    for (const [kind, id] of [['agent', RATES.id], ['agent', HOURS], ['tool', 'fnd_rate_m'], ['tool', 'fnd_hours']]) {
      const v = (await getJson(context, CONSOLE, `/api/studio/blocks/${kind}/${id}/versions`).catch(() => ({ items: [] }))).items ?? [];
      expect(v.some((x) => x.state === 'active'), `${kind} ${id} is live`).toBe(true);
    }

    const rowOf = (id) => page.getByRole('row').filter({ has: page.getByRole('link', { name: `Open ${id}`, exact: true }) });
    const human = (id) => { const t = id.replace(/_/g, ' '); return t[0].toUpperCase() + t.slice(1); }; // how the console writes an id
    const field = (label) => page.locator('label').filter({ hasText: new RegExp(`^${label}`) }).locator('xpath=..');
    const conn = (label) => page.getByRole('combobox').filter({ hasText: label });
    const canvas = page.getByRole('group', { name: 'Flow canvas' });
    const draftUrl = `${CONSOLE}/api/studio/blocks/flow/${FLOW}/draft`;
    const csrf = async () => (await (await context.request.get(`${CONSOLE}/api/me`)).json()).csrf;

    if (want('build')) {
      // ---- 1 opening: the picture first, two concept cards
      await go('/workflows');
      await page.waitForTimeout(1500); // the screencast must be running before the black sync marker, or the marker is not in the video
      await seat('open');
      chapter('The flow');
      if (!process.env.DEMO_NOCARDS) await card(page, {
        title: 'The parts so far', subtitle: 'Parts alone do not take a call. Something must decide which agent speaks, and when.',
        diagram: [{ label: 'Agents', beside: ['Tools', 'Guardrails', 'Policies', 'Documents'] }],
      }, { n, say: ['open-recap', 'open-gap'] });
      if (!process.env.DEMO_NOCARDS) await card(page, {
        title: 'A flow is a fixed map', subtitle: 'The flow routes the call. Each agent speaks inside its own step. LangGraph runs the map.',
        diagram: [{ label: 'Phone line' }, { label: 'Flow' }, { label: 'Agents', beside: ['Tools'] }],
      }, { n, say: ['open-flow', 'open-split', 'open-engine', 'open-plan', 'open-rules'] });

      // ---- 2 what exists
      chapter('What exists');
      await page.waitForTimeout(800);
      const kind = combo('Kind');
      await act('inv-open', kind, async () => {
        await kind.click();
        await page.getByRole('option', { name: 'Specialist agent', exact: true }).or(page.getByRole('menuitem', { name: 'Specialist agent', exact: true })).first().click();
        await expect(rowOf(RATES.id)).toBeVisible();
      });
      await point('inv-agents', together(rowOf(HOURS), rowOf(RATES.id)), { pad: 4, hold: 2000 });
      await point('inv-live', together(rowOf(HOURS), rowOf(RATES.id)), { pad: 4 });

      // ---- 3 the Builder chat
      chapter('Describe it in the Builder chat');
      await go('/builder');
      const msg = page.getByRole('textbox', { name: 'Message to the assistant' });
      await act('chat-open', btn('Start chat'), async () => { await btn('Start chat').click(); await expect(msg).toBeVisible(); }, { hold: 500 });
      await act('chat-send', msg, async () => {
        await msg.fill(PROMPT);
        await page.waitForTimeout(3000); // the request is filled whole, then held long enough to read
        await btn('Send message').click();
      }, { hold: 1000 });
      const proposal = page.getByRole('article', { name: new RegExp(`Proposed change to .*${FLOW}$`) }).last();
      const ready = expect(proposal, 'the assistant proposed the flow').toBeVisible({ timeout: 180000 }).then(() => true);
      await n.whileWaiting('chat-wait', ready);
      await expect(page.getByRole('status', { name: 'Assistant job' })).not.toContainText('Working', { timeout: 180000 });
      await expect(proposal, 'the proposal is valid').toContainText('Waiting for you');
      await page.waitForTimeout(1500);
      await seat('proposal');
      await point('chat-proposal', proposal, { hold: 2500 });
      const save = btn('Save as draft', proposal);
      await act('chat-save', save, async () => { await save.click(); await expect.poll(async () => (await context.request.get(draftUrl)).status()).toBe(200); wrote(`flow ${FLOW}`); }, { hold: 1200 });
      // the draft is read back: step names, and the one edge the story adds by hand must be missing
      const saved = await (await context.request.get(draftUrl)).json();
      const steps = saved.body.steps;
      const find = (type, not) => Object.keys(steps).find((k) => steps[k].type === type && k !== not);
      S = { start: saved.body.start, hours: find('agent', saved.body.start), person: find('escalate'), done: find('end') };
      for (const [k, v] of Object.entries(S)) expect(v, `the chat draft has a ${k} step`).toBeTruthy();
      expect(steps[S.start].on?.handoff_human, 'rates leads to the person step').toBe(S.person);
      if (steps[S.hours].on?.handoff_human) { // the chat varied: take that one edge out so the hand edit is the story
        const body = structuredClone(saved.body);
        delete body.steps[S.hours].on.handoff_human;
        const r = await context.request.put(draftUrl, { data: { body }, headers: { 'x-csrf-token': await csrf(), origin: new URL(CONSOLE).origin, 'if-match': String(saved.rev) } });
        expect(r.ok(), 'the fallback edit saved').toBe(true);
        console.log('FALLBACK: the chat draft already had hours -> handoff_human; removed it by API before the workspace');
      }
      const openWs = page.getByRole('link', { name: 'Open in workspace' }).last();
      await act('chat-open-ws', openWs, async () => { await openWs.click(); await expect(canvas).toBeVisible(); });
      await mark();

      // ---- 4 the map
      chapter('The map');
      await point('map-canvas', canvas, { hold: 1000 });
      await point('map-pills', page.getByText(/^Draft rev \d+$/));
      await point('map-start', canvas.getByText('Start', { exact: true }).first());

      // ---- 5 step settings and connections
      chapter('Step settings and connections');
      await act('step-open', node(S.start, 'AI'), () => node(S.start, 'AI').click());
      await point('step-agent', field('Agent'));
      await point('step-tools', page.getByText("This agent's tools").locator('xpath=ancestor::*[1]'));
      await point('step-turns', field('Turn limit'));
      await point('step-time', field('Time limit'));
      await point('step-note', tab('Connections'));
      await act('conn-open', tab('Connections'), () => tab('Connections').click());
      await point('conn-handoff', conn(`Hand off: ${human(HOURS)}`));
      await point('conn-only', canvas.getByRole('button', { name: `Connection: handoff_${HOURS}` }));
      await point('conn-human', conn('Hand off: human'));
      await point('conn-guard', canvas.getByRole('button', { name: 'Connection: handoff_human' }));
      await point('conn-timeout', together(conn('Timed out'), conn('Turn limit reached')));
      await act('hours-step', node(S.hours, 'AI'), async () => { await node(S.hours, 'AI').click(); await tab('Connections').click(); });
      await point('hours-back', conn(`Hand off: ${human(RATES.id)}`));
      await act('person-step', node(S.person, 'Hand to a person'), async () => { await node(S.person, 'Hand to a person').click(); await tab('Parameters').click(); });
      await go('/desk');
      await point('person-desk', page.getByRole('heading', { name: 'Agent desk' }));
      await wsGo(`/builder/flows/${FLOW}`);
      await act('end-step', node(S.done, 'End'), () => node(S.done, 'End').click());

      // ---- 6 one hand edit
      chapter('One hand edit');
      await act('fix-open', node(S.hours, 'AI'), async () => { await node(S.hours, 'AI').click(); await tab('Connections').click(); });
      await act('fix-add', btn('Add connection'), async () => {
        await btn('Add connection').click();
        const pick = async (i, label) => { await page.getByRole('combobox').nth(i).click(); await page.getByRole('option', { name: label, exact: true }).click(); };
        await pick(-2, S.person);
        await pick(-1, 'Other event');
        await box('Other event').fill('handoff_human');
        await btn('Add connection').click();
        await expect(conn('Hand off: human')).toBeVisible();
      }, { hold: 2000 });
      await point('fix-problems', page.getByText('No problems', { exact: true }).first());
      await act('fix-save', btn('Save'), async () => { await btn('Save').click(); await expect(page.getByText(/^Draft rev 2$/)).toBeVisible(); });
      await point('fix-rev', page.getByText(/^Draft rev 2$/));
    }

    // ---- 7 release
    if (want('release')) {
      if (!want('build')) { await wsGo(`/builder/flows/${FLOW}`); await ensureSeat('release'); }
      chapter('Release');
      await act('rel-submit', btn('Submit'), async () => { await btn('Submit').click(); await expect(page.getByText(/Submitted as candidate v001/)).toBeVisible(); }, { hold: 1500 });
      await go(`/workflows/flow/${FLOW}`);
      await row(1).waitFor();
      await point('rel-open', row(1));
      await act('rel-gate', step('Run gate'), async () => { await menuClick('Run gate'); await gateDone(); }, { hold: 500 });
      await gateCard().scrollIntoViewIfNeeded();
      const check = (t) => gateCard().getByText(t, { exact: true });
      await point('rel-check1', check('The object is valid against the current studio set'));
      await point('rel-check2', check('The flow walk covers every connection with no problem'));
      await point('rel-check3', check('Every locked version is still current'));
      await point('rel-pass', gateCard().getByText('Gate passed').first(), { hold: 2000 });
      await row(1).scrollIntoViewIfNeeded();
      await act('rel-test', step('Promote to test'), () => toTest());
      await act('rel-live', step('Promote to live'), () => toLive(1, 800), { hold: 500 });
      await point('rel-done', row(1).getByText('Live v1'), { hold: 2000 });
      await point('rel-history', page.getByRole('region', { name: 'History' }), { hold: 2000 });
    }

    // ---- 8 a phone line
    if (want('line')) {
      chapter('Put it on a line');
      await go('/lines');
      await ensureSeat('line');
      await point('line-open', page.getByRole('main').getByRole('heading').first());
      const put = btn('Put a studio flow on a line…');
      const dlg = page.getByRole('dialog', { name: 'Put a studio flow on a line' });
      await act('line-add', put, async () => { await put.click(); await expect(dlg).toBeVisible(); }, { hold: 800 });
      await act('line-flow', combo('Studio flow', dlg), () => pickOptionByLabel(page, combo('Studio flow', dlg), `${FLOW} v1`));
      await act('line-id', box('Line ID', dlg), async () => { await box('Line ID', dlg).fill(LINE); await page.waitForTimeout(1800); await box('Name', dlg).fill(LINE_NAME); });
      await act('line-number', box('Phone number (optional)', dlg), () => box('Phone number (optional)', dlg).fill(NUMBER));
      await act('line-takes', dlg.getByRole('radio', { name: 'Callers' }), () => dlg.getByRole('radio', { name: 'Callers' }).check());
      await act('line-draft', btn('Save as a draft', dlg), async () => { await btn('Save as a draft', dlg).click(); await expect(btn('Test draft')).toBeVisible(); });
      await mark();
      wrote(`line ${LINE} ${NUMBER}`);
      await point('line-gate', page.getByText(/^Publishing makes a new version that cannot change/));
      await releaseOffCamera();
      await gateCard().scrollIntoViewIfNeeded();
      await seat('line-live');
      await point('line-checks', gateCard(), { hold: 2000 });
      await row(1).scrollIntoViewIfNeeded();
      await point('line-live', row(1).getByText('Live v1'), { hold: 2000 });
      await go('/lines');
      await point('line-list', page.getByRole('table', { name: 'Studio lines' }).getByRole('row').filter({ hasText: LINE }), { hold: 2000 });
    }

    // ---- 9 close
    if (want('line') || want('release')) {
      chapter('The record');
      await say('close-recap');
      await go('/audit');
      await box('Action').fill('studio.promote_live');
      await btn('Apply filters').click();
      const rows = page.getByRole('table', { name: 'Audit log' }).getByRole('row');
      await expect(rows.nth(1)).toContainText('studio.promote_live');
      const flowRows = rows.filter({ hasText: FLOW });
      await expect(flowRows.first()).toBeVisible(); // the line's rows lead (newest first), then the flow's
      await point('close-record', together(rows.nth(1), flowRows.last()), { hold: 2500 });
      await say('close-next', 2500);
    }
    console.log(`objects ${FLOW} ${LINE} ${NUMBER}`);
  } catch (e) {
    await page.screenshot({ path: `${kase.dir}/failed-admin.png` }).catch(() => {});
    throw e;
  } finally {
    writeCueLog(kase.dir, log);
    await chats.closeAll();
  }
});
