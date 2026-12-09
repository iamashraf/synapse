// Demo build-an-agent-and-explain-its-call: an admin builds a tool, a specialist, a flow and a phone line as data, a caller phones the number,
// and the same user explains that call. Live only; refuses without DEMO_CONFIRM=1. DEMO_SUFFIX (letters, e.g. _b) gives fresh ids, DEMO_NUMBER a fresh number.
// Waits (gate, builder turn) and unnarrated clicks (save, test, publish, release) are cut out: each part after one is its own seat with its own
// sync marker in the same admin video; scripts split admin.webm at those markers before the mux (see demos/build-an-agent-and-explain-its-call/GUIDE.md).
// Pacing: each narrated click starts at its line's actAt (narration.json), the next line waits for the line's end and the click's result, then a hold.
import { existsSync, readFileSync } from 'node:fs';
import { test, expect as baseExpect, signIn, chatCloser, pickOptionByLabel, CALLER, CONSOLE, ARTIFACTS } from './lib.mjs';
import { MIXER_INIT, say as mixSay, waitAgentTurn, saveCallAudio } from './audio-mixer.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card } from './cards.mjs';
import { demoTag, clearPointer } from './ui.mjs';
import { COVER, RELABEL, together, fact } from './cx-voice.mjs';
import { begin, getJson, liveIds, newLiveCall } from './sv-lib.mjs';
import { parseRoster } from './roles.mjs';

const ID = 'build-an-agent-and-explain-its-call';
const USER = 'demo-admin-sup';
const SFX = process.env.DEMO_SUFFIX ?? '';
const NUMBER = process.env.DEMO_NUMBER ?? '+15550100188';
const TITLE_SFX = SFX ? ` ${SFX.slice(1).toUpperCase()}` : '';
const TOOL = `opening_times_tool${SFX}`, AGENT = `opening_times_helper${SFX}`, FLOW = `opening_times_flow${SFX}`, LINE = `opening_times_line${SFX}`;
const TOOL_TITLE = `Opening hours lookup${TITLE_SFX}`, AGENT_TITLE = `Opening hours helper${TITLE_SFX}`, LINE_NAME = `Opening hours desk${TITLE_SFX}`;
const WAV = `${process.env.DEMO_WAVS ?? `${ARTIFACTS}/wav-branch-hours`}/airport.wav`;
// DEMO_CALL_ONLY=1: the objects exist and <case dir>/keep/cues.json holds the build seats of a run that stopped at the call; record the rest.
const CALL_ONLY = process.env.DEMO_CALL_ONLY === '1';
const BUILD_SEATS = ['build', 'agent-pub', 'gated', 'flow', 'flow-live', 'line-live'];
const PROMPT = `Create a new flow with the id ${FLOW}. It has one agent step called help that uses the live specialist ${AGENT} with the tool ${TOOL}. If the caller asks for a person, escalate to the general queue. When it times out or reaches max turns, end the call.`;
const TYPE_MS = 45; // visible typing (script pacing rule 5)
const CHAPTER_MS = 2000;
const expect = baseExpect.configure({ timeout: 30000 }); // live studio steps (publish, test, promote) can take several seconds

