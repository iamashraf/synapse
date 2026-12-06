// Demo two-people-per-tool (ADR 0140): two seats, author (demo-admin-1) then approver (demo-admin-2); the mux plays them in that order.
// Before the author's marker the spec drafts one tool by API as the author (the Tools page has no draft form), named uniquely per take, no connector.
// Author: the row is Draft, Approve is off with "Someone else must approve a tool you created."; off camera (under a card) a direct
// POST approve as the author gets 403 separation_of_duties; the tool's audit trail shows the refusal. Approver: Approve is on, the dialog, Approved,
// and the trail shows the success by another actor. Leaves one approved tool (there is no delete route; callers cannot use an approved tool). Live only.
import { writeFileSync } from 'node:fs';
import { test, expect, signIn, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { demoTag, pointAt, clearPointer } from './ui.mjs';
import { api } from './flows-lib.mjs';

const ID = 'two-people-per-tool';
// unique per take: names and titles of earlier takes stay in the list. Letters only: Date.now() in base 26, each digit mapped to a-z
const STAMP = [...Date.now().toString(26)].map((c) => String.fromCharCode(97 + parseInt(c, 26))).join('');
const NAME = `two_people_${STAMP}`; // tool names follow the flow Name pattern [a-z][a-z_]{0,31}
const TITLE = `Demo branch hours ${STAMP}`; // row labels key on the title ("Approve <title>"), so it is unique too; never spoken
const OWN = 'Someone else must approve a tool you created.';

test(`${ID} the author cannot approve their own tool, a second admin does`, async ({ kase }) => {
  test.skip(FIXTURES, 'live only: the fixture console has one user, so it cannot show two admins');
  test.setTimeout(6 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drafts and approves a tool on the live console (no delete route). Set DEMO_CONFIRM=1.');
  const log = { marker: 0, cues: [] };
  const writes = [];
  const save = () => writeFileSync(`${kase.dir}/writes.json`, JSON.stringify(writes, null, 2));
  const author = await kase.open('author');
  const an = narrator(kase, loadLines(ID), { page: author.page, seat: 'author', log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  let n2;
  const toolRow = (page) => page.getByRole('table', { name: 'Tools list' }).getByRole('row').filter({ hasText: TITLE });
  const approveIn = (page) => toolRow(page).getByRole('button', { name: `Approve ${TITLE}`, exact: true });
  const trailOf = (page) => page.getByRole('region', { name: `${TITLE} details` }).getByRole('table', { name: `Audit trail for ${TITLE}` });
  const trailRow = (page, ...words) => words.reduce((r, w) => r.filter({ hasText: w }), trailOf(page).getByRole('row'));
  try {
    // off camera: the author drafts the tool (no console form exists for this)
    const a1 = api(author.context, await signIn(author.context, 'admin')); // demo-admin-1
    const made = await a1.post('/api/tools', { name: NAME, title: TITLE, connector: null });
    writes.push({ at: new Date().toISOString(), what: 'POST /api/tools as demo-admin-1', name: NAME, status: made.status }); save();
    expect(made.status, JSON.stringify(made.json)?.slice(0, 300)).toBe(201);
    const mine = (await a1.get('/api/tools')).json.items.find((t) => t.name === NAME);
    expect(mine, 'the author sees the tool as Draft and theirs').toMatchObject({ state: 'draft', yours: true, builtin: false });

    const page = author.page;
    await page.goto(`${CONSOLE}/tools`);
    await expect(page.getByRole('heading', { level: 1, name: 'Tools' })).toBeVisible({ timeout: 30000 });
    await expect(toolRow(page)).toBeVisible({ timeout: 30000 });
    await demoTag(page);
    await an.marker();

    await card(page, { title: 'Two people per tool', subtitle: 'The author of a tool cannot move it forward', tag: 'Demo data' }, { n: an, say: 'cold' });
    await card(page, { title: 'Two people per tool', subtitle: 'Synapse Bank and its customers are fictional. Two seats: two admins.', tag: 'Demo data' }, { n: an, say: 'title' });

    await test.step('1 the author', async () => {
      await chapterCard(page, an, { num: 1, title: 'The author', subtitle: 'Admin one\'s screen' });
      await card(page, { title: 'Drafted through the console API', subtitle: `Admin one created the tool "${TITLE}". The Tools page has no draft form.`, tag: 'Off screen' }, { n: an, say: 'drafted' });
      await an.point('tools-page', page.locator('.page-h').filter({ hasText: 'A tool moves one step at a time: draft, approved, canary, active.' }), { hold: 1200 });
      await expect(toolRow(page).getByText('Draft', { exact: true })).toBeVisible();
      await toolRow(page).evaluate((e) => e.scrollIntoView({ block: 'center' })); // earlier takes' rows push it down: keep its reason line in view
      await an.point('row', toolRow(page), { hold: 1200, pad: 4 });
      const approve = approveIn(page);
      await expect(approve).toHaveAttribute('aria-disabled', 'true');
      await expect(approve).toHaveAccessibleDescription(OWN);
      await an.show('locked', approve, () => approve.hover(), { actAt: 1500, hold: 2500 });

      await card(page, { title: 'Straight to the server', subtitle: 'Off screen: the author sends Approve to the console API', tag: 'Off screen' }, { n: an, say: 'direct' });
      const tried = await a1.post(`/api/tools/${NAME}/approve`, {});
      writes.push({ at: new Date().toISOString(), what: `POST /api/tools/${NAME}/approve as the author (refused)`, status: tried.status }); save();
      expect(tried.status).toBe(403);
      expect(tried.json?.error?.code).toBe('separation_of_duties');
      expect((await a1.get('/api/tools')).json.items.find((t) => t.name === NAME).state, 'the tool did not move').toBe('draft');

      const details = toolRow(page).getByRole('button', { name: `Details ${TITLE}` });
      await an.show('details', details, () => details.click(), { actAt: 1200 });
      const refused = trailRow(page, 'tools.approve', 'refused', 'own_tool_move');
      await expect(refused).toBeVisible({ timeout: 20000 });
      await expect(trailRow(page, 'tools.create', 'success')).toBeVisible();
      await an.point('trail', refused, { hold: 2500, pad: 4 });
    });

    // seat 2: a second admin, signed in before its marker
    const approver = await kase.open('approver');
    n2 = narrator(kase, loadLines(ID), { page: approver.page, seat: 'approver', log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
    await test.step('2 the second admin', async () => {
      const p = approver.page;
      const a2 = api(approver.context, await signIn(approver.context, 'demo-admin-2'));
      expect((await a2.get('/api/tools')).json.items.find((t) => t.name === NAME), 'admin two sees it as Draft, not theirs').toMatchObject({ state: 'draft', yours: false });
      await p.goto(`${CONSOLE}/tools`);
      await expect(toolRow(p)).toBeVisible({ timeout: 30000 });
      await demoTag(p);
      await n2.marker();
      await chapterCard(p, n2, { num: 2, title: 'The second admin', subtitle: 'Admin two\'s screen' });
      const approve = approveIn(p);
      await expect(approve).not.toHaveAttribute('aria-disabled', 'true');
      await expect(toolRow(p).getByText(OWN)).toHaveCount(0);
      await expect(toolRow(p).getByText('Draft', { exact: true })).toBeVisible();
      await toolRow(p).evaluate((e) => e.scrollIntoView({ block: 'center' }));
      await n2.point('approver-row', toolRow(p), { hold: 1500, pad: 4 });
      await n2.show('approve', approve, () => approve.click(), { actAt: 900 });
      const dialog = p.getByRole('dialog', { name: `Approve ${TITLE}?` });
      await expect(dialog.getByText(`${TITLE} will move from draft to approved. It can then go to canary. Callers still cannot use it. This is recorded in the audit log.`)).toBeVisible();
      writes.push({ at: new Date().toISOString(), what: `UI approve ${NAME} as demo-admin-2` }); save();
      await n2.show('dialog', dialog, async () => {
        await clearPointer(p); // released first: the dialog closes on the click
        await dialog.getByRole('button', { name: `Approve ${TITLE}`, exact: true }).click();
        await expect(p.getByText(`${TITLE} is now approved.`)).toBeVisible({ timeout: 20000 });
        await pointAt(p, toolRow(p), { glide: 400 }); // the dialog is gone: the light follows to the row, not the empty place it left
      }, { actAt: 5000 });
      const state = toolRow(p).getByText('Approved', { exact: true });
      await expect(state).toBeVisible({ timeout: 15000 });
      expect((await a2.get('/api/tools')).json.items.find((t) => t.name === NAME).state).toBe('approved');
      await n2.point('approved', state, { hold: 1500 });

      const rows = (await a2.get(`/api/tools/${NAME}/audit`)).json.items;
      const byAuthor = rows.find((r) => r.action === 'tools.approve' && r.outcome === 'refused' && r.reason === 'own_tool_move');
      const byOther = rows.find((r) => r.action === 'tools.approve' && r.outcome === 'success');
      expect(byAuthor && byOther, 'both approve rows are in the trail').toBeTruthy();
      expect(String(byOther.actor), 'the approve succeeded by another actor').not.toBe(String(byAuthor.actor));
      expect(String(rows.find((r) => r.action === 'tools.create' && r.outcome === 'success')?.actor), 'the refused actor is the author').toBe(String(byAuthor.actor));
      const details = toolRow(p).getByRole('button', { name: `Details ${TITLE}` });
      await n2.show('trail-2', details, async () => {
        await details.click();
        await expect(trailRow(p, 'tools.approve', 'success')).toBeVisible({ timeout: 20000 });
        await expect(trailRow(p, 'tools.approve', 'refused', 'own_tool_move')).toBeVisible();
        await expect(trailOf(p)).toContainText(String(byOther.actor));
        await pointAt(p, trailOf(p), { glide: 400 }); // the light follows to the trail as it is named
      }, { actAt: 600, hold: 2500 });

      await card(p, { title: 'One drafts, another moves it forward', subtitle: 'Every step and every refusal is in the audit trail', tag: 'Demo data' }, { n: n2, say: 'recap' });
      await card(p, { title: 'What this does not show', subtitle: 'Start canary, the allow-list and Activate. There is no delete: this tool stays, approved.', tag: 'Demo data' }, { ms: 4000, keep: true });
    });
  } finally {
    writeCueLog(kase.dir, log);
    save();
  }
});
