// Demo j7: build and publish a flow, narrated, one seat (demo-admin-sup): the admin role covers Flows, Lines and the Caller simulator; the supervisor role adds only the Audit log.
// The admin adds a "Hand to a person" step to its own throwaway flow j7_help_line, sees the editor block Save while the step is unreached,
// connects it, saves a draft, reviews Changes, publishes through the gate, tests it in a real chat on a phone number bound for the take,
// after the console's real-call warning; puts the number back, finds the test chat in the Audit log, rolls back (a new draft with
// the old steps) and publishes that, then rejects a further draft with a reason.
// Storyboard and status: demos/j7-build-and-publish-a-flow/README.md. Built from the old 04 to 13 flow specs.
// Never touches a demo_* flow. Before the marker it seeds or resets j7_help_line to J7_STARTER by API (flows/ backup and writes.json first).
// Writes: up to one seed draft, two UI drafts, two publishes, one roll back draft, one reject, two binds of LINE (restored in `finally` by API and asserted).
// The test chat is a real call on the live stack: one model reply, one audit row (sim.create). Refuses without DEMO_CONFIRM=1.
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (the fixture lost_card_line stands in; its front step plays help).
import { test, expect, signIn, useRole, CONSOLE, FIXTURES, pickOption } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { demoTag, clearPointer, typeSlow, pointAt } from './ui.mjs';
import { api, writes, ensureShape, getFlow, newest, getVersion, selectStep, stepTab, connection, inspector, field, saveButton, getLine, restoreLine, changeLine, nav, noProblems } from './flows-lib.mjs';
import { J7_FLOW, J7_STARTER, J7_ADDED, j7EndState, sameShape } from './flows-graph.mjs';

const ID = 'j7-build-and-publish-a-flow';
const FLOW = FIXTURES ? 'lost_card_line' : J7_FLOW;
const HELP = FIXTURES ? 'front' : 'help';
const QUEUE = FIXTURES ? 'cards' : 'general'; // live: a free text name; fixture: a Select with its own queues
const LINE = process.env.DEMO_LINE ?? (FIXTURES ? 'main' : 'general'); // a public number; live `general` is "Branch hours and fees"
const DWELL = { dwell: 900 }; // an open list stays 0.9 s so it can be read (j7 only)
const QUESTION = 'What are your branch opening hours?';
const REASON = 'Turn limit too low for real calls.';
const short = (v) => `v${Number(v.slice(1))}`; // formatVersion: v007 -> v7
const raw = (v) => `v${v.slice(1).padStart(3, '0')}`; // back: v7 -> v007 (the API and the Select values)