test(`${ID} build an agent and a tool as data, call it, explain the call`, async ({ kase }) => {
  test.setTimeout(30 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this publishes studio objects to live, binds a number, places a voice call and spends model calls. Set DEMO_CONFIRM=1.');
  if (!existsSync(WAV)) throw new Error(`missing ${WAV}: run DEMO_SET=branch-hours scripts/demo_caller_wavs.sh`);
  const password = parseRoster(readFileSync(process.env.DEMO_ROSTER ?? new URL('../../secrets/demo-roster.md', import.meta.url).pathname, 'utf8'))[USER];
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, tailMs: 1000, gap: 800 };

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
  // a chapter: its title card alone for 2 s, no line (script pacing rule 8)
  const chapter = async (title, p = page, nn = n) => { nn.chapter(title); await card(p, { title }, { ms: CHAPTER_MS }); };
  // a line over the screen as it is, then its hold
  const say = async (id, hold) => { await n.say(id); await page.waitForTimeout(hold); };
  // one narrated click, started at the line's actAt; hold (ms) begins once the line has ended and the action is done
  const act = (id, target, action = () => target.click(), o = {}) => n.show(id, target, async () => { await clearPointer(page); await action(); }, { hold: 1000, ...o });
  const row = page.getByTestId('wf-version-v001');
  const menuClick = async (label) => {
    if (await btn(label, row).isVisible()) await btn(label, row).click();
    else { await btn('More actions for v1', row).click(); await page.getByRole('menuitem', { name: label }).click(); }
    await page.getByRole('dialog').getByRole('button', { name: label, exact: true }).click();
  };
  // the version's next step is a button in its row; any other step sits under More
  const step = (label) => btn(label, row).or(btn('More actions for v1', row)).first();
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
  const toTest = async () => { await menuClick('Promote to test'); await expect(row.getByText('Test v1')).toBeVisible(); };
  const toLive = async (pause = 0) => {
    await menuClick('Promote to live');
    const d = page.getByRole('dialog', { name: 'Confirm it is you' });
    await expect(d.or(row.getByText('Live v1')).first()).toBeVisible();
    if (await d.isVisible()) { await page.waitForTimeout(pause); await stepUp(); }
    await expect(row.getByText('Live v1')).toBeVisible();
  };
  const testDraft = async () => { await btn('Test draft').click(); await expect(page.getByText('Last test: no problems.')).toBeVisible(); };
  const publish = async () => {
    await btn('Publish').click();
    const d = page.getByRole('dialog');
    if (await d.isVisible().catch(() => false)) await d.getByRole('button', { name: 'Publish', exact: true }).click();
    await expect(row).toBeVisible({ timeout: 60000 }); // an agent's publish can take longer
  };
  // off camera, before a seat cut: test, publish, gate, test, live for v1 of the open object
  const releaseOffCamera = async () => {
    await testDraft(); await publish();
    await menuClick('Run gate'); await gatePassed();
    await toTest(); await toLive();
  };
  const openDefinition = async () => {
    const edit = btn('Edit definition');
    await box('Title').or(edit).first().waitFor();
    if (await edit.isVisible()) await edit.click();
    await box('Title').waitFor();
  };

  try {
    if (!CALL_ONLY) {
      // ---- seat 1: the tool, then the specialist up to its test case
      await go('/workflows?kind=tool');
      await seat('build');
      await say('intro', 800);
      await say('intro-plan', 1500);
      await chapter('Build a tool');
      await act('tool-new', btn('New studio object'), async () => {
        await btn('New studio object').click();
        await page.getByRole('menuitem', { name: 'Tool' }).click();
        await box('Id').pressSequentially(TOOL, { delay: TYPE_MS });
        await page.waitForTimeout(400);
        await btn('Create draft').click();
        await openDefinition();
      });
      wrote(`tool ${TOOL}`);
      await mark();
      const identity = page.getByRole('combobox', { name: 'Identity level required' });
      await act('tool-fields', together(box('Title'), identity), async () => {
        await box('Title').pressSequentially(TOOL_TITLE, { delay: TYPE_MS });
        await pickOptionByLabel(page, identity, 'Not verified');
      });
      const kind = page.getByRole('combobox', { name: 'Kind of tool' });
      const mcp = page.getByRole('group', { name: 'Mcp', exact: true });
      await act('tool-mcp', kind, async () => {
        await pickOptionByLabel(page, kind, 'mcp');
        await page.getByRole('checkbox', { name: 'Add mcp' }).check(); // the kind list ticks it; an older console did not
        await mcp.getByRole('checkbox', { name: 'Write' }).uncheck(); // a lookup reads; a write would need a verified caller and a read-back
        await box('Server', mcp).pressSequentially('sample', { delay: TYPE_MS });
        await box('Tool', mcp).pressSequentially('branch_hours', { delay: TYPE_MS });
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
      }, { hold: 2000 });
      await act('tool-save', btn('Save draft'), async () => { await btn('Save draft').click(); await expect(btn('Save draft')).toBeDisabled(); });
      await act('tool-test', btn('Test draft'), testDraft, { hold: 1500 });
      await act('tool-publish', btn('Publish'), publish);
      await row.scrollIntoViewIfNeeded();
      await act('tool-gate', step('Run gate'), async () => { await menuClick('Run gate'); await gatePassed(); }, { hold: 1500 });
      await act('tool-to-test', step('Promote to test'), toTest);
      await act('tool-to-live', step('Promote to live'), () => toLive(600), { hold: 1500 });

      await chapter('Build the agent');
      await go('/agents');
      await act('agent-new', btn('New agent'), async () => {
        await btn('New agent').click();
        await box('Id').pressSequentially(AGENT, { delay: TYPE_MS });
        await page.waitForTimeout(400);
        await btn('Create draft').click();
        await openDefinition();
      });
      wrote(`agent ${AGENT}`);
      await mark();
      await act('agent-prompt', together(box('Responsibility'), box('How it speaks')), async () => {
        await box('Title').fill(AGENT_TITLE);
        await box('Responsibility').fill('Answers questions about branch opening hours.');
        await box('What it does').fill('You help callers with branch opening hours. Use your tool for every fact and never guess.');
        await box('How it speaks').fill('Short, plain sentences.');
        await pickOptionByLabel(page, identity, 'Not verified');
      }, { hold: 2500 });
      const tick = page.getByRole('checkbox', { name: `${TOOL_TITLE} Not verified`, exact: true });
      await act('agent-tool', tick, () => tick.check());
      await act('agent-scenario', btn('Add test scenario'), async () => {
        await btn('Add test scenario').click();
        const s = page.getByRole('group', { name: 'Test scenario 1' });
        await box('Scenario id', s).fill('says_hours');
        await box('What the caller says', s).fill('When does the airport branch open?');
        await box('What should happen', s).fill('Gives the airport branch hours: daily 06:00 to 22:00.');
        await box('Tool results', s).fill(JSON.stringify({ [TOOL]: JSON.stringify({ branch: 'airport', hours: 'Daily 06:00-22:00' }) }));
        await box('What should happen', s).scrollIntoViewIfNeeded();
      }, { hold: 2500 });
      // off camera: save, test, publish
      await btn('Save draft').click();
      await expect(page.getByText('Not tested since the last save.')).toBeVisible();
      await testDraft(); await publish();
      await row.scrollIntoViewIfNeeded();

      // ---- seat 2: the published agent, its gate started
      await seat('agent-pub');
      await n.point('agent-published', row, { hold: 1000 });
      await act('agent-gate', step('Run gate'), () => menuClick('Run gate'), { hold: 500 });

      // ---- seat 3: the gate result, promotion, the builder chat
      await gatePassed();
      await page.reload(); await row.waitFor(); await mark();
      const evals = page.getByRole('list', { name: 'Model evals' });
      await evals.scrollIntoViewIfNeeded();
      await seat('gated');
      await n.point('gate-passed', evals, { hold: 2000 });
      const impact = btn('Show the flows that use this specialist');
      await act('impact', impact, () => impact.click(), { hold: 2000 });
      await row.scrollIntoViewIfNeeded();
      await act('agent-to-test', step('Promote to test'), toTest, { hold: 800 });
      await act('agent-to-live', step('Promote to live'), () => toLive(600), { hold: 1500 });

      await chapter('Describe the call flow');
      await go('/builder');
      const msg = page.getByRole('textbox', { name: 'Message to the assistant' });
      await act('chat-start', btn('Start chat'), async () => { await btn('Start chat').click(); await expect(msg).toBeVisible(); }, { hold: 500 });
      await act('chat-send', msg, async () => {
        await msg.fill(PROMPT);
        await page.waitForTimeout(3000); // long text is filled, then held long enough to read
        await btn('Send message').click();
      }, { hold: 1000 });

      // ---- seat 4: the proposal, the flow draft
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
      await n.point('chat-draft', (await proposal.isVisible()) ? proposal : open, { hold: 2500 });
      await act('flow-open', open, async () => {
        if (await open.isVisible()) await open.click(); else await page.goto(`${CONSOLE}/workflows/flow/${FLOW}`);
        await expect(btn('Test draft')).toBeVisible();
      });
      await mark();
      wrote(`flow ${FLOW}`);
      await releaseOffCamera();
      await row.scrollIntoViewIfNeeded();

      // ---- seat 5: the live flow, the line
      await seat('flow-live');
      await n.point('flow-live', row, { hold: 1500 });
      await chapter('Give it a phone number');
      await go('/lines');
      const put = btn('Put a studio flow on a line…');
      const dlg = page.getByRole('dialog', { name: 'Put a studio flow on a line' });
      await act('line-new', put, async () => { await put.click(); await expect(dlg).toBeVisible(); }, { hold: 800 });
      await act('line-fields', dlg, async () => {
        await pickOptionByLabel(page, dlg.getByRole('combobox', { name: 'Studio flow' }), `${FLOW} v1`);
        await box('Line ID', dlg).fill(LINE);
        await box('Name', dlg).fill(LINE_NAME);
        await box('Phone number (optional)', dlg).fill(NUMBER);
        await dlg.getByRole('radio', { name: 'Callers' }).check();
      }, { hold: 2000 });
      await act('line-draft', btn('Save as a draft', dlg), async () => { await btn('Save as a draft', dlg).click(); await expect(btn('Test draft')).toBeVisible(); });
      await mark();
      wrote(`line ${LINE} ${NUMBER}`);
      await releaseOffCamera();
      await row.scrollIntoViewIfNeeded();

      // ---- seat 6: the live line
      await seat('line-live');
      await n.point('line-live', row, { hold: 1500 });
    }

    // ---- seat 7: the caller
    const cust = await kase.open('customer', { initScript: MIXER_INIT + RELABEL + COVER });
    const c = cust.page;
    c.setDefaultTimeout(30000);
    await c.goto(CALLER);
    await demoTag(c);
    const nc = narrator(kase, lines, { page: c, seat: 'customer', ...opts });
    await nc.marker();
    await chapter('Call the number', c, nc);
    const panel = c.getByRole('region', { name: 'Call us' });
    const dial = panel.getByRole('textbox', { name: 'Dial a number (optional)' });
    const before = await liveIds(context, CONSOLE);
    let placed = 0;
    await nc.show('cust-dial', dial, async () => {
      await dial.pressSequentially(NUMBER, { delay: 60 });
      await btn('Call us', panel).click();
      placed = Date.now();
      await expect(panel.getByText('On a call').first()).toBeVisible({ timeout: 60000 });
    }, { hold: 800 });
    const callId = await newLiveCall(context, CONSOLE, before);
    // the line's greeting plays first: the next line waits for it, so the mux never holds the video under call speech
    await waitAgentTurn(c, placed, { quietMs: 1500, timeout: 20000 }).catch(() => {});
    await panel.evaluate((e) => e.scrollIntoView({ block: 'center' })); // the whole call panel and its transcript in view
    await nc.point('cust-call', panel.getByText('On a call').first(), { hold: 1000 });
    await nc.say('cust-ask');
    await c.waitForTimeout(500);
    const asked = await mixSay(c, WAV, 'airport');
    await waitAgentTurn(c, asked.end, { quietMs: 1800 });
    await nc.point('cust-answer', panel, { hold: 1500 });

    // ---- seat 8: the live wall (same staff user, a second window so its video starts clean)
    const staff = await kase.open('staff');
    await signIn(staff.context, USER);
    page = staff.page;
    page.setDefaultTimeout(30000);
    await go('/wall');
    const live = page.getByTestId('wall-row').filter({ has: page.locator('[data-state="live"]') }).first(); // the wall shows no flow name; this demo's call is the one live
    await expect(live).toBeVisible();
    await live.evaluate((e) => e.scrollIntoView({ block: 'center' }));
    await seat('wall');
    await chapter('Explain the call');
    await n.point('wall-row', live, { hold: 1500 });
    await act('wall-open', live, async () => { await live.click(); await expect(page.getByTestId('call-detail')).toBeVisible(); });
    await btn('End call', panel).click();
    await expect.poll(async () => (await getJson(context, CONSOLE, `/api/calls/${callId}`)).state, { timeout: 60000 }).toBe('ended');
    expect(await saveCallAudio(c, kase.dir, 'call-audio'), 'the call was recorded').toBeGreaterThan(10000);

    // ---- seat 9: explain
    const explain = () => getJson(context, CONSOLE, `/api/calls/${callId}/explain`);
    const ran = (t) => t.decisions.some((d) => d.action === 'tool.event' && d.outcome === 'ok');
    await expect.poll(async () => { const e = await explain(); return e.turns.some((t) => ran(t) && t.timing?.model) && typeof e.cost?.total_usd === 'number' && e.engine === 'langgraph'; }, { message: 'Explain holds the tool run, model and cost', timeout: 90000, intervals: [3000] }).toBe(true);
    await page.waitForTimeout(8000); // observers and cost settle; an ended call is not refetched
    await page.reload(); await expect(page.getByTestId('call-detail')).toBeVisible(); await mark();
    const turn = (await explain()).turns.find(ran);
    await seat('explain');
    const flowFact = fact(page, 'Flow');
    await n.point('ex-pinned', together(flowFact.dt, flowFact.dd), { hold: 1500 });
    const region = page.getByRole('region', { name: 'Explain', exact: true });
    await region.evaluate((e) => e.scrollIntoView({ block: 'start' }));
    await n.point('ex-engine', region.getByText('Flow engine: LangGraph'), { hold: 1000 });
    await n.point('ex-wrong', together(region.getByRole('heading', { name: 'What went wrong' }), region.getByText(/No errors, refusals/)), { hold: 1500 });
    await n.point('ex-story', region.getByRole('list').first(), { hold: 2000 });
    // the reply's own Flow steps row is not recorded for a studio flow: the step shows in the LangGraph node runs
    await n.point('ex-step', page.getByTestId('explain-graph'), { hold: 1000 });
    const why = page.locator(`[data-testid="call-explain-row"][data-seq="${turn.seq}"]`).getByRole('button');
    const d = page.getByRole('dialog');
    await act('ex-why', why, async () => { await why.click(); await expect(d).toBeVisible(); });
    const part = (name) => d.getByRole('region', { name });
    await n.point('ex-prompt', part('Prompt in use'), { hold: 1500 });
    const checks = part('Checks and actions').getByRole('listitem');
    await n.point('ex-check', checks.filter({ hasText: 'Tool check' }), { hold: 1500 });
    await n.point('ex-run', checks.filter({ hasText: 'Tool run' }), { hold: 1000 });
    await n.point('ex-timing', part('Timings'), { hold: 1000 });
    await n.point('ex-cost', together(d.getByText('Model', { exact: true }), d.getByTestId('explain-cost')), { hold: 1500 });
    await say('outro-code', 400);
    await say('outro-checks', 400);
    await say('outro-explained', 2500);
    console.log(`call ${callId}; objects ${TOOL} ${AGENT} ${FLOW} ${LINE} ${NUMBER}`);
  } catch (e) {
    await page.screenshot({ path: `${kase.dir}/failed-admin.png` }).catch(() => {});
    throw e;
  } finally {
    writeCueLog(kase.dir, log);
    await chats.closeAll();
  }
});
