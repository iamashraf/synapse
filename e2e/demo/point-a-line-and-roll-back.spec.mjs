// Demo point-a-line-and-roll-back: narrated, one seat (demo-admin-sup: admin for Lines; the plain admin lacks calls.read and sees "Not available").
// A test-only line `bd04_line` runs the throwaway flow `bd04_point`. The admin moves it from v1 to v2 in the Change dialog, then rolls it back to v1.
// Storyboard: demos/point-a-line-and-roll-back/README.md. Written against the current console (features/lines), not run live.
// Never touches a public line: the line is test-only and has no phone number. SEEDS, before the marker (API, flows/ backed up first, logged in writes.json):
// `bd04_point` v1 and v2, both published (v1 is then retired and still bindable); the line `bd04_line`, made once with the flow CLI when it is missing:
//   python -m synapse.flow bind bd04_line bd04_point@v001 --test-only --label "Test line for point-a-line"   (run in the live stack's checkout)
// `finally` puts the line back on v1 by API. Leaves: two published versions, one test-only line. Refuses without DEMO_CONFIRM=1 and DEMO_FLOWS_DIR.
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<main>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/point-a-line-and-roll-back.spec.mjs
import { spawnSync } from 'node:child_process';
import { dirname } from 'node:path';
import { test, expect, FIXTURES } from './lib.mjs';
import { api, writes, getLine, restoreLine, changeLine, FLOWS_DIR } from './flows-lib.mjs';
import { guardConfirm, openAs, reload, ensureLadder, throwaway, edge } from './bd-lib.mjs';
import { clearPointer } from './ui.mjs';

const ID = 'point-a-line-and-roll-back';
const FLOW = 'bd04_point', LINE = 'bd04_line', LABEL = 'Test line for point-a-line';
const D = 'Throwaway flow for the demo Point a line and roll back. Bound only to a test-only line.';
const V1 = throwaway(FLOW, D);
const V2 = throwaway(FLOW, D, { nodes: [{ id: 'human', type: 'escalate', queue: 'general' }], edges: [edge('help', 'timeout', 'human'), edge('help', 'max_turns', 'bye')] });
const v = (version) => `v${Number(version.slice(1))}`;
const DWELL = { dwell: 900 }; // an open list stays 0.9 s so it can be read

test(`${ID} move a line to a new version, then roll it back`, async ({ kase }) => {
  test.skip(FIXTURES, 'live only: the fixture console has no bd04_line');
  guardConfirm('this seeds a throwaway flow, may add a test-only line and rebinds it');
  const { context, page, n, csrf } = await openAs(kase, ID, 'demo-admin-sup', '/lines');
  const W = writes(kase.dir);
  const a = api(context, csrf);
  let orig;
  try {
    const [one, two] = (await ensureLadder(a, W, [{ graph: V1, state: 'retired', publish: true }, { graph: V2, state: 'active', publish: true }])).map((x) => x.version);
    let line = await getLine(a, LINE);
    if (!line) {
      W.guard();
      const repo = dirname(FLOWS_DIR); // the live stack's checkout: the CLI writes its flows/entrypoints.json
      const r = spawnSync(`${repo}/.venv/bin/python`, ['-m', 'synapse.flow', 'bind', LINE, `${FLOW}@${one}`, '--test-only', '--label', LABEL], { cwd: repo, encoding: 'utf8' });
      W.add({ what: 'flow CLI bind (new test-only line)', line: LINE, to: `${FLOW}@${one}`, status: r.status });
      expect(r.status, `flow CLI bind: ${r.stderr}`).toBe(0);
      await expect.poll(async () => !!(line = await getLine(a, LINE)), { message: 'the console lists the new line (it reloads the entrypoints on a timer)', timeout: 60000, intervals: [2000] }).toBe(true);
    }
    expect(line, `line ${LINE}`).toBeTruthy();
    expect(line.test_only ?? line.testOnly, 'a test-only line: no public number is changed').toBe(true);
    orig = { flow: FLOW, version: one };
    await restoreLine(a, W, LINE, orig); // start on v1 whatever an earlier take left
    await reload(page, '/lines');
    const row = page.getByRole('row').filter({ hasText: LABEL }).first();
    await expect(page.getByRole('table', { name: 'Phone numbers list' })).toBeVisible({ timeout: 30000 });
    await expect(row).toContainText(`${FLOW} ${v(one)}`);
    await n.marker();

    await n.point('title', page.getByRole('table', { name: 'Phone numbers list' }), { hold: 600 });
    await n.point('row', row, { hold: 1200 });
    let bind;
    await n.show('change', page.getByRole('button', { name: `Change the version that ${LABEL} runs` }), async () => {
      await clearPointer(page); bind = await changeLine(page, LABEL, FLOW, two, /^(Switch|Roll back) to/, DWELL);
    }, { actAt: 1500 });
    await expect(bind.dialog.getByText(new RegExp(`will run ${FLOW} ${v(two)} instead of ${FLOW} ${v(one)}`))).toBeVisible();
    await n.point('dialog', bind.dialog, { hold: 1500 });

    W.guard();
    W.add({ what: 'UI bind', line: LINE, from: orig, to: { flow: FLOW, version: two } });
    await n.show('switch', bind.confirm, async () => {
      await clearPointer(page); await bind.confirm.click();
      await expect(page.getByText(`${LABEL} updated.`)).toBeVisible({ timeout: 20000 });
    }, { actAt: 1200 });
    expect((await getLine(a, LINE)).version).toBe(two);
    await expect(row).toContainText(`${FLOW} ${v(two)}`);
    await n.point('now', row, { hold: 1200 });

    let back;
    await n.show('back', page.getByRole('button', { name: `Change the version that ${LABEL} runs` }), async () => {
      await clearPointer(page); back = await changeLine(page, LABEL, FLOW, one, /^(Switch|Roll back) to/, DWELL);
    }, { actAt: 2200 });
    await expect(back.dialog.getByText('This goes back to an earlier version of the same flow.')).toBeVisible();
    await n.point('earlier', back.dialog, { hold: 1200 });

    W.add({ what: 'UI bind (back)', line: LINE, to: orig });
    await n.show('done', back.confirm, async () => {
      await clearPointer(page); await back.confirm.click();
      await expect(page.getByText(`${LABEL} updated.`).last()).toBeVisible({ timeout: 20000 });
    }, { actAt: 1000 });
    expect((await getLine(a, LINE)).version).toBe(one);
    await expect(row).toContainText(`${FLOW} ${v(one)}`);
  } finally {
    n.write();
    if (orig) await restoreLine(a, W, LINE, orig); // safety net: never leave the line on v2
  }
});