test(`${ID} add a step, check, review, publish, test in a chat, roll back, reject`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this publishes flow versions, rebinds a live phone number for the take and places a real test chat. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  const W = writes(kase.dir);
  page.setDefaultTimeout(30000); // no action may hang: a hang past the run's alarm would skip `finally` and leave the number on the demo flow
  // a nav link to light: scrolled to the middle of the nav first, so the bottom links are not cut off or under the Demo data tag
  const navLink = (name) => page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: new RegExp(`^${name}`) });
  const litNav = async (name) => { const l = navLink(name); await l.evaluate((e) => e.scrollIntoView({ block: 'center' })); return l; };
  let a, orig, chatOpen = false;
  try {
    // off camera: seed or reset the flow, read the phone number, refuse a take that cannot be put back
    a = api(context, await signIn(context, 'demo-admin-sup'));
    W.guard(); // fails now, before the marker, unless DEMO_FLOWS_DIR points at the live flows/
    const base = FIXTURES ? { version: 'v005' } : await ensureShape(a, W, J7_STARTER);
    let label = 'Main line', usual = { flow: 'card-lost', version: 'v002' }; // fixture: a public line on a published version (a Draft cannot be bound back)
    if (!FIXTURES) {
      const line = await getLine(a, LINE);
      expect(line, `line ${LINE}`).toBeTruthy();
      expect(line.test_only ?? line.testOnly, 'a public number (no test-only line is added or changed)').toBeFalsy();
      if (line.flow === J7_FLOW) throw new Error(`refused: ${LINE} already runs ${J7_FLOW}, left by a failed take. Bind it back to its usual flow on the Lines page first. Nothing was changed.`);
      orig = { flow: line.flow, version: line.version };
      ({ label } = line);
      usual = orig;
    }
    await page.goto(`${CONSOLE}/flows`);
    await useRole(page, 'demo-admin-sup');
    await expect(page.getByRole('button', { name: `Show versions of ${FLOW}` })).toBeVisible({ timeout: 30000 });
    await demoTag(page);
    await n.marker();

    await test.step('open: the outcome, the title, the problem', async () => {
      await card(page, { title: 'A flow changed, tested and published', subtitle: 'Then rolled back the same way', tag: 'Demo data' }, { n, say: 'cold-1' });
      await card(page, { title: 'Build and publish a flow', subtitle: 'Synapse Bank and its customers are fictional. One seat: an admin with supervisor rights.', tag: 'Demo data' }, { n, say: ['title', 'problem', 'gloss'] });
    });

    await test.step('1 open the draft', async () => {
      await chapterCard(page, n, { num: 1, title: 'Open the flow', subtitle: 'The admin\'s screen' });
      await n.point('flows-page', page.getByRole('heading', { name: 'Call flows', level: 1 }), { hold: 1200 });
      const toggle = page.getByRole('button', { name: `Show versions of ${FLOW}` });
      const link = page.getByRole('table', { name: `Versions of ${FLOW}` }).getByRole('link', { name: new RegExp(`^Open ${FLOW} v\\d+$`) }).first(); // newest first
      await n.show('versions', toggle, async () => { await toggle.click(); await clearPointer(page); await link.click(); }, { actAt: 2200 }); // released first: the page changes on the click
      const canvas = page.getByRole('group', { name: 'Flow canvas' });
      await expect(page.getByRole('button', { name: 'Add step' })).toBeVisible({ timeout: 30000 });
      await expect(noProblems(page)).toBeVisible({ timeout: 15000 });
      await n.point('canvas', canvas, { hold: 1500 });
    });

    await test.step('2 add a step', async () => {
      await chapterCard(page, n, { num: 2, title: 'Add a step' });
      const add = page.getByRole('button', { name: 'Add step' });
      await n.show('add-step', add, () => add.click(), { actAt: 2500 });
      const palette = page.getByRole('listbox', { name: 'Add a step' });
      await expect(palette).toBeVisible();
      await n.point('palette', palette, { hold: 1500 });
      const person = page.getByRole('option', { name: 'Add step: Hand to a person' });
      const tidy = page.getByRole('group', { name: 'Canvas tools' }).getByRole('button', { name: /^Tidy/ });
      await n.show('pick-person', person, async () => {
        await clearPointer(page); await person.click();
        await expect(inspector(page).getByRole('heading', { name: J7_ADDED, level: 3 })).toBeVisible(); // the server's id rule: escalate_1, never escalate-1
        await page.waitForTimeout(800);
        await tidy.click(); // an added step lands below the others, half off the canvas; Tidy lays out and fits
      }, { actAt: 1200, hold: 1500 });
      const added = page.getByRole('group', { name: 'Flow canvas' }).getByRole('button', { name: new RegExp(`^${J7_ADDED}, `) });
      // fixture only: the stand-in lost_card_line is wide, Tidy stops at the 75 percent floor and leaves the start step off the canvas. The live three-step flow fits.
      if (FIXTURES) for (let i = 0; i < 2; i += 1) await page.getByRole('button', { name: 'Zoom out' }).click();
      await expect(added).toBeInViewport({ ratio: 1 });
      await expect(page.getByRole('group', { name: 'Flow canvas' }).getByRole('button', { name: new RegExp(`^${HELP}, `) })).toBeInViewport({ ratio: 1 });
      const queue = field(page, 'Queue');
      await n.show('queue', queue, async () => {
        if (FIXTURES) await pickOption(page, queue, QUEUE);
        else { await queue.click(); await typeSlow(page, QUEUE); await queue.press('Tab'); await clearPointer(page); } // the value commits on blur; the light fades while the field moves
        if (!FIXTURES) await inspector(page).getByRole('list', { name: 'Issues' }).waitFor({ state: 'visible', timeout: 15000 }); // event-driven, not expect's widening poll: the server's check opens the Issues list above and pushes the field down
        await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))); await pointAt(page, queue, { glide: 250 }); // after layout: follow the field
      }, { actAt: 1500 });
    });

    await test.step('3 the editor stops a broken flow', async () => {
      await chapterCard(page, n, { num: 3, title: 'The editor stops a broken flow' });
      const issues = inspector(page).getByRole('list', { name: 'Issues' });
      await expect(issues).toBeVisible({ timeout: 15000 });
      await n.point('issue', issues, { hold: 2500 });
      if (!FIXTURES) { // an unreached step is an error on the server (validate.py "unreachable"); the fixture validator calls it a warning
        await expect(saveButton(page)).toHaveAttribute('aria-disabled', 'true');
        await expect(saveButton(page)).toHaveAccessibleDescription(/^Fix \d+ errors? before saving\.$/);
      }
      await n.show('save-off', saveButton(page), () => saveButton(page).hover(), { actAt: 1800, hold: 2500 }); // hover shows the reason tooltip
    });

    await test.step('4 connect it and save', async () => {
      await chapterCard(page, n, { num: 4, title: 'Connect it and save' });
      const helpCard = page.getByRole('group', { name: 'Flow canvas' }).getByRole('button', { name: new RegExp(`^${HELP}, `) });
      await n.show('open-help', helpCard, async () => { await selectStep(page, HELP); await stepTab(page, 'Connections'); }, { actAt: 2000 });
      const row = connection(page, 'timeout', 'bye');
      await expect(row).toBeVisible();
      await n.point('timeout-row', row, { hold: 1500 });
      const goesTo = row.getByRole('combobox', { name: 'Goes to', exact: true });
      await n.show('repoint', goesTo, () => pickOption(page, goesTo, J7_ADDED, DWELL), { actAt: 2000 });
      await expect(connection(page, 'timeout', J7_ADDED)).toBeVisible();
      const none = noProblems(page);
      await expect(none).toBeVisible({ timeout: 15000 });
      await n.point('no-problems', none, { hold: 2000 });
      const save = saveButton(page);
      await expect(save).not.toHaveAttribute('aria-disabled', 'true');
      W.guard();
      await n.show('save', save, () => save.click(), { actAt: 1200 });
      await expect(page.getByText('Draft saved.')).toBeVisible({ timeout: 20000 });
      if (!FIXTURES) {
        const top = newest(await getFlow(a, J7_FLOW));
        W.add({ what: 'UI save draft', flow: J7_FLOW, version: top.version });
        expect(top.state).toBe('candidate');
        expect(sameShape((await getVersion(a, top.version, J7_FLOW)).graph, j7EndState()), 'the saved draft has escalate_1 (queue general) reached by help timeout').toBe(true);
      }
      await n.point('saved', page.getByRole('toolbar', { name: 'Flow' }).getByText('Draft', { exact: true }), { hold: 2000 });
    });

    let edited;
    await test.step('5 review and publish', async () => {
      await chapterCard(page, n, { num: 5, title: 'Review, then publish' });
      const changesTab = page.getByRole('tablist', { name: 'View' }).getByRole('tab', { name: 'Changes' });
      await n.show('changes-tab', changesTab, () => changesTab.click(), { actAt: 2200 });
      const title = page.getByRole('heading', { name: /^Changes from v\d+ to v\d+$/ });
      await expect(title).toBeVisible({ timeout: 15000 });
      edited = raw((await title.innerText()).match(/to (v\d+)$/)[1]);
      const change = page.getByRole('region', { name: 'Changes' }).getByRole('button', { name: new RegExp(`^Added ${J7_ADDED}\\b`) });
      await n.show('find-change', change, () => change.click(), { actAt: 2400, hold: 1500 }); // a change card selects its step and centres the canvas on it
      const addedCard = page.getByRole('group', { name: 'Flow canvas' }).getByRole('button', { name: new RegExp(`^${J7_ADDED},.*added$`) });
      const [box, stage] = [await addedCard.boundingBox(), await page.getByRole('group', { name: 'Flow canvas' }).boundingBox()];
      expect(box.x >= stage.x && box.x + box.width <= stage.x + stage.width && box.y + box.height <= stage.y + stage.height, 'the added step is fully on the canvas, not under the dock').toBe(true);
      await n.point('added-card', addedCard, { hold: 2000 });
      const publish = page.getByRole('group', { name: 'Review actions' }).getByRole('button', { name: /^Publish v\d+$/ });
      await n.show('publish', publish, () => publish.click(), { actAt: 1800 });
      const dialog = page.getByRole('dialog', { name: /^Publish .+ v\d+\?$/ });
      await expect(dialog.getByText(new RegExp(`^1 step added \\(${J7_ADDED}\\)\\.$`))).toBeVisible({ timeout: 15000 });
      if (!FIXTURES) await expect(dialog.getByText(/^No caller gets v\d+ yet\./)).toBeVisible(); // j7_help_line is bound to no number before the test, so no table
      await expect(dialog.getByText(/^To undo: open Versions, then Roll back to v\d+\.$/)).toBeVisible();
      await n.point('impact', dialog, { hold: 2500 });
      W.guard();
      const confirm = dialog.getByRole('button', { name: /^Publish v\d+$/ });
      W.add({ what: 'UI publish clicked', flow: FLOW, version: edited });
      await n.show('confirm-publish', confirm, async () => { await clearPointer(page); await confirm.click(); }, { actAt: 1300 });
      const result = page.getByRole('dialog', { name: /^Published/ });
      await expect(result).toBeVisible({ timeout: 30000 });
      const checks = result.getByRole('list', { name: 'Gate checks' });
      await expect(checks.getByText('Failed', { exact: true })).toHaveCount(0);
      await n.show('gate', result, () => result.getByRole('button', { name: 'Close' }).click(), { actAt: 4200, hold: 800 }); // the checks are read first, then Close
      if (!FIXTURES) expect((await getFlow(a, J7_FLOW)).active, 'the edited draft is the published version').toBe(edited);
    });

    await test.step('6 test it in a chat', async () => {
      await chapterCard(page, n, { num: 6, title: 'Test it in a chat' });
      // the editor route shows the nav as an icon rail: hovering a link shows its name, and the beat lights that name
      await navLink('Lines').hover();
      const railName = page.locator('.tip-pop').filter({ hasText: /^Lines$/ });
      await expect(railName).toBeVisible();
      await n.show('lines-page', railName, async () => { await clearPointer(page); await nav(page, 'Lines'); await expect(page.getByRole('table', { name: 'Phone numbers list' })).toBeVisible({ timeout: 30000 }); }, { actAt: 2000, pad: 12 });
      const change = page.getByRole('button', { name: `Change the version that ${label} runs` });
      let bind;
      await n.show('change', change, async () => { await clearPointer(page); bind = await changeLine(page, label, FLOW, edited, /^Switch to/, DWELL); }, { actAt: 1500 });
      await expect(bind.dialog.getByText(/This switches it to a different flow\./)).toBeVisible();
      W.guard();
      W.add({ what: 'UI bind', line: LINE, from: orig ?? null, to: { flow: FLOW, version: edited } });
      await n.show('switch', bind.confirm, async () => {
        await clearPointer(page); await bind.confirm.click();
        await expect(page.getByText(`${label} updated.`)).toBeVisible({ timeout: 20000 }); // inside the beat: the toast may be gone after the hold
      }, { actAt: 3000 });
      if (!FIXTURES) expect((await getLine(a, LINE)).flow).toBe(J7_FLOW);

      await n.show('sim', await litNav('Caller simulator'), async () => { await clearPointer(page); await nav(page, 'Caller simulator'); await expect(page.getByRole('heading', { name: 'Set up your test' })).toBeVisible({ timeout: 30000 }); }, { actAt: 1800 });
      const radio = page.getByRole('radio', { name: new RegExp(`${label}.*${FLOW}`) });
      await n.show('sim-line', radio.locator('xpath=ancestor::label[1]'), async () => { await page.getByRole('radio', { name: /Chat with us/ }).check(); await radio.check(); }, { actAt: 2500 });
      const startChat = page.getByRole('button', { name: 'Start chat' });
      const warning = page.getByRole('dialog', { name: 'Place a real test call?' });
      await n.show('start', startChat, async () => { await startChat.click(); await expect(warning).toBeVisible(); }, { actAt: 1000 });
      await expect(warning.getByText(/This is a real call on .+, not a rehearsal\. Every tool in its flow really runs/)).toBeVisible();
      await n.point('warn', warning, { hold: 3000 });
      const place = warning.getByRole('button', { name: 'Place the test call' });
      if (FIXTURES) { await n.show('warn-confirm', place, async () => { await clearPointer(page); await warning.getByRole('button', { name: 'Cancel' }).click(); }, { actAt: 1800 }); return; } // the fixture simulator has no chat backend: the chat is live only
      await n.show('warn-confirm', place, async () => {
        await clearPointer(page); await place.click(); chatOpen = true;
        await expect(page.getByRole('heading', { name: /^You are chatting on/ })).toBeVisible({ timeout: 60000 });
      }, { actAt: 1800 });
      const box = page.getByLabel('Your message to the bank');
      await n.show('ask', box, async () => { await box.click(); await typeSlow(page, QUESTION); await page.getByRole('button', { name: 'Send', exact: true }).click(); }, { actAt: 1500, hold: 0 }); // hold 0: the typing already ran past the line
      const replies = page.locator('.thread-log li.bub.you ~ li.bub.ai'); // an AI bubble after the caller's own message
      await n.say('wait'); await n.clearCaption(); // always: the reply streams in for a few seconds even when it starts at once
      await expect(replies.first()).toBeVisible({ timeout: 120000 });
      await expect(page.locator('.thread-typing .dots')).toHaveCount(0, { timeout: 60000 });
      await replies.first().evaluate((e) => e.scrollIntoView({ block: 'start' })); // the log is short at 720 px: show the reply from its first line
      await n.point('reply', page.getByRole('log', { name: 'Your chat' }), { hold: 3000 });
      const end = page.getByRole('button', { name: 'End chat' });
      await n.show('end-chat', end, async () => { await clearPointer(page); await end.click(); chatOpen = false; }, { actAt: 1200 });
    });

    await test.step('6b put the number back', async () => {
      let back;
      await n.show('restore', await litNav('Lines'), async () => {
        await clearPointer(page); await nav(page, 'Lines');
        await expect(page.getByRole('table', { name: 'Phone numbers list' })).toBeVisible({ timeout: 30000 });
      }, { actAt: 2000 });
      await n.show('restore-pick', page.getByRole('button', { name: `Change the version that ${label} runs` }), async () => {
        await clearPointer(page);
        back = await changeLine(page, label, usual.flow, usual.version, /^(Switch|Roll back) to/); // no dwell: the lists were shown in the change beat, and a dwell here leaves 4 s unspoken
        W.add({ what: 'UI bind (back)', line: LINE, to: usual });
        await back.confirm.click();
        await expect(page.getByText(`${label} updated.`).last()).toBeVisible({ timeout: 20000 }); // inside the beat: the toast may be gone after the hold
      }, { actAt: 1200 });
      await expect(page.getByRole('row').filter({ hasText: label }).first()).toContainText(usual.flow);
    });

    await test.step('6c the record', async () => {
      const action = page.getByRole('search', { name: 'Filter the audit log' }).getByRole('textbox', { name: 'Action', exact: true });
      await n.show('audit-filter', await litNav('Audit log'), async () => {
        await clearPointer(page); await nav(page, 'Audit log'); await expect(page.getByRole('table', { name: 'Audit log' })).toBeVisible({ timeout: 30000 });
        await action.click(); await typeSlow(page, 'sim.create'); await page.getByRole('button', { name: 'Apply filters' }).click();
      }, { actAt: 2200 });
      const rows = page.getByRole('table', { name: 'Audit log' }).getByRole('row');
      if (FIXTURES) { await n.point('audit-row', page.getByRole('table', { name: 'Audit log' }), { hold: 2500 }); return; } // the fixture log has no sim.create row
      const row = rows.filter({ hasText: 'sim.create' }).first(); // newest first: this take's chat (the resource reads line:<id>:<channel>, possibly masked: unverified live)
      await expect(row).toContainText('allowed');
      await n.point('audit-row', row, { hold: 3500 });
    });

    await test.step('7 roll back', async () => {
      await chapterCard(page, n, { num: 7, title: 'Roll back' });
      const versionsTab = page.getByRole('tablist', { name: 'View' }).getByRole('tab', { name: 'Versions' });
      const flowsLink = await litNav('Flows');
      await n.show('versions-tab', flowsLink, async () => {
        await clearPointer(page); await nav(page, 'Flows');
        await page.getByRole('button', { name: `Show versions of ${FLOW}` }).click();
        await page.getByRole('table', { name: `Versions of ${FLOW}` }).getByRole('link', { name: `Open ${FLOW} ${short(edited)}` }).click();
        await versionsTab.click();
      }, { actAt: 2800 });
      const table = page.getByRole('table', { name: `Versions of ${FLOW}` });
      await expect(table).toBeVisible();
      const row = table.getByRole('row').filter({ has: page.getByText(short(base.version), { exact: true }) });
      const roll = row.getByRole('button', { name: 'Roll back' });
      await n.show('rollback', roll, () => roll.click(), { actAt: 2500 });
      const dialog = page.getByRole('dialog', { name: `Roll back to ${short(base.version)}?` }).or(page.getByRole('alertdialog', { name: `Roll back to ${short(base.version)}?` }));
      await expect(dialog.getByText(/Nothing changes for callers until you publish it\./)).toBeVisible();
      W.guard();
      const yes = dialog.getByRole('button', { name: `Roll back to ${short(base.version)}` });
      await n.show('rollback-dialog', dialog, async () => { await clearPointer(page); await yes.click(); }, { actAt: 4500 }); // read first, then confirm
      await expect(page.getByRole('combobox', { name: 'Flow version' })).not.toHaveText(new RegExp(`^${short(edited)}\\b`), { timeout: 20000 }); // the roll back draft opens
      if (!FIXTURES) {
        const top = newest(await getFlow(a, J7_FLOW));
        W.add({ what: 'UI roll back draft', flow: J7_FLOW, from: base.version, version: top.version });
        expect(sameShape((await getVersion(a, top.version, J7_FLOW)).graph, J7_STARTER), 'the roll back draft has the old steps').toBe(true);
      }
      const publish = page.getByRole('toolbar', { name: 'Flow' }).getByRole('button', { name: /^Publish v\d+$/ });
      const pub = page.getByRole('dialog', { name: /^Publish .+ v\d+\?$/ });
      const confirm = pub.getByRole('button', { name: /^Publish v\d+$/ });
      await n.show('republish', publish, async () => { await publish.click(); await expect(confirm).toBeVisible(); await clearPointer(page); await confirm.click(); }, { actAt: 3500 });
      const result = page.getByRole('dialog', { name: /^Published/ });
      await expect(result).toBeVisible({ timeout: 30000 });
      await expect(result.getByRole('list', { name: 'Gate checks' }).getByText('Failed', { exact: true })).toHaveCount(0);
      await n.show('republish-gate', result, () => result.getByRole('button', { name: 'Close' }).click(), { actAt: 3000, hold: 800 });
      const state = page.getByRole('toolbar', { name: 'Flow' }).getByText('Published', { exact: true });
      await expect(state).toBeVisible({ timeout: 15000 });
      if (!FIXTURES) {
        const flow = await getFlow(a, J7_FLOW);
        W.add({ what: 'UI publish (roll back)', flow: J7_FLOW, version: flow.active });
        expect(sameShape((await getVersion(a, flow.active, J7_FLOW)).graph, J7_STARTER), 'the published version has the old steps').toBe(true);
      }
      await n.point('rolled-back', state, { hold: 3000 });
    });

    await test.step('8 reject a draft', async () => {
      await chapterCard(page, n, { num: 8, title: 'Reject a draft' });
      const helpCard = page.getByRole('group', { name: 'Flow canvas' }).getByRole('button', { name: new RegExp(`^${HELP}, `) });
      await n.show('reject-edit', helpCard, async () => {
        await clearPointer(page); await selectStep(page, HELP); await stepTab(page, 'Parameters');
        const limit = field(page, 'Turn limit'); await pointAt(page, limit); // the light follows to the field as it is named
        await limit.fill(''); await limit.click(); await typeSlow(page, '5'); await limit.press('Tab'); // the value commits on blur
      }, { actAt: 2000, hold: 1500 });
      const save = saveButton(page);
      await expect(save).not.toHaveAttribute('aria-disabled', 'true', { timeout: 15000 });
      W.guard();
      await n.show('reject-save', save, async () => { await save.click(); await expect(page.getByText('Draft saved.').last()).toBeVisible({ timeout: 20000 }); await clearPointer(page); }, { actAt: 1000 }); // the bar re-renders on save: Save draft moves, so the light goes
      const rejectButton = page.getByRole('toolbar', { name: 'Flow' }).getByRole('button', { name: 'Reject…' });
      await n.show('reject-button', rejectButton, () => rejectButton.click(), { actAt: 2200 });
      const dialog = page.getByRole('dialog', { name: /^Reject .+ v\d+\?$/ });
      const reason = dialog.getByRole('textbox', { name: 'Reason' });
      await n.show('reject-reason', reason, async () => { await reason.click(); await typeSlow(page, REASON); }, { actAt: 1800 });
      const confirm = dialog.getByRole('button', { name: /^Reject v\d+$/ });
      await n.show('reject-confirm', confirm, async () => { await clearPointer(page); await confirm.click(); await expect(dialog).toBeHidden({ timeout: 20000 }); }, { actAt: 1300 });
      const state = page.getByRole('toolbar', { name: 'Flow' }).getByText('Rejected', { exact: true });
      await expect(state).toBeVisible({ timeout: 15000 });
      if (!FIXTURES) {
        const top = newest(await getFlow(a, J7_FLOW));
        W.add({ what: 'UI reject', flow: J7_FLOW, version: top.version, reason: REASON });
        expect(top.state).toBe('rejected');
      }
      await n.point('rejected', state, { hold: 3000 });
    });

    await test.step('close', async () => {
      await card(page, { title: 'Edit, check, review, test, publish', subtitle: 'Roll back and reject are on record too', tag: 'Demo data' }, { n, say: ['recap', 'next'] });
      await card(page, {
        title: 'What this does not show',
        subtitle: 'Compare with an older version. Builder chat drafts. Two admins saving at once. The call path on the call page.',
        tag: 'Demo data',
      }, { ms: 4000, keep: true });
    });
  } finally {
    try {
      n.write();
      if (chatOpen) await page.getByRole('button', { name: 'End chat' }).click({ timeout: 2000 }).catch(() => {}); // a chat left open by a failed take
    } finally { if (a && orig) await restoreLine(a, W, LINE, orig); } // safety net: never leave the number on the j7 flow
  }
});
