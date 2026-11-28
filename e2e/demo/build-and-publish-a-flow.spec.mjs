// Demo build-and-publish-a-flow: one seat (demo-admin-sup: admin for Flows, Lines and the simulator; supervisor for the Live wall and call page).
// The admin adds a "Hand to a person" step to the throwaway flow publish_demo_line, the live check blocks Save while the step is unreached,
// they connect it, save, read the SHA-256, publish from the bar through the gate, bind a public number for the test, chat in the Caller simulator
// after its real-call warning, and read the chat's path on the call page. Cut from j7 (git show 85d2e387:e2e/demo/j7-build-and-publish-a-flow.spec.mjs).
// Before the marker (API, flows/ backed up first): seed the starter as the newest version and, from the second take on, publish it, so the
// publish dialog diffs against the starter. After the last line (API, under the end card): the number goes back; `finally` repeats it with a check.
// Leaves: publish_demo_line with the edited version published and bound to no number; one call record; one sim.create audit row. Live only.
import { test, expect, signIn, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { demoTag, clearPointer, typeSlow, pointAt } from './ui.mjs';
import { api, writes, ensureShape, getFlow, newest, getVersion, selectStep, stepTab, connection, inspector, field, saveButton, getLine, restoreLine, changeLine, nav, noProblems } from './flows-lib.mjs';
import { J7_ADDED as ADDED, sameShape } from './flows-graph.mjs';

const ID = 'build-and-publish-a-flow';
const FLOW = 'publish_demo_line'; // this demo's own flow; never j7_help_line or a demo_* flow
const agent = (id, name, tools) => ({ id, type: 'agent', agent: name, tools, max_turns: 200, timeout_s: 1800 });
const STARTER = {
  schema: 1, flow: FLOW, start: 'help',
  description: 'Throwaway flow for the demo Build and publish a flow. Bound to a phone number only during a take.',
  nodes: [agent('help', 'general_help', ['search_knowledge']), { id: 'bye', type: 'end' }],
  edges: [{ from: 'help', event: 'timeout', to: 'bye' }, { from: 'help', event: 'max_turns', to: 'bye' }],
};
const END = { ...STARTER, nodes: [...STARTER.nodes, { id: ADDED, type: 'escalate', queue: 'general' }], edges: [{ from: 'help', event: 'timeout', to: ADDED }, STARTER.edges[1]] };
const LINE = process.env.DEMO_LINE ?? 'general'; // a public number; live `general` is "Branch hours and fees"
const DWELL = { dwell: 900 }; // an open list stays 0.9 s so it can be read
const QUESTION = 'What are your branch opening hours?';

test(`${ID} edit a flow, live check, publish with SHA-256, test chat and its path`, async ({ kase }) => {
  test.skip(FIXTURES, 'live only: the fixture console has no chat backend and no publish_demo_line');
  test.setTimeout(10 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this publishes flow versions, rebinds a live phone number for the take and places a real test chat. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  const W = writes(kase.dir);
  page.setDefaultTimeout(30000); // no action may hang past the run's alarm: that would skip `finally` and leave the number on the demo flow
  const navLink = (name) => page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: new RegExp(`^${name}`) });
  const litNav = async (name) => { const l = navLink(name); await l.evaluate((e) => e.scrollIntoView({ block: 'center' })); return l; };
  const bar = page.getByRole('toolbar', { name: 'Flow' });
  const canvasStep = (id, more = '') => page.getByRole('group', { name: 'Flow canvas' }).getByRole('button', { name: new RegExp(`^${id}, ${more}`) });
  let a, orig, chatOpen = false;
  try {
    // off camera: seed the starter, make it the published version from the second take on, refuse a take that cannot be put back
    a = api(context, await signIn(context, 'demo-admin-sup'));
    W.guard(); // fails now, before the marker, unless DEMO_FLOWS_DIR points at the live flows/
    const line = await getLine(a, LINE);
    expect(line, `line ${LINE}`).toBeTruthy();
    expect(line.test_only ?? line.testOnly, 'a public number (no test-only line is added or changed)').toBeFalsy();
    if (line.flow === FLOW) throw new Error(`refused: ${LINE} already runs ${FLOW}, left by a failed take. Bind it back on the Lines page first. Nothing was changed.`);
    orig = { flow: line.flow, version: line.version };
    const { label } = line;
    const top = await ensureShape(a, W, STARTER);
    const flow0 = await getFlow(a, FLOW);
    if (flow0.active && !sameShape((await getVersion(a, flow0.active, FLOW)).graph, STARTER)) {
      const r = await a.post(`/api/flows/${FLOW}/versions/${top.version}/publish`, { sha256: top.sha256 });
      W.add({ what: 'POST publish (starter, so the dialog diffs against it)', flow: FLOW, version: top.version, status: r.status });
      expect(r.status, `publish the starter: ${JSON.stringify(r.json)?.slice(0, 300)}`).toBe(200);
    }
    await page.goto(`${CONSOLE}/flows`);
    await expect(page.getByRole('button', { name: `Show versions of ${FLOW}` })).toBeVisible({ timeout: 30000 });
    await demoTag(page);
    // the bar hides the short SHA-256 below 1360 px (Chrome.css) and the take is 1280 px wide: show it, as a wider screen does (a constructed sheet: the CSP may block <style>)
    await page.evaluate(() => { const sh = new CSSStyleSheet(); sh.replaceSync('.flows-editor-sha { display: inline !important; }'); document.adoptedStyleSheets = [...document.adoptedStyleSheets, sh]; });
    await n.marker();

    await card(page, { title: 'A flow changed, published and tested', subtitle: 'In one admin seat', tag: 'Demo data' }, { n, say: 'cold' });
    await card(page, { title: 'Build and publish a flow', subtitle: 'Synapse Bank and its customers are fictional. One seat: an admin with supervisor rights.', tag: 'Demo data' }, { n, say: 'title' });

    await test.step('1 edit the flow', async () => {
      await chapterCard(page, n, { num: 1, title: 'Edit the flow', subtitle: 'The admin\'s screen' });
      const toggle = page.getByRole('button', { name: `Show versions of ${FLOW}` });
      const link = page.getByRole('table', { name: `Versions of ${FLOW}` }).getByRole('link', { name: new RegExp(`^Open ${FLOW} v\\d+$`) }).first(); // newest first
      await n.show('flows-page', toggle, async () => { await toggle.click(); await clearPointer(page); await link.click(); }, { actAt: 2600 });
      await expect(page.getByRole('button', { name: 'Add step' })).toBeVisible({ timeout: 30000 });
      await expect(noProblems(page)).toBeVisible({ timeout: 15000 });
      const add = page.getByRole('button', { name: 'Add step' });
      await n.show('add-step', add, () => add.click(), { actAt: 2500 });
      const person = page.getByRole('option', { name: 'Add step: Hand to a person' });
      await expect(page.getByRole('listbox', { name: 'Add a step' })).toBeVisible();
      const tidy = page.getByRole('group', { name: 'Canvas tools' }).getByRole('button', { name: /^Tidy/ });
      await n.show('pick-person', person, async () => {
        await clearPointer(page); await person.click();
        await expect(inspector(page).getByRole('heading', { name: ADDED, level: 3 })).toBeVisible(); // the server's id rule: escalate_1
        await page.waitForTimeout(800);
        await tidy.click(); // an added step lands half off the canvas; Tidy lays out and fits
      }, { actAt: 1200, hold: 1500 });
      await expect(canvasStep(ADDED)).toBeInViewport({ ratio: 1 });
      const queue = field(page, 'Queue');
      await n.show('queue', queue, async () => {
        await queue.click(); await typeSlow(page, 'general'); await queue.press('Tab'); await clearPointer(page); // the value commits on blur
        await inspector(page).getByRole('list', { name: 'Issues' }).waitFor({ state: 'visible', timeout: 15000 }); // the server's check opens Issues and pushes the field down
        await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))); await pointAt(page, queue, { glide: 250 });
      }, { actAt: 1500 });
    });

    await test.step('2 the live check blocks it', async () => {
      await chapterCard(page, n, { num: 2, title: 'The live check blocks a gap' });
      const issues = inspector(page).getByRole('list', { name: 'Issues' });
      await expect(issues).toBeVisible({ timeout: 15000 });
      await n.point('issue', issues, { hold: 2000 });
      await expect(saveButton(page)).toHaveAttribute('aria-disabled', 'true');
      await expect(saveButton(page)).toHaveAccessibleDescription(/^Fix \d+ errors? before saving\.$/);
      await n.show('save-off', saveButton(page), () => saveButton(page).hover(), { actAt: 1500, hold: 2000 }); // hover shows the reason tooltip
      await n.show('open-help', canvasStep('help'), async () => { await selectStep(page, 'help'); await stepTab(page, 'Connections'); }, { actAt: 1800 });
      const goesTo = connection(page, 'timeout', 'bye').getByRole('combobox', { name: 'Goes to', exact: true });
      await n.show('repoint', goesTo, () => pickOption(page, goesTo, ADDED, DWELL), { actAt: 2600 });
      await expect(connection(page, 'timeout', ADDED)).toBeVisible();
      await expect(noProblems(page)).toBeVisible({ timeout: 15000 });
      await n.point('no-problems', noProblems(page), { hold: 1500 });
      const save = saveButton(page);
      await expect(save).not.toHaveAttribute('aria-disabled', 'true');
      W.guard();
      await n.show('save', save, async () => {
        await save.click();
        await expect(page.getByText('Draft saved.')).toBeVisible({ timeout: 20000 });
        await pointAt(page, bar.getByText('Draft', { exact: true }), { glide: 400 }); // the light follows to the Draft pill as it is named
      }, { actAt: 1000, hold: 1500 });
    });

    let edited;
    await test.step('3 publish with SHA-256', async () => {
      edited = newest(await getFlow(a, FLOW));
      W.add({ what: 'UI save draft', flow: FLOW, version: edited.version });
      expect(edited.state).toBe('candidate');
      expect(sameShape((await getVersion(a, edited.version, FLOW)).graph, END), 'the saved draft has escalate_1 (queue general) reached by help timeout').toBe(true);
      await chapterCard(page, n, { num: 3, title: 'Publish with SHA-256' });
      const sha = page.locator('.flows-editor-sha');
      await expect(sha).toHaveText(edited.sha256.slice(0, 8));
      const tip = page.locator('.tip-pop').filter({ hasText: `SHA-256 ${edited.sha256}` });
      await n.show('sha', sha, async () => { await sha.hover(); await expect(tip).toBeVisible(); }, { actAt: 1500, hold: 2500 });
      const publish = bar.getByRole('button', { name: /^Publish v\d+$/ });
      await n.show('publish', publish, () => publish.click(), { actAt: 1200 });
      const dialog = page.getByRole('dialog', { name: /^Publish .+ v\d+\?$/ });
      await expect(dialog.getByText(new RegExp(`^1 step added \\(${ADDED}\\)\\.$`))).toBeVisible({ timeout: 15000 });
      await expect(dialog.getByText(/^No caller gets v\d+ yet\./)).toBeVisible(); // bound to no number before the test
      const confirm = dialog.getByRole('button', { name: /^Publish v\d+$/ });
      W.guard();
      W.add({ what: 'UI publish clicked', flow: FLOW, version: edited.version });
      await n.show('impact', dialog, async () => { await clearPointer(page); await confirm.click(); }, { actAt: 4800 }); // read first, then confirm
      const result = page.getByRole('dialog', { name: /^Published/ });
      await expect(result).toBeVisible({ timeout: 30000 });
      const checks = result.getByRole('list', { name: 'Gate checks' });
      await expect(checks.getByText('Passed', { exact: true }).first()).toBeVisible();
      await expect(checks.getByText('Failed', { exact: true })).toHaveCount(0);
      await n.show('gate', result, () => result.getByRole('button', { name: 'Close' }).click(), { actAt: 3500, hold: 800 });
      await expect(bar.getByText('Published', { exact: true })).toBeVisible({ timeout: 15000 });
      const now = await getFlow(a, FLOW);
      expect(now.active, 'the edited draft is the published version').toBe(edited.version);
      expect(newest(now).sha256, 'publishing did not change the content').toBe(edited.sha256);
      await expect(sha).toHaveText(edited.sha256.slice(0, 8));
      await n.show('published', sha, async () => { await sha.hover(); await expect(tip).toBeVisible(); }, { actAt: 1800, hold: 2000 });
    });

    let callId;
    await test.step('4 test it in a chat', async () => {
      await chapterCard(page, n, { num: 4, title: 'Test it in a chat' });
      await navLink('Lines').hover(); // the editor route shows the nav as an icon rail: hovering a link shows its name
      const railName = page.locator('.tip-pop').filter({ hasText: /^Lines$/ });
      await expect(railName).toBeVisible();
      await n.show('lines-page', railName, async () => { await clearPointer(page); await nav(page, 'Lines'); await expect(page.getByRole('table', { name: 'Phone numbers list' })).toBeVisible({ timeout: 30000 }); }, { actAt: 2000, pad: 12 });
      const change = page.getByRole('button', { name: `Change the version that ${label} runs` });
      let bind;
      await n.show('change', change, async () => { await clearPointer(page); bind = await changeLine(page, label, FLOW, edited.version, /^Switch to/, DWELL); }, { actAt: 1500 });
      await expect(bind.dialog.getByText(/This switches it to a different flow\./)).toBeVisible();
      W.guard();
      W.add({ what: 'UI bind', line: LINE, from: orig, to: { flow: FLOW, version: edited.version } });
      await n.show('switch', bind.confirm, async () => {
        await clearPointer(page); await bind.confirm.click();
        await expect(page.getByText(`${label} updated.`)).toBeVisible({ timeout: 20000 });
      }, { actAt: 3000 });
      expect((await getLine(a, LINE)).flow).toBe(FLOW);

      await n.show('sim', await litNav('Caller simulator'), async () => { await clearPointer(page); await nav(page, 'Caller simulator'); await expect(page.getByRole('heading', { name: 'Set up your test' })).toBeVisible({ timeout: 30000 }); }, { actAt: 1800 });
      const radio = page.getByRole('radio', { name: new RegExp(`${label}.*${FLOW}`) });
      await n.show('sim-line', radio.locator('xpath=ancestor::label[1]'), async () => { await page.getByRole('radio', { name: /Chat with us/ }).check(); await radio.check(); }, { actAt: 2500 });
      const startChat = page.getByRole('button', { name: 'Start chat' });
      const warning = page.getByRole('dialog', { name: 'Place a real test call?' });
      await n.show('warn', startChat, async () => {
        await startChat.click(); await expect(warning).toBeVisible();
        await expect(warning.getByText(/This is a real call on .+, not a rehearsal\. Every tool in its flow really runs/)).toBeVisible();
        await pointAt(page, warning, { glide: 400 }); // the light follows to the warning as it is read
      }, { actAt: 800, hold: 2500 });
      const created = page.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/sim/calls');
      const place = warning.getByRole('button', { name: 'Place the test call' });
      const box = page.getByLabel('Your message to the bank');
      await n.show('ask', place, async () => {
        await clearPointer(page); await place.click(); chatOpen = true;
        callId = (await (await created).json()).call_id; // POST /api/sim/calls answers { call_id, keypad_token, ... }
        await expect(page.getByRole('heading', { name: /^You are chatting on/ })).toBeVisible({ timeout: 60000 });
        await pointAt(page, box, { glide: 400 });
        await box.click(); await typeSlow(page, QUESTION); await page.getByRole('button', { name: 'Send', exact: true }).click();
      }, { actAt: 1200, hold: 0 }); // hold 0: the typing already ran past the line
      expect(callId, 'the simulator returned a call id').toBeTruthy();
      const replies = page.locator('.thread-log li.bub.you ~ li.bub.ai'); // an AI bubble after the caller's own message
      await n.say('wait'); await n.clearCaption(); // always: the reply streams in for a few seconds even when it starts at once
      await expect(replies.first()).toBeVisible({ timeout: 120000 });
      await expect(page.locator('.thread-typing .dots')).toHaveCount(0, { timeout: 60000 });
      await replies.first().evaluate((e) => e.scrollIntoView({ block: 'start' }));
      await n.point('reply', page.getByRole('log', { name: 'Your chat' }), { hold: 2500 });
    });

    await test.step('5 its path', async () => {
      // the Live wall lists live calls only (a fresh load after End chat shows none), and leaving the simulator hangs the chat up: open the call page by its id (/wall/<id>)
      const end = page.getByRole('button', { name: 'End chat' });
      const path = page.getByRole('list', { name: 'Path taken' });
      const flowFact = page.getByRole('region', { name: 'Details' }).getByRole('definition').filter({ hasText: `${FLOW}@${edited.version}` }); // its text starts with a hidden "Untrusted text:"
      await n.show('wall', end, async () => {
        await clearPointer(page); await end.click(); chatOpen = false;
        await page.evaluate((u) => { history.pushState({}, '', u); dispatchEvent(new PopStateEvent('popstate')); }, `/wall/${callId}`); // a client-side route change: the caption and tag stay
        await expect(path).toBeVisible({ timeout: 30000 });
        await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
        await expect(flowFact).toBeVisible(); // the Flow fact: the chat ran the published version
        await pointAt(page, flowFact, { glide: 400 }); // the light follows to the fact as it is named
      }, { actAt: 900, hold: 1500 });
      await expect(path.getByText('help', { exact: true }).first()).toBeVisible(); // one question: the chat stays in help
      await n.point('path', path, { hold: 2500 });
    });

    await card(page, { title: 'Edit, check, publish, test', subtitle: 'Every version is numbered and fingerprinted', tag: 'Demo data' }, { n, say: 'recap' });
    await card(page, {
      title: 'What this does not show',
      subtitle: 'Compare versions, roll back and reject. Builder chat drafts. The number was put back off camera, after this card.',
      tag: 'Demo data',
    }, { n, say: 'not-shown', keep: true }); // spoken: the mux ends the video with the last line, so a silent end card would be cut
    await restoreLine(a, W, LINE, orig); // under the end card: no page change
  } finally {
    try {
      n.write();
      if (chatOpen) await page.getByRole('button', { name: 'End chat' }).click({ timeout: 2000 }).catch(() => {}); // a chat left open by a failed take
    } finally { if (a && orig) await restoreLine(a, W, LINE, orig); } // safety net: never leave the number on the demo flow
  }
});
