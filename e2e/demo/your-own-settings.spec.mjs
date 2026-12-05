// Demo your-own-settings (PL03): a signed-in person's own Settings: theme, density, the password rules, and the lock after too many wrong current passwords.
// Narrated, one seat: a fresh made-up supervisor (your-own-xxxxxx), created and activated off camera by demo-admin-1 through the console API, signed in off camera.
// WHY FRESH: five wrong current passwords lock that user's sign-in bucket for 15 minutes (synapse/console/throttle.py), so a roster login must never be used.
// Writes: one user (never deleted); the spec disables it at the end, off camera. The password is never shown or logged; only wrong, made-up text is typed on camera.
// CURRENT product: Settings has the password panel and the Theme choice; Density is the Comfortable / Compact switch in the top bar (session only, never stored).
// Refuses without DEMO_CONFIRM=1. No fixture dry run (it needs a real lock). Clips: scripts/demo_narration.sh your-own-settings.
// Mux: node scripts/demo_narrated_mux.mjs $D $D/supervisor.webm $D/your-own-settings-demo.mp4
import { request } from '@playwright/test';
import { test, expect, signIn, CONSOLE } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { card } from './cards.mjs';
import { pause, demoTag, clearPointer, typeSlow } from './ui.mjs';
import { freshName, strongPassword, createUser, activate, disableUser, loginAs } from './platform-lib.mjs';

const ID = 'your-own-settings';
const COVER = `document.addEventListener('DOMContentLoaded', () => { const c = document.createElement('div'); c.id = 'demo-card'; c.style.cssText = 'position:fixed;inset:0;z-index:2147483646;background:#F2F4F1'; document.body.append(c); });`;
const WRONG = 'not-my-password-1'; // made up, typed on camera into a password field

test(`${ID} password rules, theme, density, and the lock after too many tries`, async ({ kase }) => {
  test.setTimeout(8 * 60 * 1000);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this creates one user on the live console. Set DEMO_CONFIRM=1.');
  const NAME = freshName('your-own'), PASSWORD = strongPassword();
  const api = await request.newContext();
  const admin = { request: api };
  const csrf = await signIn(admin, 'admin');
  const made = await createUser(admin, csrf, NAME, ['supervisor']);
  const fresh = await request.newContext();
  await activate({ request: fresh }, NAME, made.code, PASSWORD);
  await fresh.dispose();
  const { context, page } = await kase.open('supervisor', { initScript: COVER });
  page.setDefaultTimeout(30000);
  const n = narrator(kase, loadLines(ID), { page, dir: kase.dir, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
  try {
    await loginAs(context, NAME, PASSWORD);
    await page.goto(`${CONSOLE}/settings`);
    await expect(page.getByRole('heading', { name: 'Settings' })).toBeVisible({ timeout: 30000 });
    await demoTag(page);
    await n.marker();

    await test.step('open', async () => {
      await card(page, { title: 'Your own settings', subtitle: 'Synapse Bank, its customers and its staff are fictional.', tag: 'Demo data' }, { n, say: ['cold-1', 'title'] });
    });

    await test.step('1 theme and density', async () => {
      await n.point('open', page.getByText('Your own password and how the console looks.', { exact: true }), { hold: 1200, pad: 4 });
      const dark = page.getByRole('group', { name: 'Theme' }).getByRole('button', { name: 'Dark', exact: true });
      const light = page.getByRole('group', { name: 'Theme' }).getByRole('button', { name: 'Light', exact: true });
      await n.show('theme', dark, async () => {
        await clearPointer(page); await dark.click();
        await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
        await pause(page, 2000); await light.click();
        await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
      }, { actAt: 1800, hold: 800 });
      const density = (name) => page.getByRole('group', { name: 'Density' }).getByRole('button', { name, exact: true });
      await n.show('density', density('Compact'), async () => {
        await clearPointer(page); await density('Compact').click();
        await expect(page.locator('html')).toHaveAttribute('data-density', 'compact');
        await pause(page, 2000); await density('Comfortable').click();
      }, { actAt: 1800, hold: 800 });
    });

    await test.step('2 the password rules and the lock', async () => {
      const typing = await n.say('typing', { wait: false });
      await page.getByLabel('Current password').click();
      await typeSlow(page, WRONG);
      await typing.done();
      const said = await n.say('rules', { wait: false });
      await page.getByLabel('New password', { exact: true }).click();
      await typeSlow(page, PASSWORD);
      await page.getByLabel('Repeat new password').click();
      await typeSlow(page, PASSWORD);
      await said.done();
      const rules = page.getByText('12 to 256 characters');
      await expect(rules).toBeVisible();
      const save = page.getByRole('button', { name: 'Save password' });
      await n.show('wrong', save, async () => { await clearPointer(page); await save.click(); }, { actAt: 1800, hold: 800 });
      await expect(page.getByText('The current password is not correct. Check it and try again.')).toBeVisible();
      await kase.shot(page, '01-wrong');
      const say = n.say('again', { wait: false });
      for (let i = 0; i < 5; i++) { // 5 failures lock the bucket; the sixth try is the locked one
        await save.click();
        await pause(page, 900);
      }
      await (await say).done();
      await expect(page.getByText('Too many attempts.')).toBeVisible();
      await n.point('locked', page.getByText('Too many attempts.'), { hold: 2000 });
      await card(page, { title: 'Your own settings', subtitle: 'Own password, theme and density. Not shown: another person\'s password (nobody can reset it).', tag: 'Demo data' }, { n, say: ['limits'], keep: true });
      await pause(page, 800);
    });
  } finally {
    n.write();
    await disableUser(admin, csrf, made.id).catch(() => {});
    await api.dispose();
  }
});
