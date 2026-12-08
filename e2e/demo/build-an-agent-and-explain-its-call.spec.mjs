// Demo build-an-agent-and-explain-its-call: an admin builds a tool, a specialist, a flow and a phone line as data, a caller phones the number,
// and the same user explains that call. Live only; refuses without DEMO_CONFIRM=1. DEMO_SUFFIX (letters, e.g. _b) gives fresh ids, DEMO_NUMBER a fresh number.
// Waits (gate, builder turn) are cut out: each part after a wait is its own seat with its own sync marker in the same admin video;
// scripts split admin.webm at those markers before the mux (see demos/build-an-agent-and-explain-its-call/GUIDE.md).
import { existsSync, readFileSync } from 'node:fs';
import { test, expect, signIn, chatCloser, pickOptionByLabel, CALLER, CONSOLE, ARTIFACTS } from './lib.mjs';
import { MIXER_INIT, say as mixSay, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { chapterCard } from './cards.mjs';
import { demoTag, clearPointer } from './ui.mjs';
import { COVER, RELABEL, together, fact } from './cx-voice.mjs';
import { begin, getJson, liveIds, newLiveCall } from './sv-lib.mjs';
import { parseRoster } from './roles.mjs';

const ID = 'build-an-agent-and-explain-its-call';
const USER = 'demo-admin-sup';
const SFX = process.env.DEMO_SUFFIX ?? '';
const NUMBER = process.env.DEMO_NUMBER ?? '+15550100188';
const TITLE_SFX = SFX ? ` ${SFX.slice(1).toUpperCase()}` : '';
const TOOL = `branch_hours_lookup${SFX}`, AGENT = `branch_helper${SFX}`, FLOW = `branch_helper_flow${SFX}`, LINE = `branch_helper_line${SFX}`;
const TOOL_TITLE = `Branch hours lookup${TITLE_SFX}`, AGENT_TITLE = `Branch hours helper${TITLE_SFX}`, LINE_NAME = `Branch hours desk${TITLE_SFX}`;
const WAV = `${process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-branch-hours`}/airport.wav`;
// DEMO_CALL_ONLY=1: the objects exist and <case dir>/keep/cues.json holds the build seats of a run that stopped at the call; record the rest.
const CALL_ONLY = process.env.DEMO_CALL_ONLY === '1';
const BUILD_SEATS = ['build', 'gated', 'flow'];
const PROMPT = `Create a new flow with the id ${FLOW}. It has one agent step called help that uses the live specialist ${AGENT} with the tool ${TOOL}. If the caller asks for a person, escalate to the general queue. When it times out or reaches max turns, end the call.`;

test(`${ID} build an agent and a tool as data, call it, explain the call`, async ({ kase }) => {
  test.setTimeout(30 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this publishes studio objects to live, binds a number, places a voice call and spends model calls. Set DEMO_CONFIRM=1.');
  if (!existsSync(WAV)) throw new Error(`missing ${WAV}: run DEMO_SET=branch-hours scripts/demo_caller_wavs.sh`);
  const password = parseRoster(readFileSync(process.env.DEMO_ROSTER ?? new URL('../../secrets/demo-roster.md', import.meta.url).pathname, 'utf8'))[USER];
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, tailMs: 600, gap: 500 };

  if (CALL_ONLY) {
    const kept = JSON.parse(readFileSync(`${kase.dir}/keep/cues.json`, 'utf8'));
    const mine = (x) => BUILD_SEATS.includes(x.seat);
    Object.assign(log, { marker: kept.marker, markers: Object.fromEntries(BUILD_SEATS.map((s) => [s, kept.markers[s]])), cues: kept.cues.filter(mine), chapters: kept.chapters.filter(mine) });
  }
  const first = await kase.open(CALL_ONLY ? 'api' : 'admin');
  const { context } = first;
  let { page } = first;
  page.setDefaultTimeout(30000);
  const chats = chatCloser(context);
  await signIn(context, USER);
  const taken = (await getJson(context, CONSOLE, '/api/lines')).items.map((l) => l.number);
  if (!CALL_ONLY) expect(taken, `${NUMBER} is free`).not.toContain(NUMBER);
  expect(await liveIds(context, CONSOLE), 'no live call on the stack').toEqual([]);
  const wrote = begin(kase.dir);

  const btn = (name, root = page) => root.getByRole('button', { name, exact: true });
  const box = (name, root = page) => root.getByRole('textbox', { name, exact: true });
  const mark = () => demoTag(page);
  const go = async (path) => { await page.goto(`${CONSOLE}${path}`); await expect(page.getByRole('main').getByRole('heading').first()).toBeVisible(); await mark(); };
  let n;
  const seat = async (name) => { n = narrator(kase, lines, { page, seat: name, ...opts }); await n.marker(); return n; };
  const chapter = (title) => chapterCard(page, n, { title });
  // one narrated click when a line id is given, else a plain click (used off camera, after a seat's last line)
  const act = async (id, target, action = () => target.click(), o = {}) => {
    if (!id) return action();
    await n.show(id, target, async () => { await clearPointer(page); await action(); }, { actAt: 1100, hold: 500, ...o });
  };
  const row = page.getByTestId('wf-version-v001');
  // the version's next step is a button in its row; any other step sits under More
  const step = (label) => btn(label, row).or(btn('More actions for v1', row)).first();
  const menuClick = async (label) => {
    if (await btn(label, row).isVisible()) await btn(label, row).click();
    else { await btn('More actions for v1', row).click(); await page.getByRole('menuitem', { name: label }).click(); }
    await page.getByRole('dialog').getByRole('button', { name: label, exact: true }).click();
  };
  const stepUp = async () => {
    const d = page.getByRole('dialog', { name: 'Confirm it is you' });
    await d.getByLabel('Password').pressSequentially(password, { delay: 30 });
    await btn('Confirm', d).click();
  };
  const gatePassed = async () => {
    await expect.poll(async () => {
      if (await row.getByText('Gate passed').isVisible()) return true;
      await page.waitForTimeout(4000);
      if (await row.getByText('Gate passed').isVisible()) return true;
      if (await row.getByText('Gate failed').isVisible()) throw new Error('the gate failed');
      await page.reload(); await row.waitFor(); await mark();
      return false;
    }, { message: 'the gate passed', timeout: 240000, intervals: [2000] }).toBe(true);
  };
  const toLive = async (ids = []) => {
    const [t, l] = ids;
    await act(t, step('Promote to test'), () => menuClick('Promote to test'));
    await expect(row.getByText('Test v1')).toBeVisible();
    await act(l, step('Promote to live'), async () => {
      await menuClick('Promote to live');
      const d = page.getByRole('dialog', { name: 'Confirm it is you' });
      await expect(d.or(row.getByText('Live v1')).first()).toBeVisible();
      if (await d.isVisible()) { await page.waitForTimeout(l ? 900 : 0); await stepUp(); }
    });
    await expect(row.getByText('Live v1')).toBeVisible();
  };
  const testAndPublish = async (testId, publishId) => {
    await act(testId, btn('Test draft'));
    await expect(page.getByText('Last test: no problems.')).toBeVisible();
    await act(publishId, btn('Publish'), async () => {
      await btn('Publish').click();
      const d = page.getByRole('dialog');
      if (await d.isVisible().catch(() => false)) await d.getByRole('button', { name: 'Publish', exact: true }).click();
    });
    await expect(row).toBeVisible();
  };
  const release = async (ids = []) => { // gate, test, live for v1 of the open object
    await act(ids[0], step('Run gate'), () => menuClick('Run gate'));
    await gatePassed();
    await toLive(ids.slice(1));
  };

  try {
    if (!CALL_ONLY) {
      // ---- seat 1: the tool, then the specialist up to its gate
      await go('/workflows?kind=tool');
      await seat('build');
      await n.say('intro');
      await chapter('Build a tool');
      await act('tool-new', btn('New studio object'), async () => {
        await btn('New studio object').click();
        await page.getByRole('menuitem', { name: 'Tool' }).click();
        await box('Id').pressSequentially(TOOL, { delay: 40 });
        await page.waitForTimeout(400);
        await btn('Create draft').click();
      });
      wrote(`tool ${TOOL}`);
      const edit = btn('Edit definition');
      await box('Title').or(edit).first().waitFor();
      if (await edit.isVisible()) await edit.click();
      await mark();
      const identity = page.getByRole('combobox', { name: 'Identity level required' });
      await act('tool-fields', together(box('Title'), identity), async () => {
        await box('Title').fill(TOOL_TITLE);
        await pickOptionByLabel(page, identity, 'Not verified');
      });
      const kind = page.getByRole('combobox', { name: 'Kind of tool' });
      const mcp = page.getByRole('group', { name: 'Mcp', exact: true });
      await act('tool-mcp', kind, async () => {
        await pickOptionByLabel(page, kind, 'mcp');
        await page.getByRole('checkbox', { name: 'Add http call' }).uncheck();
        await page.getByRole('checkbox', { name: 'Add mcp' }).check();
        await box('Server', mcp).fill('sample');
        await box('Tool', mcp).fill('branch_hours');
      });
      await act('tool-shape', btn('Add param', mcp), async () => {
        await btn('Add param', mcp).click();
        const p1 = page.getByRole('group', { name: 'Param 1' });
        await box('Name', p1).fill('branch');
        await pickOptionByLabel(page, p1.getByRole('combobox', { name: 'Type' }), 'enum');
        await box('Choices', p1).fill('central\nairport\nharbour');
        for (const [i, name] of [[1, 'branch'], [2, 'hours']]) {
          await btn('Add result', mcp).click();
          await box('Name', page.getByRole('group', { name: `Result ${i}` })).fill(name);
        }
        await page.getByRole('group', { name: 'Result 2' }).scrollIntoViewIfNeeded();
      }, { hold: 1200 });
      await act('tool-save', btn('Save draft'));
      await expect(btn('Save draft')).toBeDisabled();
      await testAndPublish('tool-test', 'tool-publish');
      await release(['tool-gate', 'tool-to-test', 'tool-to-live']);

      await chapter('Build a specialist');
      await go('/agents');
      await act('agent-new', btn('New agent'), async () => {
        await btn('New agent').click();
        await box('Id').pressSequentially(AGENT, { delay: 40 });
        await page.waitForTimeout(400);
        await btn('Create draft').click();
      });
      wrote(`agent ${AGENT}`);
      await box('Title').or(edit).first().waitFor();
      if (await edit.isVisible()) await edit.click();
      await mark();
      await act('agent-prompt', together(box('Responsibility'), box('How it speaks')), async () => {
        await box('Title').fill(AGENT_TITLE);
        await box('Responsibility').fill('Answers questions about branch opening hours.');
        await box('What it does').fill('You help callers with branch opening hours. Use your tool for every fact and never guess.');
        await box('How it speaks').fill('Short, plain sentences.');
      }, { hold: 1500 });
      const tick = page.getByRole('checkbox', { name: `${TOOL_TITLE} Not verified`, exact: true });
      await act('agent-tool', tick, () => tick.check());
      await pickOptionByLabel(page, identity, 'Not verified');
      await act('agent-scenario', btn('Add test scenario'), async () => {
        await btn('Add test scenario').click();
        const s = page.getByRole('group', { name: 'Test scenario 1' });
        await box('Scenario id', s).fill('says_hours');
        await box('What the caller says', s).fill('When does the airport branch open?');
        await box('What should happen', s).fill('Gives the airport branch hours: daily 06:00 to 22:00.');
        await box('Tool results', s).fill(JSON.stringify({ [TOOL]: JSON.stringify({ branch: 'airport', hours: 'Daily 06:00-22:00' }) }));
        await box('What should happen', s).scrollIntoViewIfNeeded();
      }, { hold: 1800 });
      await act('agent-publish', btn('Save draft'), async () => {
        await btn('Save draft').click();
        await expect(page.getByText('Not tested since the last save.')).toBeVisible();
        await testAndPublish();
        await row.scrollIntoViewIfNeeded();
      });
      await act('agent-gate', step('Run gate'), () => menuClick('Run gate'));
      await page.waitForTimeout(1000);

      // ---- seat 2: the gate result, promotion, the builder chat
      await gatePassed();
      await page.reload(); await row.waitFor(); await mark();
      const evals = page.getByRole('list', { name: 'Model evals' });
      await evals.scrollIntoViewIfNeeded();
      await seat('gated');
      await n.point('gate-passed', evals);
      const impact = btn('Show the flows that use this specialist');
      await act('impact', impact, () => impact.click(), { hold: 1500 });
      await row.scrollIntoViewIfNeeded();
      await n.say('agent-live', { wait: false });
      await toLive();
      await page.waitForTimeout(1200);

      await chapter('Describe the flow');
      await go('/builder');
      await act('chat-start', btn('Start chat'));
      const msg = page.getByRole('textbox', { name: 'Message to the assistant' });
      await expect(msg).toBeVisible();
      await act('chat-send', msg, async () => {
        await msg.fill(PROMPT);
        await page.waitForTimeout(1500);
        await btn('Send message').click();
      }, { hold: 1500 });

      // ---- seat 3: the draft, the flow, the line
      const job = page.getByRole('status', { name: 'Assistant job' });
      const proposal = page.getByRole('article', { name: new RegExp(`Proposed change to .*${FLOW}$`) }).last();
      await expect(proposal, 'the assistant proposed the flow').toBeVisible({ timeout: 180000 });
      await expect(job).not.toContainText('Working', { timeout: 180000 });
      await page.waitForTimeout(1500);
      const save = btn('Save as draft', proposal);
      if (await save.isVisible()) await save.click();
      const open = page.getByRole('link', { name: 'Open in Workflows' }).last();
      await expect(open).toBeAttached();
      await proposal.or(open).first().scrollIntoViewIfNeeded();
      await seat('flow');
      await n.point('chat-draft', (await proposal.isVisible()) ? proposal : open);
      await act('flow-open', open, async () => {
        const end = btn('End chat');
        if (await end.isVisible()) {
          await end.click();
          const d = page.getByRole('dialog').or(page.getByRole('alert')).getByRole('button', { name: 'End chat' });
          if (await d.isVisible().catch(() => false)) await d.click();
        }
        if (await open.isVisible()) await open.click(); else await page.goto(`${CONSOLE}/workflows/flow/${FLOW}`);
        await expect(btn('Test draft')).toBeVisible();
      });
      await mark();
      wrote(`flow ${FLOW}`);
      await testAndPublish(undefined, 'flow-publish');
      await release();
      await row.scrollIntoViewIfNeeded();
      await n.point('flow-live', row);

      await chapter('Put it on a number');
      await go('/lines');
      const put = btn('Put a studio flow on a line…');
      await act('line-new', put);
      const dlg = page.getByRole('dialog', { name: 'Put a studio flow on a line' });
      await act('line-fields', dlg, async () => {
        await pickOptionByLabel(page, dlg.getByRole('combobox', { name: 'Studio flow' }), `${FLOW} v1`);
        await box('Line ID', dlg).fill(LINE);
        await box('Name', dlg).fill(LINE_NAME);
        await box('Phone number (optional)', dlg).fill(NUMBER);
        await dlg.getByRole('radio', { name: 'Callers' }).check();
      }, { hold: 2000 });
      await act('line-draft', btn('Save as a draft', dlg));
      await expect(btn('Test draft')).toBeVisible();
      await mark();
      wrote(`line ${LINE} ${NUMBER}`);
      await testAndPublish();
      await release();
      await row.scrollIntoViewIfNeeded();
      await n.point('line-live', row);
    }

    // ---- seat 4: the caller
    const cust = await kase.open('customer', { initScript: MIXER_INIT + RELABEL + COVER });
    const c = cust.page;
    c.setDefaultTimeout(30000);
    await c.goto(CALLER);
    await demoTag(c);
    const nc = narrator(kase, lines, { page: c, seat: 'customer', ...opts });
    await nc.marker();
    await chapterCard(c, nc, { title: 'Call the number' });
    const panel = c.getByRole('region', { name: 'Call us' });
    const dial = panel.getByRole('textbox', { name: 'Dial a number (optional)' });
    await nc.show('cust-dial', dial, async () => { await dial.pressSequentially(NUMBER, { delay: 60 }); }, { actAt: 900, hold: 600 });
    const before = await liveIds(context, CONSOLE);
    await btn('Call us', panel).click();
    await expect(panel.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
    const callId = await newLiveCall(context, CONSOLE, before);
    await panel.evaluate((e) => e.scrollIntoView({ block: 'start' }));
    // a studio flow plays no greeting: the caller speaks first, before the idle prompt
    await nc.say('cust-ask');
    const asked = await mixSay(c, WAV, 'airport');
    await waitAgentTurn(c, asked.end, { quietMs: 1800 });
    const answered = nc.say('cust-answer', { wait: false });
    // ---- seat 5: the live wall (same staff user, a second window so its video starts clean)
    const staff = await kase.open('staff');
    await signIn(staff.context, USER);
    page = staff.page;
    page.setDefaultTimeout(30000);
    await go('/wall');
    await (await answered).done();

    const live = page.getByRole('row').filter({ hasText: FLOW });
    await expect(live).toBeVisible();
    await live.evaluate((e) => e.scrollIntoView({ block: 'center' }));
    await seat('wall');
    await chapter('Explain the call');
    await n.point('wall-row', live);
    await act('wall-open', live.getByRole('cell').first());
    await expect(page.getByTestId('call-detail')).toBeVisible();
    await btn('End call', panel).click();
    await expect.poll(async () => (await getJson(context, CONSOLE, `/api/calls/${callId}`)).state, { timeout: 60000 }).toBe('ended');
    expect(await saveCallAudio(c, kase.dir, 'call-audio'), 'the call was recorded').toBeGreaterThan(10000);

    // ---- seat 6: explain
    const explain = () => getJson(context, CONSOLE, `/api/calls/${callId}/explain`);
    const ran = (t) => t.decisions.some((d) => d.action === 'tool.event' && d.outcome === 'ok');
    await expect.poll(async () => { const e = await explain(); return e.turns.some((t) => ran(t) && t.timing?.model) && typeof e.cost?.total_usd === 'number' && e.engine === 'langgraph'; }, { message: 'Explain holds the tool run, model and cost', timeout: 90000, intervals: [3000] }).toBe(true);
    await page.waitForTimeout(8000); // observers and cost settle; an ended call is not refetched
    await page.reload(); await expect(page.getByTestId('call-detail')).toBeVisible(); await mark();
    const turn = (await explain()).turns.find(ran);
    await seat('explain');
    const flowFact = fact(page, 'Flow');
    await n.point('ex-pinned', together(flowFact.dt, flowFact.dd));
    const region = page.getByRole('region', { name: 'Explain', exact: true });
    await region.evaluate((e) => e.scrollIntoView({ block: 'start' }));
    await n.point('ex-engine', region.getByText('Flow engine: LangGraph'));
    await n.point('ex-wrong', together(region.getByRole('heading', { name: 'What went wrong' }), region.getByText(/No errors, refusals/)));
    await n.point('ex-story', region.getByRole('list').first());
    const why = page.locator(`[data-testid="call-explain-row"][data-seq="${turn.seq}"]`).getByRole('button');
    await act('ex-why', why);
    const d = page.getByRole('dialog');
    const part = (name) => d.getByRole('region', { name });
    await n.point('ex-prompt', part('Prompt in use'));
    await n.point('ex-step', part('Flow steps'));
    const checks = part('Checks and actions').getByRole('listitem');
    await n.point('ex-check', checks.filter({ hasText: 'Tool check' }));
    await n.point('ex-run', checks.filter({ hasText: 'Tool run' }));
    await n.point('ex-timing', part('Timings'));
    await n.point('ex-cost', together(d.getByText('Model', { exact: true }), d.getByTestId('explain-cost')));
    await n.say('outro');
    await page.waitForTimeout(1500);
    console.log(`call ${callId}; objects ${TOOL} ${AGENT} ${FLOW} ${LINE} ${NUMBER}`);
  } catch (e) {
    await page.screenshot({ path: `${kase.dir}/failed-admin.png` }).catch(() => {});
    throw e;
  } finally {
    writeCueLog(kase.dir, log);
    await chats.closeAll();
  }
});
