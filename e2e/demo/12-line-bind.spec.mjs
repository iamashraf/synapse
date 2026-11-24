// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 12: point a phone number at another version of its flow (a roll back), then put it back. Role: admin+supervisor (demo-admin-sup): the plain admin lacks calls.read and sees "Not available".
// Reads at run time: a public line whose flow has a second bindable (published or retired) version (DEMO_LINE forces one). Nothing is hard-coded.
// Writes: two binds (to the other version and back). The `finally` restores the original binding by API with `expected` and asserts it against GET /api/lines. flows/ is backed up first, writes go to writes.json.
// Calls already in progress keep their pinned flow version, but new calls on this line use the other version while the demo runs: do not run it while a test call is in progress.
// Refuses without DEMO_CONFIRM=1. Output: $DEMO_OUT/12-line-bind/. See demos/12-line-bind/README.md.
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { api, writes, getLine, restoreLine, changeLine } from './flows-lib.mjs';
import { pickRollback } from './flows-graph.mjs';

const ID = '12-line-bind';
const v = (version) => `v${Number(version.slice(1))}`;

test(`${ID} change which version a phone number runs and roll back`, async ({ kase }) => {
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this rebinds a live phone number. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  const W = writes(kase.dir);
  let a, id, orig;
  try {
    a = api(context, await signIn(context, 'demo-admin-sup'));
    W.guard(); // fails now, before the marker, unless DEMO_FLOWS_DIR points at the live flows/
    let line, target;
    if (!FIXTURES) {
      const flows = (await a.get('/api/flows')).json.items;
      const lines = (await a.get('/api/lines')).json.items.filter((l) => !l.testOnly && !l.test_only);
      const options = lines.map((l) => ({ l, to: pickRollback(flows.find((f) => f.name === l.flow)?.versions ?? [], l.version) })).filter((o) => o.to);
      const chosen = options.find((o) => o.l.id === (process.env.DEMO_LINE ?? 'balance')) ?? options[0];
      expect(chosen, 'a public line whose flow has another bindable version').toBeTruthy();
      ({ l: line, to: target } = chosen);
      id = line.id; orig = { flow: line.flow, version: line.version };
    }
    await page.goto(`${CONSOLE}/lines`);
    await useRole(page, 'demo-admin-sup');
    const label = line?.label ?? (await page.getByRole('button', { name: /^Change the version that / }).first().getAttribute('aria-label')).replace(/^Change the version that (.*) runs$/, '$1');
    await expect(page.getByRole('table', { name: 'Phone numbers list' })).toBeVisible();
    const row = page.getByRole('row').filter({ hasText: label }).first();
    await n.marker();
    await n.say('intro');
    const flow = orig?.flow ?? 'main_line', to = target ?? 'v001';
    const opening = await n.say('open', { wait: false });
    const first = await changeLine(page, label, flow, to, /^(Switch|Roll back) to/);
    await opening.done();
    await expect(first.dialog.getByText(new RegExp(`will run ${flow} ${v(to)} instead of`))).toBeVisible();
    await n.say('dialog');
    W.guard();
    const confirming = await n.say('confirm', { wait: false });
    await first.confirm.click();
    W.add({ what: 'UI bind', line: id, from: orig, to: { flow, version: to } });
    await expect(page.getByText(`${label} updated.`)).toBeVisible({ timeout: 20000 });
    await expect(row).toContainText(`${flow} ${v(to)}`);
    if (!FIXTURES) expect((await getLine(a, id)).version).toBe(to);
    await confirming.done();
    const restoring = await n.say('restore', { wait: false });
    const back = await changeLine(page, label, flow, orig?.version ?? 'v002', /^(Switch|Roll back) to/);
    await restoring.done();
    await back.confirm.click();
    W.add({ what: 'UI bind (back)', line: id, to: orig });
    await expect(page.getByText(`${label} updated.`).last()).toBeVisible({ timeout: 20000 });
    if (orig) await expect(row).toContainText(`${flow} ${v(orig.version)}`);
    await n.say('done');
  } finally {
    try { n.write(); } finally { if (a && orig) await restoreLine(a, W, id, orig); } // safety net: never leave the line on another version
  }
});
