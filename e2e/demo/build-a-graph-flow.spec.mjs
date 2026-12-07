// Demo build-a-graph-flow: an admin finishes the graph flow demo_graph_flow in the editor (agents, tools, review, call step, a typed state key
// and a set), saves it so it is compiled, sees the graph picture, reads each agent's prompt record, publishes, points "Lost or stolen card" at it and
// tries it in the caller simulator (the simulator calls a phone number, so the number moves first). ai-agent-handles-a-call runs it.
// The voice half is not possible yet (voiceChapter below), so the spec refuses unless DEMO_EDITOR_ONLY=1 asks for the editor chapters alone.
// DEMO_STOP_BEFORE_YES=1 rehearses chapters 1 to 4: nothing is published, no number moves, no model call.
// Seat: one admin (demo-admin-sup). Live only. Refuses without DEMO_CONFIRM=1. The number is NOT put back: ai-agent-handles-a-call needs it.
// See demos/build-a-graph-flow/README.md, "Dependencies and blockers".
import { isDeepStrictEqual } from 'node:util';
import { test, expect, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { card, chapterCard } from './cards.mjs';
import { demoTag, clearPointer, typeSlow, pointAt } from './ui.mjs';
import { writeFileSync } from 'node:fs';
import { stopBeforeYes } from './narrate.mjs';
import { bookSpend } from './spend.mjs';
import { api, writes, getFlow, newest, getVersion, getLine, changeLine, nav, noProblems, saveDraft, selectStep, stepTab, connection, inspector } from './flows-lib.mjs';
import { guardConfirm, openAs, reload } from './bd-lib.mjs';
import { adminApi, docRow } from './kb-lib.mjs';
import { builderChat } from './console-voice.mjs';
import { DOC, FLOW, LINE, LINE_LABEL, seed, saveBinding, loadBinding } from './graph-lib.mjs';

const ID = 'build-a-graph-flow';
const QUESTION = 'What can you help me with on this line?'; // stays on the front door: one model turn
// Gaps no field closes yet: written to blockers.json, never narrated.
const BLOCKERS = {
  'A-STORE': 'the builder chat drafts Studio flows, a different store from the flow editor',
  'A-SCHEMA2': 'the builder knows schema 1 only; Studio does not compile or draw the graph',
  'B-APPROVER': 'GET /api/prompts/<agent> names who released a version only for console releases (releases[], changed_by); prompt_approvals rows are not returned for an active version',
  'B-ENGINE': 'no console screen shows that call-state ran the graph: "Flow engine" still reads the worker\'s FLOW_ENGINE (direct|langgraph); only Explain\'s API graph rows prove it',
};

// BLOCKED: A-STORE, A-SCHEMA2. Not called. The builder drafts Studio flows (another store than this editor) and knows schema 1 only.
// Ready for when both close: the same edit the editor chapters make, spoken.
export async function voiceChapter(page) {
  const b = builderChat(page);
  await b.openWorkspace(FLOW);
  await b.voiceOn();
  await b.speak('add-frozen'); // UNVERIFIED: no such WAV yet (DEMO_SET=builder)
  await b.answered();
  await b.savedProposal(FLOW);
}

test(`${ID} agents, tools and typed state: compile, prompt versions, publish, point a number, test chat observed`, async ({ kase }) => {
  test.skip(FIXTURES, 'live only: the fixture console has no demo_graph_flow');
  test.setTimeout(18 * 60 * 1000);
  guardConfirm('this saves and publishes a flow version and moves a public phone number to it');
  if (process.env.DEMO_EDITOR_ONLY !== '1') {
    throw new Error('refused: a typed graph flow cannot be built by voice yet. BLOCKER A-STORE: the builder chat drafts Studio flows, a different store from the flow editor. '
      + 'BLOCKER A-SCHEMA2: the builder knows schema 1 only and Studio does not compile or draw the graph. DEMO_EDITOR_ONLY=1 rehearses the editor chapters.');
  }
  if (!stopBeforeYes()) bookSpend(ID, 0.004); // the simulator chat; a rehearsal stops before it
  const { context, page, n, csrf } = await openAs(kase, ID, 'demo-admin-sup', '/flows');
  const W = writes(kase.dir);
  const a = api(context, csrf);
  const bar = page.getByRole('toolbar', { name: 'Flow' });
  const goTo = (path) => page.evaluate((u) => { history.pushState({}, '', u); dispatchEvent(new PopStateEvent('popstate')); }, path);
  let orig, chatOpen = false;
  try {
    // ---- checks and seed, before the marker
    const line = await getLine(a, LINE);
    expect(line, `line ${LINE}`).toBeTruthy();
    if (line.flow === FLOW) throw new Error(`refused: ${LINE_LABEL} already runs ${FLOW}, left by an earlier take. Put it back on the Lines page first. Nothing was changed.`);
    orig = { flow: line.flow, version: line.version };
    const kept = loadBinding();
    if (kept && !isDeepStrictEqual(kept, orig)) throw new Error(`refused: graph-demo-line.json says ${kept.flow}@${kept.version}, the number runs ${orig.flow}@${orig.version}. Check which is right, then delete the file.`);
    const braille = (await adminApi(context, csrf).docs()).find((d) => d.status === 'approved' && /braille/i.test(d.title));
    if (!braille) throw new Error('refused: no approved document with "braille" in its title, so general_line could not answer the braille question. Nothing was changed.');
    // Seed rule: unless the newest version already is the seed, save the seed as a new draft on top. Append-only, so an earlier take's DOC stays in history.
    const flow = await getFlow(a, FLOW);
    const top = flow && newest(flow);
    if (!top || !isDeepStrictEqual((await getVersion(a, top.version, FLOW)).graph, seed())) {
      W.guard();
      const r = await a.post(`/api/flows/${FLOW}/drafts`, { graph: seed(), base: top ? { version: top.version, sha256: top.sha256 } : null });
      W.add({ what: 'POST draft (seed)', flow: FLOW, base: top?.version ?? null, status: r.status, version: r.json?.version });
      expect(r.status, `seed draft: ${JSON.stringify(r.json)?.slice(0, 300)}`).toBe(201);
    }
    await reload(page, '/flows');
    await expect(page.getByRole('button', { name: `Show versions of ${FLOW}` })).toBeVisible({ timeout: 30000 });
    await n.marker();

    await card(page, { title: 'Build it', subtitle: 'Agents, tools, typed state and a compiled graph', tag: 'Demo data' }, { n, say: 'cold' });
    await card(page, { title: 'Build a LangGraph flow', subtitle: 'Synapse Bank and its customers are fictional. One seat: an admin.', tag: 'Demo data' }, { n, say: 'title' });

    await test.step('1 agents and tools', async () => {
      await chapterCard(page, n, { num: 1, title: 'Agents, tools and people', subtitle: 'The admin\'s screen' });
      const toggle = page.getByRole('button', { name: `Show versions of ${FLOW}` });
      const link = page.getByRole('table', { name: `Versions of ${FLOW}` }).getByRole('link', { name: new RegExp(`^Open ${FLOW} v\\d+$`) }).first();
      await n.show('flows-page', toggle, async () => { await toggle.click(); await clearPointer(page); await link.click(); }, { actAt: 2000 });
      await expect(page.getByRole('button', { name: 'Add step' })).toBeVisible({ timeout: 30000 });
      await expect(noProblems(page)).toBeVisible({ timeout: 15000 });
      await selectStep(page, 'lost_card');
      await stepTab(page, 'Parameters'); // tools are a checklist on Parameters; the panel has no Tools tab
      await expect(inspector(page).locator('.flows-tools input:checked'), 'list_cards, request_freeze and order_replacement_card are ticked').toHaveCount(3);
      await n.point('agent-tools', inspector(page), { hold: 2500 });
      await selectStep(page, 'order_review');
      await n.point('review', inspector(page), { hold: 2000 });
      await selectStep(page, 'order_confirm');
      await n.point('order-confirm', inspector(page), { hold: 2000 });
      await selectStep(page, 'to_general');
      await stepTab(page, 'Parameters');
      const toFlow = inspector(page).getByRole('combobox', { name: 'Flow to call', exact: true });
      await expect(toFlow).toContainText('general_line');
      await n.point('call-step', toFlow, { hold: 2000 });
      await goTo('/knowledge/documents');
      const row = docRow(page, braille.id);
      await expect(row).toBeVisible({ timeout: 30000 });
      await demoTag(page);
      await n.point('docs', row, { hold: 2500 });
      await goTo(`/flows/${FLOW}?version=${newest(await getFlow(a, FLOW)).version}`);
      await expect(page.getByRole('button', { name: 'Add step' })).toBeVisible({ timeout: 30000 });
    });

    await test.step('2 typed state', async () => {
      await chapterCard(page, n, { num: 2, title: 'Typed state' });
      const stateBtn = bar.getByRole('button', { name: /^State/ });
      const panel = page.getByRole('region', { name: 'Flow state' });
      await n.show('state-panel', stateBtn, async () => { await stateBtn.click(); await clearPointer(page); await expect(panel).toBeVisible(); await pointAt(page, panel, { glide: 400 }); }, { actAt: 1200, hold: 2000 });
      const addKey = panel.getByRole('button', { name: 'Add key' });
      await n.show('add-key', addKey, async () => {
        await addKey.click();
        const form = panel.getByRole('form', { name: 'New key' });
        await expect(form.getByRole('textbox', { name: 'Name' })).toBeFocused();
        await typeSlow(page, 'frozen');
        await expect(form.getByRole('group', { name: 'Type' }).getByRole('button', { name: 'Yes or no' })).toHaveAttribute('aria-pressed', 'true');
        await form.getByRole('group', { name: 'When a step sets it again' }).getByRole('button', { name: 'Stays on' }).click();
        await form.getByRole('button', { name: 'Add key' }).click();
      }, { actAt: 1000, hold: 1500 });
      await selectStep(page, 'freeze');
      await stepTab(page, 'Connections');
      const out = connection(page, 'ok', 'to_general');
      const setKey = out.getByRole('combobox', { name: 'Set a key' });
      await n.show('set', setKey, async () => {
        await pickOption(page, setKey, 'frozen', { dwell: 900 });
        const yes = out.getByRole('group', { name: 'Set frozen, value' }).getByRole('button', { name: 'Yes' });
        await expect(yes).toHaveAttribute('aria-pressed', 'true');
        await pointAt(page, yes, { glide: 400 });
      }, { actAt: 1500, hold: 1500 });
      await selectStep(page, 'freeze_confirm');
      await stepTab(page, 'Connections');
      const routes = connection(page, 'no', 'lost_card').getByRole('group', { name: 'Routes' });
      await expect(routes.getByRole('combobox', { name: 'Route 1, key' })).toContainText('declines');
      await expect(routes.getByRole('combobox', { name: 'Route 1, target step' })).toContainText('human');
      await n.point('when', routes, { hold: 2500 });
      await stateBtn.click();
    });

    let edited;
    await test.step('3 save, compile, picture', async () => {
      await chapterCard(page, n, { num: 3, title: 'Check and compile' });
      W.guard();
      await n.show('save', page.getByRole('button', { name: 'Save draft' }), async () => { await saveDraft(page); await expect(noProblems(page)).toBeVisible({ timeout: 15000 }); await pointAt(page, noProblems(page), { glide: 400 }); }, { actAt: 800, hold: 1500 });
      edited = newest(await getFlow(a, FLOW));
      W.add({ what: 'UI save draft', flow: FLOW, version: edited.version });
      const g = (await getVersion(a, edited.version, FLOW)).graph;
      expect(g.state, 'the saved state equals the demo document').toEqual(DOC.state);
      expect(g.nodes.find((x) => x.id === 'freeze').set, 'the saved set equals the demo document').toEqual(DOC.nodes.find((x) => x.id === 'freeze').set);
      await noProblems(page).click();
      const summary = page.getByText('Graph picture (Mermaid)', { exact: true });
      await expect(summary, 'the compile check returned a picture').toBeVisible({ timeout: 15000 });
      await summary.click();
      await n.point('picture', page.locator('details.flows-picture'), { hold: 3000 });
    });

    await test.step('4 prompt versions', async () => {
      await chapterCard(page, n, { num: 4, title: 'Which prompt each agent runs' });
      await goTo('/prompts');
      const list = page.getByRole('table', { name: 'Prompt agents' });
      await expect(list).toBeVisible({ timeout: 30000 });
      await demoTag(page);
      await n.point('prompts-list', list, { hold: 2500 });
      for (const agent of ['front_door', 'lost_card', 'general_help']) {
        const r = await a.get(`/api/prompts/${agent}`);
        const v = r.json?.versions?.find((x) => x.state === 'active');
        expect(v, `${agent} has an active prompt version (${r.status})`).toBeTruthy();
        console.log(`${agent} ${v.version} ${v.sha256.slice(0, 8)}, changed ${v.changed_at} by ${v.changed_by ?? 'not recorded (B-APPROVER)'}`);
        await page.getByRole('link', { name: `Open ${agent}`, exact: true }).click();
        const row = page.getByTestId(`prompts-version-${v.version}`);
        await expect(row).toBeVisible({ timeout: 30000 });
        await row.click(); // the newest version is selected first, and it may be a candidate
        const sha = page.getByTestId('prompts-selected').getByText(v.sha256.slice(0, 8), { exact: true });
        await expect(sha).toBeVisible();
        await n.point(`prompt-${agent.replaceAll('_', '-')}`, row, { hold: 2000 });
        await n.point(`sha-${agent.replaceAll('_', '-')}`, sha, { hold: 1500 });
        if (agent === 'lost_card') {
          const history = page.getByRole('table', { name: 'Release history' }).or(page.getByText('Nothing released from the console yet.'));
          await history.scrollIntoViewIfNeeded();
          await n.point('releases', history, { hold: 3000 });
        }
        await page.getByRole('link', { name: 'All prompts' }).click();
      }
    });

    if (stopBeforeYes()) { console.log('rehearsal: stopped before publish and before moving the number'); return; }

    await test.step('5 publish', async () => {
      await chapterCard(page, n, { num: 5, title: 'Publish' });
      await goTo(`/flows/${FLOW}?version=${edited.version}`);
      await page.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.flows-editor-sha { display: inline !important; }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
      await expect(page.locator('.flows-editor-sha'), 'the editor is on the saved version, not an older one').toHaveText(edited.sha256.slice(0, 8), { timeout: 30000 });
      const publish = bar.getByRole('button', { name: /^Publish v\d+$/ });
      await n.show('publish', publish, () => publish.click(), { actAt: 1500 });
      const dialog = page.getByRole('dialog', { name: /^Publish .+ v\d+\?$/ });
      const confirm = dialog.getByRole('button', { name: /^Publish v\d+$/ });
      W.guard();
      W.add({ what: 'UI publish clicked', flow: FLOW, version: edited.version });
      await n.show('impact', dialog, async () => { await clearPointer(page); await confirm.click(); }, { actAt: 3000 });
      // B2b/deploy: refused graph_engine_off unless the console has FLOW_EXEC=graph
      const result = page.getByRole('dialog', { name: /^Published/ });
      await expect(result, 'published (a "Not published" notice about the graph engine means FLOW_EXEC=graph is not set)').toBeVisible({ timeout: 30000 });
      const checks = result.getByRole('list', { name: 'Gate checks' });
      await expect(checks.getByText('Passed', { exact: true }).first()).toBeVisible();
      await expect(checks.getByText('Failed', { exact: true })).toHaveCount(0);
      await n.show('gate', result, () => result.getByRole('button', { name: 'Close' }).click(), { actAt: 3000, hold: 800 });
      expect((await getFlow(a, FLOW)).active, 'the edited draft is the published version').toBe(edited.version);
    });

    await test.step('6 point the number', async () => {
      await chapterCard(page, n, { num: 6, title: 'Point a number at it' });
      await nav(page, 'Lines');
      await expect(page.getByRole('table', { name: 'Phone numbers list' })).toBeVisible({ timeout: 30000 });
      const change = page.getByRole('button', { name: `Change the version that ${LINE_LABEL} runs` });
      let bind;
      await n.show('lines-page', change, async () => { await clearPointer(page); bind = await changeLine(page, LINE_LABEL, FLOW, edited.version, /^Switch to/, { dwell: 900 }); }, { actAt: 1500 });
      saveBinding(orig);
      W.guard();
      W.add({ what: 'UI bind', line: LINE, from: orig, to: { flow: FLOW, version: edited.version } });
      await n.show('switch', bind.confirm, async () => {
        await clearPointer(page); await bind.confirm.click();
        await expect(page.getByText(`${LINE_LABEL} updated.`)).toBeVisible({ timeout: 20000 });
      }, { actAt: 2500 });
      const now = await getLine(a, LINE);
      expect(`${now.flow}@${now.version}`).toBe(`${FLOW}@${edited.version}`);
      await n.point('bound', page.getByRole('table', { name: 'Phone numbers list' }).getByRole('row').filter({ hasText: LINE_LABEL }), { hold: 2000 });
    });

    let callId;
    await test.step('7 test it in the simulator', async () => {
      await chapterCard(page, n, { num: 7, title: 'Test it before a customer does' });
      await nav(page, 'Caller simulator');
      await expect(page.getByRole('heading', { name: 'Set up your test' })).toBeVisible({ timeout: 30000 });
      const radio = page.getByRole('radio', { name: new RegExp(`${LINE_LABEL}.*${FLOW}`) });
      await n.show('sim-line', radio.locator('xpath=ancestor::label[1]'), async () => { await page.getByRole('radio', { name: /Chat with us/ }).check(); await radio.check(); }, { actAt: 2500 });
      const startChat = page.getByRole('button', { name: 'Start chat' });
      const warning = page.getByRole('dialog', { name: 'Place a real test call?' });
      await n.show('warn', startChat, async () => { await startChat.click(); await expect(warning).toBeVisible(); await pointAt(page, warning, { glide: 400 }); }, { actAt: 800, hold: 2500 });
      const created = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/sim/calls');
      const place = warning.getByRole('button', { name: 'Place the test call' });
      const box = page.getByLabel('Your message to the bank');
      W.add({ what: 'UI test chat placed', line: LINE });
      await n.show('ask', place, async () => {
        await clearPointer(page); await place.click(); chatOpen = true;
        callId = (await (await created).json()).call_id;
        await expect(page.getByRole('heading', { name: /^You are chatting on/ })).toBeVisible({ timeout: 60000 });
        await box.click(); await typeSlow(page, QUESTION); await page.getByRole('button', { name: 'Send', exact: true }).click();
      }, { actAt: 1200, hold: 0 });
      expect(callId, 'the simulator returned a call id').toBeTruthy();
      const replies = page.locator('.thread-log li.bub.you ~ li.bub.ai');
      await expect(replies.first()).toBeVisible({ timeout: 120000 });
      await expect(page.locator('.thread-typing .dots')).toHaveCount(0, { timeout: 60000 });
      await replies.first().evaluate((e) => e.scrollIntoView({ block: 'start' }));
      await n.point('reply', page.getByRole('log', { name: 'Your chat' }), { hold: 2500 });
      const end = page.getByRole('button', { name: 'End chat' });
      await n.show('end-chat', end, async () => { await end.click(); chatOpen = false; }, { actAt: 900 });
      await goTo(`/wall/${callId}`);
      const flowFact = page.getByRole('definition').filter({ hasText: `${FLOW}@${edited.version}` });
      await expect(flowFact).toBeVisible({ timeout: 30000 });
      await demoTag(page);
      await n.point('call-flow', flowFact, { hold: 2000 });
      const path = page.getByRole('list', { name: 'Path taken' });
      await expect(path.getByText('front', { exact: true }).first()).toBeVisible(); // B2b: the graph's steps
      await n.point('path', path, { hold: 2500 });
      const turnsHave = (f) => async () => !!(await a.get(`/api/calls/${callId}/explain`)).json?.turns?.some(f);
      await expect.soft.poll(turnsHave((t) => t.prompt?.agent === 'front_door' && t.prompt.version), { message: 'Explain names the front_door prompt version' }).toBe(true); // B2b for graph moves
      await expect.soft.poll(turnsHave((t) => t.steps.some((x) => x.step === 'front')), { message: 'Explain lists the front step' }).toBe(true); // B2b
      const graphHas = (f) => async () => !!(await a.get(`/api/calls/${callId}/explain`)).json?.graph?.some(f);
      await expect.soft.poll(graphHas(() => true), { message: 'Explain returns graph rows: call-state ran the graph' }).toBe(true); // B2b
      await expect.soft.poll(graphHas((x) => x.agent === 'front_door' && x.prompt?.prompt_version && typeof x.duration_ms === 'number'), { message: 'the front_door node carries its prompt version and duration' }).toBe(true); // B2b
      const turns = page.getByRole('table', { name: 'Turns to explain' });
      await expect(turns).toBeVisible({ timeout: 30000 });
      await n.point('explain-table', turns, { hold: 2000 });
      const why = turns.getByRole('button', { name: /^Why the AI replied as it did at / }).first();
      await n.show('why', why, () => why.click(), { actAt: 1200 });
      const dialog = page.getByRole('dialog');
      await n.point('why-prompt', dialog.getByRole('region', { name: 'Prompt in use' }), { hold: 2500 });
      await n.point('why-steps', dialog.getByRole('region', { name: 'Flow steps' }), { hold: 2500 }); // B2b
      await n.point('cost', dialog.getByTestId('explain-cost'), { hold: 2000 }); // the cost is in the dialog's "For the whole call"
      await dialog.getByRole('button', { name: 'Close' }).click();
    });

    await card(page, { title: 'Built, tested, explained', subtitle: 'Next: run it with a caller', tag: 'Demo data' }, { n, say: 'close', keep: true });
  } finally {
    n.write();
    writeFileSync(`${kase.dir}/blockers.json`, JSON.stringify(BLOCKERS, null, 2));
    if (chatOpen) await page.getByRole('button', { name: 'End chat' }).click({ timeout: 2000 }).catch(() => {});
  }
});
