// Demo switch-call-routing: narrated, one seat (demo-sup-1). Settings, the panel "Call routing": Round robin (Current), pick Rules, the confirm dialog
// (Cancel changes nothing), confirm, "Last changed by", then the same back to Round robin. Storyboard and owner steps: demos/switch-call-routing/README.md.
// Writes the routing mode twice (PUT /api/routing/mode, audited) and restores it; a failed take puts the starting mode back through the API.
// Live: refuses without DEMO_CONFIRM=1, unless the mode is Round robin (0, the default) at the start, or a call is live (the change applies to the next call handed to staff).
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (the fixture console has the panel; no restore call then).
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';
import { card } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { getJson, putJson, liveIds } from './sv-lib.mjs';
import { COVER } from './cx-voice.mjs';

const ID = 'switch-call-routing';

test(`${ID} switch call routing: a confirm first, then switched back`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this changes the live routing mode twice (and restores it). Set DEMO_CONFIRM=1.');
  const { context, page: s } = await kase.open('supervisor', { initScript: FIXTURES ? '' : COVER });
  s.setDefaultTimeout(30000);
  const n = narrator(kase, loadLines(ID), { page: s, dir: kase.dir, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  let csrf = '', start = null;
  try {
    csrf = await signIn(context, 'supervisor');
    if (!FIXTURES) {
      start = await getJson(context, CONSOLE, '/api/routing/mode');
      if (start.mode !== 0) throw new Error(`refused: the routing mode is ${start.mode}, not Round robin (0). Set it back first. Nothing was changed.`);
      if ((await liveIds(context, CONSOLE)).length) throw new Error('refused: a call is live; the change would apply to the next call handed to staff. Nothing was changed.');
    }
    await s.goto(`${CONSOLE}/wall`);
    await useRole(s, 'supervisor');
    await expect(s.getByRole('heading', { name: 'Floor', level: 1 })).toBeVisible({ timeout: 30000 });
    await s.evaluate(() => { document.body.style.paddingBottom = '64px'; });
    await demoTag(s);
    await n.marker();

    await test.step('open', async () => {
      await card(s, { title: 'Switch call routing', subtitle: 'Synapse Bank and its staff are fictional.', tag: 'Demo data' }, { n, say: ['cold-1', 'title'] });
    });

    const panel = s.locator('.panel').filter({ has: s.getByRole('heading', { name: 'Call routing', level: 2 }) });
    const radio = (name) => panel.getByRole('radio', { name: new RegExp(`^${name}`) });
    const row = (name) => panel.locator('label.set-mode', { hasText: new RegExp(`^${name}`) });
    const change = panel.getByRole('button', { name: 'Change routing mode' });
    const dialog = s.getByRole('dialog', { name: 'Change routing mode?' }).or(s.getByRole('alertdialog', { name: 'Change routing mode?' })).first();
    // pick `to`, open the dialog, read it, then Cancel (cancel=true) or confirm; `from` is the name shown as Current
    const switchTo = async (from, to, { say, cancel = false } = {}) => {
      await n.show(say.pick, radio(to), async () => { await clearPointer(s); await radio(to).check(); }, { actAt: 1200, hold: 800, pad: 4 });
      await expect(radio(to)).toBeChecked();
      await expect(change, 'Change routing mode is on once a different mode is picked').not.toHaveAttribute('aria-disabled', 'true');
      await n.show(say.dialog, change, async () => { await clearPointer(s); await change.click(); }, { actAt: 1200, hold: 600 });
      await expect(dialog).toBeVisible();
      await expect(dialog.getByText(`Routing changes from ${from} to ${to}. It applies to the next call handed to staff.`)).toBeVisible();
      await pause(s, 1800); // the consequence sentence is read on screen
      if (cancel) {
        await n.show(say.cancel, dialog.getByRole('button', { name: 'Cancel' }), async () => { await clearPointer(s); await dialog.getByRole('button', { name: 'Cancel' }).click(); }, { actAt: 1200, hold: 600 });
        await expect(dialog).toBeHidden();
        await expect(row(from), `${from} is still Current`).toContainText('(Current)');
        return;
      }
      const ok = dialog.getByRole('button', { name: `Switch to ${to}` });
      await n.show(say.confirm, ok, async () => { await clearPointer(s); await ok.click(); }, { actAt: 1500, hold: 600 });
      await expect(dialog).toBeHidden({ timeout: 15000 });
      await expect(row(to), `${to} is now Current`).toContainText('(Current)', { timeout: 15000 });
      await expect(panel.getByText(/^Last changed by .+ on /)).toBeVisible();
      await n.point(say.saved, panel.getByText(/^Last changed by .+ on /), { hold: 2000 });
    };

    await test.step('1 settings and the first switch', async () => {
      const link = s.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Settings', exact: true });
      await n.show('nav', link, async () => { await clearPointer(s); await link.click(); }, { actAt: 1200, hold: 1000 });
      await expect(s.getByRole('heading', { name: 'Settings', level: 1 })).toBeVisible();
      await expect(panel).toBeVisible();
      await n.point('panel', panel.getByText(/^How the system picks a person for a call it hands to staff/), { hold: 1500 });
      await expect(row('Round robin')).toContainText('(Current)');
      await kase.shot(s, '01-routing');
      await n.point('current', row('Round robin'), { hold: 1500, pad: 4 });
      // unnamed ids here are the dialog beats; the cancel beat comes before the real change
      await switchTo('Round robin', 'Rules', { cancel: true, say: { pick: 'pick', dialog: 'dialog', cancel: 'cancel' } });
      await switchTo('Round robin', 'Rules', { say: { pick: 'pick-again', dialog: 'dialog-again', confirm: 'confirm', saved: 'saved' } });
    });

    await test.step('2 and back', async () => {
      await n.say('back');
      await switchTo('Rules', 'Round robin', { say: { pick: 'pick-back', dialog: 'dialog-back', confirm: 'confirm-back', saved: 'restored' } });
      await kase.shot(s, '02-restored');
      await card(s, { title: 'Switch call routing', subtitle: 'Each change waits for a confirm. Try it: GUIDE.md', tag: 'Demo data' }, { n, say: ['close'], keep: true });
      await pause(s, 800);
    });
  } finally {
    n.write();
    if (!FIXTURES && start) { // a failed take must not leave the mode changed
      const now = await getJson(context, CONSOLE, '/api/routing/mode').catch(() => null);
      if (now && now.mode !== start.mode) await putJson(context, CONSOLE, '/api/routing/mode', csrf, { mode: start.mode, version: now.version }).catch((e) => console.log(`cleanup: routing mode NOT restored (${e.message}): set it back to ${start.mode} by hand`));
    }
  }
});
